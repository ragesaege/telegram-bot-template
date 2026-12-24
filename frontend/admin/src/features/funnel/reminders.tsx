/**
 * Напоминания на холсте.
 *
 * Напоминание — обычный блок: текст, файл, кнопки правятся тем же окном,
 * что и в воронке. Отличается только условием запуска.
 *
 * Запуски заданы ботом, владелец их только наполняет: все, кто запустил
 * бота, начал оплату, купил тариф с каналом и не вступил. Задержка считается
 * от события запуска, а не от предыдущего шага, поэтому на стрелке написано
 * «через 2 дня после запуска бота». Шаги выстроены по времени отправки.
 */

import { useQuery } from '@tanstack/react-query'
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import {
  ChevronLeft,
  ChevronRight,
  DoorOpen,
  Paperclip,
  Plus,
  RefreshCw,
  Send,
  Users,
  Wallet,
} from 'lucide-react'
import { createContext, memo, useContext, useMemo, useState } from 'react'

import { api } from '@/shared/api/client'
import { cn } from '@/shared/lib/cn'
import { plain, plural } from '@/shared/lib/format'
import { useAction } from '@/shared/lib/useAction'
import { Modal } from '@/shared/ui/Modal'
import { Button, Chips, FieldBox, Input, Notice, SectionLabel, Select, Skeleton, Toggle, buttonClass } from '@/shared/ui/primitives'

import { BlockEditor, editorKey, useUnsaved } from './editor'
import { draftLabel, PublishBar } from './publish'
import { fillExample, type Block, type BlockButton, type FunnelData } from './model'

export interface Step {
  id: number
  audience: string
  position: number
  delay_minutes: number
  is_active: boolean
  reached: number
  /** Не дошло, бот сам больше не пробует */
  failed: number
  /** Не дошло, бот попробует ещё раз */
  retrying: number
  error: string | null
  /** Скольким уйдёт в ближайшую минуту, если напоминания включены */
  due: number
  block: Block
}

export interface Lane {
  value: string
  label: string
  after: string
}

export interface RemindersData {
  steps: Step[]
  /** Общее с воронкой: публикуется всё вместе */
  changes: number
  audiences: Lane[]
  enabled: boolean
  quiet_from: number
  quiet_to: number
}

const KEY = ['followups']

const STEP_GAP = 540
const FIRST_STEP_X = 540
const LANE_SPACE = 90

function laneIcon(value: string) {
  if (value === 'all') return Users
  if (value === 'started') return DoorOpen
  if (value === 'abandoned_pay') return Wallet
  return Send
}

type Unit = 'minutes' | 'hours' | 'days'
const UNITS: { value: Unit; label: string; size: number }[] = [
  { value: 'minutes', label: 'минут', size: 1 },
  { value: 'hours', label: 'часов', size: 60 },
  { value: 'days', label: 'дней', size: 24 * 60 },
]
const sizeOf = (unit: Unit) => UNITS.find((item) => item.value === unit)!.size

/** Самая крупная единица, в которой время получается целым. */
function unitOf(minutes: number): Unit {
  if (minutes > 0 && minutes % (24 * 60) === 0) return 'days'
  return minutes > 0 && minutes % 60 === 0 ? 'hours' : 'minutes'
}

export function delayLabel(minutes: number): string {
  if (minutes === 0) return 'сразу'
  const unit = unitOf(minutes)
  const amount = minutes / sizeOf(unit)
  if (unit === 'days') return `через ${amount} ${plural(amount, 'день', 'дня', 'дней')}`
  if (unit === 'hours') return `через ${amount} ${plural(amount, 'час', 'часа', 'часов')}`
  if (minutes < 60) return `через ${minutes} ${plural(minutes, 'минуту', 'минуты', 'минут')}`
  return `через ${Math.floor(minutes / 60)} ч ${minutes % 60} мин`
}

// ---------------------------------------------------------------------------
//  Холст
// ---------------------------------------------------------------------------

type StartData = { title: string; count: number; Icon: typeof DoorOpen }
type StepData = { step: Step; first: boolean; last: boolean }
type AddData = { audience: string }

interface Actions {
  open: (step: Step) => void
  add: (audience: string) => void
  retry: (step: Step) => void
  move: (step: Step, earlier: boolean) => void
  titleOf: (key: string | null) => string | undefined
}

const ActionsContext = createContext<Actions | null>(null)

