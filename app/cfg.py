from pydantic_settings import BaseSettings, SettingsConfigDict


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


cfg = Cfg()
