"""Corpus lifecycle: collections, documents, ingestion, deletion, consistency.

Uploaded documentation is the point of the product, so a document is a first
class row with a status a reader can see: queued -> processing -> indexed, or
failed with the reason. Deletion removes the chunks in the same transaction and
reports how many rows actually went, so "deleted" is a measured fact.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import psycopg

from . import db
from .chunking import chunk_markdown, document_title
from .config import (
    DEFAULT_COLLECTION,
    EMBED_MODEL,
    EMBED_VERSION,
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


def upload_document(payload: dict) -> dict:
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
            "select id, content_hash from rag_documents where source_path = %s", (source_path,)
        ).fetchone()
        if existing_path:
            raise CorpusError(
                f"The source path {source_path} is already used by document {int(existing_path[0])}."
                " Re-indexing replaces a document through delete then upload, so nothing is silently overwritten.",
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
            conn.execute(
                "delete from rag_chunks where document_id = %s", (document_id,)
            )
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

    return {
        "document": {
            "id": document_id,
            "collection": collection_name,
            "title": title,
            "source_path": source_path,
            "chunks": len(chunks),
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
            " passage_count, embed_ms, search_ms, answer_ms) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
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
            ),
        )
        conn.commit()


def recent_queries(limit: int = 20) -> list[dict]:
    with db.connection() as conn:
        rows = conn.execute(
            "select trace_id, question, operation, status, top_source, best_similarity, passage_count,"
            " embed_ms, search_ms, answer_ms, created_at from rag_query_log order by id desc limit %s",
            (limit,),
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
        }
        for row in rows
    ]
