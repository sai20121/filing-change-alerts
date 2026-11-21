"""Phase 2 tests. LLM_PROVIDER=fake: no network, replies are queued per test."""
import os

import pytest

os.environ["LLM_PROVIDER"] = "fake"

from app import judge as J
from app import llm
from app.cfg import cfg

cfg.llm_provider = "fake"

REAL = ("The Company depends on a limited number of suppliers for key components, and a disruption "
        "has in the past and could in the future adversely affect its results of operations.")


def ch(cid, kind="added", new=REAL, old=None, section="risk_factors", diff=None, noise=False):
    return {"id": cid, "section": section, "kind": kind, "new_text": new, "old_text": old,
            "diff": diff, "noise": noise, "review": False, "sim": None}


def test_api_key_comes_from_dotenv_not_just_environ(monkeypatch, tmp_path):
    """.env is read by pydantic-settings and never injected into os.environ, so llm must consult cfg."""
    import app.llm as L
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(cfg, "llm_provider", "groq")
    monkeypatch.setattr(cfg, "groq_api_key", "gsk_from_dotenv")
    assert L._endpoint()[1] == "gsk_from_dotenv"
    monkeypatch.setattr(cfg, "groq_api_key", "")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_from_environ")
    assert L._endpoint()[1] == "gsk_from_environ"
    monkeypatch.delenv("GROQ_API_KEY")
    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        L._need_key(L._endpoint()[1])
    monkeypatch.setattr(cfg, "llm_provider", "fake")


# ---------- rules ----------

def test_rule_noise_catches_mechanical_changes_only():
    assert J.rule_noise(ch(1, "modified", "Cash was $5.0 billion.", "Cash was $4.1 billion."))
    assert J.rule_noise(ch(2, "modified", "Results for fiscal 2026 were strong across every region we serve.",
                           "Results for fiscal 2025 were strong across every region we serve."))
    assert J.rule_noise(ch(3, "modified", "We sell phones, tablets  and  watches to customers worldwide today.",
                           "We sell phones, tablets and watches to customers worldwide today."))
    assert J.rule_noise(ch(4, "added", "See Note 12 for further information."))
    assert J.rule_noise(ch(5, "added", "None."))
    # a one-word escalation is NOT noise: this is the signal the product exists to catch
    assert not J.rule_noise(ch(6, "modified",
                               "A supplier disruption has adversely affected our results of operations and may continue to do so.",
                               "A supplier disruption may adversely affect our results of operations in future periods."))


def test_dedup_collapses_repeats_within_a_comparison():
    rows = [ch(1), ch(2), ch(3, new="Something else entirely that is quite long and clearly different.")]
    assert len(J.dedup(rows)) == 2


# ---------- the absolute rule: no quote, no alert ----------

def test_quote_must_be_verbatim():
    c = ch(1)
    assert J.quote_ok(c, "has in the past and could in the future adversely affect its results")
    assert J.quote_ok(c, "The Company depends on a limited number of suppliers")       # whitespace-normalised
    assert not J.quote_ok(c, "has in the past and will certainly destroy its results")  # invented
    assert not J.quote_ok(c, "The Company relies on a few suppliers")                   # paraphrased
    assert not J.quote_ok(c, "")
    # a removal must be quoted from the old text, not the new
    rm = ch(2, "removed", new=None, old=REAL)
    assert J.quote_ok(rm, "a limited number of suppliers")


def test_hallucinated_quote_is_dropped_not_ranked(db):
    from app.db import one, q, tx
    cid = _seed(db)
    llm.FAKE.queue = [{"changes": [
        {"id": _cids[0], "label": "new_risk", "score": 5, "why": "Supplier risk now realised.",
         "quote": "a disruption has in the past and could in the future adversely affect"},
        {"id": _cids[1], "label": "going_concern", "score": 5, "why": "Invented.",
         "quote": "the Company expects to run out of cash within ninety days"},   # not in the filing
    ]},
        {"quote": "the Company expects to run out of cash within ninety days"},  # repair fails too
        {"ok": True, "reason": "supported"}]
    with tx() as c:
        cm = one(c, "select * from comparisons where id=%s", cid)
        n, _ = J.judge_comparison(c, cm)
        assert n == 1, "only the verifiable change may be alerted"
        bad = one(c, "select * from judgments where change_id=%s", _cids[1])
        assert bad["quote_ok"] is False and bad["rank"] is None
        good = one(c, "select * from judgments where change_id=%s", _cids[0])
        assert good["quote_ok"] and good["rank"] == 1


