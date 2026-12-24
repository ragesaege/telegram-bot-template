"""Сообщения бота: тексты и кнопки, которые правятся в панели.

Раздел панели «Сообщения бота» показывает их холстом: каждый блок это
одно сообщение с кнопками, стрелки показывают, куда кнопка ведёт.

Блоки двух видов.

  Системные. Их бот показывает сам в нужный момент: приветствие по
  /start, экран доступов, карточку тарифа, справку, чек... Удалить такой
  блок нельзя, иначе боту нечего будет сказать. Править можно всё, что
  видит человек: текст, фрагменты (строки, из которых экран собирается),
  подписи кнопок. Часть кнопок бот строит сам из других разделов (тарифы,
  каналы) — они показаны на карточке серым, их подписи правятся там.

  Свои. Заводятся в панели: текст и кнопки. Попасть в такой блок можно
  только по кнопке из другого блока (callback `blk:<ключ>`).

Тексты по умолчанию лежат здесь же, в реестре. При запуске недостающие
блоки создаются из него (ensure_defaults), чтобы в панели был виден
настоящий текст, а не пустое поле.

Черновик и опубликованное. Панель правит черновик (поля BotBlock), а бот
показывает подписчикам снимок BotBlock.published. Снимок обновляет только
publish(), сразу у всех сообщений: половина новой воронки хуже старой.
Исключение — рассылки: их черновик и есть то, что уйдёт.

Подстановки пишутся в фигурных скобках: {contact}, {name}, у отдельных
блоков свои ({price}, {title}, {url}). Ошибка в подстановке не ломает
отправку: неизвестная остаётся в тексте как есть (screens.safe_format).
"""

from __future__ import annotations

import html
import logging
import re
import secrets
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import scenarios
from app.models import AppSetting, BotBlock, BotBlockView, BotMedia, BotUser

log = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 10

# Ограничения Telegram: текст сообщения до 4096 знаков, подпись кнопки
# до 64 байт в callback, но читается на телефоне только около 28 знаков.
TEXT_LIMIT = 4000
BUTTON_TEXT_LIMIT = 40
CUSTOM_BUTTONS_LIMIT = 8


# ---------------------------------------------------------------------------
#  Реестр системных блоков
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Fragment:
    key: str
    title: str
    default: str
    hint: str = ""


@dataclass(frozen=True, slots=True)
class SystemButton:
    id: str
    default: str
    target: str | None = None  # куда ведёт, для стрелки на холсте
    hint: str = ""


@dataclass(frozen=True, slots=True)
class AutoRow:
    """Кнопки, которые бот строит сам из других разделов панели."""

    label: str
    target: str | None = None
    hint: str = ""
    # Откуда бот берёт кнопки: tariffs | offers | channels | files.
    # По нему панель показывает на карточке настоящие кнопки, а не описание.
    source: str = ""
    # Когда кнопки появляются, если не всегда
    when: str = ""


@dataclass(frozen=True, slots=True)
class Spec:
    key: str
    title: str
    hint: str
    text: str
    entry: tuple[str, ...] = ()
    placeholders: tuple[tuple[str, str], ...] = ()
    fragments: tuple[Fragment, ...] = ()
    buttons: tuple[SystemButton, ...] = ()
    auto: tuple[AutoRow, ...] = ()
    # Можно ли вести сюда кнопку из другого блока
    targetable: bool = False
    # Можно ли добавлять под сообщение свои кнопки
    custom_buttons: bool = False
    # Текст блока задаётся не здесь (у напоминаний свой раздел)
    text_editable: bool = True
    # Неявные переходы, которые бот делает сам: (куда, подпись)
    flows: tuple[tuple[str, str], ...] = ()


START_TEXT = (
    "Здравствуйте, {name}! Рады вас видеть.\n\n"
    "Здесь появятся полезные материалы и новости. "
    "Если есть вопрос, напишите: {contact}"
)

COMMON_PLACEHOLDERS = (
    ("contact", "контакт поддержки из настроек"),
    ("name", "имя человека в Telegram"),
)


