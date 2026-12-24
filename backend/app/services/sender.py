"""Отправка сообщений с ограничением скорости.

Telegram режет бота примерно на 30 сообщениях в секунду. Если превысить —
прилетает 429 и часть рассылки просто теряется. Здесь один общий на всё
приложение «кран», который не даёт разогнаться выше SEND_RATE_PER_SECOND,
плюс корректная обработка 429 и блокировок.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.types import InlineKeyboardMarkup

from app.config import settings
from app.services import markup as markup_service

logger = logging.getLogger(__name__)

# Формулировки Telegram, означающие «этот чат больше недоступен навсегда».
# Про сломанную разметку спрашиваем у markup: тот же признак нужен
# обработчикам кнопок, и расходиться эти два списка не должны.

_DEAD_CHAT_MARKERS = (
    "chat not found",
    "user is deactivated",
    "bot was blocked",
    "peer_id_invalid",
    "user not found",
)


@dataclass(slots=True)
class SendResult:
    ok: bool
    blocked: bool = False     # пользователь заблокировал бота / удалил аккаунт
    error: str | None = None
    # Связь или сервер Telegram: через время то же сообщение может дойти.
    # Без отметки — отказ по существу, повторять его как есть бесполезно.
    temporary: bool = False
    # Нужен, чтобы рассылку можно было отозвать: удалить сообщение
    # у получателя без его номера невозможно
    message_id: int | None = None
    # Все номера, если сообщение ушло двумя частями (файл и текст следом)
    message_ids: list[int] | None = None
    # file_id вложения после первой загрузки: дальше файл шлём по нему
    file_id: str | None = None


_MEDIA = {
    "photo": ("send_photo", "photo"),
    "video": ("send_video", "video"),
    "video_note": ("send_video_note", "video_note"),
    "audio": ("send_audio", "audio"),
    "document": ("send_document", "document"),
}


class RateLimiter:
    """Простой равномерный троттлинг: не чаще одного вызова в _interval секунд."""

    def __init__(self, rate_per_second: float) -> None:
        self._interval = 1.0 / rate_per_second
        self._lock = asyncio.Lock()
        self._next_slot = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._next_slot - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = time.monotonic()
            self._next_slot = now + self._interval

    async def pause(self, seconds: float) -> None:
        """Глобальная пауза для всех отправителей — после 429."""
        async with self._lock:
            self._next_slot = max(self._next_slot, time.monotonic() + seconds)


class Sender:
    def __init__(self, bot: Bot, rate_per_second: float | None = None) -> None:
        self.bot = bot
        self.limiter = RateLimiter(rate_per_second or settings.send_rate_per_second)

    async def send(
        self,
        chat_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
        disable_web_page_preview: bool = True,
        max_attempts: int = 3,
    ) -> SendResult:
        for attempt in range(1, max_attempts + 1):
            await self.limiter.acquire()
            try:
                message = await self.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    reply_markup=reply_markup,
                    disable_web_page_preview=disable_web_page_preview,
                )
                return SendResult(ok=True, message_id=message.message_id)

            except TelegramRetryAfter as exc:
                # Telegram сам сказал, сколько ждать. Тормозим всю очередь.
                delay = exc.retry_after + 1
                logger.warning("429 от Telegram, пауза %s c (chat_id=%s)", delay, chat_id)
                await self.limiter.pause(delay)
                await asyncio.sleep(delay)
                continue

            except TelegramForbiddenError:
                # Заблокировал бота или удалил аккаунт — это не ошибка, это факт
                return SendResult(ok=False, blocked=True, error="forbidden")

            except TelegramBadRequest as exc:
                message = str(exc).lower()
                if any(marker in message for marker in _DEAD_CHAT_MARKERS):
                    return SendResult(ok=False, blocked=True, error=message[:200])

                # Сломанная разметка — не повод терять письмо. Отправляем
                # то же самое простым текстом: лучше сообщение без жирного
                # шрифта, чем ни одного сообщения.
                if markup_service.is_markup_error(exc):
                    return await self._send_plain(chat_id, text, reply_markup, exc)

                logger.error("BadRequest для chat_id=%s: %s", chat_id, exc)
                return SendResult(ok=False, error=str(exc)[:200])

            except TelegramNetworkError as exc:
                # Сеть моргнула — пробуем ещё раз с нарастающей паузой
                if attempt == max_attempts:
                    return SendResult(ok=False, temporary=True, error=f"network: {exc}"[:200])
                await asyncio.sleep(2 ** attempt)
                continue

            except Exception as exc:  # noqa: BLE001 — воркер не должен падать никогда
                logger.exception("Неожиданная ошибка отправки chat_id=%s", chat_id)
                return SendResult(
                ok=False, temporary=True, error=f"{type(exc).__name__}: {exc}"[:200]
            )

        return SendResult(ok=False, temporary=True, error="исчерпаны попытки")

    async def send_media(
        self,
        chat_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None,
        kind: str,
        file,
        required: bool = False,
    ) -> SendResult:
        """Сообщение с вложением: фото, видео, кружок, аудио, документ.

        Подпись к файлу в Telegram — до 1024 знаков, у кружка подписи нет
        вовсе. Длиннее — файл уходит отдельно, текст с кнопками следом.
        """
        method, field = _MEDIA[kind]
        caption_fits = kind != "video_note" and len(text) <= 1024
        extra = {"caption": text} if caption_fits else {}

        for attempt in range(1, 4):
            await self.limiter.acquire()
            try:
                message = await getattr(self.bot, method)(
                    chat_id,
                    **{field: file},
                    **extra,
                    reply_markup=reply_markup if caption_fits else None,
                )
            except TelegramRetryAfter as exc:
                delay = exc.retry_after + 1
                await self.limiter.pause(delay)
                await asyncio.sleep(delay)
                continue
            except TelegramForbiddenError:
                return SendResult(ok=False, blocked=True, error="forbidden")
            except TelegramBadRequest as exc:
                lowered = str(exc).lower()
                if any(marker in lowered for marker in _DEAD_CHAT_MARKERS):
                    return SendResult(ok=False, blocked=True, error=lowered[:200])
                if required:
                    return SendResult(ok=False, error=str(exc)[:200])
                # Файл не принят — текст всё равно доставим
                logger.error("Вложение не ушло chat_id=%s: %s", chat_id, exc)
                return await self.send(chat_id, text, reply_markup)
            except TelegramNetworkError as exc:
                if attempt == 3:
                    return SendResult(ok=False, temporary=True, error=f"network: {exc}"[:200])
                await asyncio.sleep(2 ** attempt)
                continue
            except Exception as exc:  # noqa: BLE001
                logger.exception("Неожиданная ошибка отправки вложения chat_id=%s", chat_id)
                return SendResult(
                ok=False, temporary=True, error=f"{type(exc).__name__}: {exc}"[:200]
            )

            attached = getattr(message, field, None)
            if isinstance(attached, list):
                attached = attached[-1] if attached else None
            file_id = getattr(attached, "file_id", None)
            ids = [message.message_id]
            if not caption_fits and text.strip():
                rest = await self.send(chat_id, text, reply_markup)
                if rest.message_id is not None:
                    ids.append(rest.message_id)
            return SendResult(ok=True, message_id=ids[-1], message_ids=ids, file_id=file_id)

        return SendResult(ok=False, temporary=True, error="исчерпаны попытки")

    async def delete(self, chat_id: int, message_id: int) -> bool:
        """Удалить своё сообщение. False — уже нельзя: прошло двое суток."""
        for _attempt in range(3):
            await self.limiter.acquire()
            try:
                await self.bot.delete_message(chat_id, message_id)
                return True
            except TelegramRetryAfter as exc:
                await self.limiter.pause(exc.retry_after + 1)
            except TelegramNetworkError:
                await asyncio.sleep(1)
            except Exception as exc:  # noqa: BLE001 — истёкшее окно удаления не сбой
                logger.info("Сообщение у %s не удалено: %s", chat_id, exc)
                return False
        return False

    async def send_made(
        self, chat_id: int, kind: str, file, caption: str,
        reply_markup: InlineKeyboardMarkup | None, *, size: int,
    ) -> SendResult:
        """Готовое фото или видео. Без него сообщение не нужно, поэтому отказ
        принять файл — это отказ, а не повод прислать одну подпись."""
        # Фото Telegram принимает до 10 МБ, больше — только файлом
        too_big = kind == "photo" and size > 10 * 1024 * 1024
        kinds = ("document",) if too_big else (kind, "document")
        result = SendResult(ok=False, error="не отправлено")
        for kind in kinds:
            result = await self.send_media(
                chat_id, caption, reply_markup, kind, file, required=True
            )
            if result.ok or result.blocked or result.temporary:
                break
        return result

    async def _send_plain(
        self,
        chat_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None,
        original: Exception,
    ) -> SendResult:
        """Повторная отправка без разметки после отказа Telegram."""
        from app.services.markup import to_plain

        plain = to_plain(text)
        if not plain:
            logger.error("chat_id=%s: разметка сломана, а текста не осталось", chat_id)
            return SendResult(ok=False, error=str(original)[:200])

        logger.warning(
            "chat_id=%s: Telegram отверг разметку (%s). Отправляю простым текстом.",
            chat_id,
            str(original)[:120],
        )

        await self.limiter.acquire()
        try:
            message = await self.bot.send_message(
                chat_id=chat_id,
                text=plain,
                reply_markup=reply_markup,
                parse_mode=None,
                disable_web_page_preview=True,
            )
            return SendResult(
                ok=True,
                message_id=message.message_id,
                error="отправлено без разметки",
            )
        except TelegramForbiddenError:
            return SendResult(ok=False, blocked=True, error="forbidden")
        except Exception as exc:  # noqa: BLE001
            logger.exception("chat_id=%s: не ушло даже простым текстом", chat_id)
            return SendResult(
                ok=False, temporary=True, error=f"{type(exc).__name__}: {exc}"[:200]
            )
