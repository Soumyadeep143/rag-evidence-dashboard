"""Corpus lifecycle: collections, documents, ingestion, deletion, consistency.

Uploaded documentation is the point of the product, so a document is a first
class row with a status a reader can see: queued -> processing -> indexed, or
failed with the reason. Deletion removes the chunks in the same transaction and
reports how many rows actually went, so "deleted" is a measured fact.
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

import psycopg

from . import db
from .chunking import chunk_markdown, document_title
from .config import (
    DEFAULT_COLLECTION,
    EMBED_MODEL,
    EMBED_VERSION,
    UPLOAD_MAX_BYTES,
    UPLOAD_MAX_CHARS,
)
from .embed import embed_documents


class CorpusError(Exception):
    """A request the caller can fix: bad input, duplicate, not found."""

    def __init__(self, message: str, status_code: int = 400, code: str = "bad_request"):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def ensure_default_collection(name: str | None = None) -> dict:
    target = name or DEFAULT_COLLECTION
    with db.connection() as conn:
        row = conn.execute(
            "insert into rag_collections (name, description, licence, embedding_model, embedding_version)"
            " values (%s, %s, %s, %s, %s)"
            " on conflict (name) do update set name = excluded.name"
            " returning id, name, description, licence, embedding_model, embedding_version, created_at",
            (target, "Documents this deployment can answer from", "", EMBED_MODEL, EMBED_VERSION),
        ).fetchone()
        conn.commit()
    return {
        "id": int(row[0]),
        "name": row[1],
        "description": row[2],
        "licence": row[3],
        "embedding_model": row[4],
        "embedding_version": row[5],
        "created_at": row[6].isoformat(),
    }


SANDBOX_PREFIX = "sandbox-"


def shared_collection_names(prefix: str = SANDBOX_PREFIX) -> list[str]:
    """Collections that make up the corpus everyone reads, sandboxes excluded."""
    with db.connection() as conn:
        rows = conn.execute(
            "select name from rag_collections where name not like %s order by name", (f"{prefix}%",)
        ).fetchall()
    return [row[0] for row in rows]


def collection_name_for(document_id: int) -> str | None:
    """The collection a document belongs to, so a write can be checked against it."""
    with db.connection() as conn:
        row = conn.execute(
            "select c.name from rag_documents d left join rag_collections c on c.id = d.collection_id where d.id = %s",
            (document_id,),
        ).fetchone()
    return row[0] if row else None


def adopt_orphan_documents() -> int:
    """Documents ingested before collections existed join the default collection."""
    collection = ensure_default_collection()
    with db.connection() as conn:
        result = conn.execute(
            "update rag_documents set collection_id = %s where collection_id is null", (collection["id"],)
        )
        conn.commit()
    return int(result.rowcount or 0)


def list_collections() -> list[dict]:
    with db.connection() as conn:
        rows = conn.execute(
            "select c.id, c.name, c.description, c.licence, c.embedding_model, c.embedding_version,"
            " (select count(*) from rag_documents d where d.collection_id = c.id),"
            " (select count(*) from rag_documents d where d.collection_id = c.id and d.status = 'indexed'),"
            " (select coalesce(sum(d.chunk_count), 0) from rag_documents d where d.collection_id = c.id)"
            " from rag_collections c order by c.name"
        ).fetchall()
    return [
        {
            "id": int(row[0]),
            "name": row[1],
            "description": row[2],
            "licence": row[3],
            "embedding_model": row[4],
            "embedding_version": row[5],
            "documents": int(row[6]),
            "indexed_documents": int(row[7]),
            "chunks": int(row[8]),
        }
        for row in rows
    ]


def list_documents(collection: str | None = None) -> list[dict]:
    with db.connection() as conn:
        rows = conn.execute(
            "select d.id, c.name, d.title, d.source_path, d.url, d.licence, d.chunk_count, d.status,"
            " d.content_hash, d.byte_size, d.failure_reason, d.embedding_version, d.updated_at"
            " from rag_documents d left join rag_collections c on c.id = d.collection_id"
            " where (%(collection)s::text is null or c.name = %(collection)s::text)"
            " order by d.id desc",
            {"collection": collection},
        ).fetchall()
    return [
        {
            "id": int(row[0]),
            "collection": row[1],
            "title": row[2],
            "source_path": row[3],
            "url": row[4],
            "licence": row[5],
            "chunks": int(row[6]),
            "status": row[7],
            "content_hash": row[8],
            "byte_size": row[9],
            "failure_reason": row[10],
            "embedding_version": row[11],
            "updated_at": row[12].isoformat(),
        }
        for row in rows
    ]


def _duplicate(conn: psycopg.Connection, collection_id: int, content_hash: str) -> dict | None:
    row = conn.execute(
        "select id, title, source_path, status from rag_documents"
        " where collection_id = %s and content_hash = %s and status <> 'archived'",
        (collection_id, content_hash),
    ).fetchone()
    if not row:
        return None
    return {"id": int(row[0]), "title": row[1], "source_path": row[2], "status": row[3]}


def upload_document(payload: dict, wait: bool = True) -> dict:
    title = (payload.get("title") or "").strip()
    text = payload.get("text") or ""
    collection_name = (payload.get("collection") or DEFAULT_COLLECTION).strip()
    source_path = (payload.get("source_path") or "").strip()
    licence = (payload.get("licence") or "").strip()
    url = (payload.get("url") or "").strip()

    if not title:
        raise CorpusError("A title is required.", code="title_required")
    if not isinstance(text, str) or len(text.strip()) < 40:
        raise CorpusError("The document text is too short to index (40 characters minimum).", code="text_too_short")
    if len(text) > UPLOAD_MAX_CHARS:
        raise CorpusError(
            f"The document is {len(text)} characters; the limit is {UPLOAD_MAX_CHARS}.", code="document_too_large"
        )

    collection = ensure_default_collection(collection_name)
    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    source_path = source_path or f"upload/{content_hash[:12]}.md"

    with db.connection() as conn:
        duplicate = _duplicate(conn, collection["id"], content_hash)
        if duplicate:
            raise CorpusError(
                f"This text is already indexed in {collection_name} as document {duplicate['id']}"
                f" ({duplicate['title']}, status {duplicate['status']}).",
                status_code=409,
                code="duplicate_document",
            )
        existing_path = conn.execute(
            "select id, content_hash from rag_documents where collection_id = %s and source_path = %s",
            (collection["id"], source_path),
        ).fetchone()
        if existing_path:
            raise CorpusError(
                f"The source path {source_path} is already used by document {int(existing_path[0])}"
                f" in collection {collection_name}. Pick another source path, or re-index that document"
                " to rebuild it in place; nothing is silently overwritten.",
                status_code=409,
                code="source_path_taken",
            )
        row = conn.execute(
            "insert into rag_documents (collection_id, source_path, title, url, licence, commit_sha,"
            " chunk_count, status, content_hash, byte_size, raw_text, embedding_version)"
            " values (%s, %s, %s, %s, %s, '', 0, 'processing', %s, %s, %s, %s) returning id",
            (
                collection["id"],
                source_path,
                title or document_title(text, source_path),
                url,
                licence,
                content_hash,
                len(text.encode("utf-8")),
                text,
                EMBED_VERSION,
            ),
        ).fetchone()
        document_id = int(row[0])
        conn.commit()

    if not wait:
        # The embedding work outlives the request: a single-worker free instance
        # cannot hold an upload open for a minute without the proxy timing it out.
        threading.Thread(target=_index_in_background, args=(document_id, text), daemon=True).start()
        return {
            "document": {
                "id": document_id,
                "collection": collection_name,
                "title": title,
                "source_path": source_path,
                "chunks": 0,
                "status": "processing",
                "content_hash": content_hash,
            },
            "background": True,
            "poll": f"/documents/{document_id}",
        }

    outcome = index_document(document_id, text)
    return {
        "document": {
            "id": document_id,
            "collection": collection_name,
            "title": title,
            "source_path": source_path,
            "chunks": outcome["chunks"],
            "status": "indexed",
            "content_hash": content_hash,
        }
    }


def reindex_document(document_id: int) -> dict:
    """Re-chunk and re-embed a stored document, replacing its chunks atomically.

    The source text is kept on the row for exactly this: a chunker change or an
    embedding model change can be applied without re-uploading the document.
    """
    with db.connection() as conn:
        row = conn.execute(
            "select id, title, raw_text, embedding_version, chunk_count from rag_documents where id = %s",
            (document_id,),
        ).fetchone()
        if not row:
            raise CorpusError(f"Document {document_id} does not exist.", status_code=404, code="document_not_found")
        if not row[2]:
            raise CorpusError(
                f"Document {document_id} has no stored source text, so it cannot be re-indexed."
                " Documents ingested before source text was kept need a re-ingest instead.",
                status_code=409,
                code="no_stored_source",
            )
        title, raw_text, previous_version, previous_chunks = row[1], row[2], row[3], int(row[4])
        conn.execute(
            "update rag_documents set status = 'processing', failure_reason = null, updated_at = now() where id = %s",
            (document_id,),
        )
        conn.commit()

    try:
        chunks = chunk_markdown(raw_text)
        if not chunks:
            raise CorpusError("The stored document produced no chunks.", code="nothing_to_index")
        with db.connection() as conn:
            conn.execute("delete from rag_chunks where document_id = %s", (document_id,))
            for start in range(0, len(chunks), 64):
                batch = chunks[start : start + 64]
                vectors = embed_documents([chunk.text for chunk in batch])
                with conn.cursor() as cursor:
                    cursor.executemany(
                        "insert into rag_chunks (document_id, ord, heading_path, text, char_start, char_end, embedding)"
                        " values (%s, %s, %s, %s, %s, %s, %s)",
                        [
                            (document_id, chunk.ord, chunk.heading_path, chunk.text, chunk.char_start, chunk.char_end, vector)
                            for chunk, vector in zip(batch, vectors)
                        ],
                    )
            conn.execute(
                "update rag_documents set status = 'indexed', chunk_count = %s, embedding_version = %s,"
                " updated_at = now() where id = %s",
                (len(chunks), EMBED_VERSION, document_id),
            )
            conn.commit()
            actual = int(
                conn.execute("select count(*) from rag_chunks where document_id = %s", (document_id,)).fetchone()[0]
            )
    except CorpusError:
        raise
    except Exception as exc:
        with db.connection() as conn:
            conn.execute(
                "update rag_documents set status = 'failed', failure_reason = %s, updated_at = now() where id = %s",
                (f"reindex {type(exc).__name__}: {exc}"[:500], document_id),
            )
            conn.commit()
        raise CorpusError(
            f"Re-indexing failed for document {document_id}: {exc}", status_code=422, code="reindex_failed"
        ) from exc

    return {
        "document_id": document_id,
        "title": title,
        "chunks_before": previous_chunks,
        "chunks_after": len(chunks),
        "chunks_in_database": actual,
        "embedding_version_before": previous_version,
        "embedding_version_after": EMBED_VERSION,
    }


def delete_document(document_id: int) -> dict:
    with db.connection() as conn:
        row = conn.execute(
            "select id, title from rag_documents where id = %s", (document_id,)
        ).fetchone()
        if not row:
            raise CorpusError(f"Document {document_id} does not exist.", status_code=404, code="document_not_found")
        before = int(
            conn.execute("select count(*) from rag_chunks where document_id = %s", (document_id,)).fetchone()[0]
        )
        conn.execute("delete from rag_chunks where document_id = %s", (document_id,))
        conn.execute("delete from rag_documents where id = %s", (document_id,))
        conn.commit()
        after = int(
            conn.execute("select count(*) from rag_chunks where document_id = %s", (document_id,)).fetchone()[0]
        )
        remaining = int(conn.execute("select count(*) from rag_documents where id = %s", (document_id,)).fetchone()[0])
    return {
        "deleted": True,
        "document_id": document_id,
        "title": row[1],
        "chunks_removed": before,
        "chunks_remaining": after,
        "document_rows_remaining": remaining,
    }


def consistency_check() -> dict:
    """Look for the ways an index goes wrong, and report what was found."""
    with db.connection() as conn:
        indexed_without_chunks = conn.execute(
            "select d.id, d.title, d.chunk_count from rag_documents d"
            " where d.status = 'indexed' and not exists (select 1 from rag_chunks c where c.document_id = d.id)"
        ).fetchall()
        count_mismatch = conn.execute(
            "select d.id, d.title, d.chunk_count, count(c.id) from rag_documents d"
            " join rag_chunks c on c.document_id = d.id group by d.id, d.title, d.chunk_count"
            " having d.chunk_count <> count(c.id)"
        ).fetchall()
        stale_embeddings = conn.execute(
            "select id, title, embedding_version from rag_documents"
            " where status = 'indexed' and embedding_version <> %s", (EMBED_VERSION,)
        ).fetchall()
        failed = conn.execute(
            "select id, title, failure_reason from rag_documents where status = 'failed'"
        ).fetchall()
        # An ingestion whose request died mid-flight leaves the row in processing
        # with no chunks. It is invisible to every other check, so it is its own.
        stuck = conn.execute(
            "select id, title, updated_at from rag_documents"
            " where status = 'processing' and updated_at < now() - interval '10 minutes'"
        ).fetchall()
        orphan_chunks = int(
            conn.execute(
                "select count(*) from rag_chunks c left join rag_documents d on d.id = c.document_id where d.id is null"
            ).fetchone()[0]
        )
        totals = conn.execute(
            "select (select count(*) from rag_documents), (select count(*) from rag_chunks),"
            " (select count(*) from rag_documents where status = 'indexed')"
        ).fetchone()
    issues = (
        [{"kind": "indexed_without_chunks", "document_id": int(r[0]), "title": r[1]} for r in indexed_without_chunks]
        + [
            {"kind": "chunk_count_mismatch", "document_id": int(r[0]), "title": r[1], "recorded": int(r[2]), "actual": int(r[3])}
            for r in count_mismatch
        ]
        + [
            {"kind": "stale_embedding_version", "document_id": int(r[0]), "title": r[1], "found": r[2]}
            for r in stale_embeddings
        ]
        + [{"kind": "failed_document", "document_id": int(r[0]), "title": r[1], "reason": r[2]} for r in failed]
        + [
            {"kind": "stuck_processing", "document_id": int(r[0]), "title": r[1], "since": r[2].isoformat()}
            for r in stuck
        ]
        + ([{"kind": "orphan_chunks", "count": orphan_chunks}] if orphan_chunks else [])
    )
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "embedding_version": EMBED_VERSION,
        "documents": int(totals[0]),
        "indexed_documents": int(totals[2]),
        "chunks": int(totals[1]),
        "issues": issues,
        "ok": not issues,
    }


def record_query(entry: dict) -> None:
    with db.connection() as conn:
        conn.execute(
            "insert into rag_query_log (trace_id, question, operation, status, top_source, best_similarity,"
            " passage_count, embed_ms, search_ms, answer_ms, collections, document_id, request_id, cached,"
            " session_id)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " on conflict (trace_id) do nothing",
            (
                entry["trace_id"],
                entry["question"][:500],
                entry["operation"],
                entry["status"],
                entry.get("top_source"),
                entry.get("best_similarity"),
                entry.get("passage_count", 0),
                entry.get("embed_ms"),
                entry.get("search_ms"),
                entry.get("answer_ms"),
                entry.get("collections"),
                entry.get("document_id"),
                entry.get("request_id"),
                bool(entry.get("cached", False)),
                entry.get("session_id"),
            ),
        )
        conn.commit()


def recent_queries(limit: int = 20, session_id: str | None = None) -> list[dict]:
    """One caller's questions. The log holds other people's words, so it is never global."""
    with db.connection() as conn:
        rows = conn.execute(
            "select trace_id, question, operation, status, top_source, best_similarity, passage_count,"
            " embed_ms, search_ms, answer_ms, created_at, collections, document_id, request_id, cached"
            " from rag_query_log where session_id is not distinct from %s order by id desc limit %s",
            (session_id, limit),
        ).fetchall()
    return [
        {
            "trace_id": row[0],
            "question": row[1],
            "operation": row[2],
            "status": row[3],
            "top_source": row[4],
            "best_similarity": row[5],
            "passages": int(row[6]),
            "embed_ms": row[7],
            "search_ms": row[8],
            "answer_ms": row[9],
            "at": row[10].isoformat(),
            "collections": row[11] or "",
            "document_id": row[12],
            "request_id": row[13],
            "cached": bool(row[14]),
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Document inspection, file upload, embedding versions
# ---------------------------------------------------------------------------

ALLOWED_UPLOAD_SUFFIXES = (".md", ".markdown", ".txt")


def get_document(document_id: int, chunk_limit: int = 25) -> dict:
    """One document with its real metadata and the first chunks' provenance."""
    with db.connection() as conn:
        row = conn.execute(
            "select d.id, c.name, d.title, d.source_path, d.url, d.licence, d.commit_sha, d.chunk_count,"
            " d.status, d.content_hash, d.byte_size, d.failure_reason, d.embedding_version,"
            " d.created_at, d.updated_at, coalesce(length(d.raw_text), 0)"
            " from rag_documents d left join rag_collections c on c.id = d.collection_id"
            " where d.id = %s",
            (document_id,),
        ).fetchone()
        if not row:
            raise CorpusError(f"Document {document_id} does not exist.", status_code=404, code="document_not_found")
        chunks = conn.execute(
            "select ord, heading_path, char_start, char_end, length(text), left(text, 160)"
            " from rag_chunks where document_id = %s order by ord limit %s",
            (document_id, chunk_limit),
        ).fetchall()
    return {
        "id": int(row[0]),
        "collection": row[1],
        "title": row[2],
        "source_path": row[3],
        "url": row[4],
        "licence": row[5],
        "commit_sha": row[6],
        "chunk_count": int(row[7]),
        "status": row[8],
        "content_hash": row[9],
        "byte_size": row[10],
        "failure_reason": row[11],
        "embedding_version": row[12],
        "created_at": row[13].isoformat(),
        "updated_at": row[14].isoformat(),
        "source_chars": int(row[15]),
        "chunks": [
            {
                "ord": int(chunk[0]),
                "heading_path": chunk[1],
                "char_start": int(chunk[2]),
                "char_end": int(chunk[3]),
                "chars": int(chunk[4]),
                "preview": chunk[5],
            }
            for chunk in chunks
        ],
        "chunks_shown": len(chunks),
    }


