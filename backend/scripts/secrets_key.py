"""Ключ шифрования подключений.

    python -m scripts.secrets_key new       напечатать новую строку ключа
    python -m scripts.secrets_key check     прочитать все сохранённые значения
    python -m scripts.secrets_key reseal    перешифровать всё первым ключом

Смена ключа: дописать новую строку ПЕРВОЙ в файл ключей, выполнить
reseal, затем check, и только потом убрать старую строку.
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy import select

from app import crypto
from app.db import dispose_engine, get_session
from app.models import IntegrationSecret


async def _walk(reseal: bool) -> int:
    failed = changed = 0
    async with get_session() as session:
        for row in (await session.scalars(select(IntegrationSecret))).all():
            try:
                value = crypto.decrypt(row.name, row.value)
            except crypto.SecretsError as error:
                print(f"{row.name}: {error}")
                failed += 1
                continue
            if reseal and not crypto.is_current(row.value):
                row.value = crypto.encrypt(row.name, value)
                changed += 1
        await session.commit()
    await dispose_engine()
    print(f"Перешифровано: {changed}. Не прочитано: {failed}.")
    return 1 if failed else 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "new":
        print(crypto.new_key_line())
    elif command in ("check", "reseal"):
        raise SystemExit(asyncio.run(_walk(command == "reseal")))
    else:
        raise SystemExit(__doc__)
