"""Выгрузки в Excel: люди и продажи.

Файл собирается в память и отдаётся браузеру — на объёмах этого продукта
(тысячи строк, не миллионы) это проще и надёжнее временных файлов
на диске, которые потом некому удалять.
"""

from __future__ import annotations

import io
from datetime import datetime

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import PaymentStatus
from app.models import BotUser, Payment
from app.services import segments as segment_service
from app.services import settings_service as cfg

HEADER_FONT = Font(bold=True)


def _finish(workbook: Workbook, sheet) -> bytes:
    """Оформление и упаковка в байты.

    Ширина колонок считается по содержимому: файл открывают, чтобы
    прочитать, а не чтобы растаскивать столбцы мышью.
    """
    for column_index, column in enumerate(sheet.columns, start=1):
        longest = max(
            (len(str(cell.value)) for cell in column if cell.value is not None),
            default=0,
        )
        sheet.column_dimensions[get_column_letter(column_index)].width = min(
            60, max(12, longest + 2)
        )

    # Имя человек задаёт себе сам. «=ССЫЛКА(…)» в нём должно остаться
    # текстом, а не стать формулой в файле владельца
    for row in sheet.iter_rows():
        for cell in row:
            if cell.data_type == "f":
                cell.data_type = "s"

    for cell in sheet[1]:
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center")
    sheet.freeze_panes = "A2"

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _text(value: str | None) -> str:
    """Без служебных символов: из-за одного такого не сохранился бы весь файл."""
    return ILLEGAL_CHARACTERS_RE.sub("", value or "")


def _naive(moment: datetime | None) -> datetime | None:
    """Excel не умеет хранить часовой пояс.

    Приводим к местному времени проекта и снимаем пояс: иначе openpyxl
    отказывается записывать значение, а выгрузка падает целиком.
    """
    if moment is None:
        return None
    return moment.astimezone(cfg.tz()).replace(tzinfo=None)


async def users_xlsx(session: AsyncSession, segment_key: str = "all") -> bytes:
    """Список людей выбранного сегмента.

    Сегмент тот же, что показан на экране: цифра в панели и число строк
    в файле обязаны совпадать, иначе отчёту перестают верить.
    """
    segment = segment_service.get(segment_key)
    rows = await session.scalars(
        segment_service.people_query(segment).order_by(BotUser.created_at.desc())
    )

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Пользователи"
    sheet.append(
        [
            "ID",
            "Имя",
            "Username",
            "Метка",
            "Пришёл",
            "Купил",
            "Последняя активность",
            "Заблокировал бота",
        ]
    )

    for user in rows.all():
        sheet.append(
            [
                user.id,
                _text(user.display_name),
                f"@{user.username}" if user.username else "",
                _text(user.source_code),
                _naive(user.created_at),
                _naive(user.purchased_at),
                _naive(user.last_active_at),
                "да" if user.is_blocked else "",
            ]
        )

    return _finish(workbook, sheet)


async def payments_xlsx(session: AsyncSession, only_paid: bool = False) -> bytes:
    """Журнал платежей.

    По умолчанию выгружаются все, включая неудавшиеся: именно по ним
    разбирают жалобы «я платил, а доступа нет». Отдельный режим
    «только оплаченные» нужен для сверки с выпиской ЮKassa и с чеками
    в «Моём налоге».
    """
    query = select(Payment).order_by(Payment.created_at.desc())
    if only_paid:
        query = query.where(Payment.status == PaymentStatus.succeeded)

    rows = await session.scalars(query)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Платежи"
    sheet.append(
        [
            "№",
            "Дата создания",
            "Дата оплаты",
            "Статус",
            "Сумма",
            "Тариф",
            "ID пользователя",
            "Пользователь",
            "Номер в платёжной системе",
            "Доступ выдан",
            "Чек отправлен",
        ]
    )

    for payment in rows.all():
        sheet.append(
            [
                payment.id,
                _naive(payment.created_at),
                _naive(payment.paid_at),
                payment.status.label,
                float(payment.amount or 0),
                _text(payment.tariff_title or payment.tariff_code),
                payment.user_id,
                _text(payment.user.display_name) if payment.user else "",
                payment.provider_payment_id or "",
                _naive(payment.granted_at),
                _naive(payment.receipt_sent_at),
            ]
        )

    return _finish(workbook, sheet)
