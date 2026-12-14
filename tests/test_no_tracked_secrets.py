"""Fail on the commit that tracks a secret, not on the day someone notices.

Render builds from the repository root, so anything tracked ships. This walks what git
actually tracks, refuses env-shaped filenames, and refuses a literal that looks like a
credential assigned to a secret-shaped name. Reading a value from the environment is
fine; hard-coding one is not.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_NAME = re.compile(r"(^|/)\.env($|\.)|\.env\.(local|production|development|test)$|\.pem$|\.p12$|\.key$")
SECRET_NAME = (
    r"[A-Za-z0-9_\-]*"
    r"(?:api[_-]?key|secret|token|password|passwd|private[_-]?key|access[_-]?key)"
    r"[A-Za-z0-9_\-]*"
)
SECRET_VALUE = re.compile(
    rf"""(?ix)
    \b{SECRET_NAME}\b\s*[:=]\s*
    (?:
        ['"](?P<quoted>[^'"\s]{{16,}})['"]
      | (?P<bare>[A-Za-z0-9_\-]{{20,}})
    )
    """
)
# Values that are references rather than literals, and placeholders a document may show.
ALLOWED = re.compile(
    r"(?i)^(os\.getenv|os\.environ|process\.env|import\.meta\.env|settings\.|\$\{|<|your|example|placeholder|xxx|redacted|changeme)"
)


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True)
    return [line for line in out.stdout.splitlines() if line.strip()]


def test_no_tracked_file_has_an_env_or_key_filename():
    offenders = [name for name in tracked_files() if ENV_NAME.search(name)]
    assert offenders == [], f"tracked env or key files: {offenders}"


def test_no_tracked_file_hard_codes_a_credential():
    offenders = []
    for name in tracked_files():
        if name == "tests/test_no_tracked_secrets.py":
            # The scanner's own fixtures are fake credentials; the positive control
            # below proves the pattern still fires.
            continue
        path = ROOT / name
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for match in SECRET_VALUE.finditer(text):
            value = match.group("quoted") or match.group("bare") or ""
            if ALLOWED.search(value) or value.startswith("$"):
                continue
            offenders.append(f"{name}: {match.group(0)[:60]}")
    assert offenders == [], f"possible hard-coded credentials: {offenders}"


def test_the_scanner_actually_catches_a_credential():
    """A scanner that never fires is decoration, so prove it fires on a real shape."""
    match = SECRET_VALUE.search('GROQ_API_KEY = "gsk_9f3aQ7bcD2eF5ghJ8klM0npQ"')
    assert match is not None, "the scanner missed a hard-coded key"
    assert not ALLOWED.search(match.group("quoted"))


def test_the_scanner_leaves_a_reader_of_the_environment_alone():
    """Reading a credential is the correct pattern and must not be reported."""
    assert SECRET_VALUE.search('api_key = os.getenv("GROQ_API_KEY")') is None
    assert SECRET_VALUE.search('token = os.environ.get("WRITE_TOKEN", "")') is None
