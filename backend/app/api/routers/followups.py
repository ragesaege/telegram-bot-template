"""Напоминания: запуски и блоки на листе «Напоминания».

Запуски заданы кодом (services/followups.py), клиентка наполняет их
напоминаниями. Содержимое напоминания — обычный блок: текст, файл и
кнопки сохраняются через /funnel/blocks, здесь только время отправки,
запуск и выключатель. Отправляет их бот сам.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DbSession
from app.api.routers.funnel import _serialize
from app.enums import DeliveryStatus
from app.models import BotBlock, BotMedia, FollowupLog, FollowupStep
from app.services import bot_blocks
from app.services import followups as followup_service
from app.services import settings_service as cfg

log = logging.getLogger(__name__)
router = APIRouter(prefix="/followups", tags=["Напоминания"])


async def _known_lane(session, audience: str) -> None:
    if audience not in {lane["value"] for lane in await followup_service.lanes(session)}:
        raise HTTPException(status_code=400, detail="Такого запуска нет.")


# Полгода: дальше точно опечатка в единицах
MAX_DELAY = 180 * 24 * 60


def _check_delay(minutes: int) -> None:
    if minutes < 0:
        raise HTTPException(status_code=400, detail="Задержка не может быть отрицательной.")
    if minutes > MAX_DELAY:
        raise HTTPException(status_code=400, detail="Задержка не больше 180 дней.")


@router.get("")
async def followup_list(session: DbSession, user: CurrentUser):
    steps = await followup_service.all_steps(session)

    # Сколько людей реально получили каждый шаг. Цифра из самого шага
    # (sent_count) — счётчик отправок, а эта — охват; они расходятся,
    # если шаг пересоздавали.
    counts: dict[int, dict[DeliveryStatus, int]] = {}
    for step_id, status, count in await session.execute(
        select(FollowupLog.step_id, FollowupLog.status, func.count()).group_by(
            FollowupLog.step_id, FollowupLog.status
        )
    ):
        counts.setdefault(step_id, {})[status] = count

    def _of(step: FollowupStep, status: DeliveryStatus) -> int:
        return counts.get(step.id, {}).get(status, 0)

    # Последняя причина на шаг: обычно она у всех одна
    errors = {
        step_id: error
        for step_id, error in await session.execute(
            select(FollowupLog.step_id, FollowupLog.error)
            .where(FollowupLog.status != DeliveryStatus.sent, FollowupLog.error.is_not(None))
            .order_by(FollowupLog.sent_at)
        )
    }
    pause = followup_service.pauses([step for step in steps if step.is_active])

    blocks = {
        row.key: row
        for row in await session.scalars(
            select(BotBlock).where(BotBlock.key.in_([s.block_key for s in steps]))
        )
    }
    media_ids = [row.media_id for row in blocks.values() if row.media_id]
    media = (
        {m.id: m for m in await session.scalars(select(BotMedia).where(BotMedia.id.in_(media_ids)))}
        if media_ids
        else {}
    )
    reached = {step.block_key: _of(step, DeliveryStatus.sent) for step in steps}

    quiet_from, quiet_to = await cfg.quiet_hours(session)

    return {
        "steps": [
            {
                "id": step.id,
                "audience": step.audience,
                "position": step.position,
                "delay_minutes": step.delay_minutes,
                "is_active": step.is_active,
                "reached": _of(step, DeliveryStatus.sent),
                "failed": _of(step, DeliveryStatus.failed),
                "retrying": _of(step, DeliveryStatus.retry),
                "error": errors.get(step.id),
                # Скольким уйдёт в ближайший проход, если всё включено
                "due": await followup_service.due_count(
                    session, step, pause.get(step.id, timedelta(0))
                )
                if step.is_active
                else 0,
                "block": _serialize(blocks[step.block_key], reached, media),
            }
            for step in steps
        ],
        "changes": await bot_blocks.pending(session),
        "audiences": await followup_service.lanes(session),
        "enabled": await cfg.get_bool(session, "followups_enabled"),
        "quiet_from": quiet_from,
        "quiet_to": quiet_to,
    }


class NewStep(BaseModel):
    audience: str
    delay_minutes: int = 24 * 60


@router.post("", status_code=201)
async def followup_create(body: NewStep, session: DbSession, user: CurrentUser):
    await _known_lane(session, body.audience)
    _check_delay(body.delay_minutes)
    # Новое выключено: перечитать написанное стоит до отправки, а не после
    step = await followup_service.add_step(
        session, audience=body.audience, delay_minutes=body.delay_minutes
    )
    await session.commit()
    log.info("%s добавил напоминание", user.username)
    return {"id": step.id, "message": "Напоминание добавлено и пока выключено."}


class MoveStep(BaseModel):
    earlier: bool


class EditStep(BaseModel):
    audience: str
    delay_minutes: int
    is_active: bool = False


@router.patch("/{step_id}")
async def followup_save(
    step_id: int, body: EditStep, session: DbSession, user: CurrentUser
):
    step = await session.get(FollowupStep, step_id)
    if step is None:
        raise HTTPException(status_code=404, detail="Напоминание не найдено.")
    if body.audience != step.audience:
        await _known_lane(session, body.audience)
    _check_delay(body.delay_minutes)

    step.audience = body.audience
    step.delay_minutes = body.delay_minutes
    step.is_active = bool(body.is_active)
    await session.commit()
    block = await session.get(BotBlock, step.block_key)
    if step.is_active and block.published is None:
        return {"message": "Сохранено. Начнёт отправляться после публикации."}
    if step.is_active and not await cfg.get_bool(session, "followups_enabled"):
        return {"message": "Сохранено. Начнёт отправляться, когда включите напоминания."}
    return {"message": "Сохранено."}


@router.get("/due")
async def followup_due(
    session: DbSession,
    user: CurrentUser,
    audience: str,
    delay_minutes: int,
    step_id: int | None = None,
):
    """Скольким людям сообщение уйдёт сразу, если включить его с таким временем."""
    _check_delay(delay_minutes)
    others = [step for step in await followup_service.active_steps(session, audience)
              if step.id != step_id]
    draft = FollowupStep(id=step_id or 0, audience=audience, delay_minutes=delay_minutes)
    pause = followup_service.pauses([*others, draft])
    return {"count": await followup_service.due_count(session, draft, pause[draft.id])}


@router.post("/{step_id}/move")
async def followup_move(
    step_id: int, body: MoveStep, session: DbSession, user: CurrentUser
):
    """Поменять местами с соседним: очередь задаёт время, меняемся временем."""
    step = await session.get(FollowupStep, step_id)
    if step is None:
        raise HTTPException(status_code=404, detail="Напоминание не найдено.")
    row = sorted(
        (item for item in await followup_service.all_steps(session)
         if item.audience == step.audience),
        key=lambda item: (item.delay_minutes, item.position, item.id),
    )
    other = row.index(step) + (-1 if body.earlier else 1)
    if not 0 <= other < len(row):
        raise HTTPException(status_code=400, detail="Дальше двигать некуда.")
    neighbour = row[other]
    step.delay_minutes, neighbour.delay_minutes = neighbour.delay_minutes, step.delay_minutes
    step.position, neighbour.position = neighbour.position, step.position
    await session.commit()
    return {"message": "Сообщения поменялись местами."}


@router.post("/{step_id}/retry")
async def followup_retry(step_id: int, session: DbSession, user: CurrentUser):
    """Отправить ещё раз всем, кому не дошло."""
    count = await followup_service.retry_failed(session, step_id)
    await session.commit()
    log.info("%s повторяет напоминание %s, человек: %s", user.username, step_id, count)
    return {"message": await retry_message(session, count)}


async def retry_message(session, count: int) -> str:
    if not count:
        return "Повторять нечего: всё дошло."
    if not await cfg.get_bool(session, "followups_enabled"):
        return "Поставлено на повтор. Уйдёт, когда включите напоминания."
    return "Поставлено на повтор, уйдёт в течение минуты. Ночью — утром, после тихих часов."


@router.delete("/{step_id}")
async def followup_delete(step_id: int, session: DbSession, user: CurrentUser):
    """Удалить напоминание.

    Вместе с ним уходят отметки о том, кому оно отправлялось: созданное
    заново похожее уйдёт тем же людям повторно. Поэтому рядом стоит
    выключатель.
    """
    step = await session.get(FollowupStep, step_id)
    if step is None:
        raise HTTPException(status_code=404, detail="Напоминание не найдено.")

    await followup_service.delete_step(session, step)
    await session.commit()
    log.info("%s удалил напоминание %s", user.username, step_id)
    return {"message": "Напоминание удалено."}


class ChainSettings(BaseModel):
    enabled: bool = False
    quiet_from: int = 22
    quiet_to: int = 9


@router.post("/settings")
async def followup_settings(
    body: ChainSettings, session: DbSession, user: CurrentUser
):
    """Общий выключатель цепочки и часы тишины."""
    await cfg.set_value(session, "followups_enabled", "1" if body.enabled else "0")
    await cfg.set_value(
        session, "followups_quiet_from", str(max(0, min(23, body.quiet_from)))
    )
    await cfg.set_value(
        session, "followups_quiet_to", str(max(0, min(23, body.quiet_to)))
    )
    await session.commit()

    log.info(
        "%s %s цепочку напоминаний",
        user.username,
        "включил" if body.enabled else "выключил",
    )
    return {
        "message": "Напоминания включены." if body.enabled else "Напоминания выключены."
    }