def _scenario_spec(item: scenarios.Scenario) -> Spec:
    """Сообщение сценария нейросети: на него ставят кнопку, как на любой блок."""
    return Spec(
        key=scenarios.block_of(item.key),
        title=item.title,
        hint=f"Сценарий нейросети. {item.about} Цена и включение — в «Подключениях».",
        text=item.text,
        placeholders=COMMON_PLACEHOLDERS,
        fragments=(
            *(Fragment(f"ask_{option.key}", f"После кнопки «{option.title}»", option.ask)
              for option in item.options),
            Fragment("done", "Подпись под результатом", item.done),
        ),
        buttons=tuple(
            SystemButton(option.key, option.title, None, "Вариант сценария") for option in item.options
        ),
        targetable=True,
        custom_buttons=True,
    )


SPECS: tuple[Spec, ...] = (
    Spec(
        key="start",
        title="Приветствие и тарифы",
        hint="Первый экран по /start. Если есть включённые тарифы, под текстом появятся их кнопки.",
        text=START_TEXT,
        entry=("/start",),
        placeholders=COMMON_PLACEHOLDERS,
        auto=(AutoRow("Тарифы", "invoice", "Названия и цены — в разделе «Тарифы»", "tariffs"),),
        targetable=True,
        custom_buttons=True,
    ),
    Spec(
        key="invoice",
        title="Карточка тарифа и оплата",
        hint=(
            "Открывается кнопкой тарифа. «Оплатить» ведёт на страницу оплаты на "
            "вашем домене: там человек принимает оферту, указывает почту для "
            "чека, если она нужна, и платит."
        ),
        text=(
            "<b>{title}</b>\n{subtitle}\n\n{description}\n\n"
            "Цена: <b>{price} ₽</b>\n"
            "Платите один раз, это не подписка.\n\n"
            "Всё откроется само в течение нескольких секунд после оплаты, "
            "возвращаться сюда и что-то нажимать не нужно."
        ),
        placeholders=(
            ("title", "название тарифа"),
            ("subtitle", "подзаголовок тарифа"),
            ("description", "описание тарифа"),
            ("price", "цена"),
            ("contact", "контакт поддержки"),
        ),
        fragments=(
            Fragment("unavailable", "Тариф выключен", "Этот тариф сейчас недоступен.",
                     "Всплывающее окно, если нажали кнопку выключенного тарифа"),
        ),
        buttons=(
            SystemButton("pay", "Оплатить {price} ₽", "paid", "Открывает страницу оплаты на сайте"),
        ),
        custom_buttons=True,
    ),
    Spec(
        key="paid",
        title="Оплата прошла",
        hint="Приходит сам после оплаты. Сразу под ним бот показывает экран доступов.",
        text="Оплата прошла. «{title}» уже у вас.\n\nНиже всё, что вы купили.",
        placeholders=(("title", "название оплаченного тарифа"), ("contact", "контакт поддержки")),
        flows=(("access", "сразу ниже"),),
    ),
    Spec(
        key="granted",
        title="Доступ выдан вручную",
        hint="Когда доступ открыли в панели, в карточке пользователя. Ниже экран доступов.",
        text="Доступ открыт.",
        placeholders=COMMON_PLACEHOLDERS,
        fragments=(
            Fragment("tokens", "Начислены токены", "Вам начислено: {tokens}.",
                     "Вместо текста выше, если в карточке начислили токены"),
        ),
        flows=(("access", "сразу ниже"),),
    ),
    Spec(
        key="legacy_access",
        title="Доступ за подписку на канал",
        hint=(
            "Когда человек из канала курса нажал /start и бот выдал доступ "
            "без оплаты (настройка «Доступ за подписку»). В продажах не "
            "учитывается. Ниже экран доступов."
        ),
        text="Вы в нашем канале — доступ «{title}» открыт.\n\nНиже всё, что открылось.",
        placeholders=(("title", "название тарифа"),) + COMMON_PLACEHOLDERS,
        flows=(("access", "сразу ниже"),),
    ),
    Spec(
        key="access",
        title="Мои доступы",
        hint="По /menu и после оплаты. Экран собирается из фрагментов ниже.",
        text="<b>Ваши доступы</b>",
        entry=("/menu",),
        placeholders=COMMON_PLACEHOLDERS,
        fragments=(
            Fragment("line_channel", "Строка: канал", "{title}: закрытый канал",
                     "{title} — название канала"),
            Fragment("line_file", "Строка: файл", "{title}: файл", "{title} — название файла"),
            Fragment("line_tokens", "Строка: баланс токенов", "Баланс: {tokens}",
                     "{tokens} — остаток словами, например «5 токенов». "
                     "Видят те, у кого токены есть или были"),
            Fragment("file_locked", "Файл не куплен", "Этот файл откроется после покупки.",
                     "Всплывающее окно, если нажали кнопку чужого файла"),
            Fragment("channel_hint", "Про вход в канал",
                     "Ссылки на закрытые каналы ниже. Нажмите «Подать заявку»: "
                     "бот одобрит её сам, это занимает несколько секунд."),
            Fragment("channel_wait", "Канал ещё не готов",
                     "Доступ открыт, канал пока готовится. "
                     "Пришлём ссылку сразу, как он будет готов.",
                     "Показывается и отдельным сообщением, если после оплаты канал не нашёлся"),
            Fragment("join_declined", "Заявку отклонили",
                     "Заявку в канал «{title}» одобрить нельзя: доступ у вас пока не открыт.\n\n"
                     "Нажмите /start: там видно, как его получить. Если вы уже оплатили, "
                     "напишите нам: {contact}",
                     "Ответ тому, кто просится в канал без доступа, например по пересланной ссылке"),
            Fragment("offers_title", "Перед кнопками докупки", "Можно добавить:"),
        ),
        auto=(
            AutoRow("Каналы", None, "Названия — в разделе «Каналы»", "channels", "только купленные"),
            AutoRow("Файлы", None, "Названия — в разделе «Тарифы»", "files", "только купленные"),
            AutoRow("Докупить", "invoice", "Названия и цены — в разделе «Тарифы»", "offers",
                    "только то, что ещё не куплено"),
        ),
        targetable=True,
        custom_buttons=True,
        flows=(("no_access", "ничего не куплено"),),
    ),
    Spec(
        key="no_access",
        title="Доступов пока нет",
        hint="Вместо экрана доступов, если человек ещё ничего не купил.",
        text="Открытых доступов у вас пока нет.\n\nНажмите /start, чтобы вернуться в начало.",
        placeholders=COMMON_PLACEHOLDERS,
        custom_buttons=True,
    ),
    Spec(
        key="help",
        title="Справка",
        hint="По команде /help.",
        text=(
            "<b>Команды:</b>\n"
            "/start  начало\n"
            "/menu  ваши доступы\n"
            "/help  эта справка\n\n"
            "Если нужна помощь: {contact}"
        ),
        entry=("/help",),
        placeholders=COMMON_PLACEHOLDERS,
        targetable=True,
        custom_buttons=True,
    ),
    Spec(
        key="ai",
        title="Нейросеть: согласие и ответы",
        hint=(
            "Общее для всех сценариев. Текст сверху человек видит один раз, перед первым фото. "
            "Ниже ответы бота, пока он работает и если что-то не так."
        ),
        text=(
            "<b>Перед первым фото</b>\n\n"
            "Чтобы выполнить просьбу, бот передаст ваше фото и слова сервису нейросети fal.ai за "
            "рубежом. У себя бот удалит фото сразу после работы.\n\n"
            "Нажимая «Согласен», вы разрешаете обработку и подтверждаете, что на фото вы сами или "
            "человек, который не против."
        ),
        placeholders=COMMON_PLACEHOLDERS,
        fragments=(
            Fragment("free", "Есть бесплатные попытки", "Бесплатных попыток: {count}.",
                     "Строка под сообщением сценария"),
            Fragment("price", "Цена", "Стоит {price}. На балансе {tokens}.",
                     "Строка под сообщением сценария, когда бесплатные закончились"),
            Fragment("no_tokens", "Не хватает токенов",
                     "Нужно {price}, а на балансе {tokens}. Пополните баланс, и продолжим.",
                     "Под сообщением бот сам покажет тарифы с токенами"),
            Fragment("wait", "Пока готовит", "Готовлю. Обычно это занимает до минуты.",
                     "Когда результат придёт, бот это сообщение уберёт"),
            Fragment("wait_video", "Пока готовит видео",
                     "Готовлю видео. Это занимает несколько минут, можно закрыть чат: пришлю сюда."),
            Fragment("wrong_photo", "Не то фото",
                     "Пришлите фотографию: JPG, PNG или WEBP до 10 МБ."),
            Fragment("wrong_words", "Нужны слова", "Напишите ответ словами, одним сообщением."),
            Fragment("busy", "Предыдущее ещё в работе",
                     "Ещё готовлю предыдущее. Пришлю его и возьмусь за новое."),
            Fragment("limit", "Личный лимит на сегодня",
                     "На сегодня это всё. Приходите завтра!", "Лимит задаётся в «Подключениях»"),
            Fragment("limit_all", "Общий лимит на сегодня",
                     "Сегодня просьб было слишком много. Попробуйте завтра.",
                     "Когда закончился дневной лимит на всех"),
            Fragment("moderation", "Просьба отклонена",
                     "Нейросеть отклонила это фото или просьбу по своим правилам. Попробуйте другое."),
            Fragment("failed", "Не получилось",
                     "Не получилось. Попробуйте ещё раз чуть позже.", "Сбой нейросети"),
            Fragment("returned", "Токены вернулись", "Вернули на баланс: {tokens}.",
                     "Добавляется к отказу, если токены были списаны"),
            Fragment("off", "Сценарий выключен", "Сейчас это недоступно."),
        ),
        buttons=(
            SystemButton("agree", "Согласен", None, "Под этим сообщением"),
            SystemButton("again", "Ещё раз", None, "Под готовым результатом"),
        ),
        custom_buttons=True,
    ),
    *(_scenario_spec(item) for item in scenarios.ALL.values()),
    Spec(
        key="receipt",
        title="Чек",
        hint="Отправляется из раздела «Заказы», когда вы вставляете ссылку на чек.",
        text=(
            "🧾 <b>Чек по вашей покупке</b>\n\n"
            "{url}\n\n"
            "Чек сформирован в приложении «Мой налог» Федеральной налоговой службы."
        ),
        placeholders=(("url", "ссылка на чек"), ("contact", "контакт поддержки")),
        custom_buttons=True,
    ),
    Spec(
        key="followups",
        title="Подписи кнопок по умолчанию",
        hint=(
            "Эти подписи подставляются в новые напоминания и рассылки. "
            "В уже созданных кнопки меняются в них самих."
        ),
        text="",
        buttons=(
            SystemButton("tariffs", "Посмотреть тарифы", "start"),
            SystemButton("stop", "Не напоминать", "followups_stopped",
                         "Отписка от напоминаний"),
        ),
        text_editable=False,
    ),
    Spec(
        key="followups_stopped",
        title="Напоминания отключены",
        hint="Ответ на кнопку «Не напоминать».",
        text=(
            "Напоминания отключены, больше не побеспокою.\n\n"
            "Купленное остаётся у вас, а вернуться к тарифам можно в любой момент: /start"
        ),
        placeholders=COMMON_PLACEHOLDERS,
        fragments=(Fragment("toast", "Всплывающая подсказка", "Больше не напомню"),),
        custom_buttons=True,
    ),
    Spec(
        key="error",
        title="Ошибка",
        hint="Если в боте что-то сломалось.",
        text=(
            "Что-то сломалось на нашей стороне. Мы это уже видим и разбираемся.\n\n"
            "Попробуйте ещё раз через минуту. Если деньги списались, они никуда "
            "не денутся: доступ откроется, как только всё починим."
        ),
        placeholders=(("contact", "контакт поддержки"),),
        fragments=(
            Fragment("too_fast", "Слишком частые нажатия",
                     "Секунду. Предыдущее нажатие ещё обрабатывается."),
        ),
    ),
)

