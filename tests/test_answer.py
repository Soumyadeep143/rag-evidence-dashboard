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
