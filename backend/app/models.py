"""Схема базы данных.

Договорённости:
  • время везде TIMESTAMPTZ — сервер живёт в UTC, проект считает по своему
    поясу (TZ), и на naive-типах они неизбежно разошлись бы;
  • перечисления пишутся строками (VARCHAR), не нативным PG ENUM;
  • деньги только Numeric — float однажды превратит 1490.00 в 1489.99,
    и сойтись с выпиской ЮKassa станет невозможно;
  • правила, которые нельзя нарушать, вынесены в ограничения самой базы,
    а не оставлены на совести кода.

Четыре места, где база держит гарантию вместо кода:

  1. `payments.provider_payment_id` уникален. ЮKassa доставляет уведомление
     об оплате несколько раз — это её штатное поведение, а не сбой.
     Без уникального ключа повторное уведомление завело бы вторую продажу.

  2. `entitlements` уникальны по паре «человек + право» среди неотозванных.
     Тариф «Полный доступ» выдаёт два права одним платежом, а повторное
     уведомление пришло бы к той же выдаче. Второго активного права на одно
     и то же человеку физически не выдать.

  3. `channel_members` уникальны по паре «человек + канал». Заявку в канал
     Telegram может прислать повторно, и два решения по одной заявке
     означали бы, что в журнале не разобрать, пускали человека или нет.

  4. `tariffs.code` уникален. Код тарифа уходит в callback-кнопки и в
     метаданные платежа ЮKassa; два тарифа с одним кодом означали бы
     выдачу не того доступа, за который заплатили.
"""

from __future__ import annotations

from datetime import datetime

from app import access_codes
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, TimestampMixin
from app.enums import (
    ChannelMemberStatus,
    ConsentKind,
    DeliveryStatus,
    EventKind,
    GenerationStatus,
    JobStatus,
    JobType,
    PaymentStatus,
    TokenReason,
)


def _enum(enum_class, name: str, length: int = 32):
    """Строковое перечисление одинаково во всех таблицах."""
    return Enum(
        enum_class, name=name, native_enum=False, length=length, validate_strings=True
    )


# ============================================================================
#  Пользователи бота
# ============================================================================


class BotUser(Base, TimestampMixin):
    """Человек в боте.

    Первичный ключ — telegram id, а не свой счётчик: он всё равно уникален
    и не меняется, а лишний суррогатный ключ заставлял бы каждый обработчик
    делать лишний запрос ради перевода одного идентификатора в другой.

    Анкеты в этом боте нет: всё, что здесь лежит, Telegram присылает сам
    вместе с сообщением.
    """

    __tablename__ = "bot_users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)

    username: Mapped[str | None] = mapped_column(String(64))
    first_name: Mapped[str | None] = mapped_column(String(128))
    last_name: Mapped[str | None] = mapped_column(String(128))
    language_code: Mapped[str | None] = mapped_column(String(8))

    # Почта нужна не нам: по 54-ФЗ покупателю обязаны отправить кассовый
    # чек, а другого способа его вручить нет — телефон Telegram боту не
    # отдаёт. Спрашивается, только если чеки формирует ЮKassa.
    email: Mapped[str | None] = mapped_column(String(128))

    # Откуда пришёл: ?start=<код> в ссылке. Нужен, чтобы понимать,
    # какая площадка приводит платящих, а какая только зрителей.
    source_code: Mapped[str | None] = mapped_column(String(64), index=True)

    # --- Положение в воронке ------------------------------------------------
    # Денормализация: дата выводится из payments. Сделана осознанно — по ней
    # идёт отбор аудитории для напоминаний по всей базе раз в несколько
    # минут, и джойн растущей таблицы платежей на каждом тике не нужен.
    # Источник правды остаётся в payments.
    purchased_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )

    # Остаток токенов. Меняет его только services/tokens.py, вместе со
    # строкой в token_entries.
    tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)

    # --- Напоминания --------------------------------------------------------
    # Кнопка «больше не напоминать» под каждым напоминанием: без неё
    # человек, которому продукт не нужен, блокирует бота целиком — и
    # заодно перестаёт быть покупателем навсегда.
    followups_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False, index=True
    )

    # --- Состояние ----------------------------------------------------------
    is_blocked: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", index=True
    )
    blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_active_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )

    __table_args__ = (CheckConstraint("tokens >= 0", name="ck_bot_users_tokens"),)

    @property
    def display_name(self) -> str:
        if self.first_name:
            return self.first_name
        return f"@{self.username}" if self.username else f"id {self.id}"


