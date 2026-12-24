import { describe, expect, it } from 'vitest'

import { parse, plain, projectNow, rub } from './format'

describe('форматирование', () => {
  it('копейки видны, только если они есть', () => {
    expect(rub(2490)).toBe('2\u00a0490\u00a0₽')
    expect(rub(1490.5)).toBe('1\u00a0490,50\u00a0₽')
  })

  it('время сервера не пересчитывается в пояс компьютера', () => {
    expect(parse('2026-03-05T23:40:00+09:00').getHours()).toBe(23)
  })

  it('«сейчас» берётся по часам проекта', () => {
    const shift = (iso: string) => Math.round((projectNow(iso).getTime() - Date.now()) / 60_000)
    expect(shift('2026-03-05T10:00:00+10:00') - shift('2026-03-05T10:00:00+03:00')).toBe(420)
  })

  it('разметка в списках не показывается', () => {
    expect(plain('<b>Скидка</b> &lt;20%&gt;')).toBe('Скидка <20%>')
  })
})
