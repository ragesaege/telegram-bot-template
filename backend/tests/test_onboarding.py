"""«Начало работы»: шаги отмечаются по делу, а не по нажатию."""

from __future__ import annotations

import pytest

from app.admin_auth.models import AdminRole
from app.models import Channel
from app.services import bot_connection, runtime
from tests.test_bot_flow import MASTER, dispatcher, incoming  # noqa: F401
from tests.test_connections import FIRST, telegram  # noqa: F401
from tests.test_funnel import _publish, bot  # noqa: F401
from tests.test_panel import PANEL, _login

pytestmark = pytest.mark.anyio


async def _state(client) -> dict:
    response = await client.get("/api/onboarding")
    assert response.status_code == 200, response.text
    return response.json()


def _done(state) -> list[str]:
    return [step["key"] for step in state["steps"] if step["done"]]


async def test_steps_follow_real_state(client, session, telegram, dispatcher, bot):  # noqa: F811
    await _login(client, session, telegram_id=MASTER)
    state = await _state(client)
    assert [step["key"] for step in state["steps"]] == ["bot", "about", "greeting", "check"]
    assert _done(state) == [] and not state["finished"]
    assert state["about"] == {"project_name": "Мой бот", "support_contact": ""}
    assert state["greeting"]["text"]

    # Токен сохранён, но процесс бота ещё не поднялся: шаг не закрыт
    await client.post("/api/integrations/bot", json={"token": FIRST}, headers=PANEL)
    state = await _state(client)
    assert state["bot"]["connected"] and not state["bot"]["running"] and _done(state) == []
    await runtime.set_status(
        session, bot_connection.ALIVE, ok=True, data={"fingerprint": runtime.bot_fingerprint()}
    )
    await session.commit()
    assert _done(await _state(client)) == ["bot"]

    await client.post(
        "/api/settings/save",
        json={"values": {"project_name": "Школа рисования", "support_contact": "@help_school"}},
        headers=PANEL,
    )
    assert _done(await _state(client)) == ["bot", "about"]

    # /start до публикации — это ещё не проверка
    await dispatcher.feed_update(bot, incoming("/start"))
    assert "check" not in _done(await _state(client))
    await _publish(client)
    assert _done(await _state(client)) == ["bot", "about", "greeting"]
    await dispatcher.feed_update(bot, incoming("/start"))
    state = await _state(client)
    assert state["finished"] is True


async def test_postpone_is_remembered(client, session):
    await _login(client, session)
    assert (await _state(client))["later"] is False
    assert (await client.post("/api/onboarding/later", headers=PANEL)).status_code == 200
    assert (await _state(client))["later"] is True


async def test_only_owner_sees_the_wizard(client, session):
    await _login(client, session, role=AdminRole.admin)
    assert (await client.get("/api/onboarding")).status_code == 403


@pytest.mark.parametrize(
    ("channels", "state"),
    [
        ([], "off"),
        ([{"bot_is_admin": False}], "error"),
        ([{"bot_is_admin": True}], "setup"),
        (
            [
                {"bot_is_admin": True, "is_active": True, "invite_url": "https://t.me/+a"}
            ],
            "ok",
        ),
    ],
)
async def test_channel_card(client, session, channels, state):
    await _login(client, session)
    for number, fields in enumerate(channels):
        session.add(Channel(chat_id=-100500 - number, title=f"Канал {number}", **fields))
    await session.commit()
    card = (await _state(client))["channel"]
    assert card["state"] == state
    assert bool(card["detail"]) == (state in ("error", "setup"))


async def test_panel_carries_its_own_name(client, session):
    assert (await client.get("/api/auth/options")).json()["project_name"] == "Мой бот"
    await _login(client, session)
    await client.post(
        "/api/settings/save", json={"values": {"project_name": "Школа рисования"}}, headers=PANEL
    )
    assert (await client.get("/api/auth/me")).json()["project_name"] == "Школа рисования"
    assert (await client.get("/api/auth/options")).json()["project_name"] == "Школа рисования"


async def test_no_payment_warnings_until_something_is_sold(client, session):
    await _login(client, session)
    warnings = (await client.get("/api/overview/warnings")).json()["warnings"]
    text = " ".join(item["text"] for item in warnings).lower()
    assert "платёжн" not in text and "оферт" not in text
