"""Repository-wide checks for JSON files"""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"}


def json_files() -> list[Path]:
	return [
		path
		for path in sorted(REPO_ROOT.rglob("*.json"))
		if path.is_file() and not SKIP_DIRS & set(path.relative_to(REPO_ROOT).parts)
	]


def test_repository_has_json_files():
	assert json_files(), f"no .json files found under {REPO_ROOT}"


def test_every_json_file_is_valid():
	errors = []
	for path in json_files():
		try:
			json.loads(path.read_text(encoding="utf-8"))
		except Exception as exc:
			errors.append(f"{path.relative_to(REPO_ROOT)}: {exc}")

	assert not errors, "Invalid JSON files:\n" + "\n".join(errors)
