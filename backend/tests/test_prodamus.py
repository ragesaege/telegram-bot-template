"""Приём оплаты через Продамус: подпись, уведомление, ссылка, чеки."""

from __future__ import annotations

import hashlib
import hmac
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from sqlalchemy import select

from app import crypto
from app.config import settings
from app.enums import PaymentStatus
from app.models import BotUser, Entitlement, Payment, Tariff
from app.services import alerts, payments, prodamus_api
from tests.test_panel import PANEL, _login

SECRET = "test-secret"


@pytest.fixture
def prodamus(monkeypatch):
    monkeypatch.setattr(settings, "payment_provider", "prodamus")
    monkeypatch.setattr(settings, "prodamus_secret_key", SECRET)
    monkeypatch.setattr(settings, "prodamus_form_url", "https://demo.payform.ru")
    monkeypatch.setattr(settings, "admin_public_url", "https://panel.example.ru")


async def _order(session, *, status=PaymentStatus.pending):
    tariff = Tariff(code="calc", title="Методичка", price=Decimal("990"), grants=["file:1"], is_active=True)
    session.add(tariff)
    session.add(BotUser(id=4001, first_name="Анна"))
    await session.flush()
    payment = Payment(
        user_id=4001, idempotence_key="p1", amount=Decimal("990"), status=status,
        tariff_id=tariff.id, tariff_code="calc", tariff_title=tariff.title, provider="prodamus",
        receipt_by="provider",
    )
    session.add(payment)
    await session.commit()
    # Только номер: запись протухает после expire_all, а читать её лениво нельзя
    return SimpleNamespace(id=payment.id)


def _notice(payment_id, status="success", amount="990.00"):
    return {
        "order_id": "uuid-1",
        "order_num": str(payment_id),
        "_param_payment": str(payment_id),
        "_param_sign": crypto.sign("prodamus", str(payment_id)),
        "sum": amount,
        "payment_status": status,
        "products": [{"name": "Методичка", "price": amount, "quantity": "1"}],
    }


def _form(data):
    fields = {k: v for k, v in data.items() if k != "products"}
    for index, item in enumerate(data.get("products", [])):
        for key, value in item.items():
            fields[f"products[{index}][{key}]"] = value
    return urlencode(fields)


async def _send(client, data, signature=None):
    return await client.post(
        "/payments/prodamus",
        content=_form(data),
        headers={
            "content-type": "application/x-www-form-urlencoded",
            "sign": signature if signature is not None else prodamus_api.sign(data, SECRET),
        },
    )


def test_signature_follows_the_documented_steps():
    data = {"b": 1, "a": {"y": "http://x/z", "x": "Курс"}}
    expected = '{"a":{"x":"Курс","y":"http:\\/\\/x\\/z"},"b":"1"}'
    assert prodamus_api.sign(data, "k") == hmac.new(b"k", expected.encode(), hashlib.sha256).hexdigest()


def test_verify_accepts_library_variant_and_rejects_forgery():
    data = {"url": "https://a/b", "name": "Курс"}
    plain = '{"name":"Курс","url":"https://a/b"}'
    other = hmac.new(b"k", plain.encode(), hashlib.sha256).hexdigest()
    assert prodamus_api.verify(data, other.upper(), "k")
    assert not prodamus_api.verify(data, other, "wrong")
    assert not prodamus_api.verify(data, "", "k")


def test_form_is_parsed_into_nested_data():
    parsed = prodamus_api.parse_form("a=1&products[0][name]=x&products[1][name]=y&empty=")
    assert parsed == {"a": "1", "products": [{"name": "x"}, {"name": "y"}], "empty": ""}


async def test_payment_grants_access_once(client, session, prodamus):
    payment = await _order(session)
    first = await _send(client, _notice(payment.id))
    assert (first.status_code, first.text) == (200, "success")
    assert (await _send(client, _notice(payment.id))).text == "success"

    session.expire_all()
    stored = await session.get(Payment, payment.id)
    assert stored.status is PaymentStatus.succeeded
    assert stored.granted_at is not None and stored.provider_payment_id == "uuid-1"
    rights = (await session.scalars(select(Entitlement).where(Entitlement.user_id == 4001))).all()
    assert [right.feature for right in rights] == ["file:1"]


async def test_bad_signature_grants_nothing(client, session, prodamus):
    payment = await _order(session)
    answer = await _send(client, _notice(payment.id), signature="0" * 64)
    assert answer.status_code == 400
    session.expire_all()
    assert (await session.get(Payment, payment.id)).granted_at is None


async def test_cancel_and_late_payment(client, session, prodamus):
    payment = await _order(session)
    await _send(client, _notice(payment.id, status="order_denied"))
    session.expire_all()
    assert (await session.get(Payment, payment.id)).status is PaymentStatus.canceled

    # Отказ не окончателен: клиент мог заплатить со второй попытки
    await _send(client, _notice(payment.id))
    session.expire_all()
    stored = await session.get(Payment, payment.id)
    assert stored.status is PaymentStatus.succeeded and stored.granted_at is not None