BY_KEY = {spec.key: spec for spec in SPECS}


# ---------------------------------------------------------------------------
#  Кеш
# ---------------------------------------------------------------------------
#
# Бот читает тексты на каждое нажатие. Панель живёт в другом процессе и
# сбросить кеш бота не может, поэтому он короткий: правка доходит до бота
# за десять секунд.


@dataclass(slots=True)
class Block:
    key: str
    system: bool
    title: str
    text: str
    buttons: list[dict] = field(default_factory=list)
    fragments: dict[str, str] = field(default_factory=dict)
    command: str | None = None
    media_id: int | None = None


_cache: dict[str, Block] = {}
_cache_at: float = 0.0


def _from_spec(spec: Spec) -> Block:
    return Block(
        key=spec.key,
        system=True,
        title=spec.title,
        text=spec.text,
        buttons=[{"id": b.id, "text": b.default, "kind": "system"} for b in spec.buttons],
        fragments={f.key: f.default for f in spec.fragments},
    )


_CONTENT = ("title", "text", "buttons", "fragments", "command", "media_id")


def snapshot(row: BotBlock) -> dict:
    """Содержимое черновика целиком: то, что уйдёт в публикацию."""
    return {name: getattr(row, name) for name in _CONTENT}


def _from_row(row: BotBlock) -> Block:
    """Блок, каким он будет после публикации."""
    return _build(row.key, snapshot(row))


