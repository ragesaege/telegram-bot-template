/** Общие части страницы оплаты: колонка шириной с телефон и мелочи. */

import { Check } from 'lucide-react'
import { useId, type ReactNode } from 'react'

import { cn } from '@/shared/lib/cn'

export function Screen({ children, footer }: { children: ReactNode; footer?: ReactNode }) {
  return (
    <main className="mx-auto flex min-h-dvh w-full max-w-[480px] flex-col">
      <div className="flex flex-1 flex-col gap-4 px-5 pt-8 pb-6">{children}</div>
      {footer ? (
        <div className="bg-bg border-line sticky bottom-0 flex flex-col gap-2 border-t px-5 pt-3 pb-[calc(1rem+env(safe-area-inset-bottom))]">
          {footer}
        </div>
      ) : null}
    </main>
  )
}

export function Message({ title, text }: { title: string; text: string }) {
  return (
    <div role="status" className="m-auto flex max-w-[340px] flex-col gap-2 text-center">
      <h1 className="t-section">{title}</h1>
      <p className="text-muted text-base">{text}</p>
    </div>
  )
}

export const MAIN_BUTTON =
  'bg-accent hover:bg-accent-hover flex min-h-12 w-full items-center justify-center rounded-card px-5 text-base font-medium text-white'

export function TelegramLink({ href }: { href?: string }) {
  return href ? (
    <a href={href} className={MAIN_BUTTON}>
      Вернуться в Telegram
    </a>
  ) : null
}

export function PayButton({
  children,
  busy,
  onClick,
}: {
  children: ReactNode
  busy: boolean
  onClick: () => void
}) {
  return (
    <button type="button" disabled={busy} onClick={onClick} className={cn(MAIN_BUTTON, busy && 'opacity-60')}>
      {children}
    </button>
  )
}

export function Agreement({
  checked,
  error,
  onChange,
  children,
}: {
  checked: boolean
  error: boolean
  onChange: (checked: boolean) => void
  children: ReactNode
}) {
  const label = useId()
  return (
    <div className="flex min-h-12 items-center gap-3 py-2">
      <button
        type="button"
        role="checkbox"
        aria-checked={checked}
        aria-invalid={error || undefined}
        aria-labelledby={label}
        onClick={() => onChange(!checked)}
        className={cn(
          'flex size-6 shrink-0 items-center justify-center rounded-badge border-[1.5px]',
          checked ? 'border-accent bg-accent text-white' : error ? 'border-err bg-surface' : 'border-faint bg-surface',
        )}
      >
        {checked ? <Check size={16} strokeWidth={3} /> : null}
      </button>
      <p
        id={label}
        className="cursor-pointer text-sm"
        onClick={(event) => {
          if (!(event.target as HTMLElement).closest('a')) onChange(!checked)
        }}
      >
        {children}
      </p>
    </div>
  )
}

export function DocLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer" className="text-accent underline underline-offset-2">
      {children}
    </a>
  )
}
