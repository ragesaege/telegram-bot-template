"""Журнал: одинаковый вид у бота и панели, без ключей в тексте."""

from __future__ import annotations

import logging
import re
import sys

from app.config import settings

# Токен бота узнаётся по виду. Он попадает в текст ошибок вместе с адресом
# запроса к Telegram, и журнал с ним нельзя было бы никому показать.
_TOKEN = re.compile(r"(?<!\d)\d{6,}:[A-Za-z0-9_-]{30,}")
_AUTH = re.compile(r"(?i)\b(basic|bearer|key)\s+[A-Za-z0-9+/=_:.-]{16,}")
_SECRET_FIELDS = (
    "bot_token",
    "telegram_login_client_secret",
    "telegram_webhook_secret",
    "yookassa_secret_key",
    "yookassa_webhook_secret",
    "prodamus_secret_key",
    "fal_api_key",
    "fal_proxy",
    "postgres_password",
)


def redact(text: str) -> str:
    text = _AUTH.sub(r"\1 ***", _TOKEN.sub("***", text))
    for field in _SECRET_FIELDS:
        value = str(getattr(settings, field, "") or "").strip()
        if len(value) >= 8 and value in text:
            text = text.replace(value, "***")
    return text


class _Redacting(logging.Formatter):
    """Чистит готовую строку целиком, вместе с трейсбеком."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup() -> None:
    # Вывод принудительно в UTF-8: на Windows консоль по умолчанию
    # cp1251, и логирование падает на символе «│» в формате строки.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):  # pragma: no cover - нестандартный поток
        pass

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        _Redacting(
            "%(asctime)s │ %(levelname)-7s │ %(name)s │ %(message)s", datefmt="%d.%m %H:%M:%S"
        )
    )
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO), handlers=[handler], force=True
    )
    # Свои обработчики uvicorn пишут мимо нашей чистки — отдаём всё в корень
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
    for noisy in ("aiogram.event", "aiohttp.access", "sqlalchemy.engine", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
