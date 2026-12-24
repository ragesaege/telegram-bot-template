"""Чеки покупателям: кто ждёт и как отправить.

Продавец на НПД пробивает чек в приложении «Мой налог» и обязан передать
его покупателю (ст. 14 закона 422-ФЗ). ЮKassa с 29.12.2025 перестала
делать это за самозанятых, поэтому чек отправляем сами, в тот же чат,
где человек оплачивал.

Запуск внутри контейнера:
    docker compose exec backend python -m scripts.receipts list
    docker compose exec backend python -m scripts.receipts send 12 https://...

Отправка идёт очередью, а не напрямую: ограничитель частоты Telegram
живёт в процессе бота, и слать мимо него нельзя, иначе при нескольких
чеках подряд можно словить ограничение на весь бот. Поэтому скрипт
ставит задачу, а исполняет её бот, обычно в течение пяти секунд.

Обычно чеки отправляют в панели, раздел «Заказы». Это запасной путь на
случай, если панель недоступна.
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from sqlalchemy import select

from app.db import dispose_engine, get_session
from app.enums import JobStatus, JobType, PaymentStatus
from app.models import BotUser, Job, Payment

log = logging.getLogger("receipts")


async def waiting() -> None:
    """Оплаченные покупки, по которым чек ещё не отправлен."""
    async with get_session() as session:
        rows = (
            await session.execute(
                select(Payment, BotUser)
                .join(BotUser, BotUser.id == Payment.user_id)
                .where(
                    Payment.status == PaymentStatus.succeeded,
                    Payment.receipt_sent_at.is_(None),
                    Payment.receipt_by == "manual",
                )
                .order_by(Payment.paid_at)
            )
        ).all()

    if not rows:
        print("Все чеки отправлены.")
        return

    print(f"{'платёж':>7}  {'сумма':>9}  {'оплачен':<16}  покупатель")
    print("-" * 70)
    for payment, user in rows:
        paid = payment.paid_at.strftime("%d.%m.%Y %H:%M") if payment.paid_at else ""
        who = f"@{user.username}" if user.username else (user.first_name or "")
        print(
            f"{payment.id:>7}  {payment.amount:>9.2f}  {paid:<16}  "
            f"{who} (id {user.id}), {payment.tariff_title or ''}"
        )

    print(f"\nЖдут чека: {len(rows)}")
    print("Отправить: python -m scripts.receipts send <платёж> <ссылка на чек>")


async def send(payment_id: int, url: str) -> None:
    link = url.strip()
    if not link.startswith("https://"):
        raise SystemExit(
            "Ссылка на чек должна начинаться с https:// . "
            "Скопируйте её целиком в «Моём налоге»."
        )

    async with get_session() as session:
        payment = await session.get(Payment, payment_id)
        if payment is None:
            raise SystemExit(f"Платежа {payment_id} нет. Посмотреть список: list")

        if payment.status != PaymentStatus.succeeded:
            raise SystemExit(
                f"Платёж {payment_id} не оплачен (статус {payment.status.value}). "
                "Чек по неоплаченной покупке отправлять нельзя."
            )

        if payment.receipt_sent_at is not None:
            when = payment.receipt_sent_at.strftime("%d.%m.%Y %H:%M")
            print(f"Внимание: чек по этому платежу уже отправляли {when}.")

        session.add(
            Job(
                type=JobType.send_receipt,
                status=JobStatus.queued,
                payload={"payment_id": payment.id, "url": link},
            )
        )
        await session.commit()

    print(f"Чек по платежу {payment_id} поставлен в очередь, бот отправит его за секунды.")
    print("Проверить: python -m scripts.receipts list")


def main() -> None:
    logging.basicConfig(level=logging.WARNING)

    parser = argparse.ArgumentParser(description="Чеки покупателям")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("list", help="кому ещё не отправлен чек")

    out = commands.add_parser("send", help="отправить чек покупателю в бот")
    out.add_argument("payment_id", type=int, help="номер платежа из списка")
    out.add_argument("url", help="ссылка на чек из «Моего налога»")

    args = parser.parse_args()
    action = waiting() if args.command == "list" else send(args.payment_id, args.url)

    async def run() -> None:
        try:
            await action
        finally:
            await dispose_engine()

    asyncio.run(run())


if __name__ == "__main__":
    main()