def _build(key: str, data: dict) -> Block:
    spec = BY_KEY.get(key)
    text = data.get("text") or ""
    block = Block(
        key=key,
        system=spec is not None,
        title=data.get("title") or (spec.title if spec else ""),
        text=text if text.strip() or spec is None else spec.text,
        buttons=list(data.get("buttons") or []),
        fragments=dict(data.get("fragments") or {}),
        command=data.get("command"),
        media_id=data.get("media_id"),
    )
    if spec is not None:
        # Пустой фрагмент или пропавшая системная кнопка — значение по
        # умолчанию. Иначе стёртое поле в панели означало бы дыру в экране.
        for frag in spec.fragments:
            if not (block.fragments.get(frag.key) or "").strip():
                block.fragments[frag.key] = frag.default
        have = {b.get("id") for b in block.buttons}
        for button in spec.buttons:
            if button.id not in have:
                block.buttons.insert(0, {"id": button.id, "text": button.default, "kind": "system"})
    return block


_draft: ContextVar[bool] = ContextVar("bot_blocks_draft", default=False)


@contextmanager
def draft_view():
    """Внутри показывается черновик: для проверки на себе до публикации."""
    token = _draft.set(True)
    try:
        yield
    finally:
        _draft.reset(token)


def is_draft_view() -> bool:
    return _draft.get()


