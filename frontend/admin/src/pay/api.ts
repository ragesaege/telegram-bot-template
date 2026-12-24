/** Запросы страницы оплаты (backend/app/api/pay.py). */

export interface Plan {
  id: number
  title: string
  subtitle: string
  price: string
}

export interface PayPage {
  project_name: string
  bot_link: string
  account: string
  tariff_id: number | null
  owned: boolean
  tariffs: Plan[]
  asks_email: boolean
  /** Почта с прошлой оплаты, скрытая: an•••@mail.ru */
  email: string
  offer: string
  privacy: string
  problem: string
}

export interface Order {
  status: string
  granted: boolean
  title: string
  bot_link: string
}

export class PayError extends Error {
  constructor(
    public status: number,
    message: string,
    public botLink = '',
  ) {
    super(message)
  }
}

async function request<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api/pay${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Panel': '1' },
  })
  if (!res.ok) {
    const { detail } = await res.json().catch(() => ({ detail: null }))
    throw new PayError(
      res.status,
      detail?.message ?? 'Что-то пошло не так. Попробуйте ещё раз.',
      detail?.bot_link,
    )
  }
  return res.json()
}

export const payApi = {
  open: (code: string) => request<PayPage>('/open', { code }),
  page: () => request<PayPage>(''),
  checkout: (body: {
    tariff_id: number
    email: string
    offer_accepted: boolean
    privacy_accepted: boolean
    offer: string
    privacy: string
  }) => request<{ payment_id: number; url: string }>('/checkout', body),
  order: (id: number) => request<Order>(`/orders/${id}`),
}
