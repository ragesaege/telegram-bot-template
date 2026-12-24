/**
 * Приём платежей: одна система на бота или ни одной.
 *
 * Сначала один вопрос, потом поля только выбранной системы. Сервер
 * проверяет новые ключи до сохранения: не подошли — работает прежняя.
 */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'

import { CardHead, CopyLine, Out, STATE_BADGE, Steps } from '@/features/connections/parts'
import { api } from '@/shared/api/client'
import { dateTime } from '@/shared/lib/format'
import { ONBOARDING, type ModuleState } from '@/shared/lib/onboarding'
import { useAction } from '@/shared/lib/useAction'
import { Modal } from '@/shared/ui/Modal'
import { Badge, Button, Card, Field, Input, Notice, Option, SectionLabel, Select, Skeleton } from '@/shared/ui/primitives'

type Provider = 'yookassa' | 'prodamus'

interface PaymentsSetup {
  provider: Provider | ''
  title: string
  state: ModuleState
  detail: string
  test: boolean
  checked_at: string | null
  notice_at: string | null
  problem: { text: string; link: string; action: string } | null
  notify_urls: Record<Provider, string>
  saved: {
    yookassa: { shop_id: string; secret_mask: string; receipts: string; vat_code: number }
    prodamus: { form_url: string; secret_mask: string }
  }
}

const KEY = ['integrations', 'payments']
const TOUCHED = [KEY, ONBOARDING, ['overview'], ['warnings'], ['products'], ['payments']]

const TITLES: Record<Provider, string> = { yookassa: 'ЮKassa', prodamus: 'Prodamus' }

const CHOICES: { value: Provider | 'none'; title: string; text: string }[] = [
  {
    value: 'yookassa',
    title: 'ЮKassa',
    text: 'Для ИП и компаний, чеки уходят сами. Самозанятый отправляет чеки вручную. Есть тестовый магазин.',
  },
  {
    value: 'prodamus',
    title: 'Prodamus',
    text: 'Для самозанятых, ИП и компаний. Чеки уходят сами.',
  },
  { value: 'none', title: 'Пока без оплаты', text: 'Бот работает полностью. Подключить можно в любой день.' },
]

export function PaymentsCard() {
  const [params, setParams] = useSearchParams()
  const { data } = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<PaymentsSetup>('/integrations/payments'),
  })
  // Ссылка из «Начала работы» и «Тарифов» сразу открывает вопрос
  const [step, setStep] = useState<'view' | 'choose' | Provider>(
    params.get('setup') === 'payments' ? 'choose' : 'view',
  )
  if (!data) return <Skeleton h={120} />

  const close = () => {
    setStep('view')
    if (params.has('setup')) setParams({}, { replace: true })
  }
  const badge = STATE_BADGE[data.state]

  return (
    <Card className="gap-4">
      <CardHead
        title="Приём платежей"
        badge={
          <>
            <Badge tone={badge.tone}>{badge.label}</Badge>
            {data.test ? <Badge tone="warn">Тестовый магазин</Badge> : null}
          </>
        }
      />
      {step === 'choose' ? (
        <Choice data={data} onPick={setStep} onClose={close} />
      ) : step === 'view' ? (
        <Overview data={data} onOpen={setStep} />
      ) : (
        <ProviderForm key={step} provider={step} data={data} onClose={close} />
      )}
    </Card>
  )
}

function Overview({ data, onOpen }: { data: PaymentsSetup; onOpen: (step: 'choose' | Provider) => void }) {
  const check = useAction(() => api.post('/integrations/payments/check'), { invalidate: TOUCHED })
  if (!data.provider) {
    return (
      <div className="flex flex-wrap items-center gap-3">
        <div className="t-caption min-w-[200px] flex-1">
          Нужен, только если вы продаёте через бота. Без него всё остальное работает.
        </div>
        <Button onClick={() => onOpen('choose')}>Подключить</Button>
      </div>
    )
  }
  const provider = data.provider
  return (
    <>
      {data.detail ? (
        <Notice tone={data.state === 'error' ? 'err' : 'warn'}>
          {data.detail}{' '}
          {data.problem?.link === '/documents' ? (
            <Link to="/documents" className="underline">
              Открыть «Документы»
            </Link>
          ) : null}
        </Notice>
      ) : null}
      {data.test ? (
        <Notice tone="warn">
          Деньги не списываются, а доступ по тестовой карте открывается. Перед продажами вставьте
          ключи настоящего магазина.
        </Notice>
      ) : null}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        <div className="min-w-[200px] flex-1">
          <div className="t-label">{data.title}</div>
          <div className="t-caption">
            {provider === 'yookassa'
              ? `Магазин ${data.saved.yookassa.shop_id}`
              : data.saved.prodamus.form_url.replace('https://', '')}
            {data.checked_at ? ` · проверено ${dateTime(data.checked_at)}` : ''}
          </div>
        </div>
        <Button disabled={check.busy} onClick={() => check.run()}>
          {check.busy ? 'Проверяем…' : 'Проверить'}
        </Button>
        <Button onClick={() => onOpen(provider)}>Настроить</Button>
        <Button onClick={() => onOpen('choose')}>Сменить систему</Button>
      </div>
      <details open={!data.notice_at}>
        <summary className="cursor-pointer t-label">
          {data.notice_at
            ? `Уведомления приходят, последнее ${dateTime(data.notice_at)}`
            : 'Уведомлений об оплате ещё не было'}
        </summary>
        <div className="mt-3">
          <NotifySteps provider={provider} url={data.notify_urls[provider]} />
        </div>
      </details>
    </>
  )
}

