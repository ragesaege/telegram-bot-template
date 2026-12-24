"""Черновик и публикация сообщений бота.

Главное обещание панели: пока владелец не нажал «Опубликовать»,
подписчики видят прежнюю версию. Проверяем со стороны бота, а не по
тому, что лежит в базе.
"""

from __future__ import annotations

import pytest
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage, SendPhoto
from sqlalchemy import func, select

from app.admin_auth.models import AdminRole
from app.config import settings
from app.models import AppSetting, BotBlock, BotBlockView, BotMedia, BotUser, FollowupStep
from app.services import bot_blocks, followups, preview
from tests.test_bot_flow import MASTER, dispatcher, incoming, pressed  # noqa: F401
from tests.test_funnel import (  # noqa: F401
    _blocks,
    _buttons,
    _last_with_markup,
    _new_block,
    _patch,
    _publish,
    _upload,
    bot,
)
from tests.test_panel import PANEL, _login

pytestmark = pytest.mark.anyio


async def _state(client) -> dict:
    return (await client.get("/api/funnel", headers=PANEL)).json()


async def _greeting(dispatcher, bot) -> str:  # noqa: F811
    await dispatcher.feed_update(bot, incoming("/start"))
    return bot.last_text


# ---------------------------------------------------------------------------
#  Подписчик
# ---------------------------------------------------------------------------


async def test_fresh_bot_answers_and_shows_how_buttons_work(client, session, dispatcher, bot):  # noqa: F811
    await _login(client, session)
    state = await _state(client)
    assert state["changes"] == 0
    assert {block["status"] for block in state["blocks"]} == {"published"}

    assert "Здравствуйте, Мастер!" in await _greeting(dispatcher, bot)
    assert _buttons(_last_with_markup(bot)) == [("Подробнее", "blk:m_example")]
    await dispatcher.feed_update(bot, pressed("blk:m_example"))
    assert "Что здесь будет" in bot.last_text


async def test_example_is_not_added_to_a_working_bot(session):
    session.add(BotBlock(key="help", system=True, title="Справка", text="Моя", buttons=[], fragments={}))
    await session.flush()
    await bot_blocks.ensure_defaults(session)
    assert await session.get(BotBlock, "m_example") is None
    assert (await session.get(BotBlock, "start")).buttons == []


async def test_draft_stays_in_panel_until_published(client, session, dispatcher, bot):  # noqa: F811
    await _login(client, session)
    before = await _greeting(dispatcher, bot)

    answer = await _patch(client, "start", text="Новое приветствие")
    assert "черновик" in answer.json()["message"]
    key = await _new_block(client, source="start")
    await _patch(client, key, text="Скоро", command="/soon")

    assert await _greeting(dispatcher, bot) == before
    assert _buttons(_last_with_markup(bot)) == [("Подробнее", "blk:m_example")]
    said = len(bot.texts)
    await dispatcher.feed_update(bot, incoming("/soon"))
    assert len(bot.texts) == said
    # Подделанное нажатие черновик тоже не открывает
    await dispatcher.feed_update(bot, pressed(f"blk:{key}"))
    assert bot.last_text == before

    state = await _state(client)
    statuses = {block["key"]: block["status"] for block in state["blocks"]}
    assert (statuses["start"], statuses[key], state["changes"]) == ("changed", "new", 2)

    await _publish(client)
    assert (await _state(client))["changes"] == 0
    assert await _greeting(dispatcher, bot) == "Новое приветствие"
    await dispatcher.feed_update(bot, incoming("/soon"))
    assert bot.last_text == "Скоро"


async def test_renaming_a_card_is_not_a_change(client, session):
    await _login(client, session)
    await _blocks(client)
    await _patch(client, "m_example", title="Просто название")
    state = await _state(client)
    assert state["changes"] == 0


async def test_returning_the_text_back_clears_the_mark(client, session):
    await _login(client, session)
    text = (await _blocks(client))["start"]["text"]
    await _patch(client, "start", text="Другое")
    assert (await _state(client))["changes"] == 1
    await _patch(client, "start", text=text)
    assert (await _state(client))["changes"] == 0


async def test_deleted_block_works_until_published(client, session, dispatcher, bot):  # noqa: F811
    await _login(client, session)
    await _blocks(client)
    await client.delete("/api/funnel/blocks/m_example", headers=PANEL)

    assert "m_example" not in await _blocks(client)
    assert (await _patch(client, "m_example", text="?")).status_code == 404
    await _greeting(dispatcher, bot)
    assert _buttons(_last_with_markup(bot)) == [("Подробнее", "blk:m_example")]

    await _publish(client)
    session.expire_all()
    assert await session.get(BotBlock, "m_example") is None
    await dispatcher.feed_update(bot, incoming("/start"))
    assert _buttons(bot.calls[-1]) == []


async def test_discard_returns_everything(client, session, dispatcher, bot):  # noqa: F811
    await _login(client, session)
    await _blocks(client)
    first = await _new_block(client)
    await _patch(client, first, text="Первый", command="/one")
    await _publish(client)
    before = await _blocks(client)

    # Команда переехала к новому блоку, старый удалён, приветствие другое
    await client.delete(f"/api/funnel/blocks/{first}", headers=PANEL)
    second = await _new_block(client, source="start")
    assert (await _patch(client, second, command="/one")).status_code == 200
    await _patch(client, "start", text="Другое")

    response = await client.post("/api/funnel/discard", headers=PANEL)
    assert response.status_code == 200, response.text
    assert await _blocks(client) == before
    assert (await _state(client))["changes"] == 0
    await dispatcher.feed_update(bot, incoming("/one"))
    assert bot.last_text == "Первый"


