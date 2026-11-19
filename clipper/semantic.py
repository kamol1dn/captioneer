"""Find a moment by what it is about, not by the words it used.

``transcript.search`` matches a word or a regex. That finds "Stripe"; it cannot
find "where do they disagree about money", and on an Uzbek episode it cannot be
asked anything in English at all. Reading the transcript page by page was the
only other way in.

Here the transcript is cut into ~20 s windows (utterances split on 0.6 s pauses
and are too short to carry a topic), each window is embedded once, and a query
is ranked against them two ways:

* **meaning** — cosine similarity of multilingual sentence embeddings, which is
  what crosses languages;
* **words** — a small tf-idf over the same windows, which is what nails a name.

The two rankings are fused (reciprocal rank), with the word half weighted by how
many of the query's words occur in the transcript at all: an English question
asked of an Uzbek episode shares almost none, and a keyword ranking of nothing
is noise that drags the fused result down.

Measured on 17 shipped episodes, query = a clip's published title, hit = a
window inside that clip (top-5 / top-1):

    keyword only        English 0.95 / 0.74   Uzbek 0.87 / 0.53   English->Uzbek 0.28 / 0.17
    embedding only      English 0.97 / 0.82   Uzbek 0.81 / 0.57   English->Uzbek 0.74 / 0.57
    fused (this file)   English 0.98 / 0.88   Uzbek 0.89 / 0.68   English->Uzbek 0.74 / 0.55

Titles reuse the transcript's names, which flatters the keyword side; a
descriptive query leans further on the embeddings.

The model is ``intfloat/multilingual-e5-base`` (~1.1 GB), loaded with
``transformers`` alone and kept in ``data/models`` (``CAPTIONEER_MODELS``
overrides), not the user-wide Hugging Face cache. It runs on the CPU by default
— a 46-minute episode indexes in ~17 s — so it never competes with a
transcription or a render for the GPU; ``CAPTIONEER_EMBED_DEVICE=cuda`` moves it.
The MCP server and the ingest job never load it themselves: they go through
``run_out_of_process``, a child interpreter that answers and exits.

The index (``transcript.embeddings.npz``) is keyed to the transcript's content:
a re-ingest or a ``retime`` changes the utterances, and the next search rebuilds
it. Nothing needs to remember to invalidate it.
"""
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from . import transcript as transcript_mod

MODEL = "intfloat/multilingual-e5-base"
WINDOW_SEC = 20.0
INDEX_VERSION = 1
FILE = "transcript.embeddings.npz"
_RRF_K = 60
# Below this share of query words found in the transcript, keywords are noise.
_MIN_COVERAGE = 0.5

_FILLER = re.compile(r"\s*\[[a-z_]+\]\s*")
_WORD = re.compile(r"[\w'‘’ʻʼ]+")

_model = None          # (tokenizer, model, device)


def models_dir() -> Path:
    env = os.environ.get("CAPTIONEER_MODELS")
    return Path(env) if env else Path(__file__).resolve().parent.parent / "data" / "models"


# ── windows ──────────────────────────────────────────────────────────────────

def windows(utterances, win: float = WINDOW_SEC) -> List[Tuple[int, int]]:
    """(first, last) utterance index of each window, half-overlapping.

    A window grows from one utterance until it spans ``win`` seconds; the next
    starts about half a window later, so a moment that straddles one window's
    edge sits whole inside its neighbour.
    """
    out: List[Tuple[int, int]] = []
    i, n = 0, len(utterances)
    while i < n:
        j = i
        while j + 1 < n and utterances[j].end - utterances[i].start < win:
            j += 1
        out.append((i, j))
        if j == n - 1:
            break
        k = i
        while k < j and utterances[k].end - utterances[i].start < win / 2:
            k += 1
        i = max(k, i + 1)
    return out


def window_text(utterances, span: Tuple[int, int]) -> str:
    a, b = span
    return _FILLER.sub(" ", " ".join(u.text for u in utterances[a:b + 1])).strip()


def signature(utterances) -> str:
    """Changes whenever the transcript's text or timing does."""
    h = hashlib.sha1()
    h.update(f"{INDEX_VERSION}|{MODEL}|{WINDOW_SEC}|".encode())
    for u in utterances:
        h.update(f"{u.start:.2f}|{u.end:.2f}|{u.text}\n".encode("utf-8"))
    return h.hexdigest()


# ── embedding ────────────────────────────────────────────────────────────────

