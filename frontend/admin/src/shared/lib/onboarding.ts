/** Что уже настроено. Считает сервер, здесь только чтение. */

import { useQuery } from '@tanstack/react-query'

import { api } from '@/shared/api/client'

export type StepKey = 'bot' | 'about' | 'greeting' | 'check'
export type ModuleState = 'off' | 'setup' | 'ok' | 'error'

export interface Onboarding {
  steps: { key: StepKey; done: boolean }[]
  finished: boolean
  /** Владелец отложил настройку: мастер больше не открывается первым */
  later: boolean
  bot: { connected: boolean; running: boolean; username: string; link: string; problem: string }
  about: { project_name: string; support_contact: string }
  greeting: { text: string; changes: number }
  payments: { state: ModuleState; detail: string; title: string }
  ai: { state: ModuleState; detail: string }
  channel: { state: ModuleState; detail: string }
}

export const ONBOARDING = ['onboarding']

export function useOnboarding(options: { enabled?: boolean; poll?: boolean } = {}) {
  return useQuery({
    queryKey: ONBOARDING,
    queryFn: () => api.get<Onboarding>('/onboarding'),
    enabled: options.enabled ?? true,
    // Шаги закрываются в других разделах и в самом боте
    refetchOnMount: 'always',
    // На «Сводке» это лишь подсказка: без неё страница обойдётся
    ...(options.poll ? {} : { throwOnError: false }),
    refetchInterval: (query) => (options.poll && !query.state.data?.finished ? 3000 : false),
  })
}