const StartNode = memo(function StartNode({ data }: NodeProps<Node<StartData>>) {
  const { title, count, Icon } = data
  return (
    <div className="bg-accent-soft border-accent/40 rounded-card w-[260px] cursor-default border px-3.5 py-3">
      <div className="text-accent flex items-center gap-2 text-caption font-semibold">
        <Icon size={16} className="shrink-0" /> Запуск
      </div>
      <div className="mt-1 text-sm font-semibold">{title}</div>
      <div className="t-caption mt-1">
        {count} {plural(count, 'шаг', 'шага', 'шагов')}
      </div>
      <Handle type="source" position={Position.Right} isConnectable={false} className="!opacity-0" />
    </div>
  )
})

function buttonHint(button: BlockButton, titleOf: Actions['titleOf'] | undefined): string {
  if (button.kind === 'stop') return 'Отключает напоминания клиенту'
  if (button.kind === 'url') return button.url ?? 'Ссылка не указана'
  if (button.kind === 'pay') return 'Ведёт к оплате'
  const title = titleOf?.(button.target)
  return title ? `Ведёт: ${title}` : 'Не подключена, бот её не покажет'
}

const StepNode = memo(function StepNode({ data }: NodeProps<Node<StepData>>) {
  const actions = useContext(ActionsContext)
  const { step } = data
  const { block } = step
  const preview = plain(fillExample(block.text))
  return (
    <div
      onClick={() => actions?.open(step)}
      className={cn(
        'bg-surface border-line-strong rounded-card w-[260px] cursor-pointer border shadow-sm',
        !step.is_active && 'border-dashed opacity-70',
      )}
    >
      <Handle type="target" position={Position.Left} isConnectable={false} className="!opacity-0" />
      <div className="flex items-center gap-2 px-3 pt-2.5">
        <div className="min-w-0 flex-1 truncate text-caption leading-5 font-semibold">{block.title}</div>
        <span
          title="Сколько клиентов получили это напоминание"
          className="text-muted flex shrink-0 items-center gap-1 text-micro font-semibold tabular-nums"
        >
          <Users size={11} strokeWidth={2} />
          {step.reached}
        </span>
      </div>
      <div className="flex items-center gap-2 px-3 pt-1">
        <span
          className={cn(
            'rounded-badge px-1.5 text-micro leading-[18px]',
            step.is_active ? 'bg-ok-bg text-ok' : 'bg-surface-2 text-muted',
          )}
        >
          {step.is_active ? 'включено' : 'выключено'}
        </span>
        {/* Очередь задаёт время, поэтому стрелки меняют шаги временем */}
        <span className="nodrag order-last ml-auto flex">
          {([true, false] as const).map((earlier) => (
            <button
              key={String(earlier)}
              type="button"
              title={earlier ? 'Отправлять раньше' : 'Отправлять позже'}
              aria-label={earlier ? 'Отправлять раньше' : 'Отправлять позже'}
              disabled={earlier ? data.first : data.last}
              onClick={(event) => {
                event.stopPropagation()
                actions?.move(step, earlier)
              }}
              className="text-muted hover:bg-surface-2 hover:text-ink rounded p-1 disabled:opacity-25"
            >
              {earlier ? <ChevronLeft size={14} /> : <ChevronRight size={14} />}
            </button>
          ))}
        </span>
        {draftLabel(block.status) ? (
          <span className="rounded-badge bg-warn-bg text-warn px-1.5 text-micro leading-[18px]">
            {draftLabel(block.status)}
          </span>
        ) : null}
        {block.media ? (
          <span className="text-muted flex items-center gap-1 text-micro">
            <Paperclip size={11} /> {block.media.kind_label}
          </span>
        ) : null}
      </div>
      <div className="text-muted line-clamp-3 px-3 pt-1.5 text-xs">{preview}</div>
      <div className="flex flex-col gap-1 p-2">
        {block.buttons.map((button) => (
          <div
            key={button.id}
            title={buttonHint(button, actions?.titleOf)}
            className="bg-surface-2 truncate rounded-control px-2 py-1 text-center text-xs"
          >
            {button.text}
          </div>
        ))}
      </div>
      {step.due > 0 ? (
        <div className="t-caption px-3 pb-2">Сейчас в очереди: {step.due}</div>
      ) : null}
      {step.failed + step.retrying > 0 ? (
        <div className="border-line border-t px-3 py-2 text-xs">
          <div className={step.failed ? 'text-err font-medium' : 'text-warn font-medium'}>
            {step.failed ? `Не дошло: ${step.failed}` : `Бот повторит сам: ${step.retrying}`}
          </div>
          {step.error ? <div className="text-muted mt-0.5">{step.error}</div> : null}
          {step.failed ? (
            <button
              type="button"
              className={buttonClass('link', 'nodrag mt-1.5 gap-1 text-xs max-md:min-h-0')}
              onClick={(event) => {
                event.stopPropagation()
                actions?.retry(step)
              }}
            >
              <RefreshCw size={12} /> Повторить
            </button>
          ) : null}
        </div>
      ) : null}
      <Handle type="source" position={Position.Right} isConnectable={false} className="!opacity-0" />
    </div>
  )
})

