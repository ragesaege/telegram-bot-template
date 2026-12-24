/** Сводка: всё ли готово к продажам и где теряются люди. */

import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Navigate, useNavigate } from 'react-router-dom'

import { cn } from '@/shared/lib/cn'
import { api } from '@/shared/api/client'
import { DateRangePicker, type Range } from '@/shared/ui/DateRange'
import { num, percent, rub } from '@/shared/lib/format'
import { useMe } from '@/shared/lib/me'
import { useOnboarding, type Onboarding } from '@/shared/lib/onboarding'
import {
  Badge,
  Button,
  Card,
  Chips,
  Skeleton,
  StatTile,
  Table,
  TBody,
  TCell,
  THead,
  TRow,
} from '@/shared/ui/primitives'
import { PageHeader } from '@/widgets/Layout'

interface OverviewData {
  warnings: { level: string; text: string; link: string; action: string }[]
  journey: Journey
  branches: { title: string; hint: string; value: number; segment: string | null; share: number }[]
  arrivals: { title: string; code: string; started: number; paid: number }[]
  daily: { step: 'day' | 'week'; points: { date: string; came: number; paid: number }[] }
  totals: { users: number; opened: number; buyers: number }
  periods: { key: string; title: string }[]
  products: {
    id: number
    code: string
    title: string
    grants_labels: string[]
    price_label: string
    is_active: boolean
    sales: number
  }[]
}

// Сетки резиновые: auto-fit с минимальной шириной сам решает, сколько
// колонок поместится. Жёсткие три колонки на планшете давали столбики,
// в которых число переносилось на вторую строку.
const TILES = 'grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(200px,1fr))]'

// Мастер открывается вместо сводки один раз за загрузку панели. Дальше
// пункт меню «Сводка» ведёт на сводку, даже если настройка не закончена.
let wizardOffered = false

export function OverviewPage() {
  const isOwner = useMe()?.is_owner ?? false
  const setup = useOnboarding({ enabled: isOwner })
  const unfinished = setup.data && !setup.data.finished ? setup.data : null
  const [first] = useState(() => !wizardOffered)
  useEffect(() => {
    wizardOffered = true
  }, [])

  if (isOwner && first) {
    if (setup.isLoading) return <Skeleton h={320} />
    if (unfinished && !unfinished.later) return <Navigate to="/start" replace />
  }
  return <Overview unfinished={unfinished} />
}

