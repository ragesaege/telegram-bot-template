/**
 * Выбор даты и времени отправки. Свой, а не браузерный: браузерный
 * выглядит по-разному в каждой системе, показывает «дд.мм.гггг --:--»
 * и не умеет запретить прошедшие дни.
 *
 * Значение — «2026-11-10T10:00» по времени бота, без часового пояса:
 * так его понимает сервер.
 */

import { CalendarClock, ChevronLeft, ChevronRight } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { cn } from '@/shared/lib/cn'
import { Button, POPUP } from '@/shared/ui/primitives'

const WEEKDAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
const HOURS = Array.from({ length: 24 }, (_, i) => i)
const MINUTES = [0, 15, 30, 45]

const pad = (n: number) => String(n).padStart(2, '0')
const isoDay = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`

function monthGrid(month: Date): Date[] {
  const first = new Date(month.getFullYear(), month.getMonth(), 1)
  const shift = (first.getDay() + 6) % 7
  return Array.from({ length: 42 }, (_, i) => new Date(month.getFullYear(), month.getMonth(), 1 - shift + i))
}

export function toValue(day: string, hour: number, minute: number) {
  return `${day}T${pad(hour)}:${pad(minute)}`
}

export function describe(value: string) {
  const moment = new Date(value)
  if (Number.isNaN(moment.getTime())) return ''
  const date = moment.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', weekday: 'short' })
  return `${date}, ${pad(moment.getHours())}:${pad(moment.getMinutes())}`
}

export function DateTimePicker({
  value,
  onChange,
  maxDays = 31,
  now = new Date(),
}: {
  value: string
  onChange: (value: string) => void
  maxDays?: number
  now?: Date
}) {
  const [open, setOpen] = useState(false)
  const [month, setMonth] = useState(() => (value ? new Date(value) : now))
  const box = useRef<HTMLDivElement>(null)

  const chosen = value ? new Date(value) : null
  const day = chosen ? isoDay(chosen) : ''
  const hour = chosen ? chosen.getHours() : 10
  const minute = chosen ? chosen.getMinutes() : 0

  const today = isoDay(now)
  const last = isoDay(new Date(now.getFullYear(), now.getMonth(), now.getDate() + maxDays))
  // Время в прошлом нельзя: сегодняшние часы раньше текущего гаснут
  const pastHour = (h: number) => day === today && h < now.getHours() + (now.getMinutes() >= 45 ? 1 : 0)
  const pastSlot = (h: number, m: number) =>
    day === today && (h < now.getHours() || (h === now.getHours() && m <= now.getMinutes()))

  useEffect(() => {
    if (!open) return
    const close = (event: MouseEvent) => {
      if (box.current && !box.current.contains(event.target as Node)) setOpen(false)
    }
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && setOpen(false)
    document.addEventListener('mousedown', close)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', close)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const set = (nextDay: string, h: number, m: number) => {
    // Выбрали сегодня, а час уже прошёл — ставим ближайший доступный
    if (nextDay === today && (h < now.getHours() || (h === now.getHours() && m <= now.getMinutes()))) {
      const next = new Date(now.getTime() + 60 * 60 * 1000)
      h = next.getHours()
      m = 0
      if (isoDay(next) !== today) nextDay = isoDay(next)
    }
    onChange(toValue(nextDay, h, m))
  }

  const quick = [
    { label: 'Через час', at: new Date(now.getTime() + 60 * 60 * 1000) },
    { label: 'Сегодня в 19:00', at: new Date(now.getFullYear(), now.getMonth(), now.getDate(), 19) },
    { label: 'Завтра в 10:00', at: new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 10) },
  ].filter((item) => item.at.getTime() > now.getTime() + 2 * 60 * 1000)

  return (
    <div ref={box} className="relative inline-block">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className={cn(
          'rounded-control flex min-w-[260px] items-center gap-2.5 border px-3 py-2.5 text-left text-sm',
          value ? 'border-accent bg-accent-soft text-ink' : 'border-line-strong bg-surface text-muted',
        )}
      >
        <CalendarClock size={17} className="text-accent shrink-0" />
        <span className="flex-1">{value ? describe(value) : 'Выберите дату и время'}</span>
      </button>

      {open ? (
        <div
          className={cn(
            POPUP,
            'top-full left-0 z-40 mt-2 flex w-[min(560px,calc(100vw-66px))] flex-col gap-3 p-4 sm:flex-row',
          )}
        >
          <div className="sm:w-[280px]">
            <div className="mb-2 flex items-center justify-between">
              <button
                type="button"
                onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1))}
                className="hover:bg-surface-2 rounded-control p-1.5"
                aria-label="Предыдущий месяц"
              >
                <ChevronLeft size={18} />
              </button>
              <div className="text-sm font-semibold capitalize">
                {month.toLocaleDateString('ru-RU', { month: 'long', year: 'numeric' }).replace(' г.', '')}
              </div>
              <button
                type="button"
                onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1))}
                className="hover:bg-surface-2 rounded-control p-1.5"
                aria-label="Следующий месяц"
              >
                <ChevronRight size={18} />
              </button>
            </div>
            <div className="grid grid-cols-7 gap-y-1 text-center">
              {WEEKDAYS.map((name) => (
                <div key={name} className="t-caption py-1">
                  {name}
                </div>
              ))}
              {monthGrid(month).map((d) => {
                const key = isoDay(d)
                const off = key < today || key > last
                return (
                  <button
                    key={key}
                    type="button"
                    disabled={off}
                    aria-label={key}
                    onClick={() => set(key, hour, minute)}
                    className={cn(
                      'h-9 rounded-control text-caption disabled:cursor-not-allowed disabled:opacity-30',
                      d.getMonth() !== month.getMonth() && 'text-muted',
                      key === day ? 'bg-accent text-white' : 'enabled:hover:bg-surface-2',
                      key === today && key !== day && 'ring-accent ring-1 ring-inset',
                    )}
                  >
                    {d.getDate()}
                  </button>
                )
              })}
            </div>
          </div>

          <div className="border-line flex flex-1 flex-col gap-3 sm:border-l sm:pl-4">
            <div>
              <div className="t-caption mb-1.5">Час</div>
              <div className="grid grid-cols-6 gap-1">
                {HOURS.map((h) => (
                  <button
                    key={h}
                    type="button"
                    disabled={!day || pastHour(h)}
                    onClick={() => set(day, h, minute)}
                    className={cn(
                      'h-8 rounded-control text-caption tabular-nums disabled:opacity-30',
                      h === hour && day ? 'bg-accent text-white' : 'bg-surface-2 enabled:hover:bg-line',
                    )}
                  >
                    {pad(h)}
                  </button>
                ))}
              </div>
            </div>
            <div>
              <div className="t-caption mb-1.5">Минуты</div>
              <div className="grid grid-cols-4 gap-1">
                {MINUTES.map((m) => (
                  <button
                    key={m}
                    type="button"
                    disabled={!day || pastSlot(hour, m)}
                    onClick={() => set(day, hour, m)}
                    className={cn(
                      'h-8 rounded-control text-caption tabular-nums disabled:opacity-30',
                      m === minute && day ? 'bg-accent text-white' : 'bg-surface-2 enabled:hover:bg-line',
                    )}
                  >
                    :{pad(m)}
                  </button>
                ))}
              </div>
            </div>
            {quick.length ? (
              <div>
                <div className="t-caption mb-1.5">Быстро</div>
                <div className="flex flex-wrap gap-1.5">
                  {quick.map((item) => (
                    <button
                      key={item.label}
                      type="button"
                      onClick={() => {
                        onChange(toValue(isoDay(item.at), item.at.getHours(), item.at.getMinutes() - (item.at.getMinutes() % 15)))
                        setOpen(false)
                      }}
                      className="border-line-strong hover:border-accent rounded-full border px-2.5 py-1 text-xs"
                    >
                      {item.label}
                    </button>
                  ))}
                </div>
              </div>
            ) : null}
            <Button variant="primary" className="mt-auto" disabled={!value} onClick={() => setOpen(false)}>
              Готово
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  )
}
