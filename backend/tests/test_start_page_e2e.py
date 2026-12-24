"""«Начало работы» и публикация в настоящем браузере.

Ответы сервера подменены, но подмена помнит состояние: сохранили контакт —
шаг закрылся. Так видно, что страница сама ведёт к следующему шагу.
"""

from __future__ import annotations

import json

import pytest

expect = pytest.importorskip("playwright.sync_api").expect

from tests.test_funnel_canvas_e2e import ME, _data, browser, server  # noqa: E402,F401


class Panel:
    def __init__(self, page, base: str, *, owner: bool = True):
        self.page, self.base = page, base
        self.done = {"bot": True, "about": False, "greeting": False, "check": False}
        self.later = False
        # Список — ответы на сохранение придержаны: так видно промежуточное
        # состояние, на какой бы машине ни шёл тест
        self.held: list | None = None
        self.name, self.contact = "Мой бот", ""
        self.funnel = _data()
        self.writes: list[tuple[str, str, dict]] = []
        self.errors: list[str] = []
        self.me = {**ME, "is_owner": owner, "role": "owner" if owner else "admin"}
        # Приветствие ведёт в «Свободный»
        start = next(b for b in self.funnel["blocks"] if b["key"] == "start")
        start["buttons"] = [
            {"id": "c0", "text": "Подробнее", "kind": "block", "target": "m1", "url": None}
        ]
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.route(lambda url: url.startswith(base + "/api/"), self._answer)

    def open(self, path: str):
        self.page.goto(self.base + path)
        return self

    def _state(self) -> dict:
        return {
            "steps": [{"key": key, "done": done} for key, done in self.done.items()],
            "finished": all(self.done.values()),
            "later": self.later,
            "bot": {"connected": True, "running": True, "username": "my_bot",
                    "link": "https://t.me/my_bot", "problem": ""},
            "about": {"project_name": self.name, "support_contact": self.contact},
            "greeting": {"text": "", "changes": 0},
            "payments": {"state": "off", "detail": "", "title": ""},
            "ai": {"state": "off", "detail": ""},
            "channel": {"state": "off", "detail": ""},
        }

    def _answer(self, route):
        request = route.request
        path = request.url.split("/api", 1)[1].split("?")[0]
        if request.method != "GET":
            body = json.loads(request.post_data or "{}")
            self.writes.append((request.method, path, body))
            if path == "/settings/save":
                self.name = body["values"]["project_name"]
                self.contact = body["values"]["support_contact"]
                self.done["about"] = True
            if path == "/funnel/publish":
                self.done["greeting"] = True
                self.funnel["changes"] = 0
            if path == "/onboarding/later":
                self.later = True
            if self.held is not None and request.method == "PATCH":
                self.held.append(route)
                return None
            return route.fulfill(json={"message": "Готово"})
        answers = {
            "/auth/me": {**self.me, "project_name": self.name},
            "/onboarding": self._state(),
            "/funnel": self.funnel,
            "/overview": {
                "warnings": [], "branches": [],
                "arrivals": [], "daily": {"step": "day", "points": []},
                "totals": {"users": 0, "active": 0, "opened": 0, "buyers": 0},
                "periods": [{"key": "30", "title": "30 дней"}], "products": [],
                "journey": {"steps": [], "conversion": 0, "tariffs": [], "access": []},
            },
            "/overview/warnings": {"warnings": []},
        }
        return route.fulfill(json=answers.get(path, {}))

    def sent(self, path: str) -> list[dict]:
        return [body for _, where, body in self.writes if where == path]


@pytest.fixture
def page(browser):  # noqa: F811
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.set_default_timeout(10_000)
    page.set_default_navigation_timeout(40_000)  # панель впервые собирается на ходу
    yield page
    page.close()


