"""Сценарии нейросети в чате: выбор, согласие, фото или слова.

Здесь только разговор. Токены, лимиты и сама работа — в services/ai.py,
а что умеет каждый сценарий — в app/scenarios.
"""

from __future__ import annotations

import logging
from io import BytesIO

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app import scenarios
from app.admin_auth import service as admin_service
from app.bot import keyboards, screens
from app.bot.show import show
from app.bot.utils import safe_answer, safe_send
from app.scenarios import Scenario
from app.services import ai, bot_blocks, tariffs, tokens, users

log = logging.getLogger(__name__)
router = Router(name="ai")


class Making(StatesGroup):
    photo = State()
    words = State()


async def _say(session: AsyncSession, target: Message, part: str, **values) -> None:
    await safe_send(target, await bot_blocks.fragment(session, ai.BLOCK, part, **values))


# ---------------------------------------------------------------------------
#  Открыть сценарий
# ---------------------------------------------------------------------------


@router.callback_query(F.data.startswith("blk:ai_") | F.data.startswith("ai:open:"))
async def open_scenario(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    key = (callback.data or "").removeprefix("blk:ai_").removeprefix("ai:open:")
    scenario = scenarios.get(key)
    await state.clear()
    if not await ai.enabled(session, scenario):
        await safe_answer(
            callback, await bot_blocks.fragment(session, ai.BLOCK, "off"), show_alert=True
        )
        return
    await _show(callback, session, state, scenario)
    await safe_answer(callback)


@router.callback_query(F.data.startswith("ai:try:"))
async def try_scenario(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    """Проба из панели: без токенов и до включения. Только своим."""
    scenario = scenarios.get((callback.data or "").removeprefix("ai:try:"))
    try:
        admin = await admin_service.resolve(session, callback.from_user.id)
        if not admin.can_edit:
            scenario = None  # проба платная, наблюдателю она не положена
    except admin_service.AccessError:
        scenario = None
    await state.clear()
    if scenario is None or not ai.connected():
        await safe_answer(
            callback, await bot_blocks.fragment(session, ai.BLOCK, "off"), show_alert=True
        )
        return
    await state.update_data(test=True)
    await _show(callback, session, state, scenario)
    await safe_answer(callback)


async def _show(
    callback: CallbackQuery, session: AsyncSession, state: FSMContext, scenario: Scenario
) -> None:
    user, _is_new = await users.get_or_create_user(session, callback.from_user)
    if not scenario.options and not await _ready(callback.message, session, state, scenario, "", user):
        return
    key = scenarios.block_of(scenario.key)
    text, markup = await screens.block_screen(
        session, callback.bot, user.id, key, bot_blocks.esc(user.first_name)
    )
    if not (await state.get_data()).get("test"):
        text = f"{text}\n\n{await _price(session, user.id, scenario)}".strip()
    # Новым сообщением: под готовым результатом вопрос вместо него не поставить
    await show(session, callback.message, key, text, markup, user_id=user.id)


async def _price(session: AsyncSession, user_id: int, scenario: Scenario) -> str:
    price = (await ai.setup_of(session, scenario)).tokens
    if price == 0:
        return ""
    left = await ai.free_left(session, user_id, scenario)
    if left:
        return await bot_blocks.fragment(session, ai.BLOCK, "free", count=str(left))
    return await bot_blocks.fragment(
        session, ai.BLOCK, "price", price=tokens.label(price),
        tokens=tokens.label(await tokens.balance(session, user_id)),
    )


@router.callback_query(F.data.startswith("ai:go:"))
async def choose(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    """Нажали вариант или согласились с условиями."""
    key, _, option = (callback.data or "").removeprefix("ai:go:").partition(":")
    scenario = scenarios.get(key)
    test = bool((await state.get_data()).get("test"))
    chosen = scenario.option(option) if scenario else None
    if (
        scenario is None
        or bool(scenario.options) != bool(chosen)
        or not (test and ai.connected() or await ai.enabled(session, scenario))
    ):
        await safe_answer(
            callback, await bot_blocks.fragment(session, ai.BLOCK, "off"), show_alert=True
        )
        return
    user, _is_new = await users.get_or_create_user(session, callback.from_user)
    await safe_answer(callback)
    if not await _ready(callback.message, session, state, scenario, option, user):
        return
    block = scenarios.block_of(key)
    ask = (
        await bot_blocks.fragment(session, block, f"ask_{option}")
        if chosen else await bot_blocks.text(session, block, name=bot_blocks.esc(user.first_name))
    )
    await safe_send(callback.message, ask)


@router.callback_query(F.data.startswith("ai:agree:"))
async def agree(callback: CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    user, _is_new = await users.get_or_create_user(session, callback.from_user)
    await ai.agree(session, user)
    await session.commit()
    go = callback.model_copy(update={"data": (callback.data or "").replace("ai:agree:", "ai:go:", 1)})
    await choose(go.as_(callback.bot), session, state)


async def _ready(
    target: Message | None, session: AsyncSession, state: FSMContext, scenario: Scenario,
    option: str, user,
) -> bool:
    """Хватает ли токенов и есть ли согласие на фото. Да — ждём ответ."""
    if target is None:
        return False
    test = bool((await state.get_data()).get("test"))
    if not test and not await ai.affordable(session, user.id, scenario):
        await _no_tokens(target, session, user.id, scenario)
        return False
    photo = scenario.wants_photo(option)
    if photo and not await ai.agreed(session, user.id):
        name = bot_blocks.esc(user.first_name)
        button = InlineKeyboardButton(
            text=await bot_blocks.label(session, ai.BLOCK, "agree"),
            callback_data=f"ai:agree:{scenario.key}:{option}",
        )
        extra = await bot_blocks.custom_rows(session, ai.BLOCK)
        await show(
            session, target, ai.BLOCK, await bot_blocks.text(session, ai.BLOCK, name=name),
            InlineKeyboardMarkup(inline_keyboard=[[button], *extra]), user_id=user.id,
        )
        return False
    await state.set_state(Making.photo if photo else Making.words)
    await state.update_data(scenario=scenario.key, option=option)
    return True


async def _no_tokens(target: Message, session: AsyncSession, user_id: int, scenario: Scenario) -> None:
    packs = [item for item in await tariffs.active(session) if item.tokens]
    text = await bot_blocks.fragment(
        session, ai.BLOCK, "no_tokens",
        price=tokens.label((await ai.setup_of(session, scenario)).tokens),
        tokens=tokens.label(await tokens.balance(session, user_id)),
    )
    await safe_send(target, text, keyboards.tariffs(packs) if packs else None)


# ---------------------------------------------------------------------------
#  Фото и слова
# ---------------------------------------------------------------------------


@router.message(Making.photo, F.photo | F.document)
async def got_photo(message: Message, session: AsyncSession, state: FSMContext) -> None:
    if message.photo:
        file, kind = message.photo[-1], "image/jpeg"
    else:
        file, kind = message.document, message.document.mime_type or ""
    if kind not in ai.PHOTO_TYPES or (file.file_size or 0) > ai.PHOTO_LIMIT:
        await _say(session, message, "wrong_photo")
        return
    buffer = BytesIO()
    try:
        await message.bot.download(file, destination=buffer)
    except Exception:  # noqa: BLE001 — Telegram не отдал файл, токены ещё не списаны
        log.exception("Фото из Telegram не скачалось")
        await _say(session, message, "failed")
        return
    await _start(message, session, state, words=message.caption or "",
                 photo=buffer.getvalue(), photo_type=kind)


@router.message(Making.words, F.text, ~F.text.startswith("/"))
async def got_words(message: Message, session: AsyncSession, state: FSMContext) -> None:
    await _start(message, session, state, words=message.text or "")


async def _start(message: Message, session: AsyncSession, state: FSMContext, **given) -> None:
    data = await state.get_data()
    scenario = scenarios.get(data.get("scenario") or "")
    user, _is_new = await users.get_or_create_user(session, message.from_user)
    await session.commit()
    if scenario is None:
        await state.clear()
        await _say(session, message, "off")
        return
    try:
        row = await ai.request(
            session, scenario, user_id=user.id, chat_id=message.chat.id,
            option=data.get("option") or "", source_id=message.message_id,
            test=bool(data.get("test")), **given,
        )
    except ai.Refusal as refusal:
        await session.rollback()
        if refusal.part.startswith("wrong"):
            await _say(session, message, refusal.part)
            return
        await state.clear()
        if refusal.part == "no_tokens":
            await _no_tokens(message, session, message.from_user.id, scenario)
        else:
            await _say(session, message, refusal.part)
        return
    await state.clear()
    if row is None:
        return
    part = "wait_video" if scenario.result == "video" else "wait"
    sent = await safe_send(message, await bot_blocks.fragment(session, ai.BLOCK, part))
    await ai.waiting_shown(session, row.id, getattr(sent, "message_id", None))


@router.message(Making.photo, ~F.text.startswith("/"))
async def not_photo(message: Message, session: AsyncSession) -> None:
    await _say(session, message, "wrong_photo")


@router.message(Making.words, ~F.text)
async def not_words(message: Message, session: AsyncSession) -> None:
    await _say(session, message, "wrong_words")
