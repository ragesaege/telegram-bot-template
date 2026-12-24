/** Общие детали карточек раздела «Подключения». */

import { Copy } from 'lucide-react'
import type { ReactNode } from 'react'

import type { ModuleState } from '@/shared/lib/onboarding'
import { Button } from '@/shared/ui/primitives'
import { useToast } from '@/shared/ui/toast'

export function CardHead({ title, badge }: { title: string; badge: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <h2 className="t-card">{title}</h2>
      {badge}
    </div>
  )
}

export function Steps({ children }: { children: ReactNode }) {
  return <ol className="flex list-decimal flex-col gap-1.5 pl-5 text-sm">{children}</ol>
}

export function CopyLine({ value }: { value: string }) {
  const toast = useToast()
  return (
    <div className="border-line bg-surface-2 rounded-control flex items-center gap-2 border py-1.5 pr-1.5 pl-3">
      <code className="min-w-0 flex-1 text-caption break-all">{value}</code>
      <Button
        onClick={() =>
          void navigator.clipboard.writeText(value).then(
            () => toast('Скопировано'),
            () => toast('Не получилось. Выделите адрес и скопируйте сами.', 'err'),
          )
        }
      >
        <Copy size={15} strokeWidth={1.75} /> Скопировать
      </Button>
    </div>
  )
}

export const STATE_BADGE: Record<ModuleState, { label: string; tone: 'neutral' | 'warn' | 'ok' | 'err' }> = {
  off: { label: 'Не подключено', tone: 'neutral' },
  setup: { label: 'Нужна настройка', tone: 'warn' },
  ok: { label: 'Работает', tone: 'ok' },
  error: { label: 'Ошибка', tone: 'err' },
}

export function Out({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a className="text-accent underline" href={href} target="_blank" rel="noreferrer">
      {children}
    </a>
  )
}
