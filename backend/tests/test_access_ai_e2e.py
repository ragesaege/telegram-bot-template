"""«Нейросеть» и «Каналы» в настоящем браузере. Ответы сервера подменены."""

from __future__ import annotations

import copy
import json

import pytest

expect = pytest.importorskip("playwright.sync_api").expect

from tests.test_funnel_canvas_e2e import ME, browser, server  # noqa: E402,F401
from tests.test_payments_card_e2e import CONNECTIONS, AI, SETUP, page  # noqa: E402,F401

UNDELIVERED = {
    "id": 7, "title": "Приглашение в канал", "user_id": 5, "user_name": "Анна", "channel": "Клуб",
    "reason": "Боту не хватает права «Добавление подписчиков».", "error": "Bad Request: not enough rights",
    "attempts": 9, "next_at": None,
}
CHANNEL = {
    "id": 1, "chat_id": -1001234567890, "title": "Закрытый клуб", "username": None,
    "invite_url": "https://t.me/+first", "is_active": True, "bot_is_admin": True,
    "button_title": "Клуб", "button_label": "Войти: Клуб", "tariffs": ["Клуб на год"],
    "status_label": "нет права «Добавление подписчиков»", "status_tone": "danger",
    "advice": "Откройте канал «Закрытый клуб» и включите боту «Добавление подписчиков».",
    "checked_at": "2026-12-24T10:00:00+00:00",
}


class Panel:
    def __init__(self, page, base: str):
        self.page, self.base = page, base
        self.ai = copy.deepcopy(AI)
        self.channel = copy.deepcopy(CHANNEL)
        self.undelivered = [copy.deepcopy(UNDELIVERED)]
        self.writes: list[tuple[str, dict]] = []
        self.errors: list[str] = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.route(lambda url: url.startswith(base + "/api/"), self._answer)

    def connected(self, **extra):
        self.ai.update(connected=True, key_mask="••••-key", state="setup",
                           detail="Попробуйте любой сценарий.", **extra)
        return self

    def _answer(self, route):
        request = route.request
        path = request.url.split("/api", 1)[1].split("?")[0]
        if request.method != "GET":
            body = json.loads(request.post_data or "{}")
            self.writes.append((path, body))
            return route.fulfill(json=self._write(path, body))
        answers = {
            "/auth/me": {**ME, "is_owner": True, "role": "owner"},
            "/integrations": CONNECTIONS,
            "/integrations/payments": SETUP,
            "/integrations/ai": self.ai,
            "/channels": {"channels": [self.channel], "undelivered": self.undelivered,
                          "add_link": "https://t.me/my_bot?startchannel&admin=invite_users"},
        }
        return route.fulfill(json=answers.get(path, {"warnings": []}))

    def _write(self, path: str, body: dict) -> dict:
        scenario = path.removeprefix("/integrations/ai/scenarios/").split("/")
        item = next((one for one in self.ai["scenarios"] if one["key"] == scenario[0]), None)
        if path == "/integrations/ai":
            self.connected()
        elif path == "/integrations/ai/off":
            self.ai = copy.deepcopy(AI)
        elif item and scenario[1:] == ["button"]:
            item["has_button"] = True
        elif item and scenario[1:] == ["try"]:
            if not body["confirm"]:
                return {"needs_confirm": True, "warnings": ["Проба стоит примерно $0.20."]}
            item["test"] = {"status": "running", "error": "", "at": "2026-12-24T10:00:00+00:00"}
        elif item:
            item.update(body)
        elif path.startswith("/channels/undelivered/"):
            self.undelivered = []
        elif path == "/channels/1/check":
            self.channel.update(status_label="работает", status_tone="ok", advice="")
        elif path == "/channels/1/link":
            self.channel["invite_url"] = "https://t.me/+second"
        return {"message": "Готово"}

    def open(self, path: str):
        self.page.goto(self.base + path)
        return self

    def sent(self, path: str) -> list[dict]:
        return [body for where, body in self.writes if where == path]


def _fits(page) -> bool:  # noqa: F811
    return not page.evaluate("document.documentElement.scrollWidth > innerWidth")


def test_connecting_ai(server, page):  # noqa: F811
    panel = Panel(page, server).open("/connections?setup=ai")
    save = page.get_by_role("button", name="Проверить и сохранить")
    save.wait_for()
    assert save.is_disabled()
    page.get_by_label("Ключ fal.ai").fill("not-a-real-key")
    page.get_by_label("Просьб в сутки от одного человека").fill("0")
    assert save.is_disabled()
    page.get_by_label("Просьб в сутки от одного человека").fill("2")
    page.get_by_label("Просьб в сутки всего").fill("20")
    page.get_by_text("больше $4.00 в сутки").wait_for()
    save.click()
    page.get_by_text("Ключ ••••-key").wait_for()
    assert panel.sent("/integrations/ai") == [
        {"key": "not-a-real-key", "user_limit": 2, "total_limit": 20, "proxy": None}
    ]
    # Сохранение ключа само ничего платного не запускает
    assert len(panel.writes) == 1 and panel.errors == []