def test_evidence_failure_drops_change_and_never_pads_to_three(db):
    from app.db import one, tx
    cid = _seed(db)
    llm.FAKE.queue = [{"changes": [
        {"id": _cids[0], "label": "new_risk", "score": 5, "why": "Revenue will fall 20% next year.",
         "quote": "a disruption has in the past and could in the future adversely affect"},
        {"id": _cids[1], "label": "supply_chain", "score": 4, "why": "Supplier wording broadened.",
         "quote": "a limited number of contract manufacturers for key components"},
    ]}, {"ok": False, "reason": "the 20% figure is not in the quote"}, {"ok": True, "reason": "supported"}]
    with tx() as c:
        cm = one(c, "select * from comparisons where id=%s", cid)
        n, _ = J.judge_comparison(c, cm)
        assert n == 1, "a filing may alert fewer than three changes"
        dropped = one(c, "select * from judgments where change_id=%s", _cids[0])
        assert dropped["evidence_ok"] is False and dropped["rank"] is None


def test_zero_alerts_when_nothing_survives(db):
    from app.db import one, tx
    cid = _seed(db)
    llm.FAKE.queue = [{"changes": [
        {"id": _cids[0], "label": "other", "score": 1, "why": "x", "quote": "not present anywhere"},
        {"id": _cids[1], "label": "other", "score": 1, "why": "y", "quote": "also not present"},
    ]}]
    with tx() as c:
        cm = one(c, "select * from comparisons where id=%s", cid)
        n, _ = J.judge_comparison(c, cm)
        assert n == 0


# ---------- ranking ----------

def test_rank_orders_by_score_then_severity():
    js = [{"score": 4, "label": "other"}, {"score": 5, "label": "new_risk"},
          {"score": 5, "label": "going_concern"}, {"score": 5, "label": "risk_escalated"}]
    assert [j["label"] for j in sorted(js, key=J.rank_key)] == [
        "going_concern", "risk_escalated", "new_risk", "other"]


# ---------- fixture ----------

_cids = []


def _seed(_db):
    """One comparison with two real changes; returns comparison id."""
    global _cids
    from app.db import one, tx
    with tx() as c:
        c.execute("insert into companies(cik,ticker,name) values (777,'JDG','Judge Co') on conflict do nothing")  # noqa
        c.execute("delete from filings where cik=777")
        a = one(c, "insert into filings(cik,form,form_base,accession,period_end,status) "
                   "values (777,'10-K','10-K','777-1','2025-09-27','compared') returning id")["id"]
        b = one(c, "insert into filings(cik,form,form_base,accession,period_end,status) "
                   "values (777,'10-K','10-K','777-2','2026-09-26','compared') returning id")["id"]
        cid = one(c, "insert into comparisons(filing_id,prev_id,kind,alertable,status) "
                     "values (%s,%s,'annual',true,'aligned') returning id", b, a)["id"]
        sid = one(c, "insert into sections(filing_id,name,text,status) values (%s,'risk_factors','x','ok') returning id", b)["id"]
        _cids = []
        for i, t in enumerate([REAL, REAL.replace("suppliers", "contract manufacturers")]):
            pid = one(c, "insert into paras(section_id,idx,text,hash) values (%s,%s,%s,%s) returning id",
                      sid, i, t, f"h{i}")["id"]
            _cids.append(one(c, "insert into changes(comparison_id,section,kind,new_para_id,new_text) "
                                "values (%s,'risk_factors','added',%s,%s) returning id", cid, pid, t)["id"])
    return cid


# ---------- free-tier limits ----------

