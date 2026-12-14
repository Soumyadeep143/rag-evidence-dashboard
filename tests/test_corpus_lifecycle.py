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


def test_retrieval_is_scoped_to_the_named_collection(collection_name):
    """A collection is a boundary: a scoped search must never return another one's chunks."""
    from app import retrieve
    from app.embed import embed_query

    other = f"{collection_name}-other"
    in_scope = corpus.upload_document(
        {"title": "Widget runbook", "text": DOC, "collection": collection_name}
    )["document"]
    out_of_scope = corpus.upload_document(
        {"title": "Gadget runbook", "text": DOC.replace("widget", "gadget"), "collection": other}
    )["document"]

    vector = embed_query("how do I restart the widget service")
    with db.connection() as conn:
        scoped = retrieve.search(conn, vector, 10, collections=[collection_name])

    assert scoped, "the scoped search must return the collection's own chunks"
    assert {hit["collection"] for hit in scoped} == {collection_name}
    assert {hit["document_id"] for hit in scoped} == {in_scope["id"]}
    # Both collections named explicitly, so this holds whatever else is in the
    # database rather than depending on the wider corpus not crowding the top k.
    with db.connection() as conn:
        both = retrieve.search(conn, vector, 10, collections=[collection_name, other])
    assert {hit["collection"] for hit in both} == {collection_name, other}

    with db.connection() as conn:
        by_document = retrieve.search(conn, vector, 10, document_id=out_of_scope["id"])
    assert by_document and all(hit["document_id"] == out_of_scope["id"] for hit in by_document)

    with db.connection() as conn:
        by_heading = retrieve.search(conn, vector, 10, collections=[collection_name], heading="Rotating")
    assert by_heading and all("Rotating" in hit["heading_path"] for hit in by_heading)


def test_upload_file_accepts_text_and_refuses_binary_and_wrong_types(collection_name):
    accepted = corpus.upload_file(
        "runbook.md", DOC.encode("utf-8"), collection=collection_name, licence="internal"
    )["document"]
    assert accepted["status"] == "indexed"
    assert accepted["source_path"] == "upload/runbook.md"

    with pytest.raises(corpus.CorpusError) as binary:
        corpus.upload_file("scan.pdf", b"\x00\x01\x02\xff\xfe", collection=collection_name)
    assert binary.value.code == "unsupported_file_type"

    with pytest.raises(corpus.CorpusError) as not_text:
        corpus.upload_file("notes.txt", "café".encode("latin-1"), collection=collection_name)
    assert not_text.value.code == "not_utf8"


def test_document_detail_reports_chunk_provenance(collection_name):
    created = corpus.upload_document({"title": "Detail probe", "text": DOC, "collection": collection_name})["document"]
    detail = corpus.get_document(created["id"])
    assert detail["status"] == "indexed"
    assert detail["chunk_count"] == created["chunks"]
    assert detail["source_chars"] > 0
    assert len(detail["chunks"]) == min(detail["chunk_count"], 25)
    for chunk in detail["chunks"]:
        assert chunk["char_start"] < chunk["char_end"]
        assert chunk["heading_path"]
        assert chunk["preview"]


def test_saved_queries_round_trip(collection_name):
    saved = corpus.create_saved_query(
        {
            "label": "restart question",
            "question": "how do I restart the widget service",
            "collections": [collection_name],
            "top_k": 4,
            "threshold": 0.7,
        }
    )
    listed = corpus.list_saved_queries()
    assert any(entry["id"] == saved["id"] for entry in listed)
    assert corpus.get_saved_query(saved["id"])["collections"] == [collection_name]
    assert corpus.delete_saved_query(saved["id"])["deleted"] is True
    assert all(entry["id"] != saved["id"] for entry in corpus.list_saved_queries())

    with pytest.raises(corpus.CorpusError) as bad_threshold:
        corpus.create_saved_query({"label": "bad", "question": "anything at all", "threshold": 1.4})
    assert bad_threshold.value.code == "invalid_threshold"


