"""Подключение к Telegram — одно на весь проект.

Бот, уведомления о сбоях и пробная рассылка из панели создают клиента
Telegram здесь, а не каждый сам: иначе переходник (ниже) однажды
оказался бы прописан в двух местах из трёх.

ПЕРЕХОДНИК

С российского сервера api.telegram.org бывает недоступен: соединение
висит или обрывается. Тогда в панели («Подключения») указывают адрес
переходника на Cloudflare Workers (ops/telegram-relay.js), и бот ходит
к Telegram через него. Пусто — напрямую, как обычно.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode

from app.config import settings

log = logging.getLogger(__name__)


_told: str | None = None


def relay_base(url: str | None = None) -> str:
    """Адрес переходника, если он похож на настоящий.

    Заглушку из инструкции («https://имя.аккаунт.workers.dev») ловим
    здесь: такого домена нет, и бот молча перестаёт видеть Telegram
    вообще — а в журнале только «не удалось подключиться», без намёка
    на причину.
    """
    global _told
    base = (settings.telegram_api_url if url is None else url).strip().rstrip("/")
    if not base:
        return ""

    host = base.removeprefix("https://").removeprefix("http://").split("/")[0]
    if not (host.isascii() and "." in host and " " not in host):
        log.error("Адрес переходника не похож на настоящий, иду в Telegram напрямую.")
        return ""

    if _told != base:
        _told = base
        log.info("Запросы к Telegram идут через переходник %s", base)
    return base


def make_bot(token: str | None = None, api_url: str | None = None) -> Bot:
    base = relay_base(api_url)
    session = AiohttpSession(api=TelegramAPIServer.from_base(base)) if base else None
    return Bot(
        token=settings.bot_token if token is None else token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )
