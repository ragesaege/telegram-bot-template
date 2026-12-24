"""Покупка: карточка тарифа и то, что после оплаты.

Платёж здесь не создаётся. Кнопка «Оплатить» — личная ссылка на страницу
оплаты (services/pay_links.py), счёт, почта для чека и согласия живут там
(api/pay.py). Доступ выдаёт services/payments.py по ответу платёжной
системы: иначе нажатие кнопки в боте становилось бы поводом открыть
доступ, а это подделывается одним запросом.
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import screens
from app.bot.utils import safe_answer, safe_edit
from app import access_codes
from app.bot.show import send_file, show
from app.models import ProductFile
from app.services import (
    bot_blocks,
    entitlements,
    tariffs,
    users,
)
from app.services import settings_service as cfg

log = logging.getLogger(__name__)

router = Router(name="payments")


@router.callback_query(F.data.startswith("buy:"))
async def show_tariff(callback: CallbackQuery, session: AsyncSession) -> None:
    """Карточка тарифа. Счёт здесь не создаётся: см. screens.tariff_card."""
    tariff = await _sellable(callback, session)
    if tariff is None:
        return

    user, _is_new = await users.get_or_create_user(session, callback.from_user)
    text, markup = await screens.tariff_card(
        session, tariff, user.id, bot_blocks.esc(callback.from_user.first_name)
    )
    # Через общий показ: у карточки может быть вложение, и учёт просмотров
    await show(
        session, callback.message, "invoice", text, markup,
        user_id=callback.from_user.id, edit=True,
    )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("pay:"))
async def no_pay_page(callback: CallbackQuery, session: AsyncSession) -> None:
    """Кнопка без ссылки бывает, только пока у панели нет адреса с https."""
    contact = await cfg.support_contact(session)
    await safe_answer(
        callback, f"Приём оплаты сейчас настраивается. Напишите нам: {contact}", show_alert=True
    )


async def _sellable(callback: CallbackQuery, session: AsyncSession):
    """Тариф из нажатия, если его вообще можно продать этому человеку.

    Проверка повторяется на каждом шаге покупки, а не делается один раз
    в карточке: между карточкой и счётом тариф могли выключить, а доступ
    человек мог получить другим платежом.
    """
    code = (callback.data or "").split(":", 1)[1]
    tariff = await tariffs.by_code(session, code)

    if tariff is None or not tariff.is_active or tariff.price <= 0:
        await safe_answer(
            callback,
            await bot_blocks.fragment(session, "invoice", "unavailable"),
            show_alert=True,
        )
        return None

    # Уже купленное второй раз не продаём: человек нажал старую кнопку
    # в истории чата, и платёж за то же самое — худшее, что может быть.
    have = await entitlements.active_features(session, callback.from_user.id)
    if entitlements.owns(tariff, have):
        text, markup = await screens.access_screen(
            session, callback.bot, callback.from_user.id
        )
        await session.commit()
        await safe_edit(callback.message, text, markup)
        await safe_answer(callback)
        return None

    return tariff


@router.callback_query(F.data.startswith("file:"))
async def download_file(callback: CallbackQuery, session: AsyncSession) -> None:
    """Прислать купленный файл. Право проверяется на каждое нажатие."""
    try:
        file_id = int((callback.data or "").split(":", 1)[1])
    except ValueError:
        await safe_answer(callback)
        return

    item = await session.get(ProductFile, file_id)
    allowed = await entitlements.has(session, callback.from_user.id, access_codes.file(file_id))
    if item is None or not allowed or callback.message is None:
        await safe_answer(
            callback,
            await bot_blocks.fragment(session, "access", "file_locked"),
            show_alert=True,
        )
        return

    await safe_answer(callback)
    await send_file(session, callback.bot, callback.message.chat.id, item)
