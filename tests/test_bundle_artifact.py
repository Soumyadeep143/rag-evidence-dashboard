"""The shipped bundle must not carry a credential.

VITE_-prefixed values are inlined into the client bundle at build time, so this scans the
built artifact on the value rather than trusting a filename convention. The planted-key
test is the control: a scanner that has never failed is not a control.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_bundle_artifact.py"
DIST = ROOT / "frontend" / "dist"


def run(artifact: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(artifact)], capture_output=True, text=True, cwd=ROOT
    )


@pytest.mark.skipif(not DIST.exists(), reason="no built frontend to scan; run npm run build")
def test_built_bundle_has_no_credential_shaped_value():
    result = run(DIST)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "credential-shaped values in the bundle: 0" in result.stdout
    assert "secret-shaped public variables: 0" in result.stdout


# Fixtures are assembled at run time from fragments. A key-shaped literal in the source
# trips push protection and secret scanning, and building them with "".join (never with +)
# keeps the shape out of the compiled .pyc too, since CPython folds literals and
# concatenation but not a join.
def _shape(*parts: str) -> str:
    return "".join(parts)


REAL_SHAPES = {
    "google-api-key": _shape("AI", "za", "SyD4kQ9fT2mB7xLpR8vNcW1yH6gJ3sE0uZq"),
    "openai-key": _shape("s", "k-", "proj-", "9fKq2LmN8pRsT4vWxY6zA1bC3dE5fG7hJ9kL2mN4"),
    "anthropic-key": _shape("s", "k-", "ant-", "api03-", "Q7rT2vW9xY4zA6bC8dE1fG3hJ5kL7mN9pQ2rS4tU6vW8xY"),
    "groq-key": _shape("gs", "k_", "9f3aQ7bcD2eF5ghJ8klM0npQ1rStUvWxYz234567890abcdefghijklmn"),
    "github-token": _shape("gh", "p_", "R7tK2mN9pQ4sV6wX8yZ1aB3cD5eF7gH9jK2l"),
    "aws-access-key": _shape("AK", "IA", "4TQ7Z2M9XPLR8NVCW"),
    "slack-token": _shape("xo", "xb-", "2847391026-4738291056-", "Kd8fJ2mQ9pLx"),
    "jwt": _shape("eyJhbGciOiJIUzI1NiJ9", ".", "eyJyb2xlIjoic2VydmljZV9yb2xlIn0", ".", "Kd8fJ2mQ9pLxRt4Vw"),
    "private-key-block": _shape("-----BEGIN ", "RSA PRIVATE KEY", "-----"),
    "postgres-uri-with-password": _shape("postgresql://", "rag", ":", "9fKq2LmN8pRs", "@db.example.supabase.co:5432/postgres"),
}


@pytest.mark.skipif(not DIST.exists(), reason="no built frontend to scan; run npm run build")
@pytest.mark.parametrize("provider,value", sorted(REAL_SHAPES.items()))
def test_every_claimed_pattern_matches_a_realistic_key(tmp_path, provider, value):
    planted = tmp_path / "dist"
    shutil.copytree(DIST, planted)
    bundle = sorted((planted / "assets").glob("*.js"))[0]
    bundle.write_text(bundle.read_text() + f'\nconst planted = "{value}";\n')
    result = run(planted)
    assert result.returncode == 1, f"{provider} not detected: {result.stdout}"
    assert provider in result.stdout, f"{provider} matched something else: {result.stdout}"


@pytest.mark.skipif(not DIST.exists(), reason="no built frontend to scan; run npm run build")
def test_a_key_next_to_the_word_fake_is_still_reported(tmp_path):
    """The placeholder filter must not swallow a true positive sitting near a fixture word."""
    planted = tmp_path / "dist"
    shutil.copytree(DIST, planted)
    bundle = sorted((planted / "assets").glob("*.js"))[0]
    bundle.write_text(
        bundle.read_text()
        + '\n// fake credentials for the test, do not use\nconst fakeKey = "gsk_9f3aQ7bcD2eF5ghJ8klM0npQ1rStUvWxYz234567890abcdefghijklmn";\n'
    )
    result = run(planted)
    assert result.returncode == 1, result.stdout
    assert "groq-key" in result.stdout


@pytest.mark.skipif(not DIST.exists(), reason="no built frontend to scan; run npm run build")
def test_the_scanner_fails_on_a_planted_key(tmp_path):
    planted = tmp_path / "dist"
    shutil.copytree(DIST, planted)
    bundle = sorted((planted / "assets").glob("*.js"))[0]
    bundle.write_text(
        bundle.read_text() + '\nconst k = "gsk_9f3aQ7bcD2eF5ghJ8klM0npQ1rStUvWxYz234567890abcdefgh";\n'
    )
    result = run(planted)
    assert result.returncode == 1, result.stdout
    assert "FAIL" in result.stdout
    assert "groq-key" in result.stdout
    assert bundle.name in result.stdout
