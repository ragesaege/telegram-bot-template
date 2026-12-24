"""Адреса входа, сессий и списка доступа.

Подключается с префиксом /api:  /api/auth/...
"""

from __future__ import annotations

import logging
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from app.admin_auth import config, oidc, ratelimit, service
from app.admin_auth.deps import CurrentAdmin, Db, OwnerAdmin, panel_header
from app.admin_auth.models import AdminRole
from app.services import first_run
from app.services import settings_service as cfg

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["Вход"], dependencies=[Depends(panel_header)])


def _client_ip(request: Request) -> str:
    """Адрес человека — для ограничения попыток и списка сессий.

    uvicorn запущен с --proxy-headers --forwarded-allow-ips='*' и берёт
    адрес из X-Forwarded-For. Подделать его нельзя ТОЛЬКО потому, что
    перед панелью стоит Traefik: он выбрасывает присланный клиентом
    X-Forwarded-For и ставит настоящий адрес. При переносе в проект без
    Traefik (голый nginx наружу) — в nginx обязательно
    proxy_set_header X-Forwarded-For $remote_addr, а не
    $proxy_add_x_forwarded_for, иначе предел попыток обходится
    случайным заголовком.
    """
    return request.client.host if request.client else "?"


def _me(admin: service.Admin) -> dict:
    return {
        "username": admin.username,
        "display_name": admin.display_name,
        "role": admin.role.value,
        "role_label": admin.role.label,
        "can_edit": admin.can_edit,
        "is_owner": admin.is_owner,
        "telegram_id": admin.telegram_id,
    }


# ---------------------------------------------------------------------------
#  Вход и выход
# ---------------------------------------------------------------------------


@router.get("/options")
async def options(session: Db) -> dict:
    """Что показать на странице входа: название панели и настроен ли вход.
    Без настройки кнопка привела бы к ошибке Telegram."""
    return {
        "telegram": oidc.configured() is None,
        # Бота ещё подключают: вместо входа показать вкладку «Подключения»
        "setup": await first_run.is_open(session),
        "project_name": await cfg.project_name(session),
    }


def _back_to_login(message: str) -> RedirectResponse:
    """На страницу входа с понятной причиной — панель покажет её."""
    return RedirectResponse(f"/?login_error={quote(message)}", status_code=302)


@router.get("/oidc/start")
async def oidc_start(request: Request, session: Db) -> RedirectResponse:
    """Кнопка «Войти через Telegram»: уводим браузер на oauth.telegram.org."""
    problem = oidc.configured()
    if problem:
        log.error("Вход через Telegram не настроен: %s", problem)
        return _back_to_login(f"Вход не настроен на сервере: {problem}.")

    ip = _client_ip(request)
    if not ratelimit.allow(
        f"login:{ip}", limit=config.LOGIN_ATTEMPTS, window_seconds=config.LOGIN_WINDOW_SECONDS
    ):
        return _back_to_login("Слишком много попыток входа. Подождите пять минут.")

    url = await oidc.start(session, ip=ip)
    await session.commit()
    return RedirectResponse(url, status_code=302)


