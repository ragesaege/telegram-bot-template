"""Экраны, которые собираются в нескольких местах.

Экран доступов показывается трижды: по /menu, сразу после оплаты и из
фоновой задачи, когда уведомление об оплате пришло, пока человек не
смотрел в бота. Собирать его в трёх местах значит однажды поправить два
из них — поэтому он здесь один.

Тексты и подписи кнопок берутся из блоков раздела «Сообщения бота»
(services/bot_blocks.py). Здесь только порядок, в котором экран
собирается, и правила, что кому показывать.
"""

from __future__ import annotations

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import access_codes, scenarios
from app.bot import keyboards
from app.models import Channel, ProductFile
from app.services import bot_blocks, channels, entitlements, pay_links, tariffs, tokens


def _markup(rows: list) -> InlineKeyboardMarkup | None:
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def owned_files(session: AsyncSession, features) -> list[ProductFile]:
    ids = [access_codes.file_id_of(code) for code in features if access_codes.is_file(code)]
    if not ids:
        return []
    rows = await session.scalars(
        select(ProductFile).where(ProductFile.id.in_(ids)).order_by(ProductFile.id)
    )
    return list(rows.all())


async def access_screen(
    session: AsyncSession, bot: Bot, user_id: int, name: str = ""
) -> tuple[str, InlineKeyboardMarkup | None]:
    """Что человек купил и что с этим делать."""
    # Из фоновых задач имя не приходит, берём из базы
    name = name or await bot_blocks.name_of(session, user_id)
    features = await entitlements.active_features(session, user_id)
    has_channel = any(access_codes.is_channel(code) for code in features)

    with_tokens = await tokens.known(session, user_id)

    if not features and not with_tokens:
        text = await bot_blocks.text(session, "no_access", name=name)
        return text, _markup(await bot_blocks.custom_rows(session, "no_access"))

    lines = [await bot_blocks.text(session, "access", name=name), ""]

    chat_ids = [access_codes.chat_id_of(c) for c in features if access_codes.is_channel(c)]
    if chat_ids:
        owned_channels = await session.scalars(
            select(Channel)
            .where(Channel.chat_id.in_(chat_ids))
            .order_by(Channel.sort_order, Channel.id)
        )
        for channel in owned_channels:
            line = await bot_blocks.fragment(session, "access", "line_channel", title=esc(channel.title), name=name)
            lines.append("✓ " + line)

    files = await owned_files(session, features)
    for item in files:
        line = await bot_blocks.fragment(session, "access", "line_file", title=esc(item.title), name=name)
        lines.append("✓ " + line)

    if with_tokens:
        left = tokens.label(await tokens.balance(session, user_id))
        lines.append(await bot_blocks.fragment(session, "access", "line_tokens", tokens=left, name=name))

    # Каналы отбираются по правам: покупатель одного курса не должен
    # получить ссылку на канал другого.
    ready_channels = (
        await channels.invite_link_for(session, bot, features) if has_channel else []
    )
    if has_channel:
        name_ = "channel_hint" if ready_channels else "channel_wait"
        lines.extend(["", await bot_blocks.fragment(session, "access", name_, name=name)])

    # Докупить предлагаем только то, чего у человека нет целиком.
    #
    # Тариф, хотя бы одно право которого уже куплено, не показываем:
    # «Полный доступ» тому, у кого уже есть канал, означает заплатить
    # второй раз за то же самое. Такая покупка заканчивается просьбой
    # вернуть деньги, и правильно заканчивается.
    offers = [
        tariff
        for tariff in await tariffs.active(session)
        if not (set(tariff.features) & features)
    ]
    if offers:
        lines.extend(["", await bot_blocks.fragment(session, "access", "offers_title", name=name)])

    markup = keyboards.access(
        channels=ready_channels,
        files=files,
        offers=offers,
        extra=await bot_blocks.custom_rows(session, "access"),
    )
    return "\n".join(lines).strip(), markup


