"""HTTP API for the retrieval evidence dashboard."""
from __future__ import annotations

import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import answer as answer_mod
from . import corpus as corpus_mod
from . import db, retrieve
from .config import (
    ANSWER_MODEL,
    CHUNK_MAX,
    CHUNK_MIN,
    CHUNK_OVERLAP,
    CHUNK_TARGET,
    CORPUS_LICENCE,
    CORPUS_NAME,
    EMBED_MODEL,
    EMBED_VERSION,
    THRESHOLD,
    TOP_K,
)
from .embed import embed_query


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        db.init_schema()
        corpus_mod.ensure_default_collection()
        corpus_mod.adopt_orphan_documents()
    except Exception as exc:  # the service still starts and /health reports it
        print(f"startup schema step failed: {type(exc).__name__}: {exc}", flush=True)
    yield


app = FastAPI(title="Retrieval evidence dashboard", version="1.1.0", lifespan=lifespan)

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
    retrieve_only: bool = Field(
        default=False, description="Return the retrieved passages and skip answer generation."
    )


class UploadRequest(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    text: str = Field(min_length=40)
    collection: str | None = Field(default=None, max_length=80)
    source_path: str | None = Field(default=None, max_length=300)
    licence: str | None = Field(default=None, max_length=120)
    url: str | None = Field(default=None, max_length=500)


class CollectionRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=300)
    licence: str = Field(default="", max_length=120)


def _database_error(exc: Exception) -> HTTPException:
    """Connectivity is a 503 the visitor can retry; a broken query is our defect."""
    import psycopg

    print(f"corpus query failed: {type(exc).__name__}: {exc}", flush=True)
    if isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError)):
        return HTTPException(
            status_code=503,
            detail={
                "error": "database_unavailable",
                "message": "The corpus database is not reachable right now, so nothing can be retrieved.",
            },
        )
    return HTTPException(
        status_code=500,
        detail={
            "error": "corpus_query_failed",
            "message": "The corpus query failed inside the service. This is a defect here, not a problem with your request.",
        },
    )


@app.get("/health")
def health() -> dict:
    stats: dict = {}
    error = None
    try:
        stats = db.corpus_stats()
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    return {
        "status": "ok" if error is None else "degraded",
        "corpus": CORPUS_NAME,
        "licence": CORPUS_LICENCE,
        "documents": stats.get("documents"),
        "chunks": stats.get("chunks"),
        "embed_model": EMBED_MODEL,
        "embed_version": EMBED_VERSION,
        "answer_model": ANSWER_MODEL,
        "answer_enabled": bool(answer_mod.GROQ_API_KEY),
        "threshold": THRESHOLD,
        "top_k": TOP_K,
        "error": error,
    }


@app.get("/config")
def retrieval_config() -> dict:
    stats: dict = {}
    try:
        stats = db.corpus_stats()
    except Exception:
        stats = {}
    return {
        "threshold": THRESHOLD,
        "top_k": TOP_K,
        "embedding": {
            "model": EMBED_MODEL,
            "version": EMBED_VERSION,
            "dimensions": 384,
            "runtime": "fastembed ONNX, CPU",
        },
        "chunking": {
            "strategy": "markdown headings, then paragraph windows",
            "target_chars": CHUNK_TARGET,
            "max_chars": CHUNK_MAX,
            "min_chars": CHUNK_MIN,
            "overlap_chars": CHUNK_OVERLAP,
            "short_sections": "folded into the previous chunk",
        },
        "answer": {
            "model": ANSWER_MODEL,
            "enabled": bool(answer_mod.GROQ_API_KEY),
            "temperature": 0,
            "max_tokens": 700,
        },
        "corpus": {"documents": stats.get("documents"), "chunks": stats.get("chunks")},
    }


@app.get("/corpus")
def corpus() -> dict:
    try:
        documents = corpus_mod.list_documents()
    except Exception as exc:
        raise _database_error(exc) from exc
    return {
        "corpus": CORPUS_NAME,
        "licence": CORPUS_LICENCE,
        "documents": [
            {
                "id": document["id"],
                "collection": document["collection"],
                "source_path": document["source_path"],
                "title": document["title"],
                "url": document["url"],
                "chunks": document["chunks"],
                "status": document["status"],
            }
            for document in documents
        ],
    }


@app.get("/collections")
def collections() -> dict:
    try:
        return {"collections": corpus_mod.list_collections()}
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/collections")
def create_collection(payload: CollectionRequest) -> dict:
    try:
        return {"collection": corpus_mod.ensure_default_collection(payload.name)}
    except Exception as exc:
        raise _database_error(exc) from exc


