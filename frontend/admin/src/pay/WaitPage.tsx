/**
 * Вернулись с оплаты: ждём подтверждения.
 *
 * Возврат сам по себе ничего не доказывает, доступ открывает сервер.
 * Банк мог вернуть человека в другой браузер, где нет cookie. Тогда
 * главное сказать, что с деньгами всё в порядке.
 */

import { CircleCheck, LoaderCircle } from 'lucide-react'
import { useEffect, useState } from 'react'

import { PayError, payApi, type Order } from '@/pay/api'
import { MAIN_BUTTON, Message, Screen, TelegramLink } from '@/pay/parts'

const POLL_MS = 3000
// Дольше ждать молча нечестно: говорим, что делать, и продолжаем проверять
const PATIENCE_MS = 2 * 60_000

export function WaitPage({ id }: { id: number }) {
  const [order, setOrder] = useState<Order | null>(null)
  const [stranger, setStranger] = useState<PayError | null>(null)
  const [slow, setSlow] = useState(false)
  const finished = Boolean(stranger || order?.granted || order?.status === 'canceled')

  useEffect(() => {
    if (finished) return
    let stop = false
    let busy = false
    const check = async () => {
      if (busy) return
      busy = true
      try {
        const state = await payApi.order(id)
        if (!stop) setOrder(state)
      } catch (exc) {
        // Обрыв связи не ответ: спросим ещё раз
        if (!stop && exc instanceof PayError && [401, 404].includes(exc.status)) setStranger(exc)
      }
      busy = false
    }
    void check()
    const timer = window.setInterval(check, POLL_MS)
    const patience = window.setTimeout(() => setSlow(true), PATIENCE_MS)
    return () => {
      stop = true
      window.clearInterval(timer)
      window.clearTimeout(patience)
    }
  }, [finished, id])

  if (stranger)
    return (
      <Screen footer={<TelegramLink href={stranger.botLink} />}>
        <Message
          title="Вернитесь в Telegram"
          text="Если вы оплатили, доступ откроется сам, и бот пришлёт сообщение."
        />
      </Screen>
    )
  if (order?.status === 'canceled')
    return (
      <Screen
        footer={
          <a href="/pay" className={MAIN_BUTTON}>
            Попробовать ещё раз
          </a>
        }
      >
        <Message title="Оплата не прошла" text="Заказ отменён. Можно попробовать ещё раз." />
      </Screen>
    )
  const done = order?.granted
  return (
    <Screen footer={<TelegramLink href={order?.bot_link} />}>
      <div className="m-auto flex flex-col items-center gap-5">
        {done ? (
          <CircleCheck size={64} strokeWidth={1.5} className="text-ok" />
        ) : (
          <LoaderCircle size={64} strokeWidth={1.5} className="text-accent animate-spin" />
        )}
        {done ? (
          <Message title="Готово, оплата прошла" text={`«${order.title}» уже у вас. Бот прислал сообщение в Telegram.`} />
        ) : (
          <Message
            title="Ждём подтверждение оплаты…"
            text={
              slow
                ? 'Подтверждение задерживается. Если вы уже оплатили, доступ откроется сам, и бот пришлёт сообщение. Страницу можно закрыть.'
                : 'Обычно это занимает несколько секунд.'
            }
          />
        )}
      </div>
    </Screen>
  )
}
