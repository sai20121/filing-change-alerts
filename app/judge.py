"""Phase 2: turn hundreds of raw text changes into the 3 that matter, each with a verbatim quote.

Pipeline per comparison: rule noise -> dedup -> classify (cheap model, batched) -> quote check
-> rank -> evidence check on the survivors (main model) -> store.

Two rules are absolute: a change is never shown without a quote that exists verbatim in the filing,
and a filing may yield nothing at all. Changes are sent only at or above ALERT_MIN_SCORE, up to
ALERT_MAX, and the list is never padded to reach a target count.
"""
import argparse
import hashlib
import json
import logging
import re
import sys
import traceback

from app import llm
from app.cfg import cfg
from app.db import conn, migrate, one, q, tx
from app.embed import vec
from app.text import norm, numbers_only

log = logging.getLogger("judge")
# bump when a system prompt below changes, or cached answers would outlive their instructions
PROMPT_VERSION = "4"   # v4: quotable text presented first; diff marked unquotable

LABELS = ["new_risk", "removed_risk", "risk_escalated", "risk_softened", "new_litigation",
          "litigation_update", "guidance_change", "going_concern", "customer_concentration",
          "supply_chain", "regulatory", "other"]
# ties broken by how much a reader needs to know, not alphabetically
# discrete external events: something happened to the company, not a wording change.
# These clear a lower bar, because an update to known litigation still reports a real ruling.
EVENT_LABELS = {"going_concern", "new_litigation", "litigation_update"}
PRIORITY = {l: i for i, l in enumerate(
    ["going_concern", "new_litigation", "risk_escalated", "new_risk", "guidance_change",
     "regulatory", "supply_chain", "customer_concentration", "litigation_update",
     "removed_risk", "risk_softened", "other"])}

BOILER = re.compile(
    r"^(see (note|item)|refer to|the accompanying notes|this (report|section) (should|contains)"
    r"|for (a )?(further|more) (discussion|information)|incorporated (herein )?by reference"
    r"|not applicable|none\.?$)", re.I)
FY = re.compile(r"\b(fiscal (year )?)?20\d{2}\b", re.I)

CLASSIFY_SYS = """You analyse changes between two SEC filings by the same company.

For each change you are given, decide what kind of change it is and how much a professional investor needs to know about it.

Rules you must follow:
- `quote` MUST be copied, word for word, from the QUOTABLE TEXT block of that change, and from
  nowhere else. Copy an unbroken run of words straight out of it. Never paraphrase, never fix
  grammar or punctuation, never join text from two places, and never take words from the CONTEXT
  line: that line interleaves old and new wording, so anything copied from it will not match the
  filing. Maximum 40 words. If no single run of words captures the point, quote the clearest
  sentence that is actually present.
- `why` explains in at most 25 words what changed and why a reader might care. Use plain English.
- `why` must NOT contain any number, date, cause, prediction or claim about how material the change is, unless that exact fact appears in the quote.
- Never give investment advice. Never say buy, sell, hold, or mention a price target.
Score what a professional investor needs to know. Only 4 and 5 are sent to users, so be deliberate:

5 - the company admits something new and serious: going concern doubt, a major adverse judgment,
    a restatement, loss of a major customer.
4 - a real new disclosure a reader would want to know about. This includes:
    * wording that moves a risk from hypothetical to actual ("may experience" -> "experiences",
      "could affect" -> "has affected"). These matter even when only one or two words changed.
    * a new risk, obligation or regulation that was not disclosed before
    * a court ruling, fine, investigation or settlement. Score these 4 even when the case was
      already disclosed: a new ruling or penalty in known litigation is still news.
    * a new constraint on supply, capacity, or the ability to sell a product
3 - a genuine but routine disclosure change.
2 - rewording that carries the same meaning; a cross-reference, heading or defined term changing.
1 - formatting, numbering or punctuation.

Score 2 or lower, not 3, for: period-to-period sales or margin commentary in MD&A (a segment or
product moving from a decline to an increase, or any figure simply changing), updated totals for
obligations or balances, and a dividend or buyback amount being restated. These are routine
quarterly reporting, not news, however large the number.

Most changes are 1 or 2. A quiet quarter may contain nothing above 3, and that is a correct result."""

EVIDENCE_SYS = """You check whether an explanation is supported by its evidence.

You are given a quote from an SEC filing and a one-line explanation of why it matters.
Answer ok=true only if EVERY factual claim in the explanation is supported by the quote or the diff.
Answer ok=false if the explanation adds any number, date, cause, outcome, prediction, or claim about
materiality that is not present in the evidence, or if it gives investment advice.
Be strict. When in doubt, answer false."""

