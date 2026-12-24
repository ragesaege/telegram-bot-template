import { type ClassValue, clsx } from 'clsx'
import { extendTailwindMerge } from 'tailwind-merge'

/** Имена из темы (shared/ui/tokens.css). Без них `text-caption` считался бы
 *  цветом и пропадал рядом с `text-ink`. */
const twMerge = extendTailwindMerge({
  extend: {
    theme: {
      text: ['tiny', 'micro', 'caption'],
      radius: ['card', 'control', 'badge'],
      shadow: ['pop', 'seg'],
    },
  },
})

/**
 * Склейка классов с разрешением конфликтов Tailwind.
 *
 * Нужна ровно затем, чтобы className снаружи побеждал класс внутри
 * компонента: `cn('p-6', 'p-2')` даёт `p-2`, а не оба класса сразу, где
 * победит порядок в собранном CSS. Без этого любая настройка компонента
 * извне работала бы через раз.
 */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs))
}
