"""Цепочки в настоящем браузере: доставка, порядок, задержки, карточка человека."""

from __future__ import annotations

import copy
import json

import pytest

pytest.importorskip("playwright.sync_api")

from tests.test_funnel_canvas_e2e import (  # noqa: E402,F401
    ME,
    REMINDER_BLOCK,
    REMINDERS,
    _data,
    browser,
    server,
)

REASON = "Telegram не принял ссылку в кнопке."
STEP = {"id": 7, "audience": "all", "position": 1, "delay_minutes": 30, "is_active": True,
        "reached": 3, "failed": 0, "retrying": 0, "error": None, "due": 0,
        "block": {**REMINDER_BLOCK, "status": "published"}}
PERSON = {
    "person": {"id": 5, "display_name": "Анна", "username": "anna", "source_code": None,
               "email": None, "created_at": "2026-12-01T10:00:00+00:00", "purchased_at": None,
               "last_active_at": "2026-12-02T10:00:00+00:00", "followups_enabled": True,
               "is_blocked": False, "blocked_at": None},
    "channels": [], "payments": [], "entitlements": [], "features": [], "timeline": [],
    "tokens": {"balance": 0, "history": []},
    "last_message": {"title": "Тарифы", "at": "2026-12-02T10:00:00+00:00"},
    "chain": {"problem": "", "lanes": [{"title": "Всем, кто запустил бота", "steps": [
        {"id": 1, "title": "Знакомство", "state": "sent", "at": "2026-12-01T11:00:00+00:00", "error": None},
        {"id": 2, "title": "Польза", "state": "failed", "at": "2026-12-02T11:00:00+00:00", "error": REASON},
        {"id": 3, "title": "Отзывы", "state": "waiting", "at": None, "error": None},
    ]}]},
}


class Panel:
    def __init__(self, page, base: str):
        self.page, self.base = page, base
        self.data = copy.deepcopy(REMINDERS)
        self.data["audiences"].insert(
            0, {"value": "all", "label": "Всем, кто запустил бота", "after": "после запуска бота"}
        )
        self.data["changes"] = 0
        second = {**copy.deepcopy(STEP), "id": 8, "delay_minutes": 90}
        self.data["steps"] = [copy.deepcopy(STEP), second]
        self.person = copy.deepcopy(PERSON)
        self.due = 0
        self.asked: list[str] = []
        self.writes: list[tuple[str, str, dict]] = []
        self.dialogs: list[str] = []
        self.errors: list[str] = []
        self.agree = True
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("dialog", self._dialog)
        page.route(lambda url: url.startswith(base + "/api/"), self._answer)

    def _dialog(self, dialog):
        self.dialogs.append(dialog.message)
        dialog.accept() if self.agree else dialog.dismiss()

    def _answer(self, route):
        request = route.request
        path = request.url.split("/api", 1)[1]
        if request.method != "GET":
            self.writes.append((request.method, path, json.loads(request.post_data or "{}")))
            return route.fulfill(json={"message": "Готово"})
        if path.startswith("/followups/due"):
            self.asked.append(path)
            return route.fulfill(json={"count": self.due})
        answers = {"/auth/me": ME, "/followups": self.data, "/funnel": _data(),
                   "/users/5": self.person}
        return route.fulfill(json=answers.get(path.split("?")[0], {"warnings": []}))

    def open(self, path: str = "/funnel?sheet=reminders"):
        self.page.goto(self.base + path)
        if "funnel" in path:
            self.page.wait_for_selector(".react-flow__node-step")
            self.page.wait_for_timeout(600)
        return self


@pytest.fixture
def page(browser):  # noqa: F811
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.set_default_timeout(10_000)
    page.set_default_navigation_timeout(40_000)  # панель впервые собирается на ходу
    yield page
    page.close()


