/**
 * Логика холста: раскладка, стрелки, предпросмотр.
 * Живое поведение мышью проверяет backend/tests/test_funnel_canvas_e2e.py.
 */

import { describe, expect, it } from 'vitest'

import {
  NODE_WIDTH,
  autoLayout,
  fillExample,
  heightOf,
  previewHtml,
  targetsFor,
  toFlow,
  type Block,
  type BlockButton,
} from './model'

function block(key: string, over: Partial<Block> = {}): Block {
  return {
    key,
    status: 'published',
    testable: true,
    system: true,
    title: key,
    hint: '',
    text: 'текст',
    default_text: null,
    text_editable: true,
    entry: [],
    command: null,
    placeholders: [],
    fragments: [],
    buttons: [],
    auto: [],
    flows: [],
    targetable: false,
    custom_buttons: false,
    media_allowed: false,
    media: null,
    views: 0,
    x: null,
    y: null,
    ...over,
  }
}

function button(id: string, target: string | null, kind: BlockButton['kind'] = 'block'): BlockButton {
  return { id, text: id, kind, target, url: null }
}

const funnel = (): Block[] => [
  block('start', { targetable: true, auto: [{ label: 'Тарифы', target: 'invoice', hint: '', when: '', items: ['Курс · 2490 ₽'] }] }),
  block('invoice', { buttons: [button('pay', 'order', 'system')] }),
  block('order', { buttons: [button('open', 'paid', 'system')] }),
  block('paid', { flows: [{ target: 'access', label: 'сразу ниже' }] }),
  block('access', {
    targetable: true,
    auto: [{ label: 'Докупить', target: 'invoice', hint: '', when: '', items: [] }],
  }),
  block('followups', { buttons: [button('tariffs', 'start', 'system')] }),
  block('help', { targetable: true }),
  block('error'),
]

function overlaps(blocks: Block[], points: Record<string, { x: number; y: number }>) {
  const found: string[] = []
  for (const a of blocks) {
    for (const b of blocks) {
      if (a.key >= b.key) continue
      const pa = points[a.key]
      const pb = points[b.key]
      const apart =
        pa.x + NODE_WIDTH <= pb.x ||
        pb.x + NODE_WIDTH <= pa.x ||
        pa.y + heightOf(a) <= pb.y ||
        pb.y + heightOf(b) <= pa.y
      if (!apart) found.push(`${a.key}/${b.key}`)
    }
  }
  return found
}

describe('раскладка', () => {
  it('воронка идёт слева направо', () => {
    const p = autoLayout(funnel())
    expect(p.start.x).toBeLessThan(p.invoice.x)
    expect(p.invoice.x).toBeLessThan(p.order.x)
    expect(p.order.x).toBeLessThan(p.paid.x)
    expect(p.paid.x).toBeLessThan(p.access.x)
  })

  it('служебные блоки стоят ниже воронки', () => {
    const blocks = funnel()
    const p = autoLayout(blocks)
    const bottom = Math.max(
      ...['start', 'invoice', 'order', 'paid', 'access'].map(
        (k) => p[k].y + heightOf(blocks.find((b) => b.key === k)!),
      ),
    )
    expect(p.help.y).toBeGreaterThan(bottom)
    expect(p.error.y).toBeGreaterThan(bottom)
  })

  it('карточки не наезжают друг на друга', () => {
    const blocks = funnel()
    expect(overlaps(blocks, autoLayout(blocks))).toEqual([])
  })

  it('и при сорока своих блоках тоже', () => {
    const own = Array.from({ length: 40 }, (_, i) =>
      block(`m${i}`, {
        system: false,
        buttons: i % 2 ? [button('b', `m${i - 1}`), button('c', null)] : [],
      }),
    )
    const blocks = [...funnel(), ...own]
    expect(overlaps(blocks, autoLayout(blocks))).toEqual([])
  })

  it('работает без приветствия и на пустом списке', () => {
    expect(autoLayout([])).toEqual({})
    expect(Object.keys(autoLayout([block('a'), block('b')]))).toHaveLength(2)
  })

  it('петля из кнопок не ломает раскладку', () => {
    const blocks = [
      block('start', { buttons: [button('a', 'x')] }),
      block('x', { buttons: [button('b', 'start')] }),
    ]
    const p = autoLayout(blocks)
    expect(Number.isFinite(p.x.x)).toBe(true)
    expect(overlaps(blocks, p)).toEqual([])
  })
})

