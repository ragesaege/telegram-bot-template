/** Рассылки по сегментам. */

import { useQuery } from '@tanstack/react-query'
import { Check, Clock, Plus, Send, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Navigate, useSearchParams } from 'react-router-dom'

import { BlockEditor } from '@/features/funnel/editor'
import type { Block, FunnelData } from '@/features/funnel/model'
import { api, ApiError } from '@/shared/api/client'
import { cn } from '@/shared/lib/cn'
import { dateTime, num, plain, plural, projectNow, shorten } from '@/shared/lib/format'
import { useCanEdit } from '@/shared/lib/me'
import { useAction } from '@/shared/lib/useAction'
import {
  Badge,
  Button,
  Card,
  Chips,
  Field,
  Input,
  Notice,
  Option,
  SearchField,
  SectionLabel,
  Select,
  Skeleton,
} from '@/shared/ui/primitives'
import { DateTimePicker, describe as describeMoment } from '@/shared/ui/DateTimePicker'
import { Modal } from '@/shared/ui/Modal'
import { PageHeader } from '@/widgets/Layout'

interface Broadcast {
  id: number
  created_at: string | null
  finished_at: string | null
  status: string
  status_label: string
  text: string
  planned: number
  result: string | null
  progress: string
  stats: {
    sent: number
    total: number
    failed: number
    clicked: number
    bought: number
    blocked: number
  } | null
  error: string | null
  revocable: number
  created_by: string | null
  name: string
  segment_title: string
  run_after: string | null
}

interface BroadcastsData {
  segments: { key: string; title: string; hint: string; count: number }[]
  owners: { id: number; title: string }[]
  // Надпись кнопки, как в боте: «Посмотреть тарифы»
  buy_label: string | null
  running: boolean
  /** Время сервера: выбор даты идёт по часам бота, а не компьютера */
  now: string
  max_text: number
  history: Broadcast[]
}

const KEY = ['broadcasts']

const TONE: Record<string, 'ok' | 'warn' | 'err' | 'neutral'> = {
  done: 'ok',
  running: 'warn',
  queued: 'warn',
  failed: 'err',
  cancelled: 'neutral',
}

export function BroadcastsPage() {
  // Вкладка живёт в адресе: ссылку на напоминания нужно уметь переслать,
  // а «назад» должно возвращать на ту же вкладку, а не на первую.
  const [params, setParams] = useSearchParams()
  const creating = params.get('new') === '1'
  const setParam = (key: string, value: string | null) => {
    const copy = new URLSearchParams(params)
    if (value === null) copy.delete(key)
    else copy.set(key, value)
    setParams(copy, { replace: key === 'tab' })
  }

  const { data, isLoading } = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<BroadcastsData>('/broadcasts'),
    refetchInterval: (query) => (query.state.data?.running ? 5000 : false),
  })

  // Напоминания переехали в «Сообщения бота»: старые ссылки ведём туда
  if (params.get('tab') === 'followups') return <Navigate to="/funnel?sheet=reminders" replace />

  if (isLoading || !data) {
    return (
      <>
        <PageHeader title="Рассылки" />
        <Skeleton h={280} />
      </>
    )
  }

  if (creating) {
    return <Wizard data={data} onClose={() => setParam('new', null)} />
  }

  return (
    <>
      <PageHeader title="Рассылки" subtitle="Одно сообщение всем, кто попадает в выбранный сегмент." />
      <BroadcastList data={data} onCreate={() => setParam('new', '1')} />
    </>
  )
}

// ---------------------------------------------------------------------------
//  Список
// ---------------------------------------------------------------------------

const FILTERS = [
  { value: 'all', label: 'Все' },
  { value: 'scheduled', label: 'Запланированные' },
  { value: 'running', label: 'Отправляются' },
  { value: 'done', label: 'Отправленные' },
  { value: 'other', label: 'Отменённые и с ошибкой' },
] as const

function stateOf(item: Broadcast): (typeof FILTERS)[number]['value'] {
  if (item.status === 'queued') return item.run_after ? 'scheduled' : 'running'
  if (item.status === 'running') return 'running'
  if (item.status === 'done') return 'done'
  return 'other'
}

