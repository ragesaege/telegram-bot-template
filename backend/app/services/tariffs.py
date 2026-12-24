"""Каталог тарифов.

Тариф — набор прав, а не отдельный вид товара: что он открывает, задано
флагами в строке таблицы. Поэтому «Клуб на год» или «Обучение плюс
консультация» добавляются записью в панели, без миграции и без правки
кода.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Tariff


async def active(session: AsyncSession) -> list[Tariff]:
    """Тарифы, которые бот показывает покупателю.

    Выключенный тариф и нулевая цена — одно и то же состояние «ещё не
    запустили»: сид заводит тарифы именно такими, чтобы доступ нельзя было
    случайно продать за ноль рублей.
    """
    rows = await session.scalars(
        select(Tariff)
        .where(Tariff.is_active.is_(True), Tariff.price > 0)
        .order_by(Tariff.sort_order, Tariff.id)
    )
    return list(rows.all())


async def by_code(session: AsyncSession, code: str) -> Tariff | None:
    return await session.scalar(select(Tariff).where(Tariff.code == code))