# ============================================================================
#  Тарифы и платежи
# ============================================================================


class Tariff(Base, TimestampMixin):
    """Тариф это набор прав, а не отдельный вид товара.

    Состав прав лежит списком в одном поле, а не отдельным флагом на
    каждое право. Разница не косметическая: курсов стало два, и при
    флагах каждый новый курс требовал бы миграции таблицы тарифов.
    Со списком «добавить курс» это строка в таблице каналов и правка
    состава тарифа в панели.

    Проверять состав на уровне базы при этом не перестали: тариф,
    который ничего не открывает, запрещён ограничением ниже.
    """

    __tablename__ = "tariffs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # Уходит в callback-кнопки и в metadata платежа ЮKassa
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200))
    subtitle: Mapped[str | None] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    # Короткое имя для кнопки в боте. Полное название вместе с ценой в
    # кнопку на телефоне не влезает и обрезается на середине.
    button_title: Mapped[str | None] = mapped_column(String(32))

    @property
    def button_label(self) -> str:
        return (self.button_title or "").strip() or self.title

    price: Mapped[float] = mapped_column(Numeric(10, 2))
    currency: Mapped[str] = mapped_column(
        String(8), default="RUB", server_default="RUB"
    )

    # Коды доступов: ["channel:-100123", "file:4"]
    # (app/access_codes.py). Состав меняется в панели, без миграций.
    grants: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default="[]", nullable=False
    )

    # Сколько токенов придёт на баланс. Тариф только с токенами можно
    # покупать сколько угодно раз.
    tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)

    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", index=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    @property
    def features(self) -> list[str]:
        """Что открывает тариф. Коды неизвестного вида отбрасываются:
        упасть из-за них хуже, чем не выдать то, чего уже нет."""
        return [code for code in self.grants or [] if access_codes.is_valid(code)]

    __table_args__ = (
        CheckConstraint("price >= 0", name="ck_tariffs_price_non_negative"),
        # Тариф, который ничего не открывает, это деньги, взятые ни за что.
        # Такую строку нельзя создать даже случайно из панели.
        CheckConstraint(
            "jsonb_array_length(grants) > 0 OR tokens > 0", name="ck_tariffs_grants_something"
        ),
        CheckConstraint("tokens >= 0", name="ck_tariffs_tokens"),
    )


