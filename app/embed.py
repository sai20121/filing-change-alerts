import hashlib
import re

import numpy as np

from app.cfg import cfg

DIM = 384
_m = None


def model():
    global _m
    if _m is None:
        from sentence_transformers import SentenceTransformer

        _m = SentenceTransformer(cfg.emb_model)
    return _m


def _hash_vec(t):
    # offline fallback: hashed unigrams + bigrams. Only for tests / no-network demos.
    w = re.findall(r"[a-z0-9]+", t.lower())
    v = np.zeros(DIM, dtype=np.float32)
    for tok in w + [a + " " + b for a, b in zip(w, w[1:])]:
        d = hashlib.md5(tok.encode()).digest()
        v[int.from_bytes(d[:4], "little") % DIM] += 1 if d[4] & 1 else -1
    n = np.linalg.norm(v)
    return v / n if n else v


def embed(texts, bs=64):
    if not texts:
        return np.zeros((0, DIM), dtype=np.float32)
    if cfg.emb_backend == "hash":
        return np.stack([_hash_vec(t) for t in texts])
    v = model().encode(texts, batch_size=bs, normalize_embeddings=True, show_progress_bar=False)
    return np.asarray(v, dtype=np.float32)


def vec(v):
    return v.to_numpy() if hasattr(v, "to_numpy") else np.asarray(v, dtype=np.float32)


def model_name():
    return "hash-v1" if cfg.emb_backend == "hash" else cfg.emb_model


def embed_section(c, section_id):
    """Embed paras of one section, reusing vectors for hashes already embedded with the same model."""
    rows = c.execute("select id, text, hash from paras where section_id=%s and emb is null order by idx", (section_id,)).fetchall()
    if not rows:
        return 0
    hs = list({r["hash"] for r in rows})
    known = {r["hash"]: vec(r["emb"]) for r in c.execute(
        "select distinct on (hash) hash, emb from paras where hash = any(%s) and emb is not null and emb_model=%s", (hs, model_name()))}
    todo = [r for r in rows if r["hash"] not in known]
    seen = set()
    todo = [r for r in todo if not (r["hash"] in seen or seen.add(r["hash"]))]
    for r, v in zip(todo, embed([r["text"] for r in todo])):
        known[r["hash"]] = v
    for r in rows:
        c.execute("update paras set emb=%s, emb_model=%s where id=%s", (known[r["hash"]], model_name(), r["id"]))
    return len(todo)
