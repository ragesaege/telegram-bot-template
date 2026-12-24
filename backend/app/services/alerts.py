"""Уведомления о сбоях: чтобы о поломке узнавали не из жалобы.

Сбой бывает не только в боте. Выдачу после оплаты делает фоновый воркер,
уведомление от ЮKassa принимает API, рассылку ведёт очередь. Если молчит
любой из них, первым о поломке узнаёт покупатель.

Поэтому канал один на все процессы. Он решает три задачи.

ДОХОДИТ ОТОВСЮДУ. Бот, воркер и панель — разные процессы, и у панели
нет под рукой готового бота. Поэтому отправка умеет работать и с чужим
экземпляром, и со своим одноразовым.

НЕ ПРЕВРАЩАЕТСЯ В ШУМ. Сломанный обработчик, на который жмут сто человек,
без защиты превращает телефон в непрерывный звон, и следующее —
по-настоящему важное — сообщение теряется в потоке. Поэтому одинаковые
сбои повторяются не чаще раза в час, а в самом сообщении видно, сколько
раз это случилось с прошлого раза.

НЕ БУДИТ ТЕХ, КОМУ ЭТО БЕСПОЛЕЗНО. Владелице продукта трейсбек не нужен:
сделать с ним она ничего не может, а каждое «⚠️ Сбой» пугает. Поэтому
список получателей свой — ALERT_IDS; если он пуст, остаётся прежнее
поведение и пишем владельцам.
"""

from __future__ import annotations

import logging
import time

from app.config import settings

log = logging.getLogger(__name__)

# Как часто повторять сообщение об одной и той же поломке
REPEAT_AFTER = 3600.0

# Когда об этом сбое писали в прошлый раз и сколько раз он случился с тех пор
_last_sent: dict[str, float] = {}
_skipped: dict[str, int] = {}


def recipients() -> list[int]:
    """Кому уходят сообщения о сбоях."""
    return settings.alert_ids or settings.owner_ids


async def notify(text: str, *, key: str, bot=None, owners: bool = False) -> bool:
    """Сообщить о сбое. True — сообщение ушло.

    `key` — чем один сбой отличается от другого. Обычно это тип ошибки
    и место: одинаковые ключи сливаются в одно сообщение в час.

    `owners` — дело не техническое, а хозяйское (деньги, права в канале):
    пишем владельцам, даже если для сбоев задан отдельный список.
    """
    targets = (settings.owner_ids if owners else []) or recipients()
    if not targets:
        return False

    now = time.monotonic()
    last = _last_sent.get(key)
    if last is not None and now - last < REPEAT_AFTER:
        _skipped[key] = _skipped.get(key, 0) + 1
        return False

    repeated = _skipped.pop(key, 0)
    _last_sent[key] = now

    if repeated:
        text += f"\n\nЗа последний час такое же: ещё {repeated} раз."

    own = bot is None
    if own:
        bot = _make_bot()
        if bot is None:
            return False

    sent = False
    try:
        for target in targets:
            try:
                await bot.send_message(target, text)
                sent = True
            except Exception as exc:  # noqa: BLE001
                log.warning("Не удалось сообщить о сбое получателю %s: %s", target, exc)
    finally:
        if own:
            try:
                await bot.session.close()
            except Exception:  # noqa: BLE001
                pass

    if not sent:
        # Не дошло никому: в следующий раз попробуем снова, а не через час
        _last_sent.pop(key, None)
    return sent


async def failure(
    where: str, exception: BaseException, *, detail: str = "", bot=None
) -> bool:
    """Готовое сообщение о пойманном исключении.

    Текст написан для человека, который чинить не будет: что сломалось
    и чем это грозит. Разбираться всё равно по журналу контейнера,
    поэтому трассировки здесь нет — только то, по чему её найдут.
    """
    signature = f"{type(exception).__name__}: {str(exception)[:160]}"
    text = (
        f"⚠️ Сбой: {where}\n\n"
        f"<code>{_escape(signature)}</code>"
    )
    if detail:
        text += f"\n\n{_escape(detail)}"
    text += "\n\nПодробности — в журнале контейнера."

    return await notify(text, key=f"{where}|{type(exception).__name__}", bot=bot)


def _make_bot():
    """Одноразовый бот для процессов, у которых своего нет (панель)."""
    if not settings.bot_token or ":" not in settings.bot_token:
        return None

    from app.telegram_api import make_bot

    return make_bot()


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def reset() -> None:
    """Забыть, о чём уже сообщали. Нужно тестам."""
    _last_sent.clear()
    _skipped.clear()
