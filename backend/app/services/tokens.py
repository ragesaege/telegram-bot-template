"""Баланс токенов: внутренняя валюта, которой платят за действия бота.

Токены человек получает с покупкой тарифа, в котором они указаны, или от
владельца из карточки в панели. Тратит — на платные действия, например
генерацию по фото. Не получилось — токены возвращаются.

Остаток лежит в bot_users.tokens, а каждое изменение — строкой в
token_entries. Два правила держит база, а не порядок выполнения кода:
уйти в минус нельзя (условный UPDATE), и один платёж или одна генерация
не меняют баланс дважды (уникальные индексы журнала).

Все функции работают в транзакции вызывающего и сами её не закрывают.
"""

from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import TokenReason
from app.models import BotUser, Payment, Tariff, TokenEntry


def label(count: int) -> str:
    """1 токен, 2 токена, 5 токенов."""
    tail = abs(count) % 100
    if tail % 10 == 1 and tail != 11:
        word = "токен"
    elif tail % 10 in (2, 3, 4) and tail not in (12, 13, 14):
        word = "токена"
    else:
        word = "токенов"
    return f"{count:,} {word}".replace(",", " ")


def subtitle(tariff: Tariff) -> str:
    """Подзаголовок тарифа. Забыли написать — скажем хотя бы, сколько токенов."""
    return tariff.subtitle or (f"На баланс: {label(tariff.tokens)}" if tariff.tokens else "")


async def balance(session: AsyncSession, user_id: int) -> int:
    return await session.scalar(select(BotUser.tokens).where(BotUser.id == user_id)) or 0


async def known(session: AsyncSession, user_id: int) -> bool:
    """Были ли у человека токены. Остальным про баланс не рассказываем."""
    found = await session.scalar(
        select(TokenEntry.id).where(TokenEntry.user_id == user_id).limit(1)
    )
    return found is not None


async def _write(session: AsyncSession, user_id: int, delta: int, reason: TokenReason, **about) -> bool:
    """Строка журнала. False — такая уже есть, баланс трогать нельзя."""
    added = await session.scalar(
        pg_insert(TokenEntry)
        .values(user_id=user_id, delta=delta, reason=reason, **about)
        .on_conflict_do_nothing()
        .returning(TokenEntry.id)
    )
    return added is not None


async def _move(session: AsyncSession, user_id: int, delta: int) -> bool:
    """Изменить остаток. False — не хватает."""
    moved = await session.scalar(
        update(BotUser)
        .where(BotUser.id == user_id, BotUser.tokens + delta >= 0)
        .values(tokens=BotUser.tokens + delta)
        .returning(BotUser.id)
        .execution_options(synchronize_session=False)
    )
    return moved is not None


async def credit_payment(session: AsyncSession, payment: Payment) -> bool:
    """Начислить купленное. Повтор уведомления ничего не добавит."""
    if payment.tokens <= 0 or not await _write(
        session, payment.user_id, payment.tokens, TokenReason.purchase, payment_id=payment.id
    ):
        return False
    return await _move(session, payment.user_id, payment.tokens)


async def take_back(session: AsyncSession, payment: Payment) -> int:
    """Деньги вернули: забрать купленные токены, сколько осталось."""
    bought = await session.scalar(
        select(TokenEntry.delta).where(
            TokenEntry.payment_id == payment.id, TokenEntry.reason == TokenReason.purchase
        )
    )
    if not bought:
        return 0
    # Держим строку человека, чтобы остаток не потратили между двумя шагами
    left = await session.scalar(
        select(BotUser.tokens).where(BotUser.id == payment.user_id).with_for_update()
    )
    amount = min(bought, left or 0)
    if amount <= 0 or not await _write(
        session, payment.user_id, -amount, TokenReason.refund, payment_id=payment.id
    ):
        return 0
    await _move(session, payment.user_id, -amount)
    return amount


async def spend(session: AsyncSession, user_id: int, amount: int, generation_id: int) -> bool:
    """Списать за генерацию. False — на балансе не хватает."""
    if amount <= 0:
        return True
    if not await _write(
        session, user_id, -amount, TokenReason.spend, generation_id=generation_id
    ):
        return True  # уже списано раньше
    if await _move(session, user_id, -amount):
        return True
    await session.execute(
        delete(TokenEntry).where(
            TokenEntry.generation_id == generation_id, TokenEntry.reason == TokenReason.spend
        )
    )
    return False


async def give_back(session: AsyncSession, generation_id: int) -> int:
    """Не получилось: вернуть списанное за эту генерацию, один раз."""
    spent = (
        await session.execute(
            select(TokenEntry.user_id, TokenEntry.delta).where(
                TokenEntry.generation_id == generation_id, TokenEntry.reason == TokenReason.spend
            )
        )
    ).first()
    if spent is None or not await _write(
        session, spent.user_id, -spent.delta, TokenReason.give_back, generation_id=generation_id
    ):
        return 0
    await _move(session, spent.user_id, -spent.delta)
    return -spent.delta


async def adjust(
    session: AsyncSession, user_id: int, delta: int, *, admin_id: int, note: str
) -> bool:
    """Начислить или списать руками из панели. False — столько нет."""
    if not await _move(session, user_id, delta):
        return False
    return await _write(
        session, user_id, delta, TokenReason.manual, admin_id=admin_id, note=note[:200] or None
    )


async def history(session: AsyncSession, user_id: int, limit: int = 20) -> list[TokenEntry]:
    rows = await session.scalars(
        select(TokenEntry)
        .where(TokenEntry.user_id == user_id)
        .order_by(TokenEntry.id.desc())
        .limit(limit)
    )
    return list(rows.all())
