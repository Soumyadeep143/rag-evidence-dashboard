"""Vector search over the ingested corpus."""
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
       1 - (c.embedding <=> %(qvec)s::vector) as similarity
from rag_chunks c
join rag_documents d on d.id = c.document_id
order by c.embedding <=> %(qvec)s::vector
limit %(k)s
"""


def search(conn: psycopg.Connection, query_vector: list[float], top_k: int) -> list[dict]:
    rows = conn.execute(SQL, {"qvec": query_vector, "k": top_k}).fetchall()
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
            "similarity": float(row[8]),
        }
        for row in rows
    ]