def test_paid_try_needs_consent_and_shows_progress(server, page):  # noqa: F811
    panel = Panel(page, server).connected().open("/connections")
    path = "/integrations/ai/scenarios/animate/try"
    row = page.get_by_role("region", name="Оживление фото")
    row.get_by_role("button", name="Попробовать").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_text("$0.20").wait_for()
    dialog.get_by_role("button", name="Отмена").click()
    assert panel.sent(path) == [{"confirm": False}]

    row.get_by_role("button", name="Попробовать").click()
    dialog.get_by_role("button", name="Прислать в бота").click()
    working = row.get_by_role("button", name="Готовим…")
    working.wait_for()
    assert working.is_disabled()
    # Остальные сценарии при этом не заблокированы
    other = page.get_by_role("region", name="Нутрициолог")
    assert other.get_by_role("button", name="Попробовать").is_enabled()
    # Страница сама узнаёт, чем кончилась проба
    panel.ai["scenarios"][0]["test"] = {"status": "failed", "error": "На счёте fal.ai нет денег.",
                                        "at": None}
    row.get_by_text("На счёте fal.ai нет денег").wait_for()
    assert [body["confirm"] for body in panel.sent(path)] == [False, False, True]
    assert panel.errors == []


def test_scenario_switch_button_and_settings(server, page):  # noqa: F811
    panel = Panel(page, server).connected().open("/connections")
    row = page.get_by_role("region", name="Нейрофотосессия")
    assert row.get_by_role("button", name="Добавить кнопку").count() == 0
    row.get_by_label("Выключен").click()
    row.get_by_text("Работает для подписчиков").wait_for()
    row.get_by_role("button", name="Добавить кнопку").click()
    row.get_by_role("button", name="Добавить кнопку").wait_for(state="detached")

    row.get_by_role("button", name="Цена и задание").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_text("Деловой портрет, Аватарка").wait_for()
    save = dialog.get_by_role("button", name="Сохранить")
    dialog.get_by_label("Сколько токенов за раз").fill("два")
    assert save.is_disabled()
    dialog.get_by_label("Сколько токенов за раз").fill("5")
    dialog.get_by_label("Бесплатных попыток").fill("1")
    dialog.get_by_role("textbox").last.fill("Моё задание")
    dialog.get_by_role("button", name="Вернуть исходное").click()
    dialog.get_by_role("button", name="Вернуть исходное").wait_for(state="detached")
    dialog.get_by_role("textbox").last.fill("Моё задание")
    save.click()
    row.get_by_text("5 токенов за раз, бесплатных попыток 1").wait_for()
    assert panel.sent("/integrations/ai/scenarios/photoshoot") == [
        {"enabled": True}, {"tokens": 5, "free": 1, "prompt": "Моё задание"},
    ]
    assert panel.errors == []


def test_ai_warnings_proxy_and_off(server, page):  # noqa: F811
    panel = Panel(page, server).connected(
        proxy="1.2.3.4:8000", nothing_to_buy=True,
        broken=[{"file": "sketch.py", "error": "Ошибка в строке 3."}],
    ).open("/connections")
    page.get_by_text("купить их негде").wait_for()
    page.get_by_text("Свой сценарий sketch.py не загрузился").wait_for()
    page.get_by_role("button", name="Настроить").last.click()
    page.get_by_text("Сейчас 1.2.3.4:8000").wait_for()
    page.get_by_text("Убрать прокси").click()
    page.get_by_role("button", name="Проверить и сохранить").click()
    page.get_by_text("Ключ ••••-key").wait_for()
    assert panel.sent("/integrations/ai")[0]["proxy"] == ""
    page.get_by_role("button", name="Настроить").last.click()
    page.get_by_role("button", name="Отключить").last.click()
    page.get_by_text("Готовые сценарии: оживление фото").wait_for()
    assert panel.sent("/integrations/ai/off") == [{}] and panel.errors == []


def test_channel_problem_check_and_retry(server, page):  # noqa: F811
    panel = Panel(page, server).open("/channels")
    page.get_by_text("Боту не хватает права «Добавление подписчиков»").wait_for()
    page.get_by_text("Откройте канал «Закрытый клуб»").wait_for()
    page.get_by_role("button", name="Проверить").click()
    page.get_by_text("Откройте канал «Закрытый клуб»").wait_for(state="detached")
    page.get_by_role("button", name="Повторить").click()
    page.get_by_text("Не дошло до людей").wait_for(state="detached")
    assert panel.sent("/channels/undelivered/7/retry") == [{}]
    page.get_by_text("Ссылка для вступления").click()
    page.get_by_role("button", name="Выпустить новую").click()
    page.get_by_text("https://t.me/+second").wait_for()
    assert panel.errors == []


def test_adding_a_channel_opens_telegram(server, page):  # noqa: F811
    Panel(page, server).open("/channels")
    page.get_by_role("button", name="Добавить канал").click()
    link = page.get_by_role("link", name="Выбрать канал")
    expect(link).to_have_attribute("href", "https://t.me/my_bot?startchannel&admin=invite_users")


def test_fits_a_phone(server, page):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    panel = Panel(page, server).connected(proxy="1.2.3.4:8000").open("/connections")
    page.get_by_text("Ключ ••••-key").wait_for()
    assert _fits(page)
    page.get_by_role("button", name="Настроить").last.click()
    page.get_by_role("button", name="Проверить и сохранить").wait_for()
    assert _fits(page)
    panel.open("/channels")
    page.get_by_text("Не дошло до людей").wait_for()
    assert _fits(page) and panel.errors == []
