"""Provider-agnostic chat wrapper. Groq by default; OpenAI-compatible, Anthropic and Ollama also work.
   LLM_PROVIDER=fake returns canned replies so tests never touch the network."""
import json
import logging
import os
import re
import random
import sys
import time
from collections import deque
from dataclasses import dataclass, field

import httpx

from app.cfg import cfg

# USD per 1M tokens (in, out). 0 = free tier or unknown; override with LLM_PRICE_IN/OUT.
# USD per 1M tokens (input, output). Verify against platform.claude.com/docs/en/about-claude/pricing
# before quoting a figure to anyone: these go stale, and app.cost prints whatever is here.
PRICES = {
    "openai/gpt-oss-20b": (0.10, 0.50),
    "openai/gpt-oss-120b": (0.15, 0.75),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-haiku-5-5": (1.00, 5.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-5-5": (5.00, 25.00),
}


@dataclass
class Reply:
    data: dict
    model: str
    tok_in: int = 0
    tok_out: int = 0
    usd: float = 0.0


@dataclass
class Fake:
    """Queue of dicts returned in order; set app.llm.FAKE for tests."""
    queue: list = field(default_factory=list)
    calls: list = field(default_factory=list)

    def next(self, payload):
        self.calls.append(payload)
        return self.queue.pop(0) if self.queue else {}


FAKE = Fake()
log = logging.getLogger("llm")


def _price(model, ti, to):
    pin, pout = PRICES.get(model, (cfg.llm_price_in, cfg.llm_price_out))
    return (ti * pin + to * pout) / 1_000_000


def _key(name, from_cfg):
    # .env is read by pydantic-settings, not injected into os.environ, so check cfg first
    return (from_cfg or os.getenv(name, "")).strip()


def _endpoint():
    p = cfg.llm_provider
    if p == "groq":
        return "https://api.groq.com/openai/v1/chat/completions", _key("GROQ_API_KEY", cfg.groq_api_key)
    if p == "ollama":
        return f"{cfg.llm_base_url or 'http://localhost:11434/v1'}/chat/completions", "ollama"
    if p == "anthropic":
        return "https://api.anthropic.com/v1/messages", _key("ANTHROPIC_API_KEY", cfg.anthropic_api_key)
    return f"{cfg.llm_base_url or 'https://api.openai.com/v1'}/chat/completions", _key("OPENAI_API_KEY", cfg.openai_api_key)


def _need_key(key):
    if not key:
        raise RuntimeError(
            f"no API key for provider '{cfg.llm_provider}'. Put it in .env as "
            f"{cfg.llm_provider.upper()}_API_KEY=... (no quotes, no spaces) and re-run.")


