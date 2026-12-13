"""Load the real corpus into Postgres with pgvector embeddings.

Corpus: the FastAPI documentation source (MIT), fetched from GitHub at a pinned
commit. Re-running this replaces the corpus in full.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db  # noqa: E402
from app.chunking import chunk_markdown, document_title  # noqa: E402
from app.config import CORPUS_LICENCE  # noqa: E402
from app.embed import embed_documents  # noqa: E402

REPO_BLOB = "https://github.com/fastapi/fastapi/blob/{sha}/{path}"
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
    parser.add_argument("--batch", type=int, default=128)
    parser.add_argument("--reset", action="store_true", help="drop the corpus and re-ingest from scratch")
    parser.add_argument("--paths", default="", help="comma separated relative paths to ingest instead of the whole corpus")
    parser.add_argument("--shard", type=int, default=0, help="which slice of the files to ingest")
    parser.add_argument("--shards", type=int, default=1, help="how many slices to split the files into")
    args = parser.parse_args()

    root = Path(args.docs)
    files = sorted(path for path in root.rglob("*.md"))
    if args.paths:
        wanted = {item.strip() for item in args.paths.split(",") if item.strip()}
        files = [path for path in files if path.relative_to(root).as_posix() in wanted]
    if args.shards > 1:
        files = [path for index, path in enumerate(files) if index % args.shards == args.shard]
    if not files:
        print(f"no markdown under {root}", file=sys.stderr)
        return 1

    db.init_schema()
    total_chunks = 0
    with db.connection() as conn:
        if args.reset:
            conn.execute("truncate rag_chunks, rag_documents restart identity cascade")
            conn.commit()
        done = {
            row[0]
            for row in conn.execute(
                "select source_path from rag_documents where commit_sha = %s and chunk_count > 0",
                (args.sha,),
            ).fetchall()
        }
        skipped = 0
        for path in files:
            relative = path.relative_to(root).as_posix()
            if relative in done:
                skipped += 1
                continue
            markdown = path.read_text(encoding="utf-8")
            chunks = chunk_markdown(markdown)
            if not chunks:
                continue
            row = conn.execute(
                "insert into rag_documents (source_path, title, url, licence, commit_sha, chunk_count)"
                " values (%s, %s, %s, %s, %s, %s) returning id",
                (
                    relative,
                    document_title(markdown, relative),
                    site_url(relative),
                    CORPUS_LICENCE,
                    args.sha,
                    len(chunks),
                ),
            ).fetchone()
            document_id = int(row[0])
            for start in range(0, len(chunks), args.batch):
                batch = chunks[start : start + args.batch]
                vectors = embed_documents([chunk.text for chunk in batch])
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
            total_chunks += len(chunks)
            print(f"{relative}: {len(chunks)} chunks", flush=True)
        digest = hashlib.sha256(json.dumps(sorted(p.name for p in files)).encode()).hexdigest()[:12]
    print(f"ingested {len(files) - skipped} documents, {total_chunks} new chunks, {skipped} already present, file-set {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
