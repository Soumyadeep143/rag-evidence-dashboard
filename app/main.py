"""HTTP API for the retrieval evidence dashboard."""
from __future__ import annotations

import hmac
import json
import os
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse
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
    RETRIEVAL_MODE,
    THRESHOLD,
    TOP_K,
    UPLOAD_MAX_BYTES,
    WRITE_RATE_LIMIT,
    WRITE_TOKEN,
)
from .embed import embed_query


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        db.init_schema()
        corpus_mod.ensure_default_collection()
        corpus_mod.adopt_orphan_documents()
        interrupted = corpus_mod.close_interrupted_eval_runs()
        if interrupted:
            print(f"marked {interrupted} eval run(s) interrupted by a restart", flush=True)
        closed = corpus_mod.fail_stuck_processing()
        if closed:
            print(f"closed {closed} ingestion(s) left in processing by an interrupted request", flush=True)
        # A document that failed ingestion stays failed with no chunks, and the re-index route
        # refuses the shared corpus, so nothing else would ever repair it. Its source text is
        # on the row: rebuild it here, bounded, so a deploy heals what the last one broke.
        repaired = corpus_mod.repair_failed_documents()
        if repaired["repaired"]:
            print(f"re-indexed {len(repaired['repaired'])} document(s) that had failed ingestion", flush=True)
        if repaired["still_failing"]:
            print(f"{len(repaired['still_failing'])} document(s) still failed after re-index", flush=True)
        seeded = corpus_mod.seed_eval_cases()
        if seeded:
            print(f"eval dataset seeded with {seeded} cases", flush=True)
    except Exception as exc:  # the service still starts and /health reports it
        print(f"startup schema step failed: {type(exc).__name__}: {exc}", flush=True)
    yield


app = FastAPI(title="Retrieval evidence dashboard", version="1.1.0", lifespan=lifespan)

STARTED_AT = datetime.now(timezone.utc)
# Render and Vercel both expose the commit they built; /health reports it so a
# deployment can be checked against the commit it claims to serve.
COMMIT = (
    os.getenv("RENDER_GIT_COMMIT") or os.getenv("VERCEL_GIT_COMMIT_SHA") or os.getenv("GIT_COMMIT") or ""
).strip()[:12]

# Writes are rate limited per client: the corpus is public and writable, so a
# runaway script should not be able to churn the index or the provider quota.
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
WRITE_EXEMPT = {"/ask", "/compare"}  # reads that happen to use POST
_WRITE_LOG: dict[str, deque] = defaultdict(deque)
_WRITE_LOCK = threading.Lock()


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _write_allowed(key: str) -> tuple[bool, int]:
    if WRITE_RATE_LIMIT <= 0:
        return True, 0
    now = time.time()
    with _WRITE_LOCK:
        bucket = _WRITE_LOG[key]
        while bucket and now - bucket[0] > 60:
            bucket.popleft()
        if len(bucket) >= WRITE_RATE_LIMIT:
            return False, max(1, int(60 - (now - bucket[0])) + 1)
        bucket.append(now)
    return True, 0


SESSION_HEADER = "x-session-id"


def _session_id(request: Request) -> str:
    """The caller's session, issued by the client and required for any write."""
    raw = (request.headers.get(SESSION_HEADER) or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", raw):
        raise HTTPException(
            status_code=400,
            detail={
                "error": "session_required",
                "message": (
                    "Writes go to your own sandbox collection, so they need a session id in "
                    "the X-Session-Id header. The dashboard generates one in your browser."
                ),
            },
        )
    return raw


def _session_or_none(request: Request) -> str | None:
    """The caller's session when they present a valid one; None otherwise.

    Reads stay open, so a missing session is not an error here: it means the caller
    sees the shared corpus and their own (empty) history rather than anyone else's.
    """
    raw = (request.headers.get(SESSION_HEADER) or "").strip()
    return raw if re.fullmatch(r"[A-Za-z0-9_-]{8,64}", raw) else None


def _sandbox_name(session_id: str) -> str:
    return f"{corpus_mod.SANDBOX_PREFIX}{session_id[:24]}"


def _sandbox_collection(request: Request) -> str:
    name = _sandbox_name(_session_id(request))
    corpus_mod.ensure_default_collection(name)
    return name


def _own_document(document_id: int, request: Request) -> None:
    """Refuse a write against a document outside the caller's own sandbox.

    The admin token is the exception: someone has to be able to correct the shared
    corpus, and that is the one capability a token buys.
    """
    if _is_admin(request):
        return
    owner = corpus_mod.collection_name_for(document_id)
    if owner is None:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "message": f"No document {document_id}."},
        )
    if owner != _sandbox_name(_session_id(request)):
        raise HTTPException(
            status_code=403,
            detail={
                "error": "shared_corpus_read_only",
                "message": (
                    f"Document {document_id} is part of the shared corpus, which is read-only. "
                    "Add documents to your own sandbox and delete those."
                ),
            },
        )


