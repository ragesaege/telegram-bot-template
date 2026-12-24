/**
 * Начало работы: от пустой установки до бота, который отвечает людям.
 *
 * Открыт всегда один шаг — тот, что делать сейчас. Отмечать готовое руками
 * не нужно: сервер смотрит, что есть на самом деле. Поэтому страницу можно
 * закрыть на любом шаге и вернуться позже.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, CreditCard, ExternalLink, Image, Radio, type LucideIcon } from 'lucide-react'
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'

import { BlockEditor } from '@/features/funnel/editor'
import type { Block, FunnelData } from '@/features/funnel/model'
import { usePublish } from '@/features/funnel/publish'
import { api } from '@/shared/api/client'
import { cn } from '@/shared/lib/cn'
import {
  ONBOARDING,
  useOnboarding,
  type ModuleState,
  type Onboarding,
  type StepKey,
} from '@/shared/lib/onboarding'
import { useAction } from '@/shared/lib/useAction'
import {
  Badge,
  Button,
  Card,
  Chips,
  Field,
  Input,
  Notice,
  Skeleton,
  buttonClass,
} from '@/shared/ui/primitives'
import { PageHeader } from '@/widgets/Layout'

const TITLES: Record<StepKey, string> = {
  bot: 'Подключите бота',
  about: 'Назовите проект',
  greeting: 'Напишите приветствие',
  check: 'Проверьте бота на себе',
}

export function StartPage() {
  const navigate = useNavigate()
  const { data } = useOnboarding({ poll: true })
  // Открытый руками шаг. Пусто — открыт тот, что делать сейчас
  const [picked, setPicked] = useState<StepKey | null>(null)
  const later = useAction(() => api.post('/onboarding/later'), {
    invalidate: [ONBOARDING],
    onDone: () => navigate('/'),
  })

  if (!data) {
    return (
      <>
        <PageHeader title="Начало работы" />
        <Skeleton h={320} />
      </>
    )
  }

  const next = data.steps.find((step) => !step.done)?.key ?? null
  const open = picked ?? next
  const done = data.steps.filter((step) => step.done).length
  const forward = () => setPicked(null)

  const body: Record<StepKey, ReactNode> = {
    bot: <BotStep bot={data.bot} />,
    about: <AboutStep about={data.about} onDone={forward} />,
    greeting: <GreetingStep onDone={forward} />,
    check: <CheckStep data={data} />,
  }

  return (
    <div className="max-w-[1040px]">
      <PageHeader
        title="Начало работы"
        subtitle={
          data.finished
            ? 'Бот настроен и отвечает подписчикам.'
            : 'Четыре шага до работающего бота. Можно прерваться: всё сделанное сохранится.'
        }
        actions={
          data.finished || data.later ? undefined : (
            <Button disabled={later.busy} onClick={() => later.run()}>
              Настроить позже
            </Button>
          )
        }
      />

      <div className="mb-5">
        <div className="mb-1.5 t-label">
          Готово {done} из {data.steps.length}
        </div>
        <div
          role="progressbar"
          aria-label="Готово шагов"
          aria-valuemin={0}
          aria-valuemax={data.steps.length}
          aria-valuenow={done}
          className="bg-surface-3 h-1.5 overflow-hidden rounded-full"
        >
          <div
            className="bg-ok h-full rounded-full transition-[width] duration-500"
            style={{ width: `${(done / data.steps.length) * 100}%` }}
          />
        </div>
      </div>

      <div className="flex flex-col gap-3">
        {data.steps.map((step, index) => (
          <Card key={step.key} padded={false}>
            <button
              type="button"
              aria-expanded={open === step.key}
              onClick={() => setPicked(step.key)}
              className="flex w-full items-center gap-3 px-5 py-3.5 text-left max-md:px-4"
            >
              <span
                className={cn(
                  'flex size-7 shrink-0 items-center justify-center rounded-full text-caption font-semibold',
                  step.done
                    ? 'bg-ok-bg text-ok'
                    : step.key === next
                      ? 'bg-accent text-white'
                      : 'bg-surface-2 text-muted',
                )}
              >
                {step.done ? <Check size={16} strokeWidth={2.5} /> : index + 1}
              </span>
              <span className="min-w-0 flex-1 t-card">{TITLES[step.key]}</span>
              {step.done ? <Badge tone="ok">Готово</Badge> : null}
            </button>
            {open === step.key ? (
              <div className="flex flex-col gap-4 px-5 pb-5 max-md:px-4">{body[step.key]}</div>
            ) : null}
          </Card>
        ))}
      </div>

      <h2 className="t-heading mt-9">Дополнительно</h2>
      <div className="t-caption mt-1 mb-3">
        Бот работает и без этого. Подключайте, когда понадобится.
      </div>
      <Module
        icon={CreditCard}
        title="Приём платежей"
        text={
          data.payments.title
            ? `Подключено: ${data.payments.title}.`
            : 'Бот продаёт тарифы и сам открывает доступ после оплаты.'
        }
        state={data.payments.state}
        detail={data.payments.detail}
        to={data.payments.state === 'off' ? '/connections?setup=payments' : '/connections'}
      />
      <div className="h-3" />
      <Module
        icon={Image}
        title="Нейросеть"
        text="Оживление фото, фотосессия, дизайн комнаты и нутрициолог за токены."
        state={data.ai.state}
        detail={data.ai.detail}
        to={data.ai.state === 'off' ? '/connections?setup=ai' : '/connections'}
      />
      <div className="h-3" />
      <Module
        icon={Radio}
        title="Закрытый канал"
        text="Бот сам впускает в канал тех, кому вы открыли доступ, и никого лишнего."
        state={data.channel.state}
        detail={data.channel.detail}
        to="/channels"
      />
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Шаги
// ---------------------------------------------------------------------------

function BotStep({ bot }: { bot: Onboarding['bot'] }) {
  if (bot.problem) {
    return (
      <>
        <Notice>{bot.problem}</Notice>
        <div>
          <Link to="/connections" className={buttonClass('primary')}>
            Исправить подключение
          </Link>
        </div>
      </>
    )
  }
  if (!bot.connected) {
    return (
      <>
        <div className="t-body">
          Создайте бота в @BotFather и вставьте его токен. Порядок действий есть на странице
          подключения.
        </div>
        <div>
          <Link to="/connections" className={buttonClass('primary')}>
            Подключить бота
          </Link>
        </div>
      </>
    )
  }
  if (!bot.running) {
    return (
      <div className="t-body">
        @{bot.username} запускается, это занимает до минуты. Страница обновится сама.
        <div className="t-caption mt-1">
          Если прошло больше, попросите Codex: «проверь, почему не запускается бот».
        </div>
      </div>
    )
  }
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
      <span>@{bot.username} на связи.</span>
      <a
        href={bot.link}
        target="_blank"
        rel="noreferrer"
        className={buttonClass('link', 'text-sm')}
      >
        <ExternalLink size={15} strokeWidth={1.75} /> Открыть бота
      </a>
      <Link to="/connections" className={buttonClass('link', 'text-sm')}>
        Подключения
      </Link>
    </div>
  )
}

function AboutStep({ about, onDone }: { about: Onboarding['about']; onDone: () => void }) {
  const [name, setName] = useState(about.project_name)
  const [contact, setContact] = useState(about.support_contact)
  const save = useAction(
    () => api.post('/settings/save', { values: { project_name: name, support_contact: contact } }),
    {
      invalidate: [ONBOARDING, ['me'], ['settings'], ['overview'], ['warnings']],
      onDone,
    },
  )
  return (
    <form
      className="flex max-w-[520px] flex-col gap-4"
      onSubmit={(event) => {
        event.preventDefault()
        if (name.trim() && contact.trim()) save.run()
      }}
    >
      <Field label="Название проекта" hint="Видно вам в этой панели. Например: Школа рисования.">
        <Input value={name} onChange={setName} />
      </Field>
      <Field
        label="Контакт для вопросов"
        hint="Сюда подписчик напишет, если что-то не получилось. Ваш ник в Telegram есть в Настройках Telegram, строка «Имя пользователя». Подойдёт и почта."
      >
        <Input value={contact} onChange={setContact} placeholder="@anna_help" />
      </Field>
      <div className="t-caption">Бот покажет контакт в ответе на команду /help.</div>
      <div>
        <Button
          type="submit"
          variant="primary"
          disabled={!name.trim() || !contact.trim() || save.busy}
        >
          Сохранить
        </Button>
      </div>
    </form>
  )
}

function GreetingStep({ onDone }: { onDone: () => void }) {
  const client = useQueryClient()
  const { data } = useQuery({
    queryKey: ['funnel'],
    queryFn: () => api.get<FunnelData>('/funnel'),
  })
  // Редактор сохраняет сам, и копия в памяти устаревает: в следующий раз
  // читаем заново
  useEffect(() => () => client.removeQueries({ queryKey: ['funnel'] }), [client])

  const [tab, setTab] = useState('start')
  const [busy, setBusy] = useState<Record<string, boolean>>({})
  const publish = usePublish(onDone)
  const test = useAction((key: string) => api.post(`/funnel/blocks/${key}/test`))

  if (!data) return <Skeleton h={360} />

  const start = data.blocks.find((block) => block.key === 'start')
  if (!start) return null
  const linked = start.buttons
    .map((button) => data.blocks.find((block) => block.key === button.target && !block.system))
    .filter((block): block is Block => Boolean(block))
  const shown = [start, ...new Map(linked.map((block) => [block.key, block])).values()]
  const saving = Object.values(busy).some(Boolean)

  return (
    <>
      <div className="t-body">
        Это бот ответит на команду /start. Замените пример своим текстом. Пока вы не нажали
        «Опубликовать», подписчики видят прежнюю версию.
      </div>
      {shown.length > 1 ? (
        <Chips
          value={tab}
          onChange={setTab}
          items={shown.map((block) => ({
            value: block.key,
            label: block.key === 'start' ? 'Приветствие' : `По кнопке: ${block.title}`,
          }))}
        />
      ) : null}
      {/* Соседний редактор не убираем, а прячем: в нём может быть недописанное */}
      {shown.map((block) => (
        <div key={block.key} hidden={block.key !== tab}>
          <GreetingEditor block={block} data={data} onBusy={setBusy} />
        </div>
      ))}
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" disabled={saving || publish.busy} onClick={() => publish.run()}>
          Опубликовать
        </Button>
        <Button disabled={saving || test.busy} onClick={() => test.run(tab)}>
          Отправить себе
        </Button>
        <Link to="/funnel" className={buttonClass('link', 'px-2 text-sm')}>
          Все сообщения бота
        </Link>
      </div>
    </>
  )
}

