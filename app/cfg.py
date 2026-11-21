from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROVIDERS = ("anthropic", "groq", "openai", "ollama", "fake")


class Cfg(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    db_url: str = "postgresql://fca:fca@localhost:5432/fca"
    sec_ua: str = "FilingAlerts dev@example.com"
    sec_rps: float = 6.0
    poll_minutes: int = 10
    sim_hi: float = 0.92
    sim_lo: float = 0.60
    lex_w: float = 0.35  # weight of leading-token overlap when pairing paragraphs
    min_para_chars: int = 40
    emb_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    emb_backend: str = "st"  # st | hash (offline fallback for tests)
    cache_dir: str = ".cache/edgar"
    out_dir: str = "out"
    dry_run: bool = True

    # LLM (phase 2). groq | openai | anthropic | ollama | fake
    llm_provider: str = "anthropic"
    llm_model_cheap: str = "claude-haiku-5-5"      # bulk classification
    llm_model_main: str = "claude-sonnet-5-5"      # evidence check on the few that survive
    llm_base_url: str = ""
    groq_api_key: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    llm_strict_json: bool = True
    llm_batch: int = 12            # Anthropic limits are far higher than Groq's free tier
    llm_max_chars: int = 1400      # per side of a change, sent to the model
    llm_max_tokens: int = 4000     # gpt-oss spends invisible reasoning tokens first; too low = empty output
    llm_est_out: int = 1200        # realistic output cost for the TPM budget (max_tokens is a ceiling, not a spend)
    llm_reasoning: str = "low"
    alert_min_score: int = 4       # graded on real Apple filings: score 4 was 4/4 useful, score <=3 was 2/8
    alert_event_min_score: int = 3  # a court ruling or fine is never routine, even scored 3
    alert_max: int = 5             # a dense 10-K can carry more than three; a quiet 10-Q often carries none
    alert_dedup_sim: float = 0.90  # two alerts this alike say the same thing twice; keep the stronger
    llm_cache: bool = True         # reuse answers for text already judged by the same model+prompt
    llm_tpm: int = 0               # tokens-per-minute budget; 0 = no client throttle (set 8000 for Groq free tier)
    llm_price_in: float = 0.0      # USD per 1M tokens when the model is not in llm.PRICES
    llm_price_out: float = 0.0
    verbose_libs: bool = False  # True to see edgartools' own section-detection chatter


    @field_validator("llm_provider", "llm_model_cheap", "llm_model_main", "anthropic_api_key",
                     "groq_api_key", "openai_api_key", mode="before")
    @classmethod
    def _unpaste(cls, v, info):
        # tolerate "LLM_PROVIDER=LLM_PROVIDER=anthropic" and quoted values: common .env paste slips
        if isinstance(v, str):
            v = v.strip().strip('"').strip("'")
            pre = info.field_name.upper() + "="
            while v.upper().startswith(pre):
                v = v[len(pre):].strip()
        return v

    @field_validator("llm_provider")
    @classmethod
    def _known(cls, v):
        v = v.lower()
        if v not in PROVIDERS:
            raise ValueError(f"LLM_PROVIDER={v!r} is not one of {', '.join(PROVIDERS)}")
        return v


cfg = Cfg()
