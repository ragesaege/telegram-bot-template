/**
 * Оплата в браузере: /pay (тариф и согласия) и /pay/<номер> (ждём банк).
 *
 * Сюда ведёт кнопка «Оплатить» из карточки тарифа в боте. В ссылке после
 * «#» личный код: меняем его на cookie и сразу убираем из адреса.
 */

import { useCallback, useEffect, useState } from 'react'

import { CheckoutPage } from '@/pay/CheckoutPage'
import { WaitPage } from '@/pay/WaitPage'
import { PayError, payApi, type PayPage } from '@/pay/api'
import { Message, Screen, TelegramLink } from '@/pay/parts'
import { Button, Skeleton } from '@/shared/ui/primitives'

const orderId = Number(/^\/pay\/(\d+)\/?$/.exec(window.location.pathname)?.[1] ?? 0)

const code = window.location.hash.slice(1)
if (code) window.history.replaceState(null, '', window.location.pathname)

// Один запрос на загрузку: в разработке React вызывает эффекты дважды
let opening: Promise<PayPage> | null = null
const enter = () => (opening ??= code ? payApi.open(code) : payApi.page())

export function PayApp() {
  return orderId ? <WaitPage id={orderId} /> : <Checkout />
}

function Checkout() {
  const [page, setPage] = useState<PayPage | null>(null)
  const [error, setError] = useState<PayError | null>(null)

  const load = useCallback(() => {
    setError(null)
    enter()
      .then((data) => {
        document.title = `Оплата · ${data.project_name}`
        setPage(data)
      })
      .catch((exc) => {
        opening = null
        setError(exc instanceof PayError ? exc : new PayError(0, 'Проверьте связь и попробуйте ещё раз.'))
      })
  }, [])
  useEffect(load, [load])

  if (error?.status === 401)
    return (
      <Screen footer={<TelegramLink href={error.botLink} />}>
        <Message title="Ссылка устарела" text={error.message} />
      </Screen>
    )
  if (error)
    return (
      <Screen footer={<Button onClick={load}>Повторить</Button>}>
        <Message title="Страница не загрузилась" text={error.message} />
      </Screen>
    )
  if (!page)
    return (
      <Screen>
        <Skeleton h={36} w="50%" />
        <Skeleton h={76} />
        <Skeleton h={76} />
      </Screen>
    )
  if (page.owned)
    return (
      <Screen footer={<TelegramLink href={page.bot_link} />}>
        <Message title="Уже оплачено" text="Доступ открыт, он ждёт вас в боте." />
      </Screen>
    )
  if (page.problem || page.tariffs.length === 0)
    return (
      <Screen footer={<TelegramLink href={page.bot_link} />}>
        <Message
          title="Оплата пока недоступна"
          text={page.problem || 'Сейчас нет тарифов в продаже.'}
        />
      </Screen>
    )
  return <CheckoutPage page={page} />
}
