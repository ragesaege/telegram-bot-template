/**
 * Карточка человека: всё, чем отвечают на «у меня не работает».
 *
 * Сверху шапка: имя, этап и строка фактов — откуда пришёл, когда,
 * когда был последний раз, сколько заплатил. Под ней путь клиента
 * линией: видно, где он остановился, без чтения журнала.
 *
 * Ниже две колонки: слева журнал действий по дням, справа действия —
 * доступы и напоминания. Самое частое («открылся ли доступ» и «на каком
 * он этапе») видно без прокрутки.
 */

import { useQuery } from '@tanstack/react-query'
import {
  ArrowLeft,
  BellOff,
  Check,
  CircleDot,
  CreditCard,
  Eye,
  Gift,
  Link2,
  LogIn,
  RefreshCw,
  ShieldCheck,
  X,
  type LucideIcon,
} from 'lucide-react'
import { type CSSProperties, type ReactNode, useState } from 'react'
import { Link, useParams } from 'react-router-dom'

import { Undelivered, type UndeliveredItem } from '@/features/channels/Undelivered'
import { api } from '@/shared/api/client'
import { cn } from '@/shared/lib/cn'
import {
  PAYMENT_TONE,
  dateTime,
  num,
  parse,
  plural,
  projectNow,
  rub,
  shorten,
} from '@/shared/lib/format'
import { useAction } from '@/shared/lib/useAction'
import {
  Avatar,
  Badge,
  Button,
  Card,
  Field,
  Input,
  Notice,
  Skeleton,
  TBody,
  TCell,
  THead,
  TRow,
  Table,
  Toggle,
} from '@/shared/ui/primitives'
import { PageHeader } from '@/widgets/Layout'

interface CardData {
  undelivered?: UndeliveredItem[]
  channels: { title: string; joined: boolean; at: string | null; status: string }[]
  person: {
    id: number
    display_name: string
    username: string | null
    source_code: string | null
    email: string | null
    created_at: string | null
    /** Когда впервые посмотрел тариф с ценой */
    opened_at: string | null
    purchased_at: string | null
    last_active_at: string | null
    followups_enabled: boolean
    is_blocked: boolean
    blocked_at: string | null
  }
  payments: {
    id: number
    created_at: string | null
    granted_at: string | null
    tariff_title: string | null
    amount: number
    status: string
    status_label: string
    receipt_sent_at: string | null
    receipt_by: 'provider' | 'seller' | 'manual'
    provider_title: string
  }[]
  entitlements: {
    id: number
    feature: string
    feature_label: string
    granted_at: string | null
    revoked_at: string | null
    revoke_reason: string | null
    payment_id: number | null
    granted_by: number | null
  }[]
  features: { code: string; title: string; owned: boolean }[]
  tokens: {
    balance: number
    history: { id: number; at: string | null; delta: number; title: string; note: string | null }[]
  }
  timeline: { created_at: string | null; kind: string; kind_label: string; payload: string }[]
  chain: Chain
  /** Последнее открытое сообщение воронки */
  last_message: { title: string; at: string | null } | null
}

// Иконка на каждое событие журнала: по ней глаз находит оплату
// в длинном списке быстрее, чем по тексту.
const EVENT_ICON: Record<string, LucideIcon> = {
  start: LogIn,
  consent_given: ShieldCheck,
  tariffs_shown: Eye,
  payment_created: CreditCard,
  payment_succeeded: Check,
  payment_canceled: X,
  payment_refunded: RefreshCw,
  access_granted: Gift,
  access_revoked: X,
  channel_invited: Link2,
  join_approved: Check,
  join_declined: X,
  channel_removed: X,
  broadcast_click: Eye,
  followup_sent: RefreshCw,
  unsubscribed: BellOff,
  blocked: X,
}

const EVENT_TONE: Record<string, string> = {
  payment_succeeded: 'bg-ok-bg text-ok',
  access_granted: 'bg-ok-bg text-ok',
  payment_canceled: 'bg-warn-bg text-warn',
  payment_refunded: 'bg-warn-bg text-warn',
  channel_removed: 'bg-warn-bg text-warn',
  access_revoked: 'bg-warn-bg text-warn',
  blocked: 'bg-err-bg text-err',
  join_declined: 'bg-err-bg text-err',
  payment_created: 'bg-accent-soft text-accent',
}

