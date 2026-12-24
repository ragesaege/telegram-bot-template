"""«Начало работы»: что уже настроено и что сделать следующим.

Шаги не отмечают вручную. Каждый считается по тому, что есть на самом
деле: бот на связи, контакт указан, сообщения опубликованы, владелец
получил приветствие. Поэтому мастер можно закрыть и продолжить позже.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.admin_auth.deps import owner_only
from app.api.deps import CurrentUser, DbSession
from app.api.routers.channels import _status
from app.api.routers.integrations import _running
from app.config import settings
from app.models import AppSetting, BotBlock, BotBlockView, Channel
from app.services import ai, bot_blocks, bot_connection, payment_setup, runtime
from app.services import settings_service as cfg

router = APIRouter(
    prefix="/onboarding", tags=["Начало работы"], dependencies=[Depends(owner_only)]
)

LATER = "onboarding_later"


async def _setting(session, key: str) -> str:
    row = await session.get(AppSetting, key)
    return row.value if row else ""


async def _greeting_received(session, user_id: int, published_at: str) -> bool:
    """Владелец нажал /start и увидел уже опубликованное приветствие."""
    if not published_at:
        return False
    view = await session.get(BotBlockView, ("start", user_id))
    return view is not None and view.last_at >= datetime.fromisoformat(published_at)


async def _channel(session) -> dict:
    channels = list(
        await session.scalars(select(Channel).order_by(Channel.sort_order, Channel.id))
    )
    if not channels:
        return {"state": "off", "detail": ""}
    # Одного рабочего канала мало, если рядом есть сломанный: показываем его
    order = {"danger": 0, "warn": 1, "neutral": 2, "ok": 3}
    channel = min(channels, key=lambda item: order.get(_status(item)[1], 2))
    label, tone = _status(channel)
    state = {"ok": "ok", "danger": "error"}.get(tone, "setup")
    return {"state": state, "detail": "" if state == "ok" else f"«{channel.title}»: {label}"}


@router.get("")
async def onboarding(session: DbSession, user: CurrentUser) -> dict:
    await runtime.load(session)
    await bot_blocks.ensure_defaults(session)
    await session.commit()

    bot = await runtime.get_status(session, bot_connection.STATUS)
    running = bool(settings.bot_token) and await _running(session)
    contact = (await cfg.get(session, "support_contact")).strip()
    published_at = await _setting(session, bot_blocks.PUBLISHED_AT)
    received = await _greeting_received(session, user.telegram_id, published_at)
    start = await session.get(BotBlock, "start")

    done = {
        "bot": running and not (bot is not None and bot.ok is False),
        "about": bool(contact),
        "greeting": bool(published_at),
        "check": received,
    }
    return {
        "steps": [{"key": key, "done": value} for key, value in done.items()],
        "finished": all(done.values()),
        "later": bool(await _setting(session, LATER)),
        "bot": {
            "connected": bool(settings.bot_token),
            "running": running,
            "username": settings.bot_username,
            "link": settings.bot_link(),
            "problem": runtime.problems.get("bot_token", "")
            or (bot.detail if bot is not None and bot.ok is False else ""),
        },
        "about": {"project_name": await cfg.project_name(session), "support_contact": contact},
        "greeting": {"text": start.text, "changes": await bot_blocks.pending(session)},
        "payments": {
            key: value for key, value in (await payment_setup.state(session)).items()
            if key in ("state", "detail", "title")
        },
        "ai": await ai.state(session),
        "channel": await _channel(session),
    }


@router.post("/later")
async def postpone(session: DbSession) -> dict:
    """Больше не открывать мастер первым. Напоминание остаётся на сводке."""
    await cfg.set_value(session, LATER, "1")
    await session.commit()
    return {}