function GreetingEditor({
  block,
  data,
  onBusy,
}: {
  block: Block
  data: FunnelData
  onBusy: (change: (all: Record<string, boolean>) => Record<string, boolean>) => void
}) {
  const report = useCallback(
    (state: { saving: boolean; error: string | null }) =>
      onBusy((all) => ({ ...all, [block.key]: state.saving || Boolean(state.error) })),
    [block.key, onBusy],
  )
  return (
    <BlockEditor
      compact
      block={block}
      blocks={data.blocks}
      tariffs={data.tariffs}
      onAskDelete={() => {}}
      onState={report}
    />
  )
}

function CheckStep({ data }: { data: Onboarding }) {
  const done = Object.fromEntries(data.steps.map((step) => [step.key, step.done])) as Record<
    StepKey,
    boolean
  >
  const lines = [
    { ok: done.bot, text: 'Бот на связи', fix: 'Вернитесь к шагу 1' },
    { ok: done.greeting, text: 'Приветствие опубликовано', fix: 'Вернитесь к шагу 3 и нажмите «Опубликовать»' },
    { ok: done.check, text: 'Вы получили приветствие', fix: 'Ждём ваш /start' },
  ]
  const ready = done.bot && done.greeting

  return (
    <>
      <div className="t-body">
        Пройдите путь подписчика: откройте бота, нажмите «Старт» или отправьте /start, затем
        нажмите кнопку под приветствием. Страница сама увидит, что сообщение дошло.
      </div>
      <ul className="flex flex-col gap-2">
        {lines.map((line) => (
          <li key={line.text} className="flex items-start gap-2.5 text-sm">
            <span
              className={cn(
                'mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full',
                line.ok ? 'bg-ok-bg text-ok' : 'bg-surface-2 text-muted',
              )}
            >
              {line.ok ? <Check size={13} strokeWidth={2.5} /> : null}
            </span>
            <span>
              {line.text}
              {line.ok ? null : <span className="t-caption block">{line.fix}</span>}
            </span>
          </li>
        ))}
      </ul>
      {ready ? (
        <div>
          <a href={data.bot.link} target="_blank" rel="noreferrer" className={buttonClass('primary')}>
            <ExternalLink size={16} strokeWidth={1.75} /> Открыть бота
          </a>
        </div>
      ) : null}
      {ready && !done.check ? (
        <details className="text-sm">
          <summary className="text-muted cursor-pointer">Бот не отвечает?</summary>
          <ul className="mt-2 flex list-disc flex-col gap-1.5 pl-5">
            <li>Откройте бота из того же Telegram, через который вошли в панель.</li>
            <li>Если вы его останавливали, нажмите «Перезапустить» внизу чата.</li>
            <li>Подождите 10 секунд после публикации и отправьте /start ещё раз.</li>
            <li>
              Не помогло: попросите Codex «проверь журнал бота, он не отвечает на /start».
            </li>
          </ul>
        </details>
      ) : null}
    </>
  )
}

