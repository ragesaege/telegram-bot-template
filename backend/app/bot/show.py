"""Показ блока из раздела «Сообщения бота»: текст, кнопки, вложение.

Одно место на все экраны, чтобы учёт просмотров (число на карточке
в панели) и вложения работали везде одинаково.

Вложение и редактирование несовместимы: текстовое сообщение Telegram
не превращает в фото. Поэтому блок с вложением всегда приходит новым
сообщением, даже если человек нажал кнопку под старым.
"""

from __future__ import annotations

import logging

from aiogram.types import BufferedInputFile, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.utils import safe_edit, safe_send
from app.models import BotMedia, ProductFile
from app.services import bot_blocks

log = logging.getLogger(__name__)

# Подпись к фото и видео в Telegram не длиннее 1024 знаков. Длиннее —
# файл уходит отдельно, текст с кнопками следом.
CAPTION_LIMIT = 1024

_SENDERS = {
    "photo": ("send_photo", "photo"),
    "video": ("send_video", "video"),
    "video_note": ("send_video_note", "video_note"),
    "audio": ("send_audio", "audio"),
    "document": ("send_document", "document"),
}


async def show(
    session: AsyncSession,
    message: Message | None,
    key: str,
    text: str,
    markup: InlineKeyboardMarkup | None,
    *,
    user_id: int | None,
    edit: bool = False,
) -> None:
    await bot_blocks.track(session, key, user_id)
    await session.commit()

    if message is None:
        return

    media_id = await bot_blocks.media_of(session, key)
    media = await session.get(BotMedia, media_id) if media_id else None
    if media is None or media.kind not in _SENDERS:
        if edit:
            await safe_edit(message, text, markup)
        else:
            await safe_send(message, text, markup)
        return

    method, field = _SENDERS[media.kind]
    # У кружка подписи не бывает, текст всегда идёт следом
    has_caption = media.kind != "video_note"
    caption_fits = has_caption and len(text) <= CAPTION_LIMIT
    if media.file_id:
        file = media.file_id
    else:
        await session.refresh(media, ["data"])
        file = BufferedInputFile(media.data, filename=media.filename)

    try:
        extra = {"caption": text if caption_fits else None} if has_caption else {}
        sent = await getattr(message.bot, method)(
            message.chat.id,
            **{field: file},
            **extra,
            reply_markup=markup if caption_fits else None,
        )
    except Exception:  # noqa: BLE001 — без файла, но с ответом
        log.exception("Вложение блока %s не ушло", key)
        await safe_send(message, text, markup)
        return

    if not media.file_id:
        attached = getattr(sent, field, None)
        if isinstance(attached, list):  # фото приходит списком размеров
            attached = attached[-1] if attached else None
        if attached is not None:
            media.file_id = attached.file_id
            await session.commit()

    if not caption_fits:
        await safe_send(message, text, markup)


async def send_file(session: AsyncSession, bot, chat_id: int, item: ProductFile) -> bool:
    """Отправить купленный файл. False, если не вышло: кнопка в /menu остаётся."""
    if item.file_id:
        document = item.file_id
    else:
        await session.refresh(item, ["data"])
        document = BufferedInputFile(item.data, filename=item.filename)

    try:
        sent = await bot.send_document(chat_id, document=document, caption=item.title)
    except Exception:  # noqa: BLE001
        log.exception("Файл «%s» не ушёл человеку %s", item.title, chat_id)
        return False

    if not item.file_id and sent.document is not None:
        item.file_id = sent.document.file_id
        await session.commit()
    return True
