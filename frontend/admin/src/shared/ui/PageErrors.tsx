/**
 * Экран ошибки вместо вечной серой заглушки и белого листа.
 *
 * Сюда попадают два случая: раздел не смог загрузить данные (так настроен
 * QueryClient в App) и сама страница упала при отрисовке. Меню при этом
 * остаётся на месте, соседние разделы работают.
 */

import { useQueryClient } from '@tanstack/react-query'
import { Component, type ReactNode } from 'react'
import { useLocation } from 'react-router-dom'

import { ApiError } from '@/shared/api/client'
import { Button, Card } from '@/shared/ui/primitives'

// Панель обновили на сервере, а вкладка открыта со старой версией:
// файла, который она догружает, уже нет. Помогает только перезагрузка.
const STALE = /dynamically imported module|importing a module script|unable to preload/i

function explain(error: Error): { title: string; hint: string; reload: boolean } {
  if (error instanceof ApiError)
    return {
      title: error.status === 403 ? 'Этот раздел закрыт' : 'Раздел не загрузился',
      hint: error.message,
      reload: false,
    }
  if (STALE.test(error.message))
    return {
      title: 'Панель обновилась',
      hint: 'Обновите страницу, чтобы открыть новую версию.',
      reload: true,
    }
  // Так браузеры называют обрыв связи
  if (/fetch|network|load failed/i.test(error.message))
    return {
      title: 'Нет связи с сервером',
      hint: 'Проверьте интернет и повторите.',
      reload: false,
    }
  return {
    title: 'Раздел не открылся',
    hint: 'Обновите страницу. Если не помогло, скопируйте текст ниже и отправьте его Codex.',
    reload: true,
  }
}

class Boundary extends Component<
  { children: ReactNode; forget: () => void },
  { error: Error | null }
> {
  state = { error: null as Error | null }

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error : new Error(String(error)) }
  }

  componentWillUnmount() {
    // Иначе при возврате в раздел показалась бы старая ошибка без новой попытки
    if (this.state.error) this.props.forget()
  }

  retry = () => {
    this.props.forget()
    this.setState({ error: null })
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children

    const { title, hint, reload } = explain(error)
    const technical = reload && !STALE.test(error.message)
    return (
      <Card className="items-center gap-3 p-10 text-center max-md:p-6">
        <div role="alert" className="flex flex-col items-center gap-2">
          <div className="t-card">{title}</div>
          <div className="t-caption max-w-prose">{hint}</div>
          {technical ? (
            <code className="bg-surface-2 rounded-control max-w-full px-3 py-2 text-xs break-words">
              {error.message}
            </code>
          ) : null}
        </div>
        <Button variant="primary" onClick={reload ? () => window.location.reload() : this.retry}>
          {reload ? 'Обновить страницу' : 'Повторить'}
        </Button>
      </Card>
    )
  }
}

export function PageErrors({ children }: { children: ReactNode }) {
  const client = useQueryClient()
  const { pathname } = useLocation()
  const forget = () =>
    client.removeQueries({
      type: 'inactive',
      predicate: (query) => query.state.status === 'error' && query.state.data === undefined,
    })
  // Ключ по адресу: переход в другой раздел убирает экран ошибки
  return (
    <Boundary key={pathname} forget={forget}>
      {children}
    </Boundary>
  )
}
