"""Из чего состоит сценарий. Здесь только описания, без работы с сетью."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

Result = Literal["image", "video", "text"]


@dataclass(frozen=True, slots=True)
class Option:
    """Вариант на выбор: кнопка под сообщением сценария."""

    key: str
    title: str
    # Что бот попросит после нажатия
    ask: str
    # Добавляется к заданию сценария
    prompt: str = ""
    # False — фото не нужно, человек отвечает словами
    photo: bool = True


@dataclass(frozen=True, slots=True)
class Ask:
    """Просьба человека, готовая к отправке."""

    # Задание сценария + выбранный вариант + слова человека
    prompt: str
    # Ссылка на фото человека или пустая строка
    photo: str
    # Ключ варианта или пустая строка
    option: str


@dataclass(frozen=True, slots=True)
class Call:
    """Запрос к fal.ai: какая модель и что ей передать.

    Поля и цены — на странице модели, вкладка API: https://fal.ai/models
    """

    model: str
    payload: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Scenario:
    # Латиница, без пробелов. После запуска не менять: по ключу хранится история
    key: str
    title: str
    # Одна фраза для карточки в панели
    about: str
    # Подпись кнопки в боте
    button: str
    # Сообщение, которое открывает кнопка. Без вариантов оно же просит фото
    text: str
    # Подпись под результатом
    done: str
    # Задание нейросети. Владелец правит его в панели
    prompt: str
    # Что присылает модель: image, video или text
    result: Result
    # Сколько fal.ai берёт за один раз, в долларах, примерно
    price_usd: Decimal
    # Собирает запрос
    build: Callable[[Ask], Call]
    options: tuple[Option, ...] = field(default=())
    # Стоимость и бесплатные попытки на старте. Владелец меняет в панели
    tokens: int = 1
    free: int = 1

    def option(self, key: str) -> Option | None:
        return next((item for item in self.options if item.key == key), None)

    def wants_photo(self, key: str = "") -> bool:
        chosen = self.option(key)
        return chosen.photo if chosen else True
