"""Токены в панели: пакет в тарифах и баланс в карточке человека."""

from __future__ import annotations

import copy
import json

import pytest

pytest.importorskip("playwright.sync_api")

from tests.test_chains_e2e import PERSON  # noqa: E402
from tests.test_funnel_canvas_e2e import ME, browser, server  # noqa: E402,F401
from tests.test_payments_card_e2e import page  # noqa: E402,F401

PACK = {
    "id": 1, "code": "pack", "title": "Пакет «Старт»", "subtitle": None, "button_title": None,
    "description": None, "price": 490, "price_label": "490 ₽", "is_active": False, "sort_order": 10,
    "grants": [], "tokens": 50, "grants_labels": ["50 токенов"], "paid_count": 0, "buyers_count": 0,
}


class Panel:
    def __init__(self, page, base: str):  # noqa: F811
        self.page, self.base = page, base
        self.products: list[dict] = []
        self.person = copy.deepcopy(PERSON)
        self.writes: list[tuple[str, str, dict]] = []
        self.errors: list[str] = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.route(lambda url: url.startswith(base + "/api/"), self._answer)

    def _answer(self, route):
        request = route.request
        path = request.url.split("/api", 1)[1].split("?")[0]
        if request.method != "GET":
            body = json.loads(request.post_data or "{}")
            self.writes.append((request.method, path, body))
            if path == "/products":
                self.products = [copy.deepcopy(PACK)]
            elif path == "/users/5/tokens":
                tokens = self.person["tokens"]
                tokens["balance"] += body["delta"]
                tokens["history"].insert(0, {
                    "id": len(self.writes), "at": "2026-12-24T10:00:00+00:00", "delta": body["delta"],
                    "title": "Вручную из панели", "note": body["note"] or None,
                })
            return route.fulfill(json={"message": "Готово"})
        answers = {
            "/auth/me": ME, "/users/5": self.person,
            "/products": {"products": self.products, "options": [], "files": [], "problem": None},
        }
        return route.fulfill(json=answers.get(path, {"warnings": []}))


def _fits(page) -> bool:  # noqa: F811
    return not page.evaluate("document.documentElement.scrollWidth > innerWidth")


def test_token_pack_without_channels_and_files(server, page):  # noqa: F811
    panel = Panel(page, server)
    page.goto(server + "/products")
    page.get_by_role("button", name="Новый тариф").click()
    page.get_by_placeholder("Курс по лепке цветов").fill("Пакет «Старт»")
    page.get_by_placeholder("2490").fill("490")
    create = page.get_by_role("button", name="Создать")
    assert create.is_disabled()  # продавать пока нечего
    page.get_by_label("Токены на баланс").fill("50 шт")
    create.click()
    page.get_by_text("50 токенов").wait_for()
    assert panel.writes[0] == ("POST", "/products", {
        "title": "Пакет «Старт»", "button_title": "", "price": "490", "grants": [], "tokens": 50,
    })

    page.get_by_role("button", name="Изменить").click()
    dialog = page.get_by_role("dialog")
    field = dialog.get_by_label("Токены на баланс")
    assert field.input_value() == "50"
    field.fill("")
    assert dialog.get_by_role("button", name="Сохранить").is_disabled()
    field.fill("80")
    dialog.get_by_role("button", name="Сохранить").click()
    dialog.wait_for(state="detached")
    assert panel.writes[-1][2]["tokens"] == 80 and panel.errors == []


def test_give_and_take_tokens_on_a_phone(server, page):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    panel = Panel(page, server)
    page.goto(server + "/users/5")
    give, take = (page.get_by_role("button", name=name) for name in ("Начислить", "Списать"))
    give.wait_for()
    assert give.is_disabled() and take.is_disabled()
    page.get_by_label("Сколько").fill("10")
    assert take.is_disabled()  # на балансе ноль
    page.get_by_label("Заметка для себя").fill("подарок")
    give.click()
    page.get_by_text("Вручную из панели: подарок").wait_for()
    page.get_by_label("Сколько").fill("3")
    take.click()
    page.get_by_text("−3").wait_for()
    assert [body for _, _, body in panel.writes] == [
        {"delta": 10, "note": "подарок"}, {"delta": -3, "note": ""},
    ]
    assert _fits(page) and panel.errors == []