def test_wizard_leads_from_step_to_step(server, page):  # noqa: F811
    panel = Panel(page, server).open("/")
    page.wait_for_url("**/start")
    page.get_by_text("Готово 1 из 4").wait_for()

    page.get_by_label("Название проекта").fill("Школа рисования")
    page.get_by_label("Контакт для вопросов").fill("@anna_help")
    page.get_by_role("button", name="Сохранить").click()
    page.get_by_text("Готово 2 из 4").wait_for()
    assert page.locator("aside").get_by_text("Школа рисования").is_visible()
    assert page.title() == "Школа рисования"

    # Правка приветствия уходит в черновик, до этого публиковать нельзя
    area = page.get_by_role("textbox", name="Текст сообщения").first
    before = area.input_value()
    publish = page.get_by_role("button", name="Опубликовать")
    panel.held = []
    with page.expect_request("**/api/funnel/blocks/start"):
        area.fill("Привет!")
    expect(publish).to_be_disabled()
    held, panel.held = panel.held, None
    for route in held:
        route.fulfill(json={"message": "Готово"})
    expect(publish).to_be_enabled()
    assert panel.sent("/funnel/blocks/start")[-1]["text"] == "Привет!"
    # Вернуть исходный текст — тоже правка, её нельзя потерять
    with page.expect_request("**/api/funnel/blocks/start"):
        area.fill(before)
    expect(publish).to_be_enabled()
    assert panel.sent("/funnel/blocks/start")[-1]["text"] == before

    # Следующее сообщение правится тут же, проверка шлёт то, что открыто
    page.get_by_role("button", name="По кнопке: Свободный").click()
    page.get_by_role("button", name="Отправить себе").click()
    page.wait_for_timeout(300)
    assert panel.sent("/funnel/blocks/m1/test") == [{}]

    publish.click()
    page.get_by_text("Готово 3 из 4").wait_for()
    page.get_by_text("Ждём ваш /start").wait_for()

    # Владелец отправил /start: страница узнаёт об этом сама
    panel.done["check"] = True
    page.get_by_text("Готово 4 из 4").wait_for(timeout=8000)
    assert panel.errors == []


def test_last_words_are_saved_when_leaving(server, page):  # noqa: F811
    panel = Panel(page, server)
    panel.done["about"] = True
    panel.open("/start")
    page.get_by_role("textbox", name="Текст сообщения").first.fill("Не потеряй меня")
    page.locator("aside").get_by_text("Сводка").click()
    page.wait_for_timeout(500)
    assert panel.sent("/funnel/blocks/start")[-1]["text"] == "Не потеряй меня"


def test_postponed_wizard_stays_out_of_the_way(server, page):  # noqa: F811
    panel = Panel(page, server).open("/")
    page.get_by_role("button", name="Настроить позже").click()
    page.get_by_text("Бот настроен не до конца.").wait_for()
    assert panel.later and page.url == server + "/"
    page.reload()
    page.get_by_text("Бот настроен не до конца.").wait_for()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_url("**/start")
    assert panel.errors == []


def test_administrator_has_no_wizard(server, page):  # noqa: F811
    panel = Panel(page, server, owner=False).open("/start")
    page.get_by_role("heading", name="Сводка").wait_for()
    assert page.locator("aside").get_by_text("Начало работы").count() == 0
    assert panel.errors == []


def test_wizard_fits_the_phone(server, page):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    panel = Panel(page, server)
    panel.done["about"] = True
    panel.open("/start")
    page.get_by_role("button", name="Опубликовать").wait_for()
    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
    assert panel.errors == []


def test_unpublished_changes_are_visible_and_go_out(server, page):  # noqa: F811
    panel = Panel(page, server)
    panel.funnel["changes"] = 2
    panel.funnel["blocks"][0]["status"] = "changed"
    panel.funnel["blocks"][-1]["status"] = "new"
    panel.open("/funnel")
    page.get_by_text("2 сообщения не опубликованы.").wait_for()
    assert page.locator(".react-flow__node").get_by_text("изменён").count() == 1
    assert page.locator(".react-flow__node").get_by_text("не опубликован").count() == 1

    page.get_by_role("button", name="Опубликовать").click()
    page.get_by_text("не опубликованы").wait_for(state="detached")
    assert panel.sent("/funnel/publish") == [{}]

    # «Отправить себе» сначала сохраняет то, что на экране
    page.locator('.react-flow__node[data-id="m1"]').click()
    page.get_by_role("textbox", name="Текст сообщения").fill("Новый текст")
    page.get_by_role("button", name="Отправить себе").click()
    page.wait_for_timeout(400)
    paths = [path for _, path, _ in panel.writes if path.startswith("/funnel/blocks/m1")]
    assert paths == ["/funnel/blocks/m1", "/funnel/blocks/m1/test"]
    assert panel.errors == []
