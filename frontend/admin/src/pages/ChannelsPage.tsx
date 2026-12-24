/**
 * Каналы курсов.
 *
 * Бот сам записывает сюда каждый канал, где его сделали администратором,
 * а здесь решают, какие из них выдавать покупателям. Кнопка «Добавить
 * канал» открывает Telegram: он покажет каналы владельца и сам отметит
 * права, которые нужны боту.
 *
 * Какой тариф открывает канал, задаётся в разделе «Тарифы».
 */

import { useQuery } from '@tanstack/react-query'
import { ExternalLink, Info, Plus, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'

import { Undelivered, type UndeliveredItem } from '@/features/channels/Undelivered'
import { CopyLine } from '@/features/connections/parts'
import { api } from '@/shared/api/client'
import { dateTime } from '@/shared/lib/format'
import { ONBOARDING } from '@/shared/lib/onboarding'
import { useAction } from '@/shared/lib/useAction'
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Field,
  Input,
  Notice,
  Skeleton,
  Toggle,
  buttonClass,
} from '@/shared/ui/primitives'
import { Modal } from '@/shared/ui/Modal'
import { PageHeader } from '@/widgets/Layout'

interface Channel {
  id: number
  chat_id: number
  title: string
  username: string | null
  invite_url: string | null
  is_active: boolean
  bot_is_admin: boolean
  tariffs: string[]
  button_title: string | null
  button_label: string
  status_label: string
  status_tone: 'ok' | 'warn' | 'danger' | 'neutral'
  advice: string
  checked_at: string | null
}

interface ChannelsData {
  channels: Channel[]
  /** Открывает в Telegram выбор канала. Пусто — бот ещё не подключён */
  add_link: string
  undelivered: UndeliveredItem[]
}

const KEY = ['channels']
const TOUCHED = [KEY, ['overview'], ['warnings'], ONBOARDING]

const TONE = { ok: 'ok', warn: 'warn', danger: 'err', neutral: 'neutral' } as const

export function ChannelsPage() {
  const [adding, setAdding] = useState(false)
  const { data, isLoading } = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<ChannelsData>('/channels'),
  })

  if (isLoading || !data) {
    return (
      <>
        <PageHeader title="Каналы" />
        <Skeleton h={220} />
      </>
    )
  }

  return (
    <>
      <PageHeader
        title="Каналы"
        subtitle="Закрытые каналы. Бот находит их сам, здесь — выдаётся ли канал покупателям. Какой тариф его открывает, настраивается в разделе «Тарифы»."
        actions={
          <Button variant="primary" onClick={() => setAdding(true)}>
            <Plus size={16} strokeWidth={2} /> Добавить канал
          </Button>
        }
      />

      {adding && (
        <AddChannelDialog
          onDone={() => setAdding(false)}
          known={data.channels.length}
          link={data.add_link}
        />
      )}

      {data.undelivered.length > 0 ? (
        <div className="mb-5">
          <Undelivered items={data.undelivered} invalidate={[KEY]} />
        </div>
      ) : null}

      {data.channels.length === 0 ? (
        <Card>
          <EmptyState
            title="Каналов пока нет"
            hint="Нажмите «Добавить канал» и выберите его в Telegram. Канал появится здесь сам через несколько секунд."
          />
        </Card>
      ) : (
        <div className="grid items-start gap-4 [grid-template-columns:repeat(auto-fit,minmax(340px,1fr))]">
          {data.channels.map((channel) => (
            <ChannelCard key={channel.id} channel={channel} />
          ))}
        </div>
      )}

      <div className="t-caption mt-5 flex items-start gap-2">
        <Info size={15} className="mt-0.5 shrink-0" />
        <span>
          Вход в канал по заявке: человек нажимает ссылку, бот проверяет, что доступ открыт
          именно ему, и впускает. Пересланная ссылка чужого не впустит.
        </span>
      </div>
    </>
  )
}

