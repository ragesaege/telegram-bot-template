/**
 * Клиент API панели.
 *
 * Вход хранится в cookie сессии, а не в токене в localStorage: панель и
 * API живут на одном домене, поэтому cookie уходит сама, а скрипт на
 * странице прочитать её не может.
 *
 * От подделки запроса с чужого сайта защищает заголовок X-Panel.
 * Форма со стороннего сайта отправить его не может — браузер разрешает
 * произвольные заголовки только через fetch, а тот упирается в CORS,
 * которого у нас нет. Это надёжнее скрытого поля с токеном: поле нужно
 * не забыть проставить в каждой форме, а заголовок стоит здесь один раз
 * и распространяется на все запросы разом.
 */

const BASE = '/api'

/** Событие «сервер ответил: нужно войти» — его слушает App. */
export const SIGNED_OUT_EVENT = 'panel:signed-out'

/** Столько же принимает сервер (MAX_MEDIA_BYTES). */
const MAX_FILE = 20 * 1024 * 1024
const TOO_BIG = 'Файл больше 20 МБ, сожмите его.'

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message)
  }

  get isUnauthorized() {
    return this.status === 401 || this.status === 403
  }
}

/** Сервер не объяснил сам: ответил nginx или случился сбой. */
function fallback(status: number): string {
  if (status === 413) return TOO_BIG
  if (status >= 502 && status <= 504) return 'Сервер перезапускается. Попробуйте через минуту.'
  if (status >= 500) return 'На сервере произошла ошибка. Попробуйте ещё раз.'
  return `Ошибка ${status}`
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  // Для формы с файлом тип содержимого проставляет браузер: он должен
  // дописать туда границу блоков, а вручную её не составить.
  const isForm = init.body instanceof FormData

  const res = await fetch(`${BASE}${path}`, {
    ...init,
    credentials: 'same-origin',
    headers: {
      ...(isForm ? {} : { 'Content-Type': 'application/json' }),
      'X-Panel': '1',
      ...init.headers,
    },
  })

  if (!res.ok) {
    // Сессия кончилась посреди работы (истекла, отозвана, доступ сняли).
    // Говорим об этом приложению один раз, здесь, — и оно покажет вход,
    // а не ошибку в каждом разделе по отдельности.
    if (res.status === 401 && !path.startsWith('/auth/')) {
      window.dispatchEvent(new Event(SIGNED_OUT_EVENT))
    }
    const { detail } = await res.json().catch(() => ({ detail: null }))
    throw new ApiError(res.status, typeof detail === 'string' ? detail : fallback(res.status))
  }
  return res.status === 204 ? (undefined as T) : res.json()
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, body?: unknown) =>
    request<T>(path, { method: 'POST', body: JSON.stringify(body ?? {}) }),
  patch: <T>(path: string, body?: unknown) =>
    request<T>(path, { method: 'PATCH', body: JSON.stringify(body ?? {}) }),
  delete: <T>(path: string) => request<T>(path, { method: 'DELETE' }),

  upload: async <T>(path: string, form: FormData) => {
    // Незачем отправлять сто мегабайт, чтобы услышать отказ
    for (const item of form.values()) {
      if (item instanceof File && item.size > MAX_FILE) throw new ApiError(413, TOO_BIG)
    }
    return request<T>(path, { method: 'POST', body: form })
  },
}
