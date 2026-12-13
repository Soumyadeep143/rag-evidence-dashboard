"""Answer generation with mandatory citations.

The model is only allowed to answer from the passages it was given, and every
citation it writes is checked against the passage numbers that exist. An answer
with no valid citation is reported as unsupported rather than shown as fact.
"""
from __future__ import annotations

import random
import re
import threading
import time

import httpx

from .config import ANSWER_MODEL, GROQ_API_KEY, GROQ_BASE

SYSTEM = (
    "You answer questions using only the numbered passages provided. "
    "Never use outside knowledge. "
    "Write 2 to 4 sentences of plain prose, no headings and no bullet lists. "
    "Every sentence must end with the square-bracket number of the passage it came "
    "from, for example: Cleanup runs after the response is sent [1][2]. "
    "A sentence without a passage number is not allowed. "
    "If the passages do not answer the question, reply exactly: "
    "INSUFFICIENT_EVIDENCE and nothing else."
)

# One answer-model call at a time: the free tier counts tokens per minute, and
# parallel calls from a refresh-happy visitor are what trip it.
ANSWER_LOCK = threading.Lock()

CITATION = re.compile(r"\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]")
FULLWIDTH = re.compile(r"\u3010(\d{1,2}(?:\s*,\s*\d{1,2})*)\u3011")


def build_user_prompt(question: str, passages: list[dict]) -> str:
    blocks = []
    for index, passage in enumerate(passages, start=1):
        heading = passage.get("heading_path") or passage.get("document", "")
        blocks.append(f"[{index}] {passage['document']} — {heading}\n{passage['text'].strip()}")
    joined = "\n\n".join(blocks)
    return (
        f"Passages:\n\n{joined}\n\n"
        f"Question: {question}\n\n"
        "Answer in 2-4 sentences, every sentence ending with its passage number "
        "in square brackets."
    )


def parse_citations(answer: str, passage_count: int) -> list[int]:
    """Collect passage numbers from [1], [1, 2] and full-width bracket forms."""
    seen: list[int] = []
    for pattern in (CITATION, FULLWIDTH):
        for match in pattern.finditer(answer):
            for piece in match.group(1).split(","):
                number = int(piece.strip())
                if 1 <= number <= passage_count and number not in seen:
                    seen.append(number)
    return seen


def generate(question: str, passages: list[dict], timeout: float = 45.0) -> dict:
    if not GROQ_API_KEY:
        return {
            "answer": None,
            "status": "no_answer_model",
            "citations": [],
            "model": ANSWER_MODEL,
            "answer_ms": 0,
            "note": "No GROQ_API_KEY is configured, so only retrieval ran.",
        }
    payload = {
        "model": ANSWER_MODEL,
        "temperature": 0,
        "max_tokens": 700,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": build_user_prompt(question, passages)},
        ],
    }
    started = time.perf_counter()
    response = None
    with ANSWER_LOCK:
        with httpx.Client(timeout=timeout) as client:
            for attempt in range(4):
                response = client.post(
                    f"{GROQ_BASE}/chat/completions",
                    headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                    json=payload,
                )
                if response.status_code not in (429, 500, 502, 503, 504):
                    break
                if attempt == 3:
                    break
                wait = float(response.headers.get("retry-after") or 0) or (
                    0.8 * (2 ** attempt) + random.uniform(0, 0.4)
                )
                time.sleep(min(wait, 8.0))
    elapsed = int((time.perf_counter() - started) * 1000)
    if response.status_code != 200:
        # The provider status stays in the server log. A visitor gets plain words.
        print(f"answer model HTTP {response.status_code}: {response.text[:200]}", flush=True)
        return {
            "answer": None,
            "status": "answer_unavailable",
            "citations": [],
            "model": ANSWER_MODEL,
            "answer_ms": elapsed,
            "provider_status": response.status_code,
            "retryable": True,
            "note": (
                "The answer model is busy or over its quota right now, so no answer was "
                "written. The passages below were still retrieved and are the evidence for "
                "this question. Retry in a few seconds."
            ),
        }
    body = response.json()
    text = (body["choices"][0]["message"]["content"] or "").strip()
    citations = parse_citations(text, len(passages))
    if text.strip() == "INSUFFICIENT_EVIDENCE":
        return {
            "answer": None,
            "status": "insufficient",
            "citations": [],
            "model": ANSWER_MODEL,
            "answer_ms": elapsed,
            "usage": body.get("usage"),
            "note": "The model judged the retrieved passages insufficient to answer.",
        }
    if not citations:
        return {
            "answer": text,
            "status": "uncited",
            "citations": [],
            "model": ANSWER_MODEL,
            "answer_ms": elapsed,
            "usage": body.get("usage"),
            "note": "The model answered without citing any retrieved passage, so this answer is not supported by the evidence shown.",
        }
    return {
        "answer": text,
        "status": "answered",
        "citations": citations,
        "model": ANSWER_MODEL,
        "answer_ms": elapsed,
        "usage": body.get("usage"),
    }
