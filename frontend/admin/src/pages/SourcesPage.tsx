/** Метки: ссылки для площадок и отчёт по ним. */

import { useQuery } from '@tanstack/react-query'
import { ChevronRight, Copy, Plus, QrCode } from 'lucide-react'
import { Fragment, useCallback, useState, useSyncExternalStore } from 'react'

import { api } from '@/shared/api/client'
import { cn } from '@/shared/lib/cn'
import { num, percent } from '@/shared/lib/format'
import { useAction } from '@/shared/lib/useAction'
import {
  Badge,
  Button,
  Card,
  Chips,
  Facts,
  Field,
  ImageViewer,
  Input,
  Notice,
  Skeleton,
  TBody,
  TCell,
  THead,
  TRow,
  Table,
  Toggle,
} from '@/shared/ui/primitives'
import { useToast } from '@/shared/ui/toast'
import { PageHeader } from '@/widgets/Layout'

interface Funnel {
  started: number
  opened: number
  clicked: number
  paid: number
  conversion: number
}

interface Source {
  id: number
  code: string
  title: string
  note: string | null
  is_active: boolean
  link: string
  funnel: Funnel
}

interface SourcesData {
  sources: Source[]
  direct: Funnel
  unknown: string[]
  periods: { value: number; title: string }[]
  days: number
  bot_username: string
}

const KEY = ['sources']

/** Шаги те же и в том же порядке, что «Путь клиента» на сводке. */
const STEPS: { key: 'started' | 'opened' | 'clicked' | 'paid'; label: string }[] = [
  { key: 'started', label: 'Зашли в бота' },
  { key: 'opened', label: 'Открыли тариф' },
  { key: 'clicked', label: 'Нажали «Оплатить»' },
  { key: 'paid', label: 'Оплатили' },
]
const CONVERSION = 'Сквозная конверсия'

const PHONE = '(max-width: 767px)'

/** На телефоне таблица из шести колонок не помещается, там карточки. */
function useIsPhone() {
  return useSyncExternalStore(
    (notify) => {
      const query = window.matchMedia(PHONE)
      query.addEventListener('change', notify)
      return () => query.removeEventListener('change', notify)
    },
    () => window.matchMedia(PHONE).matches,
  )
}

export function SourcesPage() {
  // Правка метки раскрывается под её же строкой: карточки всех меток
  // разом превращали страницу в простыню, по которой надо было искать
  // ту, что только что смотрел в таблице.
  const [days, setDays] = useState('0')
  const [adding, setAdding] = useState(false)
  const [open, setOpen] = useState<number | null>(null)
  const isPhone = useIsPhone()

  const { data, isLoading } = useQuery({
    queryKey: [...KEY, days],
    queryFn: () => api.get<SourcesData>(`/sources?days=${days}`),
  })

  if (isLoading || !data) {
    return (
      <>
        <PageHeader title="Метки" />
        <Skeleton h={280} />
      </>
    )
  }

  return (
    <>
      <PageHeader
        title="Метки"
        subtitle="Откуда приходят люди и сколько из них покупают."
        actions={
          <Button variant="primary" onClick={() => setAdding((v) => !v)}>
            <Plus size={16} strokeWidth={2} /> Добавить метку
          </Button>
        }
      />

      {!data.bot_username && (
        <div className="mb-4">
          <Notice tone="warn">
            Ссылки появятся, когда вы подключите бота: в них стоит его имя.
          </Notice>
        </div>
      )}

      {/* Период обязателен: метка, работавшая полгода, и запущенная вчера
          стоят в одной таблице и без него выглядят сопоставимо. */}
      <Chips
        value={days}
        onChange={setDays}
        items={data.periods.map((item) => ({
          value: String(item.value),
          label: item.title,
        }))}
      />

      {adding && <NewSourceCard onDone={() => setAdding(false)} />}

      {isPhone ? (
        <div className="flex flex-col gap-3">
          {data.sources.map((source) => (
            <PhoneCard
              key={source.id}
              source={source}
              open={open === source.id}
              onToggle={() => setOpen(open === source.id ? null : source.id)}
              onClose={() => setOpen(null)}
            />
          ))}
          <Card className="gap-3">
            <div className="text-muted font-medium">Пришли сами, без метки</div>
            <FunnelList funnel={data.direct} />
          </Card>
        </div>
      ) : (
        <Table>
          <THead
            columns={[
              'Метка',
              ...STEPS.map((step) => ({ label: step.label, right: true })),
              { label: CONVERSION, right: true },
            ]}
          />
          <TBody>
            {data.sources.map((source) => (
              <Fragment key={source.id}>
              <TRow onClick={() => setOpen(open === source.id ? null : source.id)}>
                <TCell>
                  <div className="flex items-center gap-2">
                    <ChevronRight
                      size={14}
                      className={cn(
                        'text-faint shrink-0 transition',
                        open === source.id && 'rotate-90',
                      )}
                    />
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="font-medium">{source.title}</span>
                        {!source.is_active && <Badge>выключена</Badge>}
                      </div>
                      <div className="t-caption">{source.code}</div>
                    </div>
                  </div>
                </TCell>
                <FunnelCells funnel={source.funnel} />
              </TRow>
              {open === source.id && (
                <tr>
                  <td colSpan={6} className="bg-row-hover border-line border-b p-4">
                    <SourceEditor source={source} onClose={() => setOpen(null)} />
                  </td>
                </tr>
              )}
              </Fragment>
            ))}

            <TRow>
              <TCell>
                <span className="text-muted">Пришли сами, без метки</span>
              </TCell>
              <FunnelCells funnel={data.direct} />
            </TRow>
          </TBody>
        </Table>
      )}

      {data.unknown.length > 0 && (
        <div className="mt-4">
          <Notice tone="warn">
            Люди приходят с метками, которых нет в списке: {data.unknown.join(', ')}.
            Скорее всего, ссылку собрали вручную — заведите метку, иначе эти
            переходы не попадут в отчёт.
          </Notice>
        </div>
      )}

    </>
  )
}

