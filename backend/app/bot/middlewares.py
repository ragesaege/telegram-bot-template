"""Middleware бота: сессия базы, защита от залипания на кнопках, гашение ошибок."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, TelegramObject
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.services import bot_blocks, events
from app.bot.utils import safe_answer

log = logging.getLogger(__name__)


class DbSessionMiddleware(BaseMiddleware):
    """Одна сессия базы на апдейт, гарантированно закрывается."""

    def __init__(self, session_factory: async_sessionmaker) -> None:
        self.session_factory = session_factory

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with self.session_factory() as session:
            data["session"] = session
            return await handler(event, data)


class BroadcastClickMiddleware(BaseMiddleware):
    """Считает нажатия кнопок под рассылками. Стоит после сессии базы."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, CallbackQuery) and event.message is not None:
            await events.log_broadcast_click(
                data["session"], event.from_user.id, event.message.chat.id, event.message.message_id
            )
        return await handler(event, data)


class ThrottleMiddleware(BaseMiddleware):
    """Пауза между нажатиями — только на дорогих действиях.

    Дорогие здесь двух видов. Создание платежа: каждое нажатие заводит
    в ЮKassa новый платёж, и человек видит несколько неоплаченных счетов
    вместо одного. И выпуск ссылки на канал: это запрос к Telegram, а
    тройное нажатие даёт три разные ссылки на один и тот же канал.

    Всё остальное — переходы по разделам, описание тарифа, помощь — не
    стоит ничего и НЕ тормозится. Иначе человек, открывший меню и сразу
    тарифы, упирается в «слишком часто» на ровном месте.
    """

    COSTLY_PREFIXES = ("buy:", "pay:", "channel:", "file:", "ai:")

    def __init__(self, cooldown: float) -> None:
        self.cooldown = cooldown
        self._last: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if self.cooldown <= 0 or not isinstance(event, CallbackQuery):
            return await handler(event, data)

        if not (event.data or "").startswith(self.COSTLY_PREFIXES):
            return await handler(event, data)

        now = time.monotonic()
        user_id = event.from_user.id
        if now - self._last.get(user_id, 0.0) < self.cooldown:
            await safe_answer(event, bot_blocks.peek_fragment("error", "too_fast"))
            return None

        self._last[user_id] = now

        # Словарь не должен расти бесконечно на большой базе
        if len(self._last) > 50_000:
            cutoff = now - self.cooldown * 20
            self._last = {k: v for k, v in self._last.items() if v > cutoff}

        return await handler(event, data)
