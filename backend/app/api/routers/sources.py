"""Метки источников: ссылки для площадок и отчёт по ним.

Метка заводится заранее, до первого перехода: владелец отдаёт блогеру
ссылку и QR-код, а люди по ней придут потом.
"""

from __future__ import annotations

import logging
from io import BytesIO

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from app.api.deps import DbSession, CurrentUser
from app.config import settings as env
from app.models import Source
from app.services import sources as source_service

log = logging.getLogger(__name__)
router = APIRouter(prefix="/sources", tags=["Метки"])


def _funnel(data) -> dict:
    """Воронка метки в виде словаря.

    Сервис возвращает свой объект; раскладываем его здесь, чтобы форма
    ответа не менялась вслед за внутренним представлением.
    """
    return {
        "started": data.started,
        "opened": data.opened,
        "clicked": data.clicked,
        "paid": data.paid,
        "conversion": data.conversion,
    }


@router.get("")
async def source_list(session: DbSession, user: CurrentUser, days: int = Query(0)):
    items = await source_service.all_sources(session)

    return {
        "sources": [
            {
                "id": item.id,
                "code": item.code,
                "title": item.title,
                "note": item.note,
                "is_active": item.is_active,
                "link": env.bot_link(item.code),
                "funnel": _funnel(await source_service.funnel(session, item.code, days)),
            }
            for item in items
        ],
        # Те, кто пришёл без метки. Отдельной строкой, а не в общей сумме:
        # иначе органика растворяется в закупке и отчёт врёт.
        "direct": _funnel(await source_service.funnel(session, None, days)),
        "unknown": await source_service.unknown_codes(session),
        "periods": [
            {"value": value, "title": title} for value, title in source_service.PERIODS
        ],
        "days": days,
        "bot_username": env.bot_username,
    }


class NewSource(BaseModel):
    code: str = ""
    title: str = ""
    note: str = ""


@router.post("", status_code=201)
async def source_create(body: NewSource, session: DbSession, user: CurrentUser):
    clean_code = source_service.normalize_code(body.code)
    if not clean_code:
        raise HTTPException(
            status_code=400,
            detail=(
                "Код метки — только латиница, цифры, дефис и подчёркивание, "
                "от 2 до 64 символов. Кириллица в ссылке Telegram теряется."
            ),
        )

    if await source_service.by_code(session, clean_code) is not None:
        raise HTTPException(
            status_code=409, detail=f"Метка {clean_code} уже существует."
        )

    clean_title = (body.title or "").strip()
    if not clean_title:
        raise HTTPException(status_code=400, detail="У метки должно быть название.")

    session.add(
        Source(
            code=clean_code,
            title=clean_title,
            note=(body.note or "").strip() or None,
        )
    )
    await session.commit()
    log.info("%s завёл метку %s", user.username, clean_code)
    return {"message": f"Метка {clean_code} создана."}


class EditSource(BaseModel):
    title: str = ""
    note: str = ""
    is_active: bool = True


@router.patch("/{source_id}")
async def source_save(
    source_id: int, body: EditSource, session: DbSession, user: CurrentUser
):
    source = await session.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Метка не найдена.")

    clean_title = (body.title or "").strip()
    if not clean_title:
        raise HTTPException(status_code=400, detail="У метки должно быть название.")

    # Код не меняется никогда: он уже роздан площадкам, и правка здесь
    # означала бы, что все существующие ссылки перестают учитываться.
    source.title = clean_title
    source.note = (body.note or "").strip() or None
    source.is_active = bool(body.is_active)

    await session.commit()
    return {"message": "Сохранено."}


@router.delete("/{source_id}")
async def source_delete(source_id: int, session: DbSession, user: CurrentUser):
    """Удалить метку.

    Люди, пришедшие по ней, остаются — у них в карточке сохранится код.
    Пропадёт только название и расходы, то есть метка превратится
    в «неизвестный код» в отчёте.
    """
    source = await session.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Метка не найдена.")

    code = source.code
    await session.delete(source)
    await session.commit()
    log.info("%s удалил метку %s", user.username, code)
    return {"message": "Метка удалена."}


@router.get("/{code}/qr.svg")
async def source_qr(code: str, session: DbSession, user: CurrentUser):
    """QR-код ссылки с меткой.

    SVG, а не картинка: рисуется на лету, не требует Pillow и одинаково
    хорошо печатается на визитке и на баннере.
    """
    import qrcode
    import qrcode.image.svg

    clean = source_service.normalize_code(code)
    if not clean or not env.bot_username:
        return Response(status_code=404)

    image = qrcode.make(env.bot_link(clean), image_factory=qrcode.image.svg.SvgPathImage)
    buffer = BytesIO()
    image.save(buffer)

    return Response(
        content=buffer.getvalue(),
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=3600"},
    )
