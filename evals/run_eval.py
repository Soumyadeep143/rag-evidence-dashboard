"""Run the labelled eval against the live retrieval and answer path.

Numbers are measured here and stored in Postgres with a timestamp, so the
dashboard shows the result of an actual execution, never a constant.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import answer as answer_mod  # noqa: E402
from app import corpus as corpus_mod  # noqa: E402
from app import db, retrieve  # noqa: E402
from app.config import ANSWER_MODEL, EMBED_MODEL, RETRIEVAL_MODE, THRESHOLD, TOP_K  # noqa: E402
from app.embed import embed_query  # noqa: E402

CASES = Path(__file__).with_name("cases.json")


def _facts_present(answer_text: str, facts: list[str]) -> bool:
    lowered = (answer_text or "").lower()
    return bool(facts) and all(fact.lower() in lowered for fact in facts)


def ranking_metrics(cases: list[dict]) -> dict:
    """Top-1 accuracy and MRR over the cases that name a source.

    A retrieval hit rate says "the source was somewhere in the top k"; with a
    small dataset that number saturates and cannot separate two retrievers. These
    two do, and they cost nothing: the ranking is already in the retrieved list.
    """
    ranked = 0
    top1 = 0
    reciprocal = 0.0
    for case in cases:
        expected = (case.get("expected_source") or "").strip()
        if not expected:
            continue
        ranked += 1
        sources = case.get("sources") or []
        rank = sources.index(expected) + 1 if expected in sources else None
        if rank == 1:
            top1 += 1
        if rank:
            reciprocal += 1.0 / rank
    return {"ranked_cases": ranked, "top1": top1, "mrr": (reciprocal / ranked) if ranked else None}


def _suite_metrics(details: list[dict]) -> dict:
    """The same measurements per dataset suite, so a bigger dataset is a visible
    change in resolution rather than a jump in one blended number."""
    groups: dict[str, list[dict]] = {}
    for detail in details:
        groups.setdefault(detail.get("suite", "seed"), []).append(detail)
    summary = {}
    for suite, items in sorted(groups.items()):
        total = len(items)
        metrics = ranking_metrics(
            [
                {
                    "expected_source": "" if item["expect_no_evidence"] else item["expected_source"],
                    "sources": item["retrieved_sources"],
                }
                for item in items
            ]
        )
        summary[suite] = {
            "cases": total,
            "retrieval_hit_rate": sum(1 for item in items if item["retrieval_hit"]) / total,
            "answer_correctness": sum(1 for item in items if item["answer_correct"]) / total,
            "top1_accuracy": (metrics["top1"] / metrics["ranked_cases"]) if metrics["ranked_cases"] else None,
            "mrr": metrics["mrr"],
        }
    return summary


def _load_cases() -> list[dict]:
    """The dataset lives in the database so cases can be added without a deploy.

    The shipped cases.json is the seed and the fallback for a database that has
    not been seeded yet.
    """
    try:
        rows = corpus_mod.list_eval_cases(active_only=True)
    except Exception as exc:
        print(f"eval dataset read failed ({type(exc).__name__}: {exc}); falling back to cases.json", flush=True)
        rows = []
    if rows:
        return [
            {
                "id": f"case-{row['id']}",
                "question": row["question"],
                "expected_source": row["expected_source"],
                "required_facts": row["required_facts"],
                "expect_no_evidence": row["must_refuse"],
                "suite": row.get("suite", "seed"),
            }
            for row in rows
        ]
    return json.loads(CASES.read_text())


def _start_run(total: int, top_k: int, threshold: float, mode: str) -> int:
    """Open the run before any work, so a run that never finishes is still visible."""
    with db.connection() as conn:
        row = conn.execute(
            "insert into rag_eval_runs (started_at, finished_at, retrieval_hit_rate, answer_correctness,"
            " cases_total, top_k, threshold, answer_model, embed_model, retrieval_mode, detail, status, cases_done)"
            " values (now(), now(), 0, 0, %s, %s, %s, %s, %s, %s, '{}'::jsonb, 'running', 0) returning id",
            (
                total,
                top_k,
                threshold,
                ANSWER_MODEL if answer_mod.GROQ_API_KEY else "none (retrieval only)",
                EMBED_MODEL,
                mode,
            ),
        ).fetchone()
        conn.commit()
    return int(row[0])


def _record_case(run_id: int, done: int, detail: dict) -> None:
    """Persist one case the moment it finishes, and advance the run's progress."""
    with db.connection() as conn:
        conn.execute(
            "insert into rag_eval_case_results (run_id, case_key, question, suite, expected_source,"
            " retrieved_sources, expected_rank, best_similarity, retrieval_hit, answer_correct, answer_status)"
            " values (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s)"
            " on conflict (run_id, case_key) do update set retrieval_hit = excluded.retrieval_hit,"
            " answer_correct = excluded.answer_correct, answer_status = excluded.answer_status,"
            " expected_rank = excluded.expected_rank, best_similarity = excluded.best_similarity",
            (
                run_id,
                detail["id"],
                detail["question"],
                detail.get("suite", "seed"),
                detail["expected_source"] or "",
                json.dumps(detail["retrieved_sources"]),
                detail["expected_rank"],
                detail["best_similarity"],
                detail["retrieval_hit"],
                detail["answer_correct"],
                detail["answer_status"],
            ),
        )
        conn.execute("update rag_eval_runs set cases_done = %s where id = %s", (done, run_id))
        conn.commit()