const AddNode = memo(function AddNode({ data }: NodeProps<Node<AddData>>) {
  const actions = useContext(ActionsContext)
  return (
    <button
      type="button"
      onClick={() => actions?.add(data.audience)}
      className="border-accent/50 text-accent bg-surface hover:bg-accent-soft nodrag flex items-center gap-1.5 rounded-control border border-dashed px-3 py-2 text-caption font-medium"
    >
      <Handle type="target" position={Position.Left} isConnectable={false} className="!opacity-0" />
      <Plus size={15} strokeWidth={2.25} /> Добавить напоминание
    </button>
  )
})

const NODE_TYPES = { start: StartNode, step: StepNode, add: AddNode }

function arrow(id: string, source: string, target: string, label?: string): Edge {
  const color = 'var(--color-faint)'
  return {
    id,
    source,
    target,
    type: 'smoothstep',
    label,
    labelStyle: { fontSize: 'var(--text-micro)', fill: 'var(--color-muted)' },
    labelBgStyle: { fill: 'var(--color-surface-2)' },
    labelBgPadding: [6, 3],
    markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16, color },
    style: { strokeWidth: 1.5, stroke: color },
  }
}

/** Примерная высота карточки: чтобы ряды не наезжали друг на друга. */
export function stepHeight(step: Step): number {
  const trouble = step.failed + step.retrying > 0 ? 90 : 0
  return 130 + step.block.buttons.length * 28 + (step.due > 0 ? 24 : 0) + trouble
}

/** Запуски в узлы и стрелки. Отдельно от компонента — проверяется тестами. */
export function chainFlow(data: RemindersData): { nodes: Node[]; edges: Edge[] } {
  const nodes: Node[] = []
  const edges: Edge[] = []
  let y = 0

  for (const lane of data.audiences) {
    const steps = data.steps
      .filter((step) => step.audience === lane.value)
      .sort((a, b) => a.delay_minutes - b.delay_minutes || a.position - b.position)

    const startId = `start:${lane.value}`
    nodes.push({
      id: startId,
      type: 'start',
      position: { x: 0, y: y + 30 },
      data: { title: lane.label, count: steps.length, Icon: laneIcon(lane.value) },
    })

    let previous = startId
    steps.forEach((step, index) => {
      const id = `step:${step.id}`
      nodes.push({
        id,
        type: 'step',
        position: { x: FIRST_STEP_X + index * STEP_GAP, y },
        data: { step, first: index === 0, last: index === steps.length - 1 },
      })
      edges.push(arrow(`e:${id}`, previous, id, `${delayLabel(step.delay_minutes)} ${lane.after}`.trim()))
      previous = id
    })

    const addId = `add:${lane.value}`
    nodes.push({
      id: addId,
      type: 'add',
      position: { x: FIRST_STEP_X + steps.length * STEP_GAP, y: y + 50 },
      data: { audience: lane.value },
    })
    edges.push(arrow(`e:${addId}`, previous, addId))

    y += Math.max(130, ...steps.map(stepHeight)) + LANE_SPACE
  }

  return { nodes, edges }
}

// ---------------------------------------------------------------------------
//  Лист
// ---------------------------------------------------------------------------

