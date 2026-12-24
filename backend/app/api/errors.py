"""Ошибки формы человеческими словами.

FastAPI на неверное поле отвечает списком объектов на английском. Панель
показывает ответ сервера как есть, поэтому переводим его здесь, один раз
на все разделы.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

FIELDS = {
    "title": "Название",
    "name": "Название",
    "subtitle": "Подзаголовок",
    "button_title": "Надпись на кнопке",
    "description": "Описание",
    "text": "Текст",
    "body": "Текст",
    "price": "Цена",
    "tokens": "Токены",
    "delta": "Количество",
    "free": "Бесплатные попытки",
    "prompt": "Задание нейросети",
    "user_limit": "Лимит на человека",
    "total_limit": "Общий лимит",
    "delay_minutes": "Время отправки",
    "quiet_from": "Начало тихих часов",
    "quiet_to": "Конец тихих часов",
    "note": "Заметка",
    "reason": "Причина",
    "file": "Файл",
}


def explain(error: dict) -> str:
    place = [part for part in error.get("loc", ()) if isinstance(part, str)]
    field = next((FIELDS[part] for part in reversed(place) if part in FIELDS), "")
    kind, ctx = error.get("type", ""), error.get("ctx") or {}

    if kind == "string_too_long":
        what = f"не длиннее {ctx.get('max_length')} знаков"
    elif kind in ("missing", "string_too_short"):
        what = "нужно заполнить"
    elif kind == "greater_than_equal":
        what = f"не меньше {ctx.get('ge')}"
    elif kind == "less_than_equal":
        what = f"не больше {ctx.get('le')}"
    elif kind.startswith(("int", "float", "decimal", "finite")):
        what = "нужно число"
    else:
        what = "проверьте значение"
    return f"{field}: {what}." if field else f"Не получилось сохранить: {what}."


async def invalid_form(request: Request, exc: RequestValidationError) -> JSONResponse:
    texts = dict.fromkeys(explain(error) for error in exc.errors())
    return JSONResponse({"detail": " ".join(texts)}, status_code=422)


def install(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, invalid_form)
