"""Приём ссылки-приглашения в боте: /start adm_<ключ>.

Подключать к диспетчеру ПЕРВЫМ — до обработчика обычного /start,
иначе ключ приглашения примут за метку рекламного источника.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import Message

from app.admin_auth import config, service
from app.db import session_factory

log = logging.getLogger(__name__)
router = Router(name="admin_auth")


@router.message(CommandStart(deep_link=True), F.text.contains(f" {service.INVITE_PREFIX}"))
async def accept(message: Message, command: CommandObject) -> None:
    token = (command.args or "").removeprefix(service.INVITE_PREFIX)
    person = message.from_user
    name = " ".join(filter(None, [person.first_name, person.last_name])).strip()

    async with session_factory() as session:
        try:
            account = await service.accept_invite(
                session, token, telegram_id=person.id, name=name, nick=person.username
            )
            await session.commit()
        except service.AccessError as error:
            await session.rollback()
            await message.answer(f"🔒 {error}")
            return

    await message.answer(
        f"✅ Доступ в панель управления выдан: <b>{account.role.label}</b>.\n\n"
        "Входите кнопкой «Войти через Telegram» на странице панели"
        + (f": {config.PANEL_URL}" if config.PANEL_URL else ".")
    )
