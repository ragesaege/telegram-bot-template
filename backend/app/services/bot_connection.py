"""Подключение бота: проверить токен, сохранить, сменить, отключить."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

from aiogram.exceptions import (
    AiogramError,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramUnauthorizedError,
)
from aiogram.utils.token import TokenValidationError, validate_token
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import BotMedia, Channel, ProductFile
from app.services import runtime
from app.telegram_api import make_bot

log = logging.getLogger(__name__)

STATUS = "bot"
# Отдельная запись: сюда бот отмечается сам, пока работает
ALIVE = "bot_process"

TOKEN_REFUSED = (
    "Telegram не принял токен. Скопируйте его в BotFather ещё раз: "
    "/mybots → ваш бот → API Token."
)
NO_WEBHOOK = (
    "Бот запущен, но Telegram пока не приносит ему сообщения. Повторяем сами. "
    "Если это длится больше 10 минут, попросите Codex посмотреть журнал бота."
)
TIMEOUT = 15


class ConnectionProblem(Exception):
    """Проверка не прошла. Текст показываем владельцу как есть."""


@dataclass(frozen=True, slots=True)
class BotInfo:
    id: int
    name: str
    username: str
    # Адрес, куда Telegram сейчас отдаёт сообщения этого бота
    webhook: str


def token_bot_id(token: str) -> int | None:
    head = token.split(":", 1)[0]
    return int(head) if head.isdigit() else None


async def probe(token: str, api_url: str | None = None) -> BotInfo:
    """Спросить у Telegram, чей это токен. Ничего не меняет."""
    try:
        validate_token(token)
    except TokenValidationError:
        raise ConnectionProblem(
            "Это не похоже на токен. Он выглядит так: 1234567890:AAE… — "
            "скопируйте строку из BotFather целиком."
        ) from None

    bot = make_bot(token, api_url)
    try:
        async with asyncio.timeout(TIMEOUT):
            me = await bot.get_me()
            hook = await bot.get_webhook_info()
    except (TelegramUnauthorizedError, TelegramNotFound):
        raise ConnectionProblem(TOKEN_REFUSED) from None
    except (TelegramNetworkError, TimeoutError):
        raise ConnectionProblem(
            "Сервер не смог связаться с Telegram, поэтому токен не проверен. "
            "Повторите через минуту. Если не поможет, попросите Codex "
            "проверить связь сервера с Telegram."
        ) from None
    except AiogramError as error:
        # Сюда же попадает переходник, который отвечает страницей, а не Telegram
        log.warning("Проверка бота: Telegram ответил %s", type(error).__name__)
        raise ConnectionProblem("Telegram ответил ошибкой. Повторите через минуту.") from None
    finally:
        await bot.session.close()
    return BotInfo(me.id, me.full_name, me.username or "", hook.url or "")


def is_foreign_webhook(url: str) -> bool:
    """Сообщения бота уже забирает другая программа."""
    own = settings.admin_public_url
    return bool(url) and not (own and url.startswith(f"{own}/"))


def clean_login_secret(value: str) -> str:
    """Client Secret входа через Telegram. С токеном его путают чаще всего."""
    value = value.strip()
    if ":" in value:
        raise ConnectionProblem(
            "Это токен бота, а нужен Client Secret: он в BotFather, раздел Login Widget."
        )
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,}", value):
        raise ConnectionProblem("Не похоже на Client Secret. Скопируйте его из BotFather целиком.")
    return value


async def connect(session: AsyncSession, token: str, info: BotInfo) -> None:
    """Сохранить проверенный токен. Фиксирует вызывающий."""
    old_id = token_bot_id(settings.bot_token)
    await runtime.save(session, bot_token=token, bot_username=info.username)
    if old_id is not None and old_id != info.id:
        await _forget_old_bot(session)
        # Вход в панель выдан прежнему боту: с новым его секрет не работает
        await runtime.save(session, telegram_login_client_secret="", telegram_login_client_id="")
    await mark_checked(session, info)


async def mark_checked(session: AsyncSession, info: BotInfo) -> None:
    await runtime.set_status(
        session, STATUS, ok=True, data={"id": info.id, "name": info.name, "username": info.username}
    )


async def _forget_old_bot(session: AsyncSession) -> None:
    """Убрать то, что действует только у прежнего бота.

    file_id у каждого бота свои: по чужому Telegram отвечает ошибкой, а
    сам файл лежит в базе и загрузится заново. Ссылки в каналы выпускал
    и заявки по ним одобрял прежний бот.
    """
    await session.execute(update(BotMedia).values(file_id=None))
    await session.execute(update(ProductFile).values(file_id=None))
    await session.execute(update(Channel).values(bot_is_admin=False, invite_url=None))


async def release(token: str, api_url: str | None = None) -> None:
    """Снять вебхук с отключённого бота, чтобы Telegram не слал его сюда."""
    if not token:
        return
    try:
        bot = make_bot(token, api_url)
    except TokenValidationError:
        return
    try:
        async with asyncio.timeout(TIMEOUT):
            await bot.delete_webhook()
    except (AiogramError, TimeoutError) as error:
        log.info("Вебхук прежнего бота не снят: %s", type(error).__name__)
    finally:
        await bot.session.close()
