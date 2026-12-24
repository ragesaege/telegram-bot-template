"""Личная ссылка на страницу оплаты: кнопка «Оплатить» в карточке тарифа.

По правилам Telegram цифровые товары внутри приложения продаются только
за Stars, поэтому счёта в чате нет: кнопка открывает страницу на домене
панели, и платёж создаётся уже там (api/pay.py).

В ссылке записано, кто платит, за какой тариф и до какого дня она живёт.
Всё это подписано ключом установки, поэтому подобрать или исправить её
нельзя, а хранить в базе нечего. Доступа ссылка не даёт: тот, кому её
переслали, может только заплатить за её хозяина.

Подпись стоит после «#». Эту часть адреса браузер на сервер не
отправляет, и она не попадает ни в журналы, ни в Referer.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from app import crypto
from app.config import settings

LIFETIME = 30 * 24 * 3600
_PURPOSE = "pay-link"


@dataclass(frozen=True, slots=True)
class PayLink:
    user_id: int
    tariff_id: int


def code_for(user_id: int, tariff_id: int) -> str:
    body = f"{user_id}.{tariff_id}.{int(time.time()) + LIFETIME}"
    return f"{body}.{crypto.sign(_PURPOSE, body)}"


def url_for(user_id: int, tariff_id: int) -> str:
    """Пустая строка — страницу открыть негде: у панели нет адреса с https."""
    base = settings.admin_public_url
    if not base.startswith("https://") or crypto.ready():
        return ""
    return f"{base}/pay#{code_for(user_id, tariff_id)}"


def read(code: str) -> PayLink | None:
    """None — ссылка подделана, испорчена или устарела."""
    body, _, signature = (code or "").rpartition(".")
    parts = body.split(".")
    if len(parts) != 3 or not all(part.isascii() and part.isdigit() for part in parts):
        return None
    if crypto.ready() or not crypto.verify(_PURPOSE, body, signature):
        return None
    user_id, tariff_id, until = map(int, parts)
    return PayLink(user_id, tariff_id) if until > time.time() else None
