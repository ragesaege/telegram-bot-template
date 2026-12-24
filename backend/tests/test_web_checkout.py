"""Страница оплаты: личная ссылка из бота, согласия, почта, счёт, ожидание."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.admin_auth import ratelimit
from app.config import settings
from app.enums import ConsentKind, PaymentStatus
from app.models import BotUser, Consent, Entitlement, Payment
from app.services import documents, pay_links, prodamus_api, yookassa_api
from tests.test_bot_flow import (  # noqa: F401 — фикстуры бота
    MASTER,
    _tariff,
    bot,
    dispatcher,
    paid_yookassa,
    pressed,
)
from tests.test_panel import PANEL

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _fresh_limits():
    ratelimit._hits.clear()


async def _person(session, user_id: int = MASTER, **extra) -> BotUser:
    user = BotUser(id=user_id, first_name="Анна", **extra)
    session.add(user)
    await session.commit()
    return user


async def _open(client, tariff, user_id: int = MASTER, code: str | None = None):
    code = code or pay_links.code_for(user_id, tariff.id)
    response = await client.post("/api/pay/open", json={"code": code}, headers=PANEL)
    # Настоящая cookie только для https, а тестовый клиент ходит по http
    client.cookies.clear()
    client.cookies.set("pay_link", code)
    return response


async def _pay(client, page: dict, tariff, **extra):
    body = {
        "tariff_id": tariff.id, "offer": page["offer"], "privacy": page["privacy"],
        "offer_accepted": True, "privacy_accepted": True, **extra,
    }
    return await client.post("/api/pay/checkout", json=body, headers=PANEL)


async def _payments(session) -> list[Payment]:
    rows = await session.scalars(select(Payment).execution_options(populate_existing=True))
    return list(rows.all())


async def test_card_button_opens_personal_page(session, client, dispatcher, bot, paid_yookassa):  # noqa: F811
    tariff = await _tariff(session, subtitle="Всё сразу")
    await dispatcher.feed_update(bot, pressed("buy:full"))
    url = bot.last_buttons[0]
    assert url.startswith("https://panel.example.ru/pay#")
    assert await _payments(session) == []  # счёт создаст страница, а не карточка

    response = await _open(client, tariff, code=url.split("#")[1])
    page = response.json()
    assert page["account"] == "Мастер" and page["tariff_id"] == tariff.id
    assert page["tariffs"][0]["subtitle"] == "Всё сразу" and "₽" in page["tariffs"][0]["price"]
    assert page["asks_email"] is False and page["problem"] == "" and page["owned"] is False
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "Path=/api/pay" in cookie
    # Обновили страницу: кода в адресе уже нет, работает cookie
    assert (await client.get("/api/pay", headers=PANEL)).json() == page


@pytest.mark.parametrize("spoil", ["", "abc", "1.2.3", "{0}x", "swap", "old"])
async def test_forged_or_old_link_is_refused(session, client, offer, monkeypatch, spoil):
    tariff = await _tariff(session)
    await _person(session)
    await _person(session, 555)
    code = pay_links.code_for(MASTER, tariff.id)
    if spoil == "swap":
        code = code.replace(str(MASTER), "555", 1)
    elif spoil == "old":
        monkeypatch.setattr(pay_links, "LIFETIME", -1)
        code = pay_links.code_for(MASTER, tariff.id)
    else:
        code = spoil.format(code)
    response = await client.post("/api/pay/open", json={"code": code}, headers=PANEL)
    assert response.status_code == 401
    assert "устарела" in response.json()["detail"]["message"]
    client.cookies.set("pay_link", code or "0")
    assert (await client.get("/api/pay", headers=PANEL)).status_code == 401


async def test_page_is_not_a_way_into_the_panel(session, client, offer):
    tariff = await _tariff(session)
    await _person(session)
    await _open(client, tariff)
    assert (await client.get("/api/users", headers=PANEL)).status_code == 401
    # Чужой сайт не может заставить браузер человека создать счёт
    assert (await client.post("/api/pay/checkout", json={"tariff_id": tariff.id})).status_code == 403


async def test_payment_with_both_consents(session, client, paid_yookassa):  # noqa: F811
    await documents.save(session, ConsentKind.privacy, title="Политика", body="Текст.",
                         publish=True, new_version=False)
    tariff = await _tariff(session)
    await _person(session)
    page = (await _open(client, tariff)).json()

    for missing in ("offer_accepted", "privacy_accepted"):
        assert (await _pay(client, page, tariff, **{missing: False})).status_code == 400
    assert (await _pay(client, page, tariff, offer="https://old")).status_code == 409
    assert await _payments(session) == [] and paid_yookassa["calls"] == []

    answer = (await _pay(client, page, tariff)).json()
    assert answer["url"] == "https://yoomoney.test/pay/1"
    assert paid_yookassa["return_url"] == f"https://panel.example.ru/pay/{answer['payment_id']}"
    assert "receipt" not in paid_yookassa or paid_yookassa["receipt"] is None
    given = (await session.scalars(select(Consent))).all()
    assert {(c.kind, c.context) for c in given} == {
        (ConsentKind.offer, f"payment:{answer['payment_id']}"),
        (ConsentKind.privacy, f"payment:{answer['payment_id']}"),
    }

    # «Назад» и «Оплатить» ещё раз: тот же счёт, второй не заводим
    again = (await _pay(client, page, tariff)).json()
    assert again == answer and len(paid_yookassa["calls"]) == 1


async def test_stale_invoice_is_not_reused(session, client, paid_yookassa):  # noqa: F811
    from datetime import timedelta

    tariff = await _tariff(session)
    await _person(session)
    page = (await _open(client, tariff)).json()
    await _pay(client, page, tariff)
    payment = (await _payments(session))[0]
    payment.created_at -= timedelta(minutes=6)
    await session.commit()
    await _pay(client, page, tariff)
    assert len(await _payments(session)) == 2


async def test_email_only_when_provider_makes_receipts(session, client, paid_yookassa, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "yookassa_receipts", "provider")
    tariff = await _tariff(session)
    await _person(session)
    page = (await _open(client, tariff)).json()
    assert page["asks_email"] is True and page["email"] == ""
    assert (await _pay(client, page, tariff)).status_code == 400
    assert (await _pay(client, page, tariff, email="не почта")).status_code == 400
    assert (await _pay(client, page, tariff, email="Anna@Mail.ru")).status_code == 200
    assert paid_yookassa["receipt"]["customer"]["email"] == "anna@mail.ru"

    # Целиком почту не показываем: ссылку могли переслать
    page = (await _open(client, tariff)).json()
    assert page["email"] == "an•••@mail.ru"
    # Другая почта — новый счёт: в прежнем чек уже на старый адрес
    assert (await _pay(client, page, tariff, email="olga@mail.ru")).status_code == 200
    assert len(paid_yookassa["calls"]) == 2
    assert paid_yookassa["receipt"]["customer"]["email"] == "olga@mail.ru"


async def test_owned_and_disabled_are_not_sold(session, client, paid_yookassa):  # noqa: F811
    tariff = await _tariff(session)
    other = await _tariff(session, code="extra", title="Дополнение", grants=["file:2"])
    await _person(session)
    session.add(Entitlement(user_id=MASTER, feature="file:1"))
    await session.commit()
    page = (await _open(client, tariff)).json()
    assert page["owned"] is True and [p["id"] for p in page["tariffs"]] == [other.id]
    assert (await _pay(client, page, tariff)).status_code == 409
    other.is_active = False
    await session.commit()
    assert (await _pay(client, page, other)).status_code == 409
    assert await _payments(session) == []


async def test_no_offer_no_sale(session, client, monkeypatch):
    monkeypatch.setattr(settings, "admin_public_url", "https://panel.example.ru")
    monkeypatch.setattr(settings, "payment_provider", "yookassa")
    monkeypatch.setattr(settings, "yookassa_shop_id", "1")
    monkeypatch.setattr(settings, "yookassa_secret_key", "test_x")
    tariff = await _tariff(session)
    await _person(session)
    page = (await _open(client, tariff)).json()
    assert "настраивается" in page["problem"]
    assert (await _pay(client, page, tariff)).status_code == 502
    assert await _payments(session) == []


async def test_provider_failure_leaves_nothing(session, client, paid_yookassa, monkeypatch):  # noqa: F811
    async def failing(**kwargs):
        raise yookassa_api.YooKassaError("нет связи")

    monkeypatch.setattr(yookassa_api, "create_payment", failing)
    tariff = await _tariff(session)
    await _person(session)
    page = (await _open(client, tariff)).json()
    response = await _pay(client, page, tariff)
    assert response.status_code == 502 and "ещё раз" in response.json()["detail"]["message"]
    assert await _payments(session) == []


async def test_waiting_page_confirms_itself(session, client, paid_yookassa, monkeypatch):  # noqa: F811
    tariff = await _tariff(session)
    await _person(session)
    await _person(session, 555)
    page = (await _open(client, tariff)).json()
    number = (await _pay(client, page, tariff)).json()["payment_id"]
    asked = []

    async def fake_get(payment_id):
        asked.append(payment_id)
        paid = len(asked) > 1
        return {"id": payment_id, "status": "succeeded" if paid else "pending",
                "amount": {"value": "2490.00", "currency": "RUB"}}

    monkeypatch.setattr(yookassa_api, "get_payment", fake_get)
    where = f"/api/pay/orders/{number}"
    for _ in range(3):  # частые опросы не доходят до ЮKassa
        state = (await client.get(where, headers=PANEL)).json()
        assert state["granted"] is False and state["status"] == "pending"
    assert len(asked) == 1
    ratelimit._hits.clear()
    state = (await client.get(where, headers=PANEL)).json()
    assert state["granted"] is True and state["title"] == "Полный доступ"
    assert (await _payments(session))[0].status is PaymentStatus.succeeded

    # Чужой заказ по номеру не посмотреть
    await _open(client, tariff, user_id=555)
    assert (await client.get(where, headers=PANEL)).status_code == 404
    client.cookies.clear()
    assert (await client.get(where, headers=PANEL)).status_code == 401


async def test_prodamus_goes_the_same_way(session, client, offer, monkeypatch):
    sent = {}

    async def fake_post(url, fields):
        sent.update(fields)
        return 200, "https://demo.payform.ru/pay/abc"

    monkeypatch.setattr(prodamus_api, "_post", fake_post)
    monkeypatch.setattr(settings, "payment_provider", "prodamus")
    monkeypatch.setattr(settings, "prodamus_form_url", "https://demo.payform.ru")
    monkeypatch.setattr(settings, "prodamus_secret_key", "x")
    tariff = await _tariff(session, price=Decimal("990"))
    await _person(session)
    page = (await _open(client, tariff)).json()
    assert page["asks_email"] is False
    answer = (await _pay(client, page, tariff)).json()
    assert answer["url"] == "https://demo.payform.ru/pay/abc"
    assert f"https://panel.example.ru/pay/{answer['payment_id']}" in sent.values()


async def test_too_many_attempts(session, client, paid_yookassa):  # noqa: F811
    tariff = await _tariff(session)
    await _person(session)
    page = (await _open(client, tariff)).json()
    codes = [(await _pay(client, page, tariff, offer_accepted=False)).status_code for _ in range(11)]
    assert codes[-1] == 429 and set(codes[:-1]) == {400}
