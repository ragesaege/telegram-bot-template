"""Сценарии нейросети: что бот умеет делать за токены.

Один сценарий — один файл рядом, со значением SCENARIO. Файл описывает
только суть: что спросить у человека и какой запрос отправить в fal.ai.
Очередь, токены, лимиты, согласие на фото, повторы, возврат при неудаче,
карточка в панели и сообщения в «Сообщениях бота» общие, их писать не надо
(services/ai.py).

Свои сценарии кладут в папку custom: обновления шаблона её не трогают.
Как написать свой — в custom/README.md.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
import re

from app.scenarios.base import Ask, Call, Option, Scenario

__all__ = ["ALL", "BROKEN", "Ask", "Call", "Option", "Scenario", "block_of", "by_block", "get"]

log = logging.getLogger(__name__)

# Порядок в панели
_BUILT_IN = ("animate", "photoshoot", "room", "nutrition")
_KEY = re.compile(r"^[a-z][a-z0-9_]{1,19}$")
_PREFIX = "ai_"

ALL: dict[str, Scenario] = {}
# Свои файлы с ошибкой: бот работает без них, а панель говорит, что не так
BROKEN: dict[str, str] = {}


def _add(module: str) -> None:
    item = importlib.import_module(module).SCENARIO
    if not isinstance(item, Scenario):
        raise TypeError("SCENARIO должен быть Scenario(...)")
    if not _KEY.match(item.key):
        raise ValueError(f"ключ {item.key!r}: нужны латиница, цифры и подчёркивание, до 20 знаков")
    if item.key in ALL:
        raise ValueError(f"ключ {item.key!r} уже занят другим сценарием")
    if any(not _KEY.match(option.key) for option in item.options):
        raise ValueError("ключи вариантов: латиница, цифры и подчёркивание, до 20 знаков")
    ALL[item.key] = item


def _load() -> None:
    for name in _BUILT_IN:
        _add(f"{__name__}.{name}")
    from app.scenarios import custom

    for found in pkgutil.iter_modules(custom.__path__):
        if found.name.startswith("_"):
            continue
        try:
            _add(f"{custom.__name__}.{found.name}")
        except Exception as exc:  # noqa: BLE001 — чужая ошибка не должна уронить бота
            BROKEN[f"{found.name}.py"] = f"{type(exc).__name__}: {exc}"
            log.exception("Сценарий custom/%s.py не загрузился", found.name)


def get(key: str) -> Scenario | None:
    return ALL.get(key)


def block_of(key: str) -> str:
    """Ключ сообщения сценария в «Сообщениях бота»."""
    return _PREFIX + key


def by_block(block: str | None) -> Scenario | None:
    return ALL.get(block[len(_PREFIX):]) if block and block.startswith(_PREFIX) else None


_load()
