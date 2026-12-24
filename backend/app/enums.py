"""Перечисления, общие для бота и панели.

Все они пишутся в базу как строки (VARCHAR + значение), а не как нативный
PostgreSQL ENUM: добавить новое значение в нативный enum можно только через
ALTER TYPE, что в бою неудобно.
"""

from __future__ import annotations

import enum


# ============================================================================
#  Доступы и продажи
# ============================================================================


class PaymentStatus(str, enum.Enum):
    """Состояние платежа. Значения повторяют статусы ЮKassa, чтобы не
    переводить их туда-обратно и не терять смысл на переводе."""

    pending = "pending"                          # ссылка создана, человек не оплатил
    waiting_for_capture = "waiting_for_capture"  # оплачен, ждёт подтверждения
    succeeded = "succeeded"                      # деньги получены, доступ выдан
    canceled = "canceled"                        # отменён или истёк
    refunded = "refunded"                        # деньги вернули целиком, доступ закрыт

    @property
    def label(self) -> str:
        return _PAYMENT_LABELS.get(self, self.value)


_PAYMENT_LABELS = {
    PaymentStatus.pending: "Ожидает оплаты",
    PaymentStatus.waiting_for_capture: "Ожидает подтверждения",
    PaymentStatus.succeeded: "Оплачен",
    PaymentStatus.canceled: "Отменён",
    PaymentStatus.refunded: "Возвращён",
}


class DeliveryStatus(str, enum.Enum):
    """Что стало с напоминанием, которое бот отправлял человеку."""

    sent = "sent"      # дошло
    retry = "retry"    # не дошло, бот попробует ещё раз сам
    failed = "failed"  # не дошло, ждёт решения владельца


class TokenReason(str, enum.Enum):
    """Почему изменился баланс токенов (services/tokens.py)."""

    purchase = "purchase"    # купил
    refund = "refund"        # деньги вернули, токены забрали
    spend = "spend"          # потратил на генерацию
    give_back = "give_back"  # генерация не удалась, токены вернулись
    manual = "manual"        # владелец из панели

    @property
    def label(self) -> str:
        return _TOKEN_LABELS[self]


_TOKEN_LABELS = {
    TokenReason.purchase: "Покупка",
    TokenReason.refund: "Возврат денег",
    TokenReason.spend: "Генерация",
    TokenReason.give_back: "Генерация не удалась",
    TokenReason.manual: "Вручную из панели",
}


class GenerationStatus(str, enum.Enum):
    """Где сейчас просьба к нейросети. Порядок — в services/ai.py."""

    queued = "queued"
    sending = "sending"
    running = "running"
    done = "done"
    failed = "failed"


# ============================================================================
#  Закрытый канал
# ============================================================================


class ChannelMemberStatus(str, enum.Enum):
    """Где человек находится по отношению к каналу.

    Заявку на вход бот одобряет сам, по факту оплаты, поэтому нужны оба
    исхода решения: отклонённую заявку нельзя терять — именно из неё
    вырастает обращение «я оплатил, а меня не пустили».
    """

    invited = "invited"      # ссылка выдана, заявку не подавал
    requested = "requested"  # заявка подана, решение не принято
    approved = "approved"    # заявка одобрена, человек в канале
    declined = "declined"    # заявка отклонена
    left = "left"            # вышел сам
    kicked = "kicked"        # удалён администратором

    @property
    def label(self) -> str:
        return _CHANNEL_MEMBER_LABELS.get(self, self.value)


_CHANNEL_MEMBER_LABELS = {
    ChannelMemberStatus.invited: "Ссылка выдана",
    ChannelMemberStatus.requested: "Заявка подана",
    ChannelMemberStatus.approved: "В канале",
    ChannelMemberStatus.declined: "Заявка отклонена",
    ChannelMemberStatus.left: "Вышел",
    ChannelMemberStatus.kicked: "Удалён",
}


# ============================================================================
#  Служебное: очередь задач, панель, журнал
# ============================================================================


class JobType(str, enum.Enum):
    """Тяжёлые операции. Панель ставит задачу, бот её исполняет.

    Почему так: ограничение скорости отправки в Telegram должно быть одно
    на всё приложение. Если бы панель слала сама, два процесса выдавали бы
    двойной поток и словили бы бан.
    """

    broadcast = "broadcast"                # рассылка по сегменту
    revoke_broadcast = "revoke_broadcast"  # удалить рассылку у получателей
    notify_payment = "notify_payment"      # оплата прошла: сказать и выдать доступ
    grant_access = "grant_access"          # оператор выдал доступ вручную
    channel_invite = "channel_invite"      # отправить ссылку на закрытый канал
    approve_join = "approve_join"          # одобрить заявку, если с первого раза не вышло
    remove_from_channel = "remove_from_channel"  # доступ закрыт: убрать из канала
    send_receipt = "send_receipt"          # вручить покупателю чек из «Моего налога»
    followup = "followup"                  # очередной шаг цепочки напоминаний

    @property
    def label(self) -> str:
        return _JOB_LABELS.get(self, self.value)