class Payment(Base):
    """Платёж в ЮKassa.

    Идемпотентность держится на двух ключах, и оба нужны.

    `idempotence_key` — наш. Генерируется ДО обращения к ЮKassa и уходит
    в заголовке Idempotence-Key. Если запрос оборвался на полпути и мы
    не знаем, создался платёж или нет, повтор с тем же ключом вернёт тот же
    платёж, а не создаст второй. ЮKassa помнит ключ 24 часа.

    `provider_payment_id` — их. Уникален, поэтому одно и то же уведомление
    не может завести две записи. Уведомление об оплате ЮKassa доставляет
    повторно, пока не получит ответ 200, и это её штатное поведение.

    Сама выдача доступа защищена третьим уровнем — полем `granted_at` и
    уникальным индексом активных прав в `entitlements`.
    """

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bot_users.id", ondelete="CASCADE"), index=True
    )

    idempotence_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)

    # Пусто, пока ЮKassa не ответила. Уникальность при этом сохраняется:
    # PostgreSQL не считает NULL повторяющимся значением, поэтому
    # незавершённых заготовок может быть сколько угодно.
    provider_payment_id: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True
    )

    # Через кого прошёл платёж. Чек за Продамус формирует он сам
    provider: Mapped[str] = mapped_column(
        String(16), default="yookassa", server_default="yookassa", nullable=False
    )

    amount: Mapped[float] = mapped_column(Numeric(10, 2))
    currency: Mapped[str] = mapped_column(
        String(8), default="RUB", server_default="RUB"
    )

    status: Mapped[PaymentStatus] = mapped_column(
        _enum(PaymentStatus, "payment_status", length=24),
        default=PaymentStatus.pending,
        server_default=PaymentStatus.pending.value,
        index=True,
    )

    # За что заплачено. Ссылка на тариф нужна для выдачи прав, а код,
    # название и состав — снимок на момент покупки: владелец переименует
    # тариф или поднимет цену, а в истории должно остаться то, что человек
    # покупал.
    #
    # ondelete=SET NULL, а не CASCADE: удаление тарифа из панели не имеет
    # права стирать историю продаж. Деньги были получены, и запись об этом
    # обязана пережить любую перестановку в каталоге.
    tariff_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tariffs.id", ondelete="SET NULL"), index=True
    )
    tariff_code: Mapped[str | None] = mapped_column(String(64))
    tariff_title: Mapped[str | None] = mapped_column(String(200))
    # Снимок: пакет поменяют в панели, а человек платил за прежний
    tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)

    # Момент, когда мы выдали доступ. Пусто — ещё не выдавали.
    granted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    confirmation_url: Mapped[str | None] = mapped_column(String(512))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Почему отменён, а у «ожидает подтверждения» — почему доступ придержан
    cancellation_reason: Mapped[str | None] = mapped_column(String(200))

    # Сколько уже вернули покупателю. По этой сумме повторное уведомление
    # о том же возврате ничего не делает второй раз.
    refunded_amount: Mapped[float] = mapped_column(
        Numeric(10, 2), default=0, server_default="0", nullable=False
    )

    # Почта, на которую уйдёт чек по этому платежу. Снимок, а не ссылка
    # на bot_users.email: человек может сменить адрес после покупки, а чек
    # ушёл на прежний, и в разборе с налоговой важно, какой адрес был
    # в чеке. Она же решает, можно ли переиспользовать неоплаченный счёт:
    # сменили адрес — прежний счёт больше не годится, чек в нём старый.
    customer_email: Mapped[str | None] = mapped_column(String(128))

    # Кто формирует чек: provider, seller или manual (app/config.py). Снимок:
    # настройку сменят, а старые заказы оформлены по-прежнему.
    receipt_by: Mapped[str] = mapped_column(
        String(16), default="manual", server_default="manual", nullable=False
    )

    # Когда покупателю отправили чек. Нужно, только если чек пробивается
    # вручную (самозанятый в «Моём налоге»): единственный способ не
    # потерять ни одну продажу — видеть, по каким из них чек ещё не ушёл.
    receipt_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Полный ответ ЮKassa. Разбирать спорную оплату по нашим полям
    # невозможно — нужен исходник, каким его прислал банк.
    raw: Mapped[dict | None] = mapped_column(JSONB)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user: Mapped["BotUser"] = relationship(lazy="selectin")
    tariff: Mapped["Tariff | None"] = relationship(lazy="selectin")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_payments_amount_positive"),
        Index("ix_payments_user_status", "user_id", "status"),
    )


