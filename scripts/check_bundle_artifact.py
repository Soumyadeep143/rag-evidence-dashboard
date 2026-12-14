#!/usr/bin/env python3
"""Scan the shipped frontend bundle for credentials.

A VITE_-prefixed variable is inlined into the client bundle at build time, so a secret in
one never appears in a packaging manifest: it is compiled into a JavaScript file the
browser downloads. This reads the built artifact and matches on the value, not the name.

Usage: python scripts/check_bundle_artifact.py [dist_dir]
Exit: 0 clean, 1 a credential-shaped value was found.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

DIST = Path(sys.argv[1] if len(sys.argv) > 1 else "frontend/dist")
ROOT = Path(__file__).resolve().parents[1]

# Patterns match the value a provider issues, not the variable name holding it.
PATTERNS = {
    "google-api-key": re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    "openai-key": re.compile(r"sk-(?:proj-)?[A-Za-z0-9_\-]{20,}"),
    "anthropic-key": re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    "groq-key": re.compile(r"gsk_[A-Za-z0-9]{40,}"),
    "github-token": re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}"),
    "aws-access-key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "slack-token": re.compile(r"xox[abposr]-[A-Za-z0-9\-]{10,}"),
    "jwt": re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    "private-key-block": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "postgres-uri-with-password": re.compile(r"postgres(?:ql)?://[^\s:/@]+:[^\s@]+@"),
    "vercel-oidc": re.compile(r"vercel_oidc_[A-Za-z0-9_\-]{10,}"),
}
# A value is skipped only when a placeholder marker is part of the value itself. A wide
# window around the match would let the filter swallow a real key that happens to sit near
# the word "example" or "fake" in a comment or a test fixture.
PLACEHOLDER = re.compile(r"(?i)placeholder|your[_-]?(?:key|token)|xxxx|redacted|changeme|<[a-z-]+>")
PLACEHOLDER_WINDOW = 20
PUBLIC_PREFIXES = ("VITE_", "REACT_APP_", "NEXT_PUBLIC_")
SECRETISH_NAME = re.compile(r"(?i)key|secret|token|password|passwd|credential|private")
SKIP_SUFFIXES = {".map"}


def bundle_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix not in SKIP_SUFFIXES)


def scan(files: list[Path]) -> list[str]:
    hits = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for name, pattern in PATTERNS.items():
            for match in pattern.finditer(text):
                value = match.group(0)
                # Only the value itself, and only the first 20 characters of it, can mark
                # itself as a placeholder. Nothing outside the match can.
                if PLACEHOLDER.search(value) or PLACEHOLDER.search(value[:PLACEHOLDER_WINDOW]):
                    continue
                hits.append(f"{path}: {name}: {match.group(0)[:24]}…")
    return hits


def public_variables() -> tuple[list[str], list[str]]:
    """Every build-time-public variable the project declares, and the secret-shaped ones."""
    names: set[str] = set()
    for base in (ROOT, ROOT / "frontend"):
        for path in base.glob(".env*"):
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name = line.split("=", 1)[0].strip()
                if name.startswith(PUBLIC_PREFIXES):
                    names.add(name)
    for path in (ROOT / "frontend" / "src").rglob("*"):
        if path.suffix in {".js", ".jsx", ".ts", ".tsx"}:
            for name in re.findall(r"import\.meta\.env\.([A-Z0-9_]+)", path.read_text(errors="ignore")):
                if name.startswith(PUBLIC_PREFIXES):
                    names.add(name)
    flagged = sorted(name for name in names if SECRETISH_NAME.search(name))
    return sorted(names), flagged


def main() -> int:
    files = bundle_files(DIST)
    hits = scan(files)
    names, flagged = public_variables()
    print(f"artifact: {DIST} ({len(files)} files, {sum(f.stat().st_size for f in files)} bytes)")
    print(f"public build-time variables: {len(names)} {names}")
    print(f"secret-shaped public variables: {len(flagged)} {flagged}")
    print(f"credential-shaped values in the bundle: {len(hits)}")
    for hit in hits:
        print(f"  {hit}")
    ok = not hits and not flagged
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
