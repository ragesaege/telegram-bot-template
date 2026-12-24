from __future__ import annotations

import asyncio
import contextlib
import html
import logging

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import (
    InaccessibleMessage,
    InlineKeyboardMarkup,
    MaybeInaccessibleMessage,
)

logger = logging.getLogger(__name__)


def esc(value: str | None) -> str:
    """Экранирование для HTML-разметки Telegram."""
    return html.escape(value or "")


# Сколько раз пробуем достучаться до Telegram, прежде чем сдаться.
#
# Это не перестраховка. На сервере, где стоит бот, связь с Telegram
# рвётся постоянно: в журнале за сутки десятки «Connection reset by peer»
# и «Request timeout». Каждая такая осечка без повтора — это человек,
# который нажал кнопку и не получил НИЧЕГО: ни файла, ни ссылки
# на оплату, ни даже сообщения об ошибке.
_NETWORK_ATTEMPTS = 3
_NETWORK_PAUSE = 0.4


async def _through_network(action, what: str):
    """Выполнить запрос к Telegram, пережив обрыв связи.

    Пауза между попытками растёт: 0.4 с, 0.8 с. Дольше ждать нельзя —
    человек сидит перед экраном и смотрит на «часики» нажатой кнопки.
    """
    for attempt in range(1, _NETWORK_ATTEMPTS + 1):
        try:
            return await action()
        except TelegramNetworkError as exc:
            if attempt == _NETWORK_ATTEMPTS:
                logger.warning(
                    "%s: связь с Telegram не восстановилась за %s попытки (%s)",
                    what,
                    _NETWORK_ATTEMPTS,
                    exc,
                )
                raise
            await asyncio.sleep(_NETWORK_PAUSE * 2 ** (attempt - 1))


async def safe_send(target, text: str, reply_markup=None):
    """Ответить человеку во что бы то ни стало.

    Две беды, от которых здесь защита, и обе уже случались в бою.

    Первая — сеть. Обрыв на одном запросе означал молчание в ответ
    на нажатие. Хуже всего это било по оплате: платёж в базе создавался,
    а сообщение со ссылкой не доходило — человек видел, что кнопки
    оплаты нет, и уходил. Платёж потом отменялся сам.

    Вторая — разметка. Сломанный тег в тексте из панели Telegram
    не принимает, и экран не показывается вообще. Проверка при
    сохранении ловит такое заранее, но она стоит только на текстах
    бота: названия гайдов, тексты документов и всё, что добавится
    позже, мимо неё проходят. Поэтому здесь запасной путь — то же
    самое простым текстом. Сообщение без жирного шрифта несравнимо
    лучше, чем молчание.
    """
    from app.services.markup import is_markup_error, to_plain

    async def once():
        return await target.answer(
            text, reply_markup=reply_markup, disable_web_page_preview=True
        )

    try:
        return await _through_network(once, "ответ человеку")
    except TelegramBadRequest as exc:
        if not is_markup_error(exc):
            raise

        plain = to_plain(text)
        if not plain:
            logger.error("Разметка сломана, а текста не осталось: %s", exc)
            raise

        logger.warning("Telegram отверг разметку (%s). Шлю простым текстом.", exc)

        async def plain_once():
            return await target.answer(
                plain,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
                parse_mode=None,
            )

        return await _through_network(plain_once, "ответ простым текстом")


async def safe_edit(
    message: MaybeInaccessibleMessage | None,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Редактирует сообщение, молча переживая 'message is not modified'.

    Если отредактировать нельзя (сообщение старше 48 часов или удалено) —
    отправляем новое, чтобы пользователь не остался без ответа.
    """
    if message is None:
        return

    # Telegram отдаёт InaccessibleMessage вместо сообщения, если оно недоступно
    # боту. У этого объекта нет методов редактирования — шлём новое сообщение.
    if isinstance(message, InaccessibleMessage):
        with contextlib.suppress(Exception):
            await message.bot.send_message(
                message.chat.id, text, reply_markup=reply_markup,
                disable_web_page_preview=True,
            )
        return

    from app.services.markup import is_markup_error

    async def once():
        await message.edit_text(
            text, reply_markup=reply_markup, disable_web_page_preview=True
        )

    try:
        await _through_network(once, "правка экрана")
    except TelegramBadRequest as exc:
        message_text = str(exc).lower()
        if "message is not modified" in message_text:
            return
        if (
            "message to edit not found" in message_text
            or "message can't be edited" in message_text
            # Человек удалил сообщение у себя, или оно слишком старое.
            # Telegram отвечает на это по-своему, и без этой строки
            # нажатие кнопки под таким сообщением выглядело поломкой.
            or "message_id_invalid" in message_text
        ):
            await safe_send(message, text, reply_markup)
            return
        if is_markup_error(exc):
            # Экран не показался из-за тега в тексте. Шлём новым
            # сообщением без разметки: править нечего, но человек
            # должен увидеть содержание.
            await safe_send(message, text, reply_markup)
            return
        raise


# ---------------------------------------------------------------------------
#  Ответ на нажатие
# ---------------------------------------------------------------------------

# Telegram держит нажатие живым недолго. Ответ на него после этого
# отвергается, и формулировки у отказа две: «query is too old» —
# срок вышел, «query ID is invalid» — на это нажатие уже ответили.
_STALE_QUERY_MARKERS = (
    "query is too old",
    "query id is invalid",
)


def is_stale_query(exception: BaseException) -> bool:
    """Отказ Telegram отвечать на устаревшее нажатие."""
    if not isinstance(exception, TelegramBadRequest):
        return False
    text = str(exception).lower()
    return any(marker in text for marker in _STALE_QUERY_MARKERS)


async def safe_answer(
    callback, text: str = "", show_alert: bool = False
) -> None:
    """Погасить «часики» на кнопке — и никогда не сорвать из-за этого работу.

    Ответ на нажатие — вещь косметическая: он всего лишь убирает
    с кнопки индикатор ожидания. Работа, ради которой человек нажал
    кнопку, идёт следом.

    Поэтому здесь не падает ничего. Просрочка нажатия (живёт оно около
    минуты) и обрыв связи с Telegram гасятся молча, в журнал. Иначе
    выходило так: человек жмёт кнопку под рассылкой, запрос на гашение
    «часиков» не доходит, обработчик падает на нём — и экран гайда
    не показывается. Для человека это просто «кнопка не работает»,
    и он уходит.

    Сетевой обрыв сначала пробуем пережить повтором: если связь вернулась,
    человек увидит и подпись на «часиках» тоже.
    """
    async def once():
        await callback.answer(text, show_alert=show_alert)

    try:
        await _through_network(once, "ответ на нажатие")
    except TelegramBadRequest as exc:
        if not is_stale_query(exc):
            raise
        logger.info("Нажатие устарело, отвечать уже некуда: %s", exc)
    except TelegramNetworkError:
        # Уже записано в журнал повторщиком. Главное — идём дальше.
        pass
