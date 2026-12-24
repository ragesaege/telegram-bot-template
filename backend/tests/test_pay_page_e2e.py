"""Страница оплаты в настоящем браузере. Ответы сервера подменены."""

from __future__ import annotations

import copy
import json

import pytest

pytest.importorskip("playwright.sync_api")

from tests.test_funnel_canvas_e2e import browser, server  # noqa: E402,F401
from tests.test_payments_card_e2e import page  # noqa: E402,F401

BOT = "https://t.me/my_bot"
PAGE = {
    "project_name": "Школа Анны", "bot_link": BOT, "account": "Мария", "tariff_id": 2,
    "owned": False, "asks_email": True, "email": "", "problem": "",
    "tariffs": [
        {"id": 1, "title": "Мини", "subtitle": "", "price": "990 ₽"},
        {"id": 2, "title": "Полный доступ", "subtitle": "Канал и методичка", "price": "2 490 ₽"},
    ],
    "offer": "https://panel.example.ru/offer?v=1", "privacy": "https://panel.example.ru/privacy?v=1",
}


class PayServer:
    def __init__(self, page, base: str, **extra):  # noqa: F811
        self.page, self.base = page, base
        self.data = {**copy.deepcopy(PAGE), **extra}
        self.order = {"status": "pending", "granted": False, "title": "Полный доступ", "bot_link": BOT}
        self.refuse: tuple[int, dict] | None = None
        self.writes: list[tuple[str, dict]] = []
        self.errors: list[str] = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.route(lambda url: url.startswith(base + "/api/"), self._answer)
        page.route("https://bank.test/**", lambda r: r.fulfill(body="банк", content_type="text/html"))

    def _answer(self, route):
        request = route.request
        path = request.url.split("/api/pay", 1)[1]
        if request.method == "POST":
            self.writes.append((path, json.loads(request.post_data)))
        if self.refuse:
            status, detail = self.refuse
            return route.fulfill(status=status, json={"detail": detail})
        if path == "/checkout":
            return route.fulfill(json={"payment_id": 7, "url": "https://bank.test/pay"})
        return route.fulfill(json=self.order if path.startswith("/orders/") else self.data)

    def open(self, path: str = "/pay#code-1"):
        self.page.goto(self.base + path)
        return self


def test_from_button_to_bank(server, page):  # noqa: F811
    site = PayServer(page, server).open()
    page.get_by_text("Полный доступ").wait_for()
    assert "#" not in page.url  # личный код из адреса убран
    assert site.writes == [("/open", {"code": "code-1"})]
    assert page.get_by_text("Мини").count() == 0
    page.get_by_text("Мария").wait_for()

    pay = page.get_by_role("button", name="Оплатить 2 490 ₽")
    pay.click()
    page.get_by_text("Введите почту для чека").wait_for()
    page.get_by_label("Почта для чека").fill("maria@mail.ru")
    pay.click()
    page.get_by_text("Отметьте оба пункта").wait_for()
    boxes = page.get_by_role("checkbox")
    boxes.nth(0).click()
    pay.click()
    page.get_by_text("Примите условия публичной оферты").wait_for()
    page.get_by_text("Принимаю условия").click()  # отмечает и нажатие на текст
    assert len(site.writes) == 1

    page.get_by_role("button", name="Изменить тариф").click()
    page.get_by_role("radio", name="Мини").click()
    page.get_by_role("button", name="Оплатить 990 ₽").click()
    page.wait_for_url("https://bank.test/pay")
    assert site.writes[1] == ("/checkout", {
        "tariff_id": 1, "email": "maria@mail.ru", "offer_accepted": True, "privacy_accepted": True,
        "offer": PAGE["offer"], "privacy": PAGE["privacy"],
    })
    assert site.errors == []


def test_refusal_is_shown_and_can_be_repeated(server, page):  # noqa: F811
    site = PayServer(page, server, asks_email=False, privacy="").open()
    page.get_by_role("checkbox").click()
    assert page.get_by_label("Почта для чека").count() == 0
    site.refuse = (409, {"message": "Документы изменились. Обновите страницу."})
    page.get_by_role("button", name="Оплатить").click()
    page.get_by_text("Документы изменились").wait_for()
    site.refuse = None
    page.get_by_role("button", name="Оплатить").click()
    page.wait_for_url("https://bank.test/pay")


def test_waiting_turns_into_done(server, page):  # noqa: F811
    site = PayServer(page, server).open("/pay/7")
    page.get_by_text("Ждём подтверждение оплаты").wait_for()
    site.order.update(granted=True, status="succeeded")
    page.get_by_text("Готово, оплата прошла").wait_for()
    assert page.get_by_role("link", name="Вернуться в Telegram").get_attribute("href") == BOT


def test_returned_to_another_browser(server, page):  # noqa: F811
    site = PayServer(page, server)
    site.refuse = (401, {"message": "Ссылка устарела.", "bot_link": BOT})
    site.open("/pay/7")
    page.get_by_text("Если вы оплатили, доступ откроется сам").wait_for()
    site.open("/pay#old")
    page.get_by_role("heading", name="Ссылка устарела").wait_for()
    assert page.get_by_role("link", name="Вернуться в Telegram").get_attribute("href") == BOT


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_fits_the_screen(server, page, width):  # noqa: F811
    page.set_viewport_size({"width": width, "height": 700})
    PayServer(page, server, tariff_id=None, account="Очень" * 20).open()
    page.get_by_role("radio", name="Мини").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
