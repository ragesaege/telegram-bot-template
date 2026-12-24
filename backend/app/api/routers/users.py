"""Пользователи бота: список по сегментам и карточка человека.

Карточка нужна для разбора обращений в поддержку: по ней видно,
что человек делал, что ему открыто и за что он платил, — то есть всё,
что нужно ответить на «я оплатил, а доступа нет».
"""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from app import access_codes
from app.api.deps import DbSession, CurrentUser
from app.api.routers.serializers import (
    describe_event,
    entitlement_row,
    moment,
    payment_row,
    person_brief,
)
from app.enums import ChannelMemberStatus, EventKind, JobType
from app.models import (
    BotBlock,
    BotBlockView,
    BotUser,
    Channel,
    ChannelMember,
    Entitlement,
    Payment,
    Tariff,
)
from app.services import access, tokens
from app.services import channels, entitlements, events, followups, jobs, segments
from app.services import settings_service as cfg
from app.services import users as user_service

log = logging.getLogger(__name__)
router = APIRouter(prefix="/users", tags=["Пользователи"])

PAGE_SIZE = 50


@router.get("")
async def user_list(
    session: DbSession,
    user: CurrentUser,
    segment: str = Query("all"),
    q: str = Query(""),
    page: int = Query(1, ge=1),
):
    chosen = segments.get(segment)
    query = segments.people_query(chosen)

    search = (q or "").strip()
    if search:
        # Поиск по имени, username и номеру аккаунта: оператор ищет
        # по тому, что человек написал в поддержку, а это может быть
        # что угодно из трёх.
        pattern = f"%{search.lstrip('@')}%"
        conditions = [
            BotUser.first_name.ilike(pattern),
            BotUser.username.ilike(pattern),
        ]
        if re.fullmatch(r"[0-9]{1,18}", search):
            conditions.append(BotUser.id == int(search))
        query = query.where(or_(*conditions))

    rows = await session.scalars(
        query.order_by(BotUser.created_at.desc())
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE)
    )
    people = list(rows.all())
    counts = await segments.counts(session)

    return {
        "people": [person_brief(person) for person in people],
        "segments": [
            {
                "key": item.key,
                "title": item.title,
                "hint": item.hint,
                "count": counts.get(item.key, 0),
            }
            for item in await segments.listing(session)
        ],
        "segment": chosen.key,
        "query": search,
        "page": page,
        # Общего числа строк намеренно нет: «дальше» показывается по факту
        # полной страницы. Считать всё ради подписи «страница 2 из 7» —
        # лишний запрос на каждое открытие раздела.
        "has_next": len(people) == PAGE_SIZE,
    }


@router.get("/{user_id}")
async def user_card(user_id: int, session: DbSession, user: CurrentUser):
    person = await session.get(BotUser, user_id)
    if person is None:
        raise HTTPException(status_code=404, detail="Человек не найден.")

    payments = list(
        (
            await session.scalars(
                select(Payment)
                .where(Payment.user_id == user_id)
                .order_by(Payment.created_at.desc())
            )
        ).all()
    )
    rights = list(
        (
            await session.scalars(
                select(Entitlement)
                .where(Entitlement.user_id == user_id)
                .order_by(Entitlement.granted_at.desc())
            )
        ).all()
    )
    owned = {item.feature for item in rights if item.revoked_at is None}
    names = await access.labels(session, {item.feature for item in rights})
    timeline = await events.user_timeline(session, user_id, limit=60)
    labels = await access.labels(session)
    titles = dict((await session.execute(select(Tariff.code, Tariff.title))).all())

    return {
        "person": {
            **person_brief(person),
            "email": person.email,
            "opened_at": moment(await _opened_at(session, user_id, payments)),
        },
        # Каналы, к которым есть доступ, и вошёл ли в них. Столько шагов,
        # сколько каналов в купленных тарифах.
        "channels": await _channel_steps(session, user_id, owned),
        # Выдачи, которые не удались: их можно повторить прямо из карточки
        "undelivered": await jobs.undelivered(session, user_id),
        "payments": [payment_row(item) for item in payments],
        "entitlements": [entitlement_row(item, names) for item in rights],
        # Что можно открыть или закрыть руками. Все права, а не только
        # проданные сейчас: подарок или перевод на карту бывают по любому.
        "features": [
            {"code": item.code, "title": item.label, "owned": item.code in owned}
            for item in await access.catalog(session)
        ],
        "tokens": {
            "balance": await tokens.balance(session, user_id),
            "history": [
                {
                    "id": item.id,
                    "at": moment(item.created_at),
                    "delta": item.delta,
                    "title": f"{item.reason.label} №{item.payment_id}"
                    if item.payment_id
                    else item.reason.label,
                    "note": item.note,
                }
                for item in await tokens.history(session, user_id)
            ],
        },
        "chain": await _chain(session, person),
        "last_message": await _last_message(session, user_id),
        "timeline": [
            {
                "created_at": moment(item.created_at),
                "kind": item.kind.value,
                "kind_label": item.kind.label,
                "payload": describe_event(item, labels, titles),
            }
            for item in timeline
        ],
    }


