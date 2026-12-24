"""Строка «Telegram» и панель до первого входа. Ответы сервера подменены."""

from __future__ import annotations

import copy
import json

import pytest

pytest.importorskip("playwright.sync_api")

from tests.test_funnel_canvas_e2e import browser, server  # noqa: E402,F401
from tests.test_payments_card_e2e import CONNECTIONS, Panel as Base, page  # noqa: E402,F401

TOKEN = "1234567890:not-a-real-token"
URLS = ["https://panel.example.ru", "https://panel.example.ru/api/auth/oidc/callback"]
EMPTY = {
    "bot": {"connected": False, "running": False, "name": "", "username": "", "link": "",
            "token_mask": "", "ok": None, "detail": "", "checked_at": None, "problem": ""},
    "login": {"ready": False, "secret_mask": "", "allowed_urls": URLS},
    "relay": {"url": ""},
}


class Panel(Base):
    """setup=True: никто не вошёл, подключение открыто сразу после установки."""

    def __init__(self, page, base: str, *, setup: bool | None = None, connections=EMPTY):  # noqa: F811
        super().__init__(page, base)
        self.signed_out, self.first_run = setup is not None, bool(setup)
        self.state = copy.deepcopy(connections)
        self.refuse = ""

    def _answer(self, route):
        request = route.request
        path = request.url.split("/api", 1)[1].split("?")[0]
        if path == "/auth/me" and self.signed_out:
            return route.fulfill(status=401, json={"detail": "Нужно войти."})
        if path == "/auth/options":
            return route.fulfill(json={"telegram": self.state["login"]["ready"],
                                       "setup": self.first_run, "project_name": "Мой бот"})
        if path == "/integrations":
            return route.fulfill(json=self.state)
        if path in ("/integrations/bot", "/integrations/login", "/integrations/bot/check"):
            body = json.loads(request.post_data or "{}")
            self.writes.append((path, body))
            if self.refuse:
                return route.fulfill(status=400, json={"detail": self.refuse})
            if self.warnings and path == "/integrations/bot" and not body["confirm"]:
                return route.fulfill(json={"needs_confirm": True, "warnings": self.warnings})
            if path == "/integrations/bot":
                self.state["bot"] = copy.deepcopy(CONNECTIONS["bot"])
            if path == "/integrations/login":
                self.state["login"].update(ready=True, secret_mask="••••cret")
            return route.fulfill(json={"message": "Готово"})
        return super()._answer(route)


def test_first_run_from_token_to_login(server, page):  # noqa: F811
    panel = Panel(page, server, setup=True).open("/")
    page.get_by_text("Не подключён").wait_for()
    assert page.url.endswith("/connections")
    # До входа открыт только этот раздел, остальные видны, но закрыты
    page.get_by_role("link", name="Пользователи").first.click(force=True)
    assert page.url.endswith("/connections")
    assert page.get_by_text("Приём платежей").count() == 0
    assert page.get_by_role("link", name="Войти через Telegram").count() == 0

    page.get_by_role("button", name="Подключить").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_text("Где взять токен").wait_for()
    save = dialog.get_by_role("button", name="Сохранить")
    assert save.is_disabled()
    dialog.get_by_role("textbox", name="Токен бота").fill(TOKEN)
    save.click()
    page.get_by_text("@my_bot").wait_for()
    assert page.get_by_role("dialog").count() == 0

    page.get_by_role("button", name="Настроить").click()
    for url in URLS:
        dialog.get_by_text(url, exact=True).wait_for()
    dialog.get_by_label("Client Secret").fill("not-a-real-secret")
    dialog.get_by_role("button", name="Сохранить").click()
    enter = page.get_by_role("link", name="Войти через Telegram")
    enter.wait_for()
    assert enter.get_attribute("href") == "/api/auth/oidc/start"
    assert panel.writes == [
        ("/integrations/bot", {"token": TOKEN, "confirm": False}),
        ("/integrations/login", {"secret": "not-a-real-secret"}),
    ]
    assert TOKEN not in page.content() and panel.errors == []


def test_closed_setup_shows_login_page(server, page):  # noqa: F811
    Panel(page, server, setup=False).open("/connections")
    page.get_by_text("открой вкладку подключения бота").wait_for()
    assert page.get_by_text("Не подключён").count() == 0


def test_wrong_token_keeps_dialog_open(server, page):  # noqa: F811
    panel = Panel(page, server)
    panel.refuse = "Telegram не принял токен."
    panel.open("/connections")
    # Первая кнопка на странице: строка Telegram стоит раньше платежей и нейросети
    page.get_by_role("button", name="Подключить").first.click()
    page.get_by_role("textbox", name="Токен бота").fill("1:wrong")
    page.get_by_role("button", name="Сохранить").click()
    page.get_by_text("Telegram не принял токен.").first.wait_for()
    assert page.get_by_role("textbox", name="Токен бота").input_value() == "1:wrong"


def test_changing_bot_asks_first(server, page):  # noqa: F811
    panel = Panel(page, server, connections=CONNECTIONS)
    panel.warnings = ["Подписчики должны сами запустить нового бота."]
    panel.open("/connections")
    menu = page.get_by_role("button", name="Действия с ботом")
    menu.click()
    page.get_by_role("button", name="Проверить", exact=True).click()
    menu.click()
    page.get_by_role("button", name="Изменить токен").click()
    page.get_by_role("textbox", name="Токен бота").fill(TOKEN)
    page.get_by_role("button", name="Сохранить").click()
    page.get_by_text("Подписчики должны сами запустить нового бота.").wait_for()
    page.get_by_role("button", name="Оставить как есть").click()
    assert page.get_by_role("textbox", name="Токен бота").input_value() == TOKEN
    page.get_by_role("button", name="Сохранить").click()
    page.get_by_role("dialog").get_by_role("button", name="Подключить").click()
    page.get_by_role("dialog").wait_for(state="detached")
    assert [body.get("confirm") for body in panel.sent("/integrations/bot")] == [False, False, True]
    assert panel.sent("/integrations/bot/check") == [{}] and panel.errors == []


@pytest.mark.parametrize("width", [1280, 390])
def test_fits_the_screen(server, page, width):  # noqa: F811
    page.set_viewport_size({"width": width, "height": 800})
    Panel(page, server, setup=True, connections={**EMPTY, "bot": CONNECTIONS["bot"]}).open("/")
    for button in ("Настроить", None):
        if button:
            page.get_by_role("button", name=button).click()
        else:
            page.get_by_role("button", name="Отменить").click()
            page.get_by_role("button", name="Действия с ботом").click()
        page.wait_for_timeout(200)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