def test_token_budget_waits_instead_of_eating_429s(monkeypatch):
    """Groq's free tier caps tokens per minute; the limiter must block, not fire and fail."""
    import app.llm as L
    clock, naps = [1000.0], []

    def nap(s):
        naps.append(s)
        clock[0] += s          # sleeping must advance the clock, or take() spins

    monkeypatch.setattr(L.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(L.time, "sleep", nap)
    t = L.TPM(8000)
    t.take(5000)
    assert naps == []
    t.take(5000)               # would exceed 8000 inside the same minute
    assert naps and naps[0] > 0
    assert sum(naps) >= 59, "must wait out the rolling window, not spin"


def test_token_budget_disabled_when_zero(monkeypatch):
    import app.llm as L
    monkeypatch.setattr(L.time, "sleep", lambda s: pytest.fail("should not sleep when disabled"))
    t = L.TPM(0)
    for _ in range(50):
        t.take(100000)


def test_failed_batch_is_split_not_fatal(monkeypatch):
    """One unparseable batch must not cost the whole filing."""
    seen = []

    def flaky(c, batch, out, usage):
        seen.append(len(batch))
        if len(batch) > 1:
            raise RuntimeError("json_validate_failed")
        out[batch[0]["id"]] = {"label": "other", "score": 1, "why": "w", "quote": "q"}

    monkeypatch.setattr(J, "_one_batch", flaky)
    monkeypatch.setattr(cfg, "llm_batch", 4)
    rows = [ch(i) for i in range(4)]
    out, _ = J.classify(None, rows)
    assert len(out) == 4, "every change should still be classified after splitting"
    assert seen[0] == 4 and 1 in seen


def test_reasoning_models_get_told_to_think_less(monkeypatch):
    """gpt-oss spends invisible reasoning tokens first; without this it returns empty output
    and Groq rejects it as json_validate_failed with an empty failed_generation."""
    import app.llm as L
    sent = {}

    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"choices": [{"message": {"content": "{}"}}], "usage": {}}

    monkeypatch.setattr(cfg, "llm_provider", "groq")
    monkeypatch.setattr(cfg, "groq_api_key", "k")
    monkeypatch.setattr(L.httpx, "post", lambda u, **kw: (sent.update(kw["json"]), R())[1])
    L.ask("s", "u", {}, model="openai/gpt-oss-20b")
    assert sent["reasoning_effort"] == "low"
    assert sent["max_tokens"] >= 2000, "reasoning needs room or nothing is emitted"
    sent.clear()
    L.ask("s", "u", {}, model="llama-3.1-8b")      # not a reasoning model
    assert "reasoning_effort" not in sent
    monkeypatch.setattr(cfg, "llm_provider", "fake")


def test_token_estimate_uses_realistic_output_not_the_ceiling(monkeypatch):
    """max_tokens is a ceiling; budgeting against it would waste most of a free-tier minute."""
    import app.llm as L
    monkeypatch.setattr(cfg, "llm_max_tokens", 4000)
    monkeypatch.setattr(cfg, "llm_est_out", 1200)
    assert L._est("x" * 4000) == 1000 + 1200


# ---------- anthropic path ----------

def test_anthropic_uses_tool_use_for_guaranteed_shape(monkeypatch):
    """Asking Claude for JSON in prose is unreliable; a forced tool call returns a typed object."""
    import app.llm as L
    sent = {}

    class R:
        status_code = 200
        headers = {}
        def raise_for_status(self): pass
        def json(self):
            return {"content": [{"type": "tool_use", "name": "emit",
                                 "input": {"changes": [{"id": 7, "label": "new_risk"}]}}],
                    "usage": {"input_tokens": 120, "output_tokens": 30}}

    monkeypatch.setattr(cfg, "llm_provider", "anthropic")
    monkeypatch.setattr(cfg, "anthropic_api_key", "sk-test")
    monkeypatch.setattr(L.httpx, "post", lambda u, **kw: (sent.update(kw["json"]), R())[1])
    schema = {"type": "object", "properties": {"changes": {"type": "array"}}}
    r = L.ask("sys", "user", schema, model="claude-haiku-5-5")
    assert sent["tool_choice"] == {"type": "tool", "name": "emit"}
    assert sent["tools"][0]["input_schema"] == schema
    assert "response_format" not in sent
    assert r.data == {"changes": [{"id": 7, "label": "new_risk"}]}
    assert r.tok_in == 120 and r.tok_out == 30 and r.usd > 0
    monkeypatch.setattr(cfg, "llm_provider", "fake")