function AddChannelDialog({
  onDone,
  known,
  link,
}: {
  onDone: () => void
  known: number
  link: string
}) {
  const [ref, setRef] = useState('')
  const add = useAction(() => api.post('/channels', { ref }), {
    invalidate: TOUCHED,
    onDone,
  })
  // Пока окно открыто, список перечитывается: канал появляется сам,
  // как только бота сделали администратором.
  const { data } = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<ChannelsData>('/channels'),
    refetchInterval: 4000,
  })
  const appeared = (data?.channels.length ?? known) > known

  return (
    <Modal
      wide
      title="Добавить канал"
      onClose={onDone}
      footer={<Button variant="primary" onClick={onDone}>Готово</Button>}
    >
      <div className="flex flex-col gap-5">
        {link ? (
          <div className="bg-accent-soft rounded-card px-5 py-4">
            <div className="t-card">Выберите канал в Telegram</div>
            <div className="t-caption mt-1">
              Telegram покажет ваши каналы и сам отметит нужные права. Ничего не снимайте и
              подтвердите. Канал должен быть частным, а вы его владельцем.
            </div>
            <a
              href={link}
              target="_blank"
              rel="noreferrer"
              className={buttonClass('primary', 'mt-3')}
            >
              <ExternalLink size={16} strokeWidth={1.75} /> Выбрать канал
            </a>
          </div>
        ) : (
          <Notice tone="warn">
            Сначала подключите бота в разделе{' '}
            <Link to="/connections" className="underline">
              «Подключения»
            </Link>
            .
          </Notice>
        )}
        {appeared ? (
          <Notice tone="warn">Новый канал появился в списке. Закройте окно и включите выдачу.</Notice>
        ) : (
          <div className="t-caption">Ждём канал… Это окно можно не закрывать.</div>
        )}
        <details>
          <summary className="text-accent cursor-pointer text-caption">Канал не появился?</summary>
          <div className="mt-3 flex flex-col gap-2">
            <Field label="@имя канала или его номер" hint="Например @my_channel или -1001234567890">
              <div className="flex gap-2">
                <Input value={ref} onChange={setRef} placeholder="@имя_канала" />
                <Button variant="primary" disabled={!ref.trim() || add.busy} onClick={() => add.run()}>
                  Добавить
                </Button>
              </div>
            </Field>
            <div className="t-caption">
              Можно и вручную: в Telegram откройте канал → Управление каналом → Администраторы,
              добавьте бота и включите «Добавление подписчиков». Если бот там уже есть, уберите его
              и добавьте снова: канал появится сам.
            </div>
          </div>
        </details>
      </div>
    </Modal>
  )
}

function ChannelCard({ channel }: { channel: Channel }) {
  const [button, setButton] = useState(channel.button_title ?? '')

  const toggle = useAction(
    (active: boolean) => api.post(`/channels/${channel.id}/toggle`, { active }),
    { invalidate: TOUCHED },
  )
  const check = useAction(() => api.post(`/channels/${channel.id}/check`), { invalidate: TOUCHED })
  const renew = useAction(() => api.post(`/channels/${channel.id}/link`), { invalidate: TOUCHED })
  const saveButton = useAction(
    () => api.post(`/channels/${channel.id}/button`, { button_title: button.trim() }),
    { invalidate: [KEY] },
  )
  const remove = useAction(() => api.delete(`/channels/${channel.id}`), {
    invalidate: TOUCHED,
  })

  return (
    <Card className="gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="t-card">{channel.title}</span>
        <Badge tone={TONE[channel.status_tone]}>{channel.status_label}</Badge>
      </div>

      <div className="t-caption">
        {channel.username ? `@${channel.username} · ` : ''}id {channel.chat_id}
        {channel.checked_at ? ` · проверен ${dateTime(channel.checked_at)}` : ''}
      </div>

      {channel.advice ? (
        <Notice tone={channel.status_tone === 'danger' ? 'err' : 'warn'}>{channel.advice}</Notice>
      ) : null}
      <div>
        <Button disabled={check.busy} onClick={() => check.run()}>
          {check.busy ? 'Проверяем…' : 'Проверить'}
        </Button>
      </div>

      <div className="t-caption">
        {channel.tariffs.length > 0
          ? `Открывается тарифами: ${channel.tariffs.join(', ')}`
          : 'Пока не входит ни в один тариф: отметьте его в разделе «Тарифы».'}
      </div>

      <Field
        label="Название на кнопке в боте"
        hint={`Коротко, до 24 знаков. Сейчас на кнопке: «${channel.button_label}»`}
      >
        <div className="flex gap-2">
          <Input value={button} onChange={setButton} placeholder={channel.button_label} />
          <Button
            disabled={saveButton.busy || button.trim() === (channel.button_title ?? '')}
            onClick={() => saveButton.run()}
          >
            Сохранить
          </Button>
        </div>
      </Field>

      {channel.invite_url ? (
        <details>
          <summary className="cursor-pointer t-label">Ссылка для вступления</summary>
          <div className="mt-3 flex flex-col gap-3">
            <CopyLine value={channel.invite_url} />
            <div className="t-caption">
              Бот присылает её сам. Войти по ней может только тот, у кого открыт доступ.
            </div>
            <div>
              <Button
                disabled={renew.busy}
                onClick={() => {
                  if (
                    confirm(
                      'Выпустить новую ссылку? Прежняя перестанет работать. Кто ещё не вошёл, найдёт новую по команде /menu.',
                    )
                  )
                    renew.run()
                }}
              >
                Выпустить новую
              </Button>
            </div>
          </div>
        </details>
      ) : null}

      <div className="bg-line h-px" />

      <Toggle
        on={channel.is_active}
        busy={toggle.busy}
        onChange={(value) => toggle.run(value)}
        label={channel.is_active ? 'Выдаётся покупателям' : 'Не выдаётся'}
      />

      <div>
        <Button
          variant="danger"
          disabled={remove.busy}
          onClick={() => {
            if (
              confirm(
                `Убрать «${channel.title}» из списка? Если бот всё ещё его администратор, канал появится снова.`,
              )
            )
              remove.run()
          }}
        >
          <Trash2 size={15} strokeWidth={1.75} /> Убрать из списка
        </Button>
      </div>
    </Card>
  )
}
