/**
 * Сообщения бота: что приходит с сервера и как это превращается в холст.
 *
 * Связи трёх видов, и рисуются они по-разному, потому что и ведут себя
 * по-разному:
 *
 *   сплошная     кнопка, которую вы провели сами. Её можно перетянуть
 *                или удалить двойным щелчком.
 *   пунктир      кнопки, которые бот строит сам (тарифы, каналы) или
 *                системная кнопка вроде «Оплатить». Их не отцепить.
 *   точки        бот переходит сам, без кнопки: после оплаты показывает
 *                доступы, без тарифов показывает заглушку.
 */

import dagre from '@dagrejs/dagre'
import { MarkerType, type Edge, type Node } from '@xyflow/react'

export interface BlockButton {
  id: string
  text: string
  kind: 'block' | 'url' | 'pay' | 'stop' | 'system'
  target: string | null
  url: string | null
  hint?: string
  default?: string
}

export interface Block {
  key: string
  /** new — подписчики его ещё не видели, changed — видят старую версию */
  status: 'new' | 'changed' | 'published'
  /** Можно прислать себе. Счёт или чек без покупки не собрать */
  testable: boolean
  system: boolean
  title: string
  hint: string
  text: string
  default_text: string | null
  text_editable: boolean
  entry: string[]
  command: string | null
  placeholders: { name: string; hint: string }[]
  fragments: { key: string; title: string; hint: string; value: string; default: string }[]
  buttons: BlockButton[]
  auto: { label: string; target: string | null; hint: string; when: string; items: string[] }[]
  flows: { target: string; label: string }[]
  targetable: boolean
  custom_buttons: boolean
  media_allowed: boolean
  media: { id: number; kind: string; kind_label: string; filename: string; size: number } | null
  views: number
  x: number | null
  y: number | null
}

export interface FunnelData {
  blocks: Block[]
  /** Сколько сообщений отличается от опубликованных */
  changes: number
  media_kinds: { value: string; label: string }[]
  tariffs: { value: string; label: string }[]
}

export type NodeData = {
  block: Block
  /** Куда ведёт кнопка, если стрелка назад не рисуется: точка выхода → название. */
  back: Record<string, string>
  /** Куда ведёт своя кнопка: её id → название блока. Одинаковые подписи
   *  иначе не отличить. */
  leads: Record<string, string>
  /** Куда бот переходит сам: подпись условия → название блока. */
  flows: { label: string; title: string }[]
}

export const NODE_WIDTH = 236

/** Ссылки назад по воронке. Стрелка через весь холст только мешала бы читать,
 *  поэтому такая связь подписана на самой кнопке. */
const BACK_LINKS = new Set(['followups>start', 'access>invoice'])

const isBack = (source: string, target: string) => BACK_LINKS.has(`${source}>${target}`)

const ACCENT = 'var(--color-accent)'
const FAINT = 'var(--color-faint)'
const MUTED = 'var(--color-muted)'

function arrow(color: string) {
  return { type: MarkerType.ArrowClosed, width: 16, height: 16, color }
}

/** Высота карточки по содержимому: раскладке она нужна до первой отрисовки. */
export function heightOf(block: Block) {
  const own = block.buttons.filter((b) => b.kind !== 'system').length
  const system = block.buttons.length - own
  const auto = block.auto
    .filter((row) => row.items.length > 0)
    .reduce((sum, row) => sum + 18 + row.items.length * 28, 0)
  const flows = block.flows.length * 44
  const tools = (block.media_allowed ? 30 : 0) + (block.custom_buttons ? 30 : 0)
  const tags = block.entry.length > 0 || block.status !== 'published' ? 24 : 0
  const media = block.media ? 30 : 0
  const preview = block.text_editable ? 40 : 0
  const title = 32 + 20 * Math.ceil(block.title.length / 21)
  return title + tags + media + preview + system * 30 + own * 42 + auto + flows + tools
}

