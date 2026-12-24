"""Проверочная отправка: сообщение из панели приходит тому, кто нажал.

Отправляем сразу, минуя очередь: получатель один, а ответ нужен сейчас.
"""

from __future__ import annotations

from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import BotMedia, BotUser
from app.scenarios import Scenario
from app.services import bot_blocks
from app.services.sender import Sender
from app.telegram_api import make_bot


class NotSent(Exception):
    """Не отправилось, текст можно показать человеку."""


class Refused(RuntimeError):
    """Telegram отказал. `blocked` — бот остановлен или ещё не запущен."""

    def __init__(self, reason: str, *, blocked: bool) -> None:
        super().__init__(reason)
        self.blocked = blocked


def testable(key: str) -> bool:
    """Счёт, чек и экран доступов без настоящей покупки не собрать."""
    return key not in bot_blocks.BY_KEY or key in ("start", "help", "no_access")


async def send(session: AsyncSession, chat_id: int, key: str) -> None:
    """Прислать черновик сообщения бота."""
    from app.bot import screens

    if not settings.bot_token:
        raise NotSent("Сначала подключите бота в разделе «Подключения».")
    person = await session.get(BotUser, chat_id)
    name = bot_blocks.esc(person.first_name if person else "")
    with bot_blocks.draft_view():
        text, markup, media = await bot_blocks.render(session, key, name)
        if key == "start":
            # Под приветствием бот сам ставит кнопки тарифов
            text, markup = await screens.tariffs_screen(session, name)

    await _deliver_to_owner(session, chat_id, text, markup, media, person)


async def invite(session: AsyncSession, chat_id: int, scenario: Scenario) -> None:
    """Позвать владельца попробовать сценарий нейросети на себе."""
    button = InlineKeyboardButton(text="Попробовать", callback_data=f"ai:try:{scenario.key}")
    await _deliver_to_owner(
        session, chat_id,
        f"<b>Проба: {bot_blocks.esc(scenario.title)}</b>\n\n"
        "Видите только вы. Нажмите кнопку и пройдите путь подписчика.",
        InlineKeyboardMarkup(inline_keyboard=[[button]]), None,
        await session.get(BotUser, chat_id),
    )


async def _deliver_to_owner(session, chat_id, text, markup, media, person: BotUser | None) -> None:
    bot = make_bot()
    try:
        await deliver(session, bot, chat_id, text, markup, media)
    except Refused as problem:
        if person is None or problem.blocked:
            raise NotSent(
                f"Откройте {settings.bot_link() or 'своего бота'}, нажмите «Старт» и повторите: "
                "Telegram не разрешает боту писать первым."
            ) from None
        raise NotSent(f"Telegram не принял сообщение: {problem}") from None
    finally:
        await bot.session.close()


async def deliver(
    session: AsyncSession,
    bot,
    chat_id: int,
    text: str,
    markup: InlineKeyboardMarkup | None,
    media: BotMedia | None,
) -> None:
    """Отправить собранное сообщение. Не вышло — Refused."""
    sender = Sender(bot, rate_per_second=30)
    if media is None:
        result = await sender.send(chat_id, text, markup)
    else:
        if media.file_id:
            file = media.file_id
        else:
            await session.refresh(media, ["data"])
            file = BufferedInputFile(media.data, filename=media.filename)
        result = await sender.send_media(chat_id, text, markup, media.kind, file)
        if result.ok and result.file_id and not media.file_id:
            media.file_id = result.file_id
            await session.commit()
    if not result.ok:
        raise Refused(result.error or "не отправлено", blocked=result.blocked)
