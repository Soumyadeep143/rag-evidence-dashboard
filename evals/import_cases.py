"""Load a case file into the evaluation dataset through the API.

The dataset lives in the database, so importing is an API call rather than a file
the app reads. Cases are grouped by suite, which is what keeps the original ten
comparable with a later expansion.

    python evals/import_cases.py evals/cases-expanded.json --api https://rag-evidence-api.onrender.com

The API rate limits writes per client, so the importer pauses between batches.
Existing questions are skipped: a duplicate is reported by the API and counted, not
treated as a failure.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def post(api: str, payload: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"{api.rstrip('/')}/eval/cases",
        data=json.dumps(payload).encode("utf-8"),
        headers={"content-type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")
        try:
            return error.code, json.loads(body)
        except json.JSONDecodeError:
            return error.code, {"detail": body}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("file")
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--batch", type=int, default=20)
    parser.add_argument("--pause", type=float, default=45.0)
    args = parser.parse_args()

    cases = json.loads(Path(args.file).read_text())
    added = skipped = failed = 0
    for index, case in enumerate(cases, start=1):
        status, body = post(args.api, case)
        if status == 200:
            added += 1
        elif status == 409:
            skipped += 1
        else:
            failed += 1
            print(f"  {case['question'][:60]}: {status} {body}", file=sys.stderr)
        if index % args.batch == 0:
            print(f"  {index}/{len(cases)}: added {added}, existing {skipped}, failed {failed}", flush=True)
            time.sleep(args.pause)
    print(f"added {added}, already present {skipped}, failed {failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