async def test_files_live_while_someone_needs_them(client, session, dispatcher, bot):  # noqa: F811
    await _login(client, session)
    await _blocks(client)

    async def files() -> int:
        return await session.scalar(select(func.count()).select_from(BotMedia))

    await _upload(client, "m_example")
    await _publish(client)
    await _upload(client, "m_example", name="new.png")
    assert await files() == 2  # старый ещё у подписчиков, новый в черновике

    await dispatcher.feed_update(bot, pressed("blk:m_example"))
    assert isinstance(bot.calls[-2], SendPhoto) or isinstance(bot.calls[-1], SendPhoto)

    await _upload(client, "m_example", name="newest.png")
    assert await files() == 2  # заменённый в черновике никому не нужен
    await _publish(client)
    assert await files() == 1

    await client.delete("/api/funnel/blocks/m_example/media", headers=PANEL)
    assert await files() == 1
    await client.post("/api/funnel/discard", headers=PANEL)
    assert (await _blocks(client))["m_example"]["media"]["filename"] == "newest.png"

    await client.delete("/api/funnel/blocks/m_example", headers=PANEL)
    await _publish(client)
    assert await files() == 0


async def test_new_reminder_waits_for_publication(client, session):
    await _login(client, session)
    await _blocks(client)
    created = await client.post(
        "/api/followups", json={"audience": "all", "delay_minutes": 60}, headers=PANEL
    )
    step = await session.get(FollowupStep, created.json()["id"])
    step.is_active = True
    await session.commit()

    async def active() -> list[int]:
        return [item.id for item in await followups.active_steps(session)]

    assert step.id not in await active()
    assert (await client.get("/api/followups")).json()["changes"] == 1
    # Отмена правок воронки чужое напоминание не удаляет
    await client.post("/api/funnel/discard", headers=PANEL)
    assert await session.get(BotBlock, step.block_key) is not None
    await _publish(client)
    assert step.id in await active()


async def test_viewer_cannot_publish(client, session):
    await _login(client, session, role=AdminRole.viewer)
    for path in ("publish", "discard", "blocks/start/test"):
        assert (await client.post(f"/api/funnel/{path}", headers=PANEL)).status_code == 403


# ---------------------------------------------------------------------------
#  Проверка на себе
# ---------------------------------------------------------------------------


@pytest.fixture
def sending(monkeypatch, bot):  # noqa: F811
    monkeypatch.setattr(preview, "make_bot", lambda *a, **k: bot)
    monkeypatch.setattr(settings, "bot_token", "42:test")
    monkeypatch.setattr(settings, "bot_username", "my_bot")
    return bot


async def test_owner_walks_through_the_draft(client, session, dispatcher, sending):  # noqa: F811
    await _login(client, session, telegram_id=MASTER)
    session.add(BotUser(id=MASTER, first_name="Мастер"))
    await session.commit()
    await _blocks(client)
    await _patch(client, "start", text="Черновик для {name}")
    await _patch(client, "m_example", text="Второе сообщение")

    response = await client.post("/api/funnel/blocks/start/test", headers=PANEL)
    assert response.status_code == 200, response.text
    assert isinstance(sending.calls[-1], SendMessage) and sending.calls[-1].chat_id == MASTER
    assert sending.last_text == "Черновик для Мастер"
    assert sending.last_buttons == ["try:m_example"]

    await dispatcher.feed_update(sending, pressed("try:m_example"))
    assert sending.last_text == "Второе сообщение"
    # Проверка на себе в счётчик «видели» не идёт
    assert await session.scalar(select(func.count()).select_from(BotBlockView)) == 0


async def test_stranger_cannot_open_the_draft(client, session, dispatcher, bot):  # noqa: F811
    await _login(client, session)  # владелец — другой человек
    await _blocks(client)
    await _patch(client, "m_example", text="Секретная цена")
    await dispatcher.feed_update(bot, pressed("try:m_example"))
    assert bot.texts == []


async def test_button_to_a_deleted_draft_is_explained(client, session, dispatcher, bot):  # noqa: F811
    await _login(client, session, telegram_id=MASTER)
    await dispatcher.feed_update(bot, pressed("try:m_gone"))
    assert bot.texts == [] and "уже нет" in bot.calls[-1].text


async def test_send_to_self_explains_what_to_do(client, session, sending, monkeypatch):
    await _login(client, session)
    await _blocks(client)

    assert (await client.post("/api/funnel/blocks/invoice/test", headers=PANEL)).status_code == 400

    async def refuse(self, method, request_timeout=None):
        raise TelegramForbiddenError(method=method, message="bot can't initiate conversation")

    monkeypatch.setattr(type(sending), "__call__", refuse)
    response = await client.post("/api/funnel/blocks/start/test", headers=PANEL)
    assert response.status_code == 400
    assert "https://t.me/my_bot" in response.json()["detail"]
    assert "Старт" in response.json()["detail"]

    monkeypatch.setattr(settings, "bot_token", "")
    response = await client.post("/api/funnel/blocks/start/test", headers=PANEL)
    assert response.status_code == 400 and "Подключения" in response.json()["detail"]


# ---------------------------------------------------------------------------


async def test_first_publication_is_remembered_once(client, session):
    await _login(client, session)
    await _blocks(client)
    await _publish(client)
    first = (await session.get(AppSetting, bot_blocks.PUBLISHED_AT)).value
    await _publish(client)
    session.expire_all()
    assert (await session.get(AppSetting, bot_blocks.PUBLISHED_AT)).value == first