CLASSIFY_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["changes"],
    "properties": {"changes": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "label", "score", "why", "quote"],
        "properties": {
            "id": {"type": "integer"},
            "label": {"type": "string", "enum": LABELS},
            "score": {"type": "integer", "minimum": 1, "maximum": 5},
            "why": {"type": "string"},
            "quote": {"type": "string"},
        }}}}}

EVIDENCE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ok", "reason"],
                   "properties": {"ok": {"type": "boolean"}, "reason": {"type": "string"}}}


# ---------- rules ----------

def rule_noise(ch):
    """Mechanical noise only. Anything needing judgement is left for the model."""
    old, new = ch["old_text"], ch["new_text"]
    if ch["noise"]:
        return True
    if ch["kind"] == "modified" and old and new:
        if numbers_only(old, new):
            return True
        if FY.sub("#", norm(old).lower()) == FY.sub("#", norm(new).lower()):
            return True  # fiscal-year swap
        if re.sub(r"[^a-z0-9]+", "", old.lower()) == re.sub(r"[^a-z0-9]+", "", new.lower()):
            return True  # whitespace/punctuation only
    t = (new or old or "").strip()
    return bool(BOILER.match(t)) or len(t) < 25


def dedup(rows):
    """Same normalised text twice in one comparison is one change."""
    seen, out = set(), []
    for r in rows:
        k = (r["kind"], norm(r["new_text"] or r["old_text"] or "").lower()[:400])
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def _src(ch):
    return ch["old_text"] if ch["kind"] == "removed" else ch["new_text"]


def quote_ok(ch, quote):
    """The quote must exist verbatim in the side of the change it came from."""
    if not quote or len(quote.split()) > 45:
        return False
    src = _src(ch)
    return bool(src) and norm(quote).lower() in norm(src).lower()


def tidy_quote(ch, quote):
    """Finish a quote that stops mid-sentence, using the untruncated source.
    Still verbatim: we only extend forwards to the next sentence end."""
    src = norm(_src(ch) or "")
    q = norm(quote)
    if not src or not q or q[-1] in ".!?”\")":
        return q
    i = src.lower().find(q.lower())
    if i < 0:
        return q
    tail = src[i + len(q):i + len(q) + 160]
    m = re.search(r"[.!?](?=\s|$)", tail)
    if not m:
        return q
    out = src[i:i + len(q) + m.end()]
    return out if len(out.split()) <= 45 else q


# ---------- LLM passes ----------

def _cut(t, n):
    """Trim to the last sentence end, else the last word. Cutting mid-sentence makes the model
    quote up to the cut, producing quotes that stop mid-word."""
    t = t or ""
    if len(t) <= n:
        return t
    head = t[:n]
    end = max(head.rfind(". "), head.rfind(".\n"), head.rfind("? "), head.rfind("! "))
    if end > n * 0.5:
        return head[:end + 1]
    sp = head.rfind(" ")
    return head[:sp] if sp > 0 else head


def _payload(ch):
    """The quotable text comes first and is named as the only source. The diff is marked
    unquotable: it interleaves old and new words, so quoting across it yields a span that
    exists in neither version and fails the verbatim check."""
    cut = cfg.llm_max_chars
    src = _cut(_src(ch), cut)
    out = [f"--- change id={ch['id']} section={ch['section']} kind={ch['kind']}",
           "QUOTABLE TEXT (your `quote` must be copied from here, word for word):",
           src]
    if ch["kind"] == "modified" and ch["diff"]:
        out += ["CONTEXT ONLY - what changed, NEVER quote from this line "
                "([-was removed-] {+was added+}):", _cut(ch["diff"], cut)]
    return "\n".join(out)


def cache_key(payload, model, kind):
    """Identical text + model + prompt means the answer is already known. Bump PROMPT_VERSION
    whenever a system prompt changes, or old answers would be reused against new instructions."""
    h = hashlib.sha1(f"{kind}|{PROMPT_VERSION}|{model}|{payload}".encode()).hexdigest()
    return h


def cache_get(c, k):
    if not cfg.llm_cache or c is None:
        return None
    r = one(c, "select data from llm_cache where k=%s", k)
    if r:
        c.execute("update llm_cache set hits=hits+1 where k=%s", (k,))
        return r["data"]
    return None