def run(top_k: int = TOP_K, threshold: float = THRESHOLD, mode: str | None = None) -> dict:
    effective_mode = (mode or RETRIEVAL_MODE).lower()
    cases = _load_cases()
    if not cases:
        raise RuntimeError("The evaluation dataset is empty: add at least one case before running it.")
    started = datetime.now(timezone.utc)
    run_id = _start_run(len(cases), top_k, threshold, effective_mode)
    details = []
    hits = 0
    correct = 0

    for position, case in enumerate(cases):
        if position:
            time.sleep(1.5)
        question = case["question"]
        vector = embed_query(question)
        with db.connection() as conn:
            found = retrieve.search(conn, vector, top_k, mode=effective_mode, question=question)
        above = [hit for hit in found if hit["similarity"] >= threshold]
        sources = [hit["source_path"] for hit in above]
        best = found[0]["similarity"] if found else 0.0

        rank = None
        if not case.get("expect_no_evidence") and case.get("expected_source"):
            rank = sources.index(case["expected_source"]) + 1 if case["expected_source"] in sources else None

        if case.get("expect_no_evidence"):
            retrieval_hit = not above
            generated = {"status": "no_evidence", "answer": None, "citations": []}
            answer_correct = retrieval_hit
        else:
            retrieval_hit = case["expected_source"] in sources
            generated = answer_mod.generate(question, above) if above else {
                "status": "no_evidence",
                "answer": None,
                "citations": [],
            }
            answer_correct = generated.get("status") == "answered" and _facts_present(
                generated.get("answer") or "", case.get("required_facts", [])
            )
        hits += 1 if retrieval_hit else 0
        correct += 1 if answer_correct else 0
        details.append(
            {
                "id": case["id"],
                "question": question,
                "expected_source": case["expected_source"],
                "top_source": sources[0] if sources else None,
                "retrieved_sources": sources,
                "best_similarity": round(best, 4),
                "retrieval_hit": bool(retrieval_hit),
                "expected_rank": rank,
                "answer_correct": bool(answer_correct),
                "answer_status": generated.get("status"),
                "answer": generated.get("answer"),
                "citations": generated.get("citations", []),
                "required_facts": case.get("required_facts", []),
                "expect_no_evidence": bool(case.get("expect_no_evidence")),
                "suite": case.get("suite", "seed"),
            }
        )
        # Written as it finishes: a run killed by a deploy keeps every case it reached.
        _record_case(run_id, len(details), details[-1])
        print(
            f"{case['id']:<18} hit={str(bool(retrieval_hit)):<5} correct={str(bool(answer_correct)):<5}"
            f" best={best:.3f} status={generated.get('status')}",
            flush=True,
        )
    finished = datetime.now(timezone.utc)
    total = len(cases)
    statuses = [detail["answer_status"] for detail in details]
    answered = sum(1 for status in statuses if status == "answered")
    unavailable = sum(1 for status in statuses if status == "answer_unavailable")
    # Correctness is measured over the cases that produced an answer. A provider
    # outage is a coverage fact, not a quality fact, and mixing the two reports an
    # outage as wrong answers.
    produced = [detail for detail in details if detail["answer_status"] in ("answered", "uncited")]
    answer_correctness = (
        sum(1 for detail in produced if detail["answer_correct"]) / len(produced) if produced else None
    )
    metrics = ranking_metrics(
        [
            {
                "expected_source": "" if detail["expect_no_evidence"] else detail["expected_source"],
                "sources": detail["retrieved_sources"],
            }
            for detail in details
        ]
    )
    run_row = {
        "started_at": started,
        "finished_at": finished,
        "retrieval_hit_rate": hits / total,
        "answer_correctness": answer_correctness,
        "answer_coverage": (answered / total) if total else None,
        "answers_answered": answered,
        "answers_unavailable": unavailable,
        "top1_accuracy": (metrics["top1"] / metrics["ranked_cases"]) if metrics["ranked_cases"] else None,
        "mrr": metrics["mrr"],
        "cases_total": total,
        "top_k": top_k,
        "threshold": threshold,
        "answer_model": ANSWER_MODEL if answer_mod.GROQ_API_KEY else "none (retrieval only)",
        "embed_model": EMBED_MODEL,
        "retrieval_mode": effective_mode,
        "detail": {
            "mode": effective_mode,
            "cases": details,
            "suites": _suite_metrics(details),
        },
    }
    with db.connection() as conn:
        conn.execute(
            "update rag_eval_runs set finished_at = %(finished_at)s, retrieval_hit_rate = %(retrieval_hit_rate)s,"
            " answer_correctness = %(answer_correctness)s, cases_total = %(cases_total)s, top_k = %(top_k)s,"
            " threshold = %(threshold)s, answer_model = %(answer_model)s, embed_model = %(embed_model)s,"
            " retrieval_mode = %(retrieval_mode)s, top1_accuracy = %(top1_accuracy)s, mrr = %(mrr)s,"
            " answers_answered = %(answers_answered)s, answers_unavailable = %(answers_unavailable)s,"
            " answer_coverage = %(answer_coverage)s,"
            " detail = %(detail)s, status = 'finished', cases_done = %(cases_done)s where id = %(id)s",
            {**run_row, "detail": json.dumps(run_row["detail"]), "id": run_id, "cases_done": len(details)},
        )
        conn.commit()
    run_row["id"] = run_id
    return run_row


if __name__ == "__main__":
    began = time.perf_counter()
    result = run()
    print(
        f"retrieval hit rate {result['retrieval_hit_rate'] * 100:.1f}% | "
        f"top-1 {None if result['top1_accuracy'] is None else round(result['top1_accuracy'] * 100, 1)}% | "
        f"MRR {None if result['mrr'] is None else round(result['mrr'], 3)} | "
        f"answer correctness {None if result['answer_correctness'] is None else round(result['answer_correctness'] * 100, 1)}%"
        f" over {result['answers_answered']} of {result['cases_total']} answered | "
        f"{result['cases_total']} cases in {time.perf_counter() - began:.1f}s"
    )
