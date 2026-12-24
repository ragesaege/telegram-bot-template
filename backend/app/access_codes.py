"""Коды доступов: что именно открывает покупка.

Тариф это название, цена и любой набор позиций:

    channel:<id чата>      закрытый канал из раздела «Каналы»
    file:<номер файла>     файл из раздела «Тарифы», обычно PDF

Канал записан номером чата в Telegram, а не номером строки в нашей
таблице. Строка исчезает, когда канал убирают из списка, и при повторном
добавлении появляется с другим номером. Номер чата остаётся тем же,
поэтому купленный доступ не теряется.

Модуль без зависимостей: его читают и модели, и сервисы, и бот.
"""

from __future__ import annotations

import re

_VALID = re.compile(r"^(channel:-?\d+|file:\d+)$")


def channel(chat_id: int) -> str:
    return f"channel:{chat_id}"


def file(file_id: int) -> str:
    return f"file:{file_id}"


def is_valid(code: str) -> bool:
    return bool(_VALID.match(code or ""))


def is_channel(code: str) -> bool:
    return is_valid(code) and code.startswith("channel:")


def is_file(code: str) -> bool:
    return is_valid(code) and code.startswith("file:")


def chat_id_of(code: str) -> int:
    return int(code.split(":", 1)[1])


def file_id_of(code: str) -> int:
    return int(code.split(":", 1)[1])