function Overview({ unfinished }: { unfinished: Onboarding | null }) {
  const navigate = useNavigate()
  const [period, setPeriod] = useState('30')
  const [range, setRange] = useState<Range | null>(null)

  // Диапазон важнее кнопки: выбрали даты — считаем по ним
  const query = range
    ? `date_from=${range.from}&date_to=${range.to}`
    : `period=${period}`

  const { data, isLoading } = useQuery({
    queryKey: ['overview', query],
    queryFn: () => api.get<OverviewData>(`/overview?${query}`),
  })

  if (isLoading || !data) {
    return (
      <>
        <PageHeader title="Сводка" />
        <div className={TILES}>
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} h={104} />
          ))}
        </div>
      </>
    )
  }

  return (
    <>
      <PageHeader
        title="Сводка"
        subtitle={`Всего в боте ${num(data.totals.users)}, открыли тариф ${num(
          data.totals.opened,
        )}, купили ${num(data.totals.buyers)}.`}
      />

      {unfinished ? (
        <div className="bg-accent-soft rounded-control mb-6 flex flex-wrap items-center gap-3 px-4 py-2.5 text-caption">
          <span className="min-w-0 flex-1">
            <b>Бот настроен не до конца.</b> Готово {unfinished.steps.filter((s) => s.done).length}{' '}
            из {unfinished.steps.length} шагов.
          </span>
          <Button variant="primary" onClick={() => navigate('/start')}>
            Продолжить
          </Button>
        </div>
      ) : null}

      {/* Период — первое, что видно под заголовком: все цифры ниже
          посчитаны за него, и читать их, не зная периода, нельзя.
          Выбранный диапазон важнее кнопок: выбрали даты — ни одна
          кнопка не горит, нажали кнопку — диапазон сброшен. */}
      <div className="mb-6 flex flex-wrap items-start gap-x-2">
        <Chips
          items={data.periods.map((item) => ({ value: item.key, label: item.title }))}
          value={range ? '' : period}
          onChange={(value) => {
            setRange(null)
            setPeriod(value)
          }}
        />
        <DateRangePicker value={range} onChange={setRange} />
      </div>

      {/* Незакрытые вопросы — сверху и до всех цифр: курс без канала
          или неопубликованная оферта стоят всех продаж сразу, и узнавать
          о них из жалобы нельзя. */}
      {data.warnings.length > 0 && (
        <div className="mb-8 flex flex-col gap-2">
          {data.warnings.map((item, i) => (
            <div
              key={i}
              className={`rounded-control flex flex-wrap items-center gap-3 py-2 pr-2 pl-3.5 text-caption ${
                item.level === 'danger'
                  ? 'bg-err-bg text-err'
                  : item.level === 'warning'
                    ? 'bg-warn-bg text-warn'
                    : 'bg-surface-2 text-text-2'
              }`}
            >
              <span className="min-w-0 flex-1">{item.text}</span>
              <Button onClick={() => navigate(item.link)}>{item.action}</Button>
            </div>
          ))}
        </div>
      )}

      <h2 className="t-heading">Путь клиента</h2>
      <div className="t-caption mt-1">
        Что люди делали за период: от входа в бота до оплаты и вступления в каналы. Нажмите
        на шаг, чтобы открыть список людей.
      </div>
      <JourneyView journey={data.journey} onOpen={(segment) => navigate(`/users?segment=${segment}`)} />

      {/* Ветки: куда делись не дошедшие. В одну линию с воронкой они
          не встают — это развилки, а не шаги, — но без них непонятно,
          где осели люди. */}
      <div className={`${TILES} mb-8`}>
        {data.branches.map((item) => (
          <StatTile
            key={item.title}
            label={item.title}
            value={num(item.value)}
            hint={`${percent(item.share)} от всех · ${item.hint}`}
            tone={item.segment === 'blocked' && item.value > 0 ? 'warn' : undefined}
            onClick={
              item.segment ? () => navigate(`/users?segment=${item.segment}`) : undefined
            }
          />
        ))}
      </div>

      {/* Столбики по дням. Цифры воронки отвечают «сколько всего»,
          а этот ряд — «когда именно», и только он показывает вчерашний
          провал до того, как он станет месячным. */}
      <h2 className="t-heading">{data.daily.step === 'week' ? 'По неделям' : 'По дням'}</h2>
      <div className="t-caption mt-1">
        Сколько новых людей пришло в бот и сколько было покупок
        {data.daily.step === 'week' ? ' за каждую неделю' : ' в каждый день'}. Наведите
        на столбик — появятся цифры.
      </div>
      <div className="mt-3 mb-8">
        <DailyChart points={data.daily.points} weekly={data.daily.step === 'week'} />
      </div>

      {/* Откуда пришли. Денег здесь нет намеренно: по платежам источник
          правды — кабинет ЮKassa, и вторая касса в панели только даёт
          повод сверять одно с другим вместо работы. */}
      <h2 className="t-heading">Откуда пришли</h2>
      <div className="mt-3 mb-8">
        {data.arrivals.length === 0 ? (
          <div className="t-caption">За период никто не пришёл.</div>
        ) : (
          <Table>
            <THead
              columns={[
                { label: 'Метка', primary: true },
                { label: 'Пришли', right: true },
                { label: 'Купили', right: true },
                { label: 'Конверсия', right: true },
              ]}
            />
            <TBody>
              {data.arrivals.map((row) => (
                <TRow
                  key={row.code || 'direct'}
                  onClick={row.code ? () => navigate('/sources') : undefined}
                >
                  <TCell>
                    {row.title}
                    {row.code ? <span className="t-caption block">{row.code}</span> : null}
                  </TCell>
                  <TCell right>{num(row.started)}</TCell>
                  <TCell right>{num(row.paid)}</TCell>
                  <TCell right nowrap>
                    {row.started
                      ? percent((row.paid * 100) / row.started)
                      : '—'}
                  </TCell>
                </TRow>
              ))}
            </TBody>
          </Table>
        )}
      </div>

      <h2 className="t-heading">Что сейчас продаётся</h2>
      <div className="mt-3 flex flex-col gap-3">
        <Table>
          <THead
            columns={[
              { label: 'Тариф', primary: true },
              'Что открывает',
              { label: 'Цена', right: true },
              { label: 'Продаж', right: true },
              'В боте',
            ]}
          />
          <TBody>
            {data.products.map((product) => (
              <TRow key={product.id} onClick={() => navigate('/products')}>
                <TCell>{product.title}</TCell>
                <TCell muted>{product.grants_labels.join(', ')}</TCell>
                <TCell right nowrap>
                  {product.price_label}
                </TCell>
                <TCell right>{num(product.sales)}</TCell>
                <TCell nowrap>
                  {product.is_active ? (
                    <Badge tone="ok">продаётся</Badge>
                  ) : (
                    <Badge>снят с продажи</Badge>
                  )}
                </TCell>
              </TRow>
            ))}
          </TBody>
        </Table>
        <div>
          <Button onClick={() => navigate('/products')}>Изменить тарифы</Button>
        </div>
      </div>

    </>
  )
}


