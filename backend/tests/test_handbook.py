"""Инструкции не должны обещать того, чего в проекте нет."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FILES = ["README.md", "CONTRIBUTING.md", "SECURITY.md", "START_WITH_CODEX.md", "AGENTS.md", "docs/INSTALL.md",
         "docs/OPERATIONS.md", "docs/OWNER.md", "docs/DEVELOPER.md"]

if not (ROOT / "AGENTS.md").exists():
    pytest.skip("рядом нет корня проекта", allow_module_level=True)


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _anchor(title: str) -> str:
    return re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")


@pytest.mark.parametrize("name", FILES)
def test_links_paths_and_commands_exist(name):
    text = _read(name)
    here = (ROOT / name).parent
    for target in re.findall(r"\]\(([^)]+)\)", text):
        if target.startswith("https://"):
            continue
        path, _, anchor = target.partition("#")
        file = here / path if path else ROOT / name
        assert file.exists(), target
        if anchor:
            titles = re.findall(r"^#+ (.+)$", file.read_text(encoding="utf-8"), re.M)
            assert anchor in {_anchor(title) for title in titles}, target
    for path in re.findall(r"`((?:backend|frontend|ops|docs|traefik)/[\w./-]+)`", text):
        assert (ROOT / path).exists(), path
    commands = set(re.findall(r"^\s+([a-z|]+)\)", _read("ops/server.sh").split("\nmain()")[1], re.M))
    known = {word for group in commands for word in group.split("|")}
    used = set(re.findall(r"ops/server\.sh ([a-z]+)", text))
    assert used <= known, used - known


def test_codex_reads_the_whole_instruction():
    """Codex обрезает AGENTS.md на 32 КиБ, а кириллица занимает по два байта."""
    assert len((ROOT / "AGENTS.md").read_bytes()) < 24_000
    assert "AGENTS.md" in _read("START_WITH_CODEX.md")