@app.get("/documents")
def documents(collection: str | None = None) -> dict:
    try:
        return {"documents": corpus_mod.list_documents(collection)}
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/documents")
def upload_document(payload: UploadRequest) -> dict:
    try:
        return corpus_mod.upload_document(payload.model_dump())
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.delete("/documents/{document_id}")
def delete_document(document_id: int) -> dict:
    try:
        return corpus_mod.delete_document(document_id)
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/documents/{document_id}/reindex")
def reindex_document(document_id: int) -> dict:
    try:
        return corpus_mod.reindex_document(document_id)
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.get("/maintenance/consistency")
def consistency() -> dict:
    try:
        return corpus_mod.consistency_check()
    except Exception as exc:
        raise _database_error(exc) from exc


@app.get("/queries")
def queries(limit: int = 20) -> dict:
    try:
        return {"queries": corpus_mod.recent_queries(max(1, min(limit, 100)))}
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/ask")
def ask(payload: AskRequest) -> dict:
    question = payload.question.strip()
    top_k = payload.top_k or TOP_K
    trace_id = uuid.uuid4().hex[:12]
    started = time.perf_counter()
    try:
        vector = embed_query(question)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail={"error": "embedding_unavailable", "message": f"Embedding failed: {exc}"}
        ) from exc
    embed_ms = int((time.perf_counter() - started) * 1000)

    search_started = time.perf_counter()
    try:
        with db.connection() as conn:
            hits = retrieve.search(conn, vector, top_k)
    except Exception as exc:
        raise _database_error(exc) from exc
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
        "trace_id": trace_id,
        "operation": "retrieval_only" if payload.retrieve_only else "answer_generation",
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

    def log(status: str, answer_ms: int = 0) -> None:
        try:
            corpus_mod.record_query(
                {
                    "trace_id": trace_id,
                    "question": question,
                    "operation": result["operation"],
                    "status": status,
                    "top_source": passages[0]["source_path"] if passages else None,
                    "best_similarity": round(best, 4),
                    "passage_count": len(passages),
                    "embed_ms": embed_ms,
                    "search_ms": search_ms,
                    "answer_ms": answer_ms,
                }
            )
        except Exception as exc:
            print(f"query log write failed: {type(exc).__name__}: {exc}", flush=True)

    if not above:
        result.update(
            {
                "status": "no_evidence",
                "answer": None,
                "citations": [],
                "note": (
                    f"Nothing in the corpus scored at or above the relevance threshold ({THRESHOLD}). "
                    "No answer was generated, because there is no evidence to support one. "
                    f"Best score was {round(best, 3)}."
                ),
            }
        )
        log("no_evidence")
        return result

    if payload.retrieve_only:
        result.update(
            {
                "status": "retrieved",
                "answer": None,
                "citations": [],
                "note": "Retrieval only: the answer model was not called for this request.",
            }
        )
        log("retrieved")
        return result

    cache_key = question.lower()
    cached = _cache_get(cache_key)
    if cached is not None:
        result.update({**cached, "cached": True})
        result["timings"]["answer_ms"] = cached.get("answer_ms", 0)
        log(cached["status"], cached.get("answer_ms", 0))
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
    log(result["status"], result["timings"]["answer_ms"])
    return result


_EVAL_STATE = {"running": False, "started_at": None, "error": None}
_EVAL_LOCK = threading.Lock()


def _run_eval_in_background() -> None:
    from evals.run_eval import run as run_eval

    try:
        result = run_eval()
        print(f"eval run {result.get('id')} finished: hit {result['retrieval_hit_rate']:.2f}", flush=True)
    except Exception as exc:
        with _EVAL_LOCK:
            _EVAL_STATE["error"] = f"{type(exc).__name__}: {exc}"
        print(f"eval run failed: {type(exc).__name__}: {exc}", flush=True)
    finally:
        with _EVAL_LOCK:
            _EVAL_STATE["running"] = False


@app.post("/eval/run")
def eval_run() -> dict:
    """Start an eval run and return at once; the proxy in front of this service
    times out long before ten model calls finish, so the work happens in a thread
    and the dashboard polls /eval/latest for the result."""
    with _EVAL_LOCK:
        if _EVAL_STATE["running"]:
            raise HTTPException(
                status_code=409,
                detail={"error": "eval_already_running", "message": "An eval run is already in progress."},
            )
        _EVAL_STATE.update({"running": True, "started_at": datetime.now(timezone.utc).isoformat(), "error": None})
    threading.Thread(target=_run_eval_in_background, daemon=True).start()
    return {"started": True, "started_at": _EVAL_STATE["started_at"]}


@app.get("/eval/latest")
def eval_latest() -> dict:
    state = {"running": _EVAL_STATE["running"], "started_at": _EVAL_STATE["started_at"], "error": _EVAL_STATE["error"]}
    with db.connection() as conn:
        row = conn.execute(
            "select id, started_at, finished_at, retrieval_hit_rate, answer_correctness,"
            " cases_total, top_k, threshold, answer_model, embed_model, detail"
            " from rag_eval_runs order by id desc limit 1"
        ).fetchone()
    if not row:
        return {"run": None, **state}
    return {
        "state": state,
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
