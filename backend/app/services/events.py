"""Журнал значимых действий.

Фиксируются запуск бота, метка источника, показ тарифов, создание
платежа, оплата, выдача и отзыв прав, заявки в закрытый канал и решения
по ним. По этим записям строится воронка в панели и разбираются спорные
ситуации — прежде всего «я оплатил, а в канал не пустили»: решение по
заявке принимает бот автоматически, и журнал остаётся единственным
доказательством того, почему заявку отклонили.

Запись в журнал никогда не должна ронять основной сценарий: если журнал
почему-то недоступен, человек всё равно должен получить свой доступ.
Поэтому здесь всё обёрнуто в try и ошибка только пишется в лог.
"""

from __future__ import annotations

import logging

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import EventKind
from app.models import BroadcastMessage, Event

log = logging.getLogger(__name__)


async def log_event(
    session: AsyncSession,
    kind: EventKind,
    user_id: int | None = None,
    payload: dict | None = None,
    *,
    commit: bool = False,
) -> None:
    try:
        session.add(Event(user_id=user_id, kind=kind, payload=payload))
        if commit:
            await session.commit()
        else:
            await session.flush()
    except Exception:  # noqa: BLE001
        log.exception("Не удалось записать событие %s для %s", kind, user_id)
        if commit:
            await session.rollback()


async def log_broadcast_click(
    session: AsyncSession, user_id: int, chat_id: int, message_id: int
) -> None:
    """Нажата кнопка. Если она стояла под рассылкой, записать это один раз.

    Рассылка узнаётся по сообщению, а не по самой кнопке: под рассылкой
    стоят обычные кнопки бота, и менять их ради счётчика незачем.
    """
    try:
        job_id = await session.scalar(
            select(BroadcastMessage.job_id)
            .where(BroadcastMessage.chat_id == chat_id, BroadcastMessage.message_id == message_id)
            .limit(1)
        )
        if job_id is None:
            return
        seen = await session.scalar(
            select(Event.id)
            .where(
                Event.user_id == user_id,
                Event.kind == EventKind.broadcast_click,
                Event.payload["job"].astext == str(job_id),
            )
            .limit(1)
        )
    except Exception:  # noqa: BLE001 — счётчик не важнее самой кнопки
        log.exception("Не удалось проверить нажатие под рассылкой")
        await session.rollback()
        return
    if seen is None:
        await log_event(
            session, EventKind.broadcast_click, user_id, {"job": job_id}, commit=True
        )


async def user_timeline(
    session: AsyncSession, user_id: int, limit: int = 100
) -> list[Event]:
    """История действий одного человека — для карточки в панели."""
    return list(
        (
            await session.scalars(
                select(Event)
                .where(Event.user_id == user_id)
                .order_by(desc(Event.created_at))
                .limit(limit)
            )
        ).all()
    )