const CAME = 'var(--color-chart-1)'
const PAID = 'var(--color-chart-2)'

const dayLabel = (iso: string) => {
  const [, month, day] = iso.split('-')
  return `${day}.${month}`
}

/**
 * Столбики по дням: пришли и купили рядом, одна шкала — оба ряда в людях.
 *
 * Рисуется в настоящих пикселях по ширине блока (ResizeObserver), а не
 * растягивается через viewBox: иначе на широком экране подписи вырастают
 * до заголовков. Даты — под каждым днём, пока помещаются; иначе через
 * равный шаг, первый и последний подписаны всегда.
 */
function DailyChart({
  points,
  weekly,
}: {
  points: { date: string; came: number; paid: number }[]
  weekly: boolean
}) {
  const box = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(720)
  const [hover, setHover] = useState<number | null>(null)

  useEffect(() => {
    if (!box.current) return
    const observer = new ResizeObserver(([entry]) =>
      setWidth(Math.max(280, entry.contentRect.width)),
    )
    observer.observe(box.current)
    return () => observer.disconnect()
  }, [])

  const came = points.reduce((sum, p) => sum + p.came, 0)
  const paid = points.reduce((sum, p) => sum + p.paid, 0)
  const peak = Math.max(0, ...points.map((p) => Math.max(p.came, p.paid)))
  // Целые деления: людей не бывает полтора
  const stepY = Math.max(1, Math.ceil(peak / 4))
  const top = Math.max(stepY * 4, 1)
  const ticks = Array.from({ length: Math.floor(top / stepY) + 1 }, (_, i) => i * stepY)

  const height = 240
  const left = 32
  const right = 8
  const topPad = 18
  const bottom = 28
  const plotW = width - left - right
  const plotH = height - topPad - bottom
  const slot = plotW / Math.max(1, points.length)
  const bar = Math.max(3, Math.min(18, (slot - 6) / 2))
  const y = (v: number) => topPad + plotH - (v / top) * plotH
  const every = Math.max(1, Math.ceil(44 / slot))

  const active = hover !== null ? points[hover] : null
  const tipX = hover !== null ? left + hover * slot + slot / 2 : 0

  return (
    <Card>
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-caption">
        <span className="flex items-center gap-1.5">
          <span className="inline-block size-2.5 rounded-sm" style={{ background: CAME }} />
          Пришли в бот <b className="tabular-nums">{came}</b>
        </span>
        <span className="flex items-center gap-1.5">
          <span className="inline-block size-2.5 rounded-sm" style={{ background: PAID }} />
          Купили <b className="tabular-nums">{paid}</b>
        </span>
      </div>

      <div ref={box} className="relative mt-3" onMouseLeave={() => setHover(null)}>
        {peak === 0 ? (
          <div className="t-caption flex h-[120px] items-center justify-center">
            За период никто не пришёл
          </div>
        ) : (
          <svg width={width} height={height} className="block">
            {ticks.map((tick) => (
              <g key={tick}>
                <line
                  x1={left}
                  x2={width - right}
                  y1={y(tick)}
                  y2={y(tick)}
                  stroke="var(--color-line)"
                  strokeDasharray={tick === 0 ? undefined : '3 4'}
                />
                <text
                  x={left - 8}
                  y={y(tick) + 4}
                  textAnchor="end"
                  className="text-micro"
                  fill="var(--color-faint)"
                >
                  {tick}
                </text>
              </g>
            ))}
            {points.map((point, i) => {
              const x = left + i * slot + slot / 2
              const labelled = i === 0 || i === points.length - 1 || i % every === 0
              // Последнюю подпись не ставим впритык к предпоследней
              const crowded =
                i !== points.length - 1 &&
                points.length - 1 - i < every &&
                i % every === 0 &&
                i !== 0
              return (
                <g key={point.date} onMouseEnter={() => setHover(i)}>
                  <rect
                    x={left + i * slot}
                    y={topPad - 8}
                    width={slot}
                    height={plotH + 8}
                    rx={4}
                    fill={hover === i ? 'var(--color-surface-2)' : 'transparent'}
                  />
                  {point.came > 0 && (
                    <>
                      <rect
                        x={x - bar - 1}
                        y={y(point.came)}
                        width={bar}
                        height={y(0) - y(point.came)}
                        rx={Math.min(4, bar / 2)}
                        fill={CAME}
                      />
                      {slot >= 22 && (
                        <text
                          x={x - bar / 2 - 1}
                          y={y(point.came) - 4}
                          textAnchor="middle"
                          className="text-micro"
                          fill="var(--color-muted)"
                        >
                          {point.came}
                        </text>
                      )}
                    </>
                  )}
                  {point.paid > 0 && (
                    <>
                      <rect
                        x={x + 1}
                        y={y(point.paid)}
                        width={bar}
                        height={y(0) - y(point.paid)}
                        rx={Math.min(4, bar / 2)}
                        fill={PAID}
                      />
                      {slot >= 22 && (
                        <text
                          x={x + bar / 2 + 1}
                          y={y(point.paid) - 4}
                          textAnchor="middle"
                          className="text-micro"
                          fill="var(--color-muted)"
                        >
                          {point.paid}
                        </text>
                      )}
                    </>
                  )}
                  {labelled && !crowded && (
                    <text
                      x={Math.min(x, width - 16)}
                      y={height - 8}
                      textAnchor="middle"
                      className="text-micro"
                      fill="var(--color-muted)"
                    >
                      {dayLabel(point.date)}
                    </text>
                  )}
                </g>
              )
            })}
          </svg>
        )}

        {active && (
          <div
            className="bg-surface shadow-pop pointer-events-none absolute top-0 z-10 w-max -translate-x-1/2 rounded-control px-3 py-2 text-xs"
            style={{ left: Math.min(Math.max(tipX, 90), width - 90) }}
          >
            <div className="text-ink font-medium">{fullDay(active.date, weekly)}</div>
            <div className="mt-1 flex items-center gap-1.5">
              <span className="inline-block size-2 rounded-sm" style={{ background: CAME }} />{' '}
              Пришли: <b>{active.came}</b>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="inline-block size-2 rounded-sm" style={{ background: PAID }} />{' '}
              Купили: <b>{active.paid}</b>
            </div>
          </div>
        )}
      </div>
    </Card>
  )
}

