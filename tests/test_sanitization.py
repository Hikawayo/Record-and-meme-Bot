"""Open-source sanitization firewall test ensuring 0 policy violations."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_open_source_sanitization_clean():
    script_path = REPO_ROOT / "scripts" / "check_sanitization.py"
    spec = importlib.util.spec_from_file_location("check_sanitization", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Scan all non-gitignored files in repository tree
    all_files = [
        p
        for p in REPO_ROOT.rglob("*")
        if p.is_file()
        and not any(
            part in {".git", ".venv", "node_modules", "__pycache__", "data", "app_backup", "web_dist", ".pytest_cache"}
            for part in p.parts
        )
    ]
    violations = mod.scan_repository(all_files)
    assert violations == [], f"Sanitization violations found: {violations}"