@router.get("/oidc/callback")
async def oidc_callback(
    request: Request,
    session: Db,
    code: str = "",
    state: str = "",
    error: str = "",
) -> RedirectResponse:
    """Возврат от Telegram. Успех — сессия и панель, иначе — вход с причиной."""
    ip = _client_ip(request)
    if error:
        # Человек нажал «Отмена» у Telegram — это не сбой.
        log.info("Вход через Telegram отменён с %s: %s", ip, error)
        return _back_to_login("Вход отменён.")

    try:
        claims = await oidc.finish(session, code=code, state=state)
        telegram_id = oidc.telegram_id(claims)
        admin = await service.resolve(session, telegram_id)
    except (oidc.OidcError, service.AccessError) as problem:
        await session.commit()  # state уже погашен — повтором не воспользоваться
        log.info("Отказ во входе в панель с %s: %s", ip, problem)
        return _back_to_login(str(problem))

    await service.touch_login(session, telegram_id, claims)
    await first_run.close(session)
    token = await service.open_session(
        session, admin.telegram_id, ip=ip, user_agent=request.headers.get("user-agent")
    )
    await session.commit()

    response = RedirectResponse("/", status_code=302)
    response.set_cookie(
        config.COOKIE_NAME,
        token,
        max_age=config.SESSION_MAX_DAYS * 24 * 3600,
        httponly=True,
        secure=config.COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    log.info("Вход в панель: %s (tg %s) с %s", admin.display_name, admin.telegram_id, ip)
    return response


@router.post("/logout")
async def logout(request: Request, response: Response, session: Db) -> dict:
    await service.close_session(session, request.cookies.get(config.COOKIE_NAME))
    await session.commit()
    response.delete_cookie(config.COOKIE_NAME, path="/", secure=config.COOKIE_SECURE)
    return {"message": "Вы вышли."}


@router.get("/me")
async def whoami(admin: CurrentAdmin, session: Db) -> dict:
    return {**_me(admin), "project_name": await cfg.project_name(session)}


# ---------------------------------------------------------------------------
#  Свои сессии
# ---------------------------------------------------------------------------


@router.get("/sessions")
async def my_sessions(admin: CurrentAdmin, session: Db) -> dict:
    rows = await service.active_sessions(session, admin.telegram_id)
    return {
        "sessions": [
            {
                "id": row.id,
                "created_at": cfg.local_iso(row.created_at),
                "last_seen_at": cfg.local_iso(row.last_seen_at),
                "ip": row.ip,
                "user_agent": row.user_agent,
                "is_current": row.id == admin.session_id,
            }
            for row in rows
        ]
    }


@router.delete("/sessions/{session_id}")
async def end_session(session_id: int, admin: CurrentAdmin, session: Db) -> dict:
    if not await service.revoke_one(session, admin.telegram_id, session_id):
        raise HTTPException(status_code=404, detail="Сессия не найдена или уже завершена.")
    await session.commit()
    return {"message": "Сессия завершена."}


@router.post("/sessions/end-others")
async def end_other_sessions(admin: CurrentAdmin, session: Db) -> dict:
    count = await service.close_all(session, admin.telegram_id, except_id=admin.session_id)
    await session.commit()
    return {"message": f"Завершено сессий на других устройствах: {count}."}


# ---------------------------------------------------------------------------
#  Список доступа — только владелец
# ---------------------------------------------------------------------------


@router.get("/staff")
async def staff_list(admin: CurrentAdmin, session: Db) -> dict:
    people = await service.listing(session)
    emergency = config.emergency_owner_ids()
    return {
        "people": [
            {
                "id": person.id,
                "telegram_id": person.telegram_id,
                "name": person.name,
                "username": person.username,
                "role": person.role.value,
                "role_label": person.role.label,
                "is_active": person.is_active,
                "is_me": person.telegram_id == admin.telegram_id,
                "is_emergency": person.telegram_id in emergency,
                "last_login_at": cfg.local_iso(person.last_login_at),
            }
            for person in people
        ],
        "roles": [{"value": role.value, "label": role.label} for role in AdminRole],
        "can_manage": admin.is_owner,
    }


class Grant(BaseModel):
    # Telegram ID числом или @username того, кто писал боту
    who: str = ""
    role: str = AdminRole.admin.value


def _role(value: str) -> AdminRole:
    try:
        return AdminRole(value)
    except ValueError:
        raise HTTPException(status_code=400, detail="Неизвестная роль.") from None


@router.post("/staff")
async def staff_grant(body: Grant, owner: OwnerAdmin, session: Db) -> dict:
    who = body.who.strip()
    if re.fullmatch(r"-?[0-9]{1,18}", who):
        telegram_id = int(who)
    elif who:
        telegram_id = await config.lookup_username(session, who.lstrip("@"))
        if telegram_id is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    "Такого ника нет среди тех, кто писал боту. Отправьте человеку "
                    "ссылку-приглашение — так ID узнавать не нужно."
                ),
            )
    else:
        raise HTTPException(status_code=400, detail="Укажите Telegram ID или @username.")

    try:
        await service.grant(session, telegram_id, _role(body.role), actor=owner)
    except service.AccessError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    await session.commit()
    return {"message": "Доступ выдан. Человек входит кнопкой «Войти через Telegram»."}


class Change(BaseModel):
    role: str | None = None
    is_active: bool | None = None


@router.patch("/staff/{account_id}")
async def staff_change(account_id: int, body: Change, owner: OwnerAdmin, session: Db) -> dict:
    try:
        await service.change(
            session,
            account_id,
            actor=owner,
            role=_role(body.role) if body.role else None,
            is_active=body.is_active,
        )
    except service.AccessError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    await session.commit()
    return {"message": "Сохранено."}


@router.delete("/staff/{account_id}")
async def staff_remove(account_id: int, owner: OwnerAdmin, session: Db) -> dict:
    try:
        await service.remove(session, account_id, actor=owner)
    except service.AccessError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    await session.commit()
    return {"message": "Учётная запись удалена."}


class Invite(BaseModel):
    role: str = AdminRole.admin.value


@router.post("/staff/invite")
async def staff_invite(body: Invite, owner: OwnerAdmin, session: Db) -> dict:
    if not config.bot_username():
        raise HTTPException(status_code=400, detail="Сначала подключите бота.")
    link = await service.create_invite(session, _role(body.role), actor=owner)
    await session.commit()
    return {
        "link": link,
        "hours": config.INVITE_HOURS,
        "message": "Ссылка создана. Она одноразовая и действует сутки.",
    }
