/**
 * Примитивы панели.
 *
 * Написаны в подходе shadcn: это не библиотека, а исходники, которыми мы
 * владеем. Варианты объявлены через cva, классы — Tailwind, внешний
 * className всегда побеждает внутренний за счёт cn(). Значит, компонент
 * можно подправить на месте, не заводя ради этого новый проп.
 *
 * Адаптив живёт здесь же, рядом с разметкой: `p-6 max-md:p-4`.
 */

import { cva, type VariantProps } from 'class-variance-authority'
import { Check, ChevronDown, ChevronRight, Download, HelpCircle, Search, X } from 'lucide-react'
import {
  Children,
  createContext,
  isValidElement,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type ReactElement,
  type ReactNode,
  useContext,
  useEffect,
  useRef,
  useState,
} from 'react'
import { createPortal } from 'react-dom'

import { cn } from '@/shared/lib/cn'
import { initial, num } from '@/shared/lib/format'

type Tone = 'neutral' | 'accent' | 'ok' | 'warn' | 'err'

// --- бейдж ---

const badge = cva(
  'inline-flex h-5 items-center rounded-badge px-[7px] text-xs leading-none font-medium whitespace-nowrap',
  {
    variants: {
      tone: {
        neutral: 'bg-surface-3 text-text-2',
        accent: 'bg-accent-soft text-accent',
        ok: 'bg-ok-bg text-ok',
        warn: 'bg-warn-bg text-warn',
        err: 'bg-err-bg text-err',
      },
    },
    defaultVariants: { tone: 'neutral' },
  },
)

export function Badge({
  children,
  tone,
  className,
}: {
  children: ReactNode
  tone?: Tone
  className?: string
}) {
  return <span className={cn(badge({ tone }), className)}>{children}</span>
}

// --- карточка ---

const card = cva('flex flex-col rounded-card border border-line bg-surface', {
  variants: {
    padded: { true: 'p-5 max-md:p-4', false: 'p-0' },
    interactive: {
      true: 'w-full text-left cursor-pointer transition hover:bg-surface-2',
      false: '',
    },
  },
  defaultVariants: { padded: true, interactive: false },
})

export function Card({
  children,
  padded = true,
  className,
  onClick,
  interactive = false,
}: {
  children: ReactNode
  padded?: boolean
  className?: string
  onClick?: () => void
  /** Кликабельная карточка становится кнопкой, а не div с обработчиком:
   *  иначе до неё не добраться с клавиатуры и не прочитать диктором. */
  interactive?: boolean
}) {
  const Tag = interactive ? 'button' : 'div'
  return (
    <Tag
      type={interactive ? 'button' : undefined}
      onClick={onClick}
      className={cn(card({ padded, interactive }), className)}
    >
      {children}
    </Tag>
  )
}

/** Подпись над полем или группой полей. Заголовки — роли t-heading и t-card. */
export function SectionLabel({ children }: { children: ReactNode }) {
  return <div className="text-caption font-medium">{children}</div>
}

// --- показатель ---

/** Плашка показателя: подпись, число, пояснение. */
export function StatTile({
  label,
  value,
  hint,
  tone,
  step,
  accent = false,
  className,
  onClick,
}: {
  label: string
  value: ReactNode
  hint?: string
  tone?: 'warn' | 'err'
  /** Номер шага перед подписью */
  step?: number
  /** Число цветом акцента: итог ряда */
  accent?: boolean
  className?: string
  /** Плитка со ссылкой ведёт в срез, который за ней стоит. Цифра, по
   *  которой нельзя провалиться, оставляет вопрос «а кто эти сорок семь». */
  onClick?: () => void
}) {
  const Tag = onClick ? 'button' : 'div'
  return (
    <Tag
      type={onClick ? 'button' : undefined}
      onClick={onClick}
      className={cn(
        'rounded-card bg-surface-2 flex min-w-0 flex-col items-start gap-1 p-4 text-left transition-colors',
        onClick && 'group hover:bg-surface-3',
        className,
      )}
    >
      <div className="text-text-2 group-hover:text-accent text-caption flex items-center gap-1 transition-colors">
        {step ? (
          <span className="bg-accent-soft text-accent-ink text-micro mr-0.5 flex size-[18px] shrink-0 items-center justify-center rounded-full font-semibold">
            {step}
          </span>
        ) : null}
        <span className="min-w-0">
          {label}
          {onClick ? (
            <ChevronRight
              size={14}
              strokeWidth={2}
              className="text-faint group-hover:text-accent ml-1 inline align-[-2px]"
            />
          ) : null}
        </span>
      </div>
      <div className={cn('t-num', accent && 'text-accent')}>{value}</div>
      {hint ? (
        <div className={cn('t-caption', tone === 'warn' && 'text-warn', tone === 'err' && 'text-err')}>
          {hint}
        </div>
      ) : null}
    </Tag>
  )
}