describe('карточки и стрелки', () => {
  it('сохранённое место важнее раскладки', () => {
    const blocks = funnel()
    blocks[6] = { ...blocks[6], x: 11, y: 22 }
    const help = toFlow(blocks).nodes.find((n) => n.id === 'help')!
    expect(help.position).toEqual({ x: 11, y: 22 })
  })

  it('у каждой стрелки есть наконечник', () => {
    const { edges } = toFlow(funnel())
    expect(edges.length).toBeGreaterThan(0)
    for (const edge of edges) expect(edge.markerEnd).toBeTruthy()
  })

  it('своя кнопка отцепляется, системная нет', () => {
    const { edges } = toFlow([
      block('a', { buttons: [button('mine', 'b'), button('sys', 'b', 'system')] }),
      block('b'),
    ])
    expect(edges.find((e) => e.id === 'btn:a:mine')).toMatchObject({
      deletable: true,
      sourceHandle: 'btn:mine',
      data: { own: true, buttonId: 'mine' },
    })
    expect(edges.find((e) => e.id === 'btn:a:sys')).toMatchObject({
      deletable: false,
      data: { own: false },
    })
  })

  it('ссылка назад подписана на кнопке, а не рисуется через весь холст', () => {
    const { nodes, edges } = toFlow(funnel())
    expect(edges.some((e) => e.source === 'followups' && e.target === 'start')).toBe(false)
    expect(edges.some((e) => e.source === 'access' && e.target === 'invoice')).toBe(false)
    expect(nodes.find((n) => n.id === 'followups')!.data.back['btn:tariffs']).toBe('start')
    expect(nodes.find((n) => n.id === 'access')!.data.back['auto:0']).toBe('invoice')
  })

  it('своя кнопка назад остаётся стрелкой: её надо видеть и отцеплять', () => {
    const { edges } = toFlow([
      block('followups', { buttons: [button('mine', 'start')] }),
      block('start'),
    ])
    expect(edges.map((e) => e.id)).toContain('btn:followups:mine')
  })

  it('неподключённая кнопка и удалённый блок не дают стрелки', () => {
    const { edges } = toFlow([
      block('a', { buttons: [button('none', null), button('gone', 'нет такого')] }),
    ])
    expect(edges).toEqual([])
  })

  it('кнопки-ссылки и оплата стрелок не дают', () => {
    const { edges } = toFlow([
      block('a', {
        buttons: [
          { id: 'u', text: 'Сайт', kind: 'url', target: null, url: 'https://a.ru' },
          { id: 'p', text: 'Купить', kind: 'pay', target: 'course', url: null },
        ],
      }),
    ])
    expect(edges).toEqual([])
  })

  it('кнопкой можно вести только в разрешённые блоки и не в себя', () => {
    const values = targetsFor(funnel(), 'start').map((t) => t.value)
    expect(values).toEqual(['access', 'help'])
  })
})

