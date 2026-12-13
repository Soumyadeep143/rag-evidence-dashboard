from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app import main as main_module


@contextmanager
def fake_connection():
    yield None


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main_module.db, "connection", fake_connection)
    monkeypatch.setattr(main_module.db, "corpus_stats", lambda: {"documents": 3, "chunks": 9})
    monkeypatch.setattr(main_module, "embed_query", lambda text: [0.0] * 384)
    return TestClient(main_module.app)


def hit(similarity, source="tutorial/body.md", document="Body"):
    return {
        "chunk_id": 1,
        "heading_path": "Body",
        "text": "Declare a body with a Pydantic model.",
        "char_start": 10,
        "char_end": 40,
        "document": document,
        "url": "https://example.test/body/",
        "source_path": source,
        "similarity": similarity,
    }


def test_health_reports_corpus_and_models(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["documents"] == 3
    assert body["answer_model"]
    assert body["threshold"] > 0


def test_nothing_above_threshold_is_a_refusal(client, monkeypatch):
    monkeypatch.setattr(main_module.retrieve, "search", lambda conn, vec, k: [hit(0.05)])
    called = {"answer": False}
    monkeypatch.setattr(
        main_module.answer_mod, "generate", lambda *a, **k: called.__setitem__("answer", True)
    )
    body = client.post("/ask", json={"question": "unrelated question about tyres"}).json()
    assert body["status"] == "no_evidence"
    assert body["answer"] is None
    assert body["passages"] == []
    assert called["answer"] is False, "the answer model must not be called without evidence"


def test_passages_above_threshold_are_returned_with_provenance(client, monkeypatch):
    monkeypatch.setattr(main_module.retrieve, "search", lambda conn, vec, k: [hit(0.71), hit(0.12)])
    monkeypatch.setattr(
        main_module.answer_mod,
        "generate",
        lambda question, passages: {
            "answer": "Use a model [1].",
            "status": "answered",
            "citations": [1],
            "model": "test-model",
            "answer_ms": 5,
        },
    )
    body = client.post("/ask", json={"question": "how do I declare a body"}).json()
    assert body["status"] == "answered"
    assert body["citations"] == [1]
    assert body["passages"][0]["similarity"] == 0.71
    assert body["passages"][0]["source_path"] == "tutorial/body.md"
    assert body["passages"][0]["char_start"] == 10
    assert len(body["below_threshold"]) == 1


def test_embedding_failure_is_a_503(client, monkeypatch):
    def boom(text):
        raise RuntimeError("model not loaded")

    monkeypatch.setattr(main_module, "embed_query", boom)
    response = client.post("/ask", json={"question": "anything at all"})
    assert response.status_code == 503
