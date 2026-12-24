/**
 * Раздел «Доступ»: свои сессии и кто может входить в панель.
 * Часть модуля входа (backend/app/admin_auth) — копируется вместе с ним.
 *
 * Сессии видит каждый — свои. Список доступа меняет только владелец;
 * остальные видят его без кнопок: исчезнувший раздел читается как
 * поломка, а раздел без кнопок — как «здесь вам нельзя», и это правда.
 */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'

import { CopyLine } from '@/features/connections/parts'
import { api } from '@/shared/api/client'
import { dateTime } from '@/shared/lib/format'
import { useAction } from '@/shared/lib/useAction'
import {
  Badge,
  Button,
  Card,
  Field,
  Input,
  Select,
  Skeleton,
} from '@/shared/ui/primitives'
import { PageHeader } from '@/widgets/Layout'

type Session = {
  id: number
  created_at: string | null
  last_seen_at: string | null
  ip: string | null
  user_agent: string | null
  is_current: boolean
}

type Person = {
  id: number
  telegram_id: number
  name: string
  username: string | null
  role: string
  role_label: string
  is_active: boolean
  is_me: boolean
  is_emergency: boolean
  last_login_at: string | null
}

type Staff = {
  people: Person[]
  roles: { value: string; label: string }[]
  can_manage: boolean
}

const SESSIONS = ['auth', 'sessions']
const STAFF = ['auth', 'staff']

export function AccessPage() {
  return (
    <>
      <PageHeader
        title="Доступ"
        subtitle="Вход в панель — только через Telegram. Здесь видно, кто может входить, и откуда вы сейчас вошли."
      />
      <div className="flex flex-col gap-6">
        <MySessions />
        <People />
      </div>
    </>
  )
}

/** Устройство из строки браузера — коротко, по-человечески. */
function device(agent: string | null): string {
  if (!agent) return 'Неизвестное устройство'
  const os = /iPhone|iPad/.test(agent)
    ? 'iPhone'
    : /Android/.test(agent)
      ? 'Android'
      : /Mac OS/.test(agent)
        ? 'Mac'
        : /Windows/.test(agent)
          ? 'Windows'
          : /Linux/.test(agent)
            ? 'Linux'
            : ''
  const browser = /Edg\//.test(agent)
    ? 'Edge'
    : /YaBrowser/.test(agent)
      ? 'Яндекс Браузер'
      : /Chrome\//.test(agent)
        ? 'Chrome'
        : /Firefox\//.test(agent)
          ? 'Firefox'
          : /Safari\//.test(agent)
            ? 'Safari'
            : 'браузер'
  return [browser, os].filter(Boolean).join(' · ')
}

function MySessions() {
  const query = useQuery({
    queryKey: SESSIONS,
    queryFn: () => api.get<{ sessions: Session[] }>('/auth/sessions'),
  })
  const endOne = useAction((id: number) => api.delete(`/auth/sessions/${id}`), {
    invalidate: [SESSIONS],
  })
  const endOthers = useAction(() => api.post('/auth/sessions/end-others'), {
    invalidate: [SESSIONS],
  })

  if (!query.data) return <Skeleton h={160} />
  const others = query.data.sessions.filter((s) => !s.is_current).length

  return (
    <Card className="gap-4">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="t-card">Где вы вошли</h2>
        <div className="flex-1" />
        <Button
          variant="danger"
          disabled={!others || endOthers.busy}
          onClick={() => endOthers.run()}
          title="Выйти на всех устройствах, кроме этого"
        >
          Завершить остальные
        </Button>
      </div>
      <div className="flex flex-col">
        {query.data.sessions.map((s) => (
          <div
            key={s.id}
            className="border-line flex flex-wrap items-center gap-x-4 gap-y-1 border-t py-2.5 first:border-t-0"
          >
            <div className="min-w-0 flex-1">
              <div className="t-label">
                {device(s.user_agent)}{' '}
                {s.is_current ? <Badge tone="ok">это устройство</Badge> : null}
              </div>
              <div className="t-caption">
                {s.ip ?? 'IP неизвестен'} · вход {dateTime(s.created_at)} · был{' '}
                {dateTime(s.last_seen_at)}
              </div>
            </div>
            {!s.is_current ? (
              <Button disabled={endOne.busy} onClick={() => endOne.run(s.id)}>
                Завершить
              </Button>
            ) : null}
          </div>
        ))}
      </div>
      <div className="t-caption">
        Если видите незнакомое устройство — завершите его сессию. Сессия без активности
        заканчивается через 12 часов, в любом случае — через 7 дней.
      </div>
    </Card>
  )
}

