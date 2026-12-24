"""Настройки: тексты бота, документы, контакт поддержки.

Всё, что здесь есть, правится без перезапуска и без разработчика.
Токен бота и ключи оплаты вводят в «Подключениях», а домен и доступ к базе
задаёт установщик в файле .env.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import DbSession, CurrentUser
from app.services import markup
from app.services import settings_service as cfg

log = logging.getLogger(__name__)
router = APIRouter(prefix="/settings", tags=["Настройки"])


@router.get("")
async def settings_page(session: DbSession, user: CurrentUser):
    values = await cfg.load_all(session, force=True)

    # Настройки сервера (ключи ЮKassa, домен, адрес уведомлений) здесь
    # намеренно не показываются: это не решения владельца продукта,
    # менять их из панели нельзя.
    return {
        "sections": list(cfg.SECTIONS),
        "params": [
            {
                "key": param.key,
                "title": param.title,
                "kind": param.kind,
                "section": param.section,
                "hint": param.hint,
                "default": param.default,
                "value": values.get(param.key, param.default),
                # Совпадает ли текст с заводским. Нужно владельцу: по
                # этой пометке видно, что он уже правил, а что осталось
                # как было при установке.
                "is_default": values.get(param.key, param.default).strip()
                == param.default.strip(),
            }
            for param in cfg.PANEL_PARAMS
        ],
    }


class SaveRequest(BaseModel):
    values: dict[str, str | bool | int]


@router.post("/save")
async def settings_save(body: SaveRequest, session: DbSession, user: CurrentUser):
    """Сохранить значения формы.

    Ключи берём из реестра параметров, а не из того, что прислал браузер:
    иначе подделанный запрос записал бы в настройки что угодно, включая
    ключи, которых там быть не должно.
    """
    problems: list[str] = []
    saved = 0

    for param in cfg.PANEL_PARAMS:
        if param.key not in body.values:
            continue

        incoming = body.values[param.key]

        if param.kind == "bool":
            value = "1" if incoming else "0"
        elif param.kind == "int":
            raw = str(incoming).strip()
            if raw and not raw.lstrip("-").isdigit():
                problems.append(f"«{param.title}»: нужно целое число")
                continue
            value = raw or param.default
        elif param.kind == "textarea":
            # Сломанная разметка ловится здесь, а не в момент отправки
            # сообщения человеку: Telegram отказался бы принять такой
            # текст, и человек получил бы молчание вместо экрана.
            raw = str(incoming)
            found = markup.validate(raw)
            if found:
                problems.append(f"«{param.title}»: {' '.join(found)}")
                continue
            value = raw
        else:
            value = str(incoming).strip()

        await cfg.set_value(session, param.key, value)
        saved += 1

    await session.commit()
    log.info("%s изменил настройки (%s полей)", user.username, saved)

    if problems:
        return {
            "message": "Часть полей не сохранена — " + "; ".join(problems),
            "problems": problems,
        }
    return {"message": "Настройки сохранены.", "problems": []}


@router.post("/reset/{key}")
async def settings_reset(key: str, session: DbSession, user: CurrentUser):
    """Вернуть один текст к заводскому.

    Нужно, потому что правки владельца живут в базе и деплой их не
    трогает: когда заводской текст исправлен намеренно, доставить его
    в работающего бота больше нечем.
    """
    from fastapi import HTTPException

    param = cfg.BY_KEY.get(key)
    if param is None:
        raise HTTPException(status_code=404, detail="Неизвестная настройка.")

    await cfg.set_value(session, key, param.default)
    await session.commit()
    log.info("%s сбросил настройку %s к заводской", user.username, key)
    return {"message": f"«{param.title}» — вернули заводской текст.", "value": param.default}
