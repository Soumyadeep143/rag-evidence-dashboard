"""Vector search over the ingested corpus, with an explicit scope.

A collection is a knowledge collection, not a label: retrieval is scoped by it,
so documents never leak between collections. The same statement carries the
document and heading filters the inspection view needs.

Filters are applied after the vector ordering (pgvector walks the HNSW index and
the predicates discard rows), so a narrow scope can return fewer than `top_k`
passages. That is reported as fewer passages, never padded from outside the scope.
"""
from __future__ import annotations

import psycopg

SQL = """
select c.id,
       c.heading_path,
       c.text,
       c.char_start,
       c.char_end,
       d.title,
       d.url,
       d.source_path,
       coalesce(col.name, ''),
       d.id,
       1 - (c.embedding <=> %(qvec)s::vector) as similarity
from rag_chunks c
join rag_documents d on d.id = c.document_id
left join rag_collections col on col.id = d.collection_id
where d.status = 'indexed'
  and (%(collections)s::text[] is null or col.name = any(%(collections)s::text[]))
  and (%(document_id)s::int is null or d.id = %(document_id)s)
  and (%(heading)s::text is null or c.heading_path ilike %(heading)s)
  and (%(source_path)s::text is null or d.source_path ilike %(source_path)s)
order by c.embedding <=> %(qvec)s::vector
limit %(k)s
"""


def search(
    conn: psycopg.Connection,
    query_vector: list[float],
    top_k: int,
    collections: list[str] | None = None,
    document_id: int | None = None,
    heading: str | None = None,
    source_path: str | None = None,
) -> list[dict]:
    params = {
        "qvec": query_vector,
        "k": top_k,
        "collections": collections or None,
        "document_id": document_id,
        "heading": f"%{heading}%" if heading else None,
        "source_path": f"%{source_path}%" if source_path else None,
    }
    rows = conn.execute(SQL, params).fetchall()
    return [
        {
            "chunk_id": int(row[0]),
            "heading_path": row[1],
            "text": row[2],
            "char_start": int(row[3]),
            "char_end": int(row[4]),
            "document": row[5],
            "url": row[6],
            "source_path": row[7],
            "collection": row[8],
            "document_id": int(row[9]),
            "similarity": float(row[10]),
        }
        for row in rows
    ]
