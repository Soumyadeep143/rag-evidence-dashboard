"""Local embedding model (ONNX, no API key).

One process-wide instance: loading the model costs more than embedding a query.
"""
from __future__ import annotations

from functools import lru_cache

from fastembed import TextEmbedding

from .config import EMBED_MODEL


@lru_cache(maxsize=1)
def model() -> TextEmbedding:
    return TextEmbedding(model_name=EMBED_MODEL)


def embed_query(text: str) -> list[float]:
    vector = next(iter(model().query_embed([text])))
    return [float(x) for x in vector]


def embed_documents(texts: list[str]) -> list[list[float]]:
    return [[float(x) for x in vector] for vector in model().embed(texts)]
