"""Фоновая работа: напоминания и чистка.

Проверка платежей и досоздание ссылок на каналы живут в jobs.py и здесь
не повторяются: они уже работают и проверены на живых оплатах. Здесь —
то, чего там нет:

    напоминания       цепочки сообщений по времени (followups.py)
    чистка сессий     закончившиеся сессии и приглашения панели
    чистка рассылок   записи об отправленных сообщениях старше трёх суток:
                      удалить их у получателей Telegram всё равно уже
                      не даст

Каждый шаг завёрнут отдельно: сломавшаяся чистка не имеет права
остановить напоминания, и наоборот.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from aiogram import Bot
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models import BroadcastMessage, Generation
from app.services import alerts, followups
from app.services import settings_service as cfg
from app.services.sender import Sender

log = logging.getLogger(__name__)

# Сколько держим записи об отправленных рассылках. Telegram даёт удалить
# сообщение бота 48 часов, сутки сверху — запас на часовые пояса.
BROADCAST_KEEP_DAYS = 3

# Дольше двух месяцев слова из просьб не нужны даже для разбора жалоб
GENERATIONS_KEEP_DAYS = 62

# Как часто смотреть, кому подошла очередь напоминания. Минута: задержки
# задаются в минутах, а запрос дешёвый.
FOLLOWUPS_TICK_SECONDS = 60

# Чистка раз в час: спешить ей некуда.
PURGE_EVERY_SECONDS = 3600


async def purge_broadcast_messages(session_factory: async_sessionmaker) -> int:
    cutoff = cfg.now_local() - timedelta(days=BROADCAST_KEEP_DAYS)
    async with session_factory() as session:
        result = await session.execute(
            delete(BroadcastMessage).where(BroadcastMessage.created_at < cutoff)
        )
        await session.commit()
    return result.rowcount or 0


async def purge_admin_sessions(session_factory: async_sessionmaker) -> int:
    from app.admin_auth import service as admin_auth

    async with session_factory() as session:
        purged = await admin_auth.purge(session)
        await session.commit()
    return purged


async def purge_generations(session_factory: async_sessionmaker) -> int:
    """Слова людей вечно не храним. Сами строки остаются: по ним считаются
    бесплатные попытки."""
    cutoff = cfg.now_local() - timedelta(days=GENERATIONS_KEEP_DAYS)
    async with session_factory() as session:
        result = await session.execute(
            update(Generation)
            .where(Generation.created_at < cutoff, Generation.words != "")
            .values(words="")
        )
        await session.commit()
    return result.rowcount or 0


async def loop(bot: Bot, session_factory: async_sessionmaker, sender: Sender) -> None:
    """Бесконечный цикл. Запускается вместе с ботом."""
    since_purge = 0
    log.info("Напоминания и чистка запущены: тик %s c", FOLLOWUPS_TICK_SECONDS)

    while True:
        try:
            await asyncio.sleep(FOLLOWUPS_TICK_SECONDS)
            since_purge += FOLLOWUPS_TICK_SECONDS

            try:
                await followups.run_once(bot, session_factory, sender=sender)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("Сбой в цепочке напоминаний")
                await alerts.failure("цепочка напоминаний", exc, bot=bot)

            if since_purge < PURGE_EVERY_SECONDS:
                continue
            since_purge = 0

            for title, job in (
                ("сессий панели", purge_admin_sessions),
                ("записей о рассылках", purge_broadcast_messages),
                ("просьб о картинках", purge_generations),
            ):
                try:
                    removed = await job(session_factory)
                    if removed:
                        log.info("Очищено %s: %s", title, removed)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    log.exception("Сбой чистки %s", title)

        except asyncio.CancelledError:
            log.info("Напоминания и чистка остановлены")
            raise
        except Exception:  # noqa: BLE001
            log.exception("Ошибка в цикле обслуживания, продолжаем работу")
