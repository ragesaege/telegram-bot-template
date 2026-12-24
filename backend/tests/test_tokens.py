"""Баланс токенов: покупка, повторная покупка, трата, возвраты, панель."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.enums import GenerationStatus, PaymentStatus, TokenReason
from app.models import BotUser, Generation, Job, Payment, Tariff, TokenEntry
from app.services import alerts, payments, tokens
from tests.test_bot_flow import (  # noqa: F401 — фикстуры бота
    MASTER,
    _tariff,
    bot,
    dispatcher,
    incoming,
    paid_yookassa,
    pressed,
)
from tests.test_ai import owner  # noqa: F401
from tests.test_panel import PANEL
from tests.test_web_checkout import _fresh_limits, _open, _pay  # noqa: F401

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    async def silent(*args, **kwargs):
        sent.append(args[0])

    sent: list[str] = []
    monkeypatch.setattr(alerts, "notify", silent)
    return sent


async def _person(session, count: int = 0) -> BotUser:
    user = BotUser(id=MASTER, first_name="Анна", tokens=count)
    session.add(user)
    await session.commit()
    return user


async def _pack(session, **kwargs) -> Tariff:
    return await _tariff(session, **{"code": "pack", "title": "Старт", "grants": [], "tokens": 10, **kwargs})


async def _paid(session, tariff, number: int = 1) -> Payment:
    payment = Payment(
        user_id=MASTER, tariff_id=tariff.id, tariff_code=tariff.code, tariff_title=tariff.title,
        tokens=tariff.tokens, amount=Decimal("2490"), idempotence_key=f"k{number}",
        provider_payment_id=f"p{number}", status=PaymentStatus.pending,
    )
    session.add(payment)
    await session.commit()
    return payment


def _answer(payment, refunded: str | None = None) -> dict:
    answer = {
        "id": payment.provider_payment_id, "status": "succeeded", "paid": True,
        "amount": {"value": "2490.00", "currency": "RUB"},
        "metadata": {"payment_id": str(payment.id), "tariff_code": payment.tariff_code},
    }
    if refunded:
        answer["refunded_amount"] = {"value": refunded, "currency": "RUB"}
    return answer


async def _generation(session, status=GenerationStatus.done) -> int:
    row = Generation(user_id=MASTER, chat_id=MASTER, scenario="room", status=status, cost_usd=0)
    session.add(row)
    await session.commit()
    return row.id


def test_words():
    assert [tokens.label(n) for n in (0, 1, 2, 5, 11, 12, 21, 104, 1500)] == [
        "0 токенов", "1 токен", "2 токена", "5 токенов", "11 токенов", "12 токенов",
        "21 токен", "104 токена", "1 500 токенов",
    ]


async def test_pack_can_be_bought_again(session, client, dispatcher, bot, paid_yookassa):  # noqa: F811
    tariff = await _pack(session)
    course = await _tariff(session)
    await _person(session)
    page = (await _open(client, tariff)).json()
    assert page["owned"] is False
    assert [p["subtitle"] for p in page["tariffs"] if p["id"] == tariff.id] == ["На баланс: 10 токенов"]
    assert (await _pay(client, page, tariff)).status_code == 200
    first = (await session.scalars(select(Payment))).one()
    assert first.tokens == 10
    await payments.apply_state(session, _answer(first) | {"id": first.provider_payment_id})
    await session.commit()
    assert await tokens.balance(session, MASTER) == 10

    # Купленный пакет остаётся на странице, в карточке и в /menu
    page = (await _open(client, tariff)).json()
    assert page["owned"] is False and {p["id"] for p in page["tariffs"]} == {tariff.id, course.id}
    second = await _paid(session, tariff, 2)
    await payments.apply_state(session, _answer(second))
    await session.commit()
    assert await tokens.balance(session, MASTER) == 20
    await dispatcher.feed_update(bot, incoming("/menu"))
    assert "Баланс: 20 токенов" in bot.last_text and "buy:pack" in bot.last_buttons
    await dispatcher.feed_update(bot, pressed("buy:pack"))
    assert "На баланс: 10 токенов" in bot.last_text


async def test_repeated_notification_credits_once(session, engine):
    payment = await _paid_with_person(session)
    make = async_sessionmaker(engine, expire_on_commit=False)

    async def notify():
        async with make() as own:
            await payments.apply_state(own, _answer(payment))
            await own.commit()

    await asyncio.gather(*(notify() for _ in range(5)))
    assert await tokens.balance(session, MASTER) == 10
    assert len((await session.scalars(select(TokenEntry))).all()) == 1


async def _paid_with_person(session, **kwargs) -> Payment:
    await _person(session)
    return await _paid(session, await _pack(session, **kwargs))


async def test_buyer_gets_what_was_on_sale(session):
    """Пакет уменьшили между счётом и оплатой: человек платил за прежний."""
    payment = await _paid_with_person(session)
    tariff = await session.get(Tariff, payment.tariff_id)
    tariff.tokens = 1
    await session.commit()
    await payments.apply_state(session, _answer(payment))
    assert await tokens.balance(session, MASTER) == 10


@pytest.mark.parametrize("spent", [0, 7])
async def test_refund_takes_back_what_is_left(session, _quiet, spent):
    payment = await _paid_with_person(session)
    await payments.apply_state(session, _answer(payment))
    if spent:
        assert await tokens.spend(session, MASTER, spent, await _generation(session))
    await session.commit()
    for _ in range(2):
        await payments.apply_state(session, _answer(payment, "2490.00"))
    await session.commit()
    assert await tokens.balance(session, MASTER) == 0
    text = next(line for line in _quiet if "Возврат" in line)
    assert f"списано {tokens.label(10 - spent)} из 10" in text
    assert ("потрачены" in text) is bool(spent)


async def test_partial_refund_keeps_tokens(session):
    payment = await _paid_with_person(session)
    await payments.apply_state(session, _answer(payment, "100.00"))
    await session.commit()
    assert await tokens.balance(session, MASTER) == 10


async def test_spend_never_goes_below_zero(session, engine):
    await _person(session, 5)
    ids = [await _generation(session) for _ in range(6)]
    make = async_sessionmaker(engine, expire_on_commit=False)

    async def spend(number):
        async with make() as own:
            done = await tokens.spend(own, MASTER, 2, number)
            await own.commit()
            return done

    results = await asyncio.gather(*(spend(number) for number in ids))
    assert sorted(results) == [False] * 4 + [True] * 2
    assert await tokens.balance(session, MASTER) == 1


async def test_failure_returns_tokens_once(session):
    await _person(session, 5)
    number = await _generation(session)
    assert await tokens.spend(session, MASTER, 3, number)
    assert await tokens.spend(session, MASTER, 3, number)  # повтор не списывает второй раз
    assert await tokens.balance(session, MASTER) == 2
    assert [await tokens.give_back(session, number) for _ in range(2)] == [3, 0]
    assert await tokens.balance(session, MASTER) == 5
    # Бесплатное не списывает и не возвращает
    free = await _generation(session)
    assert await tokens.spend(session, MASTER, 0, free) and await tokens.give_back(session, free) == 0


async def test_panel_tariff_with_tokens(session, client, owner):  # noqa: F811
    empty = {"title": "Пакет", "price": "500", "grants": []}
    assert (await client.post("/api/products", json=empty, headers=PANEL)).status_code == 400
    assert (await client.post("/api/products", json=empty | {"tokens": -1}, headers=PANEL)).status_code == 422
    made = await client.post("/api/products", json=empty | {"tokens": 50}, headers=PANEL)
    assert made.status_code == 201, made.text
    url = f"/api/products/{made.json()['id']}"
    assert (await client.patch(url, json={"is_active": True}, headers=PANEL)).status_code == 200
    row = (await client.get("/api/products", headers=PANEL)).json()["products"][0]
    assert row["tokens"] == 50 and row["grants_labels"] == ["50 токенов"]
    # Без токенов и без доступов тариф ничего не продаёт
    assert (await client.patch(url, json={"tokens": 0}, headers=PANEL)).status_code == 400
    assert (await client.get("/api/overview", headers=PANEL)).status_code == 200


async def test_panel_gives_and_takes_tokens(session, client, owner):  # noqa: F811
    await _person(session)
    url = f"/api/users/{MASTER}/tokens"
    assert (await client.post(url, json={"delta": 0}, headers=PANEL)).status_code == 400
    assert "0 токенов" in (await client.post(url, json={"delta": -1}, headers=PANEL)).json()["detail"]
    assert (await client.post(url, json={"delta": 5, "note": "подарок"}, headers=PANEL)).status_code == 200
    assert (await client.post(url, json={"delta": -2}, headers=PANEL)).status_code == 200
    card = (await client.get(f"/api/users/{MASTER}", headers=PANEL)).json()["tokens"]
    assert card["balance"] == 3
    assert [(i["delta"], i["note"]) for i in card["history"]] == [(-2, None), (5, "подарок")]
    # Сообщение уходит только о начислении
    jobs = (await session.scalars(select(Job))).all()
    assert [job.payload for job in jobs] == [{"user_id": MASTER, "tokens": 5}]
    entry = (await session.scalars(select(TokenEntry).where(TokenEntry.delta == 5))).one()
    assert entry.reason is TokenReason.manual and entry.admin_id


async def test_gift_and_payment_messages(session, bot):  # noqa: F811
    from app.services import jobs
    from app.services.sender import Sender

    payment = await _paid_with_person(session, title="Пакет «Старт»")
    await payments.apply_state(session, _answer(payment))
    await session.commit()
    sender = Sender(bot, rate_per_second=1000)
    await jobs._notify_payment(session, bot, sender, {"payment_id": payment.id})
    assert "Старт" in bot.last_text and "Баланс: 10 токенов" in bot.last_text
    await jobs._grant_access(session, bot, sender, {"user_id": MASTER, "tokens": 2})
    assert "Вам начислено: 2 токена" in bot.last_text