def _load_model():
    global _model
    if _model is not None:
        return _model
    from transformers import AutoModel, AutoTokenizer

    device = os.environ.get("CAPTIONEER_EMBED_DEVICE", "cpu")
    cache = str(models_dir())
    try:      # no network round trip once the weights are on disk
        tok = AutoTokenizer.from_pretrained(MODEL, cache_dir=cache, local_files_only=True)
        model = AutoModel.from_pretrained(MODEL, cache_dir=cache, local_files_only=True)
    except Exception:
        tok = AutoTokenizer.from_pretrained(MODEL, cache_dir=cache)
        model = AutoModel.from_pretrained(MODEL, cache_dir=cache)
    model = model.to(device).eval()
    if device != "cpu":
        model = model.half()
    _model = (tok, model, device)
    return _model


def release_model() -> None:
    """Drop the model (about 1 GB of RAM); the next search loads it again."""
    global _model
    _model = None


def embed(texts: List[str], query: bool = False, batch: int = 16) -> np.ndarray:
    """Unit vectors, one row per text. e5 wants its two prefixes."""
    import torch

    tok, model, device = _load_model()
    prefix = "query: " if query else "passage: "
    rows = []
    with torch.inference_mode():
        for i in range(0, len(texts), batch):
            b = tok([prefix + t for t in texts[i:i + batch]], padding=True,
                    truncation=True, max_length=512, return_tensors="pt").to(device)
            h = model(**b).last_hidden_state
            mask = b["attention_mask"].unsqueeze(-1).to(h.dtype)
            v = (h * mask).sum(1) / mask.sum(1)
            rows.append(torch.nn.functional.normalize(v.float(), dim=-1).cpu().numpy())
    return np.concatenate(rows) if rows else np.zeros((0, 768), dtype=np.float32)


# ── the index ────────────────────────────────────────────────────────────────

def index_path(project) -> Path:
    return project.dir / FILE


def build(project, utterances=None, force: bool = False) -> dict:
    """Embed the project's transcript windows and save them. Skips the work when
    the saved index already matches the transcript."""
    utterances = utterances if utterances is not None else transcript_mod.load_utterances(project)
    if not utterances:
        raise ValueError("no transcript — run ingest first")
    sig = signature(utterances)
    path = index_path(project)
    if not force and _saved_signature(path) == sig:
        with np.load(path) as z:
            return {"built": False, "windows": int(z["spans"].shape[0]),
                    "path": str(path)}
    spans = windows(utterances)
    vectors = embed([window_text(utterances, s) for s in spans])
    tmp = path.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, vectors=vectors.astype(np.float16),
                        spans=np.array(spans, dtype=np.int32),
                        meta=np.array(json.dumps({"signature": sig, "model": MODEL,
                                                  "window_sec": WINDOW_SEC})))
    os.replace(tmp, path)
    return {"built": True, "windows": len(spans), "path": str(path)}