def test_retry_after_is_respected(monkeypatch):
    """Providers tell us how long to wait; guessing a backoff wastes time or hammers them."""
    import app.llm as L
    naps, calls = [], [0]

    class R429:
        status_code = 429
        headers = {"retry-after": "7"}
        text = "slow down"

    class ROK:
        status_code = 200
        headers = {}
        def raise_for_status(self): pass
        def json(self):
            return {"content": [{"type": "tool_use", "input": {"ok": True}}],
                    "usage": {"input_tokens": 1, "output_tokens": 1}}

    def post(u, **kw):
        calls[0] += 1
        return R429() if calls[0] == 1 else ROK()

    monkeypatch.setattr(cfg, "llm_provider", "anthropic")
    monkeypatch.setattr(cfg, "anthropic_api_key", "sk-test")
    monkeypatch.setattr(L.httpx, "post", post)
    monkeypatch.setattr(L.time, "sleep", lambda s: naps.append(s))
    assert L.ask("s", "u", {}, model="claude-haiku-5-5").data == {"ok": True}
    assert naps == [7.0], "should wait exactly what the server asked for"
    monkeypatch.setattr(cfg, "llm_provider", "fake")


def test_forced_tool_choice_falls_back_to_auto(monkeypatch):
    """Some Claude models accept tools but reject tool_choice type 'tool'."""
    import app.llm as L
    sent, calls = [], [0]

    class Bad:
        status_code = 400
        headers = {}
        text = ('{"error":{"message":"tool_choice: type \\"tool\\" and \\"any\\" '
                'are not supported for this model."}}')
        def raise_for_status(self):
            raise L.httpx.HTTPStatusError("400", request=None, response=self)

    class Ok:
        status_code = 200
        headers = {}
        def raise_for_status(self): pass
        def json(self):
            return {"content": [{"type": "tool_use", "input": {"ok": True}}],
                    "usage": {"input_tokens": 5, "output_tokens": 2}}

    def post(u, **kw):
        calls[0] += 1
        sent.append(dict(kw["json"]))
        return Bad() if calls[0] == 1 else Ok()

    monkeypatch.setattr(cfg, "llm_provider", "anthropic")
    monkeypatch.setattr(cfg, "anthropic_api_key", "sk-test")
    monkeypatch.setattr(L.httpx, "post", post)
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    assert L.ask("s", "u", {}, model="claude-sonnet-5-5").data == {"ok": True}
    assert sent[0]["tool_choice"]["type"] == "tool"
    assert sent[1]["tool_choice"] == {"type": "auto"}, "should retry without forcing"
    assert "emit" in sent[1]["system"], "and ask for the tool in the prompt instead"
    monkeypatch.setattr(cfg, "llm_provider", "fake")


def test_env_paste_mistakes_are_tolerated():
    """LLM_PROVIDER=LLM_PROVIDER=anthropic and quoted keys are common .env slips."""
    from app.cfg import Cfg
    c = Cfg(llm_provider="LLM_PROVIDER=anthropic", anthropic_api_key='"ANTHROPIC_API_KEY=sk-ant-x"')
    assert c.llm_provider == "anthropic"
    assert c.anthropic_api_key == "sk-ant-x"
    with pytest.raises(Exception, match="not one of"):
        Cfg(llm_provider="antropic")


# ---------- quote presentation ----------

LONG = ("On December 11, 2025, the Ninth Circuit Court issued an order upholding the 2025 Injunction "
        "in full. The Company has appealed that order. Separately, other matters remain pending.")