def test_eval_dataset_is_managed_in_the_database(collection_name):
    question = f"how does the {collection_name} widget restart"
    case = corpus.create_eval_case(
        {"question": question, "expected_source": "upload/runbook.md", "required_facts": ["supervisor"]}
    )
    assert case["id"] and case["required_facts"] == ["supervisor"]
    assert any(entry["id"] == case["id"] for entry in corpus.list_eval_cases())

    with pytest.raises(corpus.CorpusError) as duplicate:
        corpus.create_eval_case({"question": question, "expected_source": "upload/runbook.md"})
    assert duplicate.value.code == "duplicate_case"

    with pytest.raises(corpus.CorpusError) as empty:
        corpus.create_eval_case({"question": "a question with no expectation"})
    assert empty.value.code == "case_needs_expectation"

    assert corpus.delete_eval_case(case["id"])["deleted"] is True
    assert corpus.seed_eval_cases() == 0, "a non-empty dataset must not be re-seeded"


def test_embedding_versions_and_stale_reindex(collection_name):
    created = corpus.upload_document({"title": "Version probe", "text": DOC, "collection": collection_name})["document"]
    report = corpus.embedding_versions()
    assert report["current_version"]
    assert any(version["is_current"] for version in report["versions"])
    assert all(entry["id"] != created["id"] for entry in report["stale_documents"])

    with db.connection() as conn:
        conn.execute("update rag_documents set embedding_version = 'old-model/0' where id = %s", (created["id"],))
        conn.commit()
    stale = corpus.embedding_versions()
    assert any(entry["id"] == created["id"] for entry in stale["stale_documents"])

    outcome = corpus.reindex_stale(limit=5)
    assert outcome["attempted"] >= 1
    assert outcome["failed"] == 0
    assert any(item["document_id"] == created["id"] and item["ok"] for item in outcome["results"])
    assert corpus.embedding_versions()["stale_documents"] == []


def test_interrupted_ingestion_is_reported_then_closed_out(collection_name):
    """A request that dies mid-ingest leaves a row in `processing`; it must be
    visible to the consistency check and cleared at the next startup."""
    created = corpus.upload_document({"title": "Interrupted probe", "text": DOC, "collection": collection_name})["document"]
    with db.connection() as conn:
        conn.execute(
            "update rag_documents set status = 'processing', updated_at = now() - interval '45 minutes' where id = %s",
            (created["id"],),
        )
        conn.commit()

    report = corpus.consistency_check()
    assert any(
        issue["kind"] == "stuck_processing" and issue["document_id"] == created["id"] for issue in report["issues"]
    )

    closed = corpus.fail_stuck_processing(minutes=30)
    assert closed >= 1
    detail = corpus.get_document(created["id"])
    assert detail["status"] == "failed"
    assert "did not finish" in (detail["failure_reason"] or "")
    assert not [
        issue for issue in corpus.consistency_check()["issues"]
        if issue["kind"] == "stuck_processing" and issue["document_id"] == created["id"]
    ]


def test_hybrid_mode_finds_an_exact_rare_token_that_dense_ordering_ignores(collection_name):
    """The lexical half of hybrid retrieval must be able to lift an exact token
    above the dense ordering, and the reported similarity must stay the cosine."""
    from app import retrieve

    corpus.upload_document(
        {"title": "Widget runbook", "text": DOC, "collection": collection_name}
    )
    corpus.upload_document(
        {
            "title": "Zqxwv note",
            "text": "# Zqxwv\n\nThe zqxwv subsystem restarts with the zqxwv supervisor, and only zqxwv listens on that port.\n",
            "collection": collection_name,
        }
    )
    vector = [0.0] * 384  # dense ordering is meaningless here on purpose
    with db.connection() as conn:
        hybrid = retrieve.search(conn, vector, 5, collections=[collection_name], mode="hybrid", question="zqxwv")
        dense = retrieve.search(conn, vector, 5, collections=[collection_name], mode="dense")

    assert hybrid, "hybrid retrieval returned nothing"
    assert "zqxwv" in hybrid[0]["text"].lower(), "the lexical match was not ranked first"
    assert hybrid[0]["fused"] is not None and hybrid[0]["fused"] > 0
    assert all(hit["fused"] is None for hit in dense), "dense mode must not report a fused score"
    assert len(dense) >= 1


