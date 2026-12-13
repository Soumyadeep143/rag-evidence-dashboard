"""Search over the ingested corpus, with an explicit scope.

A collection is a knowledge collection, not a label: retrieval is scoped by it,
so documents never leak between collections. The same statement carries the
document and heading filters the inspection view needs.

Two modes:

- `dense` (default): cosine similarity over pgvector, as before.
- `hybrid`: the same dense ranking fused with a lexical ranking (Postgres full-text
  over the chunk text) using reciprocal rank fusion. Fusion works on ranks rather
  than scores because a cosine similarity and a `ts_rank_cd` value are not on the
  same scale; the fused score is a ranking device, not a similarity, so the
  reported `similarity` stays the cosine value a reader can interpret.

Filters are applied inside both rankings, so a narrow scope can return fewer than
`top_k` passages. That is reported as fewer passages, never padded from outside
the scope.
"""
from __future__ import annotations

import psycopg

FILTERS = """
  and (%(collections)s::text[] is null or col.name = any(%(collections)s::text[]))
  and (%(document_id)s::int is null or d.id = %(document_id)s)
  and (%(heading)s::text is null or c.heading_path ilike %(heading)s)
  and (%(source_path)s::text is null or d.source_path ilike %(source_path)s)
"""

DENSE_SQL = f"""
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
       1 - (c.embedding <=> %(qvec)s::vector) as similarity,
       null::double precision as fused
from rag_chunks c
join rag_documents d on d.id = c.document_id
left join rag_collections col on col.id = d.collection_id
where d.status = 'indexed'
{FILTERS}
order by c.embedding <=> %(qvec)s::vector
limit %(k)s
"""

HYBRID_SQL = f"""
with dense as (
  select c.id, row_number() over (order by c.embedding <=> %(qvec)s::vector) as rank,
         1 - (c.embedding <=> %(qvec)s::vector) as similarity
  from rag_chunks c
  join rag_documents d on d.id = c.document_id
  left join rag_collections col on col.id = d.collection_id
  where d.status = 'indexed'
  {FILTERS}
  order by c.embedding <=> %(qvec)s::vector
  limit %(pool)s
),
lexical as (
  select c.id, row_number() over (order by ts_rank_cd(c.tsv, q) desc) as rank
  from rag_chunks c
  join rag_documents d on d.id = c.document_id
  left join rag_collections col on col.id = d.collection_id,
       websearch_to_tsquery('english', %(question)s) q
  where d.status = 'indexed' and c.tsv @@ q
  {FILTERS}
  order by ts_rank_cd(c.tsv, q) desc
  limit %(pool)s
),
fused as (
  select coalesce(d.id, l.id) as chunk_id,
         coalesce(1.0 / (60 + d.rank), 0) + coalesce(1.0 / (60 + l.rank), 0) as score,
         d.similarity
  from dense d full outer join lexical l on l.id = d.id
)
select c.id,
       c.heading_path,
       c.text,
       c.char_start,
       c.char_end,
       doc.title,
       doc.url,
       doc.source_path,
       coalesce(col.name, ''),
       doc.id,
       coalesce(f.similarity, 1 - (c.embedding <=> %(qvec)s::vector)) as similarity,
       f.score as fused
from fused f
join rag_chunks c on c.id = f.chunk_id
join rag_documents doc on doc.id = c.document_id
left join rag_collections col on col.id = doc.collection_id
order by f.score desc, c.id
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
    mode: str = "dense",
    question: str | None = None,
) -> list[dict]:
    params = {
        "qvec": query_vector,
        "k": top_k,
        "pool": max(top_k * 4, 24),
        "question": question or "",
        "collections": collections or None,
        "document_id": document_id,
        "heading": f"%{heading}%" if heading else None,
        "source_path": f"%{source_path}%" if source_path else None,
    }
    if mode == "hybrid" and (question or "").strip():
        rows = conn.execute(HYBRID_SQL, params).fetchall()
    else:
        rows = conn.execute(DENSE_SQL, params).fetchall()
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
            "fused": float(row[11]) if row[11] is not None else None,
        }
        for row in rows
    ]
