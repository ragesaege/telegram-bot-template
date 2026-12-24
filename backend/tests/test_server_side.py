"""То, на что опирается установщик: остановка бота без потерь и отчёт status."""

from __future__ import annotations

import asyncio

import aiohttp
import pytest
from aiogram import Bot, Dispatcher
from aiohttp.test_utils import unused_port

from app import crypto
from app.bot import main as bot_main
from app.config import settings
from app.services import bot_connection, runtime
from scripts import state

TOKEN = "1111111111:AAHfirst-token-for-tests-only-not-real1"


async def test_webhook_finishes_what_it_started(monkeypatch):
    """Telegram уже получил «принято» и второй раз сообщение не пришлёт."""
    port = unused_port()
    monkeypatch.setattr(settings, "telegram_webhook_port", port)
    monkeypatch.setattr(settings, "telegram_webhook_secret", "s" * 20)
    monkeypatch.setattr(settings, "admin_public_url", "https://panel.example.ru")
    begun, finished = asyncio.Event(), []
    dispatcher = Dispatcher()

    @dispatcher.message()
    async def slow(message):
        begun.set()
        await asyncio.sleep(0.5)
        finished.append(message.text)

    bot = Bot(TOKEN)

    async def set_webhook(*_args, **_kwargs):
        return True

    monkeypatch.setattr(Bot, "set_webhook", set_webhook)
    serving = asyncio.create_task(bot_main._serve_webhook(bot, dispatcher))
    update = {"update_id": 1, "message": {
        "message_id": 1, "date": 0, "text": "привет",
        "chat": {"id": 7, "type": "private"}, "from": {"id": 7, "is_bot": False, "first_name": "А"},
    }}
    async with aiohttp.ClientSession() as http:
        for _ in range(50):
            try:
                answer = await http.post(
                    f"http://127.0.0.1:{port}{settings.tg_webhook_path}", json=update,
                    headers={"X-Telegram-Bot-Api-Secret-Token": "s" * 20},
                )
                break
            except aiohttp.ClientConnectorError:
                await asyncio.sleep(0.05)
        assert answer.status == 200
    await asyncio.wait_for(begun.wait(), 5)
    serving.cancel()
    with pytest.raises(asyncio.CancelledError):
        await serving
    assert finished == ["привет"]


async def test_stop_request_ends_the_bot_quietly(monkeypatch):
    """Остановка контейнера не должна выглядеть в журнале как падение."""
    closed = []

    async def work():
        try:
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    monkeypatch.setattr(bot_main, "_work", work)
    monkeypatch.setattr(bot_main.logs, "setup", lambda: None)
    task = asyncio.create_task(bot_main.main())
    await asyncio.sleep(0.05)
    task.cancel()
    await task
    assert closed == [True]


@pytest.fixture
def _own_settings(monkeypatch):
    monkeypatch.setattr(settings, "secrets_key", crypto.new_key_line())
    monkeypatch.setattr(settings, "secrets_key_file", "")
    before = {name: getattr(settings, name) for name in runtime.FIELDS}
    yield
    for name, value in before.items():
        setattr(settings, name, value)
    runtime.problems.clear()


async def test_status_report_has_no_secrets(session, _own_settings, capsys, monkeypatch):
    async def keep():
        return None

    monkeypatch.setattr(state, "dispose_engine", keep)
    monkeypatch.setitem(runtime._base, "bot_token", "")
    assert await state.main() == 0  # ничего не подключено, и это не поломка
    assert "– Бот: не подключено" in capsys.readouterr().out

    info = bot_connection.BotInfo(1111111111, "Бот", "my_bot", "")
    await bot_connection.connect(session, TOKEN, info)
    await session.commit()
    assert await state.main() == 1  # подключён, но процесс не отмечался
    await runtime.set_status(
        session, bot_connection.ALIVE, ok=True, data={"fingerprint": runtime.bot_fingerprint()}
    )
    await session.commit()
    assert await state.main() == 0
    text = capsys.readouterr().out
    assert "✓ Бот: работает. @my_bot" in text and TOKEN not in text and TOKEN[:14] not in text

    monkeypatch.setattr(settings, "secrets_key", crypto.new_key_line())
    assert await state.main() == 1  # ключ шифрования чужой
    assert "✗ Бот: ошибка" in capsys.readouterr().out
