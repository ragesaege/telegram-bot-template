"""«Приём платежей» и возвраты в настоящем браузере. Ответы сервера подменены."""

from __future__ import annotations

import copy
import json

import pytest

pytest.importorskip("playwright.sync_api")

from tests.test_funnel_canvas_e2e import ME, browser, server  # noqa: E402,F401

CONNECTIONS = {
    "bot": {"connected": True, "running": True, "name": "Бот", "username": "my_bot",
            "link": "https://t.me/my_bot", "token_mask": "••••eal1", "ok": True, "detail": "",
            "checked_at": None, "problem": ""},
    "login": {"ready": True, "secret_mask": "••••abcd", "allowed_urls": []},
    "relay": {"url": ""},
}
SETUP = {
    "provider": "", "title": "", "state": "off", "detail": "", "test": False,
    "checked_at": None, "notice_at": None, "problem": None,
    "notify_urls": {"yookassa": "https://panel.example.ru/payments/yookassa/abc",
                    "prodamus": "https://panel.example.ru/payments/prodamus"},
    "saved": {"yookassa": {"shop_id": "", "secret_mask": "", "receipts": "", "vat_code": 1},
              "prodamus": {"form_url": "", "secret_mask": ""}},
}
def _scenario(key: str, title: str, price: float, **extra) -> dict:
    return {
        "key": key, "title": title, "about": "Что получает подписчик.", "result": "image",
        "price_usd": price, "options": [], "enabled": False, "tokens": 1, "free": 0,
        "prompt": "Исходное задание", "default_prompt": "Исходное задание",
        "has_button": False, "test": None, **extra,
    }


AI = {
    "state": "off", "detail": "", "connected": False, "key_mask": "", "proxy": "",
    "user_limit": 10, "total_limit": 50, "checked_at": None,
    "today": {"count": 0, "cost": 0}, "month": {"count": 0, "cost": 0},
    "scenarios": [
        _scenario("animate", "Оживление фото", 0.2, tokens=3, result="video"),
        _scenario("photoshoot", "Нейрофотосессия", 0.08, options=["Деловой портрет", "Аватарка"]),
        _scenario("room", "Дизайн комнаты", 0.08),
        _scenario("nutrition", "Нутрициолог", 0.01, free=2, result="text"),
    ],
    "broken": [], "nothing_to_buy": False,
}
ORDER = {
    "id": 12, "user_id": 5, "user_name": "Анна", "created_at": "2026-12-20T10:00:00+00:00",
    "granted_at": "2026-12-20T10:01:00+00:00", "tariff_title": "Курс", "tariff_code": "kurs",
    "amount": 990, "status": "succeeded", "status_label": "Оплачен", "can_recheck": False,
    "hold_reason": None, "refunded_amount": 0, "receipt_sent_at": None, "receipt_by": "provider",
    "provider_title": "Prodamus", "can_mark_refund": True, "is_test": False,
}


class Panel:
    def __init__(self, page, base: str):
        self.page, self.base = page, base
        self.setup = copy.deepcopy(SETUP)
        self.orders = [copy.deepcopy(ORDER)]
        self.warnings: list[str] = []
        self.writes: list[tuple[str, dict]] = []
        self.errors: list[str] = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.route(lambda url: url.startswith(base + "/api/"), self._answer)

    def connected(self, provider: str, **extra):
        self.setup.update(provider=provider, state="ok",
                          title={"yookassa": "ЮKassa", "prodamus": "Prodamus"}[provider])
        self.setup["saved"]["yookassa"].update(shop_id="123456", secret_mask="••••0001", receipts="seller")
        self.setup["saved"]["prodamus"].update(form_url="https://anna.payform.ru", secret_mask="••••-key")
        self.setup.update(extra)
        return self

    def _answer(self, route):
        request = route.request
        path = request.url.split("/api", 1)[1].split("?")[0]
        if request.method != "GET":
            body = json.loads(request.post_data or "{}")
            self.writes.append((path, body))
            if path == "/integrations/payments":
                if self.warnings and not body["confirm"]:
                    return route.fulfill(json={"needs_confirm": True, "warnings": self.warnings})
                self.connected(body["provider"])
            if path == "/integrations/payments/off":
                self.setup.update(provider="", title="", state="off")
            return route.fulfill(json={"message": "Готово"})
        answers = {
            "/auth/me": {**ME, "is_owner": True, "role": "owner"},
            "/integrations": CONNECTIONS,
            "/integrations/payments": self.setup,
            "/integrations/ai": AI,
            "/payments": {"payments": self.orders, "statuses": [], "counts_all": 1, "no_receipt": 0,
                          "page": 1, "pages": 1, "total": 1, "problem": None},
        }
        return route.fulfill(json=answers.get(path, {"warnings": []}))

    def open(self, path: str = "/connections"):
        self.page.goto(self.base + path)
        return self

    def sent(self, path: str) -> list[dict]:
        return [body for where, body in self.writes if where == path]