def upload_file(
    filename: str,
    data: bytes,
    title: str | None = None,
    collection: str | None = None,
    licence: str | None = None,
    url: str | None = None,
    wait: bool = True,
) -> dict:
    """Ingest an uploaded markdown or text file as one document.

    The file is decoded strictly: a binary upload is refused rather than indexed as
    mojibake, and the size limit is enforced on the bytes before anything is stored.
    """
    name = (filename or "").strip().replace("\\", "/").split("/")[-1]
    if not name:
        raise CorpusError("A file name is required.", code="filename_required")
    if not name.lower().endswith(ALLOWED_UPLOAD_SUFFIXES):
        raise CorpusError(
            f"{name} is not a supported file type. Upload markdown or plain text"
            f" ({', '.join(ALLOWED_UPLOAD_SUFFIXES)}).",
            code="unsupported_file_type",
        )
    if not data:
        raise CorpusError(f"{name} is empty.", code="empty_file")
    if len(data) > UPLOAD_MAX_BYTES:
        raise CorpusError(
            f"{name} is {len(data)} bytes; the upload limit is {UPLOAD_MAX_BYTES} bytes.",
            code="document_too_large",
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CorpusError(f"{name} is not valid UTF-8 text: {exc}", code="not_utf8") from exc
    return upload_document(
        {
            "title": (title or "").strip() or name,
            "text": text,
            "collection": collection,
            "source_path": f"upload/{name}",
            "licence": licence,
            "url": url,
        },
        wait=wait,
    )


def embedding_versions() -> dict:
    """Which embedding versions are actually in the index, and how much is stale."""
    with db.connection() as conn:
        rows = conn.execute(
            "select d.embedding_version, count(*) as documents, coalesce(sum(d.chunk_count), 0) as chunks,"
            " count(*) filter (where d.status = 'indexed') as indexed"
            " from rag_documents d group by d.embedding_version order by documents desc"
        ).fetchall()
        stale = conn.execute(
            "select id, title, embedding_version from rag_documents"
            " where status = 'indexed' and embedding_version <> %s order by id",
            (EMBED_VERSION,),
        ).fetchall()
    return {
        "current_version": EMBED_VERSION,
        "current_model": EMBED_MODEL,
        "versions": [
            {
                "version": row[0],
                "documents": int(row[1]),
                "indexed_documents": int(row[3]),
                "chunks": int(row[2]),
                "is_current": row[0] == EMBED_VERSION,
            }
            for row in rows
        ],
        "stale_documents": [
            {"id": int(row[0]), "title": row[1], "embedding_version": row[2]} for row in stale
        ],
    }


def reindex_stale(limit: int = 25) -> dict:
    """Re-embed documents whose embedding version is not the current one.

    Each document is rebuilt through the same path as a manual re-index, so a
    failure lands on that document as `failed` with its reason and the rest still
    run. Nothing is reported as migrated that did not come back `indexed`.
    """
    stale = embedding_versions()["stale_documents"]
    batch = stale[: max(1, limit)]
    results = []
    for entry in batch:
        try:
            outcome = reindex_document(entry["id"])
            results.append(
                {
                    "document_id": entry["id"],
                    "title": entry["title"],
                    "ok": True,
                    "chunks_before": outcome["chunks_before"],
                    "chunks_after": outcome["chunks_after"],
                    "embedding_version": outcome["embedding_version_after"],
                }
            )
        except CorpusError as exc:
            results.append(
                {"document_id": entry["id"], "title": entry["title"], "ok": False, "error": str(exc), "code": exc.code}
            )
    remaining = len(embedding_versions()["stale_documents"])
    return {
        "current_version": EMBED_VERSION,
        "attempted": len(batch),
        "succeeded": sum(1 for item in results if item["ok"]),
        "failed": sum(1 for item in results if not item["ok"]),
        "remaining_stale": remaining,
        "results": results,
    }


# ---------------------------------------------------------------------------
# Saved test queries
# ---------------------------------------------------------------------------


def _clean_scope(collections) -> str:
    if isinstance(collections, str):
        items = [piece.strip() for piece in collections.split(",")]
    else:
        items = [str(piece).strip() for piece in (collections or [])]
    return ",".join(sorted({item for item in items if item}))


def list_saved_queries(session_id: str | None = None) -> list[dict]:
    with db.connection() as conn:
        rows = conn.execute(
            "select id, label, question, collections, top_k, threshold, notes, created_at"
            " from rag_saved_queries where session_id is not distinct from %s order by id desc",
            (session_id,),
        ).fetchall()
    return [
        {
            "id": int(row[0]),
            "label": row[1],
            "question": row[2],
            "collections": [piece for piece in (row[3] or "").split(",") if piece],
            "top_k": row[4],
            "threshold": row[5],
            "notes": row[6],
            "created_at": row[7].isoformat(),
        }
        for row in rows
    ]


def create_saved_query(payload: dict) -> dict:
    label = (payload.get("label") or "").strip()
    question = (payload.get("question") or "").strip()
    notes = (payload.get("notes") or "").strip()
    if len(label) < 2:
        raise CorpusError("A label of at least 2 characters is required.", code="label_required")
    if len(question) < 3:
        raise CorpusError("A question of at least 3 characters is required.", code="question_required")
    top_k = payload.get("top_k")
    threshold = payload.get("threshold")
    if top_k is not None and not (1 <= int(top_k) <= 12):
        raise CorpusError("top_k must be between 1 and 12.", code="invalid_top_k")
    if threshold is not None and not (0.0 <= float(threshold) <= 1.0):
        raise CorpusError("threshold must be between 0 and 1.", code="invalid_threshold")
    with db.connection() as conn:
        row = conn.execute(
            "insert into rag_saved_queries (label, question, collections, top_k, threshold, notes,"
            " session_id) values (%s, %s, %s, %s, %s, %s, %s) returning id, created_at",
            (
                label[:80],
                question[:500],
                _clean_scope(payload.get("collections")),
                None if top_k is None else int(top_k),
                None if threshold is None else float(threshold),
                notes[:500],
                payload.get("session_id"),
            ),
        ).fetchone()
        conn.commit()
    return {
        "id": int(row[0]),
        "label": label[:80],
        "question": question[:500],
        "collections": [piece for piece in _clean_scope(payload.get("collections")).split(",") if piece],
        "top_k": None if top_k is None else int(top_k),
        "threshold": None if threshold is None else float(threshold),
        "notes": notes[:500],
        "created_at": row[1].isoformat(),
    }


def get_saved_query(query_id: int, session_id: str | None = None) -> dict:
    for entry in list_saved_queries(session_id):
        if entry["id"] == query_id:
            return entry
    raise CorpusError(f"Saved query {query_id} does not exist.", status_code=404, code="saved_query_not_found")


def delete_saved_query(query_id: int, session_id: str | None = None) -> dict:
    with db.connection() as conn:
        result = conn.execute(
            "delete from rag_saved_queries where id = %s and session_id is not distinct from %s",
            (query_id, session_id),
        )
        conn.commit()
    if not result.rowcount:
        raise CorpusError(f"Saved query {query_id} does not exist.", status_code=404, code="saved_query_not_found")
    return {"deleted": True, "id": query_id}


# ---------------------------------------------------------------------------
# Evaluation dataset
# ---------------------------------------------------------------------------


def list_eval_cases(active_only: bool = False, session_id: str | None = None) -> list[dict]:
    """The published dataset by default; a caller's own cases only when asked for.

    A run evaluates the published dataset (rows with no session), so a visitor adding
    cases cannot change the numbers the site publishes.
    """
    clauses = []
    if active_only:
        clauses.append("active")
    if session_id is None:
        clauses.append("session_id is null")  # the published dataset, which runs evaluate
        params: tuple = ()
    else:
        clauses.append("session_id = %s")
        params = (session_id,)
    where = " where " + " and ".join(clauses)
    with db.connection() as conn:
        rows = conn.execute(
            "select id, question, expected_source, required_facts, must_refuse, active, created_at, suite"
            " from rag_eval_cases" + where + " order by id",
            params,
        ).fetchall()
    return [
        {
            "id": int(row[0]),
            "question": row[1],
            "expected_source": row[2],
            "required_facts": list(row[3] or []),
            "must_refuse": bool(row[4]),
            "active": bool(row[5]),
            "created_at": row[6].isoformat(),
            "suite": row[7],
        }
        for row in rows
    ]


def create_eval_case(payload: dict) -> dict:
    question = (payload.get("question") or "").strip()
    expected_source = (payload.get("expected_source") or "").strip()
    facts = payload.get("required_facts") or []
    must_refuse = bool(payload.get("must_refuse"))
    if len(question) < 3:
        raise CorpusError("A question of at least 3 characters is required.", code="question_required")
    if not must_refuse and not expected_source:
        raise CorpusError(
            "Give the source file this question should retrieve, or mark the case as one that must be refused.",
            code="case_needs_expectation",
        )
    if isinstance(facts, str):
        facts = [piece.strip() for piece in facts.split(",") if piece.strip()]
    facts = [str(fact).strip()[:120] for fact in facts if str(fact).strip()]
    suite = (payload.get("suite") or "custom").strip()[:40] or "custom"
    with db.connection() as conn:
        try:
            row = conn.execute(
                "insert into rag_eval_cases (question, expected_source, required_facts, must_refuse, suite,"
                " session_id) values (%s, %s, %s::jsonb, %s, %s, %s) returning id, created_at",
                (question[:500], expected_source[:300], json.dumps(facts), must_refuse, suite,
                 payload.get("session_id")),
            ).fetchone()
        except psycopg.errors.UniqueViolation as exc:
            conn.rollback()
            raise CorpusError(
                "That question is already in the evaluation dataset.", status_code=409, code="duplicate_case"
            ) from exc
        conn.commit()
    return {
        "id": int(row[0]),
        "question": question[:500],
        "expected_source": expected_source[:300],
        "required_facts": facts,
        "must_refuse": must_refuse,
        "active": True,
        "created_at": row[1].isoformat(),
        "suite": suite,
    }


def set_eval_case_active(case_id: int, active: bool, session_id: str | None = None) -> dict:
    with db.connection() as conn:
        result = conn.execute(
            "update rag_eval_cases set active = %s where id = %s and session_id is not distinct from %s",
            (active, case_id, session_id),
        )
        conn.commit()
    if not result.rowcount:
        raise CorpusError(f"Eval case {case_id} does not exist.", status_code=404, code="case_not_found")
    return {"id": case_id, "active": active}


def delete_eval_case(case_id: int, session_id: str | None = None) -> dict:
    with db.connection() as conn:
        result = conn.execute(
            "delete from rag_eval_cases where id = %s and session_id is not distinct from %s",
            (case_id, session_id),
        )
        conn.commit()
    if not result.rowcount:
        raise CorpusError(f"Eval case {case_id} does not exist.", status_code=404, code="case_not_found")
    return {"deleted": True, "id": case_id}


def seed_eval_cases() -> int:
    """Load the shipped labelled cases into an empty dataset. Idempotent."""
    with db.connection() as conn:
        existing = int(conn.execute("select count(*) from rag_eval_cases").fetchone()[0])
    if existing:
        return 0
    path = Path(__file__).resolve().parents[1] / "evals" / "cases.json"
    if not path.exists():
        return 0
    cases = json.loads(path.read_text())
    inserted = 0
    with db.connection() as conn:
        for case in cases:
            result = conn.execute(
                "insert into rag_eval_cases (question, expected_source, required_facts, must_refuse)"
                " values (%s, %s, %s::jsonb, %s) on conflict (question) do nothing",
                (
                    case["question"][:500],
                    (case.get("expected_source") or "")[:300],
                    json.dumps(case.get("required_facts", [])),
                    bool(case.get("expect_no_evidence")),
                ),
            )
            inserted += int(result.rowcount or 0)
        conn.commit()
    return inserted


def fail_stuck_processing(minutes: int = 30) -> int:
    """Close out ingestions that were interrupted and would otherwise sit in
    `processing` for ever. Called at startup, so a redeploy tidies up after a
    request that died mid-ingest."""
    with db.connection() as conn:
        result = conn.execute(
            "update rag_documents set status = 'failed', updated_at = now(), failure_reason = %s"
            " where status = 'processing' and updated_at < now() - (%s || ' minutes')::interval",
            (
                "Ingestion did not finish: the request ended before the document was indexed."
                " Re-index it or upload it again.",
                str(int(minutes)),
            ),
        )
        conn.commit()
    return int(result.rowcount or 0)


def close_interrupted_eval_runs(minutes: int = 30) -> int:
    """A run whose process died stays `running` for ever otherwise. Called at
    startup, so a deploy that killed an eval leaves an interrupted run with its
    partial case results rather than a phantom."""
    with db.connection() as conn:
        result = conn.execute(
            "update rag_eval_runs set status = 'interrupted', finished_at = now()"
            " where status = 'running' and started_at < now() - (%s || ' minutes')::interval",
            (str(int(minutes)),),
        )
        conn.commit()
    return int(result.rowcount or 0)


INDEX_SEMAPHORE = threading.Semaphore(1)


def _index_in_background(document_id: int, text: str) -> None:
    """Index a document outside the request, one at a time."""
    with INDEX_SEMAPHORE:
        try:
            index_document(document_id, text)
        except Exception as exc:  # the failure is already recorded on the row
            print(f"background ingestion failed for document {document_id}: {type(exc).__name__}: {exc}", flush=True)


def index_document(document_id: int, text: str) -> dict:
    """Chunk, embed and store a document that already has a row."""
    try:
        chunks = chunk_markdown(text)
        if not chunks:
            raise CorpusError("No indexable text was found in this document.", code="nothing_to_index")
        with db.connection() as conn:
            for start in range(0, len(chunks), 64):
                batch = chunks[start : start + 64]
                vectors = embed_documents([chunk.text for chunk in batch])
                with conn.cursor() as cursor:
                    cursor.executemany(
                        "insert into rag_chunks (document_id, ord, heading_path, text, char_start, char_end, embedding)"
                        " values (%s, %s, %s, %s, %s, %s, %s)",
                        [
                            (document_id, chunk.ord, chunk.heading_path, chunk.text, chunk.char_start, chunk.char_end, vector)
                            for chunk, vector in zip(batch, vectors)
                        ],
                    )
            conn.execute(
                "update rag_documents set status = 'indexed', chunk_count = %s, updated_at = now() where id = %s",
                (len(chunks), document_id),
            )
            conn.commit()
    except Exception as exc:  # ingestion failure is a visible state, not a 500
        with db.connection() as conn:
            conn.execute("delete from rag_chunks where document_id = %s", (document_id,))
            conn.execute(
                "update rag_documents set status = 'failed', chunk_count = 0, failure_reason = %s,"
                " updated_at = now() where id = %s",
                (f"{type(exc).__name__}: {exc}"[:500], document_id),
            )
            conn.commit()
        raise CorpusError(
            f"Ingestion failed for document {document_id} and it is marked failed: {exc}",
            status_code=422,
            code="ingestion_failed",
        ) from exc
    return {"document_id": document_id, "chunks": len(chunks), "status": "indexed"}


def repair_failed_documents(limit: int = 5) -> dict:
    """Re-index documents that failed and still hold their source text.

    A document that fails ingestion is left `failed` with 0 chunks, and nothing in the app ever
    tries again: the shared corpus is read-only for visitors, so the re-index route refuses it,
    and the dashboard shows a document nobody can search. Its source text is on the row, so the
    repair needs no upload and no operator. Called at startup, so a deploy fixes what the last
    one broke; bounded, so a document that always fails cannot hold a boot open.
    """
    with db.connection() as conn:
        rows = conn.execute(
            "select id, title from rag_documents where status = 'failed' and raw_text is not null"
            " order by id limit %s",
            (max(1, limit),),
        ).fetchall()
    repaired, still_failing = [], []
    for document_id, title in rows:
        try:
            outcome = reindex_document(int(document_id))
            repaired.append({"document_id": int(document_id), "title": title, "chunks": outcome["chunks_after"]})
        except CorpusError as exc:
            still_failing.append({"document_id": int(document_id), "title": title, "error": str(exc), "code": exc.code})
    return {"attempted": len(rows), "repaired": repaired, "still_failing": still_failing}