function links(blocks: Block[]): [string, string][] {
  const keys = new Set(blocks.map((b) => b.key))
  const result: [string, string][] = []
  for (const block of blocks) {
    const targets = [
      ...block.buttons.filter((b) => b.kind !== 'pay').map((b) => b.target),
      ...block.auto.map((row) => row.target),
      ...block.flows.map((flow) => flow.target),
    ]
    for (const target of targets) {
      if (target && keys.has(target) && !isBack(block.key, target)) {
        result.push([block.key, target])
      }
    }
  }
  return result
}

/** Связные группы блоков: воронка отдельно, служебные сообщения отдельно. */
function groups(blocks: Block[], edges: [string, string][]): Block[][] {
  const parent = new Map(blocks.map((b) => [b.key, b.key]))
  const find = (key: string): string => {
    const up = parent.get(key)!
    if (up === key) return key
    const root = find(up)
    parent.set(key, root)
    return root
  }
  for (const [a, b] of edges) parent.set(find(a), find(b))

  const byRoot = new Map<string, Block[]>()
  for (const block of blocks) {
    const root = find(block.key)
    byRoot.set(root, [...(byRoot.get(root) ?? []), block])
  }
  return [...byRoot.values()]
}

type Point = { x: number; y: number }

function layoutGroup(blocks: Block[], edges: [string, string][]) {
  const graph = new dagre.graphlib.Graph()
  graph.setGraph({ rankdir: 'LR', nodesep: 36, ranksep: 110, marginx: 0, marginy: 0 })
  graph.setDefaultEdgeLabel(() => ({}))
  const inside = new Set(blocks.map((b) => b.key))
  for (const block of blocks) {
    graph.setNode(block.key, { width: NODE_WIDTH, height: heightOf(block) })
  }
  for (const [a, b] of edges) {
    if (inside.has(a) && inside.has(b)) graph.setEdge(a, b)
  }
  dagre.layout(graph)

  const points: Record<string, Point> = {}
  let width = 0
  let height = 0
  for (const block of blocks) {
    const node = graph.node(block.key)
    const h = heightOf(block)
    points[block.key] = { x: node.x - NODE_WIDTH / 2, y: node.y - h / 2 }
    width = Math.max(width, node.x + NODE_WIDTH / 2)
    height = Math.max(height, node.y + h / 2)
  }
  return { points, width, height }
}

/** Раскладка: воронка слева направо, под ней ряды служебных сообщений. */
export function autoLayout(blocks: Block[]): Record<string, Point> {
  const edges = links(blocks)
  const all = groups(blocks, edges)
  const main = all.find((group) => group.some((b) => b.key === 'start')) ?? []
  const rest = all.filter((group) => group !== main)

  const first = layoutGroup(main, edges)
  const result = { ...first.points }
  const shelf = Math.max(first.width, NODE_WIDTH * 5)

  let x = 0
  let y = first.height + 110
  let rowHeight = 0
  for (const group of rest) {
    const placed = layoutGroup(group, edges)
    if (x > 0 && x + placed.width > shelf) {
      x = 0
      y += rowHeight + 60
      rowHeight = 0
    }
    for (const [key, point] of Object.entries(placed.points)) {
      result[key] = { x: point.x + x, y: point.y + y }
    }
    x += placed.width + 70
    rowHeight = Math.max(rowHeight, placed.height)
  }
  return result
}

