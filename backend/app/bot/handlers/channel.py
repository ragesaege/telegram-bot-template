"""Закрытый канал: заявки и собственные права бота.

Решение по заявке принимает `services/channels.py`, здесь только приём
апдейтов. Два вида:

  • chat_join_request — человек нажал ссылку и попросился в канал;
  • my_chat_member — что-то изменилось с правами самого бота.

Второй важнее, чем кажется. Бота добавили администратором — канал надо
записать и выпустить ссылку с заявкой. Права отобрали — канал надо
пометить, иначе он останется в составе товара, а заявки одобрять станет
некому, и обнаружится это по жалобе покупателя.
"""

from __future__ import annotations

import logging

from aiogram import Router
from aiogram.types import ChatJoinRequest, ChatMemberUpdated
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import alerts, bot_blocks, channels

log = logging.getLogger(__name__)

router = Router(name="channel")

ADMIN_STATUSES = ("administrator", "creator")


@router.chat_join_request()
async def join_request(request: ChatJoinRequest, session: AsyncSession) -> None:
    result = await channels.decide(session, request.bot, request)
    await session.commit()
    log.info(
        "Заявка от %s в %s: %s", request.from_user.id, request.chat.id, result
    )


@router.my_chat_member()
async def bot_rights_changed(event: ChatMemberUpdated, session: AsyncSession) -> None:
    status = event.new_chat_member.status
    chat = event.chat

    # Личные чаты сюда тоже приходят (человек заблокировал бота) — это
    # не про каналы, и каналом такой чат записывать нельзя.
    if chat.type not in ("channel", "supergroup", "group"):
        return

    if status in ADMIN_STATUSES:
        channel, link_error = await channels.remember(
            event.bot, session, chat, event.new_chat_member
        )
        await session.commit()

        problem = channels.problem_of(channel)
        if problem and channel.missing_rights:
            await alerts.notify(
                f"Канал «{bot_blocks.esc(channel.title)}»: {problem[0]}.\n\n{problem[1]}",
                key=f"channel-rights-{chat.id}-{'-'.join(channel.missing_rights)}",
                bot=event.bot,
                owners=True,
            )
            return

        if link_error:
            # Канал записан, а ссылку выпустить не вышло. Это чинится
            # фоновым повтором, но оператор должен знать: без ссылки
            # канал нельзя включить в продажу.
            log.warning(
                "Канал «%s» записан без ссылки: %s", channel.title, link_error
            )
            await alerts.notify(
                f"Канал «{bot_blocks.esc(channel.title)}» добавлен, но ссылку с заявкой "
                f"выпустить не удалось: {bot_blocks.esc(link_error)}",
                key=f"channel-link-{chat.id}",
                bot=event.bot,
                owners=True,
            )
            return

        log.info(
            "Бот стал администратором канала «%s» (%s), ссылка выпущена. "
            "Включить канал в продажу нужно в панели.",
            channel.title,
            chat.id,
        )
        await alerts.notify(
            f"Бот добавлен администратором в «{bot_blocks.esc(channel.title)}», все права есть. "
            "Включите выдачу в панели, раздел «Каналы».",
            key=f"channel-added-{chat.id}",
            bot=event.bot,
            owners=True,
        )
        return

    existing = await channels.get_by_chat_id(session, chat.id)
    if existing is None:
        return

    await channels.mark_admin_lost(session, existing)
    await session.commit()
    await alerts.notify(
        f"Бот больше не администратор канала «{bot_blocks.esc(existing.title)}». "
        "Впускать покупателей некому, верните права.",
        key=f"channel-lost-{chat.id}",
        bot=event.bot,
        owners=True,
    )
