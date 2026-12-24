"""Надёжность: деньги, очередь, канал, рассылки.

Каждый тест здесь закрывает ошибку, найденную аудитом 24.12.2026: раньше
она проявлялась бы только в бою, причём молча.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import (
    ApproveChatJoinRequest,
    BanChatMember,
    SendMessage,
    UnbanChatMember,
)
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.enums import (
    ChannelMemberStatus,
    EventKind,
    JobStatus,
    JobType,
    PaymentStatus,
)
from app.models import (
    BotUser,
    BroadcastMessage,
    Channel,
    ChannelMember,
    Event,
    Job,
    Payment,
)
from app.services import channels, entitlements, jobs, payments, yookassa_api
from app.services.sender import Sender
from tests.test_bot_flow import MASTER, FakeBot, bot, dispatcher, pressed  # noqa: F401
from tests.test_panel import PANEL, _login
from tests.test_payments_db import _notification, _payment, _tariff, _user
from tests.test_prodamus import _notice, _order, _send, prodamus  # noqa: F401

CHAT = -1001


@pytest.fixture
def factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


@pytest.fixture(autouse=True)
def told(monkeypatch):
    """Что ушло бы владельцу. Настоящих сообщений тесты не шлют."""
    from app.services import alerts

    sent: list[str] = []

    async def notify(text, *, key, bot=None, owners=False):
        sent.append(text)
        return True

    monkeypatch.setattr(alerts, "notify", notify)
    return sent


async def _channel(session, chat_id: int = CHAT) -> Channel:
    channel = Channel(
        chat_id=chat_id, title="Уроки", invite_url="https://t.me/+a",
        is_active=True, bot_is_admin=True,
    )
    session.add(channel)
    await session.flush()
    return channel


def _fail_on(monkeypatch, bot, method_type, error):
    """Telegram отвечает ошибкой на один вид запроса."""
    original = FakeBot.__call__

    async def call(self, method, request_timeout=None):
        if isinstance(method, method_type):
            self.calls.append(method)
            raise error(method)
        return await original(self, method, request_timeout)

    monkeypatch.setattr(FakeBot, "__call__", call)


def _bad(text):
    return lambda method: TelegramBadRequest(method=method, message=text)


async def _job(session, job_type, payload, **extra) -> Job:
    job = Job(type=job_type, status=JobStatus.queued, payload=payload, **extra)
    session.add(job)
    await session.commit()
    return job


# ---------------------------------------------------------------------------
#  Сумма и платёжная система
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("amount", ["1.00", "989.99", "", "много", "NaN"])
async def test_prodamus_short_payment_waits_for_the_owner(client, session, prodamus, told, amount):  # noqa: F811
    payment = await _order(session)
    assert (await _send(client, _notice(payment.id, amount=amount))).text == "success"

    session.expire_all()
    stored = await session.get(Payment, payment.id)
    assert stored.granted_at is None
    assert stored.status is PaymentStatus.waiting_for_capture
    assert await entitlements.active_features(session, 4001) == set()
    assert len(told) == 1

    # Повтор того же уведомления владельца второй раз не дёргает
    await _send(client, _notice(payment.id, amount=amount))
    assert len(told) == 1


async def test_prodamus_foreign_currency_waits(client, session, prodamus):  # noqa: F811
    payment = await _order(session)
    await _send(client, {**_notice(payment.id), "currency": "kzt"})
    session.expire_all()
    assert (await session.get(Payment, payment.id)).granted_at is None


@pytest.mark.parametrize("amount", ["990", "1000.50"])
async def test_prodamus_full_or_larger_payment_opens_access(client, session, prodamus, amount):  # noqa: F811
    payment = await _order(session)
    await _send(client, {**_notice(payment.id, amount=amount), "currency": "rub"})
    session.expire_all()
    assert (await session.get(Payment, payment.id)).granted_at is not None


async def test_prodamus_does_not_touch_yookassa_orders(client, session, prodamus):  # noqa: F811
    payment = await _order(session)
    await session.execute(update(Payment).values(provider="yookassa"))
    await session.commit()
    await _send(client, _notice(payment.id))
    session.expire_all()
    stored = await session.get(Payment, payment.id)
    assert stored.granted_at is None and stored.status is PaymentStatus.pending


async def test_owner_confirms_a_held_payment(client, session, prodamus):  # noqa: F811
    await _login(client, session)
    payment = await _order(session)
    await _send(client, _notice(payment.id, amount="500.00"))

    row = (await client.get("/api/payments", headers=PANEL)).json()["payments"][0]
    assert "500" in row["hold_reason"]

    done = await client.post(f"/api/payments/{payment.id}/confirm", headers=PANEL)
    assert done.status_code == 200, done.text
    session.expire_all()
    stored = await session.get(Payment, payment.id)
    assert stored.status is PaymentStatus.succeeded and stored.granted_at is not None
    assert Decimal(str(stored.amount)) == Decimal("500")  # в выручку идёт то, что пришло
    assert await entitlements.active_features(session, 4001) == {"file:1"}

    again = await client.post(f"/api/payments/{payment.id}/confirm", headers=PANEL)
    assert again.status_code == 400


async def test_yookassa_wrong_amount_waits(session):
    payment = await _payment(session, await _user(session), await _tariff(session))
    body = {**_notification(payment), "amount": {"value": "1.00", "currency": "RUB"}}
    await payments.apply_state(session, body)
    assert await entitlements.active_features(session, payment.user_id) == set()
    assert payment.status is PaymentStatus.waiting_for_capture


async def test_recheck_asks_yookassa_only_about_its_payments(session, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "yookassa_shop_id", "1")
    monkeypatch.setattr(settings, "yookassa_secret_key", "x")
    payment = await _payment(session, await _user(session), await _tariff(session))
    payment.provider = "prodamus"
    await session.flush()
    asked = []

    async def get_payment(provider_id):
        asked.append(provider_id)
        return _notification(payment)

    monkeypatch.setattr(yookassa_api, "get_payment", get_payment)
    await payments.recheck_pending(session)
    assert asked == []


# ---------------------------------------------------------------------------
#  Возвраты
# ---------------------------------------------------------------------------


def _refunded(payment, value):
    return {**_notification(payment), "refunded_amount": {"value": value, "currency": "RUB"}}


async def test_full_refund_closes_access_and_channel(session, told):
    payment = await _payment(session, await _user(session), await _tariff(session))
    await payments.apply_state(session, _notification(payment))
    await session.commit()

    await payments.apply_state(session, _refunded(payment, "2490.00"))
    await session.commit()
    assert await entitlements.active_features(session, payment.user_id) == set()
    await session.refresh(payment)
    assert payment.status is PaymentStatus.refunded
    removals = select(func.count()).select_from(Job).where(Job.type == JobType.remove_from_channel)
    assert await session.scalar(removals) == 1

    # Повтор уведомления ничего не делает второй раз
    await payments.apply_state(session, _refunded(payment, "2490.00"))
    await session.commit()
    assert await session.scalar(removals) == 1
    assert len(told) == 1


async def test_partial_refund_keeps_access(session, told):
    payment = await _payment(session, await _user(session), await _tariff(session))
    await payments.apply_state(session, _notification(payment))
    await payments.apply_state(session, _refunded(payment, "100.00"))
    assert await entitlements.has(session, payment.user_id, "file:1")
    await session.refresh(payment)
    assert payment.status is PaymentStatus.succeeded
    assert Decimal(str(payment.refunded_amount)) == Decimal("100")
    assert len(told) == 1


async def test_refund_before_grant_opens_nothing(session):
    payment = await _payment(session, await _user(session), await _tariff(session))
    await payments.apply_state(session, _refunded(payment, "2490.00"))
    assert await entitlements.active_features(session, payment.user_id) == set()
    assert payment.status is PaymentStatus.refunded


async def test_refund_keeps_what_another_payment_covers(session):
    """Методичка оплачен дважды: возврат одной оплаты его не закрывает."""
    user = await _user(session)
    full = await _payment(session, user, await _tariff(session))
    full.provider_payment_id = "first"
    await session.flush()
    await payments.apply_state(session, _notification(full))
    calc = await _tariff(session, code="calc", grants=["file:1"])
    second = await _payment(session, user, calc)
    second.provider_payment_id = "second"
    await session.flush()
    await payments.apply_state(session, _notification(second))
    await session.commit()

    await payments.apply_state(session, _refunded(full, "2490.00"))
    await session.commit()
    assert await entitlements.active_features(session, user.id) == {"file:1"}

    await payments.apply_state(session, _refunded(second, "2490.00"))
    await session.commit()
    assert await entitlements.active_features(session, user.id) == set()


async def test_refund_notification_finds_the_payment(session, monkeypatch):
    payment = await _payment(session, await _user(session), await _tariff(session))
    await payments.apply_state(session, _notification(payment))
    asked = []

    async def get_payment(provider_id):
        asked.append(provider_id)
        return _refunded(payment, "2490.00")

    monkeypatch.setattr(yookassa_api, "get_payment", get_payment)
    body = {
        "event": "refund.succeeded",
        "object": {"id": "refund-1", "payment_id": payment.provider_payment_id},
    }
    await payments.handle_notification(session, body)
    assert asked == [payment.provider_payment_id]
    assert await entitlements.active_features(session, payment.user_id) == set()


async def test_unchecked_refund_asks_yookassa_to_repeat(client, session, monkeypatch):
    from app.config import settings

    async def get_payment(provider_id):
        raise yookassa_api.YooKassaError("нет связи")

    monkeypatch.setattr(yookassa_api, "get_payment", get_payment)
    refund = {"event": "refund.succeeded", "object": {"id": "r", "payment_id": "p"}}
    assert (await client.post(settings.webhook_path, json=refund)).status_code == 500
    paid = {"event": "payment.succeeded", "object": {"id": "p"}}
    assert (await client.post(settings.webhook_path, json=paid)).status_code == 200


# ---------------------------------------------------------------------------
#  Очередь: повторы и зависшие задачи
# ---------------------------------------------------------------------------


async def test_failed_job_waits_and_lets_others_through(session, factory, bot, monkeypatch, told):  # noqa: F811
    """Упавшая задача не должна ни крутиться без паузы, ни держать очередь."""
    session.add(BotUser(id=MASTER, first_name="Мастер"))
    await session.flush()
    first = await _job(session, JobType.grant_access, {"user_id": MASTER})
    second = await _job(session, JobType.send_receipt, {"payment_id": 0, "url": ""})
    _fail_on(monkeypatch, bot, SendMessage, _bad("Bad Request: test"))

    assert await jobs.run_once(factory, bot, Sender(bot)) is True
    await session.refresh(first)
    assert first.status is JobStatus.queued and first.attempts == 1
    assert first.run_after is not None and first.error

    assert await jobs.run_once(factory, bot, Sender(bot)) is True
    await session.refresh(second)
    assert second.status is JobStatus.done

    # Попытки кончаются, и владелец об этом узнаёт
    for _ in range(20):
        await session.execute(update(Job).where(Job.id == first.id).values(run_after=None))
        await session.commit()
        if not await jobs.run_once(factory, bot, Sender(bot)):
            break
    await session.refresh(first)
    assert first.status is JobStatus.failed and first.attempts > 3
    assert first.finished_at is not None
    assert len(told) == 1


async def _broadcast(session, people: int) -> Job:
    session.add_all([BotUser(id=MASTER + i, first_name=f"Ч{i}") for i in range(people)])
    await session.flush()
    return await _job(session, JobType.broadcast, {"segment": "all", "text": "Привет", "planned": people})


async def test_interrupted_broadcast_continues_without_repeats(session, factory, bot):  # noqa: F811
    job = await _broadcast(session, 5)
    await session.execute(
        update(Job).values(
            status=JobStatus.running, attempts=1,
            started_at=func.now() - timedelta(minutes=30),
            heartbeat_at=func.now() - timedelta(minutes=20),
        )
    )
    session.add_all([
        BroadcastMessage(job_id=job.id, chat_id=MASTER, message_id=1),
        BroadcastMessage(job_id=job.id, chat_id=MASTER + 1, message_id=2),
    ])
    await session.commit()

    assert await jobs.release_stale(factory) == 1
    assert await jobs.run_once(factory, bot, Sender(bot, rate_per_second=1000)) is True

    got = sorted(c.chat_id for c in bot.calls if isinstance(c, SendMessage))
    assert got == [MASTER + 2, MASTER + 3, MASTER + 4]
    await session.refresh(job)
    assert job.status is JobStatus.done
    assert (job.result["sent"], job.result["total"]) == (5, 5)


async def test_live_broadcast_is_left_alone(session, factory):
    job = await _broadcast(session, 1)
    await session.execute(
        update(Job).values(
            status=JobStatus.running, attempts=1,
            started_at=func.now() - timedelta(hours=2), heartbeat_at=func.now(),
        )
    )
    await session.commit()
    assert await jobs.release_stale(factory) == 0
    await session.refresh(job)
    assert job.status is JobStatus.running


async def test_long_forgotten_broadcast_is_closed_not_sent(client, session, factory):
    """Рассылка, вставшая сутки назад, уже неуместна: закрываем и говорим об этом."""
    job = await _broadcast(session, 1)
    await session.execute(
        update(Job).values(
            status=JobStatus.running, attempts=1, started_at=func.now() - timedelta(days=1)
        )
    )
    await session.commit()
    assert await jobs.release_stale(factory) == 1
    await session.refresh(job)
    assert job.status is JobStatus.failed and job.error

    await _login(client, session)
    fresh = await client.post(
        "/api/broadcasts/send", json={"segment": "all", "text": "Новая"}, headers=PANEL
    )
    assert fresh.status_code == 202, fresh.text


async def test_sent_message_is_recorded_at_once(session, factory, bot, monkeypatch):  # noqa: F811
    """Обрыв на третьем получателе: двое первых уже записаны."""
    await _broadcast(session, 4)
    original = FakeBot.__call__

    async def call(self, method, request_timeout=None):
        if isinstance(method, SendMessage) and method.chat_id == MASTER + 2:
            raise asyncio.CancelledError
        return await original(self, method, request_timeout)

    monkeypatch.setattr(FakeBot, "__call__", call)
    with pytest.raises(asyncio.CancelledError):
        await jobs.run_once(factory, bot, Sender(bot, rate_per_second=1000))
    assert await session.scalar(select(func.count()).select_from(BroadcastMessage)) == 2


# ---------------------------------------------------------------------------
#  Канал
# ---------------------------------------------------------------------------


async def _revoked_member(client, session) -> tuple[BotUser, Channel]:
    await _login(client, session)
    channel = await _channel(session)
    user = await _user(session, MASTER)
    session.add(ChannelMember(user_id=user.id, channel_id=channel.id, status=ChannelMemberStatus.approved))
    await entitlements.grant(session, user.id, f"channel:{CHAT}")
    await session.commit()
    done = await client.post(
        f"/api/users/{user.id}/revoke",
        json={"feature": f"channel:{CHAT}", "reason": "возврат денег"}, headers=PANEL,
    )
    assert done.status_code == 200, done.text
    return user, channel


async def test_revoked_person_leaves_the_channel(client, session, factory, bot):  # noqa: F811
    user, channel = await _revoked_member(client, session)
    assert await jobs.run_once(factory, bot, Sender(bot)) is True

    kinds = [type(c) for c in bot.calls]
    # Блокировка сразу снимается: купить и войти заново человек сможет
    assert kinds.index(BanChatMember) < kinds.index(UnbanChatMember)
    member = await session.scalar(select(ChannelMember).execution_options(populate_existing=True))
    assert member.status is ChannelMemberStatus.kicked


async def test_access_opened_again_cancels_removal(client, session, factory, bot):  # noqa: F811
    user, _ = await _revoked_member(client, session)
    await entitlements.grant(session, user.id, f"channel:{CHAT}")
    await session.commit()
    await jobs.run_once(factory, bot, Sender(bot))
    assert not any(isinstance(c, BanChatMember) for c in bot.calls)


async def test_removal_without_rights_is_reported_and_retried(
    client, session, factory, bot, monkeypatch, told  # noqa: F811
):
    await _revoked_member(client, session)
    _fail_on(monkeypatch, bot, BanChatMember, _bad("Bad Request: not enough rights"))
    await jobs.run_once(factory, bot, Sender(bot))
    job = await session.scalar(select(Job).where(Job.type == JobType.remove_from_channel))
    assert job.status is JobStatus.queued and job.run_after is not None
    assert len(told) == 1 and "Уроки" in told[0]


async def test_paid_request_is_approved_after_telegram_recovers(session, factory, bot, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    await _channel(session)
    user = await _user(session, MASTER)
    await entitlements.grant(session, user.id, f"channel:{CHAT}")
    await session.commit()
    request = SimpleNamespace(
        chat=SimpleNamespace(id=CHAT), from_user=SimpleNamespace(id=user.id)
    )
    with monkeypatch.context() as broken:
        _fail_on(broken, bot, ApproveChatJoinRequest,
                 lambda m: TelegramNetworkError(method=m, message="обрыв"))
        await channels.decide(session, bot, request)
        await session.commit()

    assert await jobs.run_once(factory, bot, Sender(bot)) is True
    member = await session.scalar(select(ChannelMember).execution_options(populate_existing=True))
    assert member.status is ChannelMemberStatus.approved


# ---------------------------------------------------------------------------
#  Отдача рассылок
# ---------------------------------------------------------------------------


async def test_broadcast_clicks_and_purchases_are_counted(client, session, dispatcher, bot):  # noqa: F811
    await _login(client, session)
    job = await _broadcast(session, 2)
    tariff = await _tariff(session, code="full")
    press = pressed("menu:tariffs")
    message = press.callback_query.message
    session.add(BroadcastMessage(job_id=job.id, chat_id=MASTER, message_id=message.message_id))
    await session.commit()

    await dispatcher.feed_update(bot, press)
    await dispatcher.feed_update(bot, press)  # второе нажатие того же человека
    await dispatcher.feed_update(bot, pressed("menu:tariffs"))  # обычная кнопка меню
    session.add(Payment(
        user_id=MASTER, idempotence_key="k", amount=tariff.price, status=PaymentStatus.succeeded,
        tariff_id=tariff.id, tariff_code=tariff.code,
    ))
    await session.commit()

    clicks = select(func.count()).select_from(Event).where(Event.kind == EventKind.broadcast_click)
    assert await session.scalar(clicks) == 1
    row = (await client.get("/api/broadcasts", headers=PANEL)).json()["history"][0]
    assert (row["stats"]["clicked"], row["stats"]["bought"]) == (1, 1)


async def test_broadcast_does_not_hold_the_buyers(session, factory, bot):  # noqa: F811
    """Рассылка стоит в очереди первой, но доступ выдаёт отдельный воркер."""
    long = await _broadcast(session, 2)
    user = await session.get(BotUser, MASTER)
    payment = await _payment(session, user, await _tariff(session))
    short = await _job(session, JobType.notify_payment, {"payment_id": payment.id, "user_id": user.id})
    sender = Sender(bot, rate_per_second=1000)

    assert await jobs.run_once(factory, bot, sender, long=False) is True
    assert await jobs.run_once(factory, bot, sender, long=False) is False
    await session.refresh(short)
    await session.refresh(long)
    assert (short.status, long.status) == (JobStatus.done, JobStatus.queued)

    assert await jobs.run_once(factory, bot, sender, long=True) is True
    await session.refresh(long)
    assert long.status is JobStatus.done


async def test_cancel_touches_only_broadcasts(client, session):
    await _login(client, session)
    job = await _job(session, JobType.notify_payment, {"payment_id": 1})
    for call in (
        client.post(f"/api/broadcasts/{job.id}/cancel", headers=PANEL),
        client.delete(f"/api/broadcasts/{job.id}", headers=PANEL),
    ):
        assert (await call).status_code == 404
    await session.refresh(job)
    assert job.status is JobStatus.queued