async def tariffs_screen(
    session: AsyncSession, name: str = ""
) -> tuple[str, InlineKeyboardMarkup | None]:
    """Приветствие и под ним кнопки тарифов, если они есть.

    Без тарифов бот здоровается точно так же: им можно пользоваться и без
    продаж, а «тарифы настраиваются» человеку ни о чём не говорит.

    Служебных строк вроде ссылок на документы здесь нет: на первом экране
    человек решает, покупать ли, и всё лишнее отвлекает. Оферта
    показывается там, где она нужна, на экране оплаты.
    """
    items = await tariffs.active(session)
    text = await bot_blocks.text(session, "start", name=name)
    extra = await bot_blocks.custom_rows(session, "start")
    return text, keyboards.tariffs(items, extra=extra) if items or extra else None


async def help_screen(
    session: AsyncSession, name: str = ""
) -> tuple[str, InlineKeyboardMarkup | None]:
    text = await bot_blocks.text(session, "help", name=name)
    return text, _markup(await bot_blocks.custom_rows(session, "help"))


async def block_screen(
    session: AsyncSession, bot: Bot, user_id: int, key: str, name: str = ""
) -> tuple[str, InlineKeyboardMarkup | None] | None:
    """Экран по кнопке `blk:<ключ>`: системный или свой блок.

    None — такого блока больше нет: его удалили в панели, а кнопка
    осталась в старом сообщении.
    """
    if key == "start":
        return await tariffs_screen(session, name)
    if key == "access":
        return await access_screen(session, bot, user_id, name)
    if key == "help":
        return await help_screen(session, name)
    scenario = scenarios.by_block(key)
    if scenario is not None:
        text = await bot_blocks.text(session, key, name=name)
        choices = [
            [InlineKeyboardButton(
                text=await bot_blocks.label(session, key, option.key),
                callback_data=f"ai:go:{scenario.key}:{option.key}",
            )]
            for option in scenario.options
        ]
        return text, _markup([*choices, *await bot_blocks.custom_rows(session, key)])

    blocks = await bot_blocks.load(session)
    block = blocks.get(key)
    if block is None or block.system or bot_blocks.is_hidden(key):
        return None
    text = await bot_blocks.text(session, key, name=name)
    return text or "…", _markup(await bot_blocks.custom_rows(session, key))


async def tariff_card(
    session: AsyncSession, tariff, user_id: int, name: str = ""
) -> tuple[str, InlineKeyboardMarkup]:
    """Карточка тарифа. Кнопка ведёт на страницу оплаты, счёт создаётся там."""
    price = keyboards.money(tariff.price)
    text = await bot_blocks.text(
        session,
        "invoice",
        title=esc(tariff.title),
        subtitle=esc(tokens.subtitle(tariff)),
        description=tariff.description or "",
        price=price,
        name=name,
    )
    label = await bot_blocks.label(session, "invoice", "pay", price=price, name=name)
    extra = await bot_blocks.custom_rows(session, "invoice")
    url = pay_links.url_for(user_id, tariff.id)
    return text, keyboards.tariff_card(tariff.code, label, url, extra)


# ---------------------------------------------------------------------------
#  Подстановки в текстах из панели
# ---------------------------------------------------------------------------
#
# Тексты напоминаний и рассылок пишет не программист, а владелец. Лишняя
# фигурная скобка или опечатка в имени подстановки не должны приводить к
# тому, что человек вместо сообщения получает молчание. Поэтому ошибки
# формата гасятся, и в худшем случае видна невыполненная подстановка.


class _Forgiving(dict):
    """Неизвестная подстановка остаётся в тексте как есть."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def esc(text: str | None) -> str:
    """Экранирование для HTML-разметки Telegram."""
    import html

    return html.escape(text or "", quote=False)


def safe_format(template: str, **values) -> str:
    import logging
    import string

    try:
        return string.Formatter().vformat(template or "", (), _Forgiving(values))
    except (ValueError, IndexError, KeyError) as exc:
        logging.getLogger(__name__).warning("Сломанная разметка в тексте: %s", exc)
        return template or ""


async def values(session: AsyncSession, **extra: str) -> dict[str, str]:
    """Подстановки, доступные в ЛЮБОМ тексте из панели.

    {contact} — контакт поддержки, {name} — имя человека. Цены здесь нет:
    тарифов три, и «{price}» в общем тексте означал бы неизвестно какую.
    Цены человек видит на кнопках тарифов, куда ведёт кнопка под текстом.
    """
    from app.services import settings_service as cfg

    result = {"contact": await cfg.support_contact(session), "name": ""}
    result.update(extra)
    return result