class GrantRequest(BaseModel):
    feature: str


class RevokeRequest(BaseModel):
    feature: str
    reason: str


async def _chain(session, person: BotUser) -> dict:
    """Какие сообщения по времени человек получил, какие ждёт и что мешает."""
    problem = ""
    if person.is_blocked:
        problem = "Клиент заблокировал бота."
    elif not person.followups_enabled:
        problem = "Клиент отключил напоминания."
    elif not await cfg.get_bool(session, "followups_enabled"):
        problem = "Напоминания выключены для всех."
    return {
        "problem": problem,
        "lanes": [
            {
                "title": lane["label"],
                "steps": [
                    {
                        "id": item.step.id,
                        "title": item.title,
                        "state": item.state,
                        "at": moment(item.at),
                        "error": item.error,
                    }
                    for item in states
                ],
            }
            for lane, states in await followups.progress(session, person.id)
        ],
    }


async def _opened_at(session, user_id: int, payments: list[Payment]):
    """Когда впервые открыл карточку тарифа. Показов может не быть, если
    на оплату пришли раньше их учёта: тогда это время первого заказа."""
    seen = await session.scalar(
        select(BotBlockView.first_at).where(
            BotBlockView.user_id == user_id, BotBlockView.block_key == "invoice"
        )
    )
    return seen or (payments[-1].created_at if payments else None)


async def _last_message(session, user_id: int) -> dict | None:
    """На каком сообщении воронки человек сейчас: последнее, что он открыл."""
    row = (
        await session.execute(
            select(BotBlock.title, BotBlockView.last_at)
            .join(BotBlock, BotBlock.key == BotBlockView.block_key)
            .where(BotBlockView.user_id == user_id)
            .order_by(BotBlockView.last_at.desc())
            .limit(1)
        )
    ).first()
    return {"title": row.title, "at": moment(row.last_at)} if row else None


async def _channel_steps(session, user_id: int, owned: set[str]) -> list[dict]:
    chat_ids = [access_codes.chat_id_of(c) for c in owned if access_codes.is_channel(c)]
    if not chat_ids:
        return []
    channels = (
        await session.scalars(
            select(Channel).where(Channel.chat_id.in_(chat_ids)).order_by(Channel.sort_order, Channel.id)
        )
    ).all()
    members = {
        row.channel_id: row
        for row in await session.scalars(
            select(ChannelMember).where(ChannelMember.user_id == user_id)
        )
    }
    steps = []
    for channel in channels:
        row = members.get(channel.id)
        joined = row is not None and row.status == ChannelMemberStatus.approved
        steps.append(
            {
                "title": channel.title,
                "joined": joined,
                "at": moment(row.decided_at) if joined and row else None,
                "status": row.status.value if row else "not_requested",
            }
        )
    return steps


async def _item(session, raw: str):
    for item in await access.catalog(session):
        if item.code == raw:
            return item
    raise HTTPException(status_code=400, detail="Неизвестный доступ.")


@router.post("/{user_id}/grant", status_code=202)
async def user_grant(
    user_id: int, body: GrantRequest, session: DbSession, user: CurrentUser
):
    """Открыть доступ вручную.

    Нужно, когда оплата прошла мимо бота: перевод на карту, подарок,
    платёж, о котором ЮKassa не сообщила. Человеку уходит сообщение со
    ссылкой на канал — его отправляет бот через очередь, а не этот
    обработчик: ограничитель частоты Telegram живёт в процессе бота.
    """
    person = await session.get(BotUser, user_id)
    if person is None:
        raise HTTPException(status_code=404, detail="Человек не найден.")

    item = await _item(session, body.feature)
    feature = item.code
    new_id = await entitlements.grant(
        session, user_id, feature, admin_id=user.telegram_id
    )
    if new_id is None:
        await session.commit()
        return {"message": f"«{item.label}» уже открыт."}

    await events.log_event(
        session,
        EventKind.admin_action,
        user_id,
        {"action": "grant", "feature": feature, "by": user.username},
    )
    await session.commit()

    await jobs.enqueue(
        session,
        JobType.grant_access,
        {"user_id": user_id, "feature": feature},
        created_by=user.username,
    )
    log.info("%s открыл %s человеку %s", user.username, feature, user_id)
    return {"message": f"«{item.label}» открыт. Бот сообщит об этом человеку."}