def cache_put(c, k, data, r):
    if not cfg.llm_cache or c is None:
        return
    c.execute("""insert into llm_cache(k,data,model,tokens_in,tokens_out,cost_usd) values (%s,%s,%s,%s,%s,%s)
                 on conflict (k) do nothing""",
              (k, json.dumps(data), r.model, r.tok_in, r.tok_out, r.usd))


def _one_batch(c, batch, out, usage):
    by = {ch["id"]: ch for ch in batch}
    todo, keys = [], {}
    for ch in batch:
        k = cache_key(_payload(ch), cfg.llm_model_cheap, "classify")
        keys[ch["id"]] = k
        hit = cache_get(c, k)
        if hit is not None:
            out[ch["id"]] = hit | {"id": ch["id"], "model": cfg.llm_model_cheap, "cached": True}
        else:
            todo.append(ch)
    if not todo:
        return
    user = ("Classify each change below.\n\n" + "\n\n".join(_payload(ch) for ch in todo)
            + "\n\nReturn one object per change id, in the 'changes' array.")
    r = llm.ask(CLASSIFY_SYS, user, CLASSIFY_SCHEMA, model=cfg.llm_model_cheap)
    usage.append(r)
    for j in r.data.get("changes", []):
        if j.get("id") in by and j.get("label") in LABELS:
            out[j["id"]] = j | {"model": r.model}
            cache_put(c, keys[j["id"]], {x: j[x] for x in ("label", "score", "why", "quote") if x in j}, r)


def classify(c, rows):
    """Batched classification. A batch that fails is split and retried, then skipped:
    one bad batch must not cost the whole filing."""
    out, usage = {}, []
    todo = [rows[i:i + cfg.llm_batch] for i in range(0, len(rows), cfg.llm_batch)]
    done = 0
    while todo:
        batch = todo.pop(0)
        try:
            _one_batch(c, batch, out, usage)
        except Exception as e:
            if len(batch) > 1:
                mid = len(batch) // 2
                todo[:0] = [batch[:mid], batch[mid:]]
                log.info("batch of %d failed (%s); splitting", len(batch), str(e)[:90])
                continue
            log.warning("skipping change %s: %s", batch[0]["id"], str(e)[:140])
        done += len(batch)
        if done % 20 < cfg.llm_batch:
            log.info("  classified %d/%d", min(done, len(rows)), len(rows))
    return out, usage


REQUOTE_SYS = """You are given a passage from an SEC filing and a point someone wants to make about it.
Return the single best unbroken run of words, copied character for character from the passage,
that supports the point. Copy from the passage only. Never paraphrase, never join two separate
places, never add or remove words inside the run. At most 40 words."""

REQUOTE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["quote"],
                  "properties": {"quote": {"type": "string"}}}


def requote(c, ch, j):
    """One repair attempt for a change that deserves sending but whose quote was not verbatim.
    Without this a material change is dropped for a mechanical reason."""
    src = _cut(_src(ch), cfg.llm_max_chars)
    user = f"PASSAGE:\n{src}\n\nPOINT: {j['why']}"
    k = cache_key(user, cfg.llm_model_main, "requote")
    hit = cache_get(c, k)
    if hit is not None:
        return hit.get("quote", ""), None
    r = llm.ask(REQUOTE_SYS, user, REQUOTE_SCHEMA, model=cfg.llm_model_main)
    qt = r.data.get("quote", "")
    cache_put(c, k, {"quote": qt}, r)
    return qt, r


def evidence(c, ch, j):
    user = (f"QUOTE: {j['quote']}\n"
            f"DIFF: {_cut(ch['diff'] or ch['new_text'] or ch['old_text'], cfg.llm_max_chars)}\n"
            f"EXPLANATION: {j['why']}")
    k = cache_key(user, cfg.llm_model_main, "evidence")
    hit = cache_get(c, k)
    if hit is not None:
        return {"ok": bool(hit.get("ok")), "reason": hit.get("reason", "")}, None
    r = llm.ask(EVIDENCE_SYS, user, EVIDENCE_SCHEMA, model=cfg.llm_model_main)
    out = {"ok": bool(r.data.get("ok")), "reason": (r.data.get("reason") or "")[:200]}
    cache_put(c, k, out, r)
    return out, r


def rank_key(j):
    return (-int(j["score"]), PRIORITY.get(j["label"], 99))


def eligible(j):
    floor = cfg.alert_event_min_score if j["label"] in EVENT_LABELS else cfg.alert_min_score
    return int(j["score"]) >= floor


# ---------- driver ----------

