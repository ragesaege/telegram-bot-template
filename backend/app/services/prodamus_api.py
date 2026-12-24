"""Клиент платёжной формы Продамуса.

Документация: https://help.prodamuspay.ru/kanaly-prodazh/tekhnicheskaya-dokumentaciya

Отличия от ЮKassa, из-за которых здесь всё устроено иначе:

  * спросить состояние платежа нельзя, такого метода у Продамуса нет.
    Единственное подтверждение оплаты — уведомление, поэтому оно проверяется
    по подписи, и при сбое у нас отвечаем ошибкой, чтобы его прислали снова;
  * ссылка приходит простым текстом, а не JSON;
  * у ссылки нет срока жизни: неоплаченный счёт висит `pending`, пока
    клиент не оплатит его или Продамус не отзовёт заказ. Бот не закрывает
    его по таймеру, как ссылку ЮKassa.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, urlencode

import aiohttp

from app import crypto
from app.config import settings
from app.models import Payment

log = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class ProdamusError(Exception):
    """Не удалось получить ссылку на оплату."""


def _strings(value: Any) -> Any:
    """Все значения строками, как требует подпись."""
    if isinstance(value, dict):
        return {str(key): _strings(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_strings(item) for item in value]
    return "" if value is None else str(value)


def _digest(data: Any, secret: str, *, unicode_escape: bool, slash_escape: bool) -> str:
    text = json.dumps(data, ensure_ascii=unicode_escape, separators=(",", ":"), sort_keys=True)
    if slash_escape:
        text = text.replace("/", "\\/")
    return hmac.new(secret.encode(), text.encode(), hashlib.sha256).hexdigest()


def sign(data: dict[str, Any], secret: str) -> str:
    """Подпись запроса: значения строками, ключи по алфавиту, «/» экранирован."""
    return _digest(_strings(data), secret, unicode_escape=False, slash_escape=True)


def verify(data: dict[str, Any], signature: str, secret: str) -> bool:
    """Проверить подпись уведомления.

    Документация и готовые библиотеки расходятся в том, экранировать ли «/»
    и кириллицу. Все варианты — HMAC на нашем секрете, подделать ни один
    нельзя, поэтому принимаем любой, а не теряем настоящую оплату.
    """
    if not signature or not secret:
        return False
    wanted = signature.strip().lower()
    strings = _strings(data)
    for payload in (strings, data):
        for unicode_escape in (False, True):
            for slash_escape in (True, False):
                got = _digest(
                    payload, secret, unicode_escape=unicode_escape, slash_escape=slash_escape
                )
                if hmac.compare_digest(got, wanted):
                    return True
    return False


def _flatten(data: dict[str, Any]) -> list[tuple[str, str]]:
    """{"products": [{"name": "x"}]} в products[0][name]=x для формы."""
    result: list[tuple[str, str]] = []

    def walk(prefix: str, value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                walk(f"{prefix}[{key}]" if prefix else str(key), item)
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                walk(f"{prefix}[{index}]", item)
        else:
            result.append((prefix, "" if value is None else str(value)))

    walk("", data)
    return result


_INDEX = re.compile(r"\[([^\]]*)\]")


def parse_form(raw: str) -> dict[str, Any]:
    """Тело уведомления в обычный словарь: products[0][name] станет вложенным."""
    root: dict[str, Any] = {}
    for name, value in parse_qsl(raw, keep_blank_values=True):
        head = name.split("[", 1)[0]
        path = [head, *_INDEX.findall(name)]
        node = root
        for key in path[:-1]:
            node = node.setdefault(key, {})
        node[path[-1]] = value
    return _lists(root)


def _lists(node: Any) -> Any:
    """Словари с ключами 0, 1, 2 — это списки."""
    if not isinstance(node, dict):
        return node
    converted = {key: _lists(value) for key, value in node.items()}
    if converted and all(key.isdigit() for key in converted):
        return [converted[key] for key in sorted(converted, key=int)]
    return converted


def _order(
    *,
    payment_id: int | str,
    title: str,
    amount: Decimal,
    return_url: str,
    notification_url: str,
    do: str,
) -> dict[str, Any]:
    price = f"{Decimal(str(amount)).quantize(Decimal('0.01'))}"
    return {
        "do": do,
        "order_id": str(payment_id),
        # Номер нашего платежа ещё раз: уведомление возвращает _param_* как есть
        "_param_payment": str(payment_id),
        # Метка этой установки: к одной форме могут быть подключены и другие
        # боты или сайты со своей нумерацией заказов
        "_param_sign": crypto.sign("prodamus", str(payment_id)),
        "products": [{"name": title[:255], "price": price, "quantity": "1"}],
        "urlReturn": return_url,
        "urlSuccess": return_url,
        "urlNotification": notification_url,
        "paid_content": "Оплата прошла. Вернитесь в Telegram: доступ уже открыт в боте.",
    }


def order_number(data: dict[str, Any]) -> int | None:
    """Номер нашего платежа из уведомления."""
    number = str(data.get("_param_payment") or data.get("order_num") or "")
    return int(number) if re.fullmatch(r"[0-9]{1,9}", number) else None


def is_ours(data: dict[str, Any], payment: Payment) -> bool:
    """Заказ выставлен этим ботом, а не просто имеет такой же номер."""
    mark = str(data.get("_param_sign") or "")
    if mark:
        return crypto.verify("prodamus", str(payment.id), mark)
    # Свои параметры форма не вернула: узнаём заказ по названию товара
    products = data.get("products")
    first = products[0] if isinstance(products, list) and products else {}
    name = first.get("name") if isinstance(first, dict) else None
    return str(name or "").strip() == (payment.tariff_title or "").strip()[:255]


async def _post(url: str, fields: list[tuple[str, str]]) -> tuple[int, str]:
    async with aiohttp.ClientSession(timeout=REQUEST_TIMEOUT) as http:
        async with http.post(url, data=fields) as response:
            return response.status, await response.text()


async def _ask_link(form: str, secret: str, order: dict[str, Any]) -> str | None:
    """Попросить ссылку. None — форма ответила, но ссылки в ответе нет."""
    fields = _flatten({**order, "signature": sign(order, secret)})
    for attempt in range(3):
        try:
            status, text = await _post(f"{form}/", fields)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            log.warning("Сеть до Продамуса, попытка %s: %s", attempt + 1, exc)
            if attempt == 2:
                raise ProdamusError(f"Сеть до Продамуса: {exc}") from exc
            await asyncio.sleep(1.5 * (attempt + 1))
            continue
        link = text.strip()
        if status < 400 and link.startswith("https://") and " " not in link and "<" not in link:
            return link
        log.warning("Продамус не вернул ссылку (%s): %s", status, text[:200])
        break
    return None


async def check_form(form: str, secret: str, *, return_url: str, notification_url: str) -> bool:
    """Отдаёт ли форма ссылку на заказ. Денег не списывает.

    Подтверждает адрес формы. Секретный ключ до конца проверяет только
    первое уведомление с верной подписью: другого способа у Продамуса нет.
    """
    order = _order(
        payment_id="check", title="Проверка подключения", amount=Decimal("100"),
        return_url=return_url, notification_url=notification_url, do="link",
    )
    return await _ask_link(form, secret, order) is not None


async def create_link(
    *,
    payment_id: int,
    title: str,
    amount: Decimal,
    return_url: str,
    notification_url: str,
) -> str:
    """Ссылка на оплату.

    В таблице параметров документации указан do=pay, а в её примерах do=link
    с текстовым ответом. Просим do=link; если ссылка не пришла, отдаём
    подписанную ссылку do=pay: она открывает ту же форму.
    """
    form = settings.prodamus_form_url.strip().rstrip("/")
    secret = settings.prodamus_secret_key.strip()
    common = {
        "payment_id": payment_id,
        "title": title,
        "amount": amount,
        "return_url": return_url,
        "notification_url": notification_url,
    }

    link = await _ask_link(form, secret, _order(do="link", **common))
    if link:
        return link

    order = _order(do="pay", **common)
    return f"{form}/?{urlencode(_flatten({**order, 'signature': sign(order, secret)}))}"
