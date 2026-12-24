"""«Документы» в настоящем браузере. Ответы сервера подменены."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("playwright.sync_api")

from tests.test_funnel_canvas_e2e import ME, browser, server  # noqa: E402,F401
from tests.test_payments_card_e2e import page  # noqa: E402,F401


def test_sample_goes_to_the_field_and_errors_keep_the_text(server, page):  # noqa: F811
    offer = {"kind": "offer", "label": "Оферта", "title": "", "body": "", "version": 0,
             "is_published": False, "updated_at": None, "length": 0, "url": "",
             "sample": "Продавец: [ВПИШИТЕ: ФИО]"}
    writes: list[dict] = []

    def answer(route):
        path = route.request.url.split("/api", 1)[1].split("?")[0]
        if route.request.method == "GET":
            return route.fulfill(json={
                "/auth/me": {**ME, "is_owner": True, "role": "owner"},
                "/documents": {"documents": [offer], "base_url": ""},
            }.get(path, {"warnings": []}))
        body = json.loads(route.request.post_data)
        writes.append(body)
        if "[ВПИШИТЕ" in body["body"]:
            return route.fulfill(status=400, json={"detail": "Впишите свои данные вместо [ВПИШИТЕ: ФИО]."})
        offer.update(body=body["body"], is_published=True, version=1)
        return route.fulfill(json={"message": "Сохранено и опубликовано."})

    page.route(lambda url: url.startswith(server + "/api/"), answer)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(server + "/documents")
    page.get_by_role("button", name="Вставить образец").click()
    text = page.locator("textarea")
    assert text.input_value() == "Продавец: [ВПИШИТЕ: ФИО]"
    publish = page.get_by_role("button", name="Сохранить и опубликовать")
    publish.click()
    page.get_by_text("Впишите свои данные вместо").wait_for()
    assert text.input_value() == "Продавец: [ВПИШИТЕ: ФИО]"
    text.fill("Продавец: Анна")
    publish.click()
    page.get_by_text("опубликован", exact=True).wait_for()
    page.get_by_label("Изменились условия").click()
    publish.click()
    page.wait_for_function("document.querySelector('button[aria-pressed=\"false\"]') !== null")
    assert [item["new_version"] for item in writes] == [False, False, True]
    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
