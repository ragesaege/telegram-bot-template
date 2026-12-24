/**
 * Выбор диапазона дат: кнопка и календарь под ней.
 *
 * Первый щелчок — начало, второй — конец (порядок не важен: даты
 * меняются местами сами). «Подтвердить» отдаёт диапазон наружу; до этого
 * отчёт не пересчитывается, чтобы он не дёргался на каждом щелчке.
 * Неделя с понедельника, как принято у нас.
 */

import { CalendarDays, ChevronLeft, ChevronRight, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { cn } from '@/shared/lib/cn'
import { Button, POPUP } from '@/shared/ui/primitives'

export interface Range {
  from: string // YYYY-MM-DD
  to: string
}

const WEEKDAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']

/** Дата в YYYY-MM-DD по местному времени, без сдвига в UTC */
const iso = (day: Date) =>
  `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`

const short = (value: string) => {
  const [year, month, day] = value.split('-')
  return `${day}.${month}.${year.slice(2)}`
}

/** Шесть недель месяца, с хвостами соседних — сетка всегда одной высоты */
function monthGrid(month: Date): Date[] {
  const first = new Date(month.getFullYear(), month.getMonth(), 1)
  const shift = (first.getDay() + 6) % 7 // понедельник — 0
  return Array.from(
    { length: 42 },
    (_, i) => new Date(month.getFullYear(), month.getMonth(), 1 - shift + i),
  )
}

export function DateRangePicker({
  value,
  onChange,
}: {
  value: Range | null
  onChange: (range: Range | null) => void
}) {
  const [open, setOpen] = useState(false)
  const [month, setMonth] = useState(() => new Date())
  const [start, setStart] = useState<string | null>(value?.from ?? null)
  const [end, setEnd] = useState<string | null>(value?.to ?? null)
  const box = useRef<HTMLDivElement>(null)

  // Открыли — показываем выбранное, иначе текущий месяц
  useEffect(() => {
    if (!open) return
    setStart(value?.from ?? null)
    setEnd(value?.to ?? null)
    setMonth(value ? new Date(`${value.from}T00:00`) : new Date())
  }, [open, value])

  // Щелчок мимо и Escape закрывают без изменений
  useEffect(() => {
    if (!open) return
    const onClick = (event: MouseEvent) => {
      if (box.current && !box.current.contains(event.target as Node)) setOpen(false)
    }
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && setOpen(false)
    document.addEventListener('mousedown', onClick)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onClick)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const pick = (day: string) => {
    if (!start || end) {
      setStart(day)
      setEnd(null)
    } else if (day < start) {
      setEnd(start)
      setStart(day)
    } else {
      setEnd(day)
    }
  }

  const confirm = () => {
    if (!start) return
    onChange({ from: start, to: end ?? start })
    setOpen(false)
  }

  const today = iso(new Date())
  const low = start
  const high = end ?? start

  return (
    <div ref={box} className="relative">
      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className={cn(
            'rounded-control inline-flex h-[30px] items-center gap-2 border px-3 text-caption font-medium whitespace-nowrap max-md:h-10',
            value
              ? 'border-accent text-accent-ink bg-surface'
              : 'border-line-strong bg-surface text-ink hover:bg-surface-2',
          )}
        >
          {value
            ? value.from === value.to
              ? short(value.from)
              : `${short(value.from)} — ${short(value.to)}`
            : 'Выбрать диапазон'}
          <CalendarDays size={15} strokeWidth={1.75} />
        </button>
        {value && (
          <button
            type="button"
            onClick={() => onChange(null)}
            title="Сбросить даты"
            className="text-muted hover:text-ink rounded-full p-1"
          >
            <X size={15} />
          </button>
        )}
      </div>

      {open && (
        <div className={cn(POPUP, 'top-full left-0 mt-2 w-[300px] p-3')}>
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
            {monthGrid(month).map((day) => {
              const key = iso(day)
              const outside = day.getMonth() !== month.getMonth()
              const edge = key === low || key === high
              const inside = !!low && !!high && key > low && key < high
              return (
                <button
                  key={key}
                  type="button"
                  onClick={() => pick(key)}
                  className={cn(
                    'h-9 rounded-control text-caption',
                    outside && 'text-muted',
                    inside && 'bg-accent-soft rounded-none',
                    edge ? 'bg-accent text-white' : 'hover:bg-surface-2',
                    key === today && !edge && 'ring-accent ring-1 ring-inset',
                  )}
                >
                  {day.getDate()}
                </button>
              )
            })}
          </div>

          <Button variant="primary" className="mt-3 w-full" disabled={!start} onClick={confirm}>
            Подтвердить
          </Button>
        </div>
      )}
    </div>
  )
}
