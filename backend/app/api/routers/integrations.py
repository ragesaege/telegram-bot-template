"""Подключения: бот, вход через Telegram, связь с Telegram.

Меняет их только владелец: ключ бота это и есть сам бот. Сохранённые
ключи наружу не отдаём никогда, только маску и итог проверки.

Сразу после установки войти ещё нельзя, поэтому бот и вход доступны без
него, пока открыт первый запуск (app/services/first_run.py). Связь с
Telegram к этому не относится: через чужой переходник утёк бы токен.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app import crypto
from app.admin_auth import config, oidc, ratelimit, service
from app.admin_auth.deps import owner_only
from app.api.deps import DbSession
from app.config import settings
from app.services import bot_connection, first_run, runtime
from app.services import settings_service as cfg
from app.services.bot_connection import ConnectionProblem

router = APIRouter(prefix="/integrations", tags=["Подключения"])


async def owner_or_first_run(request: Request, session: DbSession) -> None:
    admin = await service.admin_by_token(session, request.cookies.get(config.COOKIE_NAME))
    if admin is not None:
        if not admin.is_owner:
            raise _refuse("Этот раздел доступен только владельцу.", 403)
        return
    if not await first_run.is_open(session):
        raise _refuse("Нужно войти.", 401)
    address = request.client.host if request.client else "?"
    if request.method != "GET" and not ratelimit.allow(
        f"setup:{address}", limit=config.LOGIN_ATTEMPTS, window_seconds=config.LOGIN_WINDOW_SECONDS
    ):
        raise _refuse("Слишком много попыток. Подождите пять минут.", 429)


FirstRun = Depends(owner_or_first_run)

# Бот отмечается раз в полминуты: дольше молчит — значит не работает
ALIVE_FOR = timedelta(seconds=100)


def _refuse(text: str, status: int = 400) -> HTTPException:
    return HTTPException(status_code=status, detail=text)


def _need_key() -> None:
    problem = crypto.ready()
    if problem:
        raise _refuse(f"{problem} Попросите Codex проверить установку.", 500)


async def _running(session) -> bool:
    """Работает ли бот именно с нынешними настройками."""
    mark = await runtime.get_status(session, bot_connection.ALIVE)
    return bool(
        mark
        and datetime.now(UTC) - mark.checked_at < ALIVE_FOR
        and (mark.data or {}).get("fingerprint") == runtime.bot_fingerprint()
    )


@router.get("", dependencies=[FirstRun])
async def overview(session: DbSession) -> dict:
    await runtime.load(session)
    status = await runtime.get_status(session, bot_connection.STATUS)
    login_problem = oidc.configured()
    panel = settings.admin_public_url
    return {
        "bot": {
            "connected": bool(settings.bot_token),
            "running": await _running(session),
            "name": (status.data or {}).get("name", "") if status else "",
            "username": settings.bot_username,
            "link": settings.bot_link(),
            "token_mask": crypto.mask(settings.bot_token),
            "ok": status.ok if status else None,
            "detail": status.detail if status else "",
            "checked_at": cfg.local_iso(status.checked_at) if status else None,
            "problem": runtime.problems.get("bot_token", ""),
        },
        "login": {
            "ready": login_problem is None,
            "secret_mask": crypto.mask(settings.telegram_login_client_secret),
            # Ровно эти адреса вписывают в BotFather
            "allowed_urls": [panel, oidc.redirect_uri()] if panel else [],
        },
        "relay": {"url": settings.telegram_api_url},
    }


class Token(BaseModel):
    token: str = ""
    confirm: bool = False


@router.post("/bot", dependencies=[FirstRun])
async def connect_bot(body: Token, session: DbSession) -> dict:
    """Проверить токен в Telegram и только после этого сохранить."""
    _need_key()
    await runtime.load(session)
    token = body.token.strip()
    try:
        info = await bot_connection.probe(token)
    except ConnectionProblem as problem:
        raise _refuse(str(problem)) from None

    old_token = settings.bot_token
    old_id = bot_connection.token_bot_id(old_token)
    warnings = []
    if old_id is not None and old_id != info.id:
        warnings.append(
            f"Сейчас подключён @{settings.bot_username or old_id}, а это другой бот, "
            f"@{info.username}. Подписчики прежнего бота сообщений от нового не получат, пока "
            "сами его не запустят. Каналы нужно подключить заново, вход в панель через "
            "Telegram — настроить для нового бота сразу после замены."
        )
    if bot_connection.is_foreign_webhook(info.webhook):
        warnings.append(
            f"Бот @{info.username} уже подключён к другой программе. Если продолжить, "
            "сообщения начнут приходить сюда, а там бот замолчит."
        )
    if warnings and not body.confirm:
        return {"needs_confirm": True, "warnings": warnings}

    await bot_connection.connect(session, token, info)
    await session.commit()
    await runtime.load(session)
    if old_id is not None and old_id != info.id:
        await bot_connection.release(old_token)
    return {"message": f"Бот @{info.username} подключён.", "username": info.username}


@router.post("/bot/check", dependencies=[FirstRun])
async def check_bot(session: DbSession) -> dict:
    """Проверить уже сохранённый токен."""
    await runtime.load(session)
    if not settings.bot_token:
        raise _refuse("Бот ещё не подключён.")
    try:
        info = await bot_connection.probe(settings.bot_token)
    except ConnectionProblem as problem:
        await runtime.set_status(session, bot_connection.STATUS, ok=False, detail=str(problem))
        await session.commit()
        raise _refuse(str(problem)) from None
    await bot_connection.mark_checked(session, info)
    await session.commit()
    if not await _running(session):
        return {"message": "Токен верный, но бот ещё запускается. Проверьте через полминуты."}
    return {"message": f"@{info.username} на связи."}


class LoginSecret(BaseModel):
    secret: str = ""


@router.post("/login", dependencies=[FirstRun])
async def save_login(body: LoginSecret, session: DbSession) -> dict:
    """Client Secret для входа через Telegram."""
    _need_key()
    if not settings.bot_token:
        raise _refuse("Сначала подключите бота.")
    try:
        secret = bot_connection.clean_login_secret(body.secret)
    except ConnectionProblem as problem:
        raise _refuse(str(problem)) from None
    await runtime.save(session, telegram_login_client_secret=secret)
    await session.commit()
    await runtime.load(session)
    return {"message": "Сохранено. Теперь проверьте вход."}


class Relay(BaseModel):
    url: str = ""


@router.post("/relay", dependencies=[Depends(owner_only)])
async def save_relay(body: Relay, session: DbSession) -> dict:
    """Переходник к Telegram. Пустой адрес — ходить напрямую."""
    _need_key()
    url = body.url.strip().rstrip("/")
    if url and not re.fullmatch(r"https://[a-z0-9-]+(\.[a-z0-9-]+)+", url):
        raise _refuse("Нужен адрес вида https://имя.workers.dev, без пути после него.")
    if settings.bot_token:
        # Нерабочий адрес отрезал бы бота от Telegram, поэтому сначала проверка
        try:
            await bot_connection.probe(settings.bot_token, url)
        except ConnectionProblem as problem:
            raise _refuse(f"Прежняя настройка оставлена. {problem}") from None
    await runtime.save(session, telegram_api_url=url)
    await session.commit()
    await runtime.load(session)
    return {"message": "Сохранено." if url else "Бот снова ходит в Telegram напрямую."}
