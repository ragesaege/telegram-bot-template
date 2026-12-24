"""Права доступа: кто что купил.

Доступ разовый и бессрочный. Сроков, автосписаний и автоматического
истечения здесь нет намеренно: вместе с ними пришла бы вся сложность
подписок.

--------------------------------------------------------------------------
ПОЧЕМУ ВЫДАЧА ИДЁТ ЧЕРЕЗ ON CONFLICT DO NOTHING

Уведомление об оплате ЮKassa присылает повторно, пока не получит 200, и
может прислать дважды даже после успешного ответа. Это её штатное
поведение. Проверка «если права нет — выдать» на двух одновременных
уведомлениях не спасает: оба обработчика видят пустоту и оба выдают.

Поэтому выдача — одна атомарная вставка, которая упирается в уникальный
индекс активных прав (uq_entitlements_active). Кто успел — выдал, второй
получает None и ничего не делает. Гарантию держит база, а не порядок
выполнения кода.
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import text

from app import access_codes
from app.enums import EventKind
from app.models import Entitlement, Tariff
from app.services import events

log = logging.getLogger(__name__)


async def active_features(session: AsyncSession, user_id: int) -> set[str]:
    """Какие доступы у человека сейчас есть (коды из access_codes)."""
    rows = await session.scalars(
        select(Entitlement.feature).where(
            Entitlement.user_id == user_id,
            Entitlement.revoked_at.is_(None),
        )
    )
    return {code for code in rows.all() if access_codes.is_valid(code)}


def owns(tariff: Tariff, have: set[str]) -> bool:
    """Куплено ли уже всё, что открывает тариф.

    Тариф только с токенами не бывает «уже куплен»: их докупают."""
    return bool(tariff.features) and set(tariff.features) <= have


async def has(session: AsyncSession, user_id: int, feature: str) -> bool:
    found = await session.scalar(
        select(Entitlement.id)
        .where(
            Entitlement.user_id == user_id,
            Entitlement.feature == feature,
            Entitlement.revoked_at.is_(None),
        )
        .limit(1)
    )
    return found is not None


async def grant(
    session: AsyncSession,
    user_id: int,
    feature: str,
    *,
    payment_id: int | None = None,
    admin_id: int | None = None,
) -> int | None:
    """Выдать право. Возвращает id нового права или None, если оно уже было.

    None — это не ошибка, а штатный ответ на повторное уведомление: право
    у человека есть, выдавать второй раз нечего.
    """
    statement = (
        pg_insert(Entitlement)
        .values(
            user_id=user_id,
            feature=feature,
            payment_id=payment_id,
            granted_by=admin_id,
        )
        .on_conflict_do_nothing(
            index_elements=["user_id", "feature"],
            index_where=text("revoked_at IS NULL"),
        )
        .returning(Entitlement.id)
    )
    new_id = await session.scalar(statement)

    if new_id is not None:
        await events.log_event(
            session,
            EventKind.access_granted,
            user_id,
            {
                "feature": feature,
                "payment_id": payment_id,
                "by_admin": admin_id,
            },
        )
        log.info("Выдано право %s пользователю %s", feature, user_id)

    return new_id


async def grant_many(
    session: AsyncSession,
    user_id: int,
    features: list[str] | tuple[str, ...],
    *,
    payment_id: int | None = None,
    admin_id: int | None = None,
) -> list[str]:
    """Выдать набор прав. Возвращает только те, которых ещё не было."""
    granted: list[str] = []
    for feature in features:
        if await grant(
            session, user_id, feature, payment_id=payment_id, admin_id=admin_id
        ):
            granted.append(feature)
    return granted


async def revoke(
    session: AsyncSession,
    user_id: int,
    feature: str,
    *,
    reason: str,
    admin_id: int | None = None,
) -> bool:
    """Отозвать право. Только руками оператора: возврат денег или фрод.

    Запись не удаляется, а помечается временем отзыва: история покупок
    должна пережить отзыв, иначе разобрать спорную ситуацию будет нечем.
    """
    revoked = await session.scalar(
        update(Entitlement)
        .where(
            Entitlement.user_id == user_id,
            Entitlement.feature == feature,
            Entitlement.revoked_at.is_(None),
        )
        .values(revoked_at=func.now(), revoke_reason=reason[:200])
        .returning(Entitlement.id)
        .execution_options(synchronize_session=False)
    )
    if revoked is None:
        return False

    await events.log_event(
        session,
        EventKind.access_revoked,
        user_id,
        {"feature": feature, "reason": reason, "by_admin": admin_id},
    )
    log.warning(
        "Отозвано право %s у пользователя %s: %s", feature, user_id, reason
    )
    return True


async def features_of_tariff(
    session: AsyncSession, tariff_id: int | None, tariff_code: str | None
) -> list[str]:
    """Что открывает тариф.

    Сначала по id, потом по коду: тариф могли удалить из панели уже после
    оплаты (ondelete=SET NULL в payments), а выдать доступ всё равно надо —
    деньги получены. Если не нашли и по коду, выдавать нечего, и это
    ситуация для оператора, а не для догадок кода.
    """
    tariff: Tariff | None = None
    if tariff_id is not None:
        tariff = await session.get(Tariff, tariff_id)
    if tariff is None and tariff_code:
        tariff = await session.scalar(
            select(Tariff).where(Tariff.code == tariff_code)
        )
    if tariff is None:
        return []
    return tariff.features
