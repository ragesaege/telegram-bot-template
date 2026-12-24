"""Выгрузки в Excel.

Отдельным разделом, а не кнопкой внутри каждого списка: выгрузка
открывается прямой ссылкой из адресной строки, минуя клиент API —
браузер должен получить файл, а не разбирать JSON. Поэтому здесь
обычные GET без заголовка панели.
"""

from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import Response

from app.api.deps import DbSession, CurrentUser
from app.api.deps import attachment_header
from app.services import export, segments

router = APIRouter(prefix="/export", tags=["Выгрузки"])

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/users")
async def users_xlsx(
    session: DbSession, user: CurrentUser, segment: str = Query("all")
):
    chosen = segments.get(segment)
    content = await export.users_xlsx(session, chosen.key)
    return Response(
        content=content,
        media_type=XLSX,
        headers={"Content-Disposition": attachment_header(f"{chosen.title}.xlsx")},
    )


@router.get("/payments")
async def payments_xlsx(
    session: DbSession, user: CurrentUser, only_paid: int = Query(0)
):
    content = await export.payments_xlsx(session, only_paid=bool(only_paid))
    name = "Оплаченные.xlsx" if only_paid else "Платежи.xlsx"
    return Response(
        content=content,
        media_type=XLSX,
        headers={"Content-Disposition": attachment_header(name)},
    )
