"""Клавиатуры бота.

Везде inline-кнопки, обычной клавиатуры в проекте нет: она занимает пол
экрана на телефоне и остаётся висеть, когда уже не нужна.

Коды в callback_data короткие и с префиксом через двоеточие (`buy:full`).
Префикс нужен не для красоты: по нему middleware решает, какое нажатие
считать дорогим и тормозить, а какое пропускать без задержки.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.models import Channel, ProductFile, Tariff
from app.services import bot_blocks


def tariffs(items: list[Tariff], extra: list | None = None) -> InlineKeyboardMarkup:
    """Список тарифов. Каждый своей строкой: в две колонки названия
    вроде «Полный доступ» обрезаются до нечитаемого."""
    rows = [
        [
            InlineKeyboardButton(
                text=_tariff_button(item),
                callback_data=f"buy:{item.code}",
            )
        ]
        for item in items
    ]
    # Свои кнопки из раздела «Сообщения бота» — под тарифами
    rows.extend(extra or [])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def tariff_card(
    code: str, label: str, url: str, extra: list | None = None
) -> InlineKeyboardMarkup:
    """Кнопка на страницу оплаты и свои кнопки под ней.

    Кнопки «Я оплатил» нет намеренно: доступ приходит сам."""
    pay = {"url": url} if url else {"callback_data": f"pay:{code}"}
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label, **pay)],
            *(extra or []),
        ]
    )


def access(
    *,
    channels: list[Channel] | None = None,
    files: list[ProductFile] | None = None,
    offers: list[Tariff] | None = None,
    extra: list | None = None,
) -> InlineKeyboardMarkup | None:
    """Что человек может сделать с купленным и что добавить.

    Непокупленные тарифы показываются сразу кнопками с ценой, а не общей
    кнопкой «купить ещё»: лишний переход к списку это лишний повод
    передумать, а цена на кнопке отвечает на главный вопрос без нажатия.
    """
    rows: list[list[InlineKeyboardButton]] = []

    for channel in channels or []:
        if channel.invite_url:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=_fit(channel.button_label), url=channel.invite_url
                    )
                ]
            )

    for item in files or []:
        rows.append(
            [InlineKeyboardButton(text=_fit(item.title), callback_data=f"file:{item.id}")]
        )

    for tariff in offers or []:
        rows.append(
            [
                InlineKeyboardButton(
                    text=_tariff_button(tariff),
                    callback_data=f"buy:{tariff.code}",
                )
            ]
        )

    rows.extend(extra or [])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


# Столько знаков помещается в кнопку во всю ширину на узком телефоне.
# Длиннее Telegram обрезает подпись многоточием посередине, и человек не
# видит ни конца названия, ни цены.
BUTTON_LIMIT = 28


def _fit(text: str, limit: int = BUTTON_LIMIT) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _tariff_button(tariff: Tariff) -> str:
    """Короткое имя и цена. Цена важнее названия, поэтому режется имя."""
    price = f" · {money(tariff.price)} ₽"
    return _fit(tariff.button_label, BUTTON_LIMIT - len(price)) + price


def money(value) -> str:
    """Цена без лишних копеек: 2490, но 2490,50."""
    return f"{value:.2f}".removesuffix(".00").replace(".", ",")


# ---------------------------------------------------------------------------
#  Напоминания и рассылки
# ---------------------------------------------------------------------------


def broadcast_kb(with_tariffs: bool) -> InlineKeyboardMarkup | None:
    """Кнопка под сообщением рассылки: к тарифам или ничего."""
    if not with_tariffs:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=bot_blocks.peek_label("followups", "tariffs"),
                    callback_data="menu:tariffs",
                )
            ]
        ]
    )
