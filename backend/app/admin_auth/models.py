"""Таблицы входа в панель.

Перечисления пишутся строкой (VARCHAR), а не нативным ENUM Postgres:
новую роль тогда можно добавить без ALTER TYPE.
"""

from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Enum, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AdminRole(str, enum.Enum):
    owner = "owner"    # всё, включая выдачу доступа
    admin = "admin"    # всё, кроме выдачи доступа
    viewer = "viewer"  # только просмотр и выгрузки

    @property
    def label(self) -> str:
        return _ROLE_LABELS[self]


_ROLE_LABELS = {
    AdminRole.owner: "Владелец",
    AdminRole.admin: "Администратор",
    AdminRole.viewer: "Наблюдатель",
}

_role_type = Enum(
    AdminRole, name="admin_role", native_enum=False, length=16, validate_strings=True
)


class AdminAccount(Base):
    """Кому можно в панель.

    Строка сама по себе доступа не даёт: войти можно только из аккаунта
    Telegram с этим ID, подписанным ответом виджета.
    """

    __tablename__ = "admin_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    # Имя и ник обновляются при каждом входе: в списке доступа должно
    # быть видно, кто это сейчас, а не кем был при выдаче прав.
    name: Mapped[str] = mapped_column(String(255), default="", server_default="")
    username: Mapped[str | None] = mapped_column(String(64))
    role: Mapped[AdminRole] = mapped_column(
        _role_type, default=AdminRole.admin, server_default=AdminRole.admin.value
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AdminSession(Base):
    """Вход с одного устройства.

    В cookie лежит случайный ключ, здесь — его SHA-256. Утечка базы
    не даёт войти: по хешу ключ не восстановить.
    """

    __tablename__ = "admin_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # Номер Telegram, а не ссылка на учётку: аварийный владелец может
    # войти, не имея строки в admin_accounts.
    telegram_id: Mapped[int] = mapped_column(BigInteger, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(256))


class AdminInvite(Base):
    """Одноразовая ссылка на бота, выдающая доступ.

    Свой Telegram ID человек сам не найдёт — его нет ни в профиле,
    ни в настройках. Поэтому владелец отправляет ссылку, бот видит,
    кто по ней пришёл, и заводит учётку.
    """

    __tablename__ = "admin_invites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    role: Mapped[AdminRole] = mapped_column(_role_type)
    created_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_by: Mapped[int | None] = mapped_column(BigInteger)


class AdminOidcState(Base):
    """Начатый вход через Telegram (OpenID Connect), пока человек на стороне Telegram.

    state       связывает возврат от Telegram с тем входом, который начал
                наш сервер, — чужой код подсунуть нельзя (хранится хешем);
    verifier    секрет PKCE: без него перехваченный код не обменять;
    nonce       уходит в токен Telegram и сверяется — старый токен
                повторно не примут.
    Живёт десять минут и гасится при возврате.
    """

    __tablename__ = "admin_oidc_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    state_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    verifier: Mapped[str] = mapped_column(String(128))
    nonce: Mapped[str] = mapped_column(String(64))
    ip: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


__all__ = ["AdminAccount", "AdminInvite", "AdminOidcState", "AdminRole", "AdminSession"]