function titleOf(item: Broadcast) {
  if (item.name) return item.name
  const first = plain(item.text).split('\n').find((line) => line.trim())
  return shorten(first ?? 'Без названия', 70)
}

function BroadcastList({ data, onCreate }: { data: BroadcastsData; onCreate: () => void }) {
  const canEdit = useCanEdit()
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<(typeof FILTERS)[number]['value']>('all')
  const [open, setOpen] = useState<number | null>(null)

  const counts = Object.fromEntries(
    FILTERS.map((f) => [
      f.value,
      f.value === 'all' ? data.history.length : data.history.filter((i) => stateOf(i) === f.value).length,
    ]),
  )
  const needle = query.trim().toLowerCase()
  const shown = data.history.filter(
    (item) =>
      (filter === 'all' || stateOf(item) === filter) &&
      (!needle ||
        item.name.toLowerCase().includes(needle) ||
        item.text.toLowerCase().includes(needle) ||
        String(item.id).includes(needle)),
  )

  return (
    <>
      <div className="mb-3 flex flex-wrap gap-2">
        <SearchField
          value={query}
          onChange={setQuery}
          placeholder="Поиск рассылки…"
          className="min-w-[240px] flex-1"
        />
        <Button variant="primary" disabled={!canEdit} onClick={onCreate}>
          <Plus size={16} strokeWidth={2} /> Создать рассылку
        </Button>
      </div>

      <Chips
        items={FILTERS.map((f) => ({ ...f, count: counts[f.value] }))}
        value={filter}
        onChange={(value) => setFilter(value as typeof filter)}
      />

      <div className="border-line border-t">
        {shown.length === 0 ? (
          <div className="t-caption py-14 text-center">
            {data.history.length === 0 ? 'Рассылок ещё не было.' : 'Ничего не нашлось.'}
          </div>
        ) : (
          shown.map((item) => (
            <div key={item.id} className="border-line-soft border-b">
              <button
                type="button"
                onClick={() => setOpen(open === item.id ? null : item.id)}
                className="hover:bg-surface-2 flex w-full items-center gap-3 px-2 py-2.5 text-left"
              >
                <StateIcon state={stateOf(item)} />
                <div className="min-w-0 flex-1">
                  <div className="truncate t-label">{titleOf(item)}</div>
                  <div className="t-caption truncate">
                    № {item.id}
                    {item.created_by ? ` · ${item.created_by}` : ''} ·{' '}
                    {item.run_after && item.status === 'queued'
                      ? `на ${dateTime(item.run_after)}`
                      : dateTime(item.created_at)}{' '}
                    · {item.segment_title} · {num(item.stats?.total || item.planned)} получ.
                  </div>
                </div>
                <span className={cn('shrink-0 text-caption font-medium', STATE_TONE[stateOf(item)])}>
                  {STATE_LABEL[stateOf(item)](item)}
                </span>
              </button>
              {open === item.id ? (
                <div className="px-2 pb-4">
                  <HistoryCard item={item} />
                </div>
              ) : null}
            </div>
          ))
        )}
      </div>
    </>
  )
}

const STATE_TONE = {
  all: '',
  scheduled: 'text-accent',
  running: 'text-warn',
  done: 'text-ok',
  other: 'text-muted',
} as const

const STATE_LABEL: Record<string, (item: Broadcast) => string> = {
  scheduled: () => 'Запланирована',
  running: (item) => (item.status === 'queued' ? 'В очереди' : 'Отправляется'),
  done: () => 'Отправлена',
  other: (item) => item.status_label,
}

function StateIcon({ state }: { state: string }) {
  const Icon = state === 'done' ? Check : state === 'scheduled' ? Clock : state === 'running' ? Send : X
  return (
    <span
      className={cn(
        'flex size-8 shrink-0 items-center justify-center rounded-full',
        state === 'done' && 'bg-ok-bg text-ok',
        state === 'scheduled' && 'bg-accent-soft text-accent',
        state === 'running' && 'bg-warn-bg text-warn',
        state === 'other' && 'bg-surface-3 text-text-2',
      )}
    >
      <Icon size={15} strokeWidth={2} />
    </span>
  )
}

