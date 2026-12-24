/**
 * Черновик и публикация.
 *
 * Всё, что правят в «Сообщениях бота», копится в черновике. Подписчики
 * увидят правки разом, после кнопки «Опубликовать».
 */

import { plural } from '@/shared/lib/format'
import { ONBOARDING } from '@/shared/lib/onboarding'
import { useAction } from '@/shared/lib/useAction'
import { api } from '@/shared/api/client'
import { Button } from '@/shared/ui/primitives'

const TOUCHED = [['funnel'], ['followups'], ONBOARDING]

export function usePublish(onDone?: () => void) {
  return useAction(() => api.post('/funnel/publish'), { invalidate: TOUCHED, onDone })
}

export function PublishBar({ changes }: { changes: number }) {
  const publish = usePublish()
  const discard = useAction(() => api.post('/funnel/discard'), { invalidate: TOUCHED })
  if (!changes) return null

  return (
    <div className="bg-warn-bg rounded-control mb-4 flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
      <span className="min-w-[220px] flex-1">
        <b>
          {changes} {plural(changes, 'сообщение', 'сообщения', 'сообщений')} не{' '}
          {plural(changes, 'опубликовано', 'опубликованы', 'опубликованы')}.
        </b>{' '}
        Подписчики пока видят прежнюю версию.
      </span>
      <div className="flex flex-wrap gap-2">
        <Button
          disabled={discard.busy}
          onClick={() => {
            if (confirm('Отменить все правки и вернуть сообщения, какие сейчас в боте? Новые блоки удалятся.'))
              discard.run()
          }}
        >
          Отменить правки
        </Button>
        <Button variant="primary" disabled={publish.busy} onClick={() => publish.run()}>
          Опубликовать
        </Button>
      </div>
    </div>
  )
}

/** Пометка на карточке: чего подписчики ещё не видят. */
export function draftLabel(status: 'new' | 'changed' | 'published'): string | null {
  if (status === 'new') return 'не опубликован'
  return status === 'changed' ? 'изменён' : null
}
