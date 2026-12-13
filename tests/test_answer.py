from app import answer


def test_citations_are_deduplicated_and_bounded():
    assert answer.parse_citations("Use yield [1] and cleanup [2][1].", 2) == [1, 2]
    assert answer.parse_citations("Out of range [7].", 3) == []


def test_citation_lists_and_fullwidth_brackets_are_read():
    assert answer.parse_citations("First [1, 2]. Second \u30103\u3011.", 4) == [1, 2, 3]


def test_prompt_numbers_every_passage():
    passages = [
        {"document": "Doc A", "heading_path": "A > one", "text": "alpha"},
        {"document": "Doc B", "heading_path": "B > two", "text": "beta"},
    ]
    prompt = answer.build_user_prompt("what?", passages)
    assert prompt.count("[1]") == 1 and prompt.count("[2]") == 1
    assert "Question: what?" in prompt


def test_missing_key_reports_retrieval_only(monkeypatch):
    monkeypatch.setattr(answer, "GROQ_API_KEY", "")
    result = answer.generate("q", [{"document": "d", "heading_path": "", "text": "t"}])
    assert result["status"] == "no_answer_model"
    assert result["answer"] is None


def test_ranking_metrics_reward_the_right_source_at_rank_one():
    """A hit rate cannot separate two retrievers that both find the source; top-1
    and MRR can, so the arithmetic is asserted directly."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from evals.run_eval import ranking_metrics

    cases = [
        {"expected_source": "a.md", "sources": ["a.md", "b.md"]},
        {"expected_source": "c.md", "sources": ["b.md", "c.md"]},
        {"expected_source": "d.md", "sources": ["b.md", "e.md"]},
    ]
    metrics = ranking_metrics(cases)
    assert metrics["ranked_cases"] == 3
    assert metrics["top1"] == 1
    assert round(metrics["mrr"], 4) == round((1 + 0.5 + 0) / 3, 4)


def test_ranking_metrics_ignore_cases_with_no_expected_source():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from evals.run_eval import ranking_metrics

    metrics = ranking_metrics([{"expected_source": "", "sources": ["x.md"]}])
    assert metrics == {"ranked_cases": 0, "top1": 0, "mrr": None}