def test_failed_delivery_shows_reason_and_repeats(server, page):  # noqa: F811
    panel = Panel(page, server)
    panel.data["steps"][0].update(failed=2, error=REASON)
    panel.open()
    card = page.locator(".react-flow__node-step").first
    assert "Не дошло: 2" in card.inner_text() and REASON in card.inner_text()
    card.get_by_role("button", name="Повторить").click()
    page.wait_for_timeout(300)
    assert [w[:2] for w in panel.writes] == [("POST", "/followups/7/retry")]
    assert page.get_by_role("dialog").count() == 0  # редактор не открылся заодно
    assert panel.errors == []


def test_bot_retries_itself_without_a_button(server, page):  # noqa: F811
    panel = Panel(page, server)
    panel.data["steps"][0].update(retrying=1, error="Нет связи с Telegram.")
    panel.open()
    card = page.locator(".react-flow__node-step").first
    assert "Бот повторит сам: 1" in card.inner_text()
    assert card.get_by_role("button", name="Повторить").count() == 0


def test_arrows_swap_neighbours(server, page):  # noqa: F811
    panel = Panel(page, server).open()
    first, second = (page.locator(".react-flow__node-step").nth(i) for i in (0, 1))
    assert first.get_by_role("button", name="Отправлять раньше").is_disabled()
    assert second.get_by_role("button", name="Отправлять позже").is_disabled()
    first.get_by_role("button", name="Отправлять позже").click()
    page.wait_for_timeout(300)
    assert panel.writes == [("POST", "/followups/7/move", {"earlier": False})]
    assert page.get_by_role("dialog").count() == 0


def test_minutes_and_who_gets_it_at_once(server, page):  # noqa: F811
    panel = Panel(page, server)
    panel.due = 12
    panel.open()
    assert page.get_by_text("через 30 минут после запуска бота").count() == 1
    assert page.get_by_text("через 1 ч 30 мин после запуска бота").count() == 1
    page.locator(".react-flow__node-step").first.click(position={"x": 60, "y": 12})
    dialog = page.get_by_role("dialog")
    dialog.get_by_text("У 12 клиентов это время уже прошло.").wait_for()
    assert "audience=all&delay_minutes=30&step_id=7" in panel.asked[-1]
    dialog.get_by_role("button", name="часов").click()
    dialog.get_by_role("button", name="Сохранить").click()
    page.wait_for_timeout(400)
    body = next(b for m, p, b in panel.writes if p == "/followups/7")
    assert body["delay_minutes"] == 30 * 60


@pytest.mark.parametrize("agree", [True, False])
def test_switching_on_warns_about_the_queue(server, page, agree):  # noqa: F811
    panel = Panel(page, server)
    panel.agree = agree
    panel.data["enabled"] = False
    panel.data["steps"][0]["due"] = 5
    # Неопубликованное не уйдёт, поэтому в число не входит
    panel.data["steps"][1]["due"] = 40
    panel.data["steps"][1]["block"]["status"] = "new"
    panel.open()
    page.get_by_text("Напоминания выключены").first.click()
    page.wait_for_timeout(300)
    assert len(panel.dialogs) == 1 and "5 сообщений" in panel.dialogs[0]
    assert len(panel.writes) == (1 if agree else 0)


def test_person_card_shows_the_chain_and_repeats(server, page):  # noqa: F811
    panel = Panel(page, server).open("/users/5")
    page.get_by_text("Последнее открытое сообщение: «Тарифы»").wait_for()
    text = page.locator("main").inner_text()
    for part in ("Знакомство", "Отправлено", "Не дошло", REASON, "Отзывы", "Дальше"):
        assert part in text
    page.get_by_role("button", name="Повторить").click()
    page.wait_for_timeout(300)
    assert [w[:2] for w in panel.writes] == [("POST", "/users/5/followups/2/retry")]
    assert panel.errors == []


def test_person_card_explains_silence_and_fits_a_phone(server, page):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    panel = Panel(page, server)
    panel.person["chain"]["problem"] = "Клиент отключил напоминания."
    panel.open("/users/5")
    page.get_by_text("Клиент отключил напоминания.").wait_for()
    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
    assert panel.errors == []