def _is_admin(request: Request) -> bool:
    """Whether this request carries the admin token, when one is configured."""
    if not WRITE_TOKEN:
        return False
    return _same_secret((request.headers.get("x-write-token") or "").strip(), WRITE_TOKEN)


def _require_admin(request: Request) -> None:
    """Gate a destructive global action behind the admin token.

    Unset means the capability is off, not open: the route stays visible and refuses
    with a reason, so it is usable the moment a token is configured.
    """
    if not WRITE_TOKEN:
        raise HTTPException(
            status_code=403,
            detail={
                "error": "admin_not_configured",
                "message": (
                    "This action changes the published evidence for everyone, so it needs an "
                    "admin token, and this deployment has none configured. Set WRITE_TOKEN on "
                    "the service and send it in the X-Write-Token header."
                ),
            },
        )
    presented = (request.headers.get("x-write-token") or "").strip()
    if not _same_secret(presented, WRITE_TOKEN):
        raise HTTPException(
            status_code=403,
            detail={
                "error": "admin_token_required",
                "message": "This action changes the published evidence for everyone and requires the admin token.",
            },
        )


def _same_secret(presented: str, expected: str) -> bool:
    return hmac.compare_digest(presented.encode(), expected.encode())


def _reject_write(request: Request, request_id: str, started: float) -> JSONResponse:
    """Refuse a mutation that did not present the corpus write token."""
    response = JSONResponse(
        status_code=401,
        content={
            "detail": {
                "error": "write_token_required",
                "message": (
                    "This corpus is shared by everyone using the dashboard, so adding, "
                    "deleting or re-indexing documents requires an access token. Send it "
                    "in the X-Write-Token header. Reading, asking and comparing stay open."
                ),
            }
        },
    )
    response.headers["x-request-id"] = request_id
    response.headers["www-authenticate"] = 'WriteToken realm="corpus"'
    print(
        json.dumps(
            {
                "event": "request",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": 401,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }
        ),
        flush=True,
    )
    return response


@app.middleware("http")
async def request_context(request: Request, call_next):
    """Give every request an id, log one structured line, and cap write bursts."""
    request_id = (request.headers.get("x-request-id") or uuid.uuid4().hex[:12])[:32]
    request.state.request_id = request_id
    started = time.perf_counter()

    if request.method in WRITE_METHODS and request.url.path not in WRITE_EXEMPT and WRITE_TOKEN:
        presented = (request.headers.get("x-write-token") or "").strip()
        if not _same_secret(presented, WRITE_TOKEN):
            return _reject_write(request, request_id, started)

    if request.method in WRITE_METHODS and request.url.path not in WRITE_EXEMPT:
        allowed, retry_after = _write_allowed(_client_key(request))
        if not allowed:
            response = JSONResponse(
                status_code=429,
                content={
                    "detail": {
                        "error": "rate_limited",
                        "message": f"Too many write requests from this client. Try again in {retry_after} seconds.",
                    }
                },
            )
            response.headers["retry-after"] = str(retry_after)
            response.headers["x-request-id"] = request_id
            print(
                json.dumps(
                    {
                        "event": "request",
                        "request_id": request_id,
                        "method": request.method,
                        "path": request.url.path,
                        "status": 429,
                        "duration_ms": int((time.perf_counter() - started) * 1000),
                    }
                ),
                flush=True,
            )
            return response

    response = await call_next(request)
    response.headers["x-request-id"] = request_id
    response.headers["x-content-type-options"] = "nosniff"
    response.headers["referrer-policy"] = "no-referrer"
    response.headers["x-frame-options"] = "DENY"
    response.headers["permissions-policy"] = "geolocation=(), camera=(), microphone=()"
    print(
        json.dumps(
            {
                "event": "request",
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }
        ),
        flush=True,
    )
    return response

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
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    collections: list[str] | None = Field(
        default=None, max_length=10, description="Scope retrieval to these knowledge collections."
    )
    document_id: int | None = Field(default=None, ge=1, description="Scope retrieval to one document.")
    heading: str | None = Field(default=None, max_length=200, description="Only chunks whose heading path contains this.")
    source_path: str | None = Field(default=None, max_length=300, description="Only documents whose source path contains this.")
    mode: str | None = Field(default=None, pattern="^(dense|hybrid)$", description="Retrieval mode for this request.")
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


class SavedQueryRequest(BaseModel):
    label: str = Field(min_length=2, max_length=80)
    question: str = Field(min_length=3, max_length=500)
    collections: list[str] | None = Field(default=None, max_length=10)
    top_k: int | None = Field(default=None, ge=1, le=12)
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    notes: str = Field(default="", max_length=500)


class EvalCaseRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    suite: str | None = Field(default=None, max_length=40)
    expected_source: str = Field(default="", max_length=300)
    required_facts: list[str] | str | None = None
    must_refuse: bool = False


class CompareConfig(BaseModel):
    label: str = Field(min_length=1, max_length=40)
    top_k: int = Field(ge=1, le=12)
    threshold: float = Field(ge=0.0, le=1.0)


class CompareRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    mode: str | None = Field(default=None, pattern="^(dense|hybrid)$")
    configs: list[CompareConfig] | None = Field(default=None, max_length=5)
    collections: list[str] | None = Field(default=None, max_length=10)
    document_id: int | None = Field(default=None, ge=1)
    heading: str | None = Field(default=None, max_length=200)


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


def _scope(collections: list[str] | None) -> list[str] | None:
    if not collections:
        return None
    cleaned = sorted({str(item).strip() for item in collections if str(item).strip()})
    return cleaned or None


def _shared_scope(collections: list[str] | None) -> list[str] | None:
    """What retrieval reads when the caller named no collection: the shared corpus only.

    A visitor's sandbox documents are theirs alone, so they are excluded unless the
    caller asks for them by name.
    """
    if collections:
        return collections
    try:
        return corpus_mod.shared_collection_names() or None
    except Exception as exc:
        print(f"sandbox exclusion failed: {type(exc).__name__}: {exc}", flush=True)
        return None


def _filters(payload) -> dict:
    return {
        "collections": _scope(getattr(payload, "collections", None)),
        "document_id": getattr(payload, "document_id", None),
        "heading": (getattr(payload, "heading", None) or "").strip() or None,
        "source_path": (getattr(payload, "source_path", None) or "").strip() or None,
    }


def _search(question: str, top_k: int, filters: dict, mode: str | None = None) -> dict:
    """Embed once, search once. Raises on an embedding or database failure."""
    effective = (mode or RETRIEVAL_MODE).lower()
    embed_started = time.perf_counter()
    vector = embed_query(question)
    embed_ms = int((time.perf_counter() - embed_started) * 1000)
    search_started = time.perf_counter()
    scoped = {**filters, "collections": _shared_scope(filters.get("collections"))}
    with db.connection() as conn:
        hits = retrieve.search(conn, vector, top_k, mode=effective, question=question, **scoped)
    return {
        "hits": hits,
        "mode": effective,
        "embed_ms": embed_ms,
        "search_ms": int((time.perf_counter() - search_started) * 1000),
    }


def _passages(hits: list[dict]) -> list[dict]:
    return [
        {
            "n": index,
            "document": hit["document"],
            "document_id": hit.get("document_id"),
            "collection": hit.get("collection", ""),
            "url": hit["url"],
            "source_path": hit["source_path"],
            "heading_path": hit["heading_path"],
            "similarity": round(hit["similarity"], 4),
            "char_start": hit["char_start"],
            "char_end": hit["char_end"],
            "text": hit["text"],
        }
        for index, hit in enumerate(hits, start=1)
    ]


def _below(hits: list[dict]) -> list[dict]:
    return [
        {
            "document": hit["document"],
            "document_id": hit.get("document_id"),
            "collection": hit.get("collection", ""),
            "heading_path": hit["heading_path"],
            "similarity": round(hit["similarity"], 4),
            "url": hit["url"],
        }
        for hit in hits
    ]


@app.post("/ask")
def ask(payload: AskRequest, request: Request) -> dict:
    question = payload.question.strip()
    top_k = payload.top_k or TOP_K
    threshold = THRESHOLD if payload.threshold is None else payload.threshold
    filters = _filters(payload)
    trace_id = uuid.uuid4().hex[:12]
    request_id = getattr(request.state, "request_id", None)

    try:
        embed_started = time.perf_counter()
        vector = embed_query(question)
        embed_ms = int((time.perf_counter() - embed_started) * 1000)
    except Exception as exc:
        raise HTTPException(
            status_code=503, detail={"error": "embedding_unavailable", "message": f"Embedding failed: {exc}"}
        ) from exc

    mode = (payload.mode or RETRIEVAL_MODE).lower()
    search_started = time.perf_counter()
    try:
        with db.connection() as conn:
            hits = retrieve.search(
                conn,
                vector,
                top_k,
                mode=mode,
                question=question,
                **{**filters, "collections": _shared_scope(filters.get("collections"))},
            )
    except Exception as exc:
        raise _database_error(exc) from exc
    search_ms = int((time.perf_counter() - search_started) * 1000)

    best = hits[0]["similarity"] if hits else 0.0
    above = [hit for hit in hits if hit["similarity"] >= threshold]
    passages = _passages(above)

    result = {
        "trace_id": trace_id,
        "request_id": request_id,
        "operation": "retrieval_only" if payload.retrieve_only else "answer_generation",
        "question": question,
        "threshold": threshold,
        "top_k": top_k,
        "mode": mode,
        "filters": filters,
        "best_similarity": round(best, 4),
        "timings": {"embed_ms": embed_ms, "search_ms": search_ms, "answer_ms": 0},
        "passages": passages,
        "below_threshold": _below(hits[len(above):]),
    }

    def log(status: str, answer_ms: int = 0, cached: bool = False) -> None:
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
                    "collections": ",".join(filters["collections"] or []),
                    "document_id": filters["document_id"],
                    "request_id": request_id,
                    "cached": cached,
                    "session_id": _session_or_none(request),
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
                    f"Nothing in scope scored at or above the relevance threshold ({threshold}). "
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

    cache_key = json.dumps([question.lower(), filters, top_k, threshold], sort_keys=True)
    cached = _cache_get(cache_key)
    if cached is not None:
        result.update({**cached, "cached": True})
        result["timings"]["answer_ms"] = cached.get("answer_ms", 0)
        log(cached["status"], cached.get("answer_ms", 0), cached=True)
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


def _default_compare_configs() -> list[CompareConfig]:
    strict = CompareConfig(label="strict", top_k=min(4, TOP_K), threshold=min(0.95, round(THRESHOLD + 0.1, 2)))
    baseline = CompareConfig(label="baseline", top_k=TOP_K, threshold=THRESHOLD)
    loose = CompareConfig(label="loose", top_k=10, threshold=max(0.0, round(THRESHOLD - 0.1, 2)))
    return [strict, baseline, loose]


@app.post("/compare")
def compare(payload: CompareRequest, request: Request) -> dict:
    """Run one question against several retrieval configurations side by side.

    One embedding and one search at the largest top_k, then each configuration's
    threshold and cut-off are applied to that same ranked list, so the comparison
    isolates the configuration instead of comparing two different searches.
    """
    configs = payload.configs or _default_compare_configs()
    filters = _filters(payload)
    trace_id = uuid.uuid4().hex[:12]
    question = payload.question.strip()
    try:
        found = _search(question, max(config.top_k for config in configs), filters, payload.mode)
    except Exception as exc:
        raise _database_error(exc) from exc

    hits = found["hits"]
    outcomes = []
    for config in configs:
        kept = [hit for hit in hits[: config.top_k] if hit["similarity"] >= config.threshold]
        cut = [hit for hit in hits[: config.top_k] if hit["similarity"] < config.threshold]
        outcomes.append(
            {
                "label": config.label,
                "top_k": config.top_k,
                "threshold": config.threshold,
                "passage_count": len(kept),
                "passages": _passages(kept),
                "dropped_by_threshold": _below(cut),
                "best_similarity": round(hits[0]["similarity"], 4) if hits else 0.0,
                "would_answer": bool(kept),
            }
        )
    try:
        corpus_mod.record_query(
            {
                "trace_id": trace_id,
                "question": question,
                "operation": "retrieval_comparison",
                "status": "compared",
                "top_source": hits[0]["source_path"] if hits else None,
                "best_similarity": round(hits[0]["similarity"], 4) if hits else 0.0,
                "passage_count": outcomes[0]["passage_count"] if outcomes else 0,
                "embed_ms": found["embed_ms"],
                "search_ms": found["search_ms"],
                "answer_ms": 0,
                "collections": ",".join(filters["collections"] or []),
                "document_id": filters["document_id"],
                "request_id": getattr(request.state, "request_id", None),
                "session_id": _session_or_none(request),
            }
        )
    except Exception as exc:
        print(f"query log write failed: {type(exc).__name__}: {exc}", flush=True)
    return {
        "trace_id": trace_id,
        "request_id": getattr(request.state, "request_id", None),
        "operation": "retrieval_comparison",
        "question": question,
        "mode": found["mode"],
        "filters": filters,
        "best_similarity": round(hits[0]["similarity"], 4) if hits else 0.0,
        "ranked_pool": len(hits),
        "timings": {"embed_ms": found["embed_ms"], "search_ms": found["search_ms"], "answer_ms": 0},
        "configs": outcomes,
    }


@app.get("/health")
def health(request: Request) -> dict:
    stats: dict = {}
    failure = None
    try:
        stats = db.corpus_stats()
    except Exception as exc:
        failure = exc
        # The detail belongs in the log, keyed by request id. A visitor gets a plain
        # statement: driver errors can carry hosts and connection details.
        print(
            json.dumps(
                {
                    "event": "health_database_error",
                    "request_id": getattr(request.state, "request_id", None),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            ),
            flush=True,
        )
    return {
        "status": "ok" if failure is None else "degraded",
        "corpus": CORPUS_NAME,
        "licence": CORPUS_LICENCE,
        "documents": stats.get("documents"),
        "chunks": stats.get("chunks"),
        "sandbox_documents": stats.get("sandbox_documents", 0),
        "embed_model": EMBED_MODEL,
        "embed_version": EMBED_VERSION,
        "answer_model": ANSWER_MODEL,
        "answer_enabled": bool(answer_mod.GROQ_API_KEY),
        "threshold": THRESHOLD,
        "top_k": TOP_K,
        "writes": "gated" if WRITE_TOKEN else "session-scoped",
        "database": "ok" if failure is None else "unreachable",
        "error": None if failure is None else "The corpus database is not reachable from the API right now.",
        "commit": COMMIT or "unknown",
        "started_at": STARTED_AT.isoformat(),
        "uptime_seconds": int((datetime.now(timezone.utc) - STARTED_AT).total_seconds()),
        "request_id": getattr(request.state, "request_id", None),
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
        "retrieval": {
            "mode": RETRIEVAL_MODE,
            "modes_available": ["dense", "hybrid"],
            "mode_note": (
                "dense: cosine over pgvector. hybrid: the same dense ranking fused with a"
                " lexical ranking by reciprocal rank fusion; the reported similarity stays the"
                " cosine value, the fused score is the ordering."
            ),
            "default_threshold": THRESHOLD,
            "default_top_k": TOP_K,
            "per_request_overrides": ["top_k", "threshold", "collections", "document_id", "heading", "source_path"],
        },
        "compare_defaults": [config.model_dump() for config in _default_compare_configs()],
        "service": {
            "commit": COMMIT or "unknown",
            "started_at": STARTED_AT.isoformat(),
            "uptime_seconds": int((datetime.now(timezone.utc) - STARTED_AT).total_seconds()),
            "write_rate_limit_per_minute": WRITE_RATE_LIMIT,
            "upload_max_bytes": UPLOAD_MAX_BYTES,
        },
    }


@app.get("/corpus")
def corpus() -> dict:
    """The shared corpus. Sandbox documents belong to their author, not to this listing."""
    try:
        documents = [
            document
            for document in corpus_mod.list_documents()
            if not str(document.get("collection") or "").startswith(corpus_mod.SANDBOX_PREFIX)
        ]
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
def collections(request: Request) -> dict:
    try:
        own = _sandbox_name((request.headers.get(SESSION_HEADER) or "").strip())
        visible = [
            item
            for item in corpus_mod.list_collections()
            if not str(item.get("name") or "").startswith(corpus_mod.SANDBOX_PREFIX) or item.get("name") == own
        ]
        return {"collections": visible}
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/collections")
def create_collection(payload: CollectionRequest, request: Request) -> dict:
    try:
        if _is_admin(request):
            return {"collection": corpus_mod.ensure_default_collection(payload.name)}
        sandbox = _sandbox_collection(request)
        raise HTTPException(
            status_code=403,
            detail={
                "error": "shared_corpus_read_only",
                "message": (
                    "The shared corpus is read-only. Documents you add go to your sandbox "
                    f"collection '{sandbox}', which already exists."
                ),
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _database_error(exc) from exc


@app.get("/documents")
def documents(
    request: Request, collection: str | None = None, limit: int | None = None, offset: int = 0
) -> dict:
    """The corpus grows, so the listing pages. `total` is what the filter matched.

    A listing with no filter shows the shared corpus plus the caller's own sandbox.
    Another visitor's sandbox documents are not theirs to read, so they are left out.
    """
    try:
        everything = corpus_mod.list_documents(collection)
        if collection is None:
            own = _sandbox_name((request.headers.get(SESSION_HEADER) or "").strip())
            everything = [
                doc
                for doc in everything
                if not str(doc.get("collection") or "").startswith(corpus_mod.SANDBOX_PREFIX)
                or doc.get("collection") == own
            ]
    except Exception as exc:
        raise _database_error(exc) from exc
    start = max(0, offset)
    size = None if limit is None else max(1, min(limit, 200))
    page = everything[start : start + size] if size is not None else everything[start:]
    return {
        "documents": page,
        "total": len(everything),
        "offset": start,
        "limit": size,
        "returned": len(page),
    }


@app.post("/documents", status_code=202)
def upload_document(
    payload: UploadRequest, request: Request, wait: bool = False, response: Response = None
) -> dict:
    """Create the document and index it in the background by default.

    `?wait=true` indexes inside the request, which is what the tests use. The default
    is background because a free single-worker instance cannot hold a request open for
    the length of an embedding run without the proxy returning 502 to the caller while
    the work succeeds.
    """
    try:
        body = payload.model_dump()
        if _is_admin(request) and body.get("collection"):
            corpus_mod.ensure_default_collection(body["collection"])
            result = corpus_mod.upload_document(body, wait=wait)
            if response is not None and not wait:
                response.status_code = 202
            return result
        sandbox = _sandbox_collection(request)
        if body.get("collection") and body["collection"] != sandbox:
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "shared_corpus_read_only",
                    "message": (
                        f"'{body['collection']}' is part of the shared corpus and read-only. "
                        f"Documents are added to your sandbox collection '{sandbox}'."
                    ),
                },
            )
        body["collection"] = sandbox
        result = corpus_mod.upload_document(body, wait=wait)
        if response is not None and not wait:
            response.status_code = 202
        return result
    except HTTPException:
        raise
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.delete("/documents/{document_id}")
def delete_document(document_id: int, request: Request) -> dict:
    try:
        _own_document(document_id, request)
        return corpus_mod.delete_document(document_id)
    except HTTPException:
        raise
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/documents/{document_id}/reindex")
def reindex_document(document_id: int, request: Request) -> dict:
    try:
        _own_document(document_id, request)
        return corpus_mod.reindex_document(document_id)
    except HTTPException:
        raise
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
def queries(request: Request, limit: int = 20) -> dict:
    """This caller's own questions. Another visitor's questions are not theirs to read."""
    try:
        return {"queries": corpus_mod.recent_queries(max(1, min(limit, 100)), _session_or_none(request))}
    except Exception as exc:
        raise _database_error(exc) from exc



_EVAL_STATE = {"running": False, "started_at": None, "error": None}
_EVAL_LOCK = threading.Lock()


def _run_eval_in_background(mode: str | None = None) -> None:
    from evals.run_eval import run as run_eval

    try:
        result = run_eval(mode=mode)
        print(f"eval run {result.get('id')} finished: hit {result['retrieval_hit_rate']:.2f}", flush=True)
    except Exception as exc:
        with _EVAL_LOCK:
            _EVAL_STATE["error"] = f"{type(exc).__name__}: {exc}"
        print(f"eval run failed: {type(exc).__name__}: {exc}", flush=True)
    finally:
        with _EVAL_LOCK:
            _EVAL_STATE["running"] = False


@app.post("/eval/run")
def eval_run(request: Request, mode: str | None = None) -> dict:
    """Start an eval run and return at once; the proxy in front of this service
    times out long before ten model calls finish, so the work happens in a thread
    and the dashboard polls /eval/latest for the result."""
    _require_admin(request)
    with _EVAL_LOCK:
        if _EVAL_STATE["running"]:
            raise HTTPException(
                status_code=409,
                detail={"error": "eval_already_running", "message": "An eval run is already in progress."},
            )
        _EVAL_STATE.update({"running": True, "started_at": datetime.now(timezone.utc).isoformat(), "error": None})
    threading.Thread(target=_run_eval_in_background, kwargs={"mode": mode}, daemon=True).start()
    return {"started": True, "started_at": _EVAL_STATE["started_at"]}


def _answer_coverage(run_id: int, answered: int | None, unavailable: int | None, coverage: float | None):
    """How many cases actually got an answer.

    Runs recorded before the coverage columns existed carry zeros there while their per-case
    rows know the truth, so the case rows are the fallback. A correctness figure over a run
    where most cases were never answered is not a correctness figure, and the page has to be
    able to say so.
    """
    if coverage is not None and (answered or unavailable):
        return answered, unavailable, float(coverage)
    try:
        with db.connection() as conn:
            row = conn.execute(
                "select count(*) filter (where answer_status = 'answered'),"
                " count(*) filter (where answer_status = 'answer_unavailable'), count(*)"
                " from rag_eval_case_results where run_id = %s",
                (run_id,),
            ).fetchone()
    except Exception as exc:
        print(f"coverage derivation failed: {type(exc).__name__}: {exc}", flush=True)
        return answered, unavailable, coverage
    if not row or not int(row[2]):
        return answered, unavailable, coverage
    got, missed, total = int(row[0]), int(row[1]), int(row[2])
    return got, missed, round(got / total, 4)


@app.get("/eval/latest")
def eval_latest() -> dict:
    state = {"running": _EVAL_STATE["running"], "started_at": _EVAL_STATE["started_at"], "error": _EVAL_STATE["error"]}
    with db.connection() as conn:
        row = conn.execute(
            "select id, started_at, finished_at, retrieval_hit_rate, answer_correctness,"
            " cases_total, top_k, threshold, answer_model, embed_model, detail, retrieval_mode,"
            " top1_accuracy, mrr, status, cases_done, answers_answered, answers_unavailable,"
            " answer_coverage from rag_eval_runs order by id desc limit 1"
        ).fetchone()
    if not row:
        return {"run": None, **state}
    run_id = int(row[0])
    answered, unavailable, answered_from_results = _answer_coverage(run_id, row[16], row[17], row[18])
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
            "retrieval_mode": row[11],
            "top1_accuracy": row[12],
            "mrr": row[13],
            "status": row[14],
            "cases_done": row[15],
            "answers_answered": answered,
            "answers_unavailable": unavailable,
            "answer_coverage": answered_from_results,
            "answer_correctness_basis": (
                "answered cases only"
                if answered_from_results is not None and answered_from_results < 0.999
                else "coverage not recorded for this run"
                if answered_from_results is None
                else None
            ),
        }
    }