@router.post("/{user_id}/revoke")
async def user_revoke(
    user_id: int, body: RevokeRequest, session: DbSession, user: CurrentUser
):
    """Закрыть доступ. Причина обязательна и остаётся в истории.

    Запись не удаляется, а помечается временем отзыва: история покупок
    должна пережить отзыв, иначе спорную ситуацию разобрать нечем.
    """
    reason = (body.reason or "").strip()
    if len(reason) < 3:
        raise HTTPException(status_code=400, detail="Напишите причину: она останется в истории.")

    item = await _item(session, body.feature)
    feature = item.code
    done = await entitlements.revoke(
        session, user_id, feature, reason=reason[:200], admin_id=user.telegram_id
    )
    if not done:
        await session.commit()
        return {"message": f"«{item.label}» у человека не был открыт."}

    await events.log_event(
        session,
        EventKind.admin_action,
        user_id,
        {"action": "revoke", "feature": feature, "reason": reason, "by": user.username},
    )
    removal = channels.queue_removal(session, user_id, feature, created_by=user.username)
    await session.commit()
    log.info("%s закрыл %s человеку %s: %s", user.username, feature, user_id, reason)
    tail = " Бот удалит человека из канала." if removal else ""
    return {"message": f"«{item.label}» закрыт.{tail}"}


class TokensRequest(BaseModel):
    # Со знаком: плюс начислить, минус списать
    delta: int = Field(ge=-1_000_000, le=1_000_000)
    note: str = Field(default="", max_length=200)


@router.post("/{user_id}/tokens")
async def user_tokens(user_id: int, body: TokensRequest, session: DbSession, user: CurrentUser):
    """Начислить токены в подарок или списать лишние."""
    if await session.get(BotUser, user_id) is None:
        raise HTTPException(status_code=404, detail="Человек не найден.")
    if body.delta == 0:
        raise HTTPException(status_code=400, detail="Введите, сколько токенов.")
    if not await tokens.adjust(
        session, user_id, body.delta, admin_id=user.telegram_id, note=body.note.strip()
    ):
        left = tokens.label(await tokens.balance(session, user_id))
        raise HTTPException(status_code=400, detail=f"Столько не списать: на балансе {left}.")
    await events.log_event(
        session, EventKind.admin_action, user_id,
        {"action": "tokens", "tokens": body.delta, "by": user.username},
    )
    await session.commit()
    left = tokens.label(await tokens.balance(session, user_id))
    if body.delta < 0:
        return {"message": f"Списано. На балансе {left}."}
    await jobs.enqueue(
        session, JobType.grant_access, {"user_id": user_id, "tokens": body.delta},
        created_by=user.username,
    )
    return {"message": f"Начислено. На балансе {left}. Человеку уходит сообщение."}


class FollowupsRequest(BaseModel):
    enabled: bool


@router.post("/{user_id}/followups")
async def user_followups(
    user_id: int, body: FollowupsRequest, session: DbSession, user: CurrentUser
):
    """Включить или выключить напоминания конкретному человеку.

    Нужно, когда человек написал в поддержку «перестаньте мне писать»,
    а кнопку в боте не нашёл.
    """
    person = await session.get(BotUser, user_id)
    if person is None:
        raise HTTPException(status_code=404, detail="Человек не найден.")

    await user_service.set_followups(session, person, body.enabled)
    await session.commit()
    return {
        "message": "Напоминания включены." if body.enabled else "Напоминания отключены."
    }


@router.post("/{user_id}/followups/{step_id}/retry")
async def user_followup_retry(
    user_id: int, step_id: int, session: DbSession, user: CurrentUser
):
    """Отправить недошедшее напоминание одному человеку ещё раз."""
    from app.api.routers.followups import retry_message

    count = await followups.retry_failed(session, step_id, user_id)
    await session.commit()
    return {"message": await retry_message(session, count)}
