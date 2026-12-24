"""Открыть на час вкладку «Подключения» без входа: для ops/server.sh.

    python -m scripts.first_run open       открыть
    python -m scripts.first_run install    открыть, только если никто ещё не входил
"""

from __future__ import annotations

import asyncio
import sys

from app.config import settings
from app.db import dispose_engine, get_session
from app.services import first_run


async def main(command: str) -> int:
    try:
        async with get_session() as session:
            if command == "install" and await first_run.was_login(session):
                print("Владелец уже входил в панель, вкладка подключений закрыта.")
                return 0
            await first_run.open_for_owner(session)
            await session.commit()
    finally:
        await dispose_engine()
    print(
        f"Откройте {settings.admin_public_url} и подключите бота. Вход для этого не нужен, "
        f"вкладка открыта {first_run.MINUTES} минут."
    )
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("open", "install"):
        raise SystemExit(__doc__)
    raise SystemExit(asyncio.run(main(sys.argv[1])))
