"""Вход в бота: воронка, меню доступов, помощь.

Этот роутер подключается последним: он ловит команды своих блоков
(любое сообщение со «/»), и стоя первым перехватил бы чужие команды.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_auth import service as admin_service
from app import scenarios
from app.bot import screens
from app.bot.show import show
from app.bot.utils import safe_answer
from app.enums import EventKind
from app.services import bot_blocks, events, legacy_access, users

log = logging.getLogger(__name__)

router = Router(name="start")


def _name(user) -> str:
    return bot_blocks.esc(user.first_name if user else "")


async def _grant_for_channel(session: AsyncSession, message: Message, user, name: str) -> bool:
    """Выдача доступа подписчику канала курса (настройка «Доступ за
    подписку»). Показали экран открытого доступа — True, дальше обычный
    экран не нужен."""
    granted = await legacy_access.grant_if_subscribed(session, message.bot, user.id)
    if granted is None:
        return False
    tariff, _features = granted
    head = await bot_blocks.text(
        session, "legacy_access", title=bot_blocks.esc(tariff.title), name=name
    )
    text, markup = await screens.access_screen(session, message.bot, user.id, name)
    await show(
        session, message, "legacy_access", f"{head}\n\n{text}", markup,
        user_id=user.id,
    )
    return True


@router.message(CommandStart())
async def start(
    message: Message, command: CommandObject, session: AsyncSession, state: FSMContext
) -> None:
    """Первый экран.

    Метка источника приезжает в ссылке (?start=код) и запоминается один
    раз — по ней видно, какая площадка приводит платящих, а какая только
    зрителей. Перезаписывать её нельзя: человек мог прийти по рекламе, а
    потом нажать /start из чужого поста, и тогда заслуга рекламы
    потерялась бы.
    """
    # Начали заново: незаконченный вопрос о почте больше не ждёт ответа
    await state.clear()
    source = (command.args or "").strip()[:64] or None
    await users.get_or_create_user(session, message.from_user, source)

    name = _name(message.from_user)
    if await _grant_for_channel(session, message, message.from_user, name):
        return

    text, markup = await screens.tariffs_screen(session, name)
    await events.log_event(session, EventKind.tariffs_shown, message.from_user.id)
    await show(session, message, "start", text, markup, user_id=message.from_user.id)


@router.callback_query(F.data == "menu:tariffs")
async def show_tariffs(callback: CallbackQuery, session: AsyncSession) -> None:
    text, markup = await screens.tariffs_screen(session, _name(callback.from_user))
    await events.log_event(session, EventKind.tariffs_shown, callback.from_user.id)
    await show(
        session, callback.message, "start", text, markup,
        user_id=callback.from_user.id, edit=True,
    )
    await safe_answer(callback)


@router.message(Command("menu"))
async def menu(message: Message, session: AsyncSession) -> None:
    """Мои доступы. Главный экран для того, кто уже купил."""
    await users.get_or_create_user(session, message.from_user)

    name = _name(message.from_user)
    if await _grant_for_channel(session, message, message.from_user, name):
        return

    text, markup = await screens.access_screen(
        session, message.bot, message.from_user.id, name
    )
    await show(session, message, "access", text, markup, user_id=message.from_user.id)


@router.message(Command("help"))
async def help_command(message: Message, session: AsyncSession) -> None:
    text, markup = await screens.help_screen(session, _name(message.from_user))
    await show(session, message, "help", text, markup, user_id=message.from_user.id)


@router.callback_query(F.data.startswith("blk:"))
async def open_block(callback: CallbackQuery, session: AsyncSession) -> None:
    """Кнопка из раздела «Сообщения бота»: открыть блок, куда она ведёт."""
    key = (callback.data or "").split(":", 1)[1]
    screen = await screens.block_screen(
        session, callback.bot, callback.from_user.id, key, _name(callback.from_user)
    )
    if screen is None:
        # Блок удалили, а кнопка осталась в старом сообщении
        key = "start"
        screen = await screens.tariffs_screen(session, _name(callback.from_user))
    text, markup = screen
    await show(
        session, callback.message, key, text, markup,
        user_id=callback.from_user.id, edit=True,
    )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("try:"))
async def open_draft(callback: CallbackQuery, session: AsyncSession) -> None:
    """Кнопка под проверочным сообщением: дальше тоже показываем черновик.

    Только тому, у кого есть доступ в панель: черновик ещё не для людей."""
    try:
        await admin_service.resolve(session, callback.from_user.id)
    except admin_service.AccessError:
        await safe_answer(callback)
        return

    key = (callback.data or "").split(":", 1)[1]
    name = _name(callback.from_user)
    with bot_blocks.draft_view():
        screen = await screens.block_screen(
            session, callback.bot, callback.from_user.id, key, name
        )
        if screen is None:
            await safe_answer(callback, "Этого блока в черновике уже нет.", show_alert=True)
            return
        text, markup = screen
        await show(session, callback.message, key, text, markup, user_id=callback.from_user.id)
    if scenarios.by_block(key) is not None:
        # Проба платная, поэтому начинается только из панели, с ценой
        await safe_answer(
            callback, "Так выглядит сообщение. Попробовать сценарий можно в «Подключениях».",
            show_alert=True,
        )
        return
    await safe_answer(callback)


@router.message(F.text.startswith("/"))
async def custom_command(message: Message, session: AsyncSession) -> None:
    """Команда своего блока (/about и т.п.), заданная в панели.

    Отвечаем только на команды, которые там заведены. На всё остальное,
    как и на свободный текст, бот молчит.
    """
    command = (message.text or "").split()[0].split("@", 1)[0]
    key = await bot_blocks.by_command(session, command)
    if key is None:
        return
    await users.get_or_create_user(session, message.from_user)
    screen = await screens.block_screen(
        session, message.bot, message.from_user.id, key, _name(message.from_user)
    )
    if screen is None:
        return
    text, markup = screen
    await show(session, message, key, text, markup, user_id=message.from_user.id)


@router.callback_query(F.data == "stop_followups")
async def cb_stop_followups(callback: CallbackQuery, session: AsyncSession) -> None:
    """Отписка от напоминаний.

    Касается только напоминаний: купленное остаётся доступным, и об этом
    прямо сказано в ответе.
    """
    user, _ = await users.get_or_create_user(session, callback.from_user)
    await users.set_followups(session, user, False)
    await session.commit()

    await safe_answer(callback, await bot_blocks.fragment(session, "followups_stopped", "toast"))
    text = await bot_blocks.text(session, "followups_stopped", name=_name(callback.from_user))
    rows = await bot_blocks.custom_rows(session, "followups_stopped")
    await show(
        session, callback.message, "followups_stopped", text,
        InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,
        user_id=callback.from_user.id, edit=True,
    )


# Ответа на произвольный текст нет намеренно. Бот отвечает только на
# команды (/start, /menu, /help и команды своих блоков из панели) и на
# свои кнопки: на каждое слово он отвечал экраном тарифов, и в переписке
# это выглядело как спам.