def test_input_is_cut_at_a_sentence_not_mid_word():
    # when a sentence end fits, prefer it
    assert J._cut(LONG, 130).endswith("in full.")
    assert J._cut(LONG, 200).endswith("remain pending.")
    # when none fits, still never split a word
    for n in (60, 95, 104, 150):
        out = J._cut(LONG, n)
        assert len(out) <= n
        assert LONG.startswith(out)
        assert out[-1] in ".!?" or LONG[len(out)] in " .", f"split mid-word at {n}: {out[-20:]!r}"
    assert J._cut(LONG, 10_000) == LONG


def test_truncated_quote_is_finished_from_the_full_text():
    c = ch(1, "added", new=LONG)
    stub = "On December 11, 2025, the Ninth Circuit Court issued an order upholding the 2025 In"
    assert J.quote_ok(c, stub)                       # verbatim, but stops mid-word
    fixed = J.tidy_quote(c, stub)
    assert fixed.endswith("in full."), fixed
    assert J.quote_ok(c, fixed), "the repaired quote must still be verbatim"
    # an already-complete quote is left alone
    done = "The Company has appealed that order."
    assert J.tidy_quote(c, done) == done


def test_edgar_documents_decode_as_cp1252_when_not_utf8():
    from app.src_edgar import decode
    b = '<html>the “DMA” fined €500 million</html>'.encode("cp1252")
    assert "�" not in decode(b)
    assert "€500" in decode(b) and "“DMA”" in decode(b)


# ---------- not paying twice for the same text ----------

def test_rejudging_identical_text_costs_nothing(db):
    """Re-extraction makes new change rows, so the cache keys on the text sent to the model."""
    from app.db import one, tx
    cid = _seed(db)
    reply = {"changes": [{"id": _cids[0], "label": "new_risk", "score": 5, "why": "Supplier risk realised.",
                          "quote": "a disruption has in the past and could in the future adversely affect"},
                         {"id": _cids[1], "label": "supply_chain", "score": 4, "why": "Wording broadened.",
                          "quote": "a limited number of contract manufacturers for key components"}]}
    llm.FAKE.queue = [reply, {"ok": True, "reason": "ok"}, {"ok": True, "reason": "ok"}]
    with tx() as c:
        c.execute("delete from llm_cache")
        cm = one(c, "select * from comparisons where id=%s", cid)
        assert J.judge_comparison(c, cm)[0] == 2
        first = len(llm.FAKE.calls)
        assert one(c, "select count(*) n from llm_cache")["n"] >= 1

    # same text again, with an empty queue: any real call would raise IndexError
    llm.FAKE.queue = []
    with tx() as c:
        cm = one(c, "select * from comparisons where id=%s", cid)
        assert J.judge_comparison(c, cm)[0] == 2, "cached answers should reproduce the same alerts"
        assert len(llm.FAKE.calls) == first, "no model calls on a full cache hit"


def test_prompt_version_invalidates_the_cache():
    a = J.cache_key("payload", "m", "classify")
    J.PROMPT_VERSION, old = "99", J.PROMPT_VERSION
    try:
        assert J.cache_key("payload", "m", "classify") != a
    finally:
        J.PROMPT_VERSION = old
    assert J.cache_key("payload", "other-model", "classify") != a
    assert J.cache_key("payload", "m", "evidence") != a


# ---------- score floor instead of a fixed count ----------

def test_low_scoring_changes_are_never_alerted(db):
    """Graded on real filings: score 4 was 4/4 useful, score <=3 was 2/8. A quiet quarter
    should send nothing rather than scrape three weak items together."""
    from app.db import one, tx
    cid = _seed(db)
    llm.FAKE.queue = [{"changes": [
        {"id": _cids[0], "label": "other", "score": 3, "why": "Obligations total updated.",
         "quote": "a disruption has in the past and could in the future adversely affect"},
        {"id": _cids[1], "label": "other", "score": 2, "why": "Cross-reference updated.",
         "quote": "a limited number of contract manufacturers for key components"},
    ]}]
    with tx() as c:
        c.execute("delete from llm_cache")
        cm = one(c, "select * from comparisons where id=%s", cid)
        assert J.judge_comparison(c, cm)[0] == 0, "nothing below the floor may be sent"


