"""Что можно продать и как это называется в панели.

Список один на все разделы: состав тарифа, ручная выдача в карточке
человека, сегменты рассылок.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import access_codes as codes
from app.models import Channel, ProductFile, Tariff
from app.services import tokens


@dataclass(frozen=True, slots=True)
class Item:
    code: str
    title: str
    kind: str  # channel | file

    @property
    def label(self) -> str:
        if self.kind == "channel":
            return f"Канал: {self.title}"
        return f"Файл: {self.title}"


async def catalog(session: AsyncSession) -> list[Item]:
    """Всё, что можно включить в тариф или выдать руками."""
    items: list[Item] = []
    for channel in await session.scalars(select(Channel).order_by(Channel.sort_order, Channel.id)):
        items.append(Item(codes.channel(channel.chat_id), channel.title, "channel"))
    rows = await session.execute(select(ProductFile.id, ProductFile.title).order_by(ProductFile.id))
    for file_id, title in rows.all():
        items.append(Item(codes.file(file_id), title, "file"))
    return items


def contents(tariff: Tariff, names: dict[str, str]) -> list[str]:
    """Состав тарифа словами: каналы, файлы и токены."""
    result = [names.get(code) or "Позиция удалена" for code in tariff.features]
    if tariff.tokens:
        result.append(tokens.label(tariff.tokens))
    return result


async def labels(session: AsyncSession, wanted: Iterable[str] | None = None) -> dict[str, str]:
    """Подписи для панели. Удалённая позиция не роняет страницу."""
    known = {item.code: item.label for item in await catalog(session)}
    if wanted is None:
        return known
    return {code: known.get(code) or "Позиция удалена" for code in wanted}