def test_an_interrupted_eval_run_keeps_its_cases_and_is_closed_out(collection_name):
    """A deploy kills the worker mid-run. The cases it reached must survive, and the
    run must not sit as `running` for ever."""
    from evals.run_eval import _record_case, _start_run

    run_id = _start_run(5, 6, 0.65, "dense")
    _record_case(
        run_id,
        1,
        {
            "id": "case-x",
            "question": "does an interrupted run keep its cases",
            "suite": "expanded",
            "expected_source": "upload/runbook.md",
            "retrieved_sources": ["upload/runbook.md"],
            "expected_rank": 1,
            "best_similarity": 0.9,
            "retrieval_hit": True,
            "answer_correct": True,
            "answer_status": "answered",
        },
    )
    with db.connection() as conn:
        row = conn.execute("select status, cases_done, cases_total from rag_eval_runs where id = %s", (run_id,)).fetchone()
        stored = conn.execute("select count(*) from rag_eval_case_results where run_id = %s", (run_id,)).fetchone()[0]
    assert row[0] == "running" and row[1] == 1 and row[2] == 5
    assert stored == 1, "the case reached before the interruption must be on disk"

    with db.connection() as conn:
        conn.execute("update rag_eval_runs set started_at = now() - interval '2 hours' where id = %s", (run_id,))
        conn.commit()
    assert corpus.close_interrupted_eval_runs(minutes=30) >= 1
    with db.connection() as conn:
        assert conn.execute("select status from rag_eval_runs where id = %s", (run_id,)).fetchone()[0] == "interrupted"
        conn.execute("delete from rag_eval_runs where id = %s", (run_id,))
        conn.commit()


def test_background_ingestion_reports_processing_then_indexes(collection_name):
    """The default path returns before the embedding run and the row carries the
    progress, because a single-worker instance cannot hold the request open."""
    import time

    created = corpus.upload_document(
        {"title": "Background probe", "text": DOC, "collection": collection_name}, wait=False
    )
    document = created["document"]
    assert created["background"] is True
    assert document["status"] in ("processing", "indexed")
    assert created["poll"] == f"/documents/{document['id']}"

    for _ in range(60):
        detail = corpus.get_document(document["id"])
        if detail["status"] in ("indexed", "failed"):
            break
        time.sleep(0.5)
    assert detail["status"] == "indexed", f"background ingestion ended as {detail['status']}"
    assert detail["chunk_count"] >= 2
    assert db.chunks_for_document(document["id"]) == detail["chunk_count"]


def test_answer_coverage_is_derived_from_case_rows_when_the_run_has_none(collection_name):
    """A run recorded before the coverage columns existed still knows how many cases answered.

    Without this, an old run's correctness figure (14% over 50 cases where 42 were never
    answered) is presented as the system's accuracy with nothing to qualify it.
    """
    from app import main as main_module

    with db.connection() as conn:
        run = conn.execute(
            "insert into rag_eval_runs (started_at, finished_at, retrieval_hit_rate,"
            " answer_correctness, cases_total, top_k, threshold, answer_model, embed_model,"
            " detail, status)"
            " values (now(), now(), 0.94, 0.14, 3, 6, 0.65, 'test-model', 'test-embed',"
            " '{}'::jsonb, 'complete') returning id"
        ).fetchone()
        run_id = int(run[0])
        for index, status in enumerate(["answered", "answer_unavailable", "answer_unavailable"]):
            conn.execute(
                "insert into rag_eval_case_results (run_id, case_key, question, answer_status)"
                " values (%s, %s, %s, %s)",
                (run_id, f"case-{index}", f"question {index}", status),
            )
        conn.commit()
    try:
        answered, unavailable, coverage = main_module._answer_coverage(run_id, 0, 0, None)
        assert (answered, unavailable) == (1, 2)
        assert coverage == pytest.approx(0.3333, abs=1e-3)
    finally:
        with db.connection() as conn:
            conn.execute("delete from rag_eval_runs where id = %s", (run_id,))
            conn.commit()
