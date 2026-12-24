"""Приём платежей: подключение, смена системы, оферта, почта, возвраты.

ЮKassa и Prodamus подменены: запросов в сеть и списаний нет.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app import crypto
from app.config import settings
from app.enums import ConsentKind, PaymentStatus
from app.models import BotUser, Entitlement, IntegrationSecret, Payment, Tariff
from app.services import alerts, documents, payments, prodamus_api, runtime, yookassa_api
from tests.test_panel import PANEL, _login
from tests.test_prodamus import _form, _notice

pytestmark = pytest.mark.anyio

URL = "/api/integrations/payments"
SHOP, KEY = "123456", "live_not-a-real-key-000001"
FORM, SIGN = "https://anna.payform.ru", "prodamus-not-a-real-key"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(settings, "secrets_key", crypto.new_key_line())
    monkeypatch.setattr(settings, "secrets_key_file", "")
    monkeypatch.setattr(settings, "admin_public_url", "https://panel.example.ru")
    before = {name: getattr(settings, name) for name in runtime.FIELDS}
    yield
    for name, value in before.items():
        setattr(settings, name, value)
    runtime.problems.clear()
    alerts._last_sent.clear()


@pytest.fixture
def world(monkeypatch):
    """Обе платёжные системы и оповещения владельцу."""
    state = {"shop": {"status": "enabled", "test": False}, "error": None,
             "link": "https://anna.payform.ru/x", "alerts": []}

    async def check_keys(shop_id, secret_key):
        if state["error"]:
            raise state["error"]
        return state["shop"]

    async def post(url, fields):
        return 200, state["link"]

    async def notify(text, **kwargs):
        state["alerts"].append(text)
        return True

    monkeypatch.setattr(yookassa_api, "check_keys", check_keys)
    monkeypatch.setattr(prodamus_api, "_post", post)
    monkeypatch.setattr(alerts, "notify", notify)
    return state


def _yoo(**extra):
    return {"provider": "yookassa", "shop_id": SHOP, "secret": KEY, "receipts": "seller", **extra}


def _pro(**extra):
    return {"provider": "prodamus", "form_url": FORM, "secret": SIGN, **extra}


async def _post(client, body, path=""):
    return await client.post(URL + path, json=body, headers=PANEL)


async def _get(client):
    return (await client.get(URL, headers=PANEL)).json()


async def _publish_offer(session):
    await documents.save(session, ConsentKind.offer, title="", body="Условия.", publish=True, new_version=False)
    await session.commit()


async def _paid_order(session, number=1, *, status=PaymentStatus.pending, provider="prodamus"):
    if await session.get(BotUser, 4001) is None:
        session.add(BotUser(id=4001, first_name="Анна"))
        session.add(Tariff(code="kurs", title="Курс", price=Decimal("990"), grants=["file:1"], is_active=True))
        await session.flush()
    tariff = await session.scalar(select(Tariff))
    payment = Payment(user_id=4001, idempotence_key=f"k{number}", amount=Decimal("990"), status=status,
                      tariff_id=tariff.id, tariff_code="kurs", tariff_title="Курс", provider=provider,
                      receipt_by="provider")
    session.add(payment)
    await session.commit()
    return payment.id


# ---------------------------------------------------------------------------
#  Подключение
# ---------------------------------------------------------------------------


async def test_nothing_is_chosen_and_nothing_nags(client, session, world):
    await _login(client, session)
    data = await _get(client)
    assert (data["state"], data["provider"]) == ("off", "")
    warnings = (await client.get("/api/overview/warnings", headers=PANEL)).json()["warnings"]
    assert not any("латёж" in item["text"] or "ферт" in item["text"] for item in warnings)


async def test_yookassa_is_checked_then_saved_encrypted(client, session, world):
    await _login(client, session)
    answer = await _post(client, _yoo())
    assert answer.status_code == 200, answer.text
    stored = await session.scalar(
        select(IntegrationSecret.value).where(IntegrationSecret.name == "yookassa_secret_key")
    )
    assert KEY not in stored
    data = await _get(client)
    # Ключи верные, но без оферты продавать нельзя
    assert data["state"] == "setup" and "оферт" in data["detail"]
    assert KEY not in str(data) and data["saved"]["yookassa"]["secret_mask"].startswith("••••")
    assert data["notify_urls"]["yookassa"].startswith("https://panel.example.ru/payments/yookassa")

    await _publish_offer(session)
    assert (await _get(client))["state"] == "ok"


@pytest.mark.parametrize(("error", "words"), [
    (yookassa_api.YooKassaError("нет", status=401), "не приняла ключи"),
    (yookassa_api.YooKassaError("сеть", retriable=True), "не ответила"),
])
async def test_failed_check_keeps_the_working_system(client, session, world, error, words):
    await _login(client, session)
    await _post(client, _pro())
    world["error"] = error
    answer = await _post(client, _yoo(confirm=True))
    assert answer.status_code == 400
    assert words in answer.json()["detail"] and "не изменились" in answer.json()["detail"]
    data = await _get(client)
    assert data["provider"] == "prodamus" and data["saved"]["yookassa"]["shop_id"] == ""


@pytest.mark.parametrize("body", [
    _yoo(shop_id="мой магазин"), _yoo(secret="коротко"), _yoo(receipts=""), _yoo(vat_code=4),
    _yoo(secret=""), _pro(form_url="payform"), _pro(form_url="http://a.payform.ru"),
    _pro(secret=""), {"provider": "paypal"},
])
async def test_bad_input_is_refused(client, session, world, body):
    await _login(client, session)
    assert (await _post(client, body)).status_code == 400
    assert (await _get(client))["state"] == "off"


async def test_switch_asks_first_and_old_orders_still_work(client, session, world):
    await _login(client, session)
    await _publish_offer(session)
    await _post(client, _pro())
    order = await _paid_order(session)

    asked = (await _post(client, _yoo())).json()
    assert asked["needs_confirm"] and "Неоплаченных счетов там сейчас: 1" in asked["warnings"][0]
    assert (await _get(client))["provider"] == "prodamus"

    await _post(client, _yoo(confirm=True))
    assert (await _get(client))["provider"] == "yookassa" and settings.uses_yookassa

    # Запоздалая оплата по счёту прежней системы
    late = await client.post(
        "/payments/prodamus", content=_form(_notice(order)),
        headers={"content-type": "application/x-www-form-urlencoded",
                 "sign": prodamus_api.sign(_notice(order), SIGN)},
    )
    assert late.text == "success"
    session.expire_all()
    assert (await session.get(Payment, order)).status is PaymentStatus.succeeded

    # Вернуться можно, не вводя ключ заново
    back = await _post(client, _pro(secret="", confirm=True))
    assert back.status_code == 200 and (await _get(client))["provider"] == "prodamus"


async def test_other_account_needs_its_own_key(client, session, world):
    await _login(client, session)
    await _post(client, _yoo())
    assert (await _post(client, _yoo(shop_id="999999", secret=""))).status_code == 400


async def test_receipt_choice_must_match_the_shop(client, session, world):
    await _login(client, session)
    world["shop"] = {"status": "enabled", "test": True, "fiscalization": {"enabled": False}}
    asked = (await _post(client, _yoo(receipts="provider"))).json()
    assert asked["needs_confirm"] and "чеки не подключены" in asked["warnings"][0]
    assert (await _post(client, _yoo())).json()["message"]
    assert (await _get(client))["test"] is True


async def test_prodamus_without_link_is_a_warning(client, session, world):
    await _login(client, session)
    world["link"] = "<html>ошибка</html>"
    assert (await _post(client, _pro())).json()["needs_confirm"]
    assert (await _get(client))["state"] == "off"


async def test_off_stops_new_orders_only(client, session, world):
    await _login(client, session)
    await _publish_offer(session)
    await _post(client, _pro())
    order = await _paid_order(session)
    assert (await _post(client, {}, "/off")).status_code == 200
    assert (await _get(client))["state"] == "off"
    user = await session.get(BotUser, 4001)
    with pytest.raises(payments.PaymentError):
        await payments.create(session, user, await session.scalar(select(Tariff)))
    data = _notice(order)
    await client.post("/payments/prodamus", content=_form(data), headers={
        "content-type": "application/x-www-form-urlencoded", "sign": prodamus_api.sign(data, SIGN)})
    session.expire_all()
    assert (await session.get(Payment, order)).granted_at is not None


async def test_only_owner_sees_the_keys_page(client, session, world):
    from app.admin_auth.models import AdminRole

    await _login(client, session, role=AdminRole.admin)
    assert (await client.get(URL, headers=PANEL)).status_code == 403


# ---------------------------------------------------------------------------
#  Проверка ключа Prodamus уведомлением
# ---------------------------------------------------------------------------


async def _notify(client, order, secret=SIGN, multipart=False):
    data = _notice(order)
    headers = {"sign": prodamus_api.sign(data, secret)}
    if multipart:
        fields = {k: (None, v) for k, v in data.items() if k != "products"}
        for key, value in data["products"][0].items():
            fields[f"products[0][{key}]"] = (None, value)
        return await client.post("/payments/prodamus", files=fields, headers=headers)
    headers["content-type"] = "application/x-www-form-urlencoded"
    return await client.post("/payments/prodamus", content=_form(data), headers=headers)


@pytest.mark.parametrize("multipart", [False, True])
async def test_first_signed_notice_confirms_the_key(client, session, world, multipart):
    await _login(client, session)
    await _publish_offer(session)
    await _post(client, _pro())
    data = await _get(client)
    assert data["state"] == "setup" and "проверочную оплату" in data["detail"]

    order = await _paid_order(session)
    assert (await _notify(client, order, multipart=multipart)).text == "success"
    assert (await _get(client))["state"] == "ok"


async def test_wrong_key_is_not_silent(client, session, world):
    await _login(client, session)
    await _publish_offer(session)
    await _post(client, _pro())
    order = await _paid_order(session)
    assert (await _notify(client, order, "another-secret-key")).status_code == 400
    session.expire_all()
    assert (await session.get(Payment, order)).granted_at is None
    data = await _get(client)
    assert data["state"] == "error" and "подпись не сошлась" in data["detail"]
    assert len(world["alerts"]) == 1

    # Чужой заказ владельца не тревожит
    await _notify(client, 999999, "another-secret-key")
    assert len(world["alerts"]) == 1

    # Новый ключ снимает ошибку, Prodamus повторит уведомление
    await _post(client, _pro(secret="another-secret-key"))
    assert (await _get(client))["state"] == "setup"
    assert (await _notify(client, order, "another-secret-key")).text == "success"
    assert (await _get(client))["state"] == "ok"


# ---------------------------------------------------------------------------
#  Оферта, чеки, возвраты
# ---------------------------------------------------------------------------


async def test_manual_receipts_do_not_nag_others(client, session, world):
    await _login(client, session)
    order = await _paid_order(session, status=PaymentStatus.succeeded, provider="yookassa")
    page = (await client.get("/api/payments", headers=PANEL)).json()
    assert page["no_receipt"] == 0
    payment = await session.get(Payment, order)
    payment.receipt_by = "manual"
    await session.commit()
    page = (await client.get("/api/payments?status=no_receipt", headers=PANEL)).json()
    assert page["no_receipt"] == 1 and page["payments"][0]["id"] == order


async def test_prodamus_refund_is_marked_and_closes_access(client, session, world):
    await _login(client, session)
    await _publish_offer(session)
    await _post(client, _pro())
    order = await _paid_order(session)
    path = f"/api/payments/{order}/refunded"
    assert (await client.post(path, headers=PANEL)).status_code == 400  # ещё не оплачен
    await _notify(client, order)
    row = (await client.get("/api/payments", headers=PANEL)).json()["payments"][0]
    assert row["can_mark_refund"]

    assert (await client.post(path, headers=PANEL)).status_code == 200
    session.expire_all()
    payment = await session.get(Payment, order)
    assert payment.status is PaymentStatus.refunded and payment.refunded_amount == Decimal("990.00")
    right = (await session.scalars(select(Entitlement))).one()
    assert right.revoked_at is not None
    # Второй раз отметить нечего, повторное уведомление доступ не вернёт
    assert (await client.post(path, headers=PANEL)).status_code == 400
    await _notify(client, order)
    session.expire_all()
    assert (await session.get(Payment, order)).status is PaymentStatus.refunded


async def test_test_shop_is_visible(client, session, world):
    await _login(client, session)
    await _publish_offer(session)
    world["shop"] = {"status": "enabled", "test": True}
    await _post(client, _yoo())
    await _paid_order(session)
    warnings = (await client.get("/api/overview/warnings", headers=PANEL)).json()["warnings"]
    assert any("тестовый магазин" in item["text"] for item in warnings)
