"""Клиент API ЮKassa.

Свой, а не официальная библиотека `yookassa`. Причина одна и она серьёзная:
официальный пакет синхронный, внутри у него `requests`. Один такой вызов
из обработчика aiogram или из FastAPI останавливает весь цикл событий —
пока ЮKassa думает свои полторы секунды, бот не отвечает никому. Обходить
это через `to_thread` можно, но тогда от библиотеки остаётся только
сборка JSON, а её здесь тридцать строк.

Формат взаимодействия (https://yookassa.ru/developers/using-api/interaction-format):
  • базовый адрес https://api.yookassa.ru/v3/
  • авторизация — HTTP Basic: shopId в качестве логина, секретный ключ паролем
  • у каждого POST обязателен заголовок Idempotence-Key, до 64 символов;
    ЮKassa помнит ключ 24 часа и на повтор возвращает тот же результат,
    а не создаёт второй платёж
  • HTTP 500 НЕ означает неуспех: состояние платежа после него неизвестно,
    и выяснять его нужно отдельным GET, а не повтором создания
"""

from __future__ import annotations

import asyncio
import logging
from decimal import Decimal
from typing import Any

import aiohttp

from app.config import settings

log = logging.getLogger(__name__)

API_ROOT = "https://api.yookassa.ru/v3"

# Ограничения ЮKassa на поля запроса. Превышение — отказ с 400,
# поэтому режем на своей стороне и заранее.
DESCRIPTION_LIMIT = 128
METADATA_VALUE_LIMIT = 512

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class YooKassaError(Exception):
    """Ошибка обращения к ЮKassa с текстом, пригодным для лога."""

    def __init__(self, message: str, *, status: int | None = None, retriable: bool = False):
        super().__init__(message)
        self.status = status
        # Можно ли повторить запрос с тем же ключом идемпотентности
        self.retriable = retriable


def _saved_auth() -> aiohttp.BasicAuth:
    return aiohttp.BasicAuth(
        settings.yookassa_shop_id.strip(), settings.yookassa_secret_key.strip()
    )


def money(value: Decimal | float | int) -> str:
    """Сумма строкой с двумя знаками: ЮKassa принимает только такой вид.

    Именно строкой, а не числом. Число с плавающей точкой однажды приедет
    как 199.89999999999998, и платёж уйдёт на копейку меньше.
    """
    return f"{Decimal(str(value)).quantize(Decimal('0.01'))}"


async def _request(
    method: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    idempotence_key: str | None = None,
    auth: aiohttp.BasicAuth | None = None,
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    if idempotence_key:
        headers["Idempotence-Key"] = idempotence_key[:64]

    url = f"{API_ROOT}{path}"

    # Сетевые сбои и 5xx повторяем: ЮKassa отвечает через интернет,
    # и разовый обрыв не должен стоить человеку оплаты. Повтор безопасен
    # ровно потому, что ключ идемпотентности тот же.
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            async with aiohttp.ClientSession(timeout=REQUEST_TIMEOUT) as http:
                async with http.request(
                    method, url, json=payload, headers=headers, auth=auth or _saved_auth()
                ) as response:
                    text = await response.text()
                    if response.status >= 500:
                        raise YooKassaError(
                            f"ЮKassa ответила {response.status}: {text[:300]}",
                            status=response.status,
                            retriable=True,
                        )
                    try:
                        data = await response.json(content_type=None)
                    except Exception:  # noqa: BLE001
                        raise YooKassaError(
                            f"ЮKassa вернула не JSON: {text[:300]}",
                            status=response.status,
                        ) from None

                    if response.status >= 400:
                        code = (data or {}).get("code", "")
                        description = (data or {}).get("description", text[:300])
                        raise YooKassaError(
                            f"ЮKassa отказала ({response.status} {code}): {description}",
                            status=response.status,
                        )
                    return data or {}

        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            last_error = YooKassaError(f"Сеть до ЮKassa: {exc}", retriable=True)
        except YooKassaError as exc:
            if not exc.retriable:
                raise
            last_error = exc

        if attempt < 2:
            await asyncio.sleep(1.5 * (attempt + 1))

    raise last_error or YooKassaError("ЮKassa недоступна")


async def create_payment(
    *,
    idempotence_key: str,
    amount: Decimal,
    description: str,
    return_url: str,
    metadata: dict[str, Any] | None = None,
    receipt: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Создать платёж и получить ссылку на оплату.

    `capture: true` — деньги списываются сразу, без отдельного подтверждения.
    Для продажи доступа это правильный режим: держать средства в холде
    незачем, товар выдаётся мгновенно.
    """
    payload: dict[str, Any] = {
        "amount": {"value": money(amount), "currency": "RUB"},
        "capture": True,
        "confirmation": {"type": "redirect", "return_url": return_url},
        "description": (description or "")[:DESCRIPTION_LIMIT],
    }
    if metadata:
        payload["metadata"] = {
            str(key)[:32]: str(value)[:METADATA_VALUE_LIMIT]
            for key, value in list(metadata.items())[:16]
        }
    if receipt:
        payload["receipt"] = receipt

    return await _request(
        "POST", "/payments", payload=payload, idempotence_key=idempotence_key
    )


async def get_payment(payment_id: str) -> dict[str, Any]:
    """Текущее состояние платежа по данным ЮKassa.

    Это единственный источник правды об оплате. Тело уведомления,
    пришедшего на вебхук, источником правды не является: ЮKassa его
    не подписывает, и прислать такое может кто угодно.
    """
    return await _request("GET", f"/payments/{payment_id}")


async def check_keys(shop_id: str, secret_key: str) -> dict[str, Any]:
    """Подходят ли ключи. Ничего не создаёт и не списывает.

    Список платежей доступен любому магазину, поэтому ключ проверяется им.
    Сведения о магазине (`/me`) — дополнение: по ним видно, тестовый ли он.
    Документация обещает этот метод не всем, поэтому отказ не ошибка.
    """
    auth = aiohttp.BasicAuth(shop_id, secret_key)
    await _request("GET", "/payments?limit=1", auth=auth)
    try:
        return await _request("GET", "/me", auth=auth)
    except YooKassaError as exc:
        log.info("Сведения о магазине ЮKassa недоступны: %s", exc)
        return {}
