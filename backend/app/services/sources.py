"""Метки: откуда пришли люди и что они сделали.

Владелец раздаёт ссылку вида t.me/бот?start=<код> по площадкам. Цифры по
метке — те же шаги, что на сводке, одним расчётом (stats.journey_steps).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BotUser, Source
from app.services import stats
from app.services import settings_service as cfg

log = logging.getLogger(__name__)

# Telegram передаёт в start только латиницу, цифры, дефис и подчёркивание.
# Кириллица не «портится», а молча теряется, и метка перестаёт работать
# ровно в тот момент, когда ссылка уже роздана блогерам.
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{2,64}$")


def normalize_code(raw: str) -> str:
    """Код метки в пригодном для ссылки виде. Пустая строка — не годится."""
    code = (raw or "").strip()
    # С «adm_» начинаются приглашения в панель (admin_auth/bot.py)
    return code if CODE_RE.fullmatch(code) and not code.startswith("adm_") else ""


@dataclass(slots=True)
class Funnel:
    """Шаги пути клиента по одной метке."""

    code: str
    started: int = 0   # зашли в бота
    opened: int = 0    # открыли карточку тарифа
    clicked: int = 0   # нажали «Оплатить»
    paid: int = 0      # оплатили

    @property
    def conversion(self) -> float:
        """Сквозная конверсия: от входа до оплаты, в процентах."""
        return round(self.paid * 100 / self.started, 1) if self.started else 0.0


# Периоды для отчёта. Без них метка, работавшая полгода, и запущенная
# вчера стоят в одной таблице и выглядят сопоставимо — а сравнение
# и есть единственное, ради чего этот отчёт открывают.
PERIODS: tuple[tuple[int, str], ...] = (
    (7, "7 дней"),
    (30, "30 дней"),
    (90, "90 дней"),
    (0, "всё время"),
)


def _since(days: int) -> datetime | None:
    """Начало периода. None — считаем за всё время."""
    return cfg.now_local() - timedelta(days=days) if days else None


async def funnel(
    session: AsyncSession, code: str | None, days: int = 0
) -> Funnel:
    """Шаги одной метки за период. Пустой код — пришедшие без метки."""
    steps = await stats.journey_steps(session, since=_since(days), source=code or None)
    values = {step.key: step.value for step in steps}
    return Funnel(
        code=code or "",
        started=values["started"],
        opened=values["opened"],
        clicked=values["clicked"],
        paid=values["paid"],
    )


async def all_sources(session: AsyncSession) -> list[Source]:
    rows = await session.scalars(select(Source).order_by(Source.title))
    return list(rows.all())


async def by_code(session: AsyncSession, code: str) -> Source | None:
    return await session.scalar(select(Source).where(Source.code == code))


async def unknown_codes(session: AsyncSession) -> list[str]:
    """Метки, встреченные в ссылках, но не заведённые в панели.

    Такое бывает, когда ссылку собрали руками с опечаткой. Отчёт по такой
    метке существует, а названия у неё нет — панель показывает их отдельно,
    чтобы владелец мог завести или исправить.
    """
    rows = await session.scalars(
        select(BotUser.source_code)
        .where(
            BotUser.source_code.is_not(None),
            BotUser.source_code.not_in(select(Source.code)),
        )
        .distinct()
    )
    return [code for code in rows.all() if code]