export function toFlow(blocks: Block[]): { nodes: Node<NodeData>[]; edges: Edge[] } {
  const keys = new Set(blocks.map((b) => b.key))
  const titles = new Map(blocks.map((b) => [b.key, b.title]))
  const auto = autoLayout(blocks)
  const edges: Edge[] = []

  const nodes: Node<NodeData>[] = blocks.map((block) => {
    const back: Record<string, string> = {}
    const leads: Record<string, string> = {}

    for (const button of block.buttons) {
      if (button.kind === 'block' && button.target && keys.has(button.target)) {
        leads[button.id] = titles.get(button.target) ?? ''
      }
      if (button.kind === 'pay' || !button.target || !keys.has(button.target)) continue
      const handle = `btn:${button.id}`
      const own = button.kind !== 'system'
      if (!own && isBack(block.key, button.target)) {
        back[handle] = titles.get(button.target) ?? ''
        continue
      }
      const color = own ? ACCENT : FAINT
      edges.push({
        id: `btn:${block.key}:${button.id}`,
        source: block.key,
        sourceHandle: handle,
        target: button.target,
        deletable: own,
        ...(own ? { type: 'removable' } : {}),
        markerEnd: arrow(color),
        style: own
          ? { strokeWidth: 2, stroke: color }
          : { strokeWidth: 1.5, strokeDasharray: '6 4', stroke: color },
        data: { own, buttonId: button.id },
      })
    }

    block.auto.forEach((row, index) => {
      if (!row.target || !keys.has(row.target)) return
      const handle = `auto:${index}`
      if (isBack(block.key, row.target)) {
        back[handle] = titles.get(row.target) ?? ''
        return
      }
      edges.push({
        id: `auto:${block.key}:${index}`,
        source: block.key,
        sourceHandle: handle,
        target: row.target,
        deletable: false,
        markerEnd: arrow(FAINT),
        style: { strokeWidth: 1.5, strokeDasharray: '6 4', stroke: FAINT },
        data: { own: false },
      })
    })

    for (const flow of block.flows) {
      if (!keys.has(flow.target)) continue
      edges.push({
        id: `flow:${block.key}:${flow.target}`,
        source: block.key,
        sourceHandle: 'flow',
        target: flow.target,
        deletable: false,
        markerEnd: arrow(MUTED),
        style: { strokeWidth: 1.5, strokeDasharray: '2 4', stroke: MUTED },
        data: { own: false },
      })
    }

    return {
      id: block.key,
      type: 'block',
      position:
        block.x !== null && block.y !== null ? { x: block.x, y: block.y } : auto[block.key],
      data: {
        block,
        back,
        leads,
        flows: block.flows
          .filter((flow) => keys.has(flow.target))
          .map((flow) => ({ label: flow.label, title: titles.get(flow.target) ?? '' })),
      },
    }
  })

  return { nodes, edges }
}

/** Куда можно провести кнопку: системные экраны с кнопкой входа и свои. */
export function targetsFor(blocks: Block[], self?: string) {
  return blocks
    .filter((b) => b.targetable && b.key !== self)
    .map((b) => ({ value: b.key, label: b.title }))
}

// ---------------------------------------------------------------------------
//  Предпросмотр сообщения
// ---------------------------------------------------------------------------

const EXAMPLES: Record<string, string> = {
  name: 'Анна',
  contact: '@support',
  title: 'Ваш курс',
  subtitle: 'Видеоуроки в закрытом канале',
  description: 'Описание тарифа из раздела «Тарифы».',
  price: '2490',
  url: 'https://lknpd.nalog.ru/…',
  features: 'закрытый канал курса',
  minutes: '10',
}

const ALLOWED = /&lt;(\/?)(b|strong|i|em|u|ins|s|strike|del|code|pre|blockquote|tg-spoiler)&gt;/g
const LINK_OPEN = /&lt;a href=&quot;(https?:\/\/(?:[^&"]|&amp;)+)&quot;&gt;/g

/** Разметка Telegram в безопасный HTML для предпросмотра.
 *  Всё экранируется, потом обратно открываются только теги Telegram. */
export function previewHtml(text: string): string {
  const filled = text.replace(/\{(\w+)\}/g, (all, name: string) => EXAMPLES[name] ?? all)
  const escaped = filled
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
  return escaped
    .replace(ALLOWED, '<$1$2>')
    .replace(LINK_OPEN, '<a href="$1" target="_blank" rel="noreferrer">')
    .replace(/&lt;\/a&gt;/g, '</a>')
    // «&lt;» в тексте Telegram показывает знаком «<»
    .replace(/&amp;(lt|gt|amp|quot);/g, '&$1;')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

export function fillExample(text: string): string {
  return text.replace(/\{(\w+)\}/g, (all, name: string) => EXAMPLES[name] ?? all)
}
