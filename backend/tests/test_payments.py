"""Платежи: то, что проверяется без базы и без сети."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.config import settings as env
from app.enums import PaymentStatus
from app.models import BotUser, Tariff
from app.services import payments, yookassa_api


def test_money_is_always_two_places():
    """ЮKassa принимает сумму только строкой с двумя знаками.

    Через float 199.9 однажды приезжает как 199.89999999999998, и платёж
    уходит на копейку меньше — сверить его с выпиской потом невозможно.
    """
    assert yookassa_api.money(Decimal("1490")) == "1490.00"
    assert yookassa_api.money(Decimal("199.9")) == "199.90"
    assert yookassa_api.money(199.9) == "199.90"
    assert yookassa_api.money(0) == "0.00"


def test_trusted_networks_cover_yookassa_and_reject_others():
    assert payments.is_trusted_ip("185.71.76.1")
    assert payments.is_trusted_ip("77.75.156.11")
    assert payments.is_trusted_ip("2a02:5180::1")

    assert not payments.is_trusted_ip("8.8.8.8")
    assert not payments.is_trusted_ip("не адрес")
    assert not payments.is_trusted_ip(None)
    assert not payments.is_trusted_ip("")


def test_unknown_status_does_not_break_processing():
    """Незнакомый статус не должен ронять обработку: ЮKassa может завести
    новый, а наш обработчик обязан дожить до догоняющей проверки."""
    assert payments._status_from("succeeded") is PaymentStatus.succeeded
    assert payments._status_from("waiting_for_capture") is (
        PaymentStatus.waiting_for_capture
    )
    assert payments._status_from("нечто новое") is PaymentStatus.pending
    assert payments._status_from(None) is PaymentStatus.pending


async def test_receipt_is_none_while_receipts_disabled():
    """По умолчанию чек формирует сам магазин ЮKassa, и объект чека
    передавать НЕЛЬЗЯ: при сценарии «Сначала платёж, потом чек» лишний
    блок в запросе — отказ, и оплата не создастся вообще."""
    tariff = Tariff(code="full", title="Полный доступ", price=Decimal("1000"))
    user = BotUser(id=1)

    assert env.yookassa_receipts == "manual"
    assert await payments._build_receipt(None, user, tariff) is None


async def test_receipt_requires_email(monkeypatch):
    """Включили чеки — без почты платёж не создаётся. Телефон Telegram боту
    не отдаёт, и отправить чек без контакта некуда."""
    monkeypatch.setattr(env, "yookassa_receipts", "provider")
    tariff = Tariff(code="full", title="Полный доступ", price=Decimal("1000"))

    with pytest.raises(payments.PaymentError, match="почта"):
        await payments._build_receipt(None, BotUser(id=1), tariff)

    with_email = BotUser(id=1, email="master@example.ru")
    receipt = await payments._build_receipt(None, with_email, tariff)

    assert receipt["customer"]["email"] == "master@example.ru"
    assert receipt["items"][0]["amount"]["value"] == "1000.00"
    assert receipt["items"][0]["payment_subject"] == "service"


def test_tariff_features_follow_flags():
    """Тариф — это набор прав, а не ветка в коде: новый тариф добавляется
    записью в таблице."""
    course = Tariff(code="course", title="Обучение", price=1, grants=["channel:-1001"])
    calc = Tariff(
        code="file:1", title="Методичка", price=1, grants=["file:1"]
    )
    full = Tariff(
        code="full",
        title="Полный доступ",
        price=1,
        grants=["channel:-1001", "file:1"],
    )

    assert course.features == ["channel:-1001"]
    assert calc.features == ["file:1"]
    assert full.features == ["channel:-1001", "file:1"]