type StepState = 'sent' | 'retry' | 'failed' | 'next' | 'waiting' | 'missed'

interface Chain {
  /** Почему сейчас ничего не уйдёт. Пусто — всё в порядке */
  problem: string
  lanes: {
    title: string
    steps: { id: number; title: string; state: StepState; at: string | null; error: string | null }[]
  }[]
}

export function UserCardPage() {
  const { id } = useParams()

  const key = ['user', id ?? '']
  const { data, isLoading } = useQuery({
    queryKey: key,
    queryFn: () => api.get<CardData>(`/users/${id}`),
  })

  const grant = useAction(
    (feature: string) => api.post(`/users/${id}/grant`, { feature }),
    { invalidate: [key, ['users']] },
  )
  const revoke = useAction(
    (args: { feature: string; reason: string }) => api.post(`/users/${id}/revoke`, args),
    { invalidate: [key, ['users']] },
  )
  const followups = useAction(
    (enabled: boolean) => api.post(`/users/${id}/followups`, { enabled }),
    { invalidate: [key] },
  )

  const retry = useAction((step: number) => api.post(`/users/${id}/followups/${step}/retry`), {
    invalidate: [key],
  })

  if (isLoading || !data) {
    return (
      <>
        <PageHeader title="Карточка" />
        <Skeleton h={280} />
      </>
    )
  }

  const { person } = data
  const name = person.display_name || `id ${person.id}`
  // Сумм здесь нет намеренно: по деньгам источник правды — кабинет
  // платёжной системы. Видно только, сколько покупок человек сделал.
  const bought = data.payments.filter((item) => item.status === 'succeeded').length

  return (
    <div className="flex flex-col gap-4">
      <Link
        to="/users"
        className="t-caption hover:text-ink inline-flex w-fit items-center gap-1.5"
      >
        <ArrowLeft size={14} /> Все люди
      </Link>

      {/* Шапка: кто и на каком он этапе. Кружок с буквой вместо пустого
          места слева — по нему карточка узнаётся с первого взгляда. */}
      <Card padded={false}>
        <div className="flex flex-wrap items-start gap-4 p-5 max-md:p-4">
          <Avatar name={name} big />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="t-page">{name}</h1>
              <Badge tone={person.purchased_at ? 'ok' : data.payments.length || person.opened_at ? 'accent' : 'neutral'}>
                {person.purchased_at
                  ? 'Купил'
                  : data.payments.length
                    ? 'Начал оплату'
                    : person.opened_at
                      ? 'Открыл тариф'
                      : 'Запустил бота'}
              </Badge>
              {person.is_blocked && <Badge tone="err">Заблокировал бота</Badge>}
              {!person.followups_enabled && <Badge>Без напоминаний</Badge>}
            </div>
            <div className="t-caption mt-1 truncate">
              {person.username ? (
                <>
                  <a
                    href={`https://t.me/${person.username}`}
                    target="_blank"
                    rel="noreferrer"
                    className="hover:text-ink underline-offset-2 hover:underline"
                  >
                    @{person.username}
                  </a>
                  {' · '}
                </>
              ) : null}
              id {person.id}
              {person.email ? ` · ${person.email}` : ''}
            </div>
          </div>
        </div>

        <dl className="border-line-soft grid grid-cols-2 border-t min-[900px]:grid-cols-4">
          <Stat label="Откуда пришёл">
            {person.source_code ? (
              <span className="inline-flex items-center gap-1.5">
                <Link2 size={14} className="text-accent" /> {person.source_code}
              </span>
            ) : (
              'без метки'
            )}
          </Stat>
          <Stat label="Пришёл">{dateTime(person.created_at)}</Stat>
          <Stat label="Последняя активность">{dateTime(person.last_active_at)}</Stat>
          <Stat label="Покупок">{bought || '—'}</Stat>
        </dl>
      </Card>

      {person.is_blocked && (
        <Notice>
          Клиент заблокировал бота {dateTime(person.blocked_at)}. Сообщения и ссылки
          ему не доходят — отправка сработает, когда он разблокирует.
        </Notice>
      )}

      <Undelivered
        items={data.undelivered ?? []}
        invalidate={[['user', String(person.id)]]}
        showPerson={false}
      />

      <Journey
        person={person}
        payments={data.payments}
        channels={data.channels ?? []}
        lastMessage={data.last_message}
      />

      <div className="grid items-start gap-4 lg:grid-cols-3">
        {/* Журнал — главное в карточке: по нему отвечают на «у меня
            не пришло». Поэтому он занимает две трети и стоит слева. */}
        <Card className="lg:col-span-2">
          <h2 className="t-card">Что происходило</h2>
          <Timeline events={data.timeline} />
        </Card>

        <div className="flex flex-col gap-4">
          <Card>
            <h2 className="t-card">Доступы</h2>
            <div className="t-caption mt-1">
              Открыть руками — когда оплата прошла мимо бота: перевод на карту, подарок.
              Клиенту уйдёт сообщение с каналом или файлом.
            </div>
            <div className="mt-3 flex flex-col gap-2">
              {data.features.map((item) => (
                <div
                  key={item.code}
                  className="rounded-control border-line flex flex-wrap items-center justify-between gap-2 border px-3 py-2"
                >
                  <span className="flex min-w-[140px] flex-1 flex-col gap-1">
                    <span className="text-sm">{item.title}</span>
                    <span>
                      {item.owned ? (
                        <Badge tone="ok">открыт</Badge>
                      ) : (
                        <Badge tone="neutral">нет доступа</Badge>
                      )}
                    </span>
                  </span>
                  {item.owned ? (
                    <Button
                      variant="danger"
                      disabled={revoke.busy}
                      onClick={() => {
                        const reason = prompt(
                          `Почему закрываем «${item.title}»? Причина останется в истории.`,
                          'возврат денег',
                        )
                        if (reason && reason.trim().length >= 3)
                          revoke.run({ feature: item.code, reason: reason.trim() })
                      }}
                    >
                      Закрыть доступ
                    </Button>
                  ) : (
                    <Button disabled={grant.busy} onClick={() => grant.run(item.code)}>
                      Открыть доступ
                    </Button>
                  )}
                </div>
              ))}
            </div>
          </Card>

          <TokensCard userId={person.id} tokens={data.tokens} invalidate={key} />

          <Card>
            <h2 className="t-card">Напоминания</h2>
            <div className="t-caption mt-1">Отписка не влияет на доступ к купленному.</div>
            <div className="mt-3">
              <Toggle
                on={person.followups_enabled}
                busy={followups.busy}
                onChange={(value) => followups.run(value)}
                label={
                  person.followups_enabled
                    ? 'получает напоминания'
                    : 'напоминания отключены'
                }
              />
            </div>
            <ChainSteps chain={data.chain} busy={retry.busy} onRetry={retry.run} />
          </Card>

        </div>
      </div>

      <div>
        <h2 className="t-heading">Платежи</h2>
        <div className="mt-3">
          {data.payments.length === 0 ? (
            <div className="t-caption">Платежей не было.</div>
          ) : (
            <Table>
              <THead
                columns={[
                  '№',
                  'Создан',
                  { label: 'Тариф', primary: true },
                  { label: 'Сумма', right: true },
                  'Статус',
                  'Доступ открыт',
                  'Чек',
                ]}
              />
              <TBody>
                {data.payments.map((payment) => (
                  <TRow key={payment.id}>
                    <TCell muted nowrap>
                      {payment.id}
                    </TCell>
                    <TCell muted nowrap>
                      {dateTime(payment.created_at)}
                    </TCell>
                    <TCell>{shorten(payment.tariff_title, 42) || '—'}</TCell>
                    <TCell right nowrap>
                      {rub(payment.amount)}
                    </TCell>
                    <TCell nowrap>
                      <Badge tone={PAYMENT_TONE[payment.status] ?? 'neutral'}>
                        {payment.status_label}
                      </Badge>
                    </TCell>
                    <TCell muted nowrap>
                      {dateTime(payment.granted_at)}
                    </TCell>
                    <TCell muted nowrap>
                      {payment.status !== 'succeeded'
                        ? '—'
                        : payment.receipt_by === 'provider'
                          ? `формирует ${payment.provider_title}`
                          : payment.receipt_by === 'seller'
                          ? 'в вашей кассе'
                          : payment.receipt_sent_at
                            ? dateTime(payment.receipt_sent_at)
                          : 'не отправлен'}
                    </TCell>
                  </TRow>
                ))}
              </TBody>
            </Table>
          )}
        </div>
      </div>

      <div>
        <h2 className="t-heading">История доступов</h2>
        <div className="mt-3">
          {data.entitlements.length === 0 ? (
            <div className="t-caption">Доступов не открывалось.</div>
          ) : (
            <Table>
              <THead columns={[{ label: 'Доступ', primary: true }, 'Открыт', 'Как', 'Статус']} />
              <TBody>
                {data.entitlements.map((item) => (
                  <TRow key={item.id}>
                    <TCell>{item.feature_label}</TCell>
                    <TCell muted nowrap>
                      {dateTime(item.granted_at)}
                    </TCell>
                    <TCell muted nowrap>
                      {item.payment_id
                        ? `оплата №${item.payment_id}`
                        : item.granted_by
                          ? 'вручную из панели'
                          : '—'}
                    </TCell>
                    <TCell>
                      {item.revoked_at ? (
                        <span className="text-muted">
                          закрыт {dateTime(item.revoked_at)}
                          {item.revoke_reason ? ` · ${item.revoke_reason}` : ''}
                        </span>
                      ) : (
                        <Badge tone="ok">действует</Badge>
                      )}
                    </TCell>
                  </TRow>
                ))}
              </TBody>
            </Table>
          )}
        </div>
      </div>
    </div>
  )
}

