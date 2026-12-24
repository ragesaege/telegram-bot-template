/**
 * Действие, меняющее данные.
 *
 * Три вещи, которые иначе пришлось бы писать в каждой кнопке и однажды
 * забыть в одной из них: показать ответ сервера, перечитать затронутые
 * разделы, не дать нажать второй раз, пока идёт первый запрос.
 *
 * Ответ берётся из поля message — сервер пишет туда фразу для человека,
 * а не код ошибки, и панель показывает её как есть. Так формулировка
 * живёт в одном месте: там же, где решение отказать.
 */

import { useMutation, useQueryClient } from '@tanstack/react-query'

import { ApiError } from '@/shared/api/client'
import { useCanEdit } from '@/shared/lib/me'
import { useToast } from '@/shared/ui/toast'

type Result = { message?: string } | void

export function useAction<TArgs = void>(
  run: (args: TArgs) => Promise<Result>,
  options: { invalidate?: string[][]; onDone?: () => void } = {},
) {
  const toast = useToast()
  const client = useQueryClient()
  const canEdit = useCanEdit()

  const mutation = useMutation({
    mutationFn: run,
    onSuccess: (data) => {
      if (data && 'message' in data && data.message) toast(data.message)
      for (const key of options.invalidate ?? []) {
        void client.invalidateQueries({ queryKey: key })
      }
      options.onDone?.()
    },
    onError: (error) => {
      toast(
        error instanceof ApiError ? error.message : 'Не удалось выполнить действие.',
        'err',
      )
    },
  })

  // Наблюдателю кнопка показывается выключенной, а не отсутствующей:
  // исчезнувшая кнопка читается как поломка панели, выключенная —
  // как «здесь вам нельзя», и это правда.
  return { run: mutation.mutate, busy: mutation.isPending || !canEdit, canEdit }
}
