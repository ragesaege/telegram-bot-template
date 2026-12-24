"""Напоминания: запуски, переход между ними, содержимое как у блока.

Главное здесь: клиент всегда стоит только в одном запуске, иначе одному
человеку шли бы сообщения сразу из нескольких цепочек.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.enums import ChannelMemberStatus, PaymentStatus
from app.models import (
    BotBlock,
    BotUser,
    Channel,
    ChannelMember,
    Entitlement,
    FollowupStep,
    Payment,
    Tariff,
)
from app.services import bot_blocks, followups
from app.services import settings_service as cfg
from tests.test_panel import PANEL, _login

_ids = count(1)
CHAT_A = -100111
CHAT_B = -100222


def _ago(**delta):
    return datetime.now(timezone.utc) - timedelta(**delta)


async def _user(session, *, age_hours=30) -> BotUser:
    user = BotUser(id=1000 + next(_ids), first_name="Анна", created_at=_ago(hours=age_hours))
    session.add(user)
    await session.flush()
    return user


async def _tariff(session, code, grants) -> Tariff:
    tariff = Tariff(code=code, title=code.upper(), price=Decimal("100"), grants=grants)
    session.add(tariff)
    await session.flush()
    return tariff


async def _payment(session, user, tariff=None, status=PaymentStatus.pending, hours=30):
    moment = _ago(hours=hours)
    payment = Payment(
        user_id=user.id,
        idempotence_key=f"k{next(_ids)}",
        amount=Decimal("100"),
        status=status,
        tariff_id=tariff.id if tariff else None,
        created_at=moment,
        paid_at=moment if status is PaymentStatus.succeeded else None,
    )
    session.add(payment)
    await session.flush()
    return payment


async def _channel(session, chat_id) -> Channel:
    channel = Channel(chat_id=chat_id, title=f"Канал {chat_id}")
    session.add(channel)
    await session.flush()
    return channel


async def _grant(session, user, code):
    session.add(Entitlement(user_id=user.id, feature=code))
    await session.flush()


async def _step(session, audience, delay_hours=24, **values) -> FollowupStep:
    return await followups.add_step(
        session, audience=audience, delay_minutes=delay_hours * 60, is_active=True, **values
    )


async def _who(session, step) -> set[int]:
    query = followups._candidates_query(step, await followups.tariff_channels(session))
    return set() if query is None else {u.id for u in (await session.scalars(query)).all()}


# ---------------------------------------------------------------------------
#  Запуски и переход между ними
# ---------------------------------------------------------------------------


async def test_started_lane_ends_when_payment_begins(session):
    step = await _step(session, followups.STARTED)
    silent = await _user(session)
    paying = await _user(session)
    await _payment(session, paying)
    assert await _who(session, step) == {silent.id}


async def test_abandoned_lane_ends_after_paying(session):
    step = await _step(session, followups.ABANDONED)
    tariff = await _tariff(session, "calc", ["file:1"])
    abandoned, paid = await _user(session), await _user(session)
    await _payment(session, abandoned, tariff)
    await _payment(session, paid, tariff)
    await _payment(session, paid, tariff, PaymentStatus.succeeded, hours=29)
    assert await _who(session, step) == {abandoned.id}


async def test_only_tariffs_with_channels_get_third_lane(session):
    await _channel(session, CHAT_A)
    with_channel = await _tariff(session, "course", [f"channel:{CHAT_A}", "file:1"])
    await _tariff(session, "calc", ["file:1"])
    values = [lane["value"] for lane in await followups.lanes(session)]
    assert values == ["all", "started", "abandoned_pay", f"not_joined:{with_channel.id}"]


async def test_not_joined_stops_after_joining(session):
    channel = await _channel(session, CHAT_A)
    tariff = await _tariff(session, "course", [f"channel:{CHAT_A}"])
    step = await _step(session, f"not_joined:{tariff.id}")
    waiting, joined = await _user(session), await _user(session)
    for user in (waiting, joined):
        await _payment(session, user, tariff, PaymentStatus.succeeded)
        await _grant(session, user, f"channel:{CHAT_A}")
    session.add(
        ChannelMember(user_id=joined.id, channel_id=channel.id, status=ChannelMemberStatus.approved)
    )
    await session.flush()
    assert await _who(session, step) == {waiting.id}


async def test_two_tariffs_remind_only_about_last_purchase(session):
    await _channel(session, CHAT_A)
    await _channel(session, CHAT_B)
    first = await _tariff(session, "one", [f"channel:{CHAT_A}"])
    second = await _tariff(session, "two", [f"channel:{CHAT_B}"])
    old_lane = await _step(session, f"not_joined:{first.id}")
    new_lane = await _step(session, f"not_joined:{second.id}")
    user = await _user(session, age_hours=100)
    await _payment(session, user, first, PaymentStatus.succeeded, hours=60)
    await _payment(session, user, second, PaymentStatus.succeeded, hours=30)
    await _grant(session, user, f"channel:{CHAT_A}")
    await _grant(session, user, f"channel:{CHAT_B}")
    assert await _who(session, old_lane) == set()
    assert await _who(session, new_lane) == {user.id}


async def test_buyer_gets_nothing_from_first_two_lanes(session):
    started = await _step(session, followups.STARTED)
    abandoned = await _step(session, followups.ABANDONED)
    tariff = await _tariff(session, "calc", ["file:1"])
    user = await _user(session)
    await _payment(session, user, tariff, PaymentStatus.succeeded)
    assert await _who(session, started) == set()
    assert await _who(session, abandoned) == set()


async def test_lane_of_removed_channel_sends_nothing(session):
    tariff = await _tariff(session, "calc", ["file:1"])
    step = await _step(session, f"not_joined:{tariff.id}")
    assert await _who(session, step) == set()


async def test_delay_counts_from_purchase(session):
    await _channel(session, CHAT_A)
    tariff = await _tariff(session, "course", [f"channel:{CHAT_A}"])
    step = await _step(session, f"not_joined:{tariff.id}", delay_hours=48)
    user = await _user(session, age_hours=100)
    await _payment(session, user, tariff, PaymentStatus.succeeded, hours=30)
    await _grant(session, user, f"channel:{CHAT_A}")
    assert await _who(session, step) == set()


# ---------------------------------------------------------------------------
#  Содержимое: как у блока
# ---------------------------------------------------------------------------


async def test_new_reminder_has_buttons_by_lane(session):
    await bot_blocks.ensure_defaults(session)
    await _channel(session, CHAT_A)
    tariff = await _tariff(session, "course", [f"channel:{CHAT_A}"])

    async def buttons(audience):
        step = await _step(session, audience)
        return (await session.get(BotBlock, step.block_key)).buttons

    started = await buttons(followups.STARTED)
    assert [(b["kind"], b.get("target")) for b in started] == [("block", "start"), ("stop", None)]
    buyer = await buttons(f"not_joined:{tariff.id}")
    assert buyer[0]["target"] == "access"


async def test_send_uses_block_text_buttons_and_name(engine, session):
    from aiogram.types import InlineKeyboardMarkup

    await bot_blocks.ensure_defaults(session)
    step = await _step(session, followups.STARTED, text="Привет, {name}")
    user = await _user(session)
    await bot_blocks.publish(session)
    await session.commit()

    sent = []

    class FakeSender:
        async def send(self, chat_id, text, reply_markup=None):
            sent.append((chat_id, text, reply_markup))
            return SimpleNamespace(ok=True, blocked=False, error=None, file_id=None)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    assert (await followups._send_step(None, factory, FakeSender(), step, user)).ok

    chat_id, text, markup = sent[0]
    assert (chat_id, text) == (user.id, "Привет, Анна")
    assert isinstance(markup, InlineKeyboardMarkup)
    assert markup.inline_keyboard[1][0].callback_data == "stop_followups"


async def test_defaults_are_seeded_once(session):
    await bot_blocks.ensure_defaults(session)
    assert await followups.ensure_defaults(session) == 2
    await session.flush()
    for step in (await session.scalars(select(FollowupStep))).all():
        await followups.delete_step(session, step)
    await session.flush()
    # Клиентка всё удалила — при обновлении заготовки не возвращаются
    assert await followups.ensure_defaults(session) == 0


# ---------------------------------------------------------------------------
#  Панель
# ---------------------------------------------------------------------------


async def test_api_create_edit_delete_and_hidden_from_funnel(client, session):
    await _login(client, session)
    client.headers.update(PANEL)
    await bot_blocks.ensure_defaults(session)
    await _tariff(session, "calc", ["file:1"])  # без тарифов запусков про покупку нет
    await session.commit()

    created = await client.post("/api/followups", json={"audience": "started", "delay_minutes": 1440})
    assert created.status_code == 201
    step_id = created.json()["id"]

    state = (await client.get("/api/followups")).json()
    step = next(s for s in state["steps"] if s["id"] == step_id)
    key = step["block"]["key"]
    assert step["is_active"] is False
    assert key.startswith("rem_")
    assert step["block"]["media_allowed"] and step["block"]["custom_buttons"]

    funnel = (await client.get("/api/funnel")).json()
    assert key not in {b["key"] for b in funnel["blocks"]}

    # Кнопку отключения можно убрать, а в воронке такой кнопки быть не может
    response = await client.patch(        f"/api/funnel/blocks/{key}",
        json={"text": "Новый", "buttons": [{"text": "Сайт", "kind": "url", "url": "https://a.ru"}]},
    )
    assert response.status_code == 200
    response = await client.patch(        "/api/funnel/blocks/start", json={"buttons": [{"text": "Стоп", "kind": "stop"}]}
    )
    assert response.status_code == 400

    moved = await client.patch(        f"/api/followups/{step_id}",
        json={"audience": "abandoned_pay", "delay_minutes": 120, "is_active": True},
    )
    assert moved.status_code == 200
    wrong = await client.patch(        f"/api/followups/{step_id}", json={"audience": "not_joined:999", "delay_minutes": 120}
    )
    assert wrong.status_code == 400

    # Удаляется только со своего листа и вместе с блоком
    assert (await client.delete(f"/api/funnel/blocks/{key}")).status_code == 400
    assert (await client.delete(f"/api/followups/{step_id}")).status_code == 200
    session.expire_all()
    assert await session.get(BotBlock, key) is None


async def test_quiet_setting_still_guards_sending(engine, session):
    await cfg.set_value(session, "followups_enabled", "0")
    await session.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    assert await followups.run_once(None, factory, sender=object()) == 0


async def test_settings_tab_has_only_general_things(client, session):
    await _login(client, session)
    client.headers.update(PANEL)
    page = (await client.get("/api/settings")).json()
    assert [param["key"] for param in page["params"]] == [
        "project_name",
        "support_contact",
        "legacy_access_enabled",
        "legacy_access_tariff",
        "legacy_access_channel_id",
    ]
    assert page["sections"] == ["Общее", "Доступ за подписку"]

    # Выключатель напоминаний через форму настроек не меняется
    await cfg.set_value(session, "followups_enabled", "1")
    await session.commit()
    await client.post("/api/settings/save", json={"values": {"followups_enabled": False}})
    cfg.invalidate_cache()
    assert await cfg.get_bool(session, "followups_enabled") is True