/** Баланс токенов: остаток, начислить или списать, последние изменения. */
function TokensCard({
  userId,
  tokens,
  invalidate,
}: {
  userId: number
  tokens: CardData['tokens']
  invalidate: string[]
}) {
  const [count, setCount] = useState('')
  const [note, setNote] = useState('')
  const change = useAction(
    (sign: 1 | -1) => api.post(`/users/${userId}/tokens`, { delta: sign * Number(count), note }),
    {
      invalidate: [invalidate],
      onDone: () => {
        setCount('')
        setNote('')
      },
    },
  )
  const ready = Number(count) > 0 && !change.busy

  return (
    <Card>
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="t-card">Токены</h2>
        <span className="t-num">
          {num(tokens.balance)}
        </span>
      </div>
      <div className="mt-3 flex flex-col gap-3">
        <Field label="Сколько">
          <Input
            value={count}
            onChange={(value) => setCount(value.replace(/\D/g, '').slice(0, 6))}
            placeholder="10"
            inputMode="numeric"
          />
        </Field>
        <Field label="Заметка для себя">
          <Input value={note} onChange={setNote} placeholder="подарок" />
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" disabled={!ready} onClick={() => change.run(1)}>
            Начислить
          </Button>
          <Button disabled={!ready || tokens.balance === 0} onClick={() => change.run(-1)}>
            Списать
          </Button>
        </div>
      </div>
      {tokens.history.length > 0 ? (
        <ol className="border-line mt-4 flex max-h-72 flex-col gap-2.5 overflow-y-auto border-t pt-4">
          {tokens.history.map((item) => (
            <li key={item.id} className="flex items-start justify-between gap-3 text-sm">
              <span className="min-w-0">
                <span className="block break-words">
                  {item.title}
                  {item.note ? `: ${item.note}` : ''}
                </span>
                <span className="t-caption">{dateTime(item.at)}</span>
              </span>
              <span className={cn('tnum font-medium', item.delta > 0 ? 'text-ok' : 'text-ink')}>
                {item.delta > 0 ? '+' : '−'}
                {num(Math.abs(item.delta))}
              </span>
            </li>
          ))}
        </ol>
      ) : null}
    </Card>
  )
}

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="border-line-soft px-5 py-3.5 max-md:px-4 [&:not(:last-child)]:border-r max-[899px]:[&:nth-child(2)]:border-r-0 max-[899px]:[&:nth-child(-n+2)]:border-b">
      <dt className="t-caption">{label}</dt>
      <dd className="text-ink mt-1 truncate t-label">{children}</dd>
    </div>
  )
}

