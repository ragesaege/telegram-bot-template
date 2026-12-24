"""Сервер приложения: панель, документы, уведомления об оплате.

Запуск в разработке:
    uvicorn app.api.main:app --reload

В контейнере команда задана в docker-compose.yml. Этот же процесс
применяет миграции при старте, поэтому бот ждёт его готовности.

--------------------------------------------------------------------------
Адрес этого процесса должен быть доступен из интернета по https: сюда
приходят уведомления об оплате, и без них доступ не выдаётся.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from app import crypto, logs
from app.api import errors, legal, pay, payments_webhook
from app.api.routers import router as panel_router
from app.db import dispose_engine, session_factory
from app.services import bot_blocks, followups, runtime, settings_service as cfg

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logs.setup()

    async with session_factory() as session:
        await cfg.ensure_defaults(session)
        await bot_blocks.ensure_defaults(session)
        await session.commit()
        # Заготовки напоминаний. Сама цепочка выключена, пока владелец не
        # перепишет тексты под себя.
        await followups.ensure_defaults(session)
        await session.commit()
        await runtime.load(session)

    problem = crypto.ready()
    if problem:
        log.error("%s Сохранить ключи подключений в панели не получится.", problem)
    watcher = asyncio.create_task(runtime.watch(session_factory))
    yield

    watcher.cancel()
    await dispose_engine()


app = FastAPI(
    title="Telegram-бот",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

errors.install(app)

app.include_router(payments_webhook.router)
app.include_router(legal.router)
app.include_router(pay.router)

# Панель: вход и все её разделы под /api.
# Проверки входа, роли и заголовка панели висят на сборном роутере
# (app/api/routers/__init__.py), а не на каждом обработчике.
app.include_router(panel_router)


@app.get("/health", include_in_schema=False)
async def health() -> PlainTextResponse:
    """Живость процесса.

    Проверять надо именно этот путь: на корень панели HEAD-запрос
    отвечает 405, потому что метод там не объявлен, и `curl -I /`
    выглядит как поломка при живом сервисе.
    """
    return PlainTextResponse("ok")
