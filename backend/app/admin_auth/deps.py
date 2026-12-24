"""Зависимости FastAPI для закрытых разделов панели.

    CurrentAdmin   вошёл — иначе 401
    OwnerAdmin     вошёл и владелец — иначе 403
    WriteAccess    вешается на роутер целиком: наблюдателю запрещено
                   всё, что меняет данные
    panel_header   то же — защита от подделки запроса с чужого сайта
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_auth import config, service
from app.admin_auth.service import Admin
from app.db import session_factory

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


async def get_db() -> AsyncIterator[AsyncSession]:
    """Сессия базы на запрос.

    Проект берёт для своих разделов ЭТУ ЖЕ функцию (app/api/deps.py):
    FastAPI кеширует зависимость на запрос по самой функции, и проверка
    входа с обработчиком делят одно подключение, а не открывают два.
    """
    async with session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


Db = Annotated[AsyncSession, Depends(get_db)]


async def current_admin(request: Request, session: Db) -> Admin:
    """Кто вошёл. Не вошёл — 401, а не перенаправление: панель получает
    ответы через fetch и HTML страницы входа приняла бы за данные."""
    admin = await service.admin_by_token(session, request.cookies.get(config.COOKIE_NAME))
    if admin is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Нужно войти.")
    return admin


CurrentAdmin = Annotated[Admin, Depends(current_admin)]


async def owner_only(admin: CurrentAdmin) -> Admin:
    """Прятать пункт меню — не защита; защита здесь."""
    if not admin.is_owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Этот раздел доступен только владельцу.",
        )
    return admin


OwnerAdmin = Annotated[Admin, Depends(owner_only)]


async def panel_header(request: Request) -> None:
    """Пропускает изменяющие запросы только от самой панели.

    Форма со стороннего сайта не может отправить произвольный заголовок:
    браузер разрешает это только fetch, а тот упирается в CORS, которого
    у панели нет. Читающие запросы не трогаем — выгрузки открываются
    прямой ссылкой.
    """
    if request.method in SAFE_METHODS:
        return
    if request.headers.get("X-Panel") != "1":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Запрос пришёл не из панели."
        )


async def write_access(request: Request, admin: CurrentAdmin) -> Admin:
    """Наблюдателю — только чтение. Смотрит на метод, а не на список
    маршрутов: новый обработчик не окажется без проверки."""
    if request.method in SAFE_METHODS:
        return admin
    if not admin.can_edit:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Роль «Наблюдатель» может только просматривать данные "
                "и делать выгрузки. Изменения недоступны."
            ),
        )
    return admin