// --- строка, которая открывает объект ---

/** Нажатие по строке, но не по кнопке, ссылке или полю внутри неё. С
 *  клавиатуры строка открывается по Enter. */
export function rowAction(open?: () => void) {
  if (!open) return {}
  return {
    tabIndex: 0,
    onClick: (event: ReactMouseEvent) => {
      if (!(event.target as Element).closest('a, button, input, textarea, label, details')) open()
    },
    onKeyDown: (event: ReactKeyboardEvent) => {
      if (event.key === 'Enter' && event.target === event.currentTarget) open()
    },
  }
}

// --- таблица ---

type TableColumn = {
  label: string
  right?: boolean
  /** На телефоне это заголовок карточки: сверху и без подписи */
  primary?: boolean
}
type ColumnInput = string | TableColumn

const asColumn = (column: ColumnInput): TableColumn =>
  typeof column === 'string' ? { label: column } : column

const ColumnsContext = createContext<ColumnInput[]>([])
const CellIndexContext = createContext(0)

/**
 * На компьютере таблица, на телефоне те же строки столбиком: подписи
 * колонок ставятся рядом со значениями. Вбок листать не приходится,
 * а страницам не нужно описывать две разметки.
 */
export function Table({ children }: { children: ReactNode }) {
  const head = Children.toArray(children).find(
    (child): child is ReactElement<{ columns: ColumnInput[] }> =>
      isValidElement(child) && child.type === THead,
  )
  return (
    <ColumnsContext.Provider value={head?.props.columns ?? []}>
      {/* Таблица шире экрана прокручивается внутри своей рамки, а не
          тянет вбок всю страницу. */}
      <div className="border-line w-full overflow-x-auto border-t max-md:overflow-visible">
        <table className="w-full border-collapse max-md:block">{children}</table>
      </div>
    </ColumnsContext.Provider>
  )
}

export function THead({ columns }: { columns: ColumnInput[] }) {
  return (
    <thead className="max-md:hidden">
      <tr>
        {columns.map((column, i) => {
          const item = asColumn(column)
          return (
            <th
              key={i}
              className={cn(
                'border-line text-muted h-9 border-b px-2 text-xs font-medium whitespace-nowrap',
                item.right ? 'text-right' : 'text-left',
              )}
            >
              {item.label}
            </th>
          )
        })}
      </tr>
    </thead>
  )
}

export function TBody({ children }: { children: ReactNode }) {
  return <tbody className="max-md:flex max-md:flex-col">{children}</tbody>
}

export function TRow({ children, onClick }: { children: ReactNode; onClick?: () => void }) {
  return (
    <tr
      {...rowAction(onClick)}
      className={cn(
        'border-line-soft border-b md:h-[46px]',
        'max-md:flex max-md:flex-col max-md:py-3',
        onClick && 'hover:bg-row-hover cursor-pointer transition',
      )}
    >
      {Children.map(children, (child, index) => (
        <CellIndexContext.Provider value={index}>{child}</CellIndexContext.Provider>
      ))}
    </tr>
  )
}

