"""Мастер рассылки в браузере: на сервере всегда то, что на экране.

Рассылка уходит из сохранённого черновика, поэтому потерянная правка
означает, что люди получат не тот текст, который видел отправитель.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("playwright.sync_api")

from tests.test_funnel_canvas_e2e import ME, browser, server  # noqa: E402,F401


@pytest.fixture
def wizard(server, browser):  # noqa: F811
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    block = {
        "key": "bc1", "system": False, "title": "Рассылка", "hint": "", "text": "Исходный",
        "default_text": None, "text_editable": True, "entry": [], "command": None,
        "placeholders": [], "fragments": [], "buttons": [], "auto": [], "flows": [],
        "targetable": False, "custom_buttons": True, "media_allowed": True, "media": None,
        "views": 0, "x": None, "y": None,
    }
    page.saved = block

    def answer(route):
        request = route.request
        path = request.url.split("/api", 1)[1].split("?")[0]
        if path == "/auth/me":
            return route.fulfill(json=ME)
        if path == "/funnel/blocks/bc1" and request.method == "PATCH":
            block.update(json.loads(request.post_data))
            return route.fulfill(json={"message": "ок"})
        answers = {
            "/broadcasts": {
                "segments": [{"key": "all", "title": "Все", "hint": "", "count": 5}],
                "owners": [{"id": 1, "title": "Анна"}], "buy_label": None,
                "running": False, "max_text": 4000, "history": [],
            },
            "/broadcasts/draft": {"key": "bc1"},
            "/broadcasts/draft/bc1": {"block": dict(block)},
            "/funnel": {"blocks": [], "media_kinds": [], "tariffs": [], "changes": 0},
            "/overview/warnings": {"warnings": []},
        }
        return route.fulfill(json=answers.get(path, {}))

    page.route(lambda url: url.startswith(server + "/api/"), answer)
    page.goto(f"{server}/broadcasts")
    page.get_by_role("button", name="Создать рассылку").click()
    _step(page, "Сообщение")
    page.wait_for_function("() => [...document.querySelectorAll('textarea')]"
                           ".some(area => area.value === 'Исходный')")
    yield page
    page.close()


def _step(page, name: str) -> None:
    page.get_by_role("button", name=name).first.click()


def _type(page, text: str, pause: int = 0) -> None:
    page.locator("textarea:visible").first.fill(text)
    page.wait_for_timeout(pause)


def test_returning_to_the_first_text_is_saved(wizard):
    _type(wizard, "Другой", 1000)
    assert wizard.saved["text"] == "Другой"
    _type(wizard, "Исходный", 1000)
    assert wizard.saved["text"] == "Исходный"


def test_text_survives_moving_between_steps(wizard):
    _type(wizard, "Последнее слово")
    _step(wizard, "Получатели")
    wizard.wait_for_timeout(1000)
    assert wizard.saved["text"] == "Последнее слово"
    _step(wizard, "Сообщение")
    assert wizard.locator("textarea:visible").first.input_value() == "Последнее слово"


def test_last_words_are_saved_when_leaving(wizard):
    _type(wizard, "Ушёл в меню")
    wizard.locator("aside").get_by_text("Рассылки").click()
    wizard.wait_for_timeout(500)
    assert wizard.saved["text"] == "Ушёл в меню"