@app.get("/documents/{document_id}")
def document_detail(document_id: int, request: Request) -> dict:
    try:
        owner = corpus_mod.collection_name_for(document_id)
        own = _sandbox_name((request.headers.get(SESSION_HEADER) or "").strip())
        if owner and owner.startswith(corpus_mod.SANDBOX_PREFIX) and owner != own:
            raise HTTPException(
                status_code=404,
                detail={"error": "not_found", "message": f"No document {document_id}."},
            )
        return {"document": corpus_mod.get_document(document_id)}
    except HTTPException:
        raise
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/documents/upload", status_code=202)
async def upload_file(
    response: Response,
    request: Request,
    file: UploadFile = File(...),
    title: str | None = Form(default=None),
    collection: str | None = Form(default=None),
    licence: str | None = Form(default=None),
    url: str | None = Form(default=None),
    wait: bool = False,
) -> dict:
    """Ingest a markdown or text file. Indexing runs in the background by default."""
    data = await file.read(UPLOAD_MAX_BYTES + 1)
    try:
        if _is_admin(request) and collection:
            corpus_mod.ensure_default_collection(collection)
            result = corpus_mod.upload_file(
                filename=file.filename or "",
                data=data,
                title=title,
                collection=collection,
                licence=licence,
                url=url,
                wait=wait,
            )
            if not wait:
                response.status_code = 202
            return result
        sandbox = _sandbox_collection(request)
        if collection and collection != sandbox:
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "shared_corpus_read_only",
                    "message": (
                        f"'{collection}' is part of the shared corpus and read-only. "
                        f"Files are added to your sandbox collection '{sandbox}'."
                    ),
                },
            )
        result = corpus_mod.upload_file(
            filename=file.filename or "",
            data=data,
            title=title,
            collection=sandbox,
            licence=licence,
            url=url,
            wait=wait,
        )
        if not wait:
            response.status_code = 202
        return result
    except HTTPException:
        raise
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.get("/saved-queries")
def saved_queries(request: Request) -> dict:
    try:
        return {"queries": corpus_mod.list_saved_queries(_session_or_none(request))}
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/saved-queries")
def save_query(payload: SavedQueryRequest, request: Request) -> dict:
    try:
        body = payload.model_dump()
        body["session_id"] = _session_or_none(request)
        return {"query": corpus_mod.create_saved_query(body)}
    except HTTPException:
        raise
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.delete("/saved-queries/{query_id}")
def remove_saved_query(query_id: int, request: Request) -> dict:
    try:
        return corpus_mod.delete_saved_query(query_id, _session_or_none(request))
    except HTTPException:
        raise
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/saved-queries/{query_id}/run")
def run_saved_query(query_id: int, request: Request) -> dict:
    """Re-run a saved test query with the configuration it was saved under."""
    try:
        saved = corpus_mod.get_saved_query(query_id, _session_or_none(request))
    except HTTPException:
        raise
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc
    top_k = saved["top_k"] or TOP_K
    threshold = saved["threshold"] if saved["threshold"] is not None else THRESHOLD
    filters = {"collections": saved["collections"] or None, "document_id": None, "heading": None, "source_path": None}
    try:
        found = _search(saved["question"], top_k, filters)
    except Exception as exc:
        raise _database_error(exc) from exc
    kept = [hit for hit in found["hits"] if hit["similarity"] >= threshold]
    return {
        "saved_query": saved,
        "operation": "retrieval_only",
        "threshold": threshold,
        "top_k": top_k,
        "best_similarity": round(found["hits"][0]["similarity"], 4) if found["hits"] else 0.0,
        "passages": _passages(kept),
        "below_threshold": _below([hit for hit in found["hits"] if hit["similarity"] < threshold]),
        "timings": {"embed_ms": found["embed_ms"], "search_ms": found["search_ms"], "answer_ms": 0},
        "request_id": getattr(request.state, "request_id", None),
    }