def judge_comparison(c, cmp_row, top=None):
    top = cfg.alert_max if top is None else top
    cid = cmp_row["id"]
    rows = q(c, "select * from changes where comparison_id=%s order by id", cid)
    kept = dedup([r for r in rows if not rule_noise(r)])
    log.info("cmp %s (%s): %d changes -> %d after rules", cid, cmp_row["kind"], len(rows), len(kept))
    c.execute("delete from judgments where comparison_id=%s", (cid,))
    c.execute("update comparisons set tokens_in=0, tokens_out=0, cost_usd=0 where id=%s", (cid,))
    if not kept:
        c.execute("update comparisons set status='judged', judged_at=now(), error=%s where id=%s", ("0 candidates", cid))
        return 0, []

    judged, usage = classify(c, kept)
    by = {r["id"]: r for r in kept}

    # every classified change is stored, so the quote pass rate stays measurable in eval.
    # a quote that is not verbatim in the filing disqualifies the change from ranking entirely.
    good = []
    for cid_, j in judged.items():
        j["quote_ok"] = quote_ok(by[cid_], j.get("quote", ""))
        # a change good enough to send is worth one repair attempt before losing it to a bad quote
        if not j["quote_ok"] and eligible(j):
            qt, r = requote(c, by[cid_], j)
            if r is not None:
                usage.append(r)
            if quote_ok(by[cid_], qt):
                j["quote"], j["quote_ok"] = qt, True
                log.info("change %s: quote repaired", cid_)
        if j["quote_ok"]:
            j["quote"] = tidy_quote(by[cid_], j["quote"])
        _store(c, cid_, cid, j, None)
        if j["quote_ok"]:
            good.append((cid_, j))
    good.sort(key=lambda kv: rank_key(kv[1]))

    # evidence-check only the candidates that could reach the top. A failure drops the change;
    # it is never rewritten, and the next candidate is not promoted to pad the count back to three.
    embs = _para_embs(c, [cid_ for cid_, _ in good], by)
    final, rank, chosen = [], 0, []
    for cid_, j in good:
        # a score floor, not a fixed count: a dense 10-K may carry five, a quiet 10-Q none
        if rank >= top:
            break
        if not eligible(j):
            continue
        e = embs.get(cid_)
        if e is not None and any(float(e @ p) >= cfg.alert_dedup_sim for p in chosen):
            log.info("skipping change %s: says the same as a higher-scored alert", cid_)
            _store(c, cid_, cid, j, None)
            continue
        ev, r = evidence(c, by[cid_], j)
        if r is not None:
            usage.append(r)
        j["evidence_ok"], j["evidence_reason"] = ev["ok"], ev.get("reason", "")
        if not ev["ok"]:
            log.info("dropped change %s: %s", cid_, j["evidence_reason"] or "explanation not supported")
            _store(c, cid_, cid, j, None)
            continue
        rank += 1
        final.append((cid_, j, rank))
        if e is not None:
            chosen.append(e)
        _store(c, cid_, cid, j, rank)

    tin = sum(r.tok_in for r in usage)
    tout = sum(r.tok_out for r in usage)
    usd = sum(r.usd for r in usage)
    c.execute("""update comparisons set status='judged', judged_at=now(), error=%s,
                   tokens_in=tokens_in+%s, tokens_out=tokens_out+%s, cost_usd=cost_usd+%s where id=%s""",
              (f"{len(kept)} candidates, {len(final)} alerted, {tin}+{tout} tok, ${usd:.4f}", tin, tout, usd, cid))
    return len(final), usage


def _para_embs(c, change_ids, by):
    """Paragraph vectors for candidate changes, used only to spot two alerts that say the same thing."""
    if not change_ids:
        return {}
    pids = {cid_: (by[cid_]["new_para_id"] or by[cid_]["old_para_id"]) for cid_ in change_ids}
    want = [p for p in pids.values() if p]
    if not want:
        return {}
    got = {r["id"]: vec(r["emb"]) for r in q(c, "select id, emb from paras where id=any(%s) and emb is not null", want)}
    return {cid_: got[p] for cid_, p in pids.items() if p in got}


def _store(c, change_id, comparison_id, j, rank):
    c.execute("""insert into judgments(change_id, comparison_id, label, score, why, quote, quote_ok, evidence_ok,
                                       rank, model, tokens_in, tokens_out, cost_usd, evidence_reason)
                 values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                 on conflict (change_id) do update set label=excluded.label, score=excluded.score, why=excluded.why,
                   quote=excluded.quote, quote_ok=excluded.quote_ok, evidence_ok=excluded.evidence_ok,
                   rank=excluded.rank, model=excluded.model, evidence_reason=excluded.evidence_reason""",
              (change_id, comparison_id, j["label"], int(j["score"]), j["why"][:300], j["quote"][:800],
               j.get("quote_ok", False), j.get("evidence_ok"), rank, j.get("model"), 0, 0, 0,
               j.get("evidence_reason")))


