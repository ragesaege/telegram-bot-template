/**
 * Нейросеть: ключ fal.ai, лимиты и сценарии.
 *
 * Ключ проверяется бесплатно. Деньги тратит только проба сценария, и
 * только после согласия с ценой. Для подписчиков каждый сценарий
 * включается отдельно, а платят они токенами.
 */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'

import { CardHead, Out, STATE_BADGE, Steps } from '@/features/connections/parts'
import { ScenarioRow, usd, type ScenarioData, WORKING } from '@/features/connections/Scenarios'
import { api } from '@/shared/api/client'
import { dateTime, num } from '@/shared/lib/format'
import { ONBOARDING, type ModuleState } from '@/shared/lib/onboarding'
import { useAction } from '@/shared/lib/useAction'
import { Badge, Button, Card, Field, Input, Notice, Skeleton, Toggle } from '@/shared/ui/primitives'

interface Spending {
  count: number
  cost: number
}

interface AiSetup {
  state: ModuleState
  detail: string
  connected: boolean
  key_mask: string
  proxy: string
  user_limit: number
  total_limit: number
  checked_at: string | null
  today: Spending
  month: Spending
  scenarios: ScenarioData[]
  broken: { file: string; error: string }[]
  nothing_to_buy: boolean
}

const KEY = ['integrations', 'ai']
const TOUCHED = [KEY, ONBOARDING]
export function AiCard() {
  const [params, setParams] = useSearchParams()
  const [editing, setEditing] = useState(params.get('setup') === 'ai')
  const { data } = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<AiSetup>('/integrations/ai'),
    // Проба идёт в боте, а её итог ждём на открытой странице
    refetchInterval: (query) =>
      query.state.data?.scenarios.some((item) => WORKING.includes(item.test?.status ?? ''))
        ? 2000
        : false,
  })
  if (!data) return <Skeleton h={120} />

  const close = () => {
    setEditing(false)
    if (params.has('setup')) setParams({}, { replace: true })
  }
  const badge = STATE_BADGE[data.state]
  return (
    <Card className="gap-4">
      <CardHead title="Нейросеть" badge={<Badge tone={badge.tone}>{badge.label}</Badge>} />
      {editing ? (
        <SetupForm data={data} onClose={close} />
      ) : data.connected ? (
        <Overview data={data} onEdit={() => setEditing(true)} />
      ) : (
        <>
          {data.detail ? <Notice>{data.detail}</Notice> : null}
          <div className="flex flex-wrap items-center gap-3">
            <div className="t-caption min-w-[200px] flex-1">
              Готовые сценарии: оживление фото, нейрофотосессия, дизайн комнаты и нутрициолог.
              Подписчики платят токенами, а вы платите fal.ai за каждую работу.
            </div>
            <Button onClick={() => setEditing(true)}>Подключить</Button>
          </div>
        </>
      )}
    </Card>
  )
}

function Overview({ data, onEdit }: { data: AiSetup; onEdit: () => void }) {
  const check = useAction(() => api.post('/integrations/ai/check'), { invalidate: TOUCHED })

  return (
    <>
      {data.detail ? (
        <Notice tone={data.state === 'error' ? 'err' : 'warn'}>{data.detail}</Notice>
      ) : null}
      {data.nothing_to_buy ? (
        <Notice tone="warn">
          Сценарии стоят токенов, а купить их негде. Создайте тариф с полем «Токены на баланс» в
          разделе{' '}
          <Link to="/products" className="underline">
            «Тарифы»
          </Link>
          .
        </Notice>
      ) : null}
      {data.broken.map((item) => (
        <Notice key={item.file} tone="err">
          Свой сценарий {item.file} не загрузился. {item.error}
        </Notice>
      ))}

      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        <div className="min-w-[200px] flex-1">
          <div className="t-label">Ключ {data.key_mask}</div>
          <div className="t-caption">
            {data.proxy ? `через прокси ${data.proxy} · ` : ''}
            {data.checked_at ? `проверено ${dateTime(data.checked_at)}` : ''}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button disabled={check.busy} onClick={() => check.run()}>
            {check.busy ? 'Проверяем…' : 'Проверить'}
          </Button>
          <Button onClick={onEdit}>Настроить</Button>
        </div>
      </div>

      <div className="border-line divide-line-soft rounded-card divide-y border">
        {data.scenarios.map((item) => (
          <ScenarioRow key={item.key} item={item} touched={TOUCHED} />
        ))}
      </div>

      <div className="t-caption">
        Сегодня {num(data.today.count)} из {num(data.total_limit)}, примерно {usd(data.today.cost)}.
        За месяц {num(data.month.count)}, примерно {usd(data.month.cost)}. Точные суммы в кабинете
        fal.ai.
      </div>
    </>
  )
}