export function TCell({
  children,
  muted = false,
  right = false,
  nowrap = false,
  stack = false,
}: {
  children: ReactNode
  muted?: boolean
  right?: boolean
  nowrap?: boolean
  /** На телефоне значение под подписью, на всю ширину: для полей ввода */
  stack?: boolean
}) {
  const columns = useContext(ColumnsContext)
  const index = useContext(CellIndexContext)
  const column = columns[index] === undefined ? undefined : asColumn(columns[index])
  const primary = Boolean(column?.primary)
  const label = primary ? '' : (column?.label ?? '')
  // Пустое значение на телефоне лишнее: карточка и так длинная
  const empty = children === null || children === false || children === undefined || children === '—'

  return (
    <td
      className={cn(
        'px-2 py-1.5 align-middle',
        'max-md:flex max-md:items-baseline max-md:justify-between max-md:gap-3 max-md:px-0 max-md:py-0.5',
        muted && 'text-muted',
        right && 'text-right',
        nowrap && 'whitespace-nowrap max-md:whitespace-normal',
        stack && 'max-md:flex-col max-md:items-stretch max-md:gap-1',
        primary && 'max-md:order-first max-md:pt-0 max-md:pb-1.5 max-md:text-base max-md:font-medium',
        empty && 'max-md:hidden',
      )}
    >
      {label ? <span className="t-caption hidden shrink-0 max-md:block">{label}</span> : null}
      <div className={cn('max-md:min-w-0', !primary && !stack && 'max-md:text-right')}>{children}</div>
    </td>
  )
}

// --- кнопка ---

const button = cva(
  'inline-flex items-center justify-center gap-1.5 rounded-control font-medium whitespace-nowrap transition disabled:opacity-45 disabled:cursor-not-allowed',
  {
    variants: {
      size: {
        md: 'h-[34px] px-3.5 text-caption max-md:min-h-11',
        /** В строке таблицы: обычная раздвигала бы строки */
        sm: 'h-7 px-2.5 text-xs max-md:min-h-9',
      },
      variant: {
        primary: 'bg-accent text-white border border-accent hover:bg-accent-hover',
        secondary: 'bg-surface text-ink border border-line-strong hover:bg-surface-2',
        ghost: 'bg-transparent text-accent border border-transparent hover:bg-accent-soft',
        danger: 'bg-surface text-err border border-line-strong hover:bg-err-bg',
        /** Действие строкой текста: «вернуть заводской», «← Рассылки» */
        link: 'h-auto px-0 text-accent underline-offset-2 hover:underline max-md:min-h-9',
      },
    },
    defaultVariants: { variant: 'secondary', size: 'md' },
  },
)

/** Ссылка с видом кнопки: переход остаётся ссылкой, вид общий. */
export function buttonClass(variant: VariantProps<typeof button>['variant'], className?: string) {
  return cn(button({ variant }), className)
}

export function Button({
  children,
  onClick,
  variant,
  size,
  disabled,
  type = 'button',
  className,
  title,
}: {
  children: ReactNode
  onClick?: () => void
  disabled?: boolean
  type?: 'button' | 'submit'
  className?: string
  /** Подсказка при наведении. Надпись на кнопке короткая по делу,
   *  а объяснение «что именно произойдёт» иногда нужно. */
  title?: string
} & VariantProps<typeof button>) {
  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled}
      title={title}
      className={cn(button({ variant, size }), className)}
    >
      {children}
    </button>
  )
}

/** Квадратная кнопка с одной иконкой. */
export const ICON_BUTTON =
  'text-text-2 hover:bg-nav-hover rounded-control relative flex size-[34px] items-center justify-center max-md:size-10'

/** Листалка под списком. Без pages известно только, есть ли страница дальше. */
export function Pager({
  page,
  pages,
  hasNext = pages !== undefined && page < pages,
  onPage,
}: {
  page: number
  pages?: number
  hasNext?: boolean
  onPage: (page: number) => void
}) {
  if (page <= 1 && !hasNext) return null
  return (
    <div className="mt-4 flex items-center justify-center gap-3">
      <Button disabled={page <= 1} onClick={() => onPage(page - 1)}>
        ← Назад
      </Button>
      <span className="t-caption">
        Страница {num(page)}
        {pages ? ` из ${num(pages)}` : ''}
      </span>
      <Button disabled={!hasNext} onClick={() => onPage(page + 1)}>
        Вперёд →
      </Button>
    </div>
  )
}

// --- всплывающее меню ---

/** Подложка списка, меню и календаря, раскрытых под кнопкой. */
export const POPUP = 'bg-surface text-ink shadow-pop rounded-card absolute z-30 p-1.5'

/** Пункт такого меню. */
export const MENU_ITEM =
  'hover:bg-surface-2 rounded-control text-caption flex w-full items-center gap-2 px-2.5 py-2 text-left max-md:min-h-11'

// --- поля ---

