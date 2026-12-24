"""Цифры для панели: воронка, деньги, динамика по дням.

Воронка здесь — главный отчёт продукта, потому что весь бот и есть
воронка: зашёл → открыл тариф (в этот момент создаётся ссылка на
оплату) → заплатил. Владельцу нужно видеть, на каком шаге теряются
люди: это единственное, чем можно управлять.

--------------------------------------------------------------------------
ПОЧЕМУ СТУПЕНИ СЧИТАЮТСЯ ПО РАЗНЫМ ТАБЛИЦАМ

Соблазн — посчитать всё по журналу событий: там есть все пять ступеней,
и запрос вышел бы одинаковым. Так делать нельзя.

Журнал чистится: старые записи удаляются обслуживанием, иначе таблица
растёт вечно. Через полгода воронка, посчитанная по журналу, покажет
провал на первой ступени — не потому, что люди перестали приходить,
а потому, что записи об их приходе стёрлись.

Поэтому ступени, у которых есть постоянное хранилище, считаются по нему:
пришедшие — по таблице людей, открывшие тариф и заплатившие — по
платежам. Журнал событий для воронки не используется вовсе.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import Select, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import access_codes
from app.enums import ChannelMemberStatus, PaymentStatus
from app.models import (
    BotBlockView,
    BotUser,
    Channel,
    ChannelMember,
    Entitlement,
    Payment,
    Tariff,
)
from app.services import access, segments
from app.services import settings_service as cfg


@dataclass(frozen=True, slots=True)
class Step:
    key: str
    title: str
    hint: str
    value: int
    # Сегмент, в который ведёт плитка. Пусто — ступень без своего списка
    # людей: показ предложения отдельным сегментом не является.
    segment: str | None = None

    def share_of(self, base: int) -> float:
        """Доля от переданного числа, процентов."""
        return round(self.value / base * 100, 1) if base else 0.0


def _midnight(day: date) -> datetime:
    """Начало дня по времени проекта: в базе время лежит в UTC, и ночные
    продажи иначе попадали бы во вчера."""
    if isinstance(day, datetime):
        return day
    return datetime.combine(day, time.min, tzinfo=cfg.tz())


def _period_filter(query: Select, column, since: date | None, until: date | None):
    if since is not None:
        query = query.where(column >= _midnight(since))
    if until is not None:
        # until включительно: оператор выбирает «по 30 сентября»
        # и ждёт, что 30-е попадёт в отчёт.
        query = query.where(column < _midnight(until + timedelta(days=1)))
    return query


# ---------------------------------------------------------------------------
#  Воронка
# ---------------------------------------------------------------------------


async def branches(
    session: AsyncSession, *, since: date | None = None, until: date | None = None
) -> list[Step]:
    """Те, кто из воронки вышел: куда делись не дошедшие до оплаты.

    Отдельно от цепочки намеренно. Цепочка отвечает на вопрос «сколько
    дошло», и в ней каждый следующий шаг — часть предыдущего. Эти три
    числа в такую линию не встают: «не открыли» и «открыли, не купили» —
    две ветки одной развилки, а заблокировавшие уходят с любого шага.
    """

    def users_base() -> Select:
        return select(func.count(distinct(BotUser.id))).select_from(BotUser)

    # Те же условия, что у сегментов: плитка ведёт в их список людей
    opened_by_user = segments.opened_tariff()
    paid_by_user = segments.has_paid()

    no_open = await session.scalar(
        _period_filter(users_base(), BotUser.created_at, since, until).where(
            ~opened_by_user
        )
    )
    opened_not_paid = await session.scalar(
        _period_filter(users_base(), BotUser.created_at, since, until)
        .where(opened_by_user)
        .where(~paid_by_user)
    )

    # По дате блокировки, а не прихода: вопрос «сколько людей ушло
    # за эту неделю», а не «сколько из пришедших когда-то заблокированы».
    blocked = await session.scalar(
        _period_filter(users_base(), BotUser.blocked_at, since, until).where(
            BotUser.is_blocked.is_(True)
        )
    )

    return [
        Step("no_open", "Не открыли тариф",
             "Зашли и ушли, не нажав ни на один тариф", int(no_open or 0), "no_open"),
        Step("open_only", "Открыли тариф, не купили",
             "Главная аудитория напоминаний и рассылок",
             int(opened_not_paid or 0), "abandoned"),
        Step("blocked", "Заблокировали бота",
             "Сообщения им больше не доходят", int(blocked or 0), "blocked"),
    ]


# ---------------------------------------------------------------------------
#  Деньги
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
#  По дням
# ---------------------------------------------------------------------------


async def daily(
    session: AsyncSession, *, since: date | None, until: date | None = None
) -> dict:
    """Пришли и купили по дням — ряд для столбиков на сводке.

    Две цифры в одном ряду намеренно: порознь они не отвечают на главный
    вопрос владельца — окупается ли сегодняшний трафик. Рядом видно,
    что вчера пришло сорок человек и ни одной покупки, и это уже повод
    искать, что сломалось.

    Длинный период складывается по неделям. Триста столбиков в ширину
    экрана превращаются в щётку, по которой нельзя прочитать ни одного
    дня; неделя — ближайший честный шаг, и на экране он подписан.

    Дни без событий остаются в ряду нулями: пропуск в столбиках читается
    как «данных нет», хотя на деле это «никто не пришёл», и разница
    между этим для владельца главная.
    """
    today = cfg.today_local()
    start = since or await _first_day(session) or today
    end = until or today
    if start > end:
        start = end

    weekly = (end - start).days + 1 > 70

    came = await _by_day(session, BotUser, BotUser.created_at)
    paid = await _by_day(
        session,
        Payment,
        Payment.paid_at,
        extra=Payment.status == PaymentStatus.succeeded,
    )

    points: list[dict] = []
    day = start
    while day <= end:
        if weekly:
            # Неделя считается от своего понедельника: иначе границы
            # ползут вместе с периодом, и соседние отчёты не сходятся.
            first = day - timedelta(days=day.weekday())
            last = min(first + timedelta(days=6), end)
            days_in = [first + timedelta(days=i) for i in range((last - first).days + 1)]
            points.append(
                {
                    "date": first.isoformat(),
                    "came": sum(came.get(one, 0) for one in days_in),
                    "paid": sum(paid.get(one, 0) for one in days_in),
                }
            )
            day = last + timedelta(days=1)
        else:
            points.append(
                {
                    "date": day.isoformat(),
                    "came": came.get(day, 0),
                    "paid": paid.get(day, 0),
                }
            )
            day += timedelta(days=1)

    return {"step": "week" if weekly else "day", "points": points}


async def _by_day(session: AsyncSession, model, column, *, extra=None) -> dict:
    """Сколько событий пришлось на каждый день по местному времени.

    Часовой пояс обязателен. В базе время лежит в UTC, и без приведения
    вечерние покупки уезжают в следующий день: владелец видит их не в том
    дне, в котором считал деньги.
    """
    from app.config import settings as env

    local = func.date(func.timezone(env.tz, column))
    query = select(local, func.count()).select_from(model).group_by(local)
    if extra is not None:
        query = query.where(extra)

    rows = await session.execute(query)
    return {row[0]: int(row[1] or 0) for row in rows if row[0] is not None}


async def _first_day(session: AsyncSession) -> date | None:
    """День, когда в боте появился первый человек."""
    moment = await session.scalar(select(func.min(BotUser.created_at)))
    return moment.astimezone(cfg.tz()).date() if moment else None


# ---------------------------------------------------------------------------
#  По тарифам
# ---------------------------------------------------------------------------


async def product_stats(session: AsyncSession) -> list[dict]:
    """Продажи по каждому тарифу.

    Считается по снимку кода в платеже, а не по связи с тарифом:
    снятый с продажи тариф обязан остаться в отчёте вместе с деньгами,
    которые за него получены.
    """
    rows = (
        await session.execute(
            select(
                Payment.tariff_code,
                func.max(Payment.tariff_title),
                func.count(Payment.id),
                func.coalesce(func.sum(Payment.amount), 0),
                # Людей считаем отдельно от платежей: один человек может
                # купить два тарифа, и «продано 5» с «купили 4 человека»
                # — обе цифры верные.
                func.count(func.distinct(Payment.user_id)),
            )
            .where(Payment.status == PaymentStatus.succeeded)
            .group_by(Payment.tariff_code)
            .order_by(func.sum(Payment.amount).desc())
        )
    ).all()

    return [
        {
            "code": row[0] or "—",
            "title": row[1] or "Удалённый тариф",
            "count": int(row[2] or 0),
            "buyers": int(row[4] or 0),
            "total": float(row[3] or 0),
        }
        for row in rows
    ]


async def courses_without_channel(session: AsyncSession) -> list[dict]:
    """Курсы, которые продаются, а канала для них нет.

    Самая дорогая из возможных поломок: тариф включён, человек платит,
    а ссылку на канал выдать некуда — канал не включён, у бота нет прав
    или нет ссылки. Панель показывает это предупреждением на видном
    месте.
    """
    tariffs = (
        await session.scalars(select(Tariff).where(Tariff.is_active.is_(True)))
    ).all()
    sold = {
        access_codes.chat_id_of(code)
        for tariff in tariffs
        for code in tariff.features
        if access_codes.is_channel(code)
    }
    if not sold:
        return []

    rows = (await session.scalars(select(Channel).where(Channel.chat_id.in_(sold)))).all()
    ready = {
        row.chat_id for row in rows if row.is_active and row.bot_is_admin and row.invite_url
    }
    titles = {row.chat_id: row.title for row in rows}

    return [
        {"code": access_codes.channel(chat_id), "title": titles.get(chat_id, "Удалённый канал")}
        for chat_id in sorted(sold - ready)
    ]


# ---------------------------------------------------------------------------
#  Путь клиента
# ---------------------------------------------------------------------------


ALL_SOURCES = object()


async def journey_steps(
    session: AsyncSession,
    *,
    since: date | None = None,
    until: date | None = None,
    source: str | None | object = ALL_SOURCES,
) -> list[Step]:
    """Шаги пути клиента: одни и те же на сводке и в метках.

    source: код метки, None — пришедшие без метки, по умолчанию все.
    """

    def people(column, query, user_column):
        if source is not ALL_SOURCES:
            own = BotUser.source_code.is_(None) if source is None else BotUser.source_code == source
            query = query.where(user_column.in_(select(BotUser.id).where(own)))
        return _period_filter(query, column, since, until)

    started = await session.scalar(
        people(BotUser.created_at, select(func.count(BotUser.id)), BotUser.id)
    ) or 0
    opened = await session.scalar(
        people(
            BotBlockView.first_at,
            select(func.count(distinct(BotBlockView.user_id))).where(
                BotBlockView.block_key == "invoice"
            ),
            BotBlockView.user_id,
        )
    ) or 0
    clicked = await session.scalar(
        people(
            Payment.created_at,
            select(func.count(distinct(Payment.user_id))),
            Payment.user_id,
        )
    ) or 0
    paid = await session.scalar(
        people(
            Payment.paid_at,
            select(func.count(distinct(Payment.user_id))).where(
                Payment.status == PaymentStatus.succeeded
            ),
            Payment.user_id,
        )
    ) or 0

    return [
        Step("started", "Зашли в бота", "Нажали /start", int(started), "all"),
        Step("opened", "Открыли тариф", "Посмотрели карточку тарифа с ценой", int(opened)),
        Step("clicked", "Нажали «Оплатить»", "Получили ссылку на оплату", int(clicked), "abandoned"),
        Step("paid", "Оплатили", "Деньги получены", int(paid), "buyers"),
    ]


async def journey(
    session: AsyncSession, *, since: date | None = None, until: date | None = None
) -> dict:
    """Путь клиента за период: шаги до оплаты, что купили, чем воспользовались.

    Шаги считаются по моменту события в периоде, а не по дате прихода:
    вопрос звучит «что люди делали в эти дни». Один тариф открывает
    несколько доступов (например, канал и файл), поэтому
    покупки и доступы показаны раздельно: «купили тариф» и «получили
    доступ» — разные числа.
    """
    def people(column, query):
        return _period_filter(query, column, since, until)

    steps = await journey_steps(session, since=since, until=until)

    names = await access.labels(session)

    # Что купили: по каждому тарифу, с составом
    rows = (
        await session.execute(
            people(
                Payment.paid_at,
                select(
                    Payment.tariff_id,
                    Payment.tariff_title,
                    func.count(distinct(Payment.user_id)),
                    func.coalesce(func.sum(Payment.amount), 0),
                )
                .where(Payment.status == PaymentStatus.succeeded)
                .group_by(Payment.tariff_id, Payment.tariff_title),
            )
        )
    ).all()
    tariffs = []
    for tariff_id, title, buyers, amount in rows:
        tariff = await session.get(Tariff, tariff_id) if tariff_id else None
        tariffs.append(
            {
                "title": title or (tariff.title if tariff else "Тариф удалён"),
                "buyers": int(buyers),
                "amount": float(amount),
                "includes": access.contents(tariff, names) if tariff else [],
            }
        )
    tariffs.sort(key=lambda row: -row["buyers"])

    # Доступы: сколько получили и сколько воспользовались
    holders = dict(
        (
            await session.execute(
                people(
                    Entitlement.granted_at,
                    select(Entitlement.feature, func.count(distinct(Entitlement.user_id)))
                    .where(Entitlement.revoked_at.is_(None))
                    .group_by(Entitlement.feature),
                )
            )
        ).all()
    )
    joined = dict(
        (
            await session.execute(
                people(
                    ChannelMember.decided_at,
                    select(Channel.chat_id, func.count(distinct(ChannelMember.user_id)))
                    .join(Channel, Channel.id == ChannelMember.channel_id)
                    .where(ChannelMember.status == ChannelMemberStatus.approved)
                    .group_by(Channel.chat_id),
                )
            )
        ).all()
    )
    reach = []
    for item in await access.catalog(session):
        got = int(holders.get(item.code, 0))
        entry = {
            "title": item.label, "kind": item.kind, "got": got, "used": None,
            "missing": None, "segment": None,
        }
        if item.kind == "channel":
            entry["used"] = int(joined.get(access_codes.chat_id_of(item.code), 0))
            # Не за период, а на сейчас: это список дел, а не отчёт.
            # Оплатил месяц назад и до сих пор не вошёл — тоже сюда.
            missing = segments.get(segments.NOT_JOINED_PREFIX + item.code)
            entry["missing"] = await segments.count_people(session, missing)
            entry["segment"] = missing.key
        if got or entry["used"] or entry["missing"]:
            reach.append(entry)

    return {"steps": steps, "tariffs": tariffs, "access": reach}
