"""Шифрование ключей интеграций: токен бота, ключи оплаты, fal.ai.

AES-256-GCM из библиотеки cryptography. Шифр не только прячет значение,
но и замечает подмену: испорченная запись не расшифруется вовсе.

ГДЕ ЛЕЖИТ КЛЮЧ ШИФРОВАНИЯ

В файле (SECRETS_KEY_FILE), отдельно от базы, репозитория и резервной
копии базы. Украденная база без этого файла бесполезна. Файл создаёт
установщик, у каждой установки он свой. Потеряли файл — сохранённые
ключи не вернуть, их придётся ввести в панели заново.

В файле по строке на ключ: «имя:base64». Первая строка — действующий
ключ, им шифруется всё новое. Остальные нужны, чтобы прочитать старое:
так ключ меняют без потери данных (python -m scripts.secrets_key rotate).

Имя поля входит в проверку подлинности: зашифрованный ключ оплаты,
переставленный в базе на место токена бота, не расшифруется.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import settings

NONCE_BYTES = 12


class SecretsError(Exception):
    """Не удалось зашифровать или прочитать. Текст можно показать владельцу."""


def new_key_line() -> str:
    """Строка для файла ключей: случайные 256 бит под своим именем."""
    raw = base64.b64encode(AESGCM.generate_key(bit_length=256)).decode()
    return f"k{secrets.token_hex(3)}:{raw}"


def _source() -> str:
    path = settings.secrets_key_file.strip()
    if path:
        try:
            return Path(path).read_text(encoding="utf-8")
        except OSError:
            raise SecretsError("Файл с ключом шифрования на сервере не читается.") from None
    return settings.secrets_key


def _keys() -> list[tuple[str, bytes]]:
    keys: list[tuple[str, bytes]] = []
    for line in _source().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, encoded = line.partition(":")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raw = b""
        if not name or len(raw) != 32:
            raise SecretsError("Файл с ключом шифрования на сервере повреждён.")
        keys.append((name, raw))
    if not keys:
        raise SecretsError("На сервере не создан ключ шифрования.")
    return keys


def ready() -> str | None:
    """None — шифровать можно, иначе причина словами."""
    try:
        _keys()
    except SecretsError as error:
        return str(error)
    return None


def encrypt(field: str, value: str) -> str:
    name, key = _keys()[0]
    nonce = os.urandom(NONCE_BYTES)
    sealed = AESGCM(key).encrypt(nonce, value.encode(), field.encode())
    return f"{name}:{base64.b64encode(nonce + sealed).decode()}"


def decrypt(field: str, stored: str) -> str:
    name, _, encoded = stored.partition(":")
    key = dict(_keys()).get(name)
    if key is None:
        raise SecretsError("Значение зашифровано другим ключом. Введите его заново.")
    try:
        blob = base64.b64decode(encoded, validate=True)
        plain = AESGCM(key).decrypt(blob[:NONCE_BYTES], blob[NONCE_BYTES:], field.encode())
    except (InvalidTag, binascii.Error, ValueError):
        raise SecretsError("Значение в базе повреждено. Введите его заново.") from None
    return plain.decode()


def _signature(key: bytes, purpose: str, text: str) -> str:
    # Свой ключ на каждое назначение: подпись не подойдёт к чужому месту
    own = hmac.new(key, f"sign:{purpose}".encode(), hashlib.sha256).digest()
    raw = hmac.new(own, text.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(raw[:24]).decode()


def sign(purpose: str, text: str) -> str:
    return _signature(_keys()[0][1], purpose, text)


def verify(purpose: str, text: str, signature: str) -> bool:
    return any(
        hmac.compare_digest(_signature(key, purpose, text).encode(), signature.encode())
        for _, key in _keys()
    )


def is_current(stored: str) -> bool:
    """Зашифровано ли действующим ключом (для смены ключа)."""
    return stored.partition(":")[0] == _keys()[0][0]


def mask(value: str) -> str:
    """Что видно в панели вместо ключа: только последние четыре знака."""
    value = value.strip()
    return f"••••{value[-4:]}" if len(value) >= 12 else "••••" if value else ""
