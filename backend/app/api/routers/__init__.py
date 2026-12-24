"""API панели.

Все разделы собираются здесь под общий префикс /api и общие проверки.
Проверки висят на сборном роутере, а не на каждом обработчике: список
из сорока маршрутов рано или поздно разошёлся бы с кодом, и новый
обработчик появился бы без защиты — причём заметили бы это не сразу.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app import admin_auth
from app.api.routers import (
    broadcasts,
    channels,
    exports,
    followups,
    funnel,
    ai_setup,
    integrations,
    legal,
    media,
    onboarding,
    overview,
    payment_setup,
    payments,
    products,
    settings,
    sources,
    users,
)
from app.api.deps import require_panel_header, require_write_access

router = APIRouter(prefix="/api")

# Вход, «кто я» и список доступа — модуль app/admin_auth. До остальных
# проверок: вход обязан работать у того, кто ещё не вошёл.
router.include_router(admin_auth.router)

# Выгрузки открываются прямой ссылкой, поэтому без заголовка панели.
# Это безопасно: они ничего не меняют.
router.include_router(exports.router)
router.include_router(media.router)

# Бот и вход: права проверяет сам раздел, потому что сразу после установки
# войти ещё нельзя
router.include_router(integrations.router, dependencies=[Depends(require_panel_header)])

_guarded = APIRouter(
    dependencies=[Depends(require_panel_header), Depends(require_write_access)]
)
for module in (
    onboarding,
    overview,
    users,
    payments,
    products,
    channels,
    followups,
    funnel,
    broadcasts,
    sources,
    legal,
    settings,
    payment_setup,
    ai_setup,
):
    _guarded.include_router(module.router)

router.include_router(_guarded)
