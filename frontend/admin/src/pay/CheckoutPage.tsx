/**
 * Тариф, почта для чека, согласия и переход к оплате.
 *
 * Кнопка «Оплатить» не выключается: нажали без отметок — подсказка
 * говорит, чего не хватает, и пустое подсвечивается. Сервер проверяет
 * то же самое. Карту вводят уже на странице платёжной системы.
 */

import { useEffect, useRef, useState } from 'react'

import { PayError, payApi, type PayPage, type Plan } from '@/pay/api'
import { Agreement, DocLink, PayButton, Screen } from '@/pay/parts'
import { cn } from '@/shared/lib/cn'
import { buttonClass } from '@/shared/ui/primitives'

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/

export function CheckoutPage({ page }: { page: PayPage }) {
  const [planId, setPlanId] = useState(page.tariff_id ?? page.tariffs[0].id)
  const [choosing, setChoosing] = useState(page.tariff_id === null)
  const [email, setEmail] = useState('')
  const [offer, setOffer] = useState(false)
  const [privacy, setPrivacy] = useState(false)
  const [tried, setTried] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const field = useRef<HTMLInputElement>(null)

  // «Назад» с оплаты возвращает эту страницу из памяти браузера,
  // с занятой кнопкой. Оживляем её
  useEffect(() => {
    const back = (event: PageTransitionEvent) => event.persisted && setBusy(false)
    window.addEventListener('pageshow', back)
    return () => window.removeEventListener('pageshow', back)
  }, [])

  const plan = page.tariffs.find((item) => item.id === planId) ?? page.tariffs[0]
  const address = email.trim()
  const emailOk = !page.asks_email || (address ? EMAIL.test(address) : page.email !== '')
  const offerOk = !page.offer || offer
  const privacyOk = !page.privacy || privacy

  const pay = async () => {
    setTried(true)
    if (!emailOk) {
      setError(address ? 'Проверьте почту для чека' : 'Введите почту для чека')
      field.current?.focus()
      return
    }
    if (!offerOk || !privacyOk) {
      setError(
        !offerOk && !privacyOk
          ? 'Отметьте оба пункта'
          : offerOk
            ? 'Подтвердите согласие с политикой конфиденциальности'
            : 'Примите условия публичной оферты',
      )
      return
    }
    setError('')
    setBusy(true)
    try {
      const order = await payApi.checkout({
        tariff_id: plan.id,
        email: address,
        offer_accepted: offer,
        privacy_accepted: privacy,
        offer: page.offer,
        privacy: page.privacy,
      })
      window.location.assign(order.url)
    } catch (exc) {
      setError(exc instanceof PayError ? exc.message : 'Не получилось открыть оплату. Проверьте связь.')
      setBusy(false)
    }
  }

  return (
    <Screen
      footer={
        <>
          {error ? (
            <p role="alert" className="text-err text-center text-sm">
              {error}
            </p>
          ) : null}
          <PayButton busy={busy} onClick={pay}>
            {busy ? 'Открываем оплату…' : `Оплатить ${plan.price}`}
          </PayButton>
        </>
      }
    >
      <div>
        <h1 className="t-page">Оплата</h1>
        <p className="text-muted">{page.project_name}</p>
      </div>
      {/* Покупатель должен видеть, кому откроется доступ */}
      <p className="bg-surface-2 rounded-card px-4 py-3 text-base">
        <span className="text-muted">Аккаунт: </span>
        <span className="font-medium">{page.account}</span>
      </p>

      <div role="radiogroup" aria-label="Тариф" className="flex flex-col gap-2.5">
        {(choosing ? page.tariffs : [plan]).map((item) => (
          <PlanRow
            key={item.id}
            plan={item}
            selected={item.id === plan.id}
            disabled={busy}
            onSelect={() => setPlanId(item.id)}
          />
        ))}
        {!choosing && page.tariffs.length > 1 ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => setChoosing(true)}
            className={buttonClass('link', 'min-h-11 self-start text-sm')}
          >
            Изменить тариф
          </button>
        ) : null}
      </div>

      {page.asks_email ? (
        <label className="flex flex-col gap-1.5">
          <span className="t-label">Почта для чека</span>
          <input
            ref={field}
            type="email"
            inputMode="email"
            autoComplete="email"
            readOnly={busy}
            value={email}
            placeholder={page.email || 'mail@example.ru'}
            aria-invalid={(tried && !emailOk) || undefined}
            onChange={(event) => setEmail(event.target.value)}
            className={cn(
              'bg-surface h-12 rounded-card border px-4 text-base outline-none',
              tried && !emailOk ? 'border-err' : 'border-line-strong focus:border-accent',
            )}
          />
          {page.email ? (
            <span className="t-caption">Пусто — чек придёт на прежний адрес, {page.email}</span>
          ) : null}
        </label>
      ) : null}

      <div className="divide-line bg-surface-2 divide-y rounded-card px-4">
        {page.privacy ? (
          <Agreement checked={privacy} error={tried && !privacy} onChange={setPrivacy}>
            Согласен с <DocLink href={page.privacy}>политикой конфиденциальности</DocLink>
          </Agreement>
        ) : null}
        {page.offer ? (
          <Agreement checked={offer} error={tried && !offer} onChange={setOffer}>
            Принимаю условия <DocLink href={page.offer}>публичной оферты</DocLink>
          </Agreement>
        ) : null}
      </div>
    </Screen>
  )
}

function PlanRow({
  plan,
  selected,
  disabled,
  onSelect,
}: {
  plan: Plan
  selected: boolean
  disabled: boolean
  onSelect: () => void
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      disabled={disabled}
      onClick={onSelect}
      className={cn(
        'flex min-h-[68px] items-center gap-3 rounded-card border px-4 py-3 text-left',
        selected ? 'border-accent bg-accent-soft' : 'border-line-strong bg-surface',
      )}
    >
      <span
        className={cn(
          'flex size-5 shrink-0 items-center justify-center rounded-full border-[1.5px]',
          selected ? 'border-accent' : 'border-faint',
        )}
      >
        {selected ? <span className="bg-accent size-2.5 rounded-full" /> : null}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block t-card">{plan.title}</span>
        {plan.subtitle ? <span className="text-muted block text-sm">{plan.subtitle}</span> : null}
      </span>
      <span className="tnum text-lg font-semibold whitespace-nowrap">{plan.price}</span>
    </button>
  )
}
