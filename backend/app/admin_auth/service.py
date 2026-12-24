"""Кто входит в панель, его сессии и список доступа.

==========================================================================
ДВА ИСТОЧНИКА ПРАВ

    admin_accounts      обычный путь: доступ выдаёт владелец из панели.

    аварийный список    config.emergency_owner_ids() — входят владельцами
                        всегда, даже если таблица пуста или последнего
                        владельца отключили по ошибке. До сервера доступ
                        есть всегда, поэтому это последний ключ.

Порядок проверки: сначала таблица, потом аварийный список. Иначе
человека из списка нельзя было бы понизить — аварийный вход перекрывал бы
настройку. Но отключённая учётка аварийного владельца всё равно пускается:
закрыть ему вход изнутри панели нельзя намеренно.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_auth import config
from app.admin_auth.models import (
    AdminAccount,
    AdminInvite,
    AdminOidcState,
    AdminRole,
    AdminSession,
)

log = logging.getLogger(__name__)

INVITE_PREFIX = "adm_"


class AccessError(Exception):
    """Отказ, текст которого можно показать человеку."""


def _now() -> datetime:
    return datetime.now(UTC)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ============================================================================
#  Кто вошёл
# ============================================================================


@dataclass(frozen=True, slots=True)
class Admin:
    """Вошедший в панель вместе с его правами.

    Те же поля, что были у прежней учётки с паролем, — разделы панели
    обращаются к ним и о способе входа не знают.
    """

    telegram_id: int
    role: AdminRole
    name: str
    nick: str | None
    session_id: int | None = None

    @property
    def id(self) -> int:
        return self.telegram_id

    @property
    def username(self) -> str:
        """Подпись в журналах и в поле «кто отправил»."""
        return f"@{self.nick}" if self.nick else f"tg{self.telegram_id}"

    @property
    def display_name(self) -> str:
        return self.name or self.username

    @property
    def is_owner(self) -> bool:
        return self.role == AdminRole.owner

    @property
    def can_edit(self) -> bool:
        return self.role in (AdminRole.owner, AdminRole.admin)


async def resolve(session: AsyncSession, telegram_id: int) -> Admin:
    """Права по Telegram ID. Отказ — AccessError."""
    account = await session.scalar(
        select(AdminAccount).where(AdminAccount.telegram_id == telegram_id)
    )

    if account is not None and account.is_active:
        return Admin(telegram_id, account.role, account.name, account.username)

    if telegram_id in config.emergency_owner_ids():
        if account is None and not await _has_any(session):
            # Первый вход на новом стенде: аварийный владелец заводится
            # в таблице, чтобы дальше раздавать доступ из панели.
            account = AdminAccount(telegram_id=telegram_id, role=AdminRole.owner)
            session.add(account)
            await session.flush()
            log.info("Заведён первый владелец панели: tg %s", telegram_id)
        name = account.name if account else ""
        nick = account.username if account else None
        return Admin(telegram_id, AdminRole.owner, name, nick)

    # Формулировка общая намеренно: по ней нельзя проверить, кто в списке.
    raise AccessError("Доступ к панели не выдан. Попросите владельца прислать приглашение.")


async def _has_any(session: AsyncSession) -> bool:
    return bool(await session.scalar(select(func.count()).select_from(AdminAccount)))


async def touch_login(session: AsyncSession, telegram_id: int, claims: dict) -> None:
    """Отметить вход и освежить имя и ник из токена Telegram."""
    account = await session.scalar(
        select(AdminAccount).where(AdminAccount.telegram_id == telegram_id)
    )
    if account is None:
        return
    name = str(claims.get("name") or "").strip()
    if name:
        account.name = name[:255]
    if claims.get("preferred_username"):
        account.username = str(claims["preferred_username"]).lstrip("@")[:64]
    account.last_login_at = _now()


# ============================================================================
#  Сессии
# ============================================================================


async def open_session(
    session: AsyncSession, telegram_id: int, *, ip: str | None, user_agent: str | None
) -> str:
    """Новая сессия. Возвращает ключ для cookie — он есть только здесь."""
    token = secrets.token_urlsafe(32)
    session.add(
        AdminSession(
            token_hash=_hash(token),
            telegram_id=telegram_id,
            expires_at=_now() + timedelta(days=config.SESSION_MAX_DAYS),
            ip=(ip or "")[:64] or None,
            user_agent=(user_agent or "")[:256] or None,
        )
    )
    await session.flush()
    return token


async def admin_by_token(session: AsyncSession, token: str | None) -> Admin | None:
    """Кто вошёл по ключу из cookie. None — сессии нет или она кончилась.

    Права проверяются на каждом запросе по базе: доступ могли отозвать
    или понизить уже после входа.
    """
    if not token:
        return None

    row = await session.scalar(
        select(AdminSession).where(AdminSession.token_hash == _hash(token))
    )
    now = _now()
    if (
        row is None
        or row.revoked_at is not None
        or row.expires_at <= now
        or row.last_seen_at <= now - timedelta(hours=config.SESSION_IDLE_HOURS)
    ):
        return None

    try:
        admin = await resolve(session, row.telegram_id)
    except AccessError:
        # Доступ отозвали — сессия больше не нужна никогда.
        row.revoked_at = now
        await session.commit()
        return None

    # Отметка активности не чаще раза в пять минут: писать в базу
    # на каждый запрос панели незачем.
    if row.last_seen_at <= now - timedelta(minutes=5):
        row.last_seen_at = now
        await session.commit()

    return Admin(admin.telegram_id, admin.role, admin.name, admin.nick, row.id)


async def close_session(session: AsyncSession, token: str | None) -> None:
    if not token:
        return
    await session.execute(
        update(AdminSession)
        .where(AdminSession.token_hash == _hash(token), AdminSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )


async def close_all(
    session: AsyncSession, telegram_id: int, *, except_id: int | None = None
) -> int:
    """Завершить сессии человека. except_id — оставить текущую."""
    query = (
        update(AdminSession)
        .where(AdminSession.telegram_id == telegram_id, AdminSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
    if except_id is not None:
        query = query.where(AdminSession.id != except_id)
    result = await session.execute(query)
    return result.rowcount or 0


async def active_sessions(session: AsyncSession, telegram_id: int) -> list[AdminSession]:
    now = _now()
    rows = await session.scalars(
        select(AdminSession)
        .where(
            AdminSession.telegram_id == telegram_id,
            AdminSession.revoked_at.is_(None),
            AdminSession.expires_at > now,
            AdminSession.last_seen_at > now - timedelta(hours=config.SESSION_IDLE_HOURS),
        )
        .order_by(AdminSession.last_seen_at.desc())
    )
    return list(rows.all())


async def revoke_one(session: AsyncSession, telegram_id: int, session_id: int) -> bool:
    """Завершить одну свою сессию. Чужую — нельзя, даже зная номер."""
    result = await session.execute(
        update(AdminSession)
        .where(
            AdminSession.id == session_id,
            AdminSession.telegram_id == telegram_id,
            AdminSession.revoked_at.is_(None),
        )
        .values(revoked_at=_now())
    )
    return bool(result.rowcount)


async def purge(session: AsyncSession) -> int:
    """Удалить закончившиеся сессии и приглашения. Звать раз в сутки-час.

    Неделю отозванные и истёкшие ещё хранятся: по ним видно, с какого
    IP входили, если придётся разбираться. Дальше они не нужны.
    """
    from sqlalchemy import delete, or_

    cutoff = _now() - timedelta(days=7)
    sessions = await session.execute(
        delete(AdminSession).where(
            or_(AdminSession.expires_at < cutoff, AdminSession.revoked_at < cutoff)
        )
    )
    invites = await session.execute(delete(AdminInvite).where(AdminInvite.expires_at < cutoff))
    # Начатые входы живут десять минут — неделю их держать незачем
    states = await session.execute(
        delete(AdminOidcState).where(AdminOidcState.expires_at < _now() - timedelta(hours=1))
    )
    return (sessions.rowcount or 0) + (invites.rowcount or 0) + (states.rowcount or 0)


# ============================================================================
#  Список доступа
# ============================================================================


async def listing(session: AsyncSession) -> list[AdminAccount]:
    rows = await session.scalars(
        select(AdminAccount).order_by(AdminAccount.role, AdminAccount.created_at)
    )
    return list(rows.all())


async def grant(
    session: AsyncSession, telegram_id: int, role: AdminRole, *, actor: Admin
) -> AdminAccount:
    """Выдать доступ по Telegram ID. Отключённому — вернуть."""
    if telegram_id <= 0:
        raise AccessError("Telegram ID — положительное число.")

    account = await session.scalar(
        select(AdminAccount).where(AdminAccount.telegram_id == telegram_id)
    )
    if account is not None:
        if account.is_active:
            raise AccessError("Этому человеку доступ уже выдан.")
        account.is_active = True
        account.role = role
    else:
        account = AdminAccount(telegram_id=telegram_id, role=role, created_by=actor.telegram_id)
        session.add(account)
    await session.flush()
    log.info("%s выдал доступ tg %s, роль %s", actor.username, telegram_id, role.value)
    return account


async def change(
    session: AsyncSession,
    account_id: int,
    *,
    actor: Admin,
    role: AdminRole | None = None,
    is_active: bool | None = None,
) -> AdminAccount:
    account = await session.get(AdminAccount, account_id)
    if account is None:
        raise AccessError("Учётная запись не найдена.")

    # Себя нельзя ни понизить, ни отключить: так одним нажатием
    # закрывают себе доступ и потом не могут попасть внутрь.
    if account.telegram_id == actor.telegram_id and (role is not None or is_active is False):
        raise AccessError("Свои собственные права менять нельзя.")

    losing_owner = account.role == AdminRole.owner and (
        (role is not None and role != AdminRole.owner) or is_active is False
    )
    if losing_owner and await _owners_left(session, account.id) == 0:
        raise AccessError("Это последний владелец панели — оставьте хотя бы одного.")

    if role is not None:
        account.role = role
    if is_active is not None:
        account.is_active = is_active
        if not is_active:
            # Отключённый выходит сразу, а не когда истечёт сессия.
            await close_all(session, account.telegram_id)

    log.info(
        "%s изменил доступ tg %s: роль %s, активен %s",
        actor.username, account.telegram_id, account.role.value, account.is_active,
    )
    return account


async def remove(session: AsyncSession, account_id: int, *, actor: Admin) -> None:
    """Удаление — только после отключения: отключение обратимо, удаление нет."""
    account = await session.get(AdminAccount, account_id)
    if account is None:
        raise AccessError("Учётная запись не найдена.")
    if account.telegram_id == actor.telegram_id:
        raise AccessError("Себя удалить нельзя.")
    if account.is_active:
        raise AccessError("Сначала отключите доступ, затем удаляйте.")
    await close_all(session, account.telegram_id)
    await session.delete(account)
    log.info("%s удалил доступ tg %s", actor.username, account.telegram_id)


async def _owners_left(session: AsyncSession, excluding: int) -> int:
    return (
        await session.scalar(
            select(func.count())
            .select_from(AdminAccount)
            .where(
                AdminAccount.id != excluding,
                AdminAccount.role == AdminRole.owner,
                AdminAccount.is_active.is_(True),
            )
        )
        or 0
    )


# ============================================================================
#  Приглашение по ссылке
# ============================================================================


async def create_invite(session: AsyncSession, role: AdminRole, *, actor: Admin) -> str:
    """Одноразовая ссылка на бота. Возвращает полный адрес."""
    token = secrets.token_urlsafe(18)
    session.add(
        AdminInvite(
            token_hash=_hash(token),
            role=role,
            created_by=actor.telegram_id,
            expires_at=_now() + timedelta(hours=config.INVITE_HOURS),
        )
    )
    await session.flush()
    log.info("%s создал приглашение в панель, роль %s", actor.username, role.value)
    return f"https://t.me/{config.bot_username()}?start={INVITE_PREFIX}{token}"


async def accept_invite(
    session: AsyncSession, token: str, *, telegram_id: int, name: str, nick: str | None
) -> AdminAccount:
    """Человек пришёл по ссылке: завести или вернуть доступ.

    Ссылка гасится условным UPDATE: два перехода в одну секунду не дадут
    двух учёток — второй увидит, что ссылка уже использована.
    """
    now = _now()
    invite_id = await session.scalar(
        update(AdminInvite)
        .where(
            AdminInvite.token_hash == _hash(token),
            AdminInvite.used_at.is_(None),
            AdminInvite.expires_at > now,
        )
        .values(used_at=now, used_by=telegram_id)
        .returning(AdminInvite.id)
    )
    if invite_id is None:
        raise AccessError("Ссылка уже использована или устарела. Попросите новую.")

    invite = await session.get(AdminInvite, invite_id)
    account = await session.scalar(
        select(AdminAccount).where(AdminAccount.telegram_id == telegram_id)
    )
    if account is None:
        account = AdminAccount(
            telegram_id=telegram_id, role=invite.role, created_by=invite.created_by
        )
        session.add(account)
    elif account.is_active and account.role == AdminRole.owner:
        # Владелец проверил свою же ссылку и не должен этим себя понизить
        raise AccessError("Вы уже владелец панели, приглашение вам не нужно.")
    else:
        # Уже был — например, отключён. Новая ссылка и есть решение вернуть.
        account.is_active = True
        account.role = invite.role
    account.name = (name or account.name or "").strip()[:255]
    account.username = (nick or "").lstrip("@")[:64] or account.username
    await session.flush()
    log.info("Доступ в панель по ссылке: tg %s, роль %s", telegram_id, invite.role.value)
    return account