class Entitlement(Base):
    """Право доступа. Выдаётся навсегда.

    Почему отдельная таблица, а не флаги в bot_users: тариф «Полный
    доступ» выдаёт два права одним платежом, право знает, каким именно
    платежом оно получено, и новый тариф не требует новой колонки.

    Отзыв — только руками оператора (возврат денег, фрод). Сроков и
    автоматического истечения здесь нет намеренно: подписочной модели
    в проекте не предусмотрено.
    """

    __tablename__ = "entitlements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bot_users.id", ondelete="CASCADE"), index=True
    )
    # Код доступа: channel:<id чата>, file:<номер> (access_codes.py)
    feature: Mapped[str] = mapped_column(String(40), index=True)

    # Чем оплачено. NULL — выдано оператором вручную.
    payment_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("payments.id", ondelete="SET NULL"), index=True
    )
    # Telegram id оператора, выдавшего право руками. Без внешнего ключа:
    # учётки панели живут в admin_accounts и узнаются по telegram id, а
    # удаление учётки не должно стирать, кто когда-то открыл доступ.
    granted_by: Mapped[int | None] = mapped_column(BigInteger)
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )

    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    revoke_reason: Mapped[str | None] = mapped_column(String(200))

    user: Mapped["BotUser"] = relationship(lazy="selectin")

    __table_args__ = (
        # Главная гарантия выдачи: активное право на один продукт у человека
        # может быть только одно. Повторное уведомление ЮKassa, двойное
        # нажатие кнопки и ручная выдача поверх оплаченной — всё это
        # упирается в индекс, а не в проверку в коде.
        Index(
            "uq_entitlements_active",
            "user_id",
            "feature",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )


# ============================================================================
#  Закрытый канал
# ============================================================================


class Channel(Base, TimestampMixin):
    """Закрытый канал одного курса.

    Канал записывается сам в момент, когда бота сделали в нём
    администратором, но рабочим не становится: его нужно включить и
    указать, какое право его открывает. До этого бот в него никого не
    пускает — и это правильно, иначе добавление бота в любой чужой канал
    открывало бы туда вход покупателям.

    Право (`feature`) и есть та самая «настройка, какой канал какому
    тарифу»: тариф выдаёт права, право открывает свой канал. Поэтому
    новый курс не требует ни миграции, ни правки кода: завели канал,
    привязали право, собрали тариф в панели.
    """

    __tablename__ = "channels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200))
    username: Mapped[str | None] = mapped_column(String(64))

    # Короткое имя для кнопки в боте. Полное имя канала в кнопку на
    # телефоне не влезает, поэтому без своего имени кнопка общая.
    button_title: Mapped[str | None] = mapped_column(String(32))

    @property
    def button_label(self) -> str:
        own = (self.button_title or "").strip()
        return own or "Вступить в канал"

    @property
    def access_code(self) -> str:
        return access_codes.channel(self.chat_id)

    # Ссылка выпускается с creates_join_request=true: человек не входит
    # сразу, а подаёт заявку, которую бот одобряет по факту оплаты. Только
    # своя: чужую ссылку бот проверить не может, а обычная пускает любого.
    invite_url: Mapped[str | None] = mapped_column(String(256))

    # Бота могли лишить прав. Канал при этом не удаляем: он мог быть
    # обязательным, и молча выкинуть его из условий нельзя.
    bot_is_admin: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    # Каких прав не хватает администратору: invite, ban (services/channels.py)
    missing_rights: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default="[]"
    )
    # Когда права в последний раз сверяли с Telegram
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    is_active: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", index=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class ChannelMember(Base):
    """Состояние человека по отношению к каналу и решение по его заявке.

    Решение принимает бот сам, причина отказа остаётся в журнале (Event).
    Второй экземпляр записи на ту же пару невозможен — Telegram
    присылает заявку повторно, и два решения по одной заявке означали бы
    расхождение журнала с действительностью.
    """

    __tablename__ = "channel_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bot_users.id", ondelete="CASCADE"), index=True
    )
    channel_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("channels.id", ondelete="CASCADE"), index=True
    )

    status: Mapped[ChannelMemberStatus] = mapped_column(
        _enum(ChannelMemberStatus, "channel_member_status", length=24),
        default=ChannelMemberStatus.invited,
        server_default=ChannelMemberStatus.invited.value,
        index=True,
    )

    invite_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user: Mapped["BotUser"] = relationship(lazy="selectin")
    channel: Mapped["Channel"] = relationship(lazy="selectin")

    __table_args__ = (
        UniqueConstraint("user_id", "channel_id", name="uq_channel_member"),
    )


# ============================================================================
#  Служебные таблицы
# ============================================================================