function People() {
  const query = useQuery({ queryKey: STAFF, queryFn: () => api.get<Staff>('/auth/staff') })
  const [inviteRole, setInviteRole] = useState('admin')
  const [link, setLink] = useState('')
  const [who, setWho] = useState('')
  const [grantRole, setGrantRole] = useState('admin')

  const invite = useAction(
    async () => {
      const result = await api.post<{ link: string; message: string }>('/auth/staff/invite', {
        role: inviteRole,
      })
      setLink(result.link)
      return result
    },
    { invalidate: [STAFF] },
  )
  const grant = useAction(() => api.post('/auth/staff', { who, role: grantRole }), {
    invalidate: [STAFF],
    onDone: () => setWho(''),
  })
  const change = useAction(
    (args: { id: number; role?: string; is_active?: boolean }) =>
      api.patch(`/auth/staff/${args.id}`, { role: args.role, is_active: args.is_active }),
    { invalidate: [STAFF] },
  )
  const remove = useAction((id: number) => api.delete(`/auth/staff/${id}`), {
    invalidate: [STAFF],
  })

  if (!query.data) return <Skeleton h={240} />
  const { people, roles, can_manage } = query.data

  return (
    <>
      <Card className="gap-4">
        <h2 className="t-card">Кто может входить</h2>
        <div className="flex flex-col">
          {people.map((person) => (
            <div
              key={person.id}
              className="border-line flex flex-wrap items-center gap-x-4 gap-y-2 border-t py-3 first:border-t-0"
            >
              <div className="min-w-[200px] flex-1">
                <div className="flex flex-wrap items-center gap-1.5 t-label">
                  {person.name || `Telegram ${person.telegram_id}`}
                  {person.username ? (
                    <span className="text-muted font-normal">@{person.username}</span>
                  ) : null}
                  {person.is_me ? <Badge tone="accent">вы</Badge> : null}
                  {person.is_emergency ? (
                    <Badge tone="warn" className="cursor-help">
                      <span title="Задан при установке на сервере, входит всегда">
                        с сервера
                      </span>
                    </Badge>
                  ) : null}
                  {!person.is_active ? <Badge tone="err">отключён</Badge> : null}
                </div>
                <div className="t-caption">
                  ID {person.telegram_id} ·{' '}
                  {person.last_login_at
                    ? `последний вход ${dateTime(person.last_login_at)}`
                    : 'ещё не входил'}
                </div>
              </div>

              {can_manage && !person.is_me ? (
                <div className="flex flex-wrap items-center gap-2">
                  <div className="w-[170px]">
                    <Select
                      value={person.role}
                      onChange={(role) => change.run({ id: person.id, role })}
                      options={roles}
                    />
                  </div>
                  <Button
                    disabled={change.busy}
                    onClick={() => change.run({ id: person.id, is_active: !person.is_active })}
                  >
                    {person.is_active ? 'Отключить' : 'Включить'}
                  </Button>
                  {!person.is_active ? (
                    <Button
                      variant="danger"
                      disabled={remove.busy}
                      onClick={() => remove.run(person.id)}
                    >
                      Удалить
                    </Button>
                  ) : null}
                </div>
              ) : (
                <Badge tone="neutral">{person.role_label}</Badge>
              )}
            </div>
          ))}
        </div>
        <div className="t-caption">
          Владелец выдаёт доступ, администратор работает со всем остальным, наблюдатель только
          смотрит и выгружает. Отключённый выходит из панели сразу на всех устройствах.
        </div>
      </Card>

      {can_manage ? (
        <Card className="gap-5">
          <div>
            <h2 className="t-card">Пригласить по ссылке</h2>
            <div className="t-caption mt-1">
              Самый простой способ: свой Telegram ID сотрудник не знает, а по ссылке бот увидит
              его сам. Ссылка одноразовая и действует сутки.
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <div className="w-[190px]">
                <Select value={inviteRole} onChange={setInviteRole} options={roles} />
              </div>
              <Button className="h-10" variant="primary" disabled={invite.busy} onClick={() => invite.run()}>
                Создать ссылку
              </Button>
            </div>
            {link ? (
              <div className="mt-3">
                <CopyLine value={link} />
              </div>
            ) : null}
          </div>

          <div className="border-line border-t pt-4">
            <h2 className="t-card">Или по Telegram ID</h2>
            <div className="mt-2 flex flex-wrap items-end gap-2">
              <div className="min-w-[220px] flex-1">
                <Field>
                  <Input value={who} onChange={setWho} placeholder="Telegram ID или @username" />
                </Field>
              </div>
              <div className="w-[190px]">
                <Select value={grantRole} onChange={setGrantRole} options={roles} />
              </div>
              <Button className="h-10" disabled={!who.trim() || grant.busy} onClick={() => grant.run()}>
                Выдать доступ
              </Button>
            </div>
            <div className="t-caption mt-1.5">
              По @username находится только тот, кто писал боту.
            </div>
          </div>
        </Card>
      ) : null}
    </>
  )
}
