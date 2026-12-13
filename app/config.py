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
