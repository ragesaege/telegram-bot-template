"""Файлы вложений для предпросмотра в панели.

Отдельно от остальных разделов: картинку браузер запрашивает сам, через
<img src>, и заголовок панели прислать не может. Вход всё равно нужен:
CurrentUser проверяет сессию по cookie.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response

from app.api.deps import CurrentUser, DbSession
from app.models import BotMedia

router = APIRouter(prefix="/media", tags=["Вложения"])


@router.get("/{media_id}")
async def media_file(media_id: int, session: DbSession, user: CurrentUser):
    media = await session.get(BotMedia, media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Файл не найден.")
    await session.refresh(media, ["data"])
    return Response(
        content=media.data,
        media_type=media.mime or "application/octet-stream",
        headers={"Cache-Control": "private, max-age=86400"},
    )