/** Куда вписать адрес уведомлений и как проверить покупку без денег. */
function NotifySteps({ provider, url }: { provider: Provider; url: string }) {
  if (provider === 'yookassa') {
    return (
      <Steps>
        <li>
          В кабинете ЮKassa откройте{' '}
          <Out href="https://yookassa.ru/my/http-notifications-settings">Интеграция → HTTP-уведомления</Out>{' '}
          и вставьте адрес:
          <div className="mt-2">
            <CopyLine value={url} />
          </div>
        </li>
        <li>
          Отметьте события <code>payment.succeeded</code>, <code>payment.canceled</code> и{' '}
          <code>refund.succeeded</code>. Без последнего бот не закроет доступ после возврата.
        </li>
        <li>
          Купите тариф в своём боте. В тестовом магазине подойдёт{' '}
          <Out href="https://yookassa.ru/developers/payment-acceptance/testing-and-going-live/testing">
            тестовая карта из справки ЮKassa
          </Out>
          , обычная не пройдёт.
        </li>
      </Steps>
    )
  }
  return (
    <Steps>
      <li>
        В кабинете Prodamus откройте «Настройки» и вставьте в поле «URL адреса для уведомлений»:
        <div className="mt-2">
          <CopyLine value={url} />
        </div>
      </li>
      <li>
        Купите самый недорогой тариф в своём боте. Когда доступ откроется, ключ проверен. Деньги
        верните в кабинете: «Список платежей» → номер заказа → «Полный возврат». Возврат там от
        100 ₽.
      </li>
      <li>
        Если вы самозанятый, подключите передачу чеков: в Prodamus «Настройки компании» →
        «Самозанятость» → «Отправить запрос», затем подтвердите его в «Моём налоге».
      </li>
    </Steps>
  )
}

function Choice({
  data,
  onPick,
  onClose,
}: {
  data: PaymentsSetup
  onPick: (provider: Provider) => void
  onClose: () => void
}) {
  const [value, setValue] = useState<Provider | 'none' | ''>(data.provider)
  const off = useAction(() => api.post('/integrations/payments/off'), {
    invalidate: TOUCHED,
    onDone: onClose,
  })
  const next = () => {
    if (value === 'none') {
      if (!data.provider) onClose()
      else if (
        confirm(
          'Отключить приём платежей? Купить тариф станет нельзя. Оплата по уже выставленным счетам ещё засчитается.',
        )
      )
        off.run()
    } else if (value) onPick(value)
  }
  return (
    <>
      <div className="t-label">Как будем принимать оплату?</div>
      <div role="radiogroup" className="flex flex-col gap-2">
        {CHOICES.map((item) => (
          <Option
            key={item.value}
            name="provider"
            on={value === item.value}
            title={item.title}
            text={item.text}
            onPick={() => setValue(item.value)}
          />
        ))}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button variant="primary" disabled={!value || off.busy} onClick={next}>
          Продолжить
        </Button>
        <Button onClick={onClose}>Отмена</Button>
      </div>
    </>
  )
}

const RECEIPTS = [
  {
    value: 'provider',
    title: 'Я ИП или компания, чеки отправляет ЮKassa',
    text: 'Чеки уходят сами. Страница оплаты спросит у покупателя почту для чека.',
  },
  {
    value: 'seller',
    title: 'Я ИП или компания, у меня своя касса',
    text: 'Чеки пробивает ваша касса. Бот про них не спрашивает и не напоминает.',
  },
  {
    value: 'manual',
    title: 'Я самозанятый',
    text: 'ЮKassa за самозанятых чеки не отправляет. Вы пробиваете чек в «Моём налоге» и вставляете ссылку в «Заказах», бот отправит её покупателю.',
  },
]

// Коды из справочника ЮKassa
const VAT = [
  { value: '1', label: 'Без НДС' },
  { value: '2', label: 'НДС 0%' },
  { value: '7', label: 'НДС 5%' },
  { value: '8', label: 'НДС 7%' },
  { value: '3', label: 'НДС 10%' },
  { value: '11', label: 'НДС 22%' },
]

