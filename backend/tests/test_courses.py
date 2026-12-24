"""Два курса: каждый открывает только свой канал.

Это главное правило после появления второго курса. Пока курс был один,
«оплачен ли доступ» и «пускать ли в канал» были одним вопросом; теперь
это два разных, и ошибка здесь означает, что покупатель одного курса
получает второй бесплатно.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.enums import JobType, PaymentStatus
from app import access_codes
from app.models import BotUser, Channel, Job, Payment, Tariff
from app.services import channels, entitlements, payments

pytestmark = pytest.mark.anyio


async def _channels(session) -> tuple[Channel, Channel]:
    first = Channel(
        chat_id=-100_1,
        title="Первый курс",
        invite_url="https://t.me/+first",
        bot_is_admin=True,
        is_active=True,
        sort_order=10,
    )
    second = Channel(
        chat_id=-100_2,
        title="Второй",
        invite_url="https://t.me/+second",
        bot_is_admin=True,
        is_active=True,
        sort_order=20,
    )
    session.add_all([first, second])
    await session.commit()
    return first, second


async def _user(session, user_id: int) -> BotUser:
    user = BotUser(id=user_id, first_name="Мастер")
    session.add(user)
    await session.commit()
    return user


# ---------------------------------------------------------------------------
#  Состав тарифа
# ---------------------------------------------------------------------------


async def test_course_tariff_includes_file(session):
    """Первый курс открывает и свой канал, и файл."""
    tariff = Tariff(
        code="course",
        title="Первый курс",
        price=Decimal("2490"),
        grants=["channel:-1001", "file:1"],
    )
    session.add(tariff)
    await session.commit()

    assert set(tariff.features) == {"channel:-1001", "file:1"}


async def test_unknown_grant_code_is_ignored(session):
    """Право убрали из кода, тариф остался: работает то, что живо."""
    tariff = Tariff(
        code="legacy",
        title="Старый тариф",
        price=Decimal("1"),
        grants=["file:1", "webinar-2019"],
    )
    session.add(tariff)
    await session.commit()

    assert tariff.features == ["file:1"]


async def test_second_tariff_does_not_grant_first(session):
    tariff = Tariff(
        code="second",
        title="Второй курс",
        price=Decimal("1990"),
        grants=["channel:-1002"],
    )
    session.add(tariff)
    await session.commit()

    assert tariff.features == ["channel:-1002"]
    assert "channel:-1001" not in tariff.features


# ---------------------------------------------------------------------------
#  Каналы по правам
# ---------------------------------------------------------------------------


async def test_channels_are_filtered_by_rights(session):
    first, second = await _channels(session)

    only_second = await channels.active(session, {"channel:-1002"})
    only_first = await channels.active(session, {"channel:-1001"})
    both = await channels.active(session, {"channel:-1001", "channel:-1002"})
    everything = await channels.active(session)

    assert [item.id for item in only_second] == [second.id]
    assert [item.id for item in only_first] == [first.id]
    assert len(both) == 2
    # Без отбора по правам отдаются все рабочие каналы: так их смотрит
    # панель и обслуживание, а не покупатель.
    assert len(everything) == 2


async def test_file_right_opens_no_channel(session):
    """Файл это не канал: канала у него нет и быть не может."""
    await _channels(session)

    assert await channels.active(session, {"file:1"}) == []
    assert access_codes.is_channel("file:1") is False
    assert access_codes.is_channel("channel:-1001") is True
    assert access_codes.is_channel("channel:-1002") is True


async def test_invite_links_only_for_paid_course(session):
    first, _ = await _channels(session)
    user = await _user(session, 9001)
    await entitlements.grant(session, user.id, "channel:-1001")
    await session.commit()

    owned = await entitlements.active_features(session, user.id)
    ready = await channels.invite_link_for(session, None, owned)

    assert [item.id for item in ready] == [first.id]


async def test_buyer_of_one_course_gets_nothing_from_the_other(session):
    """Оплатил второй курс — канал первого не достаётся."""
    _, second = await _channels(session)
    user = await _user(session, 9002)
    await entitlements.grant(session, user.id, "channel:-1002")
    await session.commit()

    owned = await entitlements.active_features(session, user.id)
    ready = await channels.invite_link_for(session, None, owned)

    assert [item.id for item in ready] == [second.id]


# ---------------------------------------------------------------------------
#  Выдача после оплаты
# ---------------------------------------------------------------------------


async def test_paid_course_queues_invite_and_opens_file(session):
    """Оплата первого курса: заявка в канал и доступ к файлу."""
    await _channels(session)
    user = await _user(session, 9003)
    tariff = Tariff(
        code="course",
        title="Первый курс",
        price=Decimal("2490"),
        grants=["channel:-1001", "file:1"],
        is_active=True,
    )
    session.add(tariff)
    await session.flush()

    payment = Payment(
        user_id=user.id,
        idempotence_key="course-key",
        provider_payment_id="yk-course",
        amount=Decimal("2490"),
        status=PaymentStatus.pending,
        tariff_id=tariff.id,
        tariff_code=tariff.code,
        tariff_title=tariff.title,
    )
    session.add(payment)
    await session.commit()

    await payments.apply_state(
        session,
        {
            "id": "yk-course",
            "status": "succeeded",
            "paid": True,
            "amount": {"value": "2490.00", "currency": "RUB"},
        },
    )
    await session.commit()

    owned = await entitlements.active_features(session, user.id)
    assert owned == {"channel:-1001", "file:1"}

    invite = await session.scalar(
        select(Job).where(Job.type == JobType.channel_invite)
    )
    assert invite is not None and invite.payload["user_id"] == user.id


async def test_paid_file_queues_no_invite(session):
    """Файл без курса: в каналы никого не зовём."""
    await _channels(session)
    user = await _user(session, 9004)
    tariff = Tariff(
        code="file:1",
        title="Методичка",
        price=Decimal("1990"),
        grants=["file:1"],
        is_active=True,
    )
    session.add(tariff)
    await session.flush()

    payment = Payment(
        user_id=user.id,
        idempotence_key="calc-key",
        provider_payment_id="yk-calc",
        amount=Decimal("1990"),
        status=PaymentStatus.pending,
        tariff_id=tariff.id,
        tariff_code=tariff.code,
        tariff_title=tariff.title,
    )
    session.add(payment)
    await session.commit()

    await payments.apply_state(
        session,
        {
            "id": "yk-calc",
            "status": "succeeded",
            "paid": True,
            "amount": {"value": "1990.00", "currency": "RUB"},
        },
    )
    await session.commit()

    invite = await session.scalar(
        select(Job).where(Job.type == JobType.channel_invite)
    )
    assert invite is None