async def load(session: AsyncSession, *, force: bool = False) -> dict[str, Block]:
    global _cache, _cache_at
    if _draft.get():
        rows = await session.scalars(select(BotBlock).where(BotBlock.removed.is_(False)))
        return {
            **{spec.key: _from_spec(spec) for spec in SPECS},
            **{row.key: _from_row(row) for row in rows},
        }
    if not force and _cache and (time.monotonic() - _cache_at) < CACHE_TTL_SECONDS:
        return _cache

    rows = (await session.scalars(select(BotBlock))).all()
    result = {spec.key: _from_spec(spec) for spec in SPECS}
    for row in rows:
        if is_broadcast(row.key):
            result[row.key] = _from_row(row)
        elif row.published is not None:
            result[row.key] = _build(row.key, row.published)
    _cache = result
    _cache_at = time.monotonic()
    return _cache


def invalidate() -> None:
    global _cache_at
    _cache_at = 0.0


# ---------------------------------------------------------------------------
#  Чтение ботом
# ---------------------------------------------------------------------------


def _fill(template: str, values: dict) -> str:
    from app.bot.screens import safe_format

    text = safe_format(template, **values)
    # Пустой подзаголовок или описание оставляли бы дыры в три строки
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


async def _values(session: AsyncSession, extra: dict) -> dict:
    from app.services import settings_service as cfg

    values = {"contact": await cfg.support_contact(session), "name": ""}
    values.update({k: ("" if v is None else v) for k, v in extra.items()})
    return values