# Название нужно каждому типу: label читает словарь напрямую, и
# пропущенный ключ роняет страницу задач в панели, а не показывает
# пустую ячейку.
_JOB_LABELS = {
    JobType.broadcast: "Рассылка",
    JobType.revoke_broadcast: "Отзыв рассылки",
    JobType.notify_payment: "Выдача после оплаты",
    JobType.grant_access: "Выдача вручную",
    JobType.channel_invite: "Ссылка на канал",
    JobType.approve_join: "Одобрение заявки в канал",
    JobType.remove_from_channel: "Удаление из канала",
    JobType.send_receipt: "Отправка чека",
    JobType.followup: "Напоминание",
}


class JobStatus(str, enum.Enum):
    queued = "queued"
    running = "running"
    done = "done"
    failed = "failed"
    cancelled = "cancelled"

    @property
    def label(self) -> str:
        return _JOB_STATUS_LABELS.get(self, self.value)


_JOB_STATUS_LABELS = {
    JobStatus.queued: "В очереди",
    JobStatus.running: "Выполняется",
    JobStatus.done: "Готово",
    JobStatus.failed: "Ошибка",
    JobStatus.cancelled: "Отменена",
}


class EventKind(str, enum.Enum):
    """Журнал действий.

    Нужен для двух вещей: разобрать спорную ситуацию («я оплатил, а в
    канал не пустили») и построить воронку. Решения по заявкам в канал
    принимает бот автоматически, и без журнала доказать, почему заявку
    отклонили, невозможно.
    """

    start = "start"                          # запуск бота
    tariffs_shown = "tariffs_shown"          # увидел тарифы
    payment_created = "payment_created"      # создана ссылка на оплату
    payment_succeeded = "payment_succeeded"  # оплата прошла
    payment_canceled = "payment_canceled"    # оплата отменена или истекла
    payment_refunded = "payment_refunded"    # деньги вернули покупателю
    access_granted = "access_granted"        # выдано право
    access_revoked = "access_revoked"        # право отозвано вручную
    channel_invited = "channel_invited"      # выдана ссылка на канал
    join_requested = "join_requested"        # подал заявку в канал
    join_approved = "join_approved"          # заявка одобрена
    join_declined = "join_declined"          # заявка отклонена
    channel_removed = "channel_removed"      # удалён из канала после закрытия доступа
    broadcast_click = "broadcast_click"      # нажал кнопку под рассылкой
    followup_sent = "followup_sent"          # ушло напоминание
    unsubscribed = "unsubscribed"            # отписался от напоминаний
    blocked = "blocked"                      # заблокировал бота
    admin_action = "admin_action"            # действие оператора в панели
    consent_given = "consent_given"          # согласие с офертой или политикой

    @property
    def label(self) -> str:
        return _EVENT_LABELS.get(self, self.value)


_EVENT_LABELS = {
    EventKind.start: "Запустил бота",
    EventKind.tariffs_shown: "Увидел тарифы",
    EventKind.payment_created: "Создана ссылка на оплату",
    EventKind.payment_succeeded: "Оплатил",
    EventKind.payment_canceled: "Оплата отменена",
    EventKind.payment_refunded: "Возврат денег",
    EventKind.access_granted: "Выдан доступ",
    EventKind.access_revoked: "Доступ отозван",
    EventKind.channel_invited: "Получил ссылку на канал",
    EventKind.join_requested: "Подал заявку в канал",
    EventKind.join_approved: "Заявка одобрена",
    EventKind.join_declined: "Заявка отклонена",
    EventKind.channel_removed: "Удалён из канала",
    EventKind.broadcast_click: "Нажал кнопку в рассылке",
    EventKind.followup_sent: "Получил напоминание",
    EventKind.unsubscribed: "Отписался от напоминаний",
    EventKind.blocked: "Заблокировал бота",
    EventKind.admin_action: "Действие оператора",
    EventKind.consent_given: "Согласие с документом",
}


class ConsentKind(str, enum.Enum):
    """С каким документом человек согласился.

    Согласие с офертой и согласие на обработку данных спрашиваются на
    странице оплаты, двумя отдельными отметками. Согласие отправить фото
    нейросети бот просит перед первой работой.
    """

    privacy = "privacy"   # политика обработки персональных данных
    offer = "offer"       # договор оферты

    @property
    def label(self) -> str:
        return _CONSENT_LABELS.get(self, self.value)


_CONSENT_LABELS = {
    ConsentKind.privacy: "Политика обработки данных",
    ConsentKind.offer: "Договор оферты",
}
