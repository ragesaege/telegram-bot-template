"""Сегменты пользователей — единственный источник истины.

Один и тот же сегмент используется в трёх местах: плитка на сводке,
фильтр в списке людей и получатели рассылки. Определение живёт здесь
ровно один раз.

Это не красота ради красоты. Если бы рассылка считала получателей своим
запросом, а список людей — своим, они однажды разошлись бы, и сообщение
ушло бы не тем. Здесь такое расхождение невозможно физически: и цифра
на экране, и адресаты рассылки берутся из одной функции.

Сегменты подобраны под воронку продукта: зашёл → открыл тариф (ссылка на
оплату создаётся в тот же момент) → купил. На каждом провале воронки свой
сегмент, потому что именно этим людям и нужна рассылка. Плюс сегменты по
купленному: курсов два, и написать «тем, кто купил первый курс» должно
быть можно, не задевая остальных.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from sqlalchemy import Select, and_, exists, false, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import access_codes
from app.enums import PaymentStatus
from app.models import BotBlockView, BotUser, Entitlement, Payment


@dataclass(frozen=True, slots=True)
class Segment:
    key: str
    title: str
    hint: str
    # Условия для WHERE. Функция, а не готовый список: часть условий
    # зависит от текущей даты и должна вычисляться в момент запроса.
    build: Callable[[], list]
    # Можно ли рассылать по этому сегменту
    mailable: bool = True

    def filter(self, stmt: Select) -> Select:
        conditions = self.build()
        return stmt.where(and_(*conditions)) if conditions else stmt


# ---------------------------------------------------------------------------
#  Условия-кирпичики
# ---------------------------------------------------------------------------


def has_paid():
    """Купил хоть что-то.

    Проверяется по платежам, а не по отметке `purchased_at`: отметка —
    производная, а деньги — факт. Для рассылки цена ошибки высока:
    предложение купить, отправленное купившему, выглядит как обман.
    """
    return exists().where(
        and_(
            Payment.user_id == BotUser.id,
            Payment.status == PaymentStatus.succeeded,
        )
    )


def opened_tariff():
    """Открыл хоть один тариф.

    Карточку тарифа бот отмечает показом блока «invoice». Платёж
    создаётся позже, по кнопке «Оплатить», поэтому его наличие тоже
    значит «открыл» (и покрывает людей, открывших тариф до учёта показов).
    """
    return or_(
        exists().where(BotBlockView.user_id == BotUser.id, BotBlockView.block_key == "invoice"),
        exists().where(Payment.user_id == BotUser.id),
    )


def _owns(feature: str):
    """Право действует сейчас: выдано и не отозвано."""
    return exists().where(
        and_(
            Entitlement.user_id == BotUser.id,
            Entitlement.feature == feature,
            Entitlement.revoked_at.is_(None),
        )
    )


# ---------------------------------------------------------------------------
#  Реестр сегментов
# ---------------------------------------------------------------------------

ALL = Segment(
    key="all",
    title="Все в боте",
    hint="Каждый, кто хоть раз запускал бота и не заблокировал его",
    build=lambda: [],
)

NOBODY = Segment(
    key="unknown",
    title="Неизвестный сегмент",
    hint="Такого сегмента нет, поэтому в нём никого",
    build=lambda: [false()],
    mailable=False,
)

SEGMENTS: tuple[Segment, ...] = (
    ALL,
    Segment(
        key="no_open",
        title="Не открыли ни одного тарифа",
        hint="Зашли в бота и ушли, не нажав ни на один тариф. Обычно это значит, "
             "что приветствие не убедило: им уместно рассказать о пользе",
        build=lambda: [not_(opened_tariff())],
    ),
    Segment(
        key="abandoned",
        title="Открыли тариф, не купили",
        hint="Нажали на тариф и увидели цену со ссылкой на оплату, но не заплатили. "
             "Самые горячие: решение уже почти принято, чаще всего мешает мелочь",
        build=lambda: [opened_tariff(), not_(has_paid())],
    ),
    Segment(
        key="buyers",
        title="Купили",
        hint="Оплатили хотя бы один тариф. Им уместны полезные сообщения и новые "
             "материалы, но не предложения купить то, что у них уже есть",
        build=lambda: [has_paid()],
    ),
    Segment(
        key="blocked",
        title="Заблокировали бота",
        hint="Показывается для статистики. Рассылать по нему нельзя: "
             "сообщения таким людям не доходят",
        build=lambda: [BotUser.is_blocked.is_(True)],
        mailable=False,
    ),
)

BY_KEY = {segment.key: segment for segment in SEGMENTS}


def get(key: str) -> Segment:
    """Сегмент по ключу. Пустой ключ — «все», неизвестный — никого.

    Отложенная рассылка хранит ключ и читает его через дни. Если бы
    неизвестный ключ означал «все», опечатка или убранный сегмент
    отправили бы письмо для немногих всей базе.
    """
    key = key or ALL.key
    if key.startswith(OWNS_PREFIX):
        code = key[len(OWNS_PREFIX):]
        if access_codes.is_valid(code):
            return _owner_segment(code, "Купившие выбранное")
    if key.startswith(NOT_JOINED_PREFIX):
        code = key[len(NOT_JOINED_PREFIX):]
        if access_codes.is_channel(code):
            return _not_joined_segment(code, "Не вступили в канал")
    return BY_KEY.get(key, NOBODY)


OWNS_PREFIX = "owns:"
NOT_JOINED_PREFIX = "notjoined:"


def _not_in_channel(code: str):
    """Нет в канале: заявку не одобряли, или человек вышел, или его удалили."""
    from app.enums import ChannelMemberStatus
    from app.models import Channel, ChannelMember

    return not_(
        exists().where(
            ChannelMember.user_id == BotUser.id,
            ChannelMember.status == ChannelMemberStatus.approved,
            ChannelMember.channel_id == Channel.id,
            Channel.chat_id == access_codes.chat_id_of(code),
        )
    )


def _not_joined_segment(code: str, title: str) -> Segment:
    return Segment(
        key=NOT_JOINED_PREFIX + code,
        title=title,
        hint="Доступ к каналу есть, а в канал не вошли. Им стоит напомнить ссылку",
        build=lambda: [_owns(code), _not_in_channel(code)],
    )


def _owner_segment(code: str, title: str) -> Segment:
    return Segment(
        key=OWNS_PREFIX + code,
        title=title,
        hint="Есть этот доступ: купили или открыли вручную",
        build=lambda: [_owns(code)],
    )


async def listing(session: AsyncSession) -> list[Segment]:
    """Все сегменты для экранов: постоянные и по каждому каналу и файлу."""
    from app.services import access

    dynamic = []
    for item in await access.catalog(session):
        dynamic.append(_owner_segment(item.code, f"Купили: {item.title}"))
        if item.kind == "channel":
            dynamic.append(_not_joined_segment(item.code, f"Не вступили: {item.title}"))
    return [*SEGMENTS[:-1], *dynamic, SEGMENTS[-1]]


# ---------------------------------------------------------------------------
#  Запросы
# ---------------------------------------------------------------------------


def people_query(segment: Segment) -> Select:
    """Все люди сегмента, включая заблокировавших бота.

    Отличается от recipient_ids_query ровно этим, и разница существенна.
    Рассылке нужны те, кому можно писать. Списку и выгрузке — все,
    кто под условие подходит: иначе сегмент «Заблокировали бота»
    показывал бы ноль, а цифра на экране не сходилась бы с числом
    строк в файле.
    """
    return segment.filter(select(BotUser))


def recipient_ids_query(segment: Segment) -> Select:
    """Только идентификаторы получателей.

    Отдельная функция нужна затем, что рассылке нужны chat_id, а не
    объекты: грузить целые записи ради перебора тысячи получателей —
    лишняя работа базы. Перепутать их легко, а Telegram на объект вместо
    числа отвечает отказом, и рассылка доставляет ноль сообщений,
    ни на что при этом не жалуясь.
    """
    return segment.filter(select(BotUser.id).where(BotUser.is_blocked.is_(False)))


async def count_recipients(session: AsyncSession, segment: Segment) -> int:
    """Сколько человек получит рассылку по этому сегменту.

    Считаем тем же условием, что и рассылаем: цифра на экране и число
    реальных получателей обязаны совпадать.
    """
    stmt = segment.filter(
        select(func.count()).select_from(BotUser).where(BotUser.is_blocked.is_(False))
    )
    return await session.scalar(stmt) or 0


async def count_people(session: AsyncSession, segment: Segment) -> int:
    """Размер сегмента вместе с заблокировавшими — для списка и выгрузки."""
    stmt = segment.filter(select(func.count()).select_from(BotUser))
    return await session.scalar(stmt) or 0


async def counts(session: AsyncSession) -> dict[str, int]:
    """Размеры всех сегментов — для плиток на сводке."""
    return {
        segment.key: await count_people(session, segment)
        for segment in await listing(session)
    }