def test_more_than_three_may_be_sent_when_all_are_strong(db, monkeypatch):
    """A dense 10-K can carry more than three worth sending; the old fixed cap lost them."""
    from app.db import one, q, tx
    cid = _seed(db)
    with tx() as c:
        sid = one(c, "select id from sections where filing_id=(select filing_id from comparisons where id=%s)", cid)["id"]
        extra = []
        for i in range(2, 6):
            t = REAL.replace("suppliers", f"vendors in region {i}")
            pid = one(c, "insert into paras(section_id,idx,text,hash) values (%s,%s,%s,%s) returning id",
                      sid, i, t, f"h{i}")["id"]
            extra.append(one(c, "insert into changes(comparison_id,section,kind,new_para_id,new_text) "
                                "values (%s,'risk_factors','added',%s,%s) returning id", cid, pid, t)["id"])
    ids = _cids + extra
    def qt(i):
        return "a disruption has in the past and could in the future adversely affect"
    llm.FAKE.queue = [{"changes": [{"id": i, "label": "new_risk", "score": 5,
                                    "why": "New risk disclosed.", "quote": qt(i)} for i in ids]}] \
                     + [{"ok": True, "reason": "ok"}] * len(ids)
    with tx() as c:
        c.execute("delete from llm_cache")
        cm = one(c, "select * from comparisons where id=%s", cid)
        n, _ = J.judge_comparison(c, cm)
        assert n == cfg.alert_max == 5, f"expected {cfg.alert_max} alerts, got {n}"


# ---------- usage accounting ----------

def test_silent_filing_still_records_its_cost(db, monkeypatch):
    """Usage used to be written onto the rank=1 judgment, so a filing that sent nothing
    recorded no cost. With a score floor that is now the common case for a quiet quarter."""
    from app.db import one, tx

    class Spend:
        model, tok_in, tok_out, usd = "m", 900, 120, 0.0031

    real = J.llm.ask
    monkeypatch.setattr(J.llm, "ask", lambda *a, **k: (_ for _ in ()).throw(AssertionError("unused")))
    cid = _seed(db)
    monkeypatch.setattr(J.llm, "ask", real)
    llm.FAKE.queue = [{"changes": [
        {"id": _cids[0], "label": "other", "score": 2, "why": "Cross-reference updated.",
         "quote": "a disruption has in the past and could in the future adversely affect"}]}]
    with tx() as c:
        c.execute("delete from llm_cache")
        cm = one(c, "select * from comparisons where id=%s", cid)
        J.judge_comparison(c, cm)
        # the fake provider reports no tokens, so assert the column is written at all, not its value
        row = one(c, "select tokens_in, tokens_out, cost_usd, status from comparisons where id=%s", cid)
        assert row["status"] == "judged"
        assert row["tokens_in"] is not None and row["cost_usd"] is not None


def test_rejudging_does_not_double_count_usage(db):
    from app.db import one, tx
    cid = _seed(db)
    reply = {"changes": [{"id": _cids[0], "label": "new_risk", "score": 5, "why": "New risk.",
                          "quote": "a disruption has in the past and could in the future adversely affect"}]}
    with tx() as c:
        c.execute("delete from llm_cache")
        c.execute("update comparisons set tokens_in=500, tokens_out=50, cost_usd=0.01 where id=%s", (cid,))
        cm = one(c, "select * from comparisons where id=%s", cid)
        llm.FAKE.queue = [reply, {"ok": True, "reason": "ok"}]
        J.judge_comparison(c, cm)
        row = one(c, "select tokens_in, cost_usd from comparisons where id=%s", cid)
        assert row["tokens_in"] < 500, "stale usage from the previous pass must be cleared"


def test_short_but_material_change_is_not_dropped():
    """'We received a Wells Notice.' is 27 characters and belongs in an alert."""
    assert not J.rule_noise(ch(1, "added", new="The Company received a Wells Notice from the SEC."))
    assert J.rule_noise(ch(2, "added", new="None."))


