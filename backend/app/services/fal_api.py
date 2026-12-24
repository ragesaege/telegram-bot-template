"""Клиент fal.ai: очередь запросов и бесплатная проверка ключа.

Сверено с документацией fal.ai 24.12.2026:
  https://fal.ai/docs/model-apis/model-endpoints/queue
  https://fal.ai/docs/model-apis/errors
  https://fal.ai/docs/platform-apis/v1/models/pricing

Работаем через очередь, а не прямым вызовом. Запрос получает номер, и по
нему забирают тот же самый результат, сколько бы раз ни прервалась связь или
ни перезапустился сервер. При прямом вызове обрыв означал бы второй платный
запрос.

Ключа повтора у fal нет, поэтому саму отправку повторяем, только если
соединения не было вовсе. Во всех других случаях запрос мог дойти.

Фото загружаем в хранилище fal и передаём модели ссылку: так просит их
документация. Порядок загрузки взят из официального клиента fal-js
(libs/client/src/storage.ts). Ссылка живёт час.

Наружу уходят только фото и слова человека: ни имени, ни Telegram ID.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from decimal import Decimal
from typing import Any

import aiohttp

from app.config import settings

log = logging.getLogger(__name__)

QUEUE = "https://queue.fal.run"
STORAGE = "https://rest.fal.ai/storage/upload/initiate?storage_type=fal-cdn-v3"
PRICING = "https://api.fal.ai/v1/models/pricing"

REQUEST_SECONDS = 30
DOWNLOAD_SECONDS = 120
# Дольше этого запрос в очереди fal не ждёт: иначе он выполнился бы и
# списал деньги, когда человеку уже сказали «не получилось»
START_SECONDS = 120
# Результат остаётся в чате, у fal он не нужен дольше суток
KEEP_SECONDS = 24 * 3600
PHOTO_KEEP_SECONDS = 3600
# Модель, о которой спрашивают цену, чтобы проверить ключ
KNOWN_MODEL = "fal-ai/nano-banana-2/edit"


class FalError(Exception):
    """Сбой fal. `kind` — что случилось, текст — для владельца и журнала.

    `sent` — запрос мог дойти до модели, а значит, и стоить денег.
    """

    def __init__(self, kind: str, message: str, *, sent: bool = False) -> None:
        super().__init__(message)
        self.kind = kind
        self.sent = sent


# Что показать владельцу. У остальных видов — ответ fal как есть
ADVICE = {
    "key": "fal.ai не принял ключ. Создайте новый в кабинете fal.ai → API Keys и вставьте его.",
    "balance": "На счёте fal.ai закончились деньги. Пополните баланс: fal.ai → Billing.",
    "locked": "fal.ai заблокировал аккаунт. Снять блокировку может только их поддержка: support@fal.ai.",
    "geo": "fal.ai не пускает запросы из страны, где стоит ваш сервер. Нужен прокси в другой "
           "стране: поле «Прокси» в настройках нейросети.",
    "proxy": "Прокси не отвечает или не принял логин и пароль. Проверьте его адрес.",
    "model": "Модель этого сценария у fal.ai сейчас недоступна. Выключите сценарий или обновите шаблон.",
    "network": "Сервер не достучался до fal.ai. Повторите через минуту. Если так каждый раз, "
               "нужен прокси.",
    "busy": "fal.ai перегружен. Обычно проходит за несколько минут.",
}
TEMPORARY = ("network", "busy")


def _headers() -> dict[str, str]:
    return {"Authorization": f"Key {settings.fal_api_key.strip()}"}


async def _request(
    method: str, url: str, *, key: str | None = None, proxy: str | None = None,
    payload: dict | None = None, headers: dict | None = None,
) -> Any:
    auth = {"Authorization": f"Key {key}"} if key else _headers()
    proxy = settings.fal_proxy if proxy is None else proxy
    try:
        async with asyncio.timeout(REQUEST_SECONDS):
            async with aiohttp.ClientSession() as http:
                async with http.request(
                    method, url, json=payload, headers={**auth, **(headers or {})},
                    proxy=proxy or None,
                ) as answer:
                    body = await answer.text()
                    if answer.status >= 400:
                        raise _refusal(answer.status, body)
    except FalError:
        raise
    except (aiohttp.ClientProxyConnectionError, aiohttp.ClientHttpProxyError) as exc:
        raise FalError("proxy", ADVICE["proxy"]) from exc
    except aiohttp.ClientConnectorError as exc:
        raise FalError("network", ADVICE["network"]) from exc
    except (aiohttp.ClientError, TimeoutError) as exc:
        # Соединение было: на той стороне могли успеть принять запрос
        raise FalError("network", ADVICE["network"], sent=True) from exc
    try:
        return json.loads(body)
    except ValueError:
        raise FalError("other", f"fal.ai вернул не JSON: {_plain(body)[:200]}", sent=True) from None


def _plain(body: str) -> str:
    """Перед fal стоит хостинг, и его отказы — HTML-страницы, а не JSON."""
    if not body.lstrip().startswith("<"):
        return body
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", body)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def _reason(body: str) -> str:
    """Причина отказа своими словами fal.

    Из ответа берём только тип и сообщение: рядом fal возвращает эхо нашего
    запроса, и слова из него легко принять за причину.
    """
    try:
        data = json.loads(body)
    except ValueError:
        return _plain(body)
    if not isinstance(data, dict):
        return str(data)
    parts = [data.get("error_type"), data.get("type")]
    for item in (data.get("detail"), data.get("error")):
        for piece in item if isinstance(item, list) else [item]:
            if isinstance(piece, dict):
                parts += [piece.get("type"), piece.get("msg") or piece.get("message")]
            else:
                parts.append(piece)
    return ": ".join(str(part) for part in parts if part) or str(data.get("status") or "")


def _refusal(status: int | None, body: str) -> FalError:
    reason = _reason(body)
    low = reason.lower()
    if "content_policy" in low or "content policy" in low or "flagged" in low or "nsfw" in low:
        return FalError("moderation", "Фото или просьба не прошли правила fal.ai.", sent=True)
    if "request was blocked" in low or "vercel" in low:
        kind = "geo"
    elif "admin lock" in low:
        kind = "locked"
    elif status == 402 or "balance" in low or "insufficient" in low or "user is locked" in low:
        kind = "balance"
    elif status in (401, 403):
        kind = "key"
    elif status == 407:
        kind = "proxy"
    elif status == 404 or "no longer available" in low:
        kind = "model"
    elif status == 429 or (status or 0) >= 500 or re.search(r"internal|runner|downstream", low):
        kind = "busy"
    else:
        return FalError("other", f"fal.ai отказал ({status or 'ошибка'}): {reason[:300]}")
    log.warning("fal.ai: %s %s: %s", status, kind, reason[:300])
    # Ответ 5xx не говорит, принят ли запрос
    return FalError(kind, ADVICE[kind], sent=(status or 0) >= 500)


# ---------------------------------------------------------------------------


async def check_key(key: str, proxy: str) -> None:
    """Подходит ли ключ. Денег не стоит.

    Спрашиваем цену модели: этот запрос принимает любой действующий ключ и
    ничего не генерирует. Хватит ли денег на счёте, он не говорит.
    """
    try:
        await _request("GET", f"{PRICING}?endpoint_id={KNOWN_MODEL}", key=key, proxy=proxy)
    except FalError as error:
        if error.kind != "model":
            raise  # «нет такой модели» отвечают уже после проверки ключа


async def upload(photo: bytes, content_type: str) -> str:
    """Положить фото в хранилище fal, вернуть ссылку. Бесплатно."""
    data = await _request(
        "POST", STORAGE,
        payload={"content_type": content_type, "file_name": f"photo.{content_type.split('/')[-1]}"},
        headers={"X-Fal-Object-Lifecycle": json.dumps(
            {"expiration_duration_seconds": PHOTO_KEEP_SECONDS})},
    )
    place, link = (str(data.get(name) or "") for name in ("upload_url", "file_url"))
    if not (place.startswith("https://") and link.startswith("https://")):
        raise FalError("other", "fal.ai не принял фото.")
    await _put(place, photo, content_type)
    return link


async def _put(url: str, body: bytes, content_type: str) -> None:
    """Без ключа: адрес одноразовый и сам по себе пропуск."""
    try:
        async with asyncio.timeout(DOWNLOAD_SECONDS):
            async with aiohttp.ClientSession() as http:
                async with http.put(
                    url, data=body, headers={"Content-Type": content_type},
                    proxy=settings.fal_proxy or None,
                ) as answer:
                    if answer.status >= 400:
                        raise FalError("network", f"Фото не загрузилось в fal.ai ({answer.status}).")
    except FalError:
        raise
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise FalError("network", ADVICE["network"]) from exc


async def submit(model: str, payload: dict[str, Any]) -> dict[str, str]:
    """Поставить запрос в очередь fal. Это единственная платная операция."""
    headers = {
        "X-Fal-Request-Start-Timeout": str(START_SECONDS),
        "X-Fal-Object-Lifecycle-Preference": json.dumps({"expiration_duration_seconds": KEEP_SECONDS}),
    }
    for pause in (1.5, None):
        try:
            data = await _request(
                "POST", f"{QUEUE}/{model}", payload=payload, headers=headers,
            )
            break
        except FalError as error:
            if pause is None or error.sent or error.kind != "network":
                raise
            await asyncio.sleep(pause)
    names = ("request_id", "status_url", "response_url", "cancel_url")
    found = {name: str(data.get(name) or "") for name in names} if isinstance(data, dict) else {}
    # По этим адресам уйдёт ключ, поэтому чужих не принимаем
    if not found.get("request_id") or any(
        not found[name].startswith(f"{QUEUE}/") for name in names[1:]
    ):
        raise FalError("other", "fal.ai не вернул номер запроса.", sent=True)
    return found


async def finished(status_url: str) -> bool:
    """Готов ли результат. Неудача на стороне модели поднимает FalError."""
    data = await _request("GET", status_url)
    if data.get("status") != "COMPLETED":
        return False
    if data.get("error"):
        raise _failed(data)
    return True


def _failed(data: dict) -> FalError:
    if "timeout" in str(data.get("error_type") or ""):
        return FalError("timeout", "fal.ai не успел за отведённое время.", sent=True)
    error = _refusal(None, json.dumps(data))
    error.sent = True
    return error


async def cancel(cancel_url: str) -> bool:
    """Отменить. False — поздно, результат уже готов."""
    try:
        await _request("PUT", cancel_url)
    except FalError as error:
        return "ALREADY_COMPLETED" not in str(error)
    return True


async def result(response_url: str, kind: str) -> tuple[str, Decimal | None]:
    """Готовый результат: ссылка на файл или сам текст, и точная цена, если
    модель её назвала."""
    data = await _request("GET", response_url)
    flags = data.get("has_nsfw_concepts") or []
    if flags and flags[0] is True:
        # Вместо такой картинки fal отдаёт чёрный прямоугольник
        raise FalError("moderation", "Фото или просьба не прошли правила fal.ai.", sent=True)
    if kind == "text":
        if data.get("error") or not str(data.get("output") or "").strip():
            raise FalError("other", f"Модель не ответила: {str(data.get('error'))[:200]}", sent=True)
        cost = (data.get("usage") or {}).get("cost")
        return str(data["output"]), Decimal(str(cost)) if cost is not None else None
    if kind == "video":
        found = data.get("video") or {}
    else:
        found = (data.get("images") or [data.get("image") or {}])[0]
    url = str(found.get("url") or "")
    if not url.startswith("https://"):
        raise FalError("other", "fal.ai не вернул готовый файл.", sent=True)
    return url, None


async def download(url: str, limit: int) -> bytes:
    """Забрать готовый файл. Без ключа: файл лежит в стороннем хранилище."""
    try:
        async with asyncio.timeout(DOWNLOAD_SECONDS):
            async with aiohttp.ClientSession() as http:
                async with http.get(url, proxy=settings.fal_proxy or None) as answer:
                    if answer.status >= 400:
                        raise FalError("network", f"Результат не скачался ({answer.status}).", sent=True)
                    data = b""
                    async for chunk in answer.content.iter_chunked(64 * 1024):
                        data += chunk
                        if len(data) > limit:
                            raise FalError("other", "Файл от fal.ai слишком большой.", sent=True)
                    return data
    except FalError:
        raise
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise FalError("network", ADVICE["network"], sent=True) from exc
