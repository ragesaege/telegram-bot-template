/** Форматирование для панели. Даты приходят с сервера строкой ISO уже
 *  в часовом поясе проекта — браузер владельца может стоять в другом,
 *  и пересчитывать его на клиенте значило бы показывать ему не то время,
 *  которое стоит в базе. */

const MONTHS = ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек']

/** Разбор без пересчёта поясов: сервер уже привёл время к нужному. */
export function parse(iso: string): Date {
  return new Date(iso.replace(/(Z|[+-]\d\d:\d\d)$/, ''))
}

/** Который час сейчас в поясе проекта. Пояс берём из любой даты сервера:
 *  часы компьютера могут стоять в другом. */
export function projectNow(sample: string | null | undefined): Date {
  const now = new Date()
  const zone = sample?.match(/([+-])(\d\d):(\d\d)$/)
  if (!zone) return now
  const offset = (zone[1] === '-' ? -1 : 1) * (Number(zone[2]) * 60 + Number(zone[3]))
  return new Date(now.getTime() + (offset + now.getTimezoneOffset()) * 60_000)
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = parse(iso)
  const time = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  return `${d.getDate()} ${MONTHS[d.getMonth()]}, ${time}`
}

/** Неразрывный пробел в разрядах: иначе перенос строки рвёт число. */
export function num(value: number): string {
  return value.toLocaleString('ru-RU').replace(/\s/g, '\u00a0')
}

/** Суммы в боте хранятся в рублях. Копейки показываем, только если они есть. */
export function rub(value: number): string {
  const digits = Number.isInteger(value) ? 0 : 2
  const text = value.toLocaleString('ru-RU', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })
  return `${text.replace(/\s/g, '\u00a0')}\u00a0₽`
}

export function plural(n: number, one: string, few: string, many: string): string {
  const mod10 = n % 10
  const mod100 = n % 100
  if (mod10 === 1 && mod100 !== 11) return one
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few
  return many
}

/** Текст сообщения без разметки Telegram: для списков и карточек. */
export function plain(html: string): string {
  return html
    .replace(/<[^>]+>/g, '')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, '&')
}

/** Буква для кружка. Через [...]: slice разрезал бы эмодзи пополам. */
export function initial(name: string | null | undefined): string {
  return ([...(name ?? '').trim()][0] ?? '#').toUpperCase()
}

/** Доля без лишнего нуля и с запятой: 18,5%. */
export function percent(value: number): string {
  return `${value.toLocaleString('ru-RU', { maximumFractionDigits: 1 })}%`
}

export function shorten(value: string | null | undefined, limit: number): string {
  const text = (value ?? '').trim()
  return text.length <= limit ? text : `${text.slice(0, limit - 1)}…`
}

export const PAYMENT_TONE: Record<string, 'ok' | 'warn' | 'err' | 'neutral'> = {
  succeeded: 'ok',
  pending: 'warn',
  waiting_for_capture: 'warn',
  canceled: 'err',
  refunded: 'neutral',
}
