/** Один сценарий нейросети: попробовать, включить, назначить цену. */

import { useState } from 'react'
import { Link } from 'react-router-dom'

import { api } from '@/shared/api/client'
import { num } from '@/shared/lib/format'
import { useAction } from '@/shared/lib/useAction'
import { Modal } from '@/shared/ui/Modal'
import { Button, Field, FieldBox, Input, SectionLabel, Textarea, Toggle } from '@/shared/ui/primitives'

export interface ScenarioData {
  key: string
  title: string
  about: string
  result: 'image' | 'video' | 'text'
  price_usd: number
  options: string[]
  enabled: boolean
  tokens: number
  free: number
  prompt: string
  default_prompt: string
  has_button: boolean
  test: {
    status: 'queued' | 'sending' | 'running' | 'done' | 'failed'
    error: string
    at: string
  } | null
}

export const WORKING = ['queued', 'sending', 'running']

/** Иногда это доли цента: третий знак показываем, только когда он есть. */
export const usd = (value: number) => `$${value.toFixed(3).replace(/0$/, '')}`

export function tokensLabel(count: number) {
  const tail = count % 100
  const last = tail % 10
  const word =
    tail > 10 && tail < 20 ? 'токенов' : last === 1 ? 'токен' : last > 1 && last < 5 ? 'токена' : 'токенов'
  return `${num(count)} ${word}`
}

export function ScenarioRow({ item, touched }: { item: ScenarioData; touched: readonly string[][] }) {
  const [editing, setEditing] = useState(false)
  const [warning, setWarning] = useState<string[] | null>(null)
  const url = `/integrations/ai/scenarios/${item.key}`
  const invalidate = touched as string[][]

  const toggle = useAction((enabled: boolean) => api.post(url, { enabled }), { invalidate })
  const button = useAction(() => api.post(`${url}/button`), {
    invalidate: [...invalidate, ['funnel']],
  })
  const attempt = useAction(
    async (confirm: boolean) => {
      const answer = await api.post<{
        message?: string
        needs_confirm?: boolean
        warnings?: string[]
      }>(`${url}/try`, { confirm })
      setWarning(answer.needs_confirm ? (answer.warnings ?? []) : null)
      return answer.needs_confirm ? undefined : answer
    },
    { invalidate },
  )
  const working = WORKING.includes(item.test?.status ?? '')

  return (
    <section aria-label={item.title} className="flex flex-col gap-3 p-4">
      <div className="flex flex-wrap items-start gap-x-4 gap-y-3">
        <div className="min-w-[220px] flex-1">
          <div className="t-label">{item.title}</div>
          <div className="t-caption mt-0.5">{item.about}</div>
          <div className="t-caption mt-1">
            {item.tokens ? `${tokensLabel(item.tokens)} за раз` : 'бесплатно для подписчиков'}
            {item.tokens && item.free ? `, бесплатных попыток ${item.free}` : ''}
            {` · вам обходится примерно в\u00a0${usd(item.price_usd)}`}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button disabled={attempt.busy || working} onClick={() => attempt.run(false)}>
            {working ? 'Готовим…' : 'Попробовать'}
          </Button>
          <Button onClick={() => setEditing(true)}>Цена и задание</Button>
        </div>
      </div>
      {item.test?.status === 'failed' ? (
        <div className="text-err text-caption">Проба не получилась. {item.test.error}</div>
      ) : null}
      <Toggle
        on={item.enabled}
        busy={toggle.busy}
        onChange={(value) => toggle.run(value)}
        label={item.enabled ? 'Работает для подписчиков' : 'Выключен'}
      />
      {item.enabled && !item.has_button ? (
        <div className="bg-surface-2 flex flex-wrap items-center gap-3 rounded-control px-3 py-2.5">
          <div className="t-caption min-w-[200px] flex-1">
            Под приветствием ещё нет кнопки. Мы добавим её в черновик, подписчики увидят после
            публикации в{' '}
            <Link to="/funnel" className="text-accent">
              «Сообщениях бота»
            </Link>
            .
          </div>
          <Button disabled={button.busy} onClick={() => button.run()}>
            Добавить кнопку
          </Button>
        </div>
      ) : null}

      {editing ? (
        <ScenarioDialog
          item={item}
          url={url}
          invalidate={invalidate}
          onClose={() => setEditing(false)}
        />
      ) : null}
      {warning ? (
        <Modal
          title={`Попробовать «${item.title}»?`}
          onClose={() => setWarning(null)}
          footer={
            <div className="flex flex-wrap justify-end gap-2">
              <Button onClick={() => setWarning(null)}>Отмена</Button>
              <Button variant="primary" disabled={attempt.busy} onClick={() => attempt.run(true)}>
                Прислать в бота
              </Button>
            </div>
          }
        >
          <div className="t-body">{warning.join(' ')}</div>
        </Modal>
      ) : null}
    </section>
  )
}

function ScenarioDialog({
  item,
  url,
  invalidate,
  onClose,
}: {
  item: ScenarioData
  url: string
  invalidate: string[][]
  onClose: () => void
}) {
  const [tokens, setTokens] = useState(String(item.tokens))
  const [free, setFree] = useState(String(item.free))
  const [prompt, setPrompt] = useState(item.prompt)
  const save = useAction(
    () => api.post(url, { tokens: Number(tokens), free: Number(free), prompt }),
    { invalidate, onDone: onClose },
  )
  const ready = /^\d{1,4}$/.test(tokens) && /^\d{1,2}$/.test(free) && !save.busy

  return (
    <Modal
      title={item.title}
      onClose={onClose}
      footer={
        <div className="flex flex-wrap justify-end gap-2">
          <Button onClick={onClose}>Отмена</Button>
          <Button variant="primary" disabled={!ready} onClick={() => save.run()}>
            Сохранить
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Сколько токенов за раз" hint="0 — бесплатно для всех">
            <Input value={tokens} onChange={setTokens} inputMode="numeric" />
          </Field>
          <Field label="Бесплатных попыток" hint="Каждому человеку, один раз навсегда">
            <Input value={free} onChange={setFree} inputMode="numeric" />
          </Field>
        </div>
        <div className="t-caption">
          Одна работа обходится вам примерно в {usd(item.price_usd)}. Проверьте, что токены в ваших
          тарифах стоят дороже.
        </div>
        <div className="flex flex-col gap-1.5">
          <SectionLabel>Задание нейросети</SectionLabel>
          <FieldBox>
            <Textarea value={prompt} onChange={setPrompt} rows={8} />
          </FieldBox>
          <div className="t-caption">
            Подписчик его не видит.
            {item.options.length > 0
              ? ` К нему бот сам добавит выбранный вариант: ${item.options.join(', ')}.`
              : ''}{' '}
            Тексты для подписчиков правятся в «Сообщениях бота».
          </div>
          {prompt.trim() !== item.default_prompt.trim() ? (
            <Button className="self-start" onClick={() => setPrompt(item.default_prompt)}>
              Вернуть исходное
            </Button>
          ) : null}
        </div>
      </div>
    </Modal>
  )
}
