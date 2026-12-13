"""Lifecycle tests against the real database, skipped when it is not configured.

These are the P0 evidence: an upload is indexed, a duplicate is refused, a delete
actually removes the chunks, and the consistency check reports a clean index.
"""
import os
import uuid

import pytest

pytestmark = pytest.mark.skipif(
    not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL to exercise the real corpus tables"
)

from app import corpus, db  # noqa: E402

DOC = """# Widget service runbook

## Restarting the widget service

Restart the widget service with the supervisor command, then confirm the health
endpoint returns ok before you re-enable traffic. Restarting takes about forty
seconds and drops in-flight requests.

## Rotating the widget secret

Rotate the widget secret by writing the new value to the secret store, then
restarting the service so it reloads. Old secrets stay valid for one hour so
that rolling restarts do not break authentication.
"""


@pytest.fixture
def collection_name():
    name = f"lifecycle-test-{uuid.uuid4().hex[:8]}"
    yield name
    with db.connection() as conn:
        conn.execute("delete from rag_documents where collection_id in (select id from rag_collections where name = %s)", (name,))
        conn.execute("delete from rag_collections where name = %s", (name,))
        conn.commit()


def test_upload_indexes_then_refuses_duplicate_then_deletes(collection_name):
    db.init_schema()

    created = corpus.upload_document(
        {"title": "Widget service runbook", "text": DOC, "collection": collection_name, "licence": "internal"}
    )
    document = created["document"]
    assert document["status"] == "indexed"
    assert document["chunks"] >= 2
    assert db.chunks_for_document(document["id"]) == document["chunks"]

    with pytest.raises(corpus.CorpusError) as duplicate:
        corpus.upload_document({"title": "Same text again", "text": DOC, "collection": collection_name})
    assert duplicate.value.status_code == 409
    assert duplicate.value.code == "duplicate_document"

    deleted = corpus.delete_document(document["id"])
    assert deleted["chunks_removed"] == document["chunks"]
    assert deleted["chunks_remaining"] == 0
    assert deleted["document_rows_remaining"] == 0
    assert db.chunks_for_document(document["id"]) == 0


def test_short_document_is_rejected(collection_name):
    with pytest.raises(corpus.CorpusError) as bad:
        corpus.upload_document({"title": "Too short", "text": "tiny", "collection": collection_name})
    assert bad.value.code == "text_too_short"


def test_consistency_check_reports_no_issue_for_a_fresh_upload(collection_name):
    created = corpus.upload_document({"title": "Runbook two", "text": DOC.replace("widget", "gadget"), "collection": collection_name})
    report = corpus.consistency_check()
    assert report["documents"] >= 1
    assert [issue for issue in report["issues"] if issue["kind"] == "indexed_without_chunks"] == []
    assert [issue for issue in report["issues"] if issue["kind"] == "chunk_count_mismatch"] == []
    assert created["document"]["status"] == "indexed"


def test_document_listing_works_with_and_without_a_collection_filter(collection_name):
    """Regression: an untyped NULL parameter made this query fail with a 500."""
    corpus.upload_document({"title": "Listing probe", "text": DOC.replace("widget", "sprocket"), "collection": collection_name})
    everything = corpus.list_documents()
    assert any(document["title"] == "Listing probe" for document in everything)
    filtered = corpus.list_documents(collection_name)
    assert [document["title"] for document in filtered] == ["Listing probe"]
    assert filtered[0]["status"] == "indexed"


def test_reindex_rebuilds_the_chunks_and_reports_the_version(collection_name):
    created = corpus.upload_document({"title": "Reindex probe", "text": DOC.replace("widget", "turbine"), "collection": collection_name})
    document_id = created["document"]["id"]
    result = corpus.reindex_document(document_id)
    assert result["document_id"] == document_id
    assert result["chunks_after"] >= 2
    assert result["chunks_after"] == result["chunks_in_database"]
    assert result["embedding_version_after"] == result["embedding_version_before"]
    assert db.chunks_for_document(document_id) == result["chunks_after"]


def test_reindex_refuses_a_document_without_stored_source(collection_name):
    created = corpus.upload_document({"title": "No source probe", "text": DOC.replace("widget", "valve"), "collection": collection_name})
    with db.connection() as conn:
        conn.execute("update rag_documents set raw_text = null where id = %s", (created["document"]["id"],))
        conn.commit()
    with pytest.raises(corpus.CorpusError) as refused:
        corpus.reindex_document(created["document"]["id"])
    assert refused.value.code == "no_stored_source"
    assert refused.value.status_code == 409
