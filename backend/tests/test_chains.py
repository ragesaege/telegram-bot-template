"""Цепочки: паузы, доставка, повтор, перезапуск и правки на ходу.

Время не подменяем, а сдвигаем записи в базе: запросы сравнивают его
на стороне PostgreSQL, и подменённые часы проверяли бы не то.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.enums import DeliveryStatus, PaymentStatus
from app.models import BotBlock, BotBlockView, BotUser, FollowupLog, FollowupStep
from app.services import bot_blocks, followups
from app.services import settings_service as cfg
from app.services.sender import SendResult
from tests.test_followups import _payment, _tariff, _user
from tests.test_panel import PANEL, _login

pytestmark = pytest.mark.anyio

OK = SendResult(ok=True, message_id=1)
OFFLINE = SendResult(ok=False, temporary=True, error="network: timeout")
REFUSED = SendResult(ok=False, error="Bad Request: BUTTON_URL_INVALID")
BLOCKED = SendResult(ok=False, blocked=True, error="forbidden")


class Telegram:
    """Отвечает, как велено, и помнит, что кому ушло."""

    def __init__(self):
        self.answer = OK
        self.special: dict[int, SendResult] = {}
        self.sent: list[tuple[int, str]] = []
        self.calls = 0

    async def send(self, chat_id, text, reply_markup=None):
        self.calls += 1
        result = self.special.get(chat_id, self.answer)
        if result.ok:
            self.sent.append((chat_id, text))
        return result


@pytest.fixture
async def chain(engine, session):
    """Включённая цепочка без тихих часов. chain() — один проход бота."""
    await bot_blocks.ensure_defaults(session)
    for key, value in (("followups_enabled", "1"), ("followups_quiet_from", "0"),
                       ("followups_quiet_to", "0")):
        await cfg.set_value(session, key, value)
    await session.commit()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    telegram = Telegram()

    async def tick() -> int:
        await session.commit()
        return await followups.run_once(None, factory, sender=telegram)

    tick.telegram = telegram
    return tick


async def _step(session, minutes, text, audience=followups.EVERYONE) -> FollowupStep:
    return await followups.add_step(
        session, audience=audience, delay_minutes=minutes, text=text, is_active=True, published=True
    )


async def _shift(session, **delta) -> None:
    """Прошло время: всё записанное стало старше."""
    back = timedelta(**delta)
    await session.execute(update(FollowupLog).values(
        sent_at=FollowupLog.sent_at - back, retry_at=FollowupLog.retry_at - back))
    await session.execute(update(BotUser).values(created_at=BotUser.created_at - back))
    await session.commit()


async def _logs(session) -> dict[int, FollowupLog]:
    query = select(FollowupLog).execution_options(populate_existing=True)
    return {row.user_id: row for row in await session.scalars(query)}


# ---------------------------------------------------------------------------
#  Очередь
# ---------------------------------------------------------------------------


async def test_minutes_and_everyone(session, chain):
    await _step(session, 5, "Через пять минут")
    fresh = await _user(session, age_hours=0)
    waited = await _user(session, age_hours=0.1)
    buyer = await _user(session, age_hours=0.1)
    tariff = await _tariff(session, "calc", ["file:1"])
    await _payment(session, buyer, tariff, PaymentStatus.succeeded, hours=0)

    assert await chain() == 2
    assert {who for who, _ in chain.telegram.sent} == {waited.id, buyer.id}
    assert fresh.id not in dict(chain.telegram.sent)


async def test_late_steps_keep_their_pause(session, chain):
    """Цепочку включили поздно: три сообщения подряд никто не получает."""
    for minutes, text in ((60, "первое"), (24 * 60, "второе"), (48 * 60, "третье")):
        await _step(session, minutes, text)
    await _user(session, age_hours=72)

    assert await chain() == 1
    for _ in range(3):  # следующие проходы, минута за минутой
        assert await chain() == 0
    await _shift(session, hours=22)
    assert await chain() == 0  # между первым и вторым задуманы 23 часа
    await _shift(session, hours=1, minutes=1)
    assert await chain() == 1
    await _shift(session, hours=24, minutes=1)
    assert await chain() == 1
    assert [text for _, text in chain.telegram.sent] == ["первое", "второе", "третье"]


async def test_chains_do_not_hold_each_other(session, chain):
    """Пауза считается внутри запуска, но за проход — одно сообщение."""
    await _tariff(session, "calc", ["file:1"])
    await _step(session, 0, "всем")
    await _step(session, 0, "не купил", followups.STARTED)
    await _user(session, age_hours=1)
    assert await chain() == 1
    assert await chain() == 1
    assert {text for _, text in chain.telegram.sent} == {"всем", "не купил"}


async def test_too_old_people_are_left_alone(session, chain):
    await _step(session, 60, "привет")
    await _user(session, age_hours=24 * 7 + 2)
    assert await chain() == 0


async def test_restart_continues_the_chain(engine, session, chain):
    await _step(session, 0, "первое")
    await _step(session, 60, "второе")
    user = await _user(session, age_hours=0)
    assert await chain() == 1

    # Новый процесс бота: ничего в памяти, всё из базы
    bot_blocks._cache.clear()
    bot_blocks.invalidate()
    cfg.invalidate_cache()
    await _shift(session, hours=1, minutes=1)
    assert await chain() == 1
    assert await chain() == 0
    assert chain.telegram.sent == [(user.id, "первое"), (user.id, "второе")]


# ---------------------------------------------------------------------------
#  Доставка
# ---------------------------------------------------------------------------


async def test_lost_connection_is_waited_out(session, chain):
    await _step(session, 0, "привет")
    first, second = await _user(session), await _user(session)
    chain.telegram.answer = OFFLINE
    assert await chain() == 0
    # Дальше первого не пошли: попытки остальных не тратятся
    logs = await _logs(session)
    assert set(logs) == {first.id}
    assert (logs[first.id].status, logs[first.id].attempts) == (DeliveryStatus.retry, 1)
    assert "связи" in logs[first.id].error

    chain.telegram.answer = OK
    assert await chain() == 1  # второй — сразу, первый ждёт своей паузы
    await _shift(session, minutes=6)
    assert await chain() == 1
    logs = await _logs(session)
    assert {row.status for row in logs.values()} == {DeliveryStatus.sent}
    assert logs[first.id].error is None and second.id in logs


async def test_after_three_retries_owner_decides(session, chain):
    step = await _step(session, 0, "привет")
    user = await _user(session)
    chain.telegram.answer = OFFLINE
    for _ in range(6):
        await chain()
        await _shift(session, hours=2, minutes=1)
    row = (await _logs(session))[user.id]
    assert (row.status, row.attempts, chain.telegram.calls) == (DeliveryStatus.failed, 4, 4)

    # Повтор срабатывает и после недели, когда сам бот уже не писал бы
    await _shift(session, days=9)
    chain.telegram.answer = OK
    assert await chain() == 0
    assert await followups.retry_failed(session, step.id) == 1
    assert await chain() == 1


async def test_refusal_is_not_repeated_and_does_not_stop_others(session, chain):
    await _step(session, 0, "привет")
    broken, fine = await _user(session), await _user(session)
    chain.telegram.special[broken.id] = REFUSED
    assert await chain() == 1
    assert await chain() == 0
    assert chain.telegram.calls == 2
    logs = await _logs(session)
    assert logs[broken.id].status == DeliveryStatus.failed
    assert "ссылки в кнопках" in logs[broken.id].error
    assert logs[fine.id].status == DeliveryStatus.sent


async def test_blocked_bot_is_not_a_failure(session, chain):
    await _step(session, 0, "привет")
    user = await _user(session)
    chain.telegram.answer = BLOCKED
    await chain()
    assert await _logs(session) == {}
    await session.refresh(user)
    assert user.is_blocked


async def test_retry_does_not_reach_those_who_left_the_lane(session, chain):
    tariff = await _tariff(session, "calc", ["file:1"])
    step = await _step(session, 0, "купите", followups.STARTED)
    user = await _user(session)
    chain.telegram.answer = REFUSED
    await chain()
    await _payment(session, user, tariff, PaymentStatus.succeeded)
    chain.telegram.answer = OK
    await followups.retry_failed(session, step.id)
    assert await chain() == 0


# ---------------------------------------------------------------------------
#  Правки на ходу
# ---------------------------------------------------------------------------


async def test_edited_text_goes_to_the_rest_only(client, session, chain):
    await _login(client, session)
    step = await _step(session, 60, "старый")
    first = await _user(session, age_hours=2)
    await chain()
    await client.patch(f"/api/funnel/blocks/{step.block_key}", json={"text": "новый"}, headers=PANEL)
    second = await _user(session, age_hours=2)
    await chain()  # черновик ещё не опубликован
    await client.post("/api/funnel/publish", headers=PANEL)
    third = await _user(session, age_hours=2)
    await chain()
    assert chain.telegram.sent == [(first.id, "старый"), (second.id, "старый"), (third.id, "новый")]


async def test_time_change_works_at_once(client, session, chain):
    await _login(client, session)
    step = await _step(session, 24 * 60, "привет")
    await _user(session, age_hours=3)
    assert await chain() == 0
    query = {"audience": "all", "delay_minutes": 120, "step_id": step.id}
    due = await client.get("/api/followups/due", params=query)
    assert due.json() == {"count": 1}
    await client.patch(
        f"/api/followups/{step.id}",
        json={"audience": "all", "delay_minutes": 120, "is_active": True}, headers=PANEL,
    )
    assert await chain() == 1


# ---------------------------------------------------------------------------
#  Панель
# ---------------------------------------------------------------------------


async def test_sheet_shows_delivery_and_retries(client, session, chain):
    await _login(client, session)
    step = await _step(session, 0, "привет")
    broken, _ = await _user(session), await _user(session)
    chain.telegram.special[broken.id] = REFUSED

    async def card() -> dict:
        steps = (await client.get("/api/followups")).json()["steps"]
        return next(item for item in steps if item["id"] == step.id)

    await session.commit()
    assert (await card())["due"] == 2
    await chain()
    state = await card()
    assert (state["reached"], state["failed"], state["due"]) == (1, 1, 0)
    assert "ссылки" in state["error"]

    chain.telegram.special.clear()
    answer = await client.post(f"/api/followups/{step.id}/retry", headers=PANEL)
    assert "в течение минуты" in answer.json()["message"]
    assert (await card())["retrying"] == 1
    await chain()
    state = await card()
    assert (state["reached"], state["failed"], state["retrying"], state["error"]) == (2, 0, 0, None)
    answer = await client.post(f"/api/followups/{step.id}/retry", headers=PANEL)
    assert "нечего" in answer.json()["message"]


async def test_steps_swap_places(client, session):
    await _login(client, session)
    first = await _step(session, 10, "а")
    second = await _step(session, 60, "б")
    await session.commit()
    path = f"/api/followups/{second.id}/move"
    assert (await client.post(path, json={"earlier": True}, headers=PANEL)).status_code == 200
    await session.refresh(first)
    await session.refresh(second)
    assert (first.delay_minutes, second.delay_minutes) == (60, 10)
    assert (await client.post(path, json={"earlier": True}, headers=PANEL)).status_code == 400


async def test_delay_limits(client, session):
    await _login(client, session)
    for minutes in (-1, 181 * 24 * 60):
        body = {"audience": "all", "delay_minutes": minutes}
        assert (await client.post("/api/followups", json=body, headers=PANEL)).status_code == 400


async def test_sales_lanes_appear_with_first_tariff(client, session):
    await _login(client, session)
    lanes = (await client.get("/api/followups")).json()["audiences"]
    assert [lane["value"] for lane in lanes] == ["all"]
    await _tariff(session, "calc", ["file:1"])
    await session.commit()
    lanes = (await client.get("/api/followups")).json()["audiences"]
    assert [lane["value"] for lane in lanes] == ["all", "started", "abandoned_pay"]


async def test_person_card_shows_where_they_are(client, session, chain):
    await _login(client, session)
    for minutes, text in ((0, "a"), (60, "b"), (120, "c")):
        await _step(session, minutes, text)
    broken = await _step(session, 1, "d")
    user = await _user(session, age_hours=0.1)
    session.add(BotBlockView(block_key="start", user_id=user.id))
    await chain()
    chain.telegram.answer = REFUSED
    await _shift(session, minutes=2)
    await chain()

    data = (await client.get(f"/api/users/{user.id}")).json()
    assert data["last_message"]["title"] == "Приветствие и тарифы"
    [lane] = data["chain"]["lanes"]
    assert lane["title"] == "Всем, кто запустил бота"
    assert [step["state"] for step in lane["steps"]] == ["sent", "failed", "next", "waiting"]
    planned = datetime.fromisoformat(lane["steps"][2]["at"])
    assert timedelta(minutes=30) < planned - datetime.now(timezone.utc) < timedelta(minutes=70)
    assert data["chain"]["problem"] == ""

    chain.telegram.answer = OK
    path = f"/api/users/{user.id}/followups/{broken.id}/retry"
    assert (await client.post(path, headers=PANEL)).status_code == 200
    await chain()
    data = (await client.get(f"/api/users/{user.id}")).json()
    assert data["chain"]["lanes"][0]["steps"][1]["state"] == "sent"

    await cfg.set_value(session, "followups_enabled", "0")
    await session.commit()
    data = (await client.get(f"/api/users/{user.id}")).json()
    assert "выключены" in data["chain"]["problem"]


async def test_block_of_the_step_is_still_a_block(session):
    step = await _step(session, 5, "привет")
    block = await session.get(BotBlock, step.block_key)
    assert [button["kind"] for button in block.buttons] == ["stop"]