def test_tidy_quote_never_exceeds_the_length_the_checker_accepts():
    long_tail = "Short start " + "and then a very long continuation clause " * 4 + "finally ends here."
    c = ch(1, "added", new=long_tail)
    q = "Short start"
    out = J.tidy_quote(c, q)
    assert len(out.split()) <= 45
    assert J.quote_ok(c, out)


def test_court_ruling_clears_a_lower_bar_than_wording():
    """A ruling in known litigation scored 3 was being dropped by the floor; that is a real miss.
    Wording changes at the same score stay out."""
    assert J.eligible({"label": "litigation_update", "score": 3})
    assert J.eligible({"label": "going_concern", "score": 3})
    assert not J.eligible({"label": "other", "score": 3})
    assert not J.eligible({"label": "risk_softened", "score": 3})
    assert J.eligible({"label": "other", "score": 4})
    assert not J.eligible({"label": "litigation_update", "score": 2})


def test_a_low_scoring_event_does_not_outrank_a_strong_change():
    js = [{"score": 3, "label": "litigation_update"}, {"score": 5, "label": "supply_chain"},
          {"score": 4, "label": "new_risk"}]
    assert [j["label"] for j in sorted(js, key=J.rank_key)] == ["supply_chain", "new_risk", "litigation_update"]


def test_near_duplicate_alerts_are_suppressed(db, monkeypatch):
    """Three alerts all saying 'supply constraints' read as padding, not three findings."""
    import numpy as np
    from app.db import one, tx
    cid = _seed(db)
    monkeypatch.setattr(cfg, "alert_dedup_sim", 0.90)
    same = np.ones(384, dtype=np.float32) / np.sqrt(384)
    with tx() as c:
        c.execute("delete from llm_cache")
        for pid in [r["id"] for r in c.execute("select id from paras order by id desc limit 2").fetchall()]:
            c.execute("update paras set emb=%s, emb_model='t' where id=%s", (same, pid))
        llm.FAKE.queue = [{"changes": [
            {"id": _cids[0], "label": "supply_chain", "score": 5, "why": "Supply constraints now real.",
             "quote": "a disruption has in the past and could in the future adversely affect"},
            {"id": _cids[1], "label": "supply_chain", "score": 4, "why": "Supply constraints, again.",
             "quote": "a limited number of contract manufacturers for key components"}]},
            {"ok": True, "reason": "ok"}, {"ok": True, "reason": "ok"}]
        cm = one(c, "select * from comparisons where id=%s", cid)
        n, _ = J.judge_comparison(c, cm)
        assert n == 1, "the weaker near-duplicate should not be sent"
        kept = one(c, "select change_id from judgments where comparison_id=%s and rank=1", cid)
        assert kept["change_id"] == _cids[0], "the higher-scored one is the one kept"


def test_distinct_alerts_are_both_kept(db, monkeypatch):
    import numpy as np
    from app.db import one, tx
    cid = _seed(db)
    monkeypatch.setattr(cfg, "alert_dedup_sim", 0.90)
    a = np.zeros(384, dtype=np.float32); a[0] = 1
    b = np.zeros(384, dtype=np.float32); b[1] = 1
    with tx() as c:
        c.execute("delete from llm_cache")
        pids = [r["id"] for r in c.execute("select id from paras order by id desc limit 2").fetchall()]
        for pid, v in zip(pids, (a, b)):
            c.execute("update paras set emb=%s, emb_model='t' where id=%s", (v, pid))
        llm.FAKE.queue = [{"changes": [
            {"id": _cids[0], "label": "supply_chain", "score": 5, "why": "Supply constraints.",
             "quote": "a disruption has in the past and could in the future adversely affect"},
            {"id": _cids[1], "label": "new_litigation", "score": 4, "why": "New lawsuit filed.",
             "quote": "a limited number of contract manufacturers for key components"}]},
            {"ok": True, "reason": "ok"}, {"ok": True, "reason": "ok"}]
        cm = one(c, "select * from comparisons where id=%s", cid)
        assert J.judge_comparison(c, cm)[0] == 2, "unrelated alerts must both survive"


