/**
 * Боковая справка по текущему разделу.
 *
 * Кнопка висит в углу и открывает подсказку о том разделе, который сейчас
 * открыт. Искать нужное место в общей инструкции, стоя посреди работы,
 * никто не будет — справка должна сама знать, где человек находится.
 *
 * Состояние «открыто» держится в sessionStorage: тот, кто изучает панель,
 * обычно держит справку раскрытой и ходит по разделам, и захлопывать её
 * на каждом переходе — издевательство.
 */

import { BookOpen, ExternalLink, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'

import { topicFor, type GuideTopic } from '@/shared/guide/topics'
import { cn } from '@/shared/lib/cn'
import { buttonClass } from '@/shared/ui/primitives'

const OPEN_KEY = 'panel-guide-open'
export const OPEN_EVENT = 'panel:guide-open'

export function GuideDrawer() {
  const { pathname, search } = useLocation()
  const [open, setOpen] = useState(() => {
    try {
      return sessionStorage.getItem(OPEN_KEY) === '1'
    } catch {
      return false
    }
  })

  useEffect(() => {
    try {
      sessionStorage.setItem(OPEN_KEY, open ? '1' : '0')
    } catch {
      // Приватный режим браузера — тогда справка просто не запоминается
    }
  }, [open])

  // Открывается значком «?» в шапке
  useEffect(() => {
    const onOpen = () => setOpen(true)
    window.addEventListener(OPEN_EVENT, onOpen)
    return () => window.removeEventListener(OPEN_EVENT, onOpen)
  }, [])

  // Escape закрывает: так ведёт себя всё остальное, что накрывает экран.
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  const topic = topicFor(pathname, search)
  if (!topic) return null

  if (!open) return null

  return (
    <>
      {/* Затемнение только на узком экране: на мониторе справка стоит
          сбоку и не мешает работать с тем, о чём она рассказывает. */}
      <div
        onClick={() => setOpen(false)}
        className="bg-scrim fixed inset-0 z-40 hidden max-[900px]:block"
      />

      <aside
        className={cn(
          'border-line bg-surface fixed top-0 right-0 z-50 flex h-dvh w-[380px] flex-col border-l pt-[env(safe-area-inset-top)] pb-[env(safe-area-inset-bottom)] shadow-pop',
          'max-[900px]:w-[min(380px,100vw)]',
        )}
      >
        <div className="border-line flex items-center gap-3 border-b px-5 py-4">
          <BookOpen size={18} strokeWidth={1.75} className="text-muted shrink-0" />
          <div className="min-w-0 flex-1">
            <div className="t-card truncate">{topic.title}</div>
            <div className="t-caption truncate">{topic.summary}</div>
          </div>
          <button
            onClick={() => setOpen(false)}
            title="Закрыть"
            className="text-muted hover:text-ink"
          >
            <X size={20} strokeWidth={1.5} />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-5 py-4">
          <GuideBody topic={topic} />
        </div>

        <div className="border-line border-t px-5 py-3">
          <Link
            to="/guide"
            onClick={() => setOpen(false)}
            className={buttonClass('link', 'text-sm')}
          >
            Вся инструкция
            <ExternalLink size={14} strokeWidth={1.75} />
          </Link>
        </div>
      </aside>
    </>
  )
}

/** Тело раздела. Вынесено отдельно, потому что страница «Инструкция»
 *  собирает из этих же кусков всё сразу. */
export function GuideBody({ topic }: { topic: GuideTopic | undefined }) {
  if (!topic) return null

  return (
    <div className="flex flex-col gap-5">
      {topic.blocks.map((block, i) => (
        <div key={i} className="flex flex-col gap-2">
          {block.heading ? (
            <div className="t-label">{block.heading}</div>
          ) : null}

          {block.body.map((paragraph, j) => (
            <p key={j} className="t-body text-muted">
              {paragraph}
            </p>
          ))}

          {block.steps ? (
            <ol className="text-muted flex list-decimal flex-col gap-1.5 pl-5 t-body">
              {block.steps.map((step, j) => (
                <li key={j}>{step}</li>
              ))}
            </ol>
          ) : null}

          {block.list ? (
            <ul className="text-muted flex list-disc flex-col gap-1.5 pl-5 t-body">
              {block.list.map((item, j) => (
                <li key={j}>{item}</li>
              ))}
            </ul>
          ) : null}

          {block.warning ? (
            <div className="bg-warn-bg text-warn rounded-control px-3 py-2 text-caption">
              {block.warning}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  )
}