describe('предпросмотр', () => {
  it('показывает разметку Telegram', () => {
    expect(previewHtml('<b>жирный</b> и <i>курсив</i>')).toBe('<b>жирный</b> и <i>курсив</i>')
  })

  it('подставляет примеры, неизвестное оставляет', () => {
    expect(fillExample('Привет, {name}! {нет}')).toBe('Привет, Анна! {нет}')
    expect(previewHtml('{name}, {unknown}')).toBe('Анна, {unknown}')
  })

  it.each([
    '<img src=x onerror=alert(1)>',
    '<script>alert(1)</script>',
    '<b onclick="alert(1)">x</b>',
    '<a href="javascript:alert(1)">x</a>',
  ])('не пропускает опасное: %s', (dangerous) => {
    const html = previewHtml(dangerous)
    expect(html).not.toMatch(/<(img|script|a href="javascript|b onclick)/)
  })

  it('разрешает только обычные ссылки', () => {
    expect(previewHtml('<a href="https://a.ru/?x=1&y=2">x</a>')).toContain('href="https://a.ru/?x=1&amp;y=2"')
    expect(previewHtml('5 &lt; 7')).toBe('5 &lt; 7')
    expect(previewHtml('<a href="https://a.ru">x</a>')).toContain('<a href="https://a.ru"')
  })
})

describe('подписи кнопок', () => {
  it('своя кнопка знает, в какой блок ведёт', () => {
    const { nodes } = toFlow([
      block('a', { buttons: [button('x', 'b'), button('y', 'c')] }),
      block('b', { title: 'Сообщение 2' }),
      block('c', { title: 'Сообщение 3' }),
    ])
    expect(nodes[0].data.leads).toEqual({ x: 'Сообщение 2', y: 'Сообщение 3' })
  })

  it('высота растёт с числом настоящих кнопок', () => {
    const few = block('a', { auto: [{ label: 'Т', target: null, hint: '', when: '', items: ['1'] }] })
    const many = block('a', {
      auto: [{ label: 'Т', target: null, hint: '', when: '', items: ['1', '2', '3', '4'] }],
    })
    expect(heightOf(many)).toBeGreaterThan(heightOf(few))
  })
})

import { topicFor } from '@/shared/guide/topics'
import { chainFlow, delayLabel, stepHeight } from './reminders'
import { describe as describeMoment, toValue } from '@/shared/ui/DateTimePicker'

describe('дата и время рассылки', () => {
  it('значение без часового пояса, как ждёт сервер', () => {
    expect(toValue('2026-11-10', 9, 5)).toBe('2026-11-10T09:05')
  })
  it('подпись по-русски', () => {
    expect(describeMoment('2026-11-10T10:00')).toMatch(/10 ноября.*10:00/)
    expect(describeMoment('мусор')).toBe('')
  })
})

describe('напоминания на холсте', () => {
  const step = (id: number, audience: string, hours: number, position = id) => ({
    id,
    audience,
    position,
    delay_minutes: hours * 60,
    is_active: true,
    reached: 0,
    failed: 0,
    retrying: 0,
    error: null,
    due: 0,
    block: block(`rem_${id}`, { system: false, buttons: [button('a', 'start'), button('b', null, 'stop')] }),
  })
  const data = {
    steps: [step(1, 'started', 72), step(2, 'started', 24), step(3, 'abandoned_pay', 2)],
    audiences: [
      { value: 'started', label: 'a', after: 'после запуска бота' },
      { value: 'abandoned_pay', label: 'b', after: 'после начала оплаты' },
      { value: 'not_joined:5', label: 'c', after: 'после покупки' },
    ],
    changes: 0,
    enabled: true,
    quiet_from: 22,
    quiet_to: 9,
  }

  it('шаги идут по времени отправки, а не по порядку создания', () => {
    const { nodes } = chainFlow(data)
    const first = nodes.find((n) => n.id === 'step:2')!
    const second = nodes.find((n) => n.id === 'step:1')!
    expect(first.position.x).toBeLessThan(second.position.x)
  })

  it('на стрелке время и точка отсчёта', () => {
    const { edges } = chainFlow(data)
    expect(edges.find((e) => e.target === 'step:2')!.label).toBe('через 1 день после запуска бота')
    expect(edges.find((e) => e.target === 'step:3')!.label).toBe('через 2 часа после начала оплаты')
  })

  it('в конце каждой цепочки кнопка добавления, и у пустой тоже', () => {
    const { nodes } = chainFlow({ ...data, steps: [] })
    expect(nodes.filter((n) => n.type === 'add')).toHaveLength(3)
  })

  it('ряды не наезжают, даже если кнопок много', () => {
    const many = step(9, 'started', 24)
    many.block = block('rem_9', {
      buttons: Array.from({ length: 8 }, (_, i) => button(`b${i}`, 'start')),
    })
    const { nodes } = chainFlow({ ...data, steps: [many] })
    const next = nodes.find((n) => n.id === 'start:abandoned_pay')!
    expect(next.position.y).toBeGreaterThan(stepHeight(many))
  })

  it('задержка словами', () => {
    expect(delayLabel(0)).toBe('сразу')
    expect(delayLabel(1)).toBe('через 1 минуту')
    expect(delayLabel(45)).toBe('через 45 минут')
    expect(delayLabel(90)).toBe('через 1 ч 30 мин')
    expect(delayLabel(3 * 60)).toBe('через 3 часа')
    expect(delayLabel(48 * 60)).toBe('через 2 дня')
    expect(delayLabel(30 * 60)).toBe('через 30 часов')
  })

  it('у крайних шагов нет стрелки за край цепочки', () => {
    const { nodes } = chainFlow(data)
    const ends = (id: string) => nodes.find((n) => n.id === id)!.data
    expect(ends('step:2')).toMatchObject({ first: true, last: false })
    expect(ends('step:1')).toMatchObject({ first: false, last: true })
    expect(ends('step:3')).toMatchObject({ first: true, last: true })
  })

  it('причина недоставки добавляет карточке высоты', () => {
    const fine = step(1, 'started', 24)
    expect(stepHeight({ ...fine, failed: 2, error: 'x' })).toBeGreaterThan(stepHeight(fine))
  })
})

describe('справка', () => {
  it('на вкладке напоминаний открывается про напоминания', () => {
    expect(topicFor('/funnel', '?sheet=reminders')?.title).toBe('Напоминания')
    expect(topicFor('/funnel')?.title).toBe('Сообщения бота')
  })
})
