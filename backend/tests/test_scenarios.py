"""Описания сценариев, в том числе своих из app/scenarios/custom.

Сети и базы нет: проверяется, что файл написан правильно. Если добавили
свой сценарий, прогоните этот файл.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app import scenarios
from app.scenarios import Ask, Scenario
from app.services import bot_blocks

EVERY = [
    (item, option)
    for item in scenarios.ALL.values()
    for option in (item.options or (None,))
]


def test_nothing_is_broken():
    assert scenarios.BROKEN == {}
    assert list(scenarios.ALL)[:4] == ["animate", "photoshoot", "room", "nutrition"]


@pytest.mark.parametrize(("item", "option"), EVERY, ids=lambda x: getattr(x, "key", "-"))
def test_request_is_complete(item: Scenario, option):
    key = option.key if option else ""
    photo = "https://example.com/me.jpg" if item.wants_photo(key) else ""
    call = item.build(Ask(prompt="ЗАДАНИЕ", photo=photo, option=key))
    assert re.fullmatch(r"[a-z0-9][\w.-]*(/[\w.-]+)+", call.model), call.model
    sent = str(call.payload)
    assert "ЗАДАНИЕ" in sent
    assert (photo in sent) if photo else ("example.com" not in sent)
    assert item.price_usd > 0 and item.tokens >= 0 and item.free >= 0


@pytest.mark.parametrize("item", scenarios.ALL.values(), ids=lambda x: x.key)
def test_fits_telegram(item: Scenario):
    assert item.result in ("image", "video", "text")
    assert len(item.button) <= bot_blocks.BUTTON_TEXT_LIMIT and len(item.text) <= 1000
    assert len(item.done) <= 900
    for option in item.options:
        assert len(option.title) <= 28 and len(option.ask) <= 1000
        assert len(f"ai:agree:{item.key}:{option.key}".encode()) <= 64
    # Сообщение сценария есть в «Сообщениях бота», и на него можно поставить кнопку
    assert bot_blocks.BY_KEY[scenarios.block_of(item.key)].targetable


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(scenarios, "ALL", dict(scenarios.ALL))
    monkeypatch.setattr(scenarios, "BROKEN", {})


def test_example_from_readme_works(registry, monkeypatch, tmp_path):
    """Образец из инструкции обязан работать, а ошибка — не ронять бота."""
    from app.scenarios import custom

    readme = Path(custom.__path__[0], "README.md").read_text(encoding="utf-8")
    code = re.search(r"```python\n(.*?)```", readme, re.S)[1]
    (tmp_path / "readme_example.py").write_text(code, encoding="utf-8")
    (tmp_path / "readme_broken.py").write_text("SCENARIO = 1", encoding="utf-8")
    (tmp_path / "readme_taken.py").write_text(code.replace('"sketch"', '"room"'), encoding="utf-8")
    (tmp_path / "_draft.py").write_text("raise RuntimeError", encoding="utf-8")
    monkeypatch.setattr(custom, "__path__", [str(tmp_path)])
    monkeypatch.setattr(scenarios, "_BUILT_IN", ())
    scenarios._load()
    assert scenarios.get("sketch").title == "Рисунок карандашом"
    assert set(scenarios.BROKEN) == {"readme_broken.py", "readme_taken.py"}
    assert "занят" in scenarios.BROKEN["readme_taken.py"]
