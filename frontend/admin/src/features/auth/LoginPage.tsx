/**
 * Вход в панель через Telegram (OpenID Connect). Часть модуля входа
 * (backend/app/admin_auth) — копируется вместе с ним.
 *
 * Кнопка — обычная ссылка на сервер: он уводит браузер на страницу
 * Telegram, а после подтверждения принимает возврат сам и открывает
 * сессию. Никаких всплывающих окон и скриптов Telegram на странице.
 *
 * Пароля нет намеренно: нечему утекать и нечего подбирать.
 *
 * Если вход не удался, сервер возвращает сюда с ?login_error=… —
 * причину показываем и убираем из адреса, чтобы она не висела
 * после обновления страницы.
 */

import { useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'

import { api } from '@/shared/api/client'
import { Card, Notice, buttonClass } from '@/shared/ui/primitives'

const START = '/api/auth/oidc/start'

interface AuthOptions {
  telegram: boolean
  /** Бота ещё подключают: вместо входа открыта вкладка «Подключения» */
  setup: boolean
  project_name: string
}

export function useAuthOptions(enabled = true) {
  return useQuery({
    queryKey: ['auth', 'options'],
    queryFn: () => api.get<AuthOptions>('/auth/options'),
    enabled,
    throwOnError: false,
  })
}

export function LoginPage({ subtitle }: { subtitle?: string }) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  // Пока вход не настроен, кнопка привела бы к ошибке Telegram
  const options = useAuthOptions()
  const notReady = options.data?.telegram === false
  const title = options.data?.project_name

  useEffect(() => {
    if (title) document.title = title
  }, [title])

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const reason = params.get('login_error')
    if (reason) {
      setError(reason)
      params.delete('login_error')
      const rest = params.toString()
      window.history.replaceState(null, '', window.location.pathname + (rest ? `?${rest}` : ''))
    }
  }, [])

  return (
    // dvh, а не vh: на телефоне адресная строка съедает часть высоты
    <div className="bg-surface-2 flex min-h-dvh items-center justify-center p-4">
      <Card className="w-full max-w-[380px] items-center gap-5 p-7 text-center">
        <div>
          <div className="t-heading">{title ?? '\u00a0'}</div>
          {subtitle ? <div className="t-caption mt-0.5">{subtitle}</div> : null}
        </div>

        {notReady ? (
          <Notice tone="warn">
            Вход через Telegram не настроен. Попросите Codex: «открой вкладку подключения бота».
          </Notice>
        ) : null}

        <a
          hidden={notReady}
          href={START}
          onClick={() => setBusy(true)}
          className={buttonClass('primary', 'h-11 w-full text-sm [&[hidden]]:hidden')}
        >
          <svg viewBox="0 0 24 24" className="size-5 fill-current" aria-hidden="true">
            <path d="M9.04 15.6 8.9 19.5c.4 0 .58-.17.8-.38l1.92-1.84 3.98 2.92c.73.4 1.25.19 1.45-.67l2.62-12.3c.24-1.1-.4-1.53-1.12-1.27L3.1 10.04c-1.05.4-1.03.99-.18 1.25l3.95 1.23 9.18-5.79c.43-.28.83-.13.5.16" />
          </svg>
          {busy ? 'Открываем Telegram…' : 'Войти через Telegram'}
        </a>

        {error ? <Notice>{error}</Notice> : null}

        <div className="t-caption">
          Вход только для тех, кому владелец выдал доступ. Нет доступа — попросите
          ссылку-приглашение.
        </div>
      </Card>
    </div>
  )
}