/** Путь клиента линией: этапы слева направо, как их проходит человек. */
function Journey({
  person,
  payments,
  channels,
  lastMessage,
}: {
  person: CardData['person']
  payments: CardData['payments']
  channels: CardData['channels']
  lastMessage: CardData['last_message']
}) {
  const attempts = payments.length
  const steps = [
    { label: 'Запустил бота', at: person.created_at, done: true, count: 0 },
    {
      label: 'Открыл тариф',
      at: person.opened_at,
      done: Boolean(person.opened_at),
      count: 0,
    },
    {
      label: 'Нажал «Оплатить»',
      at: payments[payments.length - 1]?.created_at ?? null,
      done: attempts > 0,
      count: attempts,
    },
    {
      label: 'Купил',
      at: person.purchased_at,
      done: Boolean(person.purchased_at),
      count: 0,
    },
    // Шаг на каждый канал из купленного: у одного тарифа их два, у другого три
    ...channels.map((channel) => ({
      label: `Вошёл: ${channel.title}`,
      at: channel.at,
      done: channel.joined,
      count: 0,
    })),
  ]
  const reached = steps.reduce((last, step, i) => (step.done ? i : last), -1)

  return (
    <Card>
      <h2 className="t-card">Путь клиента</h2>
      {lastMessage ? (
        <div className="t-caption mt-1">
          Последнее открытое сообщение: «{lastMessage.title}», {dateTime(lastMessage.at)}
        </div>
      ) : null}
      {/* На компьютере линия прокручивается, на телефоне идёт сверху вниз */}
      <div className="mt-5 overflow-x-auto max-md:overflow-visible">
        <ol
          className="flex min-w-[var(--journey)] max-md:min-w-0 max-md:flex-col"
          style={{ '--journey': `${Math.max(560, steps.length * 170)}px` } as CSSProperties}
        >
          {steps.map((step, i) => {
            const last = i === steps.length - 1
            const current = i === reached
            return (
              <li
                key={step.label}
                className="relative flex flex-1 flex-col items-center text-center max-md:flex-row max-md:items-start max-md:gap-3 max-md:pb-4 max-md:text-left max-md:last:pb-0"
              >
                {!last && (
                  <span
                    aria-hidden
                    className={cn(
                      'absolute top-[11px] left-1/2 h-0.5 w-full max-md:top-6 max-md:bottom-0 max-md:left-[11px] max-md:h-auto max-md:w-0.5',
                      i < reached ? 'bg-accent' : 'bg-line',
                    )}
                  />
                )}
                <span
                  aria-hidden
                  className={cn(
                    'relative z-10 flex size-6 items-center justify-center rounded-full border-2',
                    step.done
                      ? 'border-accent bg-accent text-white'
                      : 'border-line-strong bg-surface',
                    current && 'ring-accent-soft ring-4',
                  )}
                >
                  {step.done ? <Check size={13} strokeWidth={3} /> : null}
                </span>
                <div className="flex min-w-0 flex-col items-center max-md:items-start">
                  <span
                    className={cn(
                      'mt-2.5 px-1 text-caption max-md:mt-0.5 max-md:px-0 max-md:text-sm',
                      step.done ? 'text-ink font-medium' : 'text-muted',
                    )}
                  >
                    {step.label}
                  </span>
                  <span className="t-caption mt-1">
                    {step.done ? dateTime(step.at) : '—'}
                    {step.count > 1 ? ` · ${step.count} ${plural(step.count, 'раз', 'раза', 'раз')}` : ''}
                  </span>
                </div>
              </li>
            )
          })}
        </ol>
      </div>
    </Card>
  )
}