export function RemindersSheet() {
  const [editing, setEditing] = useState<number | null>(null)
  const { data, isLoading } = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<RemindersData>('/followups'),
  })
  // Кнопка напоминания ведёт в блоки воронки и к тарифам
  const funnel = useQuery({
    queryKey: ['funnel'],
    queryFn: () => api.get<FunnelData>('/funnel'),
  })

  const create = useAction(
    async ({ audience, delay_minutes }: { audience: string; delay_minutes: number }) => {
      const created = await api.post<{ id: number; message: string }>('/followups', {
        audience,
        delay_minutes,
      })
      setEditing(created.id)
      return created
    },
    { invalidate: [KEY] },
  )

  const retry = useAction((id: number) => api.post(`/followups/${id}/retry`), { invalidate: [KEY] })
  const move = useAction(
    ({ id, earlier }: { id: number; earlier: boolean }) =>
      api.post(`/followups/${id}/move`, { earlier }),
    { invalidate: [KEY] },
  )

  const steps = data?.steps
  const funnelBlocks = funnel.data?.blocks
  const actions = useMemo<Actions>(
    () => ({
      open: (step) => setEditing(step.id),
      add: (audience) => {
        const delays = (steps ?? []).filter((s) => s.audience === audience).map((s) => s.delay_minutes)
        // Следующее напоминание — через сутки после последнего в ряду
        const day = 24 * 60
        create.run({ audience, delay_minutes: delays.length ? Math.max(...delays) + day : day })
      },
      retry: (step) => retry.run(step.id),
      move: (step, earlier) => move.run({ id: step.id, earlier }),
      titleOf: (key) => funnelBlocks?.find((b) => b.key === key)?.title,
    }),
    // create меняется каждый рендер, а холсту это незачем
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [steps, funnelBlocks],
  )

  const flow = useMemo(() => (data ? chainFlow(data) : { nodes: [], edges: [] }), [data])

  if (isLoading || !data) return <Skeleton h={520} />

  const step = data.steps.find((item) => item.id === editing)

  return (
    <>
      <PublishBar changes={data.changes} />
      <ChainSettings data={data} />

      <div className="border-line bg-surface-2 rounded-card h-[calc(100dvh-17rem)] min-h-[460px] overflow-hidden border">
        <ActionsContext.Provider value={actions}>
          <ReactFlow
            nodes={flow.nodes}
            edges={flow.edges}
            nodeTypes={NODE_TYPES}
            fitView
            fitViewOptions={{ padding: 0.12, maxZoom: 0.95, minZoom: 0.5 }}
            minZoom={0.2}
            nodesDraggable={false}
            nodesConnectable={false}
            deleteKeyCode={null}
            proOptions={{ hideAttribution: false }}
          >
            <Background gap={18} size={1.2} />
            <Controls showInteractive={false} />
          </ReactFlow>
        </ActionsContext.Provider>
      </div>

      {step && funnel.data ? (
        <StepModal
          key={step.id}
          step={step}
          lanes={data.audiences}
          funnel={funnel.data}
          onClose={() => setEditing(null)}
        />
      ) : null}
    </>
  )
}

function ChainSettings({ data }: { data: RemindersData }) {
  const [from, setFrom] = useState(String(data.quiet_from))
  const [to, setTo] = useState(String(data.quiet_to))
  const save = useAction(
    (enabled: boolean) =>
      api.post('/followups/settings', {
        enabled,
        quiet_from: Number(from) || 0,
        quiet_to: Number(to) || 0,
      }),
    { invalidate: [KEY] },
  )
  // Сообщения, а не люди: одному клиенту могло накопиться несколько.
  // Неопубликованное не уйдёт, даже если включено.
  const waiting = data.steps
    .filter((step) => step.block.status !== 'new')
    .reduce((sum, step) => sum + step.due, 0)
  const changed = from !== String(data.quiet_from) || to !== String(data.quiet_to)

  return (
    <div className="mb-3 flex flex-wrap items-center gap-x-6 gap-y-3">
      <Toggle
        on={data.enabled}
        busy={save.busy}
        onChange={(value) => {
          if (
            value &&
            waiting > 0 &&
            !confirm(
              `Включить? В очереди ${waiting} ${plural(waiting, 'сообщение', 'сообщения', 'сообщений')}, время которых уже подошло. Бот начнёт отправлять их в течение минуты, а в тихие часы дождётся утра.`,
            )
          )
            return
          save.run(value)
        }}
        label={data.enabled ? 'Напоминания отправляются' : 'Напоминания выключены'}
      />
      <div className="flex items-center gap-2 text-sm">
        <span className="text-muted">Не писать с</span>
        <FieldBox className="w-14 px-2 py-1">
          <Input value={from} onChange={setFrom} inputMode="numeric" />
        </FieldBox>
        <span className="text-muted">до</span>
        <FieldBox className="w-14 px-2 py-1">
          <Input value={to} onChange={setTo} inputMode="numeric" />
        </FieldBox>
        <span className="text-muted">часов</span>
        {changed ? (
          <Button disabled={save.busy} onClick={() => save.run(data.enabled)}>
            Сохранить
          </Button>
        ) : null}
      </div>
      {!data.enabled ? (
        <div className="min-w-[240px] flex-1">
          <Notice tone="warn">Пока выключатель не включён, бот никому не пишет, даже по включённым шагам.</Notice>
        </div>
      ) : null}
    </div>
  )
}