/** Рамка поля. Внутри Input или Textarea: своей рамки у них нет, чтобы она
 *  не двоилась, а подсветку при вводе показывает рамка. */
export function FieldBox({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div
      className={cn(
        'rounded-control border-line-strong bg-surface border px-3 py-2 transition-shadow',
        className,
      )}
    >
      {children}
    </div>
  )
}

/** Поиск над списком. */
export function SearchField({
  value,
  onChange,
  placeholder,
  className,
}: {
  value: string
  onChange: (value: string) => void
  placeholder: string
  className?: string
}) {
  return (
    <FieldBox className={cn('text-ink flex h-[34px] items-center gap-2 px-2.5 py-0 max-md:h-11', className)}>
      <Search size={15} strokeWidth={1.75} className="text-muted shrink-0" />
      <Input value={value} onChange={onChange} placeholder={placeholder} className="md:text-caption" />
      {value ? (
        <button
          type="button"
          onClick={() => onChange('')}
          title="Очистить"
          className="text-muted hover:text-ink shrink-0"
        >
          <X size={15} />
        </button>
      ) : null}
    </FieldBox>
  )
}

/** Вариант выбора с точкой: название и пояснение. Одинаковый name связывает
 *  варианты в группу. */
export function Option({
  name,
  on,
  title,
  text,
  onPick,
}: {
  name: string
  on: boolean
  title: string
  text?: string
  onPick: () => void
}) {
  return (
    <label
      className={cn(
        'rounded-control flex cursor-pointer items-start gap-2.5 border px-3 py-2.5',
        on ? 'border-accent bg-accent-soft' : 'border-line-strong bg-surface',
      )}
    >
      <input
        type="radio"
        name={name}
        className="accent-accent mt-0.5 size-4 shrink-0"
        checked={on}
        onChange={onPick}
      />
      <span className="min-w-0">
        <span className="t-label block">{title}</span>
        {text ? <span className="t-caption block">{text}</span> : null}
      </span>
    </label>
  )
}

export function Field({
  label,
  children,
  hint,
}: {
  label?: string
  children: ReactNode
  hint?: string
}) {
  return (
    <label className="flex flex-col gap-1.5">
      {label ? <SectionLabel>{label}</SectionLabel> : null}
      <FieldBox>{children}</FieldBox>
      {hint ? <span className="t-caption">{hint}</span> : null}
    </label>
  )
}

/** Поле ввода без рамки: рамку рисует Field, чтобы она не двоилась. */
export function Input({
  value,
  onChange,
  placeholder,
  type = 'text',
  inputMode,
  className,
}: {
  value: string
  onChange: (value: string) => void
  placeholder?: string
  type?: 'text' | 'number' | 'email'
  inputMode?: 'numeric' | 'decimal' | 'email'
  className?: string
}) {
  return (
    <input
      type={type}
      inputMode={inputMode}
      value={value}
      placeholder={placeholder}
      autoComplete="off"
      spellCheck={false}
      onChange={(e) => onChange(e.target.value)}
      className={cn('w-full border-0 bg-transparent outline-none', className)}
    />
  )
}

export function Textarea({
  value,
  onChange,
  rows = 4,
  mono = false,
  className,
}: {
  value: string
  onChange: (value: string) => void
  rows?: number
  mono?: boolean
  className?: string
}) {
  return (
    <textarea
      value={value}
      rows={rows}
      spellCheck={false}
      onChange={(e) => onChange(e.target.value)}
      className={cn(
        'w-full resize-y border-0 bg-transparent outline-none',
        mono && 'md:text-caption font-mono leading-6',
        className,
      )}
    />
  )
}

/**
 * Выпадающий список.
 *
 * Свой, а не системный. Системный рисует операционная система, и он
 * выпадает из оформления панели: своя рамка, свой шрифт, своя стрелка,
 * на каждой платформе разные.
 *
 * Доступность не потеряна: список открывается с клавиатуры, закрывается
 * по Escape и по нажатию вне себя.
 */
