"""Доступ за подписку: разовая выдача прав подписчикам канала курса.

У владельца был канал курса до этого бота: люди оплатили по старой
схеме и сидят в канале. Доступ обещан каждому, кто в
канале. Bot API не отдаёт список участников, поэтому выдача реактивная:
человек входит по ссылке в бота (/start), мы спрашиваем Telegram, в
канале ли он, и если да — выдаём права тарифа без платежа.

Продажей это не считается: платёж не создаётся, а продажи и выручка
считаются только по таблице payments.

Пока настройка включена, доступ получает ЛЮБОЙ подписчик канала,
включая вступивших только что. Окно держат коротким и выключают:
иначе канал становится бесплатной раздачей курса.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Entitlement, Tariff
from app.services import entitlements
from app.services import settings_service as cfg

log = logging.getLogger(__name__)

# Статусы Telegram, означающие «человек в канале». Остальные —
# left, kicked, restricted — прав не дают.
MEMBER_STATUSES = ("member", "administrator", "creator")


async def _tariff(session: AsyncSession) -> Tariff | None:
    """Тариф из настройки. Ненастроенный, удалённый или выключенный
    тариф означает «механика не готова»: молча не выдаём, но пишем в лог,
    иначе «всё включено, а ничего не работает» искали бы долго."""
    code = (await cfg.get(session, "legacy_access_tariff")).strip()
    if not code:
        return None
    tariff = await session.scalar(select(Tariff).where(Tariff.code == code))
    if tariff is None:
        log.warning("Доступ за подписку: тариф с кодом %s не найден", code)
        return None
    if not tariff.is_active:
        log.warning("Доступ за подписку: тариф %s выключен", code)
        return None
    return tariff


async def grant_if_subscribed(
    session: AsyncSession, bot: Bot, user_id: int
) -> tuple[Tariff, list[str]] | None:
    """Проверить подписку на канал курса и выдать права тарифа.

    Возвращает (тариф, свежевыданные права), если человек в канале и
    выдача состоялась; None во всех остальных случаях — настройка
    выключена, человек не в канале, права уже есть. Ошибки Telegram
    (бот без прав, человек не найден, сеть) — обычный путь: /start не
    должен падать из-за них, человек просто увидит обычный экран.
    """
    if not await cfg.get_bool(session, "legacy_access_enabled"):
        return None
    tariff = await _tariff(session)
    if tariff is None:
        return None

    # Разовая миграция не должна отменять последующее решение оператора.
    revoked = await session.scalar(
        select(Entitlement.id).where(
            Entitlement.user_id == user_id,
            Entitlement.feature.in_(tariff.features),
            Entitlement.revoked_at.is_not(None),
        ).limit(1)
    )
    if revoked is not None:
        return None

    raw_channel = (await cfg.get(session, "legacy_access_channel_id")).strip()
    try:
        chat_id = int(raw_channel)
    except ValueError:
        log.warning("Доступ за подписку: некорректный ID канала проверки")
        return None
    if chat_id > 0:
        # В ссылке t.me/c/ ID дан без префикса Bot API -100.
        chat_id = -(chat_id if chat_id >= 1_000_000_000_000 else 1_000_000_000_000 + chat_id)
    if chat_id >= -1_000_000_000_000:
        log.warning("Доступ за подписку: нужен ID канала Telegram с префиксом -100")
        return None

    try:
        member = await bot.get_chat_member(chat_id, user_id)
    except Exception as exc:  # noqa: BLE001
        log.info("Доступ за подписку: get_chat_member(%s, %s) не удался: %s", chat_id, user_id, exc)
        return None
    if member.status not in MEMBER_STATUSES:
        return None

    granted = await entitlements.grant_many(session, user_id, tariff.features)
    if not granted:
        # Права уже были (например, куплены раньше) — выдано нечего,
        # и экран «доступ открыт» повторно показывать незачем.
        return None

    log.info(
        "Доступ за подписку: пользователю %s выдано %s (тариф %s)",
        user_id, granted, tariff.code,
    )
    return tariff, granted