@app.get("/eval/cases")
def eval_cases(request: Request) -> dict:
    """The published dataset plus whatever this caller added. Runs only ever use the published one."""
    try:
        session = _session_or_none(request)
        published = corpus_mod.list_eval_cases()
        mine = corpus_mod.list_eval_cases(session_id=session) if session else []
        seen = {case["id"] for case in published}
        return {"cases": published + [case for case in mine if case["id"] not in seen]}
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/eval/cases")
def add_eval_case(payload: EvalCaseRequest, request: Request) -> dict:
    try:
        body = payload.model_dump()
        body["session_id"] = _session_or_none(request)
        return {"case": corpus_mod.create_eval_case(body)}
    except HTTPException:
        raise
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.delete("/eval/cases/{case_id}")
def remove_eval_case(case_id: int, request: Request) -> dict:
    try:
        return corpus_mod.delete_eval_case(case_id, _session_or_none(request))
    except HTTPException:
        raise
    except corpus_mod.CorpusError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": exc.code, "message": str(exc)}) from exc
    except Exception as exc:
        raise _database_error(exc) from exc


@app.get("/eval/runs")
def eval_runs(limit: int = 10) -> dict:
    try:
        with db.connection() as conn:
            rows = conn.execute(
                "select id, started_at, finished_at, retrieval_hit_rate, answer_correctness, cases_total,"
                " top_k, threshold, answer_model, retrieval_mode, top1_accuracy, mrr"
                " from rag_eval_runs order by id desc limit %s",
                (max(1, min(limit, 50)),),
            ).fetchall()
    except Exception as exc:
        raise _database_error(exc) from exc
    return {
        "runs": [
            {
                "id": int(row[0]),
                "started_at": row[1].isoformat(),
                "finished_at": row[2].isoformat(),
                "retrieval_hit_rate": float(row[3]),
                "answer_correctness": float(row[4]),
                "cases_total": int(row[5]),
                "top_k": int(row[6]),
                "threshold": float(row[7]),
                "answer_model": row[8],
                "retrieval_mode": row[9],
                "top1_accuracy": row[10],
                "mrr": row[11],
            }
            for row in rows
        ]
    }


