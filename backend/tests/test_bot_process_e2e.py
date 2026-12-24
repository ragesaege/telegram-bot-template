"""Настоящий процесс бота против поддельного Telegram.

Проверяет то, ради чего ученику не нужен терминал: бот запущен без
токена и ждёт; токен сохранили — бот сам начал отвечать; бота сменили —
процесс завершился, чтобы Docker поднял его уже с новым.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
from aiohttp import web

from app import crypto
from app.config import settings
from app.services import bot_connection, runtime

pytestmark = pytest.mark.anyio

BACKEND = Path(__file__).resolve().parents[1]
FIRST = "1111111111:AAHfirst-token-for-tests-only-not-real1"
SECOND = "2222222222:AAHsecond-token-for-tests-only-not-rea2"


class FakeTelegram:
    """Отвечает на то, что спрашивает бот, и запоминает, что он отправил."""

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.updates: list[dict] = []

    async def handle(self, request: web.Request) -> web.Response:
        number = int(request.match_info["token"].split(":")[0])
        method = request.match_info["method"]
        data = dict(await request.post())
        me = {"id": number, "is_bot": True, "first_name": "Бот", "username": f"bot{number}_bot"}
        result: object = True
        if method == "getMe":
            flags = (
                "can_join_groups", "can_read_all_group_messages", "supports_guest_queries",
                "supports_inline_queries", "needs_inline_query_location",
                "can_connect_to_business", "has_main_web_app", "has_topics_enabled",
                "allows_users_to_create_topics", "has_topic_sidebar", "can_manage_bots",
                "supports_join_request_queries",
            )
            result = me | dict.fromkeys(flags, False)
        elif method == "getWebhookInfo":
            result = {"url": "", "has_custom_certificate": False, "pending_update_count": 0}
        elif method == "getUpdates":
            result, self.updates = self.updates, []
            if not result:
                await asyncio.sleep(0.3)
        elif method == "sendMessage":
            self.sent.append(data)
            result = {
                "message_id": len(self.sent), "date": 0, "text": data["text"],
                "chat": {"id": int(data["chat_id"]), "type": "private"}, "from": me,
            }
        return web.json_response({"ok": True, "result": result})

    def write(self, text: str) -> None:
        person = {"id": 77, "is_bot": False, "first_name": "Анна"}
        self.updates.append({
            "update_id": 1,
            "message": {
                "message_id": 1, "date": 0, "text": text, "from": person,
                "chat": {"id": 77, "type": "private", "first_name": "Анна"},
                "entities": [{"type": "bot_command", "offset": 0, "length": len(text)}],
            },
        })


async def _until(check, seconds: float = 25):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.1)


async def test_bot_waits_starts_answers_and_restarts_itself(session, monkeypatch):
    telegram = FakeTelegram()
    app = web.Application()
    app.router.add_route("*", "/bot{token}/{method}", telegram.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    address = f"http://127.0.0.1:{runner.addresses[0][1]}"

    key = crypto.new_key_line()
    before = {name: getattr(settings, name) for name in runtime.FIELDS}
    monkeypatch.setattr(settings, "secrets_key", key)
    monkeypatch.setattr(settings, "secrets_key_file", "")
    monkeypatch.setitem(runtime._base, "telegram_api_url", address)
    settings.telegram_api_url = address
    settings.bot_token = ""

    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "app.bot.main", cwd=BACKEND,
        env={
            **os.environ, "BOT_TOKEN": "", "SECRETS_KEY": key, "SECRETS_KEY_FILE": "",
            "TELEGRAM_API_URL": address, "TELEGRAM_WEBHOOK_SECRET": "", "PYTHONUTF8": "1",
            "OWNER_IDS": "", "ALERT_IDS": "", "POSTGRES_DB": settings.postgres_db,
        },
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    journal: list[str] = []

    async def read() -> None:
        async for line in process.stdout:
            journal.append(line.decode("utf-8", "replace"))

    reading = asyncio.create_task(read())
    try:
        await _until(lambda: any("Жду токен" in line for line in journal))
        assert process.returncode is None

        await bot_connection.connect(session, FIRST, await bot_connection.probe(FIRST))
        await session.commit()
        telegram.write("/start")
        await _until(lambda: telegram.sent)
        assert telegram.sent[0]["chat_id"] == "77"
        assert "Анна" in telegram.sent[0]["text"]

        await runtime.load(session)
        mark = await runtime.get_status(session, bot_connection.ALIVE)
        assert mark.data["fingerprint"] == runtime.bot_fingerprint()

        await bot_connection.connect(session, SECOND, await bot_connection.probe(SECOND))
        await session.commit()
        assert await asyncio.wait_for(process.wait(), 25) == 0
        await reading
        assert not any("AAHfirst" in line or "AAHsecond" in line for line in journal)
    except (TimeoutError, AssertionError):
        print("".join(journal)[-4000:])
        raise
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        reading.cancel()
        await runner.cleanup()
        for name, value in before.items():
            setattr(settings, name, value)


async def test_webhook_is_repeated_until_telegram_accepts(session, monkeypatch):
    """Сбой связи на старте не оставляет бота немым, а панель о нём знает."""
    from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
    from aiogram.methods import SetWebhook

    from app.bot import main

    method = SetWebhook(url="https://panel.example.ru")
    answers = [
        TelegramNetworkError(method=method, message="нет связи"),
        TelegramUnauthorizedError(method=method, message="Unauthorized"),
        True,
    ]
    seen: list[tuple[bool, str]] = []

    class FakeBot:
        async def set_webhook(self, url, **kwargs):
            assert kwargs["drop_pending_updates"] is False
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer

    async def no_wait(_seconds):
        status = await runtime.get_status(session, bot_connection.STATUS)
        seen.append((status.ok, status.detail))

    monkeypatch.setattr(main.asyncio, "sleep", no_wait)
    await main._register_webhook(FakeBot(), main.Dispatcher())
    assert seen == [(False, bot_connection.NO_WEBHOOK), (False, bot_connection.TOKEN_REFUSED)]
    status = await runtime.get_status(session, bot_connection.STATUS)
    assert status.ok is True and status.detail == "" and answers == []