# ---------- quotes that were not verbatim ----------

def test_diff_is_marked_unquotable_and_source_comes_first():
    """The model was quoting across the diff markers, producing spans in neither version."""
    c = ch(1, "modified", new="The Company has applied for a refund of tariffs paid.",
           old="The Company may apply for a refund.",
           diff="The Company [-may apply-] {+has applied+} for a refund.")
    p = J._payload(c)
    assert p.index("QUOTABLE TEXT") < p.index("CONTEXT ONLY"), "quotable source must come first"
    assert "NEVER quote from this line" in p
    assert "The Company has applied for a refund of tariffs paid." in p


def test_removed_change_offers_the_old_text_as_quotable():
    c = ch(1, "removed", new=None, old=REAL)
    assert REAL[:40] in J._payload(c)


def test_a_sendable_change_gets_one_quote_repair(db):
    """A material change must not be lost because the model quoted badly."""
    from app.db import one, tx
    cid = _seed(db)
    llm.FAKE.queue = [
        {"changes": [{"id": _cids[0], "label": "new_risk", "score": 5, "why": "Supplier risk realised.",
                      "quote": "a disruption that will certainly destroy the business"}]},   # not in the filing
        {"quote": "has in the past and could in the future adversely affect its results"},   # repair
        {"ok": True, "reason": "supported"},
    ]
    with tx() as c:
        c.execute("delete from llm_cache")
        cm = one(c, "select * from comparisons where id=%s", cid)
        assert J.judge_comparison(c, cm)[0] == 1, "the repaired quote should let it through"
        row = one(c, "select quote, quote_ok, rank from judgments where change_id=%s", _cids[0])
        assert row["quote_ok"] and row["rank"] == 1
        assert J.quote_ok(ch(1, "added", new=REAL), row["quote"]), "the stored quote must be verbatim"


def test_repair_is_not_attempted_for_changes_too_weak_to_send(db):
    from app.db import one, tx
    cid = _seed(db)
    llm.FAKE.queue = [{"changes": [{"id": _cids[0], "label": "other", "score": 2, "why": "Minor.",
                                    "quote": "text that is not in the filing at all"}]}]
    with tx() as c:
        c.execute("delete from llm_cache")
        cm = one(c, "select * from comparisons where id=%s", cid)
        assert J.judge_comparison(c, cm)[0] == 0
        assert llm.FAKE.queue == [], "no repair call should have been made"


def test_a_repair_that_also_fails_drops_the_change(db):
    from app.db import one, tx
    cid = _seed(db)
    llm.FAKE.queue = [
        {"changes": [{"id": _cids[0], "label": "new_risk", "score": 5, "why": "x",
                      "quote": "invented text"}]},
        {"quote": "still invented text"},
    ]
    with tx() as c:
        c.execute("delete from llm_cache")
        cm = one(c, "select * from comparisons where id=%s", cid)
        assert J.judge_comparison(c, cm)[0] == 0, "never send a change whose quote cannot be verified"


def test_evidence_rejection_records_its_reason(db):
    """'EVID' with no reason is a black box; the safety net firing must be auditable."""
    from app.db import one, tx
    cid = _seed(db)
    llm.FAKE.queue = [
        {"changes": [{"id": _cids[0], "label": "new_risk", "score": 5, "why": "Revenue will fall 20%.",
                      "quote": "a disruption has in the past and could in the future adversely affect"}]},
        {"ok": False, "reason": "the 20% figure does not appear in the quote"},
    ]
    with tx() as c:
        c.execute("delete from llm_cache")
        cm = one(c, "select * from comparisons where id=%s", cid)
        assert J.judge_comparison(c, cm)[0] == 0
        row = one(c, "select evidence_ok, evidence_reason, rank from judgments where change_id=%s", _cids[0])
        assert row["evidence_ok"] is False and row["rank"] is None
        assert "20%" in row["evidence_reason"]