function SetupForm({ data, onClose }: { data: AiSetup; onClose: () => void }) {
  const [key, setKey] = useState('')
  const [person, setPerson] = useState(String(data.user_limit))
  const [total, setTotal] = useState(String(data.total_limit))
  const [proxy, setProxy] = useState('')
  const [noProxy, setNoProxy] = useState(false)

  const save = useAction(
    () =>
      api.post('/integrations/ai', {
        key,
        user_limit: Number(person),
        total_limit: Number(total),
        // Сохранённый прокси панель не видит целиком: пустое поле его не меняет
        proxy: noProxy ? '' : proxy.trim() || null,
      }),
    { invalidate: TOUCHED, onDone: onClose },
  )
  const off = useAction(() => api.post('/integrations/ai/off'), {
    invalidate: TOUCHED,
    onDone: onClose,
  })
  const whole = (value: string) => /^[1-9]\d{0,4}$/.test(value.trim())
  const ready = (key.trim() !== '' || data.connected) && whole(person) && whole(total)
  const dearest = Math.max(0, ...data.scenarios.map((item) => item.price_usd))

  return (
    <form
      className="flex flex-col gap-5"
      onSubmit={(event) => {
        event.preventDefault()
        if (ready) save.run()
      }}
    >
      {data.connected ? null : (
        <Steps>
          <li>
            Зарегистрируйтесь на <Out href="https://fal.ai">fal.ai</Out> и пополните баланс в разделе
            Billing. Нужна карта, которая платит за рубежом.
          </li>
          <li>
            Создайте ключ на странице{' '}
            <Out href="https://fal.ai/dashboard/keys">fal.ai/dashboard/keys</Out>, права API, и
            вставьте его сюда.
          </li>
        </Steps>
      )}
      <Field
        label="Ключ fal.ai"
        hint={
          data.key_mask
            ? `Сохранён ${data.key_mask}. Оставьте поле пустым, если ключ не менялся.`
            : 'Проверка ключа бесплатная. Никому его не отправляйте, даже помощнику в чате.'
        }
      >
        <Input value={key} onChange={setKey} className="secret" />
      </Field>

      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Просьб в сутки от одного человека">
          <Input value={person} onChange={setPerson} inputMode="numeric" />
        </Field>
        <Field label="Просьб в сутки всего">
          <Input value={total} onChange={setTotal} inputMode="numeric" />
        </Field>
      </div>
      {whole(total) ? (
        <div className="t-caption -mt-2">
          Это защита вашего счёта: больше {usd(Number(total) * dearest)} в сутки уйти не должно, даже
          если все выберут самый дорогой сценарий. Цена примерная.
        </div>
      ) : null}

      <details open={Boolean(data.proxy)}>
        <summary className="cursor-pointer t-label">Сервер в России? Нужен прокси</summary>
        <div className="mt-3 flex flex-col gap-3">
          <div className="t-caption">
            fal.ai не отвечает серверам из некоторых стран. Если проверка ключа об этом сказала,
            купите HTTP-прокси в другой стране и вставьте сюда строку, которую дал продавец.
          </div>
          <Field
            label="Прокси"
            hint={data.proxy ? `Сейчас ${data.proxy}. Пустое поле его не меняет.` : 'Например: логин:пароль@1.2.3.4:8000'}
          >
            <Input value={proxy} onChange={setProxy} className="secret" />
          </Field>
          {data.proxy ? (
            <Toggle on={noProxy} onChange={setNoProxy} label="Убрать прокси и работать напрямую" />
          ) : null}
        </div>
      </details>

      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="primary" disabled={!ready || save.busy}>
          {save.busy ? 'Проверяем…' : 'Проверить и сохранить'}
        </Button>
        <Button onClick={onClose}>Отмена</Button>
        {data.connected ? (
          <Button
            variant="danger"
            disabled={off.busy}
            onClick={() => {
              if (confirm('Отключить нейросеть? Ключ удалится с сервера, сценарии перестанут работать.'))
                off.run()
            }}
          >
            Отключить
          </Button>
        ) : null}
      </div>
    </form>
  )
}
