"""Единый обработчик сбоев.

Висит на диспетчере, а не на отдельных роутерах: так он ловит ошибку в
любом обработчике, включая те, что добавят завтра.

Человеку показываем короткое объяснение и говорим, что деньги не
потеряются, — это первое, о чём он думает, увидев сбой после оплаты.
Разработчику уходит трейсбек, владельцу — короткое уведомление.
"""

from __future__ import annotations

import logging
import re

from aiogram.types import CallbackQuery, ErrorEvent, Message


from app.bot.utils import safe_answer, safe_send

log = logging.getLogger(__name__)



async def _error_text(event: ErrorEvent) -> str:
    """Текст ошибки с подстановками. Сбой мог случиться и в самой базе,
    поэтому без неё остаётся текст из памяти: молчать нельзя."""
    from app.db import session_factory
    from app.services import bot_blocks

    update = event.update
    source = update.message or update.callback_query
    person = source.from_user if source is not None else None
    try:
        async with session_factory() as session:
            return await bot_blocks.text(
                session, "error", name=bot_blocks.esc(person.first_name if person else "")
            )
    except Exception:  # noqa: BLE001
        return re.sub(r"\{\w+\}", "", bot_blocks.peek_text("error"))


async def handle_error(event: ErrorEvent) -> bool:
    """Вернуть True — значит «ошибка обработана, бот продолжает жить»."""
    update = event.update
    log.exception("Сбой в обработчике: %s", event.exception)

    target: Message | None = None
    callback: CallbackQuery | None = None

    if update.message is not None:
        target = update.message
    elif update.callback_query is not None:
        callback = update.callback_query
        target = callback.message

    if callback is not None:
        # Снять «часики» с кнопки обязательно: иначе человек видит
        # зависшее нажатие и жмёт ещё раз, добавляя себе платежей.
        await safe_answer(callback)

    if target is not None:
        await safe_send(target, await _error_text(event))

    from app.services import alerts

    await alerts.failure("обработка сообщения в боте", event.exception)
    return True
