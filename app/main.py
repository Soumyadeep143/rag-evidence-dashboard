"""HTTP API for the retrieval evidence dashboard."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import answer as answer_mod
from . import db, retrieve
from .config import ANSWER_MODEL, CORPUS_LICENCE, CORPUS_NAME, EMBED_MODEL, THRESHOLD, TOP_K
from .embed import embed_query

app = FastAPI(title="Retrieval evidence dashboard", version="1.0.0")

# A demo visitor refreshing a question should not spend quota twice. Only
# successful answers are cached, so a failure is never replayed as an answer.
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
CACHE_TTL_SECONDS = 120
CACHE_MAX = 50


def _cache_get(key: str) -> dict | None:
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if not hit:
            return None
        stamped, payload = hit
        if time.time() - stamped > CACHE_TTL_SECONDS:
            _CACHE.pop(key, None)
            return None
        return payload


def _cache_put(key: str, payload: dict) -> None:
    with _CACHE_LOCK:
        if len(_CACHE) >= CACHE_MAX:
            oldest = min(_CACHE, key=lambda item: _CACHE[item][0])
            _CACHE.pop(oldest, None)
        _CACHE[key] = (time.time(), payload)


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    top_k: int | None = Field(default=None, ge=1, le=12)


@app.get("/health")
def health() -> dict:
    stats = {}
    error = None
    try:
        stats = db.corpus_stats()
    except Exception as exc:  # surfaced instead of hidden
        error = f"{type(exc).__name__}: {exc}"
    return {
        "status": "ok" if error is None else "degraded",
        "corpus": CORPUS_NAME,
        "licence": CORPUS_LICENCE,
        "documents": stats.get("documents"),
        "chunks": stats.get("chunks"),
        "embed_model": EMBED_MODEL,
        "answer_model": ANSWER_MODEL,
        "answer_enabled": bool(answer_mod.GROQ_API_KEY),
        "threshold": THRESHOLD,
        "top_k": TOP_K,
        "error": error,
    }


@app.get("/corpus")
def corpus() -> dict:
    with db.connection() as conn:
        rows = conn.execute(
            "select source_path, title, url, chunk_count from rag_documents order by source_path"
        ).fetchall()
    return {
        "corpus": CORPUS_NAME,
        "licence": CORPUS_LICENCE,
        "documents": [
            {"source_path": r[0], "title": r[1], "url": r[2], "chunks": int(r[3])} for r in rows
        ],
    }


@app.post("/ask")
def ask(payload: AskRequest) -> dict:
    question = payload.question.strip()
    top_k = payload.top_k or TOP_K
    started = time.perf_counter()
    try:
        vector = embed_query(question)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Embedding failed: {exc}") from exc
    embed_ms = int((time.perf_counter() - started) * 1000)

    search_started = time.perf_counter()
    try:
        with db.connection() as conn:
            hits = retrieve.search(conn, vector, top_k)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Retrieval failed: {exc}") from exc
    search_ms = int((time.perf_counter() - search_started) * 1000)

    best = hits[0]["similarity"] if hits else 0.0
    above = [hit for hit in hits if hit["similarity"] >= THRESHOLD]
    passages = [
        {
            "n": index,
            "document": hit["document"],
            "url": hit["url"],
            "source_path": hit["source_path"],
            "heading_path": hit["heading_path"],
            "similarity": round(hit["similarity"], 4),
            "char_start": hit["char_start"],
            "char_end": hit["char_end"],
            "text": hit["text"],
        }
        for index, hit in enumerate(above, start=1)
    ]

    result = {
        "question": question,
        "threshold": THRESHOLD,
        "top_k": top_k,
        "best_similarity": round(best, 4),
        "timings": {"embed_ms": embed_ms, "search_ms": search_ms, "answer_ms": 0},
        "passages": passages,
        "below_threshold": [
            {
                "document": hit["document"],
                "heading_path": hit["heading_path"],
                "similarity": round(hit["similarity"], 4),
                "url": hit["url"],
            }
            for hit in hits[len(above):]
        ],
    }

    if not above:
        result.update(
            {
                "status": "no_evidence",
                "answer": None,
                "citations": [],
                "note": (
                    f"Nothing in the corpus scored at or above the relevance threshold "
                    f"({THRESHOLD}). No answer was generated, because there is no evidence "
                    f"to support one. Best score was {round(best, 3)}."
                ),
            }
        )
        return result

    cache_key = question.lower()
    cached = _cache_get(cache_key)
    if cached is not None:
        result.update({**cached, "cached": True})
        result["timings"]["answer_ms"] = cached.get("answer_ms", 0)
        return result

    generated = answer_mod.generate(question, passages)
    result["timings"]["answer_ms"] = generated.get("answer_ms", 0)
    result.update(
        {
            "status": generated["status"],
            "answer": generated.get("answer"),
            "citations": generated.get("citations", []),
            "answer_model": generated.get("model"),
            "note": generated.get("note"),
            "retryable": generated.get("retryable", False),
        }
    )
    if generated["status"] == "answered":
        _cache_put(
            cache_key,
            {
                "status": result["status"],
                "answer": result["answer"],
                "citations": result["citations"],
                "answer_model": result.get("answer_model"),
                "answer_ms": result["timings"]["answer_ms"],
                "note": None,
                "retryable": False,
            },
        )
    return result


@app.post("/eval/run")
def eval_run() -> dict:
    """Execute the labelled eval now and store the measured result."""
    from evals.run_eval import run as run_eval  # imported lazily: pulls the embedder

    try:
        result = run_eval()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Eval run failed: {exc}") from exc
    result["started_at"] = result["started_at"].isoformat()
    result["finished_at"] = result["finished_at"].isoformat()
    return {"run": result}


@app.get("/eval/latest")
def eval_latest() -> dict:
    with db.connection() as conn:
        row = conn.execute(
            "select id, started_at, finished_at, retrieval_hit_rate, answer_correctness,"
            " cases_total, top_k, threshold, answer_model, embed_model, detail"
            " from rag_eval_runs order by id desc limit 1"
        ).fetchone()
    if not row:
        return {"run": None}
    return {
        "run": {
            "id": int(row[0]),
            "started_at": row[1].isoformat(),
            "finished_at": row[2].isoformat(),
            "retrieval_hit_rate": float(row[3]),
            "answer_correctness": float(row[4]),
            "cases_total": int(row[5]),
            "top_k": int(row[6]),
            "threshold": float(row[7]),
            "answer_model": row[8],
            "embed_model": row[9],
            "detail": row[10],
        }
    }
