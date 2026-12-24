"""Сводка: воронка, деньги и незакрытые вопросы.

Главный экран отвечает на два вопроса и в таком порядке: «всё ли готово
к продажам» и «сколько людей теряется на каждом шаге». Первое — потому
что курс без канала или незаполненная оферта стоят всех продаж сразу,
и узнавать о них из жалобы нельзя.

Подсчёт остался в app/services/stats.py: панель только раскладывает
готовые числа. Переносить арифметику в обработчик значило бы завести
второй источник правды — цифра на сводке и цифра в выгрузке разошлись
бы, и выяснять, какая из них настоящая, пришлось бы руками.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from fastapi import APIRouter
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DbSession
from app.enums import PaymentStatus
from app.models import BotUser, Payment, Tariff
from app.services import access, jobs, payment_setup, payments, segments, sources, stats
from app.services import settings_service as cfg
from app.services import users as user_service

log = logging.getLogger(__name__)
router = APIRouter(tags=["Сводка"])

PERIODS: tuple[tuple[str, str, int | None], ...] = (
    ("1", "День", 1),
    ("7", "7 дней", 7),
    ("30", "30 дней", 30),
    ("all", "Всё время", None),
)


class _Names(dict):
    """Удалённая позиция не должна ронять сводку."""

    def __missing__(self, key: str) -> str:
        return "Позиция удалена"


async def _warnings(session) -> list[dict]:
    """Незакрытые вопросы — то, из-за чего продажи не пойдут.

    Порядок важен: сверху то, что ломает продажи полностью, ниже —
    то, что ухудшает их частично.
    """
    result: list[dict] = []

    for course in await stats.courses_without_channel(session):
        result.append(
            {
                "level": "danger",
                "text": (
                    f"«{course['title']}» продаётся, а рабочего канала для него нет: "
                    f"покупатель заплатит и не получит ссылку."
                ),
                "link": "/channels",
                "action": "Настроить канал",
            }
        )

    # Чеки — обязанность продавца на НПД (ст. 14 закона 422-ФЗ). Напоминаем
    # только о тех заказах, где их пробивают вручную.
    waiting = int(
        await session.scalar(
            select(func.count(Payment.id)).where(
                Payment.status == PaymentStatus.succeeded,
                Payment.receipt_sent_at.is_(None),
                Payment.receipt_by == "manual",
            )
        )
        or 0
    )
    if waiting:
        result.append(
            {
                "level": "warning",
                "text": f"Чек из «Моего налога» не отправлен по {waiting} оплатам.",
                "link": "/payments?status=no_receipt",
                "action": "Отправить",
            }
        )

    # Без тарифов бот ничего не продаёт, и платёжная система ему не нужна
    selling = await session.scalar(select(Tariff.id).where(Tariff.is_active.is_(True)).limit(1))

    if selling:
        problem = await payment_setup.sale_problem(session)
        intake = await payment_setup.state(session)
        if problem:
            result.append({"level": "danger", **problem})
        elif intake["state"] == "error":
            result.append(
                {
                    "level": "danger",
                    "text": f"Приём платежей: {intake['detail']}",
                    "link": "/connections",
                    "action": "Исправить",
                }
            )
        elif intake["test"]:
            result.append(
                {
                    "level": "warning",
                    "text": (
                        "Подключён тестовый магазин ЮKassa: денег он не списывает, а доступ "
                        "по тестовой карте открывается. Перед продажами подключите настоящий."
                    ),
                    "link": "/connections",
                    "action": "Заменить",
                }
            )

    # Разовый обрыв связи бот переживает сам, о нём не кричим
    stuck = sum(
        1 for item in await jobs.undelivered(session)
        if item["next_at"] is None or item["attempts"] > 2
    )
    if stuck:
        result.append(
            {
                "level": "danger",
                "text": f"Не удалось открыть или закрыть доступ: {stuck}. Люди ждут.",
                "link": "/channels",
                "action": "Разобраться",
            }
        )

    if not (await cfg.get(session, "support_contact")).strip():
        result.append(
            {
                "level": "warning",
                "text": (
                    "Не указан контакт поддержки: людям некуда написать, "
                    "если доступ не открылся."
                ),
                "link": "/settings",
                "action": "Указать",
            }
        )

    if selling and not await cfg.get_bool(session, "followups_enabled"):
        result.append(
            {
                "level": "info",
                "text": (
                    "Напоминания выключены — те, кто не купил сразу, "
                    "ничего не получат."
                ),
                "link": "/followups",
                "action": "Настроить",
            }
        )

    # Оплатили канал, а в канал не вошли. Деньги взяты, а пользы человек
    # не получил: это первые кандидаты на возврат и плохой отзыв.

    for item in await access.catalog(session):
        if item.kind != "channel":
            continue
        missing = segments.get(segments.NOT_JOINED_PREFIX + item.code)
        count = await segments.count_people(session, missing)
        if count:
            result.append(
                {
                    "level": "warning",
                    "text": f"{count} с доступом к «{item.title}» ещё не вошли в канал.",
                    "link": f"/users?segment={missing.key}",
                    "action": "Кто не вошёл",
                }
            )

    return result


def _dates(date_from: str | None, date_to: str | None) -> tuple[date, date] | None:
    """Разобрать диапазон из адреса.

    Мусор молча игнорируем и возвращаемся к кнопкам: кривой параметр
    в ссылке не повод показать владельцу пустой экран вместо сводки.
    """
    try:
        start = date.fromisoformat(date_from) if date_from else None
        end = date.fromisoformat(date_to) if date_to else None
    except ValueError:
        return None

    if start is None and end is None:
        return None

    start = start or end
    end = end or start
    if start > end:
        start, end = end, start
    return start, end


async def _arrivals(session, days: int) -> list[dict]:
    """Сколько людей привела каждая метка и сколько из них купили.

    Считает то же, что раздел «Метки», той же функцией: две разные
    формулы однажды разошлись бы, и выяснять, какая цифра настоящая,
    пришлось бы руками.
    """
    rows: list[dict] = []

    for item in await sources.all_sources(session):
        data = await sources.funnel(session, item.code, days)
        if not data.started:
            continue
        rows.append(
            {
                "title": item.title,
                "code": item.code,
                "started": data.started,
                "paid": data.paid,
            }
        )

    direct = await sources.funnel(session, None, days)
    if direct.started:
        rows.append(
            {"title": "Пришли сами, без метки", "code": "", "started": direct.started,
             "paid": direct.paid}
        )

    rows.sort(key=lambda row: row["started"], reverse=True)
    return rows


@router.get("/overview/warnings")
async def overview_warnings(session: DbSession, user: CurrentUser):
    """Только незакрытые вопросы: для колокольчика в шапке на любой странице."""
    return {"warnings": await _warnings(session)}


@router.get("/overview")
async def overview(
    session: DbSession,
    user: CurrentUser,
    period: str = "30",
    date_from: str | None = None,
    date_to: str | None = None,
):
    """Сводка за период.

    Период задаётся либо кнопкой (period), либо точными датами
    (date_from/date_to). Даты важнее кнопки: выбрали диапазон — считаем
    по нему, иначе подсвеченная кнопка и цифры говорили бы разное.
    """
    days = dict((key, value) for key, _, value in PERIODS).get(period, 30)
    since: date | None = cfg.today_local() - timedelta(days=days - 1) if days else None
    until: date | None = None

    chosen = _dates(date_from, date_to)
    if chosen is not None:
        since, until = chosen
        # Для отчётов по меткам период выражается числом дней:
        # сколько их в выбранном диапазоне, столько и считаем.
        days = (until - since).days + 1

    path = await stats.journey(session, since=since, until=until)
    path_base = path["steps"][0].value if path["steps"] else 0
    outgoing = await stats.branches(session, since=since, until=until)

    # Продажи по каждому тарифу — чтобы рядом с ценой стояло число покупок.
    # Ключ — код продукта: он же снимок в платеже, и удалённый из каталога
    # тариф не теряет свои продажи.
    sales = {row["code"]: row["count"] for row in await stats.product_stats(session)}

    # Столбики по дням: единственное место, где видно вчерашний провал
    # до того, как он станет месячным.
    #
    # Под защитой намеренно. Это украшение главного экрана, а сам экран —
    # то, с чего начинается рабочий день: предупреждения о курсе без канала
    # и неподключённой оплате стоят именно здесь. Уронить их
    # из-за графика нельзя ни при каких обстоятельствах.
    try:
        series = await stats.daily(session, since=since, until=until)
    except Exception:  # noqa: BLE001
        log.exception("Не удалось собрать ряд по дням")
        series = {"step": "day", "points": []}

    # Откуда пришли — за тот же период, что и воронка. Метка, работавшая
    # полгода, и запущенная вчера без периода выглядят сопоставимо,
    # и решение «продлевать ли размещение» принимается по вранью.
    arrivals = await _arrivals(session, days or 0)

    grant_names = await access.labels(session)
    grant_names = _Names(grant_names)

    return {
        "period": period,
        "periods": [{"key": key, "title": title} for key, title, _ in PERIODS],
        "warnings": await _warnings(session),
        "journey": {
            "steps": [
                {
                    "key": step.key,
                    "title": step.title,
                    "hint": step.hint,
                    "value": step.value,
                    "segment": step.segment,
                    "share_of_previous": (
                        step.share_of(path["steps"][index - 1].value) if index else None
                    ),
                }
                for index, step in enumerate(path["steps"])
            ],
            "conversion": path["steps"][-1].share_of(path_base) if path["steps"] else 0,
            "tariffs": path["tariffs"],
            "access": path["access"],
        },
        "branches": [
            {
                "title": step.title,
                "hint": step.hint,
                "value": step.value,
                "segment": step.segment,
                "share": step.share_of(path_base),
            }
            for step in outgoing
        ],
        "daily": series,
        "arrivals": arrivals,
        "totals": {
            "users": await user_service.count_users(session),
            "opened": await session.scalar(
                select(func.count()).select_from(BotUser).where(segments.opened_tariff())
            ),
            "buyers": await session.scalar(
                select(func.count()).select_from(BotUser).where(segments.has_paid())
            ),
        },
        "products": [
            {
                "id": tariff.id,
                "code": tariff.code,
                "title": tariff.title,
                "grants_labels": access.contents(tariff, grant_names),
                "price_label": payments.price_label(tariff.price),
                "is_active": tariff.is_active,
                "sales": sales.get(tariff.code, 0),
            }
            for tariff in (
                await session.scalars(select(Tariff).order_by(Tariff.sort_order, Tariff.id))
            ).all()
        ],
    }
