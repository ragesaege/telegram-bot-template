/** Доступы, которые бот не смог открыть или закрыть, и кнопка «Повторить». */

import { useNavigate } from 'react-router-dom'

import { api } from '@/shared/api/client'
import { cn } from '@/shared/lib/cn'
import { dateTime } from '@/shared/lib/format'
import { useAction } from '@/shared/lib/useAction'
import { Button, Card, rowAction } from '@/shared/ui/primitives'

export interface UndeliveredItem {
  id: number
  title: string
  user_id: number
  user_name: string
  channel: string
  reason: string
  error: string
  next_at: string | null
}

export function Undelivered({
  items,
  invalidate,
  showPerson = true,
}: {
  items: UndeliveredItem[]
  invalidate: string[][]
  showPerson?: boolean
}) {
  if (items.length === 0) return null
  return (
    <Card className="border-err gap-3">
      <div>
        <div className="t-card">Не дошло до людей</div>
        <div className="t-caption mt-1">
          Оплата и доступ сохранены, повторно платить не нужно. Исправьте причину и нажмите
          «Повторить».
        </div>
      </div>
      <ul className="flex flex-col">
        {items.map((item) => (
          <Row key={item.id} item={item} invalidate={invalidate} showPerson={showPerson} />
        ))}
      </ul>
    </Card>
  )
}

function Row({
  item,
  invalidate,
  showPerson,
}: {
  item: UndeliveredItem
  invalidate: string[][]
  showPerson: boolean
}) {
  const navigate = useNavigate()
  const touched = [...invalidate, ['overview'], ['warnings']]
  const retry = useAction(() => api.post(`/channels/undelivered/${item.id}/retry`), {
    invalidate: touched,
  })
  const drop = useAction(() => api.post(`/channels/undelivered/${item.id}/drop`), {
    invalidate: touched,
  })
  return (
    <li
      {...rowAction(showPerson ? () => navigate(`/users/${item.user_id}`) : undefined)}
      className={cn(
        'border-line flex flex-wrap items-center gap-x-4 gap-y-2 border-t py-3 first:border-t-0',
        showPerson && 'hover:bg-row-hover cursor-pointer transition',
      )}
    >
      <div className="min-w-[200px] flex-1">
        <div className="t-label">
          {item.title}
          {item.channel ? ` «${item.channel}»` : ''}
          {showPerson ? ` · ${item.user_name || `id ${item.user_id}`}` : ''}
        </div>
        <div className="t-caption mt-0.5">
          {item.reason}{' '}
          {item.next_at
            ? `Бот повторит сам ${dateTime(item.next_at)}.`
            : 'Бот больше не пробует.'}
        </div>
        {item.error ? (
          <details className="t-caption mt-1">
            <summary className="cursor-pointer">Ответ целиком</summary>
            <span className="break-words">{item.error}</span>
          </details>
        ) : null}
      </div>
      <div className="flex gap-2">
        <Button disabled={retry.busy} onClick={() => retry.run()}>
          Повторить
        </Button>
        <Button
          disabled={drop.busy}
          title="Если вы уже помогли человеку сами"
          onClick={() => {
            if (confirm('Убрать из списка? Бот больше не будет пробовать.')) drop.run()
          }}
        >
          Убрать
        </Button>
      </div>
    </li>
  )
}
