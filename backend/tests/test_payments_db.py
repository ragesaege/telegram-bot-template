"""Выдача доступов против живого PostgreSQL.

Главное, что здесь проверяется, — поведение при повторных уведомлениях.
ЮKassa присылает уведомление снова, пока не получит 200, и может прислать
дважды даже после успешного ответа. Если на это не рассчитывать, человек
получит два права, две записи в журнале и два сообщения, а при возврате
денег отозвать доступ будет нечего.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select

from app.enums import EventKind, JobType, PaymentStatus
from app.models import BotUser, Entitlement, Event, Job, Payment, Tariff
from app.services import entitlements, payments


async def _user(session, user_id: int = 7001) -> BotUser:
    user = BotUser(id=user_id, first_name="Мастер")
    session.add(user)
    await session.flush()
    return user


async def _tariff(session, **kwargs) -> Tariff:
    defaults = dict(
        code="full",
        title="Полный доступ",
        price=Decimal("2490"),
        grants=["channel:-1001", "file:1"],
        is_active=True,
    )
    tariff = Tariff(**{**defaults, **kwargs})
    session.add(tariff)
    await session.flush()
    return tariff


async def _payment(session, user: BotUser, tariff: Tariff, **kwargs) -> Payment:
    payment = Payment(
        user_id=user.id,
        idempotence_key=f"key-{user.id}-{tariff.code}",
        amount=tariff.price,
        status=PaymentStatus.pending,
        tariff_id=tariff.id,
        tariff_code=tariff.code,
        tariff_title=tariff.title,
        provider_payment_id="2d9a1b00-000f-5000-9000-1f0e0a0b0c0d",
        **kwargs,
    )
    session.add(payment)
    await session.flush()
    return payment


def _notification(payment: Payment, status: str = "succeeded") -> dict:
    """Ответ API ЮKassa о платеже — именно он, а не тело уведомления,
    служит источником правды."""
    return {
        "id": payment.provider_payment_id,
        "status": status,
        "paid": status == "succeeded",
        "amount": {"value": "2490.00", "currency": "RUB"},
        "metadata": {"payment_id": str(payment.id), "tariff_code": payment.tariff_code},
    }


# ---------------------------------------------------------------------------
#  Права доступа
# ---------------------------------------------------------------------------


async def test_grant_is_idempotent(session):
    user = await _user(session)

    first = await entitlements.grant(session, user.id, "file:1")
    second = await entitlements.grant(session, user.id, "file:1")

    assert first is not None
    assert second is None  # повтор — штатный ответ, а не ошибка

    count = await session.scalar(
        select(func.count()).select_from(Entitlement).where(
            Entitlement.user_id == user.id
        )
    )
    assert count == 1
    assert await entitlements.has(session, user.id, "file:1")
    assert not await entitlements.has(session, user.id, "channel:-1001")


async def test_revoke_then_grant_again(session):
    """После возврата денег право отзывается, но история остаётся, и
    купить заново можно."""
    user = await _user(session)
    await entitlements.grant(session, user.id, "channel:-1001")

    assert await entitlements.revoke(
        session, user.id, "channel:-1001", reason="возврат денег"
    )
    assert not await entitlements.has(session, user.id, "channel:-1001")
    assert not await entitlements.revoke(
        session, user.id, "channel:-1001", reason="повтор"
    )

    assert await entitlements.grant(session, user.id, "channel:-1001") is not None

    rows = await session.scalars(
        select(Entitlement).where(Entitlement.user_id == user.id)
    )
    history = rows.all()
    assert len(history) == 2  # отозванное право не удалено
    assert sum(1 for item in history if item.revoked_at is None) == 1


async def test_features_of_tariff_survives_deleted_tariff(session):
    """Тариф удалили после оплаты — выдаём по коду: деньги уже получены."""
    tariff = await _tariff(session, code="course", grants=["channel:-1001"])

    by_id = await entitlements.features_of_tariff(session, tariff.id, None)
    by_code = await entitlements.features_of_tariff(session, 999999, "course")
    unknown = await entitlements.features_of_tariff(session, 999999, "нет такого")

    assert by_id == ["channel:-1001"]
    assert by_code == ["channel:-1001"]
    assert unknown == []


# ---------------------------------------------------------------------------
#  Повторные уведомления
# ---------------------------------------------------------------------------


async def test_repeated_notification_grants_once(session):
    """Повтор уведомления не должен ни выдать второе право, ни поставить
    вторую задачу на отправку сообщения."""
    user = await _user(session)
    tariff = await _tariff(session)
    payment = await _payment(session, user, tariff)

    first = await payments.apply_state(session, _notification(payment))
    second = await payments.apply_state(session, _notification(payment))

    assert "оплачен" in first
    assert "уже выдан" in second

    features = await entitlements.active_features(session, user.id)
    assert features == {"channel:-1001", "file:1"}

    entitlement_count = await session.scalar(
        select(func.count()).select_from(Entitlement)
    )
    assert entitlement_count == 2  # ровно два права, а не четыре

    notify_jobs = await session.scalar(
        select(func.count()).select_from(Job).where(Job.type == JobType.notify_payment)
    )
    invite_jobs = await session.scalar(
        select(func.count()).select_from(Job).where(Job.type == JobType.channel_invite)
    )
    assert notify_jobs == 1
    assert invite_jobs == 1  # тариф открывает канал — нужна ссылка с заявкой

    await session.refresh(payment)
    assert payment.status is PaymentStatus.succeeded
    assert payment.granted_at is not None
    assert payment.paid_at is not None


async def test_file_only_tariff_does_not_queue_channel_invite(session):
    user = await _user(session, 7002)
    tariff = await _tariff(
        session, code="file:1", grants=["file:1"]
    )
    payment = await _payment(session, user, tariff)

    await payments.apply_state(session, _notification(payment))

    assert await entitlements.active_features(session, user.id) == {
        "file:1"
    }
    invite_jobs = await session.scalar(
        select(func.count()).select_from(Job).where(Job.type == JobType.channel_invite)
    )
    assert invite_jobs == 0


async def test_canceled_payment_grants_nothing(session):
    user = await _user(session, 7003)
    tariff = await _tariff(session)
    payment = await _payment(session, user, tariff)

    body = _notification(payment, status="canceled")
    body["cancellation_details"] = {"party": "yoo_money", "reason": "expired_on_confirmation"}
    result = await payments.apply_state(session, body)

    assert "canceled" in result
    assert await entitlements.active_features(session, user.id) == set()

    await session.refresh(payment)
    assert payment.status is PaymentStatus.canceled
    assert payment.cancellation_reason == "expired_on_confirmation"
    assert payment.granted_at is None

    kinds = (await session.scalars(select(Event.kind))).all()
    assert EventKind.payment_canceled in kinds


async def test_unknown_payment_is_matched_by_metadata(session):
    """Наш запрос оборвался после того, как ЮKassa создала платёж: номера
    у нас нет, но есть заготовка — находим её по metadata."""
    user = await _user(session, 7004)
    tariff = await _tariff(session)
    payment = await _payment(session, user, tariff)
    payment.provider_payment_id = None
    await session.flush()

    body = {
        "id": "2d9a1b00-000f-5000-9000-aaaaaaaaaaaa",
        "status": "succeeded",
        "metadata": {"payment_id": str(payment.id), "user_id": str(user.id)},
    }
    result = await payments.apply_state(session, body)

    assert "оплачен" in result
    await session.refresh(payment)
    assert payment.provider_payment_id == "2d9a1b00-000f-5000-9000-aaaaaaaaaaaa"
    assert await entitlements.has(session, user.id, "file:1")


async def test_payment_of_another_bot_is_not_ours(session):
    """Два бота на одном магазине: заказ с таким же номером есть у обоих."""
    user = await _user(session, 7014)
    payment = await _payment(session, user, await _tariff(session))
    alien = {"id": "3f0c2c11-000f-5000-9000-bbbbbbbbbbbb", "status": "succeeded"}

    # У нашего заказа уже свой платёж ЮKassa
    meta = {"payment_id": str(payment.id), "user_id": str(user.id)}
    await payments.apply_state(session, {**alien, "metadata": meta})
    # Своего ещё нет, но заплатил другой человек
    payment.provider_payment_id = None
    await session.flush()
    await payments.apply_state(session, {**alien, "metadata": {**meta, "user_id": "1"}})

    await session.refresh(payment)
    assert payment.status is PaymentStatus.pending and payment.provider_payment_id is None
    assert await entitlements.active_features(session, user.id) == set()


async def test_payment_without_tariff_does_not_crash(session):
    """Тариф удалили вместе с кодом. Доступ выдать нечем — но обработчик
    обязан дожить до конца и позвать оператора, а не упасть."""
    user = await _user(session, 7005)
    tariff = await _tariff(session)
    payment = await _payment(session, user, tariff)
    payment.tariff_id = None
    payment.tariff_code = "исчез"
    await session.flush()

    result = await payments.apply_state(session, _notification(payment))

    assert "нужен оператор" in result
    assert await entitlements.active_features(session, user.id) == set()
