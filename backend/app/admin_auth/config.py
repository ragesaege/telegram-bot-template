"""Переходник к настройкам проекта.

Единственный файл модуля, который знает, как устроен конкретный проект.
Имя бота и вход через Telegram — функции, а не константы: владелец
задаёт их в панели, когда сервер уже запущен.
"""

from __future__ import annotations

from app.config import settings


def bot_username() -> str:
    """Имя бота без @: ссылки-приглашения в панель."""
    return settings.bot_username


def oidc_client_id() -> str:
    """Client ID входа через Telegram. Это номер бота, число перед
    двоеточием в токене; если не задан, берём оттуда."""
    return settings.telegram_login_client_id.strip() or settings.bot_token.split(":", 1)[0]


def oidc_client_secret() -> str:
    return settings.telegram_login_client_secret.strip()


# Адрес панели
PANEL_URL: str = settings.admin_public_url


def emergency_owner_ids() -> set[int]:
    """Владельцы, заданные на сервере (OWNER_IDS): входят всегда.

    Это и первый вход, и последний ключ. Свой Telegram ID ученик называет
    при установке. Закрыть такому владельцу вход изнутри панели нельзя, а
    сменить его можно только на сервере.
    """
    return set(settings.owner_ids)


# HTTPS-only cookie. В разработке на http://localhost — False.
COOKIE_SECURE: bool = settings.cookies_secure

# Имя cookie. Префикс __Host- браузер принимает только с Secure, Path=/
# и без Domain — то есть cookie нельзя подсунуть с поддомена.
COOKIE_NAME: str = "__Host-panel" if COOKIE_SECURE else "panel_session"

# Сколько живёт сессия: без активности и в целом.
SESSION_IDLE_HOURS = 12
SESSION_MAX_DAYS = 7

# Попыток входа с одного IP за окно.
LOGIN_ATTEMPTS = 10
LOGIN_WINDOW_SECONDS = 5 * 60

# Сколько живёт ссылка-приглашение.
INVITE_HOURS = 24


async def lookup_username(session, username: str) -> int | None:
    """Telegram ID по @username — для выдачи доступа по нику.

    Узнать ID по нику бот может только среди тех, кто ему писал, поэтому
    ищем в таблице пользователей бота.
    """
    from sqlalchemy import func, select

    from app.models import BotUser

    return await session.scalar(
        select(BotUser.id).where(func.lower(BotUser.username) == username.lower())
    )