def ask(system, user, schema, model=None, strict=True, tries=4):
    """Return a Reply whose .data matches `schema` (a JSON Schema object)."""
    model = model or cfg.llm_model_cheap
    if cfg.llm_provider == "fake":
        return Reply(FAKE.next({"system": system, "user": user, "model": model}), model, 0, 0, 0.0)

    url, key = _endpoint()
    _need_key(key)

    if cfg.llm_provider == "anthropic":
        # tool use gives a guaranteed shape; asking for JSON in prose does not
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        body = {"model": model, "max_tokens": cfg.llm_max_tokens, "system": system,
                "messages": [{"role": "user", "content": user}],
                "tools": [{"name": "emit", "description": "Return the result.", "input_schema": schema}],
                "tool_choice": {"type": "tool", "name": "emit"}}
    else:
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        fmt = ({"type": "json_schema", "json_schema": {"name": "out", "strict": strict, "schema": schema}}
               if cfg.llm_strict_json else {"type": "json_object"})
        body = {"model": model, "temperature": 0, "response_format": fmt,
                "max_tokens": cfg.llm_max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if cfg.llm_reasoning and re.search(r"gpt-oss|qwen3|deepseek-r", model):
            body["reasoning_effort"] = cfg.llm_reasoning

    want = _est(system, user)
    last = None
    for i in range(tries):
        try:
            tpm.take(want)
            r = httpx.post(url, headers=headers, json=body, timeout=180)
            if r.status_code in (429, 500, 502, 503, 529):
                ra = r.headers.get("retry-after")
                nap = float(ra) if ra and ra.replace(".", "", 1).isdigit() else min(60, 2 ** i + random.random())
                log.info("%s from provider; waiting %.0fs", r.status_code, nap)
                tpm.refund(want)
                time.sleep(nap)
                last = f"{r.status_code} {r.text[:200]}"
                continue
            r.raise_for_status()
            j = r.json()
            if cfg.llm_provider == "anthropic":
                u = j.get("usage") or {}
                ti, to = u.get("input_tokens", 0), u.get("output_tokens", 0)
                blocks = j.get("content") or []
                tool = next((b for b in blocks if b.get("type") == "tool_use"), None)
                if tool is not None:
                    tpm.settle(want, ti + to)
                    return Reply(tool["input"], model, ti, to, _price(model, ti, to))
                txt = next((b.get("text", "") for b in blocks if b.get("type") == "text"), "")
            else:
                txt = j["choices"][0]["message"]["content"]
                u = j.get("usage") or {}
                ti, to = u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
            tpm.settle(want, ti + to)
            return Reply(_parse(txt), model, ti, to, _price(model, ti, to))
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 400:
                txt = e.response.text
                # constrained decoding can fail on a long batch; plain JSON mode usually still works
                # some models accept tools but not a forced tool_choice; asking nicely still works
                if "tool_choice" in txt and body.get("tool_choice", {}).get("type") == "tool":
                    log.info("%s does not support a forced tool call; asking for it instead", model)
                    body["tool_choice"] = {"type": "auto"}
                    body["system"] = system + "\n\nCall the `emit` tool with your answer. Do not reply with prose."
                    tpm.refund(want)
                    continue
                if "json_validate_failed" in txt and body.get("response_format", {}).get("type") == "json_schema":
                    log.info("%s could not satisfy the strict schema; retrying in plain JSON mode", model)
                    body["response_format"] = {"type": "json_object"}
                    body["messages"][0]["content"] = system + "\n\nReturn ONLY a JSON object matching this schema:\n" + json.dumps(schema)
                    tpm.refund(want)   # the rejected call produced no output
                    continue
                raise RuntimeError(f"{model} rejected the request: {txt[:300]}") from e
            last = str(e)
            time.sleep(min(60, 2 ** i + random.random()))
        except Exception as e:
            last = str(e)
            time.sleep(min(30, 2 ** i + random.random()))
    raise RuntimeError(f"LLM call failed after {tries} tries: {last}")


class TPM:
    """Free tiers cap tokens per minute, not just requests. Spend from a rolling 60s budget
    and wait when the next call would not fit, instead of firing and eating 429s."""

    def __init__(self, limit):
        self.limit = limit
        self.spent = deque()  # (when, tokens)

    def _drop(self, now):
        while self.spent and now - self.spent[0][0] > 60:
            self.spent.popleft()

    def take(self, want):
        if self.limit <= 0:
            return
        want = min(want, self.limit)
        while True:
            now = time.monotonic()
            self._drop(now)
            used = sum(t for _, t in self.spent)
            if used + want <= self.limit:
                self.spent.append((now, want))
                return
            nap = max(0.5, 61 - (now - self.spent[0][0]))
            log.info("token budget full (%d/%d used), waiting %.0fs", used, self.limit, nap)
            time.sleep(nap)

    def refund(self, want):
        if self.spent and self.spent[-1][1] == want:
            self.spent.pop()

    def settle(self, want, actual):
        if self.spent and actual:
            w, t = self.spent[-1]
            self.spent[-1] = (w, max(t, actual))


tpm = TPM(cfg.llm_tpm)


def _est(*parts):
    return sum(len(p) for p in parts) // 4 + cfg.llm_est_out


def _parse(txt):
    txt = txt.strip()
    if txt.startswith("```"):
        txt = txt.split("```")[1].removeprefix("json").strip()
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        a, b = txt.find("{"), txt.rfind("}")
        if a >= 0 and b > a:
            return json.loads(txt[a:b + 1])
        raise


def models():
    """List model ids the provider currently serves."""
    url, key = _endpoint()
    _need_key(key)
    if cfg.llm_provider == "anthropic":
        r = httpx.get("https://api.anthropic.com/v1/models?limit=100",
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=60)
    else:
        r = httpx.get(url.replace("/chat/completions", "/models"),
                      headers={"Authorization": f"Bearer {key}"}, timeout=60)
    r.raise_for_status()
    return sorted(m["id"] for m in r.json().get("data", []))


def probe(model):
    """One tiny real call, to prove the model can return the shape judge.py needs."""
    schema = {"type": "object", "additionalProperties": False, "required": ["changes"],
              "properties": {"changes": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False, "required": ["id", "label", "quote"],
                  "properties": {"id": {"type": "integer"},
                                 "label": {"type": "string", "enum": ["new_risk", "other"]},
                                 "quote": {"type": "string"}}}}}}
    t0 = time.time()
    r = ask("Classify the change. Copy `quote` verbatim from the text.",
            "--- change id=1 kind=added\nTEXT: The Company has received a subpoena from a regulator "
            "regarding its marketing practices, and an adverse outcome could result in fines.",
            schema, model=model)
    got = (r.data.get("changes") or [{}])[0]
    ok = got.get("label") in ("new_risk", "other") and got.get("quote")
    print(f"  {model:28} {'ok' if ok else 'BAD SHAPE'}  {time.time()-t0:.1f}s  "
          f"{r.tok_in}+{r.tok_out} tok  ${r.usd:.5f}")
    if got:
        print(f"      label={got.get('label')!r} quote={str(got.get('quote'))[:70]!r}")
    return bool(ok)


if __name__ == "__main__":
    if "--probe" in sys.argv:
        print(f"provider={cfg.llm_provider} reasoning={cfg.llm_reasoning} "
              f"max_tokens={cfg.llm_max_tokens} tpm={cfg.llm_tpm}\n")
        bad = 0
        for m in (cfg.llm_model_cheap, cfg.llm_model_main):
            try:
                bad += not probe(m)
            except Exception as e:
                bad += 1
                print(f"  {m:28} FAILED  {str(e)[:200]}")
        raise SystemExit(1 if bad else 0)
    try:
        ids = models()
    except RuntimeError as e:
        print(e)
        raise SystemExit(1)
    except Exception as e:
        print(f"could not reach {cfg.llm_provider}: {e}")
        raise SystemExit(1)
    print(f"{len(ids)} models visible to this key:\n")
    print("\n".join("  " + i for i in ids))
    for want, label in ((cfg.llm_model_cheap, "LLM_MODEL_CHEAP"), (cfg.llm_model_main, "LLM_MODEL_MAIN")):
        mark = "ok " if want in ids else "MISSING -"
        print(f"\n{mark} {label}={want}" + ("" if want in ids else " set this to one of the ids above in .env"))
