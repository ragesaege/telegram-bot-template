"""Правка оферты и политики.

Раздел для владельца, а не для разработчика: текст документов меняется
чаще, чем код, и каждый раз просить об этом программиста — гарантия
того, что документ отстанет от действительности.

--------------------------------------------------------------------------
ПОЧЕМУ «НОВАЯ РЕДАКЦИЯ» — ОТДЕЛЬНАЯ ГАЛОЧКА

Согласие человека хранит адрес документа снимком и считается устаревшим,
когда адрес меняется. Номер редакции входит в адрес, поэтому увеличить
его — значит спросить согласие заново у всех, включая тех, кто уже
платил.

Иногда это ровно то, что нужно: изменилась цена, состав услуги, порядок
возврата. А иногда — нет: поправили опечатку, переставили запятую. Решает
это человек, а не код, потому что различие тут смысловое, а не
техническое.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.api.deps import DbSession, CurrentUser
from app.api.routers.serializers import moment
from app.enums import ConsentKind
from app.services import documents as document_service

log = logging.getLogger(__name__)
router = APIRouter(prefix="/documents", tags=["Документы"])


@router.get("")
async def document_list(session: DbSession, user: CurrentUser):
    existing = {doc.kind: doc for doc in await document_service.all_documents(session)}

    rows = []
    for kind in ConsentKind:
        document = existing.get(kind)
        rows.append(
            {
                "kind": kind.value,
                "label": kind.label,
                "title": document.title if document else "",
                "body": document.body if document else "",
                "version": document.version if document else 0,
                "is_published": document.is_published if document else False,
                "updated_at": moment(document.updated_at) if document else None,
                "length": len(document.body) if document else 0,
                "url": await document_service.public_url(session, kind),
                "sample": await document_service.sample(session, kind),
            }
        )

    return {"documents": rows, "base_url": document_service.base_url()}


class SaveDocument(BaseModel):
    title: str = ""
    body: str = ""
    publish: bool = False
    new_version: bool = False


@router.post("/{kind}")
async def save_document(
    kind: str, body: SaveDocument, session: DbSession, user: CurrentUser
):
    try:
        chosen = ConsentKind(kind)
    except ValueError:
        raise HTTPException(status_code=404, detail="Неизвестный документ.") from None

    try:
        document = await document_service.save(
            session,
            chosen,
            title=body.title,
            body=body.body,
            publish=body.publish,
            new_version=body.new_version,
        )
    except document_service.NotReady as problem:
        raise HTTPException(status_code=400, detail=str(problem)) from None
    await session.commit()

    log.info(
        "%s сохранил документ «%s» (редакция %s, опубликован: %s)",
        user.username,
        chosen.value,
        document.version,
        document.is_published,
    )

    if body.new_version and document.is_published:
        message = (
            f"Сохранено и опубликовано. Это редакция {document.version}: её адрес "
            "запишется в новые согласия."
        )
    elif document.is_published:
        message = "Сохранено и опубликовано."
    else:
        message = "Сохранено как черновик. Людям он пока не показывается."

    return {
        "message": message,
        "version": document.version,
        "is_published": document.is_published,
        "url": await document_service.public_url(session, chosen),
    }
