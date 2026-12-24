"""Сбой загрузки в браузере: понятный экран вместо вечной заглушки. И ширина на телефоне."""

from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api")

from tests.test_funnel_canvas_e2e import ME, browser, server  # noqa: E402,F401

LONG = "Портрет. Продвинутый уровень с очень длинным названием, которое не помещается в телефон"
PERSON = {
    "id": 5, "display_name": "🌸 Анна", "username": "anna", "source_code": None,
    "created_at": "2026-12-01T10:00:00+03:00", "purchased_at": None, "is_blocked": False,
    "last_active_at": "2026-12-02T10:00:00+03:00", "followups_enabled": True,
}
USERS = {
    "people": [PERSON], "segment": "all", "query": "", "page": 1, "has_next": False,
    "segments": [{"key": "all", "title": "Все", "hint": "", "count": 1},
                 {"key": "x", "title": f"Купили: {LONG}", "hint": "", "count": 1}],
}
OVERVIEW = {
    "warnings": [], "branches": [], "arrivals": [], "products": [], "periods": [],
    "daily": {"step": "day", "points": []}, "totals": {"users": 1, "opened": 1, "buyers": 1},
    "journey": {
        "steps": [], "conversion": 18.5,
        "tariffs": [{"title": LONG, "buyers": 1, "amount": 4990.5, "includes": [LONG]}],
        "access": [{"title": LONG, "got": 2, "used": 1, "missing": 1, "segment": "x"}],
    },
}


@pytest.fixture
def panel(browser, server):  # noqa: F811
    page = browser.new_page(viewport={"width": 390, "height": 844})
    page.set_default_timeout(10_000)
    page.set_default_navigation_timeout(40_000)
    # Настройка закончена, иначе «Сводка» открыла бы мастер
    ready = {"finished": True, "steps": [], "later": False}
    answers = {"/auth/me": ME, "/users": USERS, "/overview": OVERVIEW, "/onboarding": ready}

    def answer(route):
        path = route.request.url.split("/api", 1)[1].split("?")[0]
        found = answers.get(path, {"warnings": []})
        if isinstance(found, int):
            return route.fulfill(status=found, json={"detail": f"Причина {found}"})
        return route.fulfill(json=found)

    page.route(lambda url: url.startswith(server + "/api/"), answer)
    page.answers, page.base = answers, server
    yield page
    page.close()


def test_failed_section_explains_and_retries(panel):
    panel.answers["/users"] = 500
    panel.goto(panel.base + "/users")
    panel.get_by_role("alert").get_by_text("Причина 500").wait_for()
    # Меню на месте, соседний раздел открывается, а возврат пробует заново
    panel.get_by_title("Меню", exact=True).click()
    panel.get_by_role("link", name="Сводка").click()
    panel.get_by_text("Что купили").wait_for()
    panel.go_back()
    panel.get_by_role("alert").wait_for()
    panel.answers["/users"] = USERS
    panel.get_by_role("button", name="Повторить").click()
    panel.get_by_text("Анна").wait_for()


def test_broken_page_does_not_blank_the_panel(panel):
    panel.answers["/users"] = {"people": None}
    panel.goto(panel.base + "/users")
    panel.get_by_role("button", name="Обновить страницу").wait_for()
    assert panel.get_by_title("Меню", exact=True).is_visible()


def test_connections_are_closed_for_helpers(panel):
    panel.answers["/auth/me"] = {**ME, "role": "admin", "is_owner": False}
    panel.goto(panel.base + "/connections")
    panel.get_by_text("Подключения открывает только владелец").wait_for()


@pytest.mark.parametrize(("path", "ready"), [("/users", "Анна"), ("/", "Что купили")])
def test_long_names_fit_the_phone(panel, path, ready):
    panel.goto(panel.base + path)
    panel.get_by_text(ready).first.wait_for()
    assert panel.evaluate("document.documentElement.scrollWidth") <= 390
    if path == "/users":
        # Кружок с целой буквой, а не с половиной эмодзи
        assert panel.get_by_text("🌸", exact=True).count() == 1
