#!/usr/bin/env python3
"""Open-source sanitization static scanner for Record-and-meme-Bot.

Verifies that no private paths, runtime databases, real config files, or
forbidden sensitive tokens are accidentally tracked in the public repository.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_TRACKED_PATTERNS = [
    re.compile(r"(^|/)data/"),
    re.compile(r"(^|/)app_backup/"),
    re.compile(r"(^|/)config\.toml$"),
    re.compile(r"\.(db|sqlite|sqlite3|log)$", re.IGNORECASE),
    re.compile(r"(^|/)\.env(\.|$)"),
]

# Detect hardcoded personal Windows/Unix home absolute paths in source/docs
FORBIDDEN_CONTENT_PATTERNS = [
    ("Windows user absolute path", re.compile(r"[A-Za-z]:\\Users\\[^\s\"'`]+", re.IGNORECASE)),
    ("Windows drive absolute path", re.compile(r"(?<![A-Za-z])[C-Z]:\\(?:Program Files|Work|Projects|Bot|OA|Corp)[^\s\"'`]*", re.IGNORECASE)),
    ("macOS/Linux personal home path", re.compile(r"/(?:Users|home)/(?!antigravity/example|user/|demo/)[A-Za-z0-9_.-]+/")),
    ("Private key header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
]

TEXT_EXTENSIONS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".css", ".html", ".json", ".toml",
    ".md", ".yml", ".yaml", ".bat", ".sh", ".txt", ".cfg", ".ini",
}

ALLOWLIST_FILES = {
    "scripts/check_sanitization.py",
    "tests/test_sanitization.py",
    "tests/test_media_store.py",
}


def get_tracked_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    files: list[Path] = []
    for line in result.stdout.splitlines():
        rel = line.strip()
        if rel:
            files.append(REPO_ROOT / rel)
    return files


def scan_repository(files: list[Path] | None = None) -> list[str]:
    violations: list[str] = []
    target_files = files if files is not None else get_tracked_files()

    for path in target_files:
        if not path.exists() or not path.is_file():
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()

        for pat in FORBIDDEN_TRACKED_PATTERNS:
            if pat.search(rel):
                violations.append(f"[FORBIDDEN FILE] {rel} matches {pat.pattern}")

        if rel in ALLOWLIST_FILES:
            continue

        if path.suffix.lower() not in TEXT_EXTENSIONS:
            continue

        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        for line_no, line in enumerate(text.splitlines(), start=1):
            for label, pat in FORBIDDEN_CONTENT_PATTERNS:
                if pat.search(line):
                    violations.append(f"[CONTENT:{label}] {rel}:{line_no}: {line.strip()[:120]}")

    return violations


def main() -> int:
    violations = scan_repository()
    if violations:
        print("Sanitization check FAILED:")
        for v in violations:
            print(f"  - {v}")
        return 1
    print("Sanitization check PASSED: 0 violations found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
