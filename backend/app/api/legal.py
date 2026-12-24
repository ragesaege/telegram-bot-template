"""Оферта и политика обработки данных по постоянным адресам /offer и /privacy.

Текст берётся из панели, раздел «Документы». Пока владелец его не
опубликовал, страницы нет: чужой или пустой договор показывать нельзя.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from app.api.deps import DbSession
from app.api.public_docs import _page, to_html
from app.config import settings
from app.enums import ConsentKind
from app.services import documents as document_service

router = APIRouter(tags=["legal"])

# Не кешируется никогда: вчерашняя редакция — это другой текст договора
NO_CACHE = "no-store, must-revalidate"


async def _show(session, kind: ConsentKind) -> HTMLResponse:
    document = await document_service.get(session, kind)
    if document is None or not document.is_published or not document.body:
        raise HTTPException(status_code=404, detail="Документ не опубликован.")
    return HTMLResponse(
        _page(document.title, to_html(document.body), settings.bot_link()),
        headers={"Cache-Control": NO_CACHE},
    )


@router.get("/offer", include_in_schema=False)
async def offer(session: DbSession) -> HTMLResponse:
    """Договор публичной оферты. Акцепт — это оплата."""
    return await _show(session, ConsentKind.offer)


@router.get("/privacy", include_in_schema=False)
async def privacy(session: DbSession) -> HTMLResponse:
    """Политика обработки персональных данных по 152-ФЗ."""
    return await _show(session, ConsentKind.privacy)