/** «Чт, 25 сентября» или «неделя с 22 сентября» */
function fullDay(iso: string, weekly: boolean): string {
  const day = new Date(`${iso}T12:00`)
  const text = day.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' })
  if (weekly) return `Неделя с ${text}`
  const weekday = day.toLocaleDateString('ru-RU', { weekday: 'short' })
  return `${weekday.charAt(0).toUpperCase()}${weekday.slice(1)}, ${text}`
}

interface Journey {
  steps: {
    key: string
    title: string
    hint: string
    value: number
    segment: string | null
    share_of_previous: number | null
  }[]
  conversion: number
  tariffs: { title: string; buyers: number; amount: number; includes: string[] }[]
  access: {
    title: string
    kind: string
    got: number
    used: number | null
    missing: number | null
    segment: string | null
  }[]
}

function JourneyView({ journey, onOpen }: { journey: Journey; onOpen: (segment: string) => void }) {
  return (
    <div className="mt-3 mb-8 flex flex-col gap-4">
      <div className="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(150px,1fr))]">
        {journey.steps.map((step, index) => (
          <StatTile
            key={step.key}
            step={index + 1}
            label={step.title}
            value={num(step.value)}
            hint={
              step.share_of_previous === null
                ? step.hint
                : `${percent(step.share_of_previous)} от шага ${index}`
            }
            onClick={step.segment ? () => step.segment && onOpen(step.segment) : undefined}
          />
        ))}
        <StatTile
          accent
          label="Сквозная конверсия"
          value={percent(journey.conversion)}
          hint="от входа до оплаты"
          className="max-md:col-span-full"
        />
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card>
          <div className="t-card">Что купили</div>
          <div className="t-caption">Каждый тариф и что в него входит</div>
          {journey.tariffs.length === 0 ? (
            <div className="t-caption mt-3">За период покупок не было.</div>
          ) : (
            <div className="mt-3 flex flex-col gap-3">
              {journey.tariffs.map((tariff) => (
                <div key={tariff.title} className="border-line-soft border-t pt-3 first:border-t-0 first:pt-0">
                  <div className="flex items-baseline gap-2">
                    <div className="min-w-0 flex-1 truncate t-label">{tariff.title}</div>
                    <div className="text-sm font-semibold tabular-nums">{num(tariff.buyers)}</div>
                    <div className="t-caption tabular-nums">
                      {rub(tariff.amount)}
                    </div>
                  </div>
                  <div className="mt-1.5 flex flex-wrap gap-1">
                    {tariff.includes.map((item) => (
                      <Badge key={item} className="h-auto min-h-5 py-0.5 leading-4 whitespace-normal [overflow-wrap:anywhere]">
                        {item}
                      </Badge>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </Card>

        <Card>
          <div className="t-card">Получили доступ</div>
          <div className="t-caption">
            Сколько получили доступ за период и сколько вступили. Строка «не вошли» — на сейчас, по всем клиентам
          </div>
          {journey.access.length === 0 ? (
            <div className="t-caption mt-3">За период доступов не выдавали.</div>
          ) : (
            <div className="mt-3 flex flex-col gap-3">
              {journey.access.map((item) => {
                const share = item.used !== null && item.got ? Math.round((item.used / item.got) * 100) : null
                return (
                  <div key={item.title}>
                    <div className="flex items-baseline gap-2 text-sm">
                      <div className="min-w-0 flex-1 truncate">{item.title}</div>
                      <div className="tabular-nums">
                        {item.used !== null ? (
                          <>
                            <b>{num(item.used)}</b> вступили из {num(item.got)}
                          </>
                        ) : (
                          <>
                            <b>{num(item.got)}</b> получили
                          </>
                        )}
                      </div>
                    </div>
                    {share !== null ? (
                      <div className="bg-surface-3 mt-1.5 h-1.5 overflow-hidden rounded-full">
                        <div className="bg-accent h-full rounded-full" style={{ width: `${Math.min(100, share)}%` }} />
                      </div>
                    ) : null}
                    {item.missing !== null && item.segment ? (
                      <Button
                        variant="link"
                        size="sm"
                        onClick={() => item.segment && onOpen(item.segment)}
                        className={cn('mt-1.5 max-md:mt-0', item.missing > 0 ? 'text-err' : 'text-ok font-normal')}
                      >
                        {item.missing > 0
                          ? `${num(item.missing)} с доступом ещё не вошли в канал →`
                          : 'Все, у кого есть доступ, в канале'}
                      </Button>
                    ) : null}
                  </div>
                )
              })}
            </div>
          )}
        </Card>
      </div>
    </div>
  )
}
