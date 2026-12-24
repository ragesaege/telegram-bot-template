/**
 * Окно посреди экрана поверх страницы.
 *
 * Закрывается крестиком, клавишей Escape и нажатием на затемнение. Пока
 * окно открыто, страница под ним не прокручивается: иначе колесо мыши
 * уводило бы её, а не содержимое окна.
 */

import { X } from 'lucide-react'
import { useEffect, useRef, type ReactNode } from 'react'

import { cn } from '@/shared/lib/cn'
import { ICON_BUTTON } from '@/shared/ui/primitives'

/** Открытые окна по порядку: Escape закрывает только верхнее. */
const opened: symbol[] = []

export function Modal({
  title,
  children,
  footer,
  onClose,
  wide = false,
  size,
}: {
  title: string
  children: ReactNode
  footer?: ReactNode
  onClose: () => void
  wide?: boolean
  /** xl — для редактора с предпросмотром на телефоне */
  size?: 'xl'
}) {
  const close = useRef(onClose)
  close.current = onClose
  // Выделяли текст и отпустили мышь за краем окна — это не нажатие на затемнение
  const pressed = useRef(false)

  useEffect(() => {
    const me = Symbol(title)
    opened.push(me)
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && opened[opened.length - 1] === me) close.current()
    }
    window.addEventListener('keydown', onKey)
    document.body.style.overflow = 'hidden'
    return () => {
      window.removeEventListener('keydown', onKey)
      opened.splice(opened.indexOf(me), 1)
      if (opened.length === 0) document.body.style.overflow = ''
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-scrim p-4 max-[680px]:items-end max-[680px]:p-0"
      onMouseDown={(event) => {
        pressed.current = event.target === event.currentTarget
      }}
      onClick={(event) => {
        if (pressed.current && event.target === event.currentTarget) onClose()
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={cn(
          'bg-surface flex max-h-[min(90dvh,900px)] w-full flex-col rounded-card shadow-pop',
          'max-[680px]:max-h-[94dvh] max-[680px]:rounded-b-none',
          size === 'xl' ? 'max-w-[1240px]' : wide ? 'max-w-[1000px]' : 'max-w-[520px]',
        )}
      >
        <div className="border-line flex items-center gap-3 border-b px-6 py-3">
          <div className="min-w-0 flex-1 truncate t-card">{title}</div>
          <button
            onClick={onClose}
            aria-label="Закрыть"
            className={cn(ICON_BUTTON, '-my-1')}
          >
            <X size={18} />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-5">{children}</div>
        {footer ? (
          <div className="border-line flex flex-wrap justify-end gap-2 border-t px-6 py-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))]">
            {footer}
          </div>
        ) : null}
      </div>
    </div>
  )
}
