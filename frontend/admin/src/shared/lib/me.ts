/**
 * Кто сейчас в панели.
 *
 * Нужен всей панели разом ради роли «Наблюдатель»: ей можно смотреть и
 * выгружать, но не менять.
 *
 * Право спрашивает useAction, через который проходит
 * КАЖДОЕ изменение. Новая кнопка оказывается под запретом с момента
 * появления, а не с момента, когда о ней вспомнят.
 *
 * Настоящая защита всё равно на сервере (app/api/deps.py). Это —
 * чтобы человек не жал в пустоту и не гадал, почему ничего не вышло.
 */

import { createContext, useContext } from 'react'

export type Me = {
  username: string
  display_name: string
  role: string
  role_label: string
  can_edit: boolean
  is_owner: boolean
  telegram_id: number
  /** Как владелец назвал свой проект */
  project_name: string
}

export const MeContext = createContext<Me | null>(null)

export function useMe(): Me | null {
  return useContext(MeContext)
}

export function useCanEdit(): boolean {
  // Пока «кто я» не приехал, считаем, что права есть: иначе на долгой
  // сети панель на секунду показывает себя выключенной.
  return useContext(MeContext)?.can_edit ?? true
}