@app.get("/eval/runs/{run_id}/export")
def export_eval_run(run_id: int, format: str = "json"):
    """Download a stored eval run. JSON keeps the structure, CSV is one row per case."""
    try:
        with db.connection() as conn:
            row = conn.execute(
                "select id, started_at, finished_at, retrieval_hit_rate, answer_correctness, cases_total,"
                " top_k, threshold, answer_model, embed_model, detail, retrieval_mode,"
                " top1_accuracy, mrr from rag_eval_runs where id = %s",
                (run_id,),
            ).fetchone()
    except Exception as exc:
        raise _database_error(exc) from exc
    if not row:
        raise HTTPException(
            status_code=404, detail={"error": "eval_run_not_found", "message": f"Eval run {run_id} does not exist."}
        )
    payload = {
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
        "retrieval_mode": row[11],
        "top1_accuracy": row[12],
        "mrr": row[13],
    }
    if format == "csv":
        import csv
        import io

        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            ["question", "expected_source", "retrieval_hit", "answer_correct", "answer_status", "top_source", "best_similarity"]
        )
        for case in payload["detail"].get("cases", []):
            writer.writerow(
                [
                    case.get("question"),
                    case.get("expected_source") or "",
                    case.get("retrieval_hit"),
                    case.get("answer_correct"),
                    case.get("answer_status"),
                    case.get("top_source") or "",
                    case.get("best_similarity"),
                ]
            )
        return PlainTextResponse(
            buffer.getvalue(),
            media_type="text/csv",
            headers={"content-disposition": f'attachment; filename="eval-run-{run_id}.csv"'},
        )
    return JSONResponse(
        payload,
        headers={"content-disposition": f'attachment; filename="eval-run-{run_id}.json"'},
    )


@app.get("/maintenance/embeddings")
def embeddings() -> dict:
    try:
        return corpus_mod.embedding_versions()
    except Exception as exc:
        raise _database_error(exc) from exc


@app.post("/maintenance/reindex-stale")
def reindex_stale(request: Request, limit: int = 25) -> dict:
    _require_admin(request)
    try:
        return corpus_mod.reindex_stale(max(1, min(limit, 50)))
    except Exception as exc:
        raise _database_error(exc) from exc