const STEP_STATE: Record<StepState, { label: string; tone: string }> = {
  sent: { label: 'Отправлено', tone: 'text-ok' },
  retry: { label: 'Не дошло, повтор', tone: 'text-warn' },
  failed: { label: 'Не дошло', tone: 'text-err' },
  next: { label: 'Следующее, не раньше', tone: 'text-accent' },
  waiting: { label: 'Дальше', tone: 'text-muted' },
  missed: { label: 'Не уйдёт: время давно прошло', tone: 'text-muted' },
}

/** Что из сообщений по времени человек получил и что придёт дальше. */
function ChainSteps({
  chain,
  busy,
  onRetry,
}: {
  chain: Chain
  busy: boolean
  onRetry: (step: number) => void
}) {
  if (chain.lanes.length === 0) {
    return <div className="t-caption mt-4">Сейчас ни одна цепочка к клиенту не подходит.</div>
  }
  return (
    <div className="mt-4 flex flex-col gap-4">
      {chain.problem ? <Notice tone="warn">{chain.problem} Новые сообщения не уйдут.</Notice> : null}
      {chain.lanes.map((lane) => (
        <div key={lane.title}>
          <div className="t-caption mb-2 font-medium">{lane.title}</div>
          <ol className="flex flex-col gap-2.5">
            {lane.steps.map((step) => {
              const { label, tone } = STEP_STATE[step.state]
              const timed = step.state !== 'missed' && step.state !== 'waiting' && step.at
              return (
                <li key={step.id} className="text-sm">
                  <div>{step.title}</div>
                  <div className={cn('text-xs', tone)}>
                    {label}
                    {timed ? ` ${dateTime(step.at)}` : ''}
                  </div>
                  {step.error ? <div className="t-caption">{step.error}</div> : null}
                  {step.state === 'failed' ? (
                    <Button className="mt-1.5" disabled={busy} onClick={() => onRetry(step.id)}>
                      <RefreshCw size={14} /> Повторить
                    </Button>
                  ) : null}
                </li>
              )
            })}
          </ol>
        </div>
      ))}
    </div>
  )
}