function StepModal({
  step,
  lanes,
  funnel,
  onClose,
}: {
  step: Step
  lanes: Lane[]
  funnel: FunnelData
  onClose: () => void
}) {
  const [audience, setAudience] = useState(step.audience)
  const [unit, setUnit] = useState<Unit>(unitOf(step.delay_minutes))
  const [amount, setAmount] = useState(String(step.delay_minutes / sizeOf(unit)))
  const [active, setActive] = useState(step.is_active)
  const [deleting, setDeleting] = useState(false)
  const unsaved = useUnsaved(onClose)

  const number = Number(amount.replace(',', '.'))
  const valid = Number.isFinite(number) && number >= 0 && amount.trim() !== ''
  const minutes = Math.round(number * sizeOf(unit))
  const lane = lanes.find((item) => item.value === audience)

  const due = useQuery({
    queryKey: ['followups-due', step.id, audience, minutes],
    queryFn: () =>
      api.get<{ count: number }>(
        `/followups/due?audience=${encodeURIComponent(audience)}&delay_minutes=${minutes}&step_id=${step.id}`,
      ),
    enabled: active && valid,
    staleTime: 0,
    throwOnError: false,
  })
  const count = active && valid ? (due.data?.count ?? 0) : 0

  const remove = useAction(() => api.delete(`/followups/${step.id}`), {
    invalidate: [KEY],
    onDone: onClose,
  })

  const trigger = (
    <div className="flex flex-col gap-3">
      <SectionLabel>Условие запуска</SectionLabel>
      <Select
        value={audience}
        options={lanes.map(({ value, label }) => ({ value, label }))}
        onChange={(value) => value && setAudience(value)}
      />
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm">Через</span>
        <FieldBox className="w-20">
          <Input value={amount} onChange={setAmount} inputMode="numeric" />
        </FieldBox>
        <Chips
          className="mb-0"
          items={UNITS.map(({ value, label }) => ({ value, label }))}
          value={unit}
          onChange={(value) => setUnit(value as Unit)}
        />
        <span className="text-sm">{lane?.after}</span>
      </div>
      <Toggle
        on={active}
        onChange={setActive}
        label={active ? 'Напоминание включено' : 'Напоминание выключено'}
      />
      <div className="t-caption">
        Время, запуск и выключатель действуют сразу после «Сохранить», текст и кнопки — после
        публикации.
      </div>
      {count > 0 ? (
        <Notice tone="warn">
          У {count} {plural(count, 'клиента', 'клиентов', 'клиентов')} это время уже прошло.{' '}
          {step.block.status === 'new'
            ? 'Сообщение уйдёт им сразу после публикации.'
            : 'Включённое сообщение уйдёт им сразу.'}
        </Notice>
      ) : null}
    </div>
  )

  return (
    <>
      <Modal size="xl" title={step.block.title} onClose={unsaved.close}>
        <BlockEditor
          key={editorKey(step.block)}
          block={step.block}
          blocks={funnel.blocks}
          tariffs={funnel.tariffs}
          onAskDelete={() => setDeleting(true)}
          onDirty={unsaved.mark}
          reminder={{
            trigger,
            dirty: audience !== step.audience || minutes !== step.delay_minutes || active !== step.is_active,
            invalid: !valid,
            save: () =>
              api.patch(`/followups/${step.id}`, { audience, delay_minutes: minutes, is_active: active }),
            note: (buttons) =>
              buttons.some((button) => button.kind === 'stop') ? null : (
                <div className="t-caption text-warn">
                  Нет кнопки отключения напоминаний: отказаться клиент сможет, только заблокировав бота.
                </div>
              ),
          }}
        />
      </Modal>

      {deleting ? (
        <Modal
          title="Удалить напоминание?"
          onClose={() => setDeleting(false)}
          footer={
            <>
              <Button onClick={() => setDeleting(false)}>Отмена</Button>
              <Button variant="danger" disabled={remove.busy} onClick={() => remove.run()}>
                Удалить
              </Button>
            </>
          }
        >
          <div className="text-muted text-sm">
            Это действие нельзя отменить. Если создать такое же заново, оно уйдёт тем же клиентам
            повторно. Чтобы приостановить, лучше выключите напоминание.
          </div>
        </Modal>
      ) : null}
    </>
  )
}