class Job(Base):
    """Очередь тяжёлых операций: панель ставит, бот исполняет."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[JobType] = mapped_column(_enum(JobType, "job_type"), index=True)
    status: Mapped[JobStatus] = mapped_column(
        _enum(JobStatus, "job_status", length=16),
        default=JobStatus.queued,
        server_default=JobStatus.queued.value,
        index=True,
    )
    payload: Mapped[dict | None] = mapped_column(JSONB)
    result: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    # Прогресс для панели: рассылка на тысячу человек идёт минуты, и
    # оператор должен видеть, что она идёт, а не гадать.
    progress_current: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    progress_total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    progress_text: Mapped[str | None] = mapped_column(String(256))

    # Кто поставил задачу из панели: имя для журнала рассылок.
    created_by: Mapped[str | None] = mapped_column(String(64))

    # Не раньше этого времени: отложенная рассылка. Пусто — сразу.
    run_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Длинная задача отмечается здесь, пока жива. Замолчала — значит процесс
    # умер, и задачу можно продолжить (jobs.release_stale).
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Event(Base):
    """Журнал значимых действий.

    Нужен для двух вещей: разобрать спорную ситуацию и построить воронку.
    Решения по заявкам в канал бот принимает сам, поэтому журнал здесь —
    единственное доказательство того, почему заявку отклонили.
    """

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    kind: Mapped[EventKind] = mapped_column(_enum(EventKind, "event_kind"), index=True)
    payload: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )

    __table_args__ = (Index("ix_events_user_kind", "user_id", "kind"),)


class AppSetting(Base):
    """Параметры проекта, которые правятся в панели без перезапуска:
    тексты бота, ссылки на оферту и политику, контакт поддержки."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="", server_default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class IntegrationSecret(Base):
    """Ключ или настройка подключения, введённая в панели.

    Значение зашифровано (app/crypto.py). Ключ шифрования лежит не здесь.
    """

    __tablename__ = "integration_secrets"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class IntegrationStatus(Base):
    """Итог последней проверки подключения. Ключей здесь нет."""

    __tablename__ = "integration_status"

    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    ok: Mapped[bool] = mapped_column(Boolean)
    detail: Mapped[str] = mapped_column(String(500), default="", server_default="")
    data: Mapped[dict | None] = mapped_column(JSONB)
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# ============================================================================
#  Согласия, напоминания, документы, рассылки, метки источников
# ============================================================================


class Consent(Base):
    """Факт согласия с документом: кто, когда и с чем именно.

    Отдельной таблицей, а не колонкой в bot_users. Причина в том, зачем
    эта запись вообще нужна: она существует ради спора. «Я не видел
    условий, по которым списали деньги» — на такое отвечают не галочкой,
    а датой и адресом документа, который был на экране в тот момент.

    Поэтому `document_url` — снимок, а не ссылка на настройку. Владелец
    поменяет оферту через полгода, старый адрес перестанет существовать,
    и запись «согласен с офертой» превратится в «согласен неизвестно с чем».

    Строк на человека много: оферта берётся перед каждой оплатой, и у
    каждого платежа свой акцепт с собственной датой.

    Пустой `document_url` — законная ситуация только до публикации
    документов. Панель про это предупреждает на видном месте.
    """

    __tablename__ = "consents"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bot_users.id", ondelete="CASCADE"), index=True
    )

    kind: Mapped[ConsentKind] = mapped_column(
        _enum(ConsentKind, "consent_kind", length=16), index=True
    )

    # Адрес документа на момент согласия. Пусто — документ не был
    # опубликован, и человеку было нечего читать.
    document_url: Mapped[str | None] = mapped_column(String(512))

    # К чему относилось согласие: код тарифа для оферты.
    context: Mapped[str | None] = mapped_column(String(64))

    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )

    __table_args__ = (Index("ix_consents_user_kind", "user_id", "kind"),)