@pytest.fixture
def page(browser):  # noqa: F811
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.set_default_timeout(10_000)
    page.set_default_navigation_timeout(40_000)  # панель впервые собирается на ходу
    yield page
    page.close()


def test_one_question_then_only_chosen_fields(server, page):  # noqa: F811
    panel = Panel(page, server).open("/connections?setup=payments")
    page.get_by_text("Как будем принимать оплату?").wait_for()
    proceed = page.get_by_role("button", name="Продолжить")
    assert proceed.is_disabled()  # за ученика никто не выбрал
    page.get_by_role("radio", name="ЮKassa").click()
    proceed.click()

    page.get_by_label("shopId").fill("123456")
    page.get_by_label("Секретный ключ").fill("test_not-a-real-key")
    assert page.get_by_label("Адрес платёжной страницы").count() == 0
    save = page.get_by_role("button", name="Проверить и сохранить")
    assert save.is_disabled()  # не сказано, кто формирует чеки
    page.get_by_role("radio", name="чеки отправляет ЮKassa").click()
    page.get_by_text("Без НДС").wait_for()
    save.click()
    page.get_by_text("Магазин 123456").wait_for()
    assert panel.sent("/integrations/payments") == [
        {"provider": "yookassa", "secret": "test_not-a-real-key", "confirm": False,
         "shop_id": "123456", "receipts": "provider", "vat_code": 1}
    ]
    page.get_by_text("https://panel.example.ru/payments/yookassa/abc").wait_for()
    assert "setup" not in page.url and panel.errors == []


def test_without_payments_is_a_choice_too(server, page):  # noqa: F811
    panel = Panel(page, server).open("/connections?setup=payments")
    page.get_by_role("radio", name="Пока без оплаты").click()
    page.get_by_role("button", name="Продолжить").click()
    page.get_by_role("button", name="Подключить").first.wait_for()
    assert panel.writes == []


def test_switch_keeps_input_until_confirmed(server, page):  # noqa: F811
    panel = Panel(page, server).connected("yookassa")
    panel.warnings = ["Новые заказы пойдут через Prodamus."]
    panel.open()
    page.get_by_role("button", name="Сменить систему").click()
    page.get_by_role("radio", name="Prodamus").click()
    page.get_by_role("button", name="Продолжить").click()
    # Ключ сохранён раньше, вводить его снова не нужно
    page.get_by_text("Сохранён ••••-key").wait_for()
    page.get_by_role("button", name="Проверить и сохранить").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_text("Новые заказы пойдут через Prodamus.").wait_for()
    dialog.get_by_role("button", name="Вернуться").click()
    assert page.get_by_label("Адрес платёжной страницы").input_value() == "https://anna.payform.ru"
    page.get_by_role("button", name="Проверить и сохранить").click()
    page.get_by_role("button", name="Всё равно сохранить").click()
    page.get_by_text("anna.payform.ru").first.wait_for()
    assert [body["confirm"] for body in panel.sent("/integrations/payments")] == [False, False, True]


def test_turning_off(server, page):  # noqa: F811
    panel = Panel(page, server).connected("prodamus").open()
    page.get_by_role("button", name="Сменить систему").click()
    page.get_by_role("radio", name="Пока без оплаты").click()
    page.get_by_role("button", name="Продолжить").click()
    page.get_by_role("button", name="Подключить").first.wait_for()
    assert panel.sent("/integrations/payments/off") == [{}]


def test_refund_mark_in_orders(server, page):  # noqa: F811
    panel = Panel(page, server).open("/payments")
    page.get_by_text("формирует Prodamus").wait_for()
    page.get_by_role("button", name="Отметить возврат").click()
    page.wait_for_timeout(300)
    assert panel.sent("/payments/12/refunded") == [{}] and panel.errors == []


@pytest.mark.parametrize("provider", ["yookassa", "prodamus"])
def test_fits_a_phone(server, page, provider):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    panel = Panel(page, server).connected(provider).open()
    page.get_by_text("Уведомлений об оплате ещё не было").wait_for()
    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
    page.get_by_role("button", name="Настроить").click()
    page.get_by_role("button", name="Проверить и сохранить").wait_for()
    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
    assert panel.errors == []