async def text(session: AsyncSession, key: str, **values) -> str:
    """Текст блока с подстановками."""
    blocks = await load(session)
    block = blocks.get(key)
    template = block.text if block else (BY_KEY[key].text if key in BY_KEY else "")
    return _fill(template, await _values(session, values))


async def fragment(session: AsyncSession, key: str, part: str, /, **values) -> str:
    blocks = await load(session)
    block = blocks.get(key)
    template = (block.fragments.get(part) if block else None) or _default_fragment(key, part)
    return _fill(template, await _values(session, values))


async def label(session: AsyncSession, key: str, button_id: str, **values) -> str:
    """Подпись системной кнопки."""
    blocks = await load(session)
    block = blocks.get(key)
    template = ""
    if block:
        for button in block.buttons:
            if button.get("id") == button_id:
                template = button.get("text") or ""
    if not template.strip():
        template = _default_label(key, button_id)
    return _fill(template, await _values(session, values))


def peek_fragment(key: str, name: str) -> str:
    """Фрагмент без похода в базу: для мест, где сессии нет.

    Берёт то, что уже лежит в кеше, даже устаревшее: старый текст лучше,
    чем никакого. Если кеш пуст — значение по умолчанию.
    """
    block = _cache.get(key)
    value = block.fragments.get(name) if block else None
    return value or _default_fragment(key, name)


def peek_label(key: str, button_id: str) -> str:
    block = _cache.get(key)
    for button in block.buttons if block else ():
        if button.get("id") == button_id and (button.get("text") or "").strip():
            return button["text"]
    return _default_label(key, button_id)


def peek_text(key: str) -> str:
    block = _cache.get(key)
    value = block.text if block else None
    return value or (BY_KEY[key].text if key in BY_KEY else "")


async def custom_rows(session: AsyncSession, key: str) -> list[list]:
    """Свои кнопки блока, готовые для клавиатуры. Неподключённые пропускаются."""
    from aiogram.types import InlineKeyboardButton

    blocks = await load(session)
    block = blocks.get(key)
    if block is None:
        return []

    rows = []
    for button in block.buttons:
        caption = (button.get("text") or "").strip()
        kind = button.get("kind")
        if not caption or kind == "system":
            continue
        if kind == "url" and button.get("url"):
            rows.append([InlineKeyboardButton(text=caption, url=button["url"])])
        elif kind == "pay" and button.get("target"):
            # На карточку тарифа: ссылку на оплату готовит она
            rows.append(
                [InlineKeyboardButton(text=caption, callback_data=f"buy:{button['target']}")]
            )
        elif kind == "stop":
            rows.append([InlineKeyboardButton(text=caption, callback_data="stop_followups")])
        elif kind == "block" and button.get("target") in blocks:
            if not is_draft_view() and not await _scenario_works(session, button["target"]):
                continue  # сценарий выключили — кнопка пропала сама
            # В проверочном сообщении кнопка ведёт дальше по черновику
            prefix = "try" if is_draft_view() else "blk"
            rows.append(
                [InlineKeyboardButton(text=caption, callback_data=f"{prefix}:{button['target']}")]
            )
    return rows


async def _scenario_works(session: AsyncSession, target: str) -> bool:
    from app.services import ai

    scenario = scenarios.by_block(target)
    return scenario is None or await ai.enabled(session, scenario)


async def media_of(session: AsyncSession, key: str) -> int | None:
    blocks = await load(session)
    block = blocks.get(key)
    return block.media_id if block else None


async def by_command(session: AsyncSession, command: str) -> str | None:
    """Свой блок, открывающийся этой командой."""
    command = command.lower()
    for block in (await load(session)).values():
        if block.command and block.command.lower() == command:
            return block.key
    return None