async def test_cancel_after_grant_keeps_access(client, session, prodamus):
    payment = await _order(session)
    await _send(client, _notice(payment.id))
    await _send(client, _notice(payment.id, status="order_canceled"))
    session.expire_all()
    assert (await session.get(Payment, payment.id)).status is PaymentStatus.succeeded


async def test_unknown_order_is_acknowledged(client, session, prodamus):
    assert (await _send(client, _notice(999999))).text == "success"


async def test_failure_on_our_side_asks_to_retry(client, session, prodamus, monkeypatch):
    payment = await _order(session)

    async def boom(*args, **kwargs):
        raise RuntimeError("сбой")

    async def silent(*args, **kwargs):
        return None

    monkeypatch.setattr(payments, "handle_prodamus", boom)
    # Настоящее оповещение ушло бы владельцу в Telegram
    monkeypatch.setattr(alerts, "failure", silent)
    assert (await _send(client, _notice(payment.id))).status_code == 500


async def test_link_is_created_and_stored(session, prodamus, offer, monkeypatch):
    sent = {}

    async def fake_post(url, fields):
        sent.update(url=url, fields=dict(fields))
        return 200, "https://demo.payform.ru/abc\n"

    monkeypatch.setattr(prodamus_api, "_post", fake_post)
    tariff = Tariff(code="t2", title="Курс", price=Decimal("2490"), grants=["file:1"], is_active=True)
    user = BotUser(id=4002, first_name="Олег")
    session.add_all([tariff, user])
    await session.flush()

    payment = await payments.create(session, user, tariff)
    assert payment.provider == "prodamus"
    assert payment.confirmation_url == "https://demo.payform.ru/abc"
    fields = sent["fields"]
    assert fields["do"] == "link" and fields["products[0][price]"] == "2490.00"
    assert fields["urlNotification"] == "https://panel.example.ru/payments/prodamus"
    assert fields["_param_payment"] == str(payment.id)
    data = {k: v for k, v in fields.items() if k != "signature" and not k.startswith("products")}
    data["products"] = [{"name": "Курс", "price": "2490.00", "quantity": "1"}]
    assert fields["signature"] == prodamus_api.sign(data, SECRET)


async def test_signed_form_link_when_no_link_comes_back(session, prodamus, monkeypatch):
    async def fake_post(url, fields):
        return 200, "<html>ошибка</html>"

    monkeypatch.setattr(prodamus_api, "_post", fake_post)
    link = await prodamus_api.create_link(
        payment_id=7, title="Курс", amount=Decimal("10"), return_url="https://t.me/b",
        notification_url="https://p/payments/prodamus",
    )
    query = parse_qs(urlparse(link).query)
    assert link.startswith("https://demo.payform.ru/?") and query["do"] == ["pay"]
    assert query["signature"][0]


async def test_prodamus_payment_needs_no_manual_receipt(client, session, prodamus):
    await _login(client, session)
    payment = await _order(session)
    await _send(client, _notice(payment.id))
    page = (await client.get("/api/payments", headers=PANEL)).json()
    assert page["no_receipt"] == 0
    assert page["payments"][0]["receipt_by"] == "provider"


async def test_old_recheck_skips_when_yookassa_is_gone(session, prodamus, monkeypatch):
    monkeypatch.setattr(settings, "yookassa_shop_id", "")
    monkeypatch.setattr(settings, "yookassa_secret_key", "")
    assert await payments.recheck_pending(session) == 0


async def test_order_of_another_shop_on_the_same_form(client, session, prodamus, monkeypatch):
    """К одной форме подключены два бота: номера заказов у них совпадают."""
    told = []

    async def notify(text, **kwargs):
        told.append(text)
        return True

    monkeypatch.setattr(alerts, "notify", notify)
    payment = await _order(session)
    notice = _notice(payment.id)
    unmarked = {k: v for k, v in notice.items() if not k.startswith("_param")}
    other_goods = [{"name": "Кружка", "price": "990.00", "quantity": "1"}]

    await _send(client, {**notice, "_param_sign": "чужая"})
    assert told == []
    # Номер есть, меток нет, товар другой: решает владелец
    await _send(client, {**unmarked, "products": other_goods})
    assert len(told) == 1
    # Метка указывает на другой заказ: номер заказа формы роли не играет
    await _send(client, {**_notice(payment.id + 500), "order_num": str(payment.id)})
    session.expire_all()
    assert (await session.get(Payment, payment.id)).granted_at is None

    # Метки форма не вернула, но товар наш
    await _send(client, unmarked)
    session.expire_all()
    assert (await session.get(Payment, payment.id)).granted_at is not None


@pytest.mark.parametrize("body", ["a=1&a[b]=2", "a[0]=1&a[x]=2", "a[=1&]=2", "", "[1]"])
async def test_broken_form_is_refused_quietly(client, session, prodamus, body):
    answer = await client.post(
        "/payments/prodamus", content=body,
        headers={"content-type": "application/x-www-form-urlencoded", "sign": "x"},
    )
    assert answer.status_code == 400