class FollowupStep(Base, TimestampMixin):
    """Шаг цепочки напоминаний.

    Тексты и задержки правит владелец в панели, потому что это не код,
    а маркетинг: подобрать работающую последовательность можно только
    на живых людях, и каждая правка через разработчика убивала бы саму
    возможность подбора.

    Задержка отсчитывается от события запуска, см. services/followups.py.
    """

    __tablename__ = "followup_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # Какой запуск: started, abandoned_pay или not_joined:<номер тарифа>.
    # Строка, а не перечисление: третий запуск свой у каждого тарифа
    # с каналом. Список запусков — services/followups.py, lanes().
    audience: Mapped[str] = mapped_column(String(32), index=True)

    # Содержимое шага: текст, вложение, кнопки. Обычный блок, только
    # скрытый с холста воронки, поэтому правится тем же редактором.
    block_key: Mapped[str] = mapped_column(
        String(48), ForeignKey("bot_blocks.key"), unique=True, nullable=False
    )

    # Порядковый номер внутри аудитории. Нужен только для показа
    # в панели: отправку определяет задержка.
    position: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False, index=True
    )

    # Через сколько минут после события отправлять: первое сообщение
    # уместно через пять минут, последнее через неделю.
    delay_minutes: Mapped[int] = mapped_column(Integer, nullable=False)

    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False, index=True
    )

    sent_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )

    __table_args__ = (
        CheckConstraint("delay_minutes >= 0", name="ck_followup_delay_non_negative"),
    )


class FollowupLog(Base):
    """Кому какой шаг уже отправлен, а кому не удалось.

    Уникальная пара «человек + шаг» — это и есть защита от повторной
    отправки. Не проверка в коде: цикл рассылки идёт по расписанию, и
    перезапуск бота между «выбрали получателей» и «записали отправку»
    отправил бы всё заново. С уникальным ключом второй заход упрётся
    в базу, а не в удачу.
    """

    __tablename__ = "followup_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bot_users.id", ondelete="CASCADE"), index=True
    )
    step_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("followup_steps.id", ondelete="CASCADE"), index=True
    )
    # Время последней попытки, удачной или нет
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    status: Mapped[DeliveryStatus] = mapped_column(
        _enum(DeliveryStatus, "delivery_status", length=16),
        default=DeliveryStatus.sent,
        server_default=DeliveryStatus.sent.value,
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(
        Integer, default=1, server_default="1", nullable=False
    )
    # Причина словами для владельца
    error: Mapped[str | None] = mapped_column(String(300))
    # Не раньше этого времени пробовать снова (только при status = retry)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("user_id", "step_id", name="uq_followup_user_step"),
    )


class LegalDocument(Base, TimestampMixin):
    """Оферта и политика: текст прямо в базе, страница на нашем домене.

    ПОЧЕМУ ТЕКСТ, А НЕ ССЫЛКА НА ЧУЖОЙ ФАЙЛ

    Проще всего было бы хранить в настройках адрес — владелец выложит
    PDF куда угодно и вставит ссылку. Плохо это ровно одним: файл живёт
    не у нас. Ссылка на облако протухает, документ подменяется незаметно,
    а человеку, который в споре скажет «я такого не читал», нечего
    показать. Текст в базе решает всё разом: страница открывается
    на нашем домене, редакции считаются, и по каждому согласию видно,
    какую именно редакцию человек видел.

    ПОЧЕМУ РЕДАКЦИЯ СЧИТАЕТСЯ ЯВНО

    Адрес документа попадает в согласие снимком и содержит номер редакции:
    по нему видно, с чем человек согласился. Увеличивает номер владелец,
    а не код: исправленная запятая новой редакцией не считается, а новая
    цена в оферте — считается.
    """

    __tablename__ = "legal_documents"

    # Вид документа он же ключ: политика одна и оферта одна. Второй
    # строки того же вида быть не может, и суррогатный номер здесь
    # только добавил бы возможность завести её по ошибке.
    kind: Mapped[ConsentKind] = mapped_column(
        _enum(ConsentKind, "consent_kind", length=16), primary_key=True
    )

    title: Mapped[str] = mapped_column(String(256), default="")
    body: Mapped[str] = mapped_column(Text, default="")

    # Номер редакции, входит в адрес страницы
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    # Пока не опубликован, бот ведёт себя так, будто документа нет.
    # Черновик наружу не показывается — иначе человек прочитает
    # недописанное и согласится именно с ним.
    is_published: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )


class BroadcastMessage(Base):
    """Отправленное сообщение рассылки — чтобы её можно было отозвать.

    Telegram разрешает боту удалять свои сообщения только 48 часов,
    поэтому записи старше трёх суток убирает обслуживание:
    хранить то, что уже нельзя удалить, незачем.
    """

    __tablename__ = "broadcast_messages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("jobs.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int] = mapped_column(Integer)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )

    __table_args__ = (
        UniqueConstraint("job_id", "chat_id", "message_id", name="uq_broadcast_message"),
        # По сообщению находим рассылку, когда под ним нажали кнопку
        Index("ix_broadcast_messages_chat", "chat_id", "message_id"),
    )


class Source(Base, TimestampMixin):
    """Метка: откуда пришёл человек.

    Код метки уходит в ссылку вида t.me/бот?start=<код> и записывается
    человеку в `source_code` при первом запуске. Сама таблица нужна не
    для этого — метка работала бы и без неё, — а чтобы у кода было
    название, ссылка, QR и понятная строка в отчёте вместо «blogger7».

    Заводится ЗАРАНЕЕ, до первого перехода: владелец отдаёт блогеру
    ссылку и картинку с кодом, а люди по ней придут потом.
    """

    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # То, что попадёт в ссылку. Латиница и цифры: Telegram пропускает
    # в start только их, а кириллица молча обрежется до пустоты.
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(128))
    note: Mapped[str | None] = mapped_column(String(256))

    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", index=True
    )