async def track(session: AsyncSession, key: str, user_id: int | None) -> None:
    """Отметить, что человек увидел блок. Для счётчика на холсте.

    Ошибка здесь не должна стоить человеку ответа: учёт вспомогательный.
    """
    if not user_id or is_draft_view():
        return
    try:
        async with session.begin_nested():
            await session.execute(
                pg_insert(BotBlockView)
                .values(block_key=key, user_id=user_id)
                .on_conflict_do_update(
                    index_elements=[BotBlockView.block_key, BotBlockView.user_id],
                    set_={"hits": BotBlockView.hits + 1, "last_at": func.now()},
                )
            )
    except Exception:  # noqa: BLE001
        log.exception("Не удалось учесть показ блока %s", key)


async def view_counts(session: AsyncSession) -> dict[str, int]:
    rows = await session.execute(
        select(BotBlockView.block_key, func.count()).group_by(BotBlockView.block_key)
    )
    return {key: count for key, count in rows.all()}


def _default_fragment(key: str, name: str) -> str:
    spec = BY_KEY.get(key)
    for frag in spec.fragments if spec else ():
        if frag.key == name:
            return frag.default
    return ""


def _default_label(key: str, button_id: str) -> str:
    spec = BY_KEY.get(key)
    for button in spec.buttons if spec else ():
        if button.id == button_id:
            return button.default
    return ""


async def name_of(session: AsyncSession, user_id: int) -> str:
    """Имя человека для {name}, когда Telegram его в этот момент не прислал."""
    user = await session.get(BotUser, user_id)
    return esc(user.first_name if user else "")


def esc(value: str | None) -> str:
    return html.escape(value or "", quote=False)


# ---------------------------------------------------------------------------
#  Наполнение и правка
# ---------------------------------------------------------------------------


EXAMPLE_BLOCK = dict(
    key="m_example",
    system=False,
    title="Подробнее",
    text=(
        "<b>Что здесь будет</b>\n\n"
        "Полезные материалы, новости и ответы на вопросы.\n\n"
        "Написать нам: {contact}"
    ),
    buttons=[],
    fragments={},
)
EXAMPLE_BUTTON = {
    "id": "c_example", "text": "Подробнее", "kind": "block", "target": EXAMPLE_BLOCK["key"],
}


def _add_published(session: AsyncSession, **content) -> None:
    """Заготовка сразу опубликована: боту есть что ответить с первого дня."""
    row = BotBlock(**content)
    row.published = snapshot(row)
    session.add(row)


async def ensure_defaults(session: AsyncSession) -> None:
    """Создаёт недостающие системные блоки из реестра.

    Приветствие раньше хранилось в настройках (start_text). Если там
    что-то написано, переносим именно его, а не текст из кода: владелец
    мог его уже поправить.
    """
    existing = set((await session.scalars(select(BotBlock.key))).all())
    created = 0
    for spec in SPECS:
        if spec.key in existing:
            continue
        block = _from_spec(spec)
        text_value = block.text
        if spec.key == "start":
            old = await session.get(AppSetting, "start_text")
            if old is not None and (old.value or "").strip():
                text_value = old.value
        buttons = block.buttons
        if spec.key == "start" and not existing:
            # Чистая установка: пример, как кнопка ведёт к следующему сообщению
            buttons = [EXAMPLE_BUTTON]
            _add_published(session, **EXAMPLE_BLOCK)
        _add_published(
            session,
            key=spec.key,
            system=True,
            title=spec.title,
            text=text_value,
            buttons=buttons,
            fragments=block.fragments,
        )
        created += 1
    if created:
        await session.flush()
        log.info("Сообщения бота: создано блоков %s", created)
    invalidate()


# ---------------------------------------------------------------------------
#  Публикация
# ---------------------------------------------------------------------------

# Когда владелец впервые нажал «Опубликовать»: до этого в боте заготовки
PUBLISHED_AT = "funnel_published_at"


def status_of(row: BotBlock) -> str:
    """new — подписчики его не видели, changed — видят старое, published."""
    if row.published is None:
        return "new"
    # Название блока видно только в панели, публиковать из-за него нечего
    draft = replace(_from_row(row), title="")
    live = replace(_build(row.key, row.published), title="")
    return "published" if draft == live else "changed"


async def _funnel_rows(session: AsyncSession) -> list[BotBlock]:
    rows = await session.scalars(select(BotBlock).order_by(BotBlock.key))
    return [row for row in rows if not is_broadcast(row.key)]


