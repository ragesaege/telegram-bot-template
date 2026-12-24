"""Каналы курсов: найденные ботом и управление ими.

Бот сам записывает сюда каждый
канал, где его сделали администратором; оператор решает, какие из них
выдавать покупателям.

Добавить вручную тоже можно — по @имени или номеру канала. Это нужно,
когда бота сделали админом, пока он был выключен: событие о новых
правах тогда до него не дошло, и сам он канал не найдёт. Права бота
проверяются ДО записи: канал, где бот не админ, выглядел бы
подключённым, а заявки в нём одобрять было бы некому.

Какой тариф открывает канал, задаётся в разделе «Тарифы».
"""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession
from app.api.routers.serializers import moment
from app.config import settings
from app.enums import EventKind
from app.models import Channel, Tariff
from app.services import channels as channel_service
from app.services import events, jobs

log = logging.getLogger(__name__)
router = APIRouter(prefix="/channels", tags=["Каналы"])


def _status(channel: Channel) -> tuple[str, str]:
    """Состояние канала словами и тоном для панели."""
    problem = channel_service.problem_of(channel)
    if problem:
        return problem[0], problem[2]
    if channel.is_active:
        return "выдаётся покупателям", "ok"
    return "найден, не выдаётся", "neutral"


def _row(channel: Channel, tariffs_of: dict[str, list[str]]) -> dict:
    label, tone = _status(channel)
    problem = channel_service.problem_of(channel)
    return {
        "id": channel.id,
        "chat_id": channel.chat_id,
        "title": channel.title,
        "username": channel.username,
        "invite_url": channel.invite_url,
        "is_active": channel.is_active,
        "bot_is_admin": channel.bot_is_admin,
        "access_code": channel.access_code,
        "tariffs": tariffs_of.get(channel.access_code, []),
        "button_title": channel.button_title,
        "button_label": channel.button_label,
        "sort_order": channel.sort_order,
        "status_label": label,
        "status_tone": tone,
        "advice": problem[1] if problem else "",
        "checked_at": moment(channel.checked_at),
        "created_at": moment(channel.created_at),
    }


@router.get("")
async def channel_list(session: DbSession, user: CurrentUser):
    rows = (
        await session.scalars(select(Channel).order_by(Channel.sort_order, Channel.id))
    ).all()
    tariffs_of: dict[str, list[str]] = {}
    for tariff in await session.scalars(select(Tariff).order_by(Tariff.sort_order, Tariff.id)):
        for code in tariff.features:
            tariffs_of.setdefault(code, []).append(tariff.title)
    return {
        "channels": [_row(item, tariffs_of) for item in rows],
        "add_link": _add_link(),
        "undelivered": await jobs.undelivered(session),
    }


def _add_link() -> str:
    """Telegram сам предложит выбрать канал и отметит нужные боту права."""
    link = settings.bot_link()
    return f"{link}?startchannel&admin=invite_users+restrict_members" if link else ""


@router.post("/undelivered/{job_id}/retry")
async def delivery_retry(job_id: int, session: DbSession, user: CurrentUser):
    if not await jobs.retry_delivery(session, job_id):
        raise HTTPException(status_code=404, detail="Эта выдача уже завершена.")
    await session.commit()
    return {"message": "Пробуем ещё раз. Платить снова человеку не нужно."}


@router.post("/undelivered/{job_id}/drop")
async def delivery_drop(job_id: int, session: DbSession, user: CurrentUser):
    if not await jobs.drop_delivery(session, job_id):
        raise HTTPException(status_code=404, detail="Эта выдача уже завершена.")
    await session.commit()
    log.info("%s убрал выдачу %s из списка", user.username, job_id)
    return {"message": "Убрано из списка."}


async def _get(session, channel_id: int) -> Channel:
    channel = await session.get(Channel, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail="Канал не найден.")
    return channel


class ToggleRequest(BaseModel):
    active: bool


@router.post("/{channel_id}/toggle")
async def channel_toggle(
    channel_id: int, body: ToggleRequest, session: DbSession, user: CurrentUser
):
    channel = await _get(session, channel_id)

    try:
        await channel_service.set_active(session, channel, body.active)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await events.log_event(
        session,
        EventKind.admin_action,
        None,
        {"action": "channel", "channel": channel.title, "active": body.active, "by": user.username},
    )
    await session.commit()
    state = "выдаётся покупателям" if body.active else "больше не выдаётся"
    log.info("%s: канал «%s» %s", user.username, channel.title, state)
    return {"message": f"Канал «{channel.title}» {state}."}


@router.post("/{channel_id}/check")
async def channel_check(channel_id: int, session: DbSession, user: CurrentUser):
    """Сверить права бота и ссылку с Telegram."""
    channel = await _get(session, channel_id)
    bot = _bot()
    try:
        await channel_service.check(bot, session, channel)
    except channel_service.CheckFailed as problem:
        raise HTTPException(status_code=502, detail=str(problem)) from None
    finally:
        await bot.session.close()
    await session.commit()
    problem = channel_service.problem_of(channel)
    if problem:
        return {"message": f"«{channel.title}»: {problem[0]}."}
    return {"message": f"«{channel.title}»: всё в порядке, бот может впускать людей."}