def _saved_signature(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    try:
        with np.load(path) as z:
            return json.loads(str(z["meta"])).get("signature")
    except Exception:
        return None


def _load_index(project, utterances) -> Tuple[np.ndarray, List[Tuple[int, int]]]:
    path = index_path(project)
    if _saved_signature(path) != signature(utterances):
        build(project, utterances)
    with np.load(path) as z:
        return z["vectors"].astype(np.float32), [tuple(int(v) for v in s) for s in z["spans"]]


# ── ranking ──────────────────────────────────────────────────────────────────

def _terms(text: str) -> List[str]:
    return [w for w in _WORD.findall(text.lower()) if len(w) > 1]


def keyword_scores(query: str, docs: List[str]) -> Tuple[np.ndarray, float]:
    """(tf-idf score per doc, share of the query's words found in any doc)."""
    toks = [_terms(d) for d in docs]
    df: Dict[str, int] = {}
    for d in toks:
        for w in set(d):
            df[w] = df.get(w, 0) + 1
    n = len(docs)
    q = set(_terms(query))
    scores = np.zeros(n, dtype=np.float32)
    for i, d in enumerate(toks):
        if not d:
            continue
        tf: Dict[str, int] = {}
        for w in d:
            if w in q:
                tf[w] = tf.get(w, 0) + 1
        scores[i] = sum(c / (len(d) + 20.0) * math.log(1 + n / (1 + df[w]))
                        for w, c in tf.items())
    coverage = (sum(1 for w in q if w in df) / len(q)) if q else 0.0
    return scores, coverage


def fuse(semantic: np.ndarray, keyword: np.ndarray, coverage: float) -> np.ndarray:
    """Reciprocal-rank fusion; the keyword half counts only when the query's
    words are in the transcript."""
    weight = coverage if coverage >= _MIN_COVERAGE else 0.0
    score = np.zeros(len(semantic), dtype=np.float64)
    for rank, i in enumerate(np.argsort(-semantic)):
        score[i] += 1.0 / (_RRF_K + rank + 1)
    if weight:
        order = np.argsort(-keyword)
        for rank, i in enumerate(order):
            if keyword[i] <= 0:
                break
            score[i] += weight / (_RRF_K + rank + 1)
    return score


def rank(query: str, vectors: np.ndarray, docs: List[str]) -> Tuple[np.ndarray, np.ndarray, float]:
    """(window order best first, cosine per window, keyword coverage)."""
    cos = vectors @ embed([query], query=True)[0]
    kw, coverage = keyword_scores(query, docs)
    return np.argsort(-fuse(cos, kw, coverage)), cos, coverage


def search(project, query: str, k: int = 8) -> dict:
    """The ``k`` stretches of the episode most about ``query``.

    Overlapping windows are folded into the best one, so eight hits are eight
    different places. Each hit is where to read next, not a cut: take its range
    to ``get_transcript`` / ``get_words``.
    """
    if not query.strip():
        raise ValueError("empty query")
    utterances = transcript_mod.load_utterances(project)
    if not utterances:
        raise ValueError("no transcript — run ingest first")
    vectors, spans = _load_index(project, utterances)
    docs = [window_text(utterances, s) for s in spans]
    order, cos, coverage = rank(query, vectors, docs)

    hits: List[dict] = []
    taken: List[Tuple[float, float]] = []
    for i in order:
        a, b = spans[i]
        start, end = utterances[a].start, utterances[b].end
        if any(min(end, e) - max(start, s) > 0.5 * (end - start) for s, e in taken):
            continue
        taken.append((start, end))
        speakers: List[str] = []
        for u in utterances[a:b + 1]:
            if u.speaker and u.speaker not in speakers:
                speakers.append(u.speaker)
        text = docs[i]
        hits.append({"start": round(start, 2), "end": round(end, 2),
                     "at": transcript_mod._fmt_t(start),
                     "similarity": round(float(cos[i]), 3),
                     "speakers": speakers,
                     "text": text if len(text) <= 260 else text[:257].rstrip() + "..."})
        if len(hits) >= k:
            break
    return {"query": query, "hits": hits,
            "keyword_weight": round(coverage if coverage >= _MIN_COVERAGE else 0.0, 2),
            "windows": len(spans)}


# ── out of process ───────────────────────────────────────────────────────────

def run_out_of_process(project, query: str = "", k: int = 8, build_only: bool = False,
                       force: bool = False, timeout: float = 900.0) -> dict:
    """``search`` or ``build`` in a child interpreter; what the MCP server and
    the ingest job call.

    A long-lived stdio server is the wrong place to load torch: one OpenMP clash
    there has already parked an ingest thread for good, and the model would sit
    in its memory for the life of the session. The child loads it, answers and
    exits (a few seconds of start-up per call). No inherited stdio, for the
    reason ``ingest._transcribe_out_of_process`` gives; chatter goes to a log
    beside the index.
    """
    fd, name = tempfile.mkstemp(prefix="semantic_", suffix=".json")
    os.close(fd)               # Windows won't let the child write or us unlink otherwise
    out = Path(name)
    log_path = project.dir / "transcript.embeddings.log"
    cmd = [sys.executable, "-m", "clipper._semantic_worker",
           "--project", project.id, "--out", str(out)]
    cmd += ["--build"] + (["--force"] if force else []) if build_only else \
           ["--query", query, "-k", str(int(k))]
    try:
        with open(log_path, "w", encoding="utf-8") as log:
            proc = subprocess.run(
                cmd, cwd=str(Path(__file__).resolve().parent.parent),
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                timeout=timeout)
        if proc.returncode != 0:
            tail = ""
            try:
                tail = log_path.read_text(encoding="utf-8", errors="ignore")[-1500:]
            except OSError:
                pass
            raise RuntimeError(f"semantic search failed (exit {proc.returncode}); "
                               f"see {log_path}\n{tail}")
        return json.loads(out.read_text(encoding="utf-8"))
    finally:
        out.unlink(missing_ok=True)