class BotBlock(Base):
    """Сообщение бота с кнопками: один блок на холсте «Сообщения бота».

    Системные блоки (приветствие, доступы, счёт, справка...) бот
    показывает сам в нужный момент: удалить их нельзя, править текст
    и подписи кнопок можно. Свои блоки заводятся в панели, и попасть
    в них можно только по кнопке из другого блока.

    Кнопки хранятся списком словарей:
        {"id": "c1a2b3", "text": "О курсе", "kind": "block", "target": "m1f2e3d4"}
        {"id": "c4d5e6", "text": "Сайт", "kind": "url", "url": "https://..."}
        {"id": "menu", "text": "Меню", "kind": "system"}
    """

    __tablename__ = "bot_blocks"

    key: Mapped[str] = mapped_column(String(48), primary_key=True)
    system: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    title: Mapped[str] = mapped_column(String(80), default="", server_default="")
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    buttons: Mapped[list] = mapped_column(
        JSONB, default=list, server_default="[]", nullable=False
    )
    fragments: Mapped[dict] = mapped_column(
        JSONB, default=dict, server_default="{}", nullable=False
    )
    # Команда, по которой блок открывается сам (/about). Только у своих
    # блоков: системные команды /start, /menu, /help заняты.
    command: Mapped[str | None] = mapped_column(String(32), unique=True)
    # Вложение: фото, видео, аудио или документ (таблица bot_media)
    media_id: Mapped[int | None] = mapped_column(
        ForeignKey("bot_media.id", ondelete="SET NULL")
    )
    # Всё выше — черновик, его правит панель. Подписчикам бот показывает
    # только этот снимок, он обновляется кнопкой «Опубликовать». Пусто —
    # сообщение ещё ни разу не публиковали.
    published: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    # Удалён в черновике, но до публикации ещё виден подписчикам
    removed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Где карточка стоит на холсте. Пусто — раскладка по умолчанию.
    x: Mapped[float | None] = mapped_column(Float)
    y: Mapped[float | None] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class BotMedia(Base):
    """Файл-вложение к сообщению бота.

    Лежит в базе, а не на диске: так он попадает в резервные копии вместе
    со всем остальным и не теряется при пересборке контейнеров. Читается
    из базы один раз: после первой отправки Telegram выдаёт file_id,
    и дальше бот шлёт файл по нему, не загружая заново.
    """

    __tablename__ = "bot_media"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # photo | video | audio | document
    filename: Mapped[str] = mapped_column(String(200))
    mime: Mapped[str] = mapped_column(String(100), default="", server_default="")
    size: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    file_id: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class BotBlockView(Base):
    """Кто видел блок: по строке на человека и блок.

    Отсюда число на карточке блока в панели — сколько людей дошло до
    этого сообщения. Повторные показы тому же человеку число не
    увеличивают, иначе «57» значило бы нажатия, а не людей.
    """

    __tablename__ = "bot_block_views"

    block_key: Mapped[str] = mapped_column(String(48), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    hits: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    first_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Generation(Base):
    """Просьба к нейросети и её судьба.

    Нужна для трёх вещей: не заплатить за одну просьбу дважды, посчитать
    дневные лимиты и показать владельцу расход.
    """

    __tablename__ = "generations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bot_users.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[int] = mapped_column(BigInteger)
    # Сообщение человека с фото или словами: повтор того же обновления не платит
    source_id: Mapped[int | None] = mapped_column(Integer)
    # Сообщение «Готовлю…», которое потом убираем
    wait_message_id: Mapped[int | None] = mapped_column(Integer)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    # Сделано в счёт бесплатных попыток. Списанные токены — в token_entries
    is_free: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    # Ключ сценария (app/scenarios) и выбранный вариант
    scenario: Mapped[str] = mapped_column(String(20))
    option: Mapped[str | None] = mapped_column(String(20))
    # Слова человека и его фото. Фото стирается, как только работа закончена
    words: Mapped[str] = mapped_column(Text, default="", server_default="")
    photo: Mapped[bytes | None] = mapped_column(LargeBinary)
    photo_type: Mapped[str] = mapped_column(
        String(32), default="image/jpeg", server_default="image/jpeg"
    )
    status: Mapped[GenerationStatus] = mapped_column(
        _enum(GenerationStatus, "generation_status", length=16), index=True
    )
    # Номер и адреса запроса у fal: по ним забираем уже оплаченный результат
    request_id: Mapped[str | None] = mapped_column(String(80))
    status_url: Mapped[str | None] = mapped_column(String(400))
    response_url: Mapped[str | None] = mapped_column(String(400))
    cancel_url: Mapped[str | None] = mapped_column(String(400))

    # Пусто — до fal не дошло и денег не стоило
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Оценка по прайсу или сумма, которую назвала модель
    cost_usd: Mapped[float] = mapped_column(Numeric(8, 4))
    error_kind: Mapped[str | None] = mapped_column(String(16))
    error: Mapped[str | None] = mapped_column(String(500))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("user_id", "source_id", name="uq_generation_source"),
        # Одному человеку делаем одно за раз
        Index(
            "uq_generation_active",
            "user_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'sending', 'running')"),
        ),
    )


class TokenEntry(Base):
    """Одно изменение баланса токенов. Правила — в services/tokens.py."""

    __tablename__ = "token_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bot_users.id", ondelete="CASCADE"), index=True
    )
    delta: Mapped[int] = mapped_column(Integer)
    reason: Mapped[TokenReason] = mapped_column(_enum(TokenReason, "token_reason", length=16))
    payment_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("payments.id", ondelete="SET NULL")
    )
    generation_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("generations.id", ondelete="SET NULL")
    )
    admin_id: Mapped[int | None] = mapped_column(BigInteger)
    note: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        # Один платёж и одна генерация меняют баланс не больше раза
        UniqueConstraint("payment_id", "reason", name="uq_token_payment"),
        UniqueConstraint("generation_id", "reason", name="uq_token_generation"),
    )


class ProductFile(Base):
    """Файл, который продаётся в составе тарифа: обычно PDF.

    Лежит в базе, чтобы попадать в резервные копии. Читается оттуда один
    раз: после первой отправки бот шлёт его по file_id из Telegram.
    """

    __tablename__ = "product_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Короткое имя: стоит на кнопке «скачать» в боте
    title: Mapped[str] = mapped_column(String(32))
    filename: Mapped[str] = mapped_column(String(200))
    mime: Mapped[str] = mapped_column(String(100), default="", server_default="")
    size: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    file_id: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