@router.post("/{channel_id}/link")
async def channel_new_link(channel_id: int, session: DbSession, user: CurrentUser):
    """Новая ссылка вместо прежней. Вписать чужую нельзя: проверить, что она
    пускает только по заявке, бот не может."""
    channel = await _get(session, channel_id)
    bot = _bot()
    try:
        error = await channel_service.renew_link(bot, session, channel)
    finally:
        await bot.session.close()
    if error:
        raise HTTPException(
            status_code=400, detail=f"Ссылку выпустить не удалось. Нажмите «Проверить». {error}"
        )
    await session.commit()
    log.info("%s выпустил новую ссылку канала «%s»", user.username, channel.title)
    return {"message": "Новая ссылка готова, прежняя больше не действует."}


def _bot():
    if not settings.bot_token:
        raise HTTPException(status_code=400, detail="Сначала подключите бота в «Подключениях».")
    from app.telegram_api import make_bot

    return make_bot()


class ButtonRequest(BaseModel):
    button_title: str = ""


@router.post("/{channel_id}/button")
async def channel_set_button(
    channel_id: int, body: ButtonRequest, session: DbSession, user: CurrentUser
):
    """Короткое название канала на кнопке в боте."""
    channel = await _get(session, channel_id)
    title = (body.button_title or "").strip()
    if len(title) > 24:
        raise HTTPException(
            status_code=400,
            detail="Не длиннее 24 знаков: длиннее на кнопке в телефоне не помещается.",
        )
    channel.button_title = title or None
    await session.commit()
    return {"message": f"На кнопке будет: «{channel.button_label}»."}


@router.delete("/{channel_id}")
async def channel_delete(channel_id: int, session: DbSession, user: CurrentUser):
    channel = await _get(session, channel_id)
    title = channel.title

    # Канал из тарифа убирают сначала в тарифе: иначе покупка обещала бы
    # доступ, которого бот уже не выдаст.
    used = [
        tariff.title
        for tariff in await session.scalars(select(Tariff))
        if channel.access_code in tariff.features
    ]
    if used:
        raise HTTPException(
            status_code=400,
            detail="Канал входит в тариф: " + ", ".join(used) + ". Сначала уберите его оттуда.",
        )

    await session.delete(channel)
    await session.commit()

    log.info("%s удалил канал «%s»", user.username, title)
    return {
        "message": f"Канал «{title}» убран из списка. Если бот всё ещё его "
        "администратор, канал появится снова при следующем изменении прав."
    }


class AddRequest(BaseModel):
    ref: str


def _parse_ref(raw: str) -> int | str:
    """@имя, ссылка t.me/имя или числовой номер канала."""
    text = (raw or "").strip()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    text = text.strip("/")
    if text.startswith("+") or text.startswith("joinchat"):
        raise HTTPException(
            status_code=400,
            detail="По ссылке-приглашению канал не найти. Укажите @имя канала или его номер "
            "(-100…). Для закрытого канала без имени: уберите бота из администраторов "
            "и добавьте снова — канал появится здесь сам.",
        )
    if re.fullmatch(r"-?[0-9]{1,18}", text):
        return int(text)
    if not text:
        raise HTTPException(status_code=400, detail="Укажите @имя канала или его номер.")
    return text if text.startswith("@") else f"@{text}"


@router.post("", status_code=201)
async def channel_add(body: AddRequest, session: DbSession, user: CurrentUser):
    ref = _parse_ref(body.ref)

    bot = _bot()
    try:
        try:
            chat = await bot.get_chat(ref)
        except Exception as exc:  # noqa: BLE001 — Telegram отвечает текстом
            raise HTTPException(
                status_code=400,
                detail=f"Telegram не нашёл канал {ref}. Проверьте имя или номер "
                "и что бот добавлен в канал.",
            ) from exc

        if chat.type != "channel":
            raise HTTPException(status_code=400, detail="Это не канал, а чат или пользователь.")

        me = await bot.get_me()
        try:
            member = await bot.get_chat_member(chat.id, me.id)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=400, detail="Бот не состоит в этом канале. Добавьте его администратором."
            ) from exc

        if member.status not in ("administrator", "creator"):
            raise HTTPException(
                status_code=400,
                detail="Бот в канале, но не администратор. Сделайте его администратором с правом "
                "«Добавление подписчиков».",
            )

        channel, link_error = await channel_service.remember(bot, session, chat, member)
        await events.log_event(
            session,
            EventKind.admin_action,
            None,
            {"action": "channel_add", "channel": channel.title, "by": user.username},
        )
        await session.commit()
    finally:
        await bot.session.close()

    log.info("%s добавил канал «%s» вручную", user.username, channel.title)
    message = f"Канал «{channel.title}» добавлен. Включите выдачу и добавьте его в тариф."
    problem = channel_service.problem_of(channel)
    if problem:
        message = f"Канал «{channel.title}» добавлен, но {problem[0]}."
    if link_error:
        message += f" Ссылку с заявкой бот выпустить не смог: {link_error}"
    return {"id": channel.id, "message": message}
