"""Общее для всех разделов API панели: сессия базы, вход, права.

Вход, роли и защита от подделки запроса — в модуле app/admin_auth:
он переносится в другие проекты целиком. Здесь только привычные
разделам имена, чтобы ни один обработчик не пришлось переписывать.
"""

from __future__ import annotations

from urllib.parse import quote

from app.admin_auth import deps as admin_deps

# Сессия базы на запрос — та же функция, что у проверки входа: так
# вход и обработчик делят одно подключение (FastAPI кеширует зависимость
# по функции). Откат при ошибке — внутри неё.
get_db = admin_deps.get_db
DbSession = admin_deps.Db

# Кто вошёл: поля username, display_name, role, can_edit, is_owner.
CurrentUser = admin_deps.CurrentAdmin
OwnerUser = admin_deps.OwnerAdmin

require_panel_header = admin_deps.panel_header
require_write_access = admin_deps.write_access


def attachment_header(filename: str) -> str:
    """Заголовок для скачивания файла с русским именем.

    Имя пишется дважды: латиницей для старых браузеров и в кодировке
    UTF-8 для остальных. Без второй записи «Оплаченные.xlsx» приезжает
    набором вопросительных знаков.
    """
    fallback = filename.encode("ascii", "ignore").decode() or "export.xlsx"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename)}"