export function Select({
  value,
  onChange,
  options,
  className,
  placeholder = 'Выберите',
}: {
  value: string
  onChange: (value: string) => void
  options: { value: string; label: string }[]
  className?: string
  placeholder?: string
}) {
  const [open, setOpen] = useState(false)
  const holder = useRef<HTMLDivElement>(null)

  const current = options.find((option) => option.value === value)

  useEffect(() => {
    if (!open) return

    const onOutside = (e: MouseEvent) => {
      if (!holder.current?.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      // Закрываем список, а не окно, в котором он стоит
      e.stopPropagation()
      setOpen(false)
    }

    document.addEventListener('mousedown', onOutside)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onOutside)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  return (
    <div ref={holder} className={cn('relative', className)}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="listbox"
        aria-expanded={open}
        className={cn(
          'rounded-control border-line-strong bg-surface flex h-10 w-full items-center gap-2 border px-3 text-left text-sm outline-none transition max-md:min-h-11',
          'focus-visible:border-accent focus-visible:shadow-[0_0_0_3px_var(--color-accent-soft)]',
          open && 'border-accent shadow-[0_0_0_3px_var(--color-accent-soft)]',
        )}
      >
        <span className={cn('min-w-0 flex-1 truncate', !current && 'text-faint')}>
          {current?.label ?? placeholder}
        </span>
        <ChevronDown
          size={16}
          strokeWidth={1.75}
          className={cn('text-muted shrink-0 transition', open && 'rotate-180')}
        />
      </button>

      {open && (
        <div
          role="listbox"
          className={cn(POPUP, 'mt-1.5 max-h-72 w-full overflow-y-auto')}
        >
          {options.map((option) => (
            <button
              key={option.value}
              type="button"
              role="option"
              aria-selected={option.value === value}
              onClick={() => {
                onChange(option.value)
                setOpen(false)
              }}
              className={cn(MENU_ITEM, 'text-sm', option.value === value && 'font-semibold')}
            >
              <span className="min-w-0 flex-1">{option.label}</span>
              {option.value === value ? <Check size={15} className="text-accent shrink-0" /> : null}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

/** Переключатель. Кнопка, а не чекбокс: нам нужен свой вид, а
 *  перекрашенный системный чекбокс ведёт себя по-разному в браузерах. */
export function Toggle({
  on,
  onChange,
  label,
  busy = false,
}: {
  on: boolean
  onChange: (value: boolean) => void
  label?: string
  busy?: boolean
}) {
  return (
    <label className="flex cursor-pointer items-center gap-2">
      <button
        type="button"
        aria-pressed={on}
        disabled={busy}
        onClick={() => onChange(!on)}
        className={cn(
          'h-6 w-11 shrink-0 rounded-full p-0.5 transition',
          on ? 'bg-accent' : 'bg-line-strong',
          busy && 'opacity-50',
        )}
      >
        <span
          className={cn(
            'block h-5 w-5 rounded-full bg-white shadow-seg transition',
            on ? 'translate-x-5' : 'translate-x-0',
          )}
        />
      </button>
      {label ? <span className="t-body">{label}</span> : null}
    </label>
  )
}

// --- состояния ---

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="border-line flex flex-col items-center gap-1.5 border-t px-4 py-14 text-center">
      <div className="t-card">{title}</div>
      {hint ? <div className="t-caption max-w-prose">{hint}</div> : null}
    </div>
  )
}

export function Skeleton({ h = 52, w = '100%' }: { h?: number; w?: number | string }) {
  return (
    <div
      className="rounded-card bg-surface-3 animate-pulse"
      style={{ height: h, width: w }}
      aria-hidden
    />
  )
}

/** Сообщение об ошибке над содержимым. Не всплывашка: ошибку формы нужно
 *  видеть, пока её исправляешь. */
export function Notice({ children, tone = 'err' }: { children: ReactNode; tone?: 'err' | 'warn' }) {
  return (
    <div
      className={cn(
        'rounded-control text-caption px-3 py-2.5',
        tone === 'err' ? 'bg-err-bg text-err' : 'bg-warn-bg text-warn',
      )}
    >
      {children}
    </div>
  )
}

// --- фильтры ---

/**
 * Сегментный переключатель со счётчиками.
 *
 * Счётчик рядом с фильтром обязателен: фильтр без числа заставляет
 * щёлкать по всем подряд ради вопроса «а есть ли там вообще
 * что-нибудь».
 */
export function Chips({
  items,
  value,
  onChange,
  className,
}: {
  items: { value: string; label: string; count?: number }[]
  value: string
  onChange: (value: string) => void
  className?: string
}) {
  // На телефоне ряд прокручивается вбок: выбранный пункт подводим к середине,
  // иначе после перезагрузки страницы его не видно за краем.
  const row = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const box = row.current
    const chosen = box?.querySelector<HTMLElement>('[aria-pressed="true"]')
    if (box && chosen) {
      box.scrollLeft = chosen.offsetLeft - (box.clientWidth - chosen.offsetWidth) / 2
    }
  }, [value])

  return (
    <div
      ref={row}
      className={cn(
        'bg-surface-3 rounded-control relative mb-4 flex w-fit max-w-full gap-0.5 p-0.5 max-md:[scrollbar-width:none] max-md:overflow-x-auto md:flex-wrap',
        className,
      )}
    >
      {items.map((item) => {
        const active = item.value === value
        return (
          <button
            key={item.value}
            type="button"
            onClick={() => onChange(item.value)}
            title={item.label}
            aria-pressed={active}
            className={cn(
              'inline-flex h-[26px] max-w-full items-center gap-1.5 rounded-badge text-caption px-2.5 font-medium max-md:h-9 max-md:shrink-0',
              active ? 'bg-surface text-ink shadow-seg' : 'text-text-2 hover:text-ink',
            )}
          >
            <span className="truncate">{item.label}</span>
            {item.count !== undefined && (
              <span className="text-muted font-normal">{item.count}</span>
            )}
          </button>
        )
      })}
    </div>
  )
}

// --- строка над таблицей ---

/** Счётчик слева, действия справа. Отступ снизу задан здесь, а не на
 *  странице: иначе кнопки выгрузки прилипают к рамке таблицы. */
export function Toolbar({ left, right }: { left?: ReactNode; right?: ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
      <div className="t-caption max-md:w-full">{left}</div>
      {right ? <div className="flex flex-wrap gap-2">{right}</div> : null}
    </div>
  )
}

// --- список «свойство → значение» ---

export function Facts({ rows }: { rows: { label: string; value: ReactNode }[] }) {
  return (
    <dl className="flex flex-col">
      {rows.map((row) => (
        <div
          key={row.label}
          className="border-line-soft flex items-baseline justify-between gap-3 border-t py-2 last:pb-0"
        >
          <dt className="text-muted shrink-0">{row.label}</dt>
          <dd className="min-w-0 text-right font-medium [overflow-wrap:anywhere]">{row.value}</dd>
        </div>
      ))}
    </dl>
  )
}

// --- клиент ---

/** Кружок с буквой: в списке из сорока строк глаз цепляется за него, а не
 *  перечитывает имена подряд. */
export function Avatar({ name, big = false }: { name: string; big?: boolean }) {
  return (
    <span
      className={cn(
        'bg-accent-soft text-accent-ink flex shrink-0 items-center justify-center rounded-full font-semibold',
        big ? 'size-12 text-lg' : 'size-[30px] text-xs',
      )}
    >
      {initial(name)}
    </span>
  )
}

/** Кружок, имя и подпись под ним: одинаково во всех списках. Не ссылка —
 *  карточку открывает вся строка. */
export function ClientChip({ name, caption }: { name: string; caption?: ReactNode }) {
  return (
    <div className="flex min-w-0 items-center gap-3">
      <Avatar name={name} />
      <div className="min-w-0">
        <div className="text-ink font-medium">{name}</div>
        {caption ? <div className="t-caption">{caption}</div> : null}
      </div>
    </div>
  )
}

// --- просмотр картинки ---

/** Картинка поверх панели: закрывается крестиком, по Esc или нажатием мимо. */
export function ImageViewer({
  src,
  alt,
  fileName,
  onClose,
}: {
  src: string
  alt: string
  /** Имя файла для кнопки «Скачать» */
  fileName: string
  onClose: () => void
}) {
  const closer = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const back = document.activeElement as HTMLElement | null
    closer.current?.focus()
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      window.removeEventListener('keydown', onKey)
      document.body.style.overflow = overflow
      back?.focus()
    }
  }, [onClose])

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={alt}
      onClick={onClose}
      className="bg-scrim-strong fixed inset-0 z-[100] flex flex-col items-center justify-center gap-4 p-4"
    >
      {/* Белая подложка: у QR-кода прозрачный фон, на тёмном он не читается */}
      <img
        src={src}
        alt={alt}
        onClick={(event) => event.stopPropagation()}
        className="rounded-card max-h-[75dvh] w-full max-w-[420px] bg-white object-contain p-4"
      />
      <a
        href={src}
        download={fileName}
        onClick={(event) => event.stopPropagation()}
        className={buttonClass('secondary')}
      >
        <Download size={15} strokeWidth={1.75} /> Скачать
      </a>
      <button
        ref={closer}
        type="button"
        onClick={onClose}
        aria-label="Закрыть"
        className="absolute top-4 right-4 flex size-11 items-center justify-center rounded-full bg-white/10 text-white transition hover:bg-white/20"
      >
        <X size={22} />
      </button>
    </div>,
    document.body,
  )
}

// --- подсказка по оформлению ---

/**
 * Что Telegram понимает в тексте бота.
 *
 * Стоит рядом с каждым полем, текст которого уходит человеку в чат.
 * Не ссылка на справку: короткий список тегов проще держать перед
 * глазами, чем искать в другом окне.
 *
 * Список ровно тот, что принимает app/services/markup.py. Сломанную
 * разметку панель всё равно не даст сохранить — но лучше, чтобы до
 * ошибки не доходило.
 */
const FORMAT_ROWS: [string, ReactNode][] = [
  ['<b>текст</b>', <b>жирный</b>],
  ['<i>текст</i>', <i>курсив</i>],
  ['<u>текст</u>', <u>подчёркнутый</u>],
  ['<s>текст</s>', <s>зачёркнутый</s>],
  ['<code>текст</code>', 'копируется по нажатию'],
  [
    '<a href="https://…">текст</a>',
    <span className="text-accent underline">ссылка</span>,
  ],
  [
    '<blockquote>текст</blockquote>',
    <span className="border-line-strong border-l-2 pl-2">цитата</span>,
  ],
  [
    '<tg-spoiler>текст</tg-spoiler>',
    <span className="bg-line-strong text-line-strong rounded px-1">скрытый</span>,
  ],
]

/**
 * Как оформить текст — свёрнутой строкой, разворачивается по нажатию.
 *
 * Здесь полный список тегов и пояснение, что делать со знаком «меньше»
 * в тексте. Свёрнут, потому что полей на странице бывает много.
 */
export function FormatHint() {
  return (
    <details className="group text-caption">
      <summary className="text-accent flex cursor-pointer list-none items-center gap-1.5 [&::-webkit-details-marker]:hidden">
        <HelpCircle size={15} className="shrink-0" />
        <span className="underline-offset-2 group-open:underline hover:underline">
          Как оформить текст
        </span>
        <span className="text-muted">— жирный, курсив, ссылки</span>
      </summary>

      <div className="border-line bg-surface rounded-card mt-2 flex flex-col gap-3 border p-4">
        <p className="text-ink">
          Бот понимает разметку Telegram — обычный текст со специальными тегами
          вокруг нужных слов.
        </p>

        <table className="w-full border-collapse">
          <tbody>
            {FORMAT_ROWS.map(([code, result]) => (
              <tr key={code} className="border-line border-t first:border-t-0">
                <td className="py-1.5 pr-4 align-top">
                  <code className="bg-surface-2 rounded px-1.5 py-0.5 font-mono text-xs whitespace-nowrap">
                    {code}
                  </code>
                </td>
                <td className="text-ink py-1.5 align-top">{result}</td>
              </tr>
            ))}
          </tbody>
        </table>

        <p className="text-ink">
          <b>Абзац</b> — просто перенос строки (Enter), тег не нужен.{' '}
          <b>Эмодзи</b> вставляются как обычно.
        </p>
        <p className="text-ink">
          <b>Частая ошибка:</b> незакрытый тег или одинокий символ{' '}
          <code className="bg-surface-2 rounded px-1">&lt;</code> в тексте. Панель
          такое не сохранит и покажет строку с ошибкой. Нужен знак «меньше» —
          пишите <code className="bg-surface-2 rounded px-1">&amp;lt;</code>.
        </p>
        <p className="text-muted">
          Если ошибка всё же прошла, бот отправит сообщение простым текстом без
          оформления, а не потеряет его.
        </p>
      </div>
    </details>
  )
}
