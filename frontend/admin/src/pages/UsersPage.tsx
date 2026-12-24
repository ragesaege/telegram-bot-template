/** Пользователи: список по сегментам с поиском. */

import { useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'

import { api } from '@/shared/api/client'
import { dateTime, num, plural } from '@/shared/lib/format'
import {
  Badge,
  Button,
  Chips,
  ClientChip,
  EmptyState,
  Pager,
  SearchField,
  Skeleton,
  TBody,
  TCell,
  THead,
  TRow,
  Table,
  Toolbar,
} from '@/shared/ui/primitives'
import { PageHeader } from '@/widgets/Layout'

interface Person {
  id: number
  display_name: string
  username: string | null
  source_code: string | null
  created_at: string | null
  purchased_at: string | null
  last_active_at: string | null
  followups_enabled: boolean
  is_blocked: boolean
}

interface UsersData {
  people: Person[]
  segments: { key: string; title: string; hint: string; count: number }[]
  segment: string
  page: number
  has_next: boolean
}

export function UsersPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()

  const segment = params.get('segment') ?? 'all'
  const page = Number(params.get('page') ?? 1)
  const query = params.get('q') ?? ''

  // Поле ввода живёт своим состоянием, а в адрес уходит с задержкой:
  // запрос на каждую букву перегружал бы сервер и мигал таблицей.
  const [search, setSearch] = useState(query)
  useEffect(() => setSearch(query), [query])
  useEffect(() => {
    if (search === query) return
    const timer = setTimeout(() => {
      const next = new URLSearchParams(params)
      if (search) next.set('q', search)
      else next.delete('q')
      next.delete('page')
      setParams(next, { replace: true })
    }, 400)
    return () => clearTimeout(timer)
  }, [search, query, params, setParams])

  const { data, isLoading } = useQuery({
    queryKey: ['users', segment, query, page],
    queryFn: () =>
      api.get<UsersData>(
        `/users?segment=${encodeURIComponent(segment)}&q=${encodeURIComponent(query)}&page=${page}`,
      ),
  })

  const chosen = data?.segments.find((item) => item.key === segment)

  const go = (next: Record<string, string>) => {
    const search = new URLSearchParams(next)
    navigate(`/users?${search.toString()}`)
  }

  return (
    <>
      <PageHeader
        title="Пользователи"
        subtitle={
          chosen
            ? `${num(chosen.count)} ${plural(chosen.count, 'клиент', 'клиента', 'клиентов')} в этом срезе. Нажмите на строку — откроется карточка.`
            : 'Все, кто хоть раз открыл бота.'
        }
      />

      {data && (
        <Chips
          value={segment}
          onChange={(value) => go({ segment: value, ...(query ? { q: query } : {}) })}
          items={data.segments.map((item) => ({
            value: item.key,
            label: item.title,
            count: item.count,
          }))}
        />
      )}

      <Toolbar
        left={
          <SearchField
            value={search}
            onChange={setSearch}
            placeholder="имя, @username или id"
            className="md:w-[300px]"
          />
        }
        right={
          <Button onClick={() => window.open(`/api/export/users?segment=${encodeURIComponent(segment)}`, '_blank')}>
            Выгрузить сегмент
          </Button>
        }
      />

      {isLoading || !data ? (
        <Skeleton h={320} />
      ) : data.people.length === 0 ? (
        <EmptyState
          title="Здесь пусто"
          hint={
            query
              ? 'По этому запросу никого не нашлось.'
              : 'В этом сегменте пока нет ни одного клиента.'
          }
        />
      ) : (
        <Table>
          <THead columns={[{ label: 'Клиент', primary: true }, 'Этап', 'Пришёл', 'Был', 'Метка']} />
          <TBody>
            {data.people.map((person) => (
              <TRow key={person.id} onClick={() => navigate(`/users/${person.id}`)}>
                <TCell>
                  <ClientChip
                    name={person.display_name}
                    caption={
                      (person.username ? `@${person.username}` : `id ${person.id}`) +
                      (person.is_blocked ? ' · заблокировал бота' : '')
                    }
                  />
                </TCell>
                <TCell nowrap>
                  {/* Один столбец вместо двух галочек: этап воронки читается
                      с одного взгляда, а «забрал/купил» порознь приходилось
                      складывать в голове. */}
                  <Badge tone={STAGE[stageOf(person)]}>{stageOf(person)}</Badge>
                </TCell>
                <TCell muted nowrap>
                  {dateTime(person.created_at)}
                </TCell>
                <TCell muted nowrap>
                  {dateTime(person.last_active_at)}
                </TCell>
                <TCell muted nowrap>
                  {person.source_code ?? '—'}
                </TCell>
              </TRow>
            ))}
          </TBody>
        </Table>
      )}

      {data && (
        <Pager
          page={page}
          hasNext={data.has_next}
          onPage={(next) => go({ segment, ...(query ? { q: query } : {}), page: String(next) })}
        />
      )}
    </>
  )
}

/** Докуда человек дошёл по воронке. Берётся из его же отметок. */
function stageOf(person: Person): string {
  if (person.purchased_at) return 'Купил'
  return 'Запустил бота'
}

const STAGE: Record<string, 'ok' | 'accent' | 'neutral'> = {
  Купил: 'ok',
  'Запустил бота': 'neutral',
}