// ---------------------------------------------------------------------------
//  Мастер: получатели → сообщение → отправка
// ---------------------------------------------------------------------------

const STEPS = ['Получатели', 'Сообщение', 'Отправка'] as const

function Wizard({ data, onClose }: { data: BroadcastsData; onClose: () => void }) {
  const [step, setStep] = useState(0)
  // Сообщение рассылки — блок, как в «Сообщениях бота»: текст, кнопки, вложение
  const [draftKey, setDraftKey] = useState<string | null>(null)
  const [editorState, setEditorState] = useState({ text: '', saving: false, error: null as string | null })
  const [draftError, setDraftError] = useState('')
  // Один черновик на мастер: повторный запуск эффекта не плодит пустых
  const started = useRef(false)
  useEffect(() => {
    if (started.current) return
    started.current = true
    api
      .post<{ key: string }>('/broadcasts/draft')
      .then((made) => setDraftKey(made.key))
      .catch((error: unknown) =>
        setDraftError(error instanceof ApiError ? error.message : 'Нет связи с сервером.'),
      )
  }, [])
  const draft = useQuery({
    queryKey: ['funnel', 'draft', draftKey],
    queryFn: () => api.get<{ block: Block }>(`/broadcasts/draft/${draftKey}`),
    enabled: Boolean(draftKey),
    throwOnError: false,
  })
  const funnel = useQuery({
    queryKey: ['funnel'],
    queryFn: () => api.get<FunnelData>('/funnel'),
    throwOnError: false,
  })
  const [segment, setSegment] = useState(data.segments[0]?.key ?? 'all')
  const [name, setName] = useState('')
  const [when, setWhen] = useState<'now' | 'later'>('now')
  const [sendAt, setSendAt] = useState('')
  const [asking, setAsking] = useState(false)
  const [testTo, setTestTo] = useState(data.owners[0]?.id ?? 0)
  const [newTester, setNewTester] = useState('')
  const testTarget = data.owners.some((o) => o.id === testTo) ? testTo : (data.owners[0]?.id ?? 0)

  const addTester = useAction(() => api.post('/broadcasts/testers', { who: newTester }), {
    invalidate: [KEY],
    onDone: () => setNewTester(''),
  })
  const removeTester = useAction((id: number) => api.delete(`/broadcasts/testers/${id}`), {
    invalidate: [KEY],
  })
  const test = useAction(() => api.post('/broadcasts/test', { draft: draftKey, to: testTarget || null }))
  const send = useAction(
    () =>
      api.post('/broadcasts/send', {
        segment,
        draft: draftKey,
        name,
        send_at: when === 'later' ? sendAt : null,
      }),
    { invalidate: [KEY], onDone: onClose },
  )

  const trouble =
    draftError || (draft.error ?? funnel.error ? 'Не получилось открыть редактор.' : '')

  const chosen = data.segments.find((item) => item.key === segment)
  const recipients = chosen?.count ?? 0

  const ready = [
    recipients > 0,
    Boolean(editorState.text.trim()) && !editorState.saving && !editorState.error,
    when === 'now' ? !data.running : Boolean(sendAt),
  ]
  const canGo = (index: number) => ready.slice(0, index).every(Boolean)

  return (
    <>
      <div className="mb-5 flex items-center gap-3">
        <Button variant="link" onClick={onClose}>
          ← Рассылки
        </Button>
      </div>
      <PageHeader title="Новая рассылка" />

      <div className="border-line-soft mb-5 flex gap-6 overflow-x-auto border-b [scrollbar-width:none] max-md:gap-4">
        {STEPS.map((title, index) => {
          const done = index < step
          return (
            <button
              key={title}
              type="button"
              disabled={!canGo(index)}
              onClick={() => setStep(index)}
              className={cn(
                '-mb-px flex shrink-0 items-center gap-2 border-b-2 border-transparent pt-2 pb-2.5 t-label disabled:opacity-40',
                index === step ? 'border-accent text-accent' : done ? 'text-ok' : 'text-text-2',
              )}
            >
              {done ? (
                <Check size={15} strokeWidth={2.5} />
              ) : (
                <span className="flex size-5 items-center justify-center rounded-full border text-micro">
                  {index + 1}
                </span>
              )}
              {title}
            </button>
          )
        })}
      </div>

      <div className={step === 1 ? 'max-w-[1240px]' : 'max-w-[860px]'}>
        <Card className="gap-5">
          {step === 0 ? (
            <>
              <SectionLabel>Кому отправить</SectionLabel>
              <div className="grid gap-2 sm:grid-cols-2">
                {data.segments.map((item) => {
                  const active = item.key === segment
                  return (
                    <button
                      key={item.key}
                      type="button"
                      onClick={() => setSegment(item.key)}
                      className={cn(
                        'rounded-control flex flex-col gap-0.5 border px-3 py-2.5 text-left transition',
                        active
                          ? 'border-accent bg-accent-soft'
                          : 'border-line-strong bg-surface hover:bg-surface-2',
                      )}
                    >
                      <span className="flex items-center justify-between gap-2">
                        <span className="text-ink t-label">{item.title}</span>
                        <span className={cn('text-caption tabular-nums', active ? 'text-accent' : 'text-muted')}>
                          {num(item.count)}
                        </span>
                      </span>
                      <span className="t-caption line-clamp-2">{item.hint}</span>
                    </button>
                  )
                })}
              </div>
              {recipients === 0 ? (
                <div className="t-caption text-warn">В этом сегменте пока некому писать.</div>
              ) : null}
            </>
          ) : null}

          {/* Не убираем с экрана, а прячем: иначе редактор начинал бы с пустого
              текста каждый раз, когда вернулись на этот шаг */}
          <div hidden={step !== 1} className="flex flex-col gap-5">
            <Field label="Название рассылки" hint="Для списка рассылок, клиенты его не видят">
              <Input value={name} onChange={setName} placeholder="Например: Скидка ноября" />
            </Field>
            {draft.data && funnel.data ? (
              <BlockEditor
                key={draft.data.block.key}
                compact
                block={draft.data.block}
                blocks={funnel.data.blocks}
                tariffs={funnel.data.tariffs}
                onState={setEditorState}
              />
            ) : trouble ? (
              <Notice>{trouble} Обновите страницу и попробуйте ещё раз.</Notice>
            ) : (
              <Skeleton h={320} />
            )}
          </div>

          {step === 2 ? (
            <>
              {data.running && when === 'now' ? (
                <Notice tone="warn">
                  Одна рассылка уже идёт. Отправить сразу можно после её окончания, а
                  запланировать — уже сейчас.
                </Notice>
              ) : null}

              <div>
                <SectionLabel>Время отправки</SectionLabel>
                <div className="mt-2 grid gap-2 sm:grid-cols-2">
                  {(
                    [
                      ['now', 'Отправить немедленно', 'Сразу после запуска рассылки'],
                      ['later', 'Запланировать отправку', 'В указанные дату и время'],
                    ] as const
                  ).map(([value, title, hint]) => (
                    <Option
                      key={value}
                      name="when"
                      on={when === value}
                      title={title}
                      text={hint}
                      onPick={() => setWhen(value)}
                    />
                  ))}
                </div>
                {when === 'later' ? (
                  <div className="mt-3">
                    <DateTimePicker value={sendAt} onChange={setSendAt} now={projectNow(data.now)} />
                    <div className="t-caption mt-1.5">По времени бота, не дальше месяца</div>
                  </div>
                ) : null}
              </div>

              <div className="border-line border-t pt-4">
                <SectionLabel>Сначала проверьте на себе</SectionLabel>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  {data.owners.length > 0 && (
                    <div className="min-w-[220px]">
                      <Select
                        value={String(testTarget)}
                        onChange={(value) => setTestTo(Number(value))}
                        options={data.owners.map((owner) => ({ value: String(owner.id), label: owner.title }))}
                      />
                    </div>
                  )}
                  <Button disabled={!ready[1] || test.busy || !data.owners.length} onClick={() => test.run()}>
                    {test.busy ? 'Отправляю…' : 'Отправить тест'}
                  </Button>
                </div>
                <div className="t-caption mt-1.5">
                  {data.owners.length === 0
                    ? 'Добавьте себя в проверяющие — без этого проверить рассылку некому.'
                    : 'Придёт в Telegram с той же кнопкой. Нажмите её и убедитесь, что всё верно.'}
                </div>
                <details className="mt-3">
                  <summary className="text-accent cursor-pointer text-caption">Проверяющие</summary>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {data.owners.map((owner) => (
                      <span
                        key={owner.id}
                        className="border-line bg-surface-2 rounded-control inline-flex items-center gap-1.5 border py-1 pr-1 pl-2.5 text-caption"
                      >
                        {owner.title}
                        <button
                          title="Убрать из проверяющих"
                          aria-label="Убрать из проверяющих"
                          disabled={removeTester.busy}
                          onClick={() => removeTester.run(owner.id)}
                          className="text-muted hover:text-ink flex size-6 items-center justify-center rounded disabled:opacity-40"
                        >
                          <X size={14} strokeWidth={2} />
                        </button>
                      </span>
                    ))}
                  </div>
                  <div className="mt-2 flex flex-wrap items-end gap-2">
                    <div className="min-w-[220px] flex-1">
                      <Field>
                        <Input value={newTester} onChange={setNewTester} placeholder="Telegram ID или @username" />
                      </Field>
                    </div>
                    <Button disabled={!newTester.trim() || addTester.busy} onClick={() => addTester.run()}>
                      Добавить
                    </Button>
                  </div>
                  <div className="t-caption mt-1.5">
                    Проверяющий должен хотя бы раз нажать /start в боте, иначе Telegram не даст ему
                    написать.
                  </div>
                </details>
              </div>

              <div className="bg-surface-2 rounded-control px-4 py-3 text-sm">
                <div>
                  Получатели: <b>{chosen?.title}</b> · {num(recipients)}{' '}
                  {plural(recipients, 'клиент', 'клиента', 'клиентов')}
                </div>
                <div className="t-caption mt-0.5">
                  {when === 'later' && sendAt
                    ? `Отправка ${describeMoment(sendAt)}. Число получателей пересчитается в момент отправки.`
                    : 'Отправка сразу после запуска.'}
                </div>
              </div>
            </>
          ) : null}

          <div className="border-line flex flex-wrap gap-2 border-t pt-4">
            {step > 0 ? <Button onClick={() => setStep(step - 1)}>Назад</Button> : <Button onClick={onClose}>Отмена</Button>}
            <div className="flex-1" />
            {step < 2 ? (
              <Button variant="primary" disabled={!ready[step]} onClick={() => setStep(step + 1)}>
                Далее
              </Button>
            ) : (
              <Button variant="primary" disabled={!ready.every(Boolean) || send.busy} onClick={() => setAsking(true)}>
                <Send size={15} /> {when === 'later' ? 'Запланировать' : 'Запустить рассылку'}
              </Button>
            )}
          </div>
        </Card>
      </div>

      {asking ? (
        <Modal
          title={when === 'later' ? 'Запланировать рассылку?' : 'Запустить рассылку?'}
          onClose={() => setAsking(false)}
          footer={
            <>
              <Button onClick={() => setAsking(false)}>Отмена</Button>
              <Button variant="primary" disabled={send.busy} onClick={() => send.run()}>
                {when === 'later' ? 'Запланировать' : 'Отправить'}
              </Button>
            </>
          }
        >
          <div className="text-sm">
            Сообщение получат <b>{num(recipients)}</b>{' '}
            {plural(recipients, 'клиент', 'клиента', 'клиентов')} из сегмента «{chosen?.title}».
          </div>
          <div className="t-caption mt-2">
            {when === 'later'
              ? 'До отправки рассылку можно отменить в списке.'
              : 'После начала отправки её не остановить. В течение 48 часов сообщения можно отозвать.'}
          </div>
        </Modal>
      ) : null}
    </>
  )
}