def judge_filing(fid):
    with tx() as c:
        cmps = q(c, "select * from comparisons where filing_id=%s and alertable and status in ('aligned','judged')", fid)
        tot, usage = 0, []
        try:
            for cm in cmps:
                n, u = judge_comparison(c, cm)
                tot += n
                usage += u
        except Exception:
            err = traceback.format_exc()[-1200:]
            c.execute("update filings set status='failed', error=%s where id=%s", (err, fid))
            raise
        c.execute("update filings set status='judged', error=null where id=%s", (fid,))
    return tot


def explain(accession, limit=25, grep=None):
    """Why was this change not sent? Prints every judged candidate with its label, score and
    whether it cleared the bar. Reads stored rows only: no model calls, no cost."""
    with conn() as c:
        f = one(c, "select f.*, co.ticker from filings f join companies co on co.cik=f.cik where f.accession=%s", accession)
        if not f:
            print(f"no filing with accession {accession}")
            return
        rows = q(c, """select j.*, ch.section, ch.kind, coalesce(ch.new_text, ch.old_text) txt
                       from judgments j join changes ch on ch.id=j.change_id
                       join comparisons cm on cm.id=j.comparison_id
                       where cm.filing_id=%s and cm.alertable
                       order by j.rank nulls last, j.score desc, j.change_id""", f["id"])
    if grep:
        rows = [r for r in rows if grep.lower() in (r["txt"] or "").lower() or grep.lower() in (r["why"] or "").lower()]
    print(f"{f['ticker']} {f['form']} {f['period_end']}  ({len(rows)} judged candidates shown)")
    print(f"floor={cfg.alert_min_score}, events({'/'.join(sorted(EVENT_LABELS))})={cfg.alert_event_min_score}, cap={cfg.alert_max}\n")
    print(f"{'sent':>5} {'score':>5} {'label':22} {'section':13} {'ok?':4} why")
    for r in rows[:limit]:
        j = {"label": r["label"], "score": r["score"]}
        why = r["why"] or ""
        if not r["quote_ok"]:
            state = "QUOTE"
        elif r["evidence_ok"] is False:
            state = "EVID"
        elif not eligible(j):
            state = "low"
        else:
            state = "ok"
        print(f"{('#' + str(r['rank'])) if r['rank'] else '-':>5} {r['score']:>5} {r['label']:22} {r['section']:13} {state:4} {why[:70]}")
        if state in ("EVID", "QUOTE"):
            if r.get("evidence_reason"):
                print(f"{'':>34}rejected: {r['evidence_reason'][:110]}")
            print(f"{'':>34}quote:    {(r['quote'] or '')[:110]}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticker", action="append")
    ap.add_argument("--accession")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--redo", action="store_true", help="re-judge filings already judged")
    ap.add_argument("--no-cache", action="store_true", help="ignore cached answers and pay for fresh ones")
    ap.add_argument("--explain", metavar="ACCESSION", help="show why each candidate was or was not sent (no cost)")
    ap.add_argument("--grep", help="with --explain, only candidates whose text or why matches")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    if a.explain:
        explain(a.explain, grep=a.grep)
        return
    if a.no_cache:
        cfg.llm_cache = False
    migrate()
    want = ("compared", "failed") if not a.redo else ("compared", "judged", "failed")
    with conn() as c:
        if a.accession:
            ids = [r["id"] for r in q(c, "select id from filings where accession=%s", a.accession)]
        elif a.ticker:
            ids = [r["id"] for r in q(c, """select f.id from filings f join companies co on co.cik=f.cik
                                            where co.ticker=any(%s) and f.status=any(%s) order by f.period_end""",
                                      [t.upper() for t in a.ticker], list(want))]
        else:
            ids = [r["id"] for r in q(c, "select id from filings where status=any(%s) order by period_end limit %s", list(want), a.limit)]
    log.info("judging %d filings with %s (%s / %s)", len(ids), cfg.llm_provider, cfg.llm_model_cheap, cfg.llm_model_main)
    for fid in ids:
        try:
            n = judge_filing(fid)
            log.info("filing %s -> %d alertable changes", fid, n)
        except Exception:
            log.exception("filing %s failed", fid)


if __name__ == "__main__":
    main()