function FunnelCells({ funnel }: { funnel: Funnel }) {
  return (
    <>
      {STEPS.map((step) => (
        <TCell key={step.key} right>
          {num(funnel[step.key])}
        </TCell>
      ))}
      <TCell right nowrap>
        {percent(funnel.conversion)}
      </TCell>
    </>
  )
}

function FunnelList({ funnel }: { funnel: Funnel }) {
  return (
    <Facts
      rows={[
        ...STEPS.map((step) => ({ label: step.label, value: num(funnel[step.key]) })),
        {
          label: CONVERSION,
          value: <span className="text-accent font-semibold">{percent(funnel.conversion)}</span>,
        },
      ]}
    />
  )
}

function PhoneCard({
  source,
  open,
  onToggle,
  onClose,
}: {
  source: Source
  open: boolean
  onToggle: () => void
  onClose: () => void
}) {
  return (
    <Card className="gap-3">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className="flex w-full items-center gap-2 text-left"
      >
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-medium break-words">{source.title}</span>
            {!source.is_active && <Badge>выключена</Badge>}
          </span>
          <span className="t-caption block break-all">{source.code}</span>
        </span>
        <ChevronRight
          size={18}
          className={cn('text-faint shrink-0 transition', open && 'rotate-90')}
        />
      </button>
      <FunnelList funnel={source.funnel} />
      {open && (
        <div className="border-line border-t pt-4">
          <SourceEditor source={source} onClose={onClose} />
        </div>
      )}
    </Card>
  )
}

function NewSourceCard({ onDone }: { onDone: () => void }) {
  const [code, setCode] = useState('')
  const [title, setTitle] = useState('')
  const [note, setNote] = useState('')

  const create = useAction(() => api.post('/sources', { code, title, note }), {
    invalidate: [KEY],
    onDone,
  })

  return (
    <Card className="mb-4 gap-4">
      <h2 className="t-card">Новая метка</h2>

      <div className="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(200px,1fr))]">
        <Field label="Код" hint="Латиница, цифры, дефис. Он попадёт в ссылку">
          <Input value={code} onChange={setCode} placeholder="vk_lepka" />
        </Field>
        <Field label="Название" hint="Для вас, в ссылку не попадает">
          <Input value={title} onChange={setTitle} placeholder="Группа про лепку ВКонтакте" />
        </Field>
        <Field label="Заметка">
          <Input value={note} onChange={setNote} placeholder="пост 12 марта" />
        </Field>
      </div>

      <div className="flex flex-wrap gap-2">
        <Button
          variant="primary"
          disabled={!code || !title || create.busy}
          onClick={() => create.run()}
        >
          Создать
        </Button>
        <Button onClick={onDone}>Отмена</Button>
      </div>
    </Card>
  )
}

function SourceEditor({ source, onClose }: { source: Source; onClose: () => void }) {
  const toast = useToast()
  const [title, setTitle] = useState(source.title)
  const [note, setNote] = useState(source.note ?? '')
  const [isActive, setIsActive] = useState(source.is_active)
  const [qr, setQr] = useState(false)
  const closeQr = useCallback(() => setQr(false), [])

  const save = useAction(
    () => api.patch(`/sources/${source.id}`, { title, note, is_active: isActive }),
    { invalidate: [KEY], onDone: onClose },
  )
  const remove = useAction(() => api.delete(`/sources/${source.id}`), { invalidate: [KEY] })

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(source.link)
      toast('Ссылка скопирована.')
    } catch {
      toast('Браузер не дал скопировать — выделите ссылку вручную.', 'err')
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1 max-md:basis-full">
          <div className="t-caption break-all">
            Ссылка: <span className="text-ink select-all">{source.link}</span>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button onClick={copy}>
            <Copy size={15} strokeWidth={1.75} /> Скопировать
          </Button>
          <Button onClick={() => setQr(true)}>
            <QrCode size={15} strokeWidth={1.75} /> QR-код
          </Button>
        </div>
      </div>

      <div className="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(200px,1fr))]">
        <Field label="Название">
          <Input value={title} onChange={setTitle} />
        </Field>
        <Field label="Заметка">
          <Input value={note} onChange={setNote} />
        </Field>
      </div>

      <Toggle on={isActive} onChange={setIsActive} label="Метка используется" />

      <div className="flex flex-wrap gap-2">
        <Button variant="primary" disabled={save.busy} onClick={() => save.run()}>
          Сохранить
        </Button>
        <Button
          variant="danger"
          disabled={remove.busy}
          onClick={() => {
            if (
              confirm(
                'Удалить метку? Люди, пришедшие по ней, останутся — пропадёт ' +
                  'только название, и в отчёте она станет «неизвестным кодом».',
              )
            )
              remove.run()
          }}
        >
          Удалить
        </Button>
        <Button onClick={onClose}>Свернуть</Button>
      </div>

      {qr ? (
        <ImageViewer
          src={`/api/sources/${source.code}/qr.svg`}
          alt={`QR-код метки «${source.title}»`}
          fileName={`qr-${source.code}.svg`}
          onClose={closeQr}
        />
      ) : null}
    </div>
  )
}