// ---------------------------------------------------------------------------
//  Дополнительные модули
// ---------------------------------------------------------------------------

const STATES: Record<ModuleState, { label: string; tone: 'neutral' | 'warn' | 'ok' | 'err'; action: string }> = {
  off: { label: 'Не подключено', tone: 'neutral', action: 'Подключить' },
  setup: { label: 'Нужна настройка', tone: 'warn', action: 'Настроить' },
  ok: { label: 'Работает', tone: 'ok', action: 'Открыть' },
  error: { label: 'Ошибка', tone: 'err', action: 'Исправить' },
}

function Module({
  icon: Icon,
  title,
  text,
  state,
  detail,
  to,
}: {
  icon: LucideIcon
  title: string
  text: string
  state: ModuleState
  detail: string
  to: string
}) {
  const navigate = useNavigate()
  const { label, tone, action } = STATES[state]
  return (
    <Card className="gap-0">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        <Icon size={22} strokeWidth={1.5} className="text-muted shrink-0" />
        <div className="min-w-[200px] flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-semibold">{title}</span>
            <Badge tone={tone}>{label}</Badge>
          </div>
          <div className="t-caption mt-1">{detail || text}</div>
        </div>
        <Button onClick={() => navigate(to)}>{action}</Button>
      </div>
    </Card>
  )
}