/**
 * Что рассылка принесла: доставлено → нажали → купили → заблокировали.
 *
 * Цепочкой, а не строкой цифр. Строка «Доставлено 36 из 41, не дошло 3»
 * отвечала только на вопрос «ушло ли письмо», хотя спрашивают другое —
 * сработало ли оно. Провал виден сразу: доставлено сорок, нажали ноль.
 */
function Outcome({ stats }: { stats: NonNullable<Broadcast['stats']> }) {
  const steps = [
    { label: 'Доставлено', value: stats.sent, of: stats.total },
    { label: 'Нажали кнопку', value: stats.clicked, of: stats.sent },
    { label: 'Купили', value: stats.bought, of: stats.clicked },
  ]

  return (
    <div className="mt-3 flex flex-wrap items-stretch gap-x-6 gap-y-3">
      {steps.map((step, index) => (
        <div key={step.label} className="flex items-center gap-6">
          {index > 0 && <span className="text-faint" aria-hidden>→</span>}
          <div>
            <div className="text-ink text-xl leading-none font-semibold">
              {num(step.value)}
            </div>
            <div className="t-caption mt-1">
              {step.label}
              {step.of > 0 && step.value > 0
                ? ` · ${Math.round((step.value * 100) / step.of)}%`
                : ''}
            </div>
          </div>
        </div>
      ))}

      {(stats.blocked > 0 || stats.failed > 0) && (
        <div className="flex items-center gap-6">
          <span className="text-faint" aria-hidden>·</span>
          <div>
            <div className="text-warn text-xl leading-none font-semibold">
              {num(stats.blocked)}
            </div>
            <div className="t-caption mt-1">
              заблокировали
              {stats.failed > 0 ? ` · не дошло ${num(stats.failed)}` : ''}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

function HistoryCard({ item }: { item: Broadcast }) {
  const cancel = useAction(() => api.post(`/broadcasts/${item.id}/cancel`), {
    invalidate: [KEY],
  })
  const revoke = useAction(() => api.post(`/broadcasts/${item.id}/revoke`), {
    invalidate: [KEY],
  })
  const remove = useAction(() => api.delete(`/broadcasts/${item.id}`), { invalidate: [KEY] })

  return (
    <Card className="gap-3">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="t-body">{shorten(plain(item.text), 140)}</div>
          <div className="t-caption mt-1">
            {dateTime(item.created_at)} · {item.segment_title} ·{' '}
            {num(item.planned)} {plural(item.planned, 'получатель', 'получателя', 'получателей')}
            {item.created_by ? ` · поставил ${item.created_by}` : ''}
          </div>
          {/* Результат: сколько дошло, сколько заблокировали, сколько
              с ошибкой. Подписан, иначе цифры читаются как продолжение
              строки выше. */}
          {item.progress ? (
            <div className="t-caption mt-1">{item.progress}</div>
          ) : item.stats ? (
            <Outcome stats={item.stats} />
          ) : item.result ? (
            <div className="t-caption mt-1">Результат: {item.result}</div>
          ) : null}
          {item.error && <div className="text-err mt-1 text-caption">{item.error}</div>}
        </div>
        <Badge tone={TONE[item.status] ?? 'neutral'}>{item.status_label}</Badge>
      </div>

      <div className="flex flex-wrap gap-2">
        {item.status === 'queued' && (
          <Button disabled={cancel.busy} onClick={() => cancel.run()}>
            {item.run_after ? 'Отменить запланированную' : 'Отменить'}
          </Button>
        )}

        {/* Отзыв показывается только там, где реально есть что удалять.
            Telegram разрешает боту удалять свои сообщения 48 часов —
            что старше, останется в чатах. */}
        {item.revocable > 0 && (
          <Button
            disabled={revoke.busy}
            onClick={() => {
              if (confirm(`Удалить у получателей ${item.revocable} ${plural(item.revocable, 'сообщение', 'сообщения', 'сообщений')}?`))
                revoke.run()
            }}
          >
            Отозвать ({num(item.revocable)})
          </Button>
        )}

        {item.status !== 'running' && item.status !== 'queued' && (
          <Button
            variant="danger"
            disabled={remove.busy}
            onClick={() => {
              if (confirm('Убрать рассылку из истории? У получателей сообщения останутся.'))
                remove.run()
            }}
          >
            Убрать из истории
          </Button>
        )}
      </div>
    </Card>
  )
}