async def pending(session: AsyncSession) -> int:
    """Сколько сообщений отличается от того, что видят подписчики."""
    rows = await _funnel_rows(session)
    return sum(1 for row in rows if row.removed or status_of(row) != "published")


async def drop_media(session: AsyncSession, media_id: int | None) -> None:
    """Удалить файл, если он не нужен ни черновику, ни опубликованному."""
    if not media_id:
        return
    await session.flush()
    used = await session.scalar(
        select(BotBlock.key)
        .where(
            or_(
                BotBlock.media_id == media_id,
                BotBlock.published["media_id"].as_integer() == media_id,
            )
        )
        .limit(1)
    )
    media = None if used else await session.get(BotMedia, media_id)
    if media is not None:
        await session.delete(media)
        await session.flush()


async def erase(session: AsyncSession, row: BotBlock) -> None:
    """Удалить блок совсем, вместе с файлами и счётчиком."""
    files = {row.media_id, (row.published or {}).get("media_id")}
    await session.execute(
        BotBlockView.__table__.delete().where(BotBlockView.block_key == row.key)
    )
    await session.delete(row)
    for media_id in files:
        await drop_media(session, media_id)


async def publish(session: AsyncSession) -> int:
    """Показать подписчикам всё, что сейчас в черновике."""
    changed = 0
    for row in await _funnel_rows(session):
        if row.removed:
            await erase(session, row)
            changed += 1
            continue
        if status_of(row) != "published":
            changed += 1
        old_media = (row.published or {}).get("media_id")
        row.published = snapshot(row)
        if old_media != row.media_id:
            await drop_media(session, old_media)
    if await session.get(AppSetting, PUBLISHED_AT) is None:
        moment = await session.scalar(select(func.now()))
        session.add(AppSetting(key=PUBLISHED_AT, value=moment.isoformat()))
    await session.flush()
    invalidate()
    return changed


async def discard(session: AsyncSession) -> None:
    """Вернуть черновик к опубликованному. Новые напоминания остаются:
    у них своё время отправки, и удаляют их на своём листе."""
    rows = await _funnel_rows(session)
    for row in rows:
        # Команды уникальны: сначала освобождаем все, потом раздаём
        row.command = None
    await session.flush()
    for row in rows:
        if row.published is None:
            if not is_reminder(row.key):
                await erase(session, row)
            continue
        draft_media = row.media_id
        for name in _CONTENT:
            setattr(row, name, row.published.get(name))
        row.removed = False
        if draft_media != row.media_id:
            await drop_media(session, draft_media)
    await session.flush()
    invalidate()


# Сообщения рассылок хранятся теми же блоками, но на холсте их нет:
# это не шаги воронки, а разовые письма.
BROADCAST_PREFIX = "bc"


def is_broadcast(key: str) -> bool:
    return key.startswith(BROADCAST_PREFIX)


# Напоминания тоже блоки, но живут на своём листе. Префикс с «_»:
# системные ключи вроде followups на него не похожи.
REMINDER_PREFIX = "rem_"


def is_reminder(key: str) -> bool:
    return key.startswith(REMINDER_PREFIX)


def is_hidden(key: str) -> bool:
    """Блока нет на холсте воронки, и вести в него кнопкой нельзя."""
    return is_broadcast(key) or is_reminder(key)


async def render(session: AsyncSession, key: str, name: str = ""):
    """Текст, кнопки и вложение блока для отправки одному человеку."""
    from aiogram.types import InlineKeyboardMarkup

    text = await bot_blocks_text(session, key, name)
    rows = await custom_rows(session, key)
    media_id = await media_of(session, key)
    media = await session.get(BotMedia, media_id) if media_id else None
    return text, (InlineKeyboardMarkup(inline_keyboard=rows) if rows else None), media


async def bot_blocks_text(session: AsyncSession, key: str, name: str) -> str:
    return await text(session, key, name=name)


def new_key() -> str:
    return "m" + secrets.token_hex(4)


def new_button_id() -> str:
    return "c" + secrets.token_hex(3)
