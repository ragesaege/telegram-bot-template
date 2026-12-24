/**
 * Сообщения о результате действия.
 *
 * Живёт поверх раскладки и само уезжает через несколько секунд — кроме
 * ошибок. Ошибку человек должен успеть прочитать и, если надо,
 * переписать: она закрывается только нажатием.
 */

import { CircleAlert, X } from 'lucide-react'
import { createContext, useCallback, useContext, useState, type ReactNode } from 'react'

type Tone = 'ok' | 'err'
type Message = { id: number; text: string; tone: Tone }

const ToastContext = createContext<(text: string, tone?: Tone) => void>(() => {})

export function useToast() {
  return useContext(ToastContext)
}

export function ToastHost({ children }: { children: ReactNode }) {
  const [messages, setMessages] = useState<Message[]>([])

  const remove = useCallback((id: number) => {
    setMessages((list) => list.filter((item) => item.id !== id))
  }, [])

  const push = useCallback(
    (text: string, tone: Tone = 'ok') => {
      const id = Date.now() + Math.random()
      setMessages((list) => [...list, { id, text, tone }])
      if (tone === 'ok') setTimeout(() => remove(id), 4000)
    },
    [remove],
  )

  return (
    <ToastContext.Provider value={push}>
      {children}

      <div className="pointer-events-none fixed inset-x-4 bottom-[calc(1rem+env(safe-area-inset-bottom))] z-[80] flex flex-col items-center gap-2">
        {messages.map((item) => (
          <div
            key={item.id}
            role="status"
            className="bg-ink pointer-events-auto flex max-w-[480px] items-start gap-2.5 rounded-control px-4 py-2.5 text-caption text-white shadow-pop"
          >
            {item.tone === 'err' ? (
              <CircleAlert size={16} strokeWidth={2} className="text-err-bg mt-0.5 shrink-0" />
            ) : null}
            <span className="min-w-0 flex-1">{item.text}</span>
            <button
              onClick={() => remove(item.id)}
              title="Закрыть"
              className="mt-0.5 shrink-0 opacity-70 hover:opacity-100"
            >
              <X size={16} strokeWidth={2} />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  )
}