/** Журнал по дням: иконка события слева, время справа. */
function Timeline({ events }: { events: CardData['timeline'] }) {
  if (events.length === 0) return <p className="t-caption mt-3">Журнал пуст.</p>

  const days: { title: string; items: CardData['timeline'] }[] = []
  for (const event of events) {
    const title = event.created_at ? dayTitle(event.created_at) : 'Без даты'
    const group = days[days.length - 1]
    if (group && group.title === title) group.items.push(event)
    else days.push({ title, items: [event] })
  }

  return (
    <div className="mt-4 flex flex-col gap-5">
      {days.map((day) => (
        <div key={day.title}>
          <div className="t-caption mb-2 font-medium">{day.title}</div>
          <ol className="flex flex-col">
            {day.items.map((event, index) => {
              const Icon = EVENT_ICON[event.kind] ?? CircleDot
              return (
                <li key={index} className="flex items-center gap-3 py-1.5">
                  <span
                    className={cn(
                      'flex size-7 shrink-0 items-center justify-center rounded-full',
                      EVENT_TONE[event.kind] ?? 'bg-surface-2 text-muted',
                    )}
                  >
                    <Icon size={14} />
                  </span>
                  <span className="text-ink flex-1 text-sm">
                    {event.kind_label}
                    {event.payload ? (
                      <span className="t-caption"> · {event.payload}</span>
                    ) : null}
                  </span>
                  <span className="t-caption tabular-nums">{clock(event.created_at)}</span>
                </li>
              )
            })}
          </ol>
        </div>
      ))}
    </div>
  )
}

/** «Сегодня», «Вчера» или «25 сентября» — журнал читается по дням. */
function dayTitle(value: string): string {
  const day = parse(value)
  const today = projectNow(value)
  const yesterday = new Date(today)
  yesterday.setDate(today.getDate() - 1)
  const same = (a: Date, b: Date) => a.toDateString() === b.toDateString()
  if (same(day, today)) return 'Сегодня'
  if (same(day, yesterday)) return 'Вчера'
  return day.toLocaleDateString('ru-RU', {
    day: 'numeric',
    month: 'long',
    year: day.getFullYear() === today.getFullYear() ? undefined : 'numeric',
  })
}

const clock = (value: string | null) =>
  value
    ? parse(value).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' })
    : ''
