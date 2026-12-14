"""Runtime configuration, read from the environment once."""
from __future__ import annotations

import os

EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
EMBED_DIM = 384
ANSWER_MODEL = os.getenv("ANSWER_MODEL", "openai/gpt-oss-120b")
GROQ_BASE = os.getenv("GROQ_BASE", "https://api.groq.com/openai/v1")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
TOP_K = int(os.getenv("TOP_K", "6"))
# Measured on this corpus with bge-small-en-v1.5 (cosine): questions this corpus
# answers score 0.76-0.83 at the top hit, questions it cannot answer score
# 0.49-0.57. 0.65 sits inside that gap rather than being a guess.
THRESHOLD = float(os.getenv("RELEVANCE_THRESHOLD", "0.65"))
CORPUS_NAME = os.getenv("CORPUS_NAME", "FastAPI documentation")
CORPUS_LICENCE = os.getenv("CORPUS_LICENCE", "MIT")

# Bumped when the embedding model or the chunker changes, so a mixed index is
# detectable instead of silently half-stale.
EMBED_VERSION = os.getenv("EMBED_VERSION", "bge-small-en-v1.5/onnx/1")
CHUNK_TARGET = int(os.getenv("CHUNK_TARGET", "900"))
CHUNK_MAX = int(os.getenv("CHUNK_MAX", "1400"))
CHUNK_MIN = int(os.getenv("CHUNK_MIN", "160"))
CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", "120"))
UPLOAD_MAX_CHARS = int(os.getenv("UPLOAD_MAX_CHARS", "400000"))
UPLOAD_MAX_BYTES = int(os.getenv("UPLOAD_MAX_BYTES", "1500000"))
# Mutating requests allowed per client per minute; 0 disables the limiter.
WRITE_RATE_LIMIT = int(os.getenv("WRITE_RATE_LIMIT", "30"))
DEFAULT_COLLECTION = os.getenv("DEFAULT_COLLECTION", "fastapi-docs")
# "dense" (cosine only) or "hybrid" (cosine fused with lexical ranks). Default is
# dense until a measured eval run says hybrid is better on this corpus.
RETRIEVAL_MODE = os.getenv("RETRIEVAL_MODE", "dense").strip().lower() or "dense"

# The corpus is shared: every visitor's answers come from the same documents, so an
# open write surface lets anyone change what the site serves. When WRITE_TOKEN is set
# every mutating request must present it in X-Write-Token. Unset means writes are open,
# which /health reports rather than leaving the state to be guessed.
WRITE_TOKEN = os.getenv("WRITE_TOKEN", "").strip()