function ProviderForm({
  provider,
  data,
  onClose,
}: {
  provider: Provider
  data: PaymentsSetup
  onClose: () => void
}) {
  const yoo = data.saved.yookassa
  const pro = data.saved.prodamus
  const [account, setAccount] = useState(provider === 'yookassa' ? yoo.shop_id : pro.form_url)
  const [secret, setSecret] = useState('')
  const [receipts, setReceipts] = useState(yoo.receipts)
  const [vat, setVat] = useState(String(yoo.vat_code))
  const [warnings, setWarnings] = useState<string[] | null>(null)

  const mask = data.saved[provider].secret_mask
  const same = account.trim() === (provider === 'yookassa' ? yoo.shop_id : pro.form_url)
  const ready =
    account.trim() !== '' &&
    (secret.trim() !== '' || (Boolean(mask) && same)) &&
    (provider === 'prodamus' || receipts !== '')

  const save = useAction(
    async (agreed: boolean) => {
      const answer = await api.post<{ message?: string; needs_confirm?: boolean; warnings?: string[] }>(
        '/integrations/payments',
        {
          provider,
          secret,
          confirm: agreed,
          ...(provider === 'yookassa'
            ? { shop_id: account, receipts, vat_code: Number(vat) }
            : { form_url: account }),
        },
      )
      if (answer.needs_confirm) {
        setWarnings(answer.warnings ?? [])
        return
      }
      onClose()
      return answer
    },
    { invalidate: TOUCHED },
  )

  return (
    <>
      <div className="t-label">{TITLES[provider]}</div>
      {provider === 'yookassa' ? (
        <Steps>
          <li>
            Откройте <Out href="https://yookassa.ru/my">кабинет ЮKassa</Out>. Для начала удобно
            создать там тестовый магазин.
          </li>
          <li>shopId находится в «Настройки → Магазин».</li>
          <li>
            Секретный ключ: «Интеграция → Ключи API → Выпустить ключ». ЮKassa показывает его один
            раз.
          </li>
        </Steps>
      ) : (
        <Steps>
          <li>Войдите в кабинет на своей платёжной странице, её адрес прислал Prodamus.</li>
          <li>В нижнем меню откройте «Настройки» и скопируйте секретный ключ.</li>
        </Steps>
      )}
      <form
        className="flex flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault()
          if (ready) save.run(false)
        }}
      >
        <Field label={provider === 'yookassa' ? 'shopId' : 'Адрес платёжной страницы'}>
          <Input
            value={account}
            onChange={setAccount}
            placeholder={provider === 'yookassa' ? '123456' : 'https://anna.payform.ru'}
          />
        </Field>
        <Field
          label="Секретный ключ"
          hint={
            mask && same
              ? `Сохранён ${mask}. Оставьте поле пустым, если ключ не менялся.`
              : 'Никому его не отправляйте, даже помощнику в чате.'
          }
        >
          <Input value={secret} onChange={setSecret} className="secret" />
        </Field>
        {provider === 'yookassa' ? (
          <div className="flex flex-col gap-2" role="radiogroup" aria-label="Кто формирует чеки">
            <SectionLabel>Кто формирует чеки</SectionLabel>
            {RECEIPTS.map((item) => (
              <Option
                key={item.value}
                name="receipts"
                on={receipts === item.value}
                title={item.title}
                text={item.text}
                onPick={() => setReceipts(item.value)}
              />
            ))}
            {receipts === 'provider' ? (
              <div className="mt-2 flex flex-col gap-1.5">
                <SectionLabel>Ставка НДС в чеке</SectionLabel>
                <Select value={vat} options={VAT} onChange={setVat} />
              </div>
            ) : null}
            <div className="t-caption">
              Не знаете, что выбрать? Спросите бухгалтера или поддержку ЮKassa: ответ должен
              совпадать с настройкой чеков в её кабинете.
            </div>
          </div>
        ) : null}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary" disabled={!ready || save.busy}>
            {save.busy ? 'Проверяем…' : 'Проверить и сохранить'}
          </Button>
          <Button onClick={onClose}>Отмена</Button>
        </div>
      </form>

      {warnings ? (
        <Modal
          title="Сохранить настройки?"
          onClose={() => setWarnings(null)}
          footer={
            <div className="flex flex-wrap justify-end gap-2">
              <Button onClick={() => setWarnings(null)}>Вернуться</Button>
              <Button variant="primary" disabled={save.busy} onClick={() => save.run(true)}>
                Всё равно сохранить
              </Button>
            </div>
          }
        >
          <div className="flex flex-col gap-3 t-body">
            {warnings.map((text) => (
              <p key={text}>{text}</p>
            ))}
          </div>
        </Modal>
      ) : null}
    </>
  )
}
