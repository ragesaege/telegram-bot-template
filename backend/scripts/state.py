"""Что подключено и работает: для ops/server.sh status.

    python -m scripts.state

Ни токенов, ни ключей не печатает. Код выхода 1, если что-то сломано;
«не подключено» поломкой не считается.
"""

from __future__ import annotations

import asyncio

from app import crypto
from app.admin_auth import oidc
from app.api.routers.integrations import _running
from app.api.routers.onboarding import _channel
from app.config import settings
from app.db import dispose_engine, get_session
from app.services import ai, bot_connection, payment_setup, runtime

MARKS = {"ok": "✓", "setup": "!", "error": "✗", "off": "–"}
WORDS = {"ok": "работает", "setup": "нужна настройка", "error": "ошибка", "off": "не подключено"}


async def _bot(session) -> tuple[str, str]:
    problem = runtime.problems.get("bot_token")
    if problem:
        return "error", problem
    if not settings.bot_token:
        return "off", ""
    status = await runtime.get_status(session, bot_connection.STATUS)
    if status is not None and status.ok is False:
        return "error", status.detail
    if not await _running(session):
        return "error", f"@{settings.bot_username} подключён, но не отвечает. Журнал: logs bot"
    return "ok", f"@{settings.bot_username}"


async def collect() -> list[tuple[str, str, str]]:
    async with get_session() as session:
        await runtime.load(session)
        key = crypto.ready()
        rows = [
            ("Ключ шифрования", "error" if key else "ok", key or ""),
            ("Бот", *await _bot(session)),
        ]
        login = oidc.configured()
        rows.append(("Вход в панель через Telegram", "off" if login else "ok", login or ""))
        for title, state in (
            ("Приём платежей", await payment_setup.state(session)),
            ("Закрытый канал", await _channel(session)),
            ("Нейросеть", await ai.state(session)),
        ):
            rows.append((title, state["state"], state.get("detail") or ""))
    return rows


async def main() -> int:
    try:
        rows = await collect()
    finally:
        await dispose_engine()
    for title, state, detail in rows:
        print(f"  {MARKS[state]} {title}: {WORDS[state]}{f'. {detail}' if detail else ''}")
    return 1 if any(state == "error" for _, state, _ in rows) else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
