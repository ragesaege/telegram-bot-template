/**
 * Холст сообщений бота.
 *
 * Карточка — одно сообщение: название, число людей, начало текста и кнопки.
 * От каждой кнопки своя точка справа: связь тянется от конкретной кнопки,
 * иначе непонятно, какая куда ведёт.
 *
 * Как соединять: потянуть от точки у кнопки или от строки «Новая кнопка»
 * и отпустить на любом месте другой карточки. Отпустить новую кнопку на
 * пустом месте — появится новый блок, сразу подключённый.
 *
 * Карточки живут в состоянии холста, а не приходят сверху при каждом
 * движении: перерисовка всей страницы на каждый пиксель и давала рывки.
 */

import {
  Background,
  Controls,
  Handle,
  BaseEdge,
  EdgeLabelRenderer,
  MiniMap,
  useStore,
  NodeToolbar,
  getSmoothStepPath,
  type EdgeProps,
  Position,
  ReactFlow,
  useNodesState,
  useReactFlow,
  type Connection,
  type Edge,
  type Node,
  type NodeProps,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import {
  CircleUser,
  Copy,
  Lock,
  RotateCcw,
  Film,
  FileText,
  Image,
  MessageSquare,
  Music,
  Plus,
  Trash2,
  Users,
} from 'lucide-react'
import {
  createContext,
  memo,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'

import { cn } from '@/shared/lib/cn'
import { plain } from '@/shared/lib/format'
import { MENU_ITEM, POPUP } from '@/shared/ui/primitives'

import { NODE_WIDTH, fillExample, type BlockButton, type NodeData } from './model'
import { draftLabel } from './publish'

const MEDIA_ICON = {
  photo: Image,
  video: Film,
  video_note: CircleUser,
  audio: Music,
  document: FileText,
} as const

/** Что умеет карточка на самом холсте. Через контекст: карточки не должны
 *  перерисовываться из-за каждого обновления страницы. */
export interface FunnelActions {
  edit: (key: string) => void
  duplicate: (key: string) => void
  askDelete: (key: string) => void
  pickMedia: (key: string, kind: string) => void
  detach: (edgeId: string) => void
  reset: (key: string) => void
}

export const FunnelActionsContext = createContext<FunnelActions | null>(null)

const CONTENT = [
  { kind: 'text', Icon: MessageSquare, title: 'Текст и кнопки', hint: 'Изменить текст и кнопки сообщения' },
  { kind: 'photo', Icon: Image, title: 'Изображение', hint: 'JPG или PNG' },
  { kind: 'video', Icon: Film, title: 'Видео', hint: 'MP4 или MOV' },
  { kind: 'video_note', Icon: CircleUser, title: 'Видео-кружок', hint: 'Квадратное MP4 до минуты' },
  { kind: 'audio', Icon: Music, title: 'Аудио', hint: 'MP3, M4A или OGG' },
  { kind: 'document', Icon: FileText, title: 'Файл', hint: 'PDF или другой документ' },
] as const

function AddContent({ blockKey, own }: { blockKey: string; own: boolean }) {
  const actions = useContext(FunnelActionsContext)
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const close = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as globalThis.Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', close)
    return () => document.removeEventListener('pointerdown', close)
  }, [open])

  return (
    <div ref={box} className="nodrag nopan relative">
      <button
        type="button"
        onClick={(event) => {
          event.stopPropagation()
          setOpen((value) => !value)
        }}
        className={cn(
          'w-full rounded-control border border-dashed px-2 py-1 text-micro leading-4',
          own ? 'border-white/50 text-white/90' : 'border-line-strong text-muted hover:text-ink',
        )}
      >
        + Добавить контент
      </button>
      {open ? (
        <div className={cn(POPUP, 'top-full right-0 left-0 mt-1 flex flex-col p-1')}>
          {CONTENT.map(({ kind, Icon, title, hint }) => (
            <button
              key={kind}
              type="button"
              className={cn(MENU_ITEM, 'items-start px-2 py-1.5')}
              onClick={(event) => {
                event.stopPropagation()
                setOpen(false)
                if (kind === 'text') actions?.edit(blockKey)
                else actions?.pickMedia(blockKey, kind)
              }}
            >
              <Icon size={15} className="mt-0.5 shrink-0" />
              <span>
                <span className="block text-xs">{title}</span>
                <span className="text-muted block text-tiny leading-3">{hint}</span>
              </span>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  )
}

function BlockToolbar({
  blockKey,
  visible,
  onHover,
  system,
}: {
  blockKey: string
  visible: boolean
  onHover: (inside: boolean) => void
  system: boolean
}) {
  const actions = useContext(FunnelActionsContext)
  return (
    <NodeToolbar isVisible={visible} position={Position.Top} align="start" offset={6}>
      <div
        className="bg-surface border-line flex gap-1 rounded-card border p-1 shadow-sm"
        // Нажатие на значок не должно открывать редактор блока под ним
        onClick={(event) => event.stopPropagation()}
        onMouseEnter={() => onHover(true)}
        onMouseLeave={() => onHover(false)}
      >
        {system ? (
          <>
            <button
              type="button"
              title="Вернуть исходный текст и кнопки"
              aria-label="Вернуть исходный текст"
              className="text-muted hover:text-ink hover:bg-surface-2 rounded p-1.5"
              onClick={() => actions?.reset(blockKey)}
            >
              <RotateCcw size={16} />
            </button>
            <span
              title="Системный блок: бот показывает его сам, поэтому удалить нельзя. Можно менять текст и кнопки."
              aria-label="Удалить нельзя: системный блок"
              className="text-faint flex cursor-help items-center rounded p-1.5"
            >
              <Lock size={16} />
            </span>
          </>
        ) : (
          <>
            <button
              type="button"
              title="Копировать блок"
              aria-label="Копировать блок"
              className="text-muted hover:text-ink hover:bg-surface-2 rounded p-1.5"
              onClick={() => actions?.duplicate(blockKey)}
            >
              <Copy size={16} />
            </button>
            <button
              type="button"
              title="Удалить блок"
              aria-label="Удалить блок"
              className="text-err hover:bg-err-bg rounded p-1.5"
              onClick={() => actions?.askDelete(blockKey)}
            >
              <Trash2 size={16} />
            </button>
          </>
        )}
      </div>
    </NodeToolbar>
  )
}

const BackNote = ({ title, own }: { title?: string; own: boolean }) =>
  title ? (
    <div className={cn('truncate text-tiny leading-3', own ? 'text-white/70' : 'text-faint')}>
      ↩ {title}
    </div>
  ) : null

function ButtonRow({
  button,
  own,
  back,
  lead,
}: {
  button: BlockButton
  own: boolean
  back?: string
  lead?: string
}) {
  const handleId = `btn:${button.id}`
  const free = (button.kind === 'block' || button.kind === 'pay') && !button.target && !button.url
  const where =
    button.kind === 'url'
      ? 'ссылка'
      : button.kind === 'pay'
        ? 'оплата'
        : button.kind === 'block'
          ? lead
            ? `→ ${lead}`
            : 'не подключена'
          : ''
  return (
    <div
      className={cn(
        'relative rounded-control px-2 py-1 text-center text-xs',
        own ? 'bg-white/15' : 'bg-surface-2',
        free && 'opacity-60',
      )}
      title={button.kind === 'url' ? (button.url ?? '') : undefined}
    >
      <div className="truncate">
        {fillExample(button.text) || '—'}
        {button.kind === 'url' ? ' ↗' : ''}
      </div>
      {where ? (
        <div className={cn('truncate text-tiny leading-3', own ? 'text-white/70' : 'text-faint')}>
          {where}
        </div>
      ) : null}
      <BackNote title={back} own={own} />
      <Handle
        id={handleId}
        type="source"
        position={Position.Right}
        isConnectable={button.kind === 'block'}
        title={button.kind === 'block' ? 'Потяните к другому блоку' : undefined}
        style={{ right: -15 }}
        className={cn(
          '!h-3 !w-3 !border-2',
          button.kind === 'block' || button.kind === 'system'
            ? free
              ? '!border-[var(--color-accent)] !bg-white'
              : '!border-white !bg-[var(--color-accent)]'
            : '!opacity-0',
        )}
      />
    </div>
  )
}

const BlockNode = memo(function BlockNode({ data, selected }: NodeProps<Node<NodeData>>) {
  const { block, back, leads, flows } = data
  const own = !block.system
  const MediaIcon = block.media
    ? (MEDIA_ICON[block.media.kind as keyof typeof MEDIA_ICON] ?? FileText)
    : null
  const preview = block.text_editable ? plain(fillExample(block.text)) : ''
  const draft = draftLabel(block.status)
  const systemButtons = block.buttons.filter((b) => b.kind === 'system')
  const ownButtons = block.buttons.filter((b) => b.kind !== 'system')
  const soft = own ? 'text-white/70' : 'text-faint'
  // Значки над блоком при наведении. Пауза при уходе мыши нужна, чтобы
  // успеть дойти от карточки до значков, не потеряв их.
  const [hovered, setHovered] = useState(false)
  const leaveTimer = useRef<ReturnType<typeof setTimeout>>()
  const hover = (inside: boolean) => {
    clearTimeout(leaveTimer.current)
    if (inside) setHovered(true)
    else leaveTimer.current = setTimeout(() => setHovered(false), 250)
  }

  return (
    <div
      className={cn(
        'rounded-card relative border shadow-sm',
        own ? 'bg-accent border-accent text-white' : 'bg-surface border-line-strong',
        selected && 'ring-accent/40 ring-4',
      )}
      style={{ width: NODE_WIDTH }}
      onMouseEnter={() => hover(true)}
      onMouseLeave={() => hover(false)}
    >
      <BlockToolbar
        blockKey={block.key}
        visible={Boolean(selected) || hovered}
        onHover={hover}
        system={!own}
      />
      <Handle
        type="target"
        position={Position.Left}
        isConnectable={block.targetable}
        className={cn(
          '!h-3 !w-3 !border-2 !border-white',
          block.targetable ? '!bg-[var(--color-muted)]' : '!opacity-0',
        )}
      />

      <div className="flex items-start gap-2 px-3 pt-2.5">
        <div className="min-w-0 flex-1 text-caption leading-5 font-semibold">{block.title}</div>
        <span
          title="Сколько клиентов видели это сообщение"
          className={cn(
            'flex shrink-0 items-center gap-1 text-micro leading-5 font-semibold tabular-nums',
            own ? 'text-white/90' : 'text-muted',
          )}
        >
          <Users size={11} strokeWidth={2} />
          {block.views}
        </span>
      </div>

      {block.entry.length > 0 || draft ? (
        <div className="flex flex-wrap items-center gap-1 px-3 pt-1">
          {draft ? (
            <span className="rounded-badge bg-warn-bg text-warn px-1.5 text-micro leading-[18px]">
              {draft}
            </span>
          ) : null}
          {block.entry.map((command) => (
            <span
              key={command}
              className={cn(
                'rounded-badge px-1.5 font-mono text-micro leading-[18px]',
                own ? 'bg-white/20' : 'bg-accent-soft text-accent',
              )}
            >
              {command}
            </span>
          ))}
        </div>
      ) : null}

      {/* Содержимое в том порядке, в каком его получит человек:
          вложение, текст, кнопки. */}
      <div className="flex flex-col gap-1 px-2 pt-2">
        {MediaIcon && block.media ? (
          <div
            className={cn(
              'flex items-center gap-1.5 rounded-control px-2 py-1 text-xs',
              own ? 'bg-white/15' : 'bg-surface-2',
            )}
            title={block.media.filename}
          >
            <MediaIcon size={13} className="shrink-0" />
            <span className="shrink-0 font-medium">{block.media.kind_label}</span>
            <span className={cn('min-w-0 truncate', soft)}>{block.media.filename}</span>
          </div>
        ) : null}

        {preview ? (
          <div
            className={cn(
              'line-clamp-2 px-1 text-xs',
              own ? 'text-white/85' : 'text-muted',
            )}
          >
            {preview}
          </div>
        ) : null}
      </div>

      <div className="flex flex-col gap-1 p-2">
        {systemButtons.map((button) => (
          <ButtonRow
            key={button.id}
            button={button}
            own={own}
            back={back[`btn:${button.id}`]}
          />
        ))}

        {block.auto.map((row, index) =>
          row.items.length === 0 ? null : (
          <div key={row.label} className="relative flex flex-col gap-1" title={row.hint}>
            <div className={cn('flex justify-between px-1 text-tiny leading-3', soft)}>
              <span title={row.when || undefined}>
                {row.label} · бот подставит{row.when ? ', только нужные' : ''}
              </span>
            </div>
            {row.items.map((item, i) => (
              <div
                key={`${item}-${i}`}
                className={cn(
                  'truncate rounded-control border border-dashed px-2 py-1 text-center text-xs',
                  own ? 'border-white/40' : 'border-line-strong',
                )}
              >
                {item}
              </div>
            ))}
            <BackNote title={back[`auto:${index}`]} own={own} />
            <Handle
              id={`auto:${index}`}
              type="source"
              position={Position.Right}
              isConnectable={false}
              style={{ right: -15 }}
              className="!h-2 !w-2 !opacity-0"
            />
          </div>
          ),
        )}

        {flows.map((flow) => (
          <div
            key={flow.label}
            className={cn('rounded-control px-2 py-1 text-micro leading-4', own ? 'bg-white/10' : 'bg-surface-2', soft)}
          >
            Бот сам, {flow.label}: → «{flow.title}»
          </div>
        ))}

        {ownButtons.map((button) => (
          <ButtonRow
            key={button.id}
            button={button}
            own={own}
            back={back[`btn:${button.id}`]}
            lead={leads[button.id]}
          />
        ))}

        {block.media_allowed || block.custom_buttons ? (
          <div className={cn('mt-1 flex flex-col gap-1 border-t pt-2', own ? 'border-white/25' : 'border-line')}>
            {block.media_allowed ? <AddContent blockKey={block.key} own={own} /> : null}
            {block.custom_buttons ? (
              <div
                className={cn(
                  'relative flex items-center justify-center gap-1 rounded-control border border-dashed px-2 py-1 text-micro leading-4',
                  own ? 'border-white/50 text-white/90' : 'border-accent/50 text-accent',
                )}
              >
                <Plus size={11} strokeWidth={2.5} /> Новая кнопка: тяните
                <Handle
                  id="new"
                  type="source"
                  position={Position.Right}
                  title="Потяните к другому блоку или на пустое место"
                  style={{ right: -15 }}
                  className="!h-3 !w-3 !border-2 !border-[var(--color-accent)] !bg-white"
                />
              </div>
            ) : null}
          </div>
        ) : null}
      </div>

      <Handle
        id="flow"
        type="source"
        position={Position.Right}
        isConnectable={false}
        className="!opacity-0"
      />
    </div>
  )
})

const NODE_TYPES = { block: BlockNode }

/** Стрелка своей кнопки: с крестиком, чтобы отцепить её одним нажатием.
 *  Двойной щелчок по линии никто не находил сам. */
function RemovableEdge(props: EdgeProps) {
  const actions = useContext(FunnelActionsContext)
  const [path, labelX, labelY] = getSmoothStepPath(props)
  return (
    <>
      <BaseEdge path={path} markerEnd={props.markerEnd} style={props.style} interactionWidth={24} />
      <EdgeLabelRenderer>
        <button
          type="button"
          title="Отцепить кнопку от блока"
          aria-label="Отцепить кнопку"
          className="nodrag nopan bg-surface border-line-strong text-muted hover:text-err hover:border-err absolute flex h-5 w-5 items-center justify-center rounded-full border text-xs leading-none shadow-sm"
          style={{
            transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
            pointerEvents: 'all',
            opacity: (props.style?.opacity as number | undefined) ?? 1,
          }}
          onClick={(event) => {
            event.stopPropagation()
            actions?.detach(props.id)
          }}
        >
          ×
        </button>
      </EdgeLabelRenderer>
    </>
  )
}

const EDGE_TYPES = { removable: RemovableEdge }

function Line({ dash, color }: { dash?: string; color: string }) {
  return (
    <svg width="34" height="8" className="shrink-0" aria-hidden>
      <line x1="0" y1="4" x2="27" y2="4" stroke={color} strokeWidth="2" strokeDasharray={dash} />
      <path d="M27 0 L34 4 L27 8 Z" fill={color} />
    </svg>
  )
}

function Legend({ action }: { action?: ReactNode }) {
  return (
    <div className="border-line bg-surface text-muted flex flex-wrap items-center gap-x-4 gap-y-1 border-b px-3 py-1.5 text-xs">
      <span>Тяните от кружка у кнопки к нужному блоку. Крестик на синей стрелке отцепляет кнопку.</span>
      <span className="flex items-center gap-1.5">
        <Line color="var(--color-accent)" /> ваша кнопка
      </span>
      <span className="flex items-center gap-1.5">
        <Line dash="6 4" color="var(--color-faint)" /> кнопка бота
      </span>
      <span className="flex items-center gap-1.5">
        <Line dash="2 3" color="var(--color-muted)" /> бот сам
      </span>
      {action ? <span className="ml-auto">{action}</span> : null}
    </div>
  )
}

export function FunnelCanvas({
  nodes: incoming,
  edges,
  selected,
  fitKey,
  onSelect,
  onConnect,
  onDropNew,
  onDisconnect,
  onMove,
  full,
  fullToggle,
}: {
  nodes: Node<NodeData>[]
  edges: Edge[]
  selected: string | null
  /** Меняется, когда карточки расставили заново: показать всё целиком. */
  fitKey: number
  onSelect: (key: string | null) => void
  onConnect: (source: string, handle: string | null, target: string) => void
  onDropNew: (source: string, position: { x: number; y: number }) => void
  onDisconnect: (edge: Edge) => void
  onMove: (key: string, position: { x: number; y: number }) => void
  full: boolean
  fullToggle?: ReactNode
}) {
  const flow = useReactFlow()
  const [nodes, setNodes, onNodesChange] = useNodesState<Node<NodeData>>(incoming)

  // Размеры карточек сохраняем: без них холст мерил бы всё заново и мигал.
  useEffect(() => {
    setNodes((current) => {
      const known = new Map(current.map((node) => [node.id, node]))
      return incoming.map((node) => {
        const measured = known.get(node.id)?.measured
        return { ...node, selected: node.id === selected, ...(measured ? { measured } : {}) }
      })
    })
  }, [incoming, selected, setNodes])

  useEffect(() => {
    if (fitKey === 0) return
    const timer = setTimeout(() => void flow.fitView({ padding: 0.12, duration: 300 }), 60)
    return () => clearTimeout(timer)
  }, [fitKey, flow])

  // С выбранной карточкой её связи выделяются, остальные отходят на фон
  const shownEdges = useMemo(
    () =>
      edges.map((edge) => {
        const related = !selected || edge.source === selected || edge.target === selected
        return {
          ...edge,
          zIndex: selected && related ? 5 : 0,
          style: { ...edge.style, opacity: related ? 1 : 0.18 },
        }
      }),
    [edges, selected],
  )

  const isValid = (connection: Connection | Edge) => {
    if (connection.source === connection.target) return false
    const target = nodes.find((node) => node.id === connection.target)
    return Boolean(target?.data.block.targetable)
  }

  return (
    <div
      className={cn(
        'border-line bg-surface-2 flex flex-col overflow-hidden border',
        full ? 'fixed inset-0 z-40 rounded-none' : 'rounded-card h-[calc(100dvh-11rem)] min-h-[460px]',
      )}
    >
      <Legend action={fullToggle} />
      <div className="min-h-0 flex-1">
      <ReactFlow
        nodes={nodes}
        edges={shownEdges}
        nodeTypes={NODE_TYPES}
        edgeTypes={EDGE_TYPES}
        onNodesChange={onNodesChange}
        fitView
        fitViewOptions={{ padding: 0.12, maxZoom: 0.9, minZoom: 0.45 }}
        minZoom={0.2}
        deleteKeyCode={null}
        connectionRadius={48}
        isValidConnection={isValid}
        connectionLineStyle={{ stroke: 'var(--color-accent)', strokeWidth: 2 }}
        defaultEdgeOptions={{ type: 'smoothstep', interactionWidth: 24 }}
        onNodeClick={(_, node) => onSelect(node.id)}
        onPaneClick={() => onSelect(null)}
        onConnect={(connection) => {
          if (!connection.source || !connection.target) return
          onConnect(connection.source, connection.sourceHandle ?? null, connection.target)
        }}
        onConnectEnd={(event, state) => {
          if (state.isValid || !state.fromNode) return
          const point = 'changedTouches' in event ? event.changedTouches[0] : event
          const handle = state.fromHandle?.id ?? null

          // Отпустили на самой карточке, а не точно на её точке: это тоже связь
          const card = document
            .elementFromPoint(point.clientX, point.clientY)
            ?.closest('.react-flow__node')
          const target = card?.getAttribute('data-id')
          if (target && target !== state.fromNode.id) {
            onConnect(state.fromNode.id, handle, target)
            return
          }

          if (handle === 'new' && !card) {
            const position = flow.screenToFlowPosition({ x: point.clientX, y: point.clientY })
            onDropNew(state.fromNode.id, { x: position.x, y: position.y - 40 })
          }
        }}
        onEdgeDoubleClick={(_, edge) => onDisconnect(edge)}
        onNodeDragStop={(_, node) => onMove(node.id, node.position)}
        nodesDraggable
        nodesConnectable
        elementsSelectable
        proOptions={{ hideAttribution: false }}
      >
        <Background gap={18} size={1.2} />
        <Controls showInteractive={false} />
        {selected ? null : <Overview />}
      </ReactFlow>
      </div>
    </div>
  )
}

/** Мини-карта, пока часть карточек за краем. Когда видно всё, она только
 *  закрывала бы собой крайнюю карточку. */
function Overview() {
  const needed = useStore(({ nodes, transform: [left, top, zoom], width, height }) =>
    nodes.some((node) => {
      const x = node.position.x * zoom + left
      const y = node.position.y * zoom + top
      const right = x + (node.measured?.width ?? 0) * zoom
      const bottom = y + (node.measured?.height ?? 0) * zoom
      return x < 0 || y < 0 || right > width || bottom > height
    }),
  )
  return needed ? <MiniMap pannable zoomable className="max-md:!hidden" /> : null
}
