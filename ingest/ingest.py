"""Load the real corpus into Postgres with pgvector embeddings.

Corpus: the FastAPI documentation source (MIT), fetched from GitHub at a pinned
commit. Resumable: a document left in `processing` by an interrupted run continues
from the chunks that are already stored, so a large file can be finished across
several runs instead of losing all of its embedding work.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import corpus as corpus_mod  # noqa: E402
from app import db  # noqa: E402
from app.chunking import chunk_markdown, document_title  # noqa: E402
from app.config import CORPUS_LICENCE, DEFAULT_COLLECTION  # noqa: E402
from app.embed import embed_documents  # noqa: E402

SITE = "https://fastapi.tiangolo.com"


def site_url(relative: str) -> str:
    """Map a docs source path to the page a reader can open."""
    stem = relative
    if stem.endswith("index.md"):
        stem = stem[: -len("index.md")]
    elif stem.endswith(".md"):
        stem = stem[: -len(".md")] + "/"
    return f"{SITE}/{stem}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--docs", default=str(Path.home() / "corpus_raw/fastapi-master/docs/en/docs"))
    parser.add_argument("--sha", required=True)
    parser.add_argument("--batch", type=int, default=64)
    parser.add_argument("--reset", action="store_true", help="drop the corpus and re-ingest from scratch")
    parser.add_argument("--paths", default="", help="comma separated relative paths instead of the whole corpus")
    parser.add_argument("--shard", type=int, default=0)
    parser.add_argument("--shards", type=int, default=1)
    args = parser.parse_args()

    root = Path(args.docs)
    files = sorted(path for path in root.rglob("*.md"))
    if not files:
        print(f"no markdown under {root}", file=sys.stderr)
        return 1
    if args.paths:
        wanted = {item.strip() for item in args.paths.split(",") if item.strip()}
        files = [path for path in files if path.relative_to(root).as_posix() in wanted]
    if args.shards > 1:
        files = [path for index, path in enumerate(files) if index % args.shards == args.shard]

    db.init_schema()
    collection = corpus_mod.ensure_default_collection(DEFAULT_COLLECTION)
    total_new = 0
    finished = 0
    resumed = 0

    for path in files:
        relative = path.relative_to(root).as_posix()
        markdown = path.read_text(encoding="utf-8")
        chunks = chunk_markdown(markdown)
        if not chunks:
            continue
        with db.connection() as conn:
            row = conn.execute(
                "select id, status from rag_documents where collection_id = %s and source_path = %s",
                (collection["id"], relative),
            ).fetchone()
            if row and row[1] == "indexed":
                print(f"{relative}: already indexed, skipped", flush=True)
                continue
            if row:
                document_id = int(row[0])
                resumed += 1
                print(f"{relative}: resuming document {document_id}", flush=True)
            else:
                document_id = int(
                    conn.execute(
                        "insert into rag_documents (collection_id, source_path, title, url, licence,"
                        " commit_sha, chunk_count, status, byte_size, raw_text)"
                        " values (%s, %s, %s, %s, %s, %s, 0, 'processing', %s, %s) returning id",
                        (
                            collection["id"],
                            relative,
                            document_title(markdown, relative),
                            site_url(relative),
                            CORPUS_LICENCE,
                            args.sha,
                            len(markdown.encode("utf-8")),
                            markdown,
                        ),
                    ).fetchone()[0]
                )
            conn.commit()
            stored = {
                int(r[0])
                for r in conn.execute(
                    "select ord from rag_chunks where document_id = %s", (document_id,)
                ).fetchall()
            }

        for start in range(0, len(chunks), args.batch):
            batch = [chunk for chunk in chunks[start : start + args.batch] if chunk.ord not in stored]
            if not batch:
                continue
            vectors = embed_documents([chunk.text for chunk in batch])
            with db.connection() as conn:
                with conn.cursor() as cursor:
                    cursor.executemany(
                        "insert into rag_chunks (document_id, ord, heading_path, text, char_start,"
                        " char_end, embedding) values (%s, %s, %s, %s, %s, %s, %s)",
                        [
                            (
                                document_id,
                                chunk.ord,
                                chunk.heading_path,
                                chunk.text,
                                chunk.char_start,
                                chunk.char_end,
                                vector,
                            )
                            for chunk, vector in zip(batch, vectors)
                        ],
                    )
                conn.commit()
                total_new += len(batch)
                done = int(
                    conn.execute("select count(*) from rag_chunks where document_id = %s", (document_id,)).fetchone()[0]
                )
            print(f"{relative}: {done}/{len(chunks)} chunks stored", flush=True)

        with db.connection() as conn:
            final = int(
                conn.execute("select count(*) from rag_chunks where document_id = %s", (document_id,)).fetchone()[0]
            )
            if final == len(chunks):
                conn.execute(
                    "update rag_documents set status = 'indexed', chunk_count = %s, updated_at = now() where id = %s",
                    (final, document_id),
                )
                finished += 1
            conn.commit()
        print(f"{relative}: {final}/{len(chunks)} chunks, status {'indexed' if final == len(chunks) else 'processing'}", flush=True)

    digest = hashlib.sha256(json.dumps(sorted(p.name for p in files)).encode()).hexdigest()[:12]
    print(f"files {len(files)}, finished {finished}, resumed {resumed}, new chunks {total_new}, file-set {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
