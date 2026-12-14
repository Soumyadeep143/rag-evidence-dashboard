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
        "collection": "fastapi-docs",
        "document_id": 1,
        "similarity": similarity,
    }


def test_health_reports_corpus_and_models(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["documents"] == 3
    assert body["answer_model"]
    assert body["threshold"] > 0


def test_nothing_above_threshold_is_a_refusal(client, monkeypatch):
    monkeypatch.setattr(main_module.retrieve, "search", lambda conn, vec, k, **filters: [hit(0.05)])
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
    monkeypatch.setattr(main_module.retrieve, "search", lambda conn, vec, k, **filters: [hit(0.71), hit(0.12)])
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


def test_answer_model_outage_keeps_the_evidence_and_hides_the_plumbing(client, monkeypatch):
    monkeypatch.setattr(main_module.retrieve, "search", lambda conn, vec, k, **filters: [hit(0.8)])
    monkeypatch.setattr(
        main_module.answer_mod,
        "generate",
        lambda question, passages: {
            "answer": None,
            "status": "answer_unavailable",
            "citations": [],
            "model": "test-model",
            "answer_ms": 12,
            "provider_status": 429,
            "retryable": True,
            "note": "The answer model is busy or over its quota right now.",
        },
    )
    body = client.post("/ask", json={"question": "how do I add a response header"}).json()
    assert body["status"] == "answer_unavailable"
    assert body["retryable"] is True
    assert len(body["passages"]) == 1, "retrieval succeeded, so the evidence must still be shown"
    assert "429" not in str(body), "the provider status must not reach the visitor"


def test_repeated_question_is_served_from_cache(client, monkeypatch):
    calls = {"n": 0}

    def counted(question, passages):
        calls["n"] += 1
        return {"answer": "Use a model [1].", "status": "answered", "citations": [1],
                "model": "m", "answer_ms": 3}

    monkeypatch.setattr(main_module.retrieve, "search", lambda conn, vec, k, **filters: [hit(0.8)])
    monkeypatch.setattr(main_module.answer_mod, "generate", counted)
    first = client.post("/ask", json={"question": "cache me please"}).json()
    second = client.post("/ask", json={"question": "cache me please"}).json()
    assert calls["n"] == 1
    assert second.get("cached") is True and first["answer"] == second["answer"]


def test_embedding_failure_is_a_503(client, monkeypatch):
    def boom(text):
        raise RuntimeError("model not loaded")

    monkeypatch.setattr(main_module, "embed_query", boom)
    response = client.post("/ask", json={"question": "anything at all"})
    assert response.status_code == 503


def test_health_never_returns_the_database_exception(client, monkeypatch):
    """A public health endpoint must not hand out hosts, driver internals or DSNs."""
    import psycopg

    def boom():
        raise psycopg.OperationalError(
            'connection to server at "db.internal.example" (10.0.0.7), port 5432 failed: '
            "password authentication failed for user \"rag\""
        )

    monkeypatch.setattr(main_module.db, "corpus_stats", boom)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["database"] == "unreachable"
    text = response.text
    for secret in ("db.internal.example", "10.0.0.7", "password authentication", "OperationalError"):
        assert secret not in text, f"{secret!r} leaked through /health"
    assert body["error"] and "reachable" in body["error"]


def test_ask_passes_the_collection_scope_into_retrieval(client, monkeypatch):
    seen = {}

    def capture(conn, vector, top_k, **filters):
        seen.update(filters, top_k=top_k)
        return [hit(0.8)]

    monkeypatch.setattr(main_module.retrieve, "search", capture)
    monkeypatch.setattr(
        main_module.answer_mod,
        "generate",
        lambda question, passages: {"answer": "a [1].", "status": "answered", "citations": [1], "model": "m", "answer_ms": 1},
    )
    body = client.post(
        "/ask",
        json={"question": "how do I declare a body", "collections": ["other-docs"], "document_id": 7, "heading": "Body"},
    ).json()
    assert seen["collections"] == ["other-docs"]
    assert seen["document_id"] == 7
    assert seen["heading"] == "Body"
    assert body["filters"]["collections"] == ["other-docs"]


def test_ask_without_a_scope_does_not_filter(client, monkeypatch):
    seen = {}

    def capture(conn, vector, top_k, **filters):
        seen.update(filters)
        return [hit(0.8)]

    monkeypatch.setattr(main_module.retrieve, "search", capture)
    monkeypatch.setattr(
        main_module.answer_mod,
        "generate",
        lambda question, passages: {"answer": "a [1].", "status": "answered", "citations": [1], "model": "m", "answer_ms": 1},
    )
    client.post("/ask", json={"question": "how do I declare a body"})
    assert seen["collections"] is None
    assert seen["document_id"] is None


def test_compare_applies_each_configuration_to_the_same_ranked_list(client, monkeypatch):
    ranked = [hit(0.91), hit(0.80), hit(0.70), hit(0.60), hit(0.50)]
    monkeypatch.setattr(main_module.retrieve, "search", lambda conn, vec, k, **filters: ranked[:k])
    body = client.post(
        "/compare",
        json={
            "question": "how do dependencies with yield work",
            "configs": [
                {"label": "strict", "top_k": 2, "threshold": 0.85},
                {"label": "baseline", "top_k": 6, "threshold": 0.65},
                {"label": "loose", "top_k": 10, "threshold": 0.55},
            ],
        },
    ).json()
    by_label = {config["label"]: config for config in body["configs"]}
    assert by_label["strict"]["passage_count"] == 1
    assert by_label["baseline"]["passage_count"] == 3
    assert by_label["loose"]["passage_count"] == 4  # 0.50 sits under the 0.55 threshold
    assert by_label["strict"]["would_answer"] is True
    assert body["operation"] == "retrieval_comparison"


def test_compare_reports_a_configuration_that_would_refuse(client, monkeypatch):
    monkeypatch.setattr(main_module.retrieve, "search", lambda conn, vec, k, **filters: [hit(0.62)])
    body = client.post(
        "/compare",
        json={"question": "an unanswerable question", "configs": [{"label": "strict", "top_k": 4, "threshold": 0.75}]},
    ).json()
    assert body["configs"][0]["would_answer"] is False
    assert body["configs"][0]["passage_count"] == 0
    assert body["configs"][0]["dropped_by_threshold"][0]["similarity"] == 0.62


def test_write_rate_limit_stops_a_burst(client, monkeypatch):
    monkeypatch.setattr(main_module, "WRITE_RATE_LIMIT", 2)
    monkeypatch.setattr(main_module, "_WRITE_LOG", main_module.defaultdict(main_module.deque))
    monkeypatch.setattr(main_module.corpus_mod, "create_saved_query", lambda payload: {"id": 1, **payload})
    payload = {"label": "limit probe", "question": "does the limiter hold"}
    assert client.post("/saved-queries", json=payload).status_code == 200
    assert client.post("/saved-queries", json=payload).status_code == 200
    third = client.post("/saved-queries", json=payload)
    assert third.status_code == 429
    assert third.json()["detail"]["error"] == "rate_limited"
    assert third.headers["retry-after"].isdigit()


def test_ask_is_not_subject_to_the_write_limit(client, monkeypatch):
    """POST /ask is a read: it must keep working after the write burst is spent."""
    monkeypatch.setattr(main_module, "WRITE_RATE_LIMIT", 1)
    monkeypatch.setattr(main_module, "_WRITE_LOG", main_module.defaultdict(main_module.deque))
    monkeypatch.setattr(main_module.retrieve, "search", lambda conn, vec, k, **filters: [hit(0.8)])
    monkeypatch.setattr(
        main_module.answer_mod,
        "generate",
        lambda question, passages: {"answer": "a [1].", "status": "answered", "citations": [1], "model": "m", "answer_ms": 1},
    )
    for _ in range(3):
        assert client.post("/ask", json={"question": "how do I declare a body"}).status_code == 200


def test_documents_are_paginated_and_report_the_total(client, monkeypatch):
    rows = [{"id": index, "title": f"doc {index}"} for index in range(5)]
    monkeypatch.setattr(main_module.corpus_mod, "list_documents", lambda collection=None: rows)
    body = client.get("/documents?limit=2&offset=1").json()
    assert body["total"] == 5
    assert body["returned"] == 2
    assert body["offset"] == 1
    assert [document["id"] for document in body["documents"]] == [1, 2]


def test_documents_listing_without_a_limit_returns_everything(client, monkeypatch):
    rows = [{"id": index, "title": f"doc {index}"} for index in range(3)]
    monkeypatch.setattr(main_module.corpus_mod, "list_documents", lambda collection=None: rows)
    body = client.get("/documents").json()
    assert body["returned"] == 3
    assert body["limit"] is None


def test_every_response_carries_the_security_headers(client):
    response = client.get("/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-frame-options"] == "DENY"
    assert "geolocation=()" in response.headers["permissions-policy"]
    assert response.headers["x-request-id"]


SANDBOX_SESSION = {"x-session-id": "testsession1234"}


def test_write_without_a_session_is_refused(client):
    response = client.post("/documents", json={"title": "No session", "text": "x" * 60})
    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "session_required"


def test_upload_lands_in_the_callers_own_sandbox(client, monkeypatch):
    monkeypatch.setattr(main_module.corpus_mod, "ensure_default_collection", lambda name=None: {"name": name})
    seen = {}

    def fake_upload(payload, wait=True):
        seen.update(payload)
        return {"document": {"id": 5, "collection": payload["collection"], "status": "processing"}}

    monkeypatch.setattr(main_module.corpus_mod, "upload_document", fake_upload)
    response = client.post("/documents", headers=SANDBOX_SESSION, json={"title": "Mine", "text": "y" * 60})
    assert response.status_code == 202
    assert seen["collection"] == "sandbox-testsession1234"


def test_upload_naming_the_shared_corpus_is_refused(client, monkeypatch):
    monkeypatch.setattr(main_module.corpus_mod, "ensure_default_collection", lambda name=None: {"name": name})
    response = client.post(
        "/documents",
        headers=SANDBOX_SESSION,
        json={"title": "Poison", "text": "z" * 60, "collection": "fastapi-docs"},
    )
    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "shared_corpus_read_only"


def test_delete_outside_the_sandbox_is_refused(client, monkeypatch):
    monkeypatch.setattr(main_module.corpus_mod, "collection_name_for", lambda document_id: "fastapi-docs")
    called = {}
    monkeypatch.setattr(
        main_module.corpus_mod, "delete_document", lambda document_id: called.setdefault("id", document_id)
    )
    response = client.delete("/documents/1", headers=SANDBOX_SESSION)
    assert response.status_code == 403
    assert "id" not in called


def test_delete_inside_the_sandbox_is_allowed(client, monkeypatch):
    monkeypatch.setattr(
        main_module.corpus_mod, "collection_name_for", lambda document_id: "sandbox-testsession1234"
    )
    monkeypatch.setattr(
        main_module.corpus_mod,
        "delete_document",
        lambda document_id: {"deleted": True, "document_id": document_id},
    )
    response = client.delete("/documents/9", headers=SANDBOX_SESSION)
    assert response.status_code == 200
    assert response.json()["deleted"] is True


def test_default_retrieval_scope_leaves_sandboxes_out(client, monkeypatch):
    monkeypatch.setattr(
        main_module.corpus_mod, "shared_collection_names", lambda prefix="sandbox-": ["fastapi-docs"]
    )
    seen = {}

    def fake_search(conn, vector, top_k, **kwargs):
        seen.update(kwargs)
        return [hit(0.9)]

    monkeypatch.setattr(main_module.retrieve, "search", fake_search)
    client.post("/ask", json={"question": "how do I declare a body"})
    assert seen["collections"] == ["fastapi-docs"]


def test_health_reports_the_write_surface(client):
    assert client.get("/health").json()["writes"] == "session-scoped"


def test_health_counts_sandboxes_separately(client, monkeypatch):
    monkeypatch.setattr(
        main_module.db,
        "corpus_stats",
        lambda sandbox_prefix="sandbox-": {"documents": 159, "chunks": 2622, "sandbox_documents": 4},
    )
    body = client.get("/health").json()
    assert (body["documents"], body["chunks"], body["sandbox_documents"]) == (159, 2622, 4)


def test_listing_hides_other_peoples_sandboxes(client, monkeypatch):
    rows = [
        {"id": 1, "collection": "fastapi-docs", "title": "Shared"},
        {"id": 2, "collection": "sandbox-someoneelse99", "title": "Theirs"},
        {"id": 3, "collection": "sandbox-testsession1234", "title": "Mine"},
    ]
    monkeypatch.setattr(main_module.corpus_mod, "list_documents", lambda collection=None: list(rows))
    body = client.get("/documents", headers=SANDBOX_SESSION).json()
    assert [doc["title"] for doc in body["documents"]] == ["Shared", "Mine"]
    assert body["total"] == 2


def test_detail_of_another_sandbox_document_is_not_found(client, monkeypatch):
    monkeypatch.setattr(
        main_module.corpus_mod, "collection_name_for", lambda document_id: "sandbox-someoneelse99"
    )
    monkeypatch.setattr(main_module.corpus_mod, "get_document", lambda document_id: {"id": document_id})
    response = client.get("/documents/2", headers=SANDBOX_SESSION)
    assert response.status_code == 404


def test_eval_run_is_refused_when_no_admin_token_is_configured(client, monkeypatch):
    monkeypatch.setattr(main_module, "WRITE_TOKEN", "")
    response = client.post("/eval/run")
    assert response.status_code == 403
    assert response.json()["detail"]["error"] == "admin_not_configured"


def test_eval_run_is_refused_with_the_wrong_admin_token(client, monkeypatch):
    monkeypatch.setattr(main_module, "WRITE_TOKEN", "secret-token")
    response = client.post("/eval/run", headers={"x-write-token": "wrong"})
    # The write middleware refuses a wrong token before the route is reached.
    assert response.status_code in (401, 403)
    assert response.json()["detail"]["error"] in ("write_token_required", "admin_token_required")


def test_reindex_stale_is_refused_without_an_admin_token(client, monkeypatch):
    monkeypatch.setattr(main_module, "WRITE_TOKEN", "")
    called = {}
    monkeypatch.setattr(main_module.corpus_mod, "reindex_stale", lambda limit=25: called.setdefault("ran", True))
    response = client.post("/maintenance/reindex-stale")
    assert response.status_code == 403
    assert "ran" not in called


def test_query_log_is_read_through_the_callers_session(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        main_module.corpus_mod,
        "recent_queries",
        lambda limit=20, session_id=None: seen.update(limit=limit, session=session_id) or [],
    )
    client.get("/queries", headers=SANDBOX_SESSION)
    assert seen["session"] == "testsession1234"


def test_saved_queries_are_scoped_and_deleted_by_owner(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        main_module.corpus_mod,
        "list_saved_queries",
        lambda session_id=None: seen.update(session=session_id) or [],
    )
    client.get("/saved-queries", headers=SANDBOX_SESSION)
    assert seen["session"] == "testsession1234"

    deleted = {}

    def fake_delete(query_id, session_id=None):
        deleted.update(id=query_id, session=session_id)
        return {"deleted": True, "id": query_id}

    monkeypatch.setattr(main_module.corpus_mod, "delete_saved_query", fake_delete)
    client.delete("/saved-queries/7", headers=SANDBOX_SESSION)
    assert deleted == {"id": 7, "session": "testsession1234"}


def test_eval_cases_show_the_published_dataset_plus_the_callers_own(client, monkeypatch):
    published = [{"id": 1, "question": "published one", "suite": "seed"}]
    mine = [{"id": 2, "question": "mine", "suite": "custom"}]
    monkeypatch.setattr(
        main_module.corpus_mod,
        "list_eval_cases",
        lambda active_only=False, session_id=None: mine if session_id else published,
    )
    body = client.get("/eval/cases", headers=SANDBOX_SESSION).json()
    assert [case["id"] for case in body["cases"]] == [1, 2]


def test_a_new_eval_case_is_stored_against_the_callers_session(client, monkeypatch):
    seen = {}

    def fake_create(payload):
        seen.update(payload)
        return {"id": 3, **payload}

    monkeypatch.setattr(main_module.corpus_mod, "create_eval_case", fake_create)
    client.post(
        "/eval/cases",
        headers=SANDBOX_SESSION,
        json={"question": "a question of my own", "expected_source": "tutorial/body.md"},
    )
    assert seen["session_id"] == "testsession1234"


def test_admin_token_can_write_into_the_shared_corpus(client, monkeypatch):
    monkeypatch.setattr(main_module, "WRITE_TOKEN", "admin-secret")
    monkeypatch.setattr(main_module.corpus_mod, "ensure_default_collection", lambda name=None: {"name": name})
    seen = {}

    def fake_upload(payload, wait=True):
        seen.update(payload)
        return {"document": {"id": 11, "collection": payload["collection"], "status": "processing"}}

    monkeypatch.setattr(main_module.corpus_mod, "upload_document", fake_upload)
    response = client.post(
        "/documents",
        headers={"x-session-id": "adminsession01", "x-write-token": "admin-secret"},
        json={"title": "Authorised ingest", "text": "w" * 60, "collection": "starlette-docs"},
    )
    assert response.status_code == 202
    assert seen["collection"] == "starlette-docs"


def test_admin_token_can_delete_a_shared_document(client, monkeypatch):
    monkeypatch.setattr(main_module, "WRITE_TOKEN", "admin-secret")
    monkeypatch.setattr(main_module.corpus_mod, "collection_name_for", lambda document_id: "fastapi-docs")
    monkeypatch.setattr(
        main_module.corpus_mod, "delete_document", lambda document_id: {"deleted": True, "id": document_id}
    )
    response = client.delete(
        "/documents/182", headers={"x-session-id": "adminsession01", "x-write-token": "admin-secret"}
    )
    assert response.status_code == 200


def test_a_session_without_the_admin_token_still_cannot_touch_shared_documents(client, monkeypatch):
    monkeypatch.setattr(main_module, "WRITE_TOKEN", "admin-secret")
    monkeypatch.setattr(main_module.corpus_mod, "collection_name_for", lambda document_id: "fastapi-docs")
    response = client.delete("/documents/182", headers=SANDBOX_SESSION)
    assert response.status_code in (401, 403)


def test_eval_latest_route_is_bound_to_the_endpoint_that_serves_it(client):
    """A helper inserted between a decorator and its function silently becomes the route.

    That happened: /eval/latest answered 422 asking for the helper's arguments, because the
    decorator attached to the helper. Checking the binding catches it without a database.
    """
    routes = {route.path: route for route in main_module.app.routes if getattr(route, "path", None)}
    assert "/eval/latest" in routes
    assert routes["/eval/latest"].endpoint.__name__ == "eval_latest"
