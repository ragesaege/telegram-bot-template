/** Оферта и политика: образец, текст и публикация.
 *
 * Новая редакция — отдельный переключатель, а не следствие правки: её
 * номер входит в адрес документа, и в согласии видно, что человек читал.
 * Опечатка новой редакции не заслуживает, новая цена или условия — да.
 */

import { useQuery } from '@tanstack/react-query'
import { ExternalLink } from 'lucide-react'
import { useState } from 'react'

import { api } from '@/shared/api/client'
import { cn } from '@/shared/lib/cn'
import { dateTime, num } from '@/shared/lib/format'
import { useAction } from '@/shared/lib/useAction'
import {
  Badge,
  Button,
  Card,
  Field,
  FieldBox,
  Input,
  Notice,
  SectionLabel,
  Skeleton,
  Textarea,
  Toggle,
} from '@/shared/ui/primitives'
import { PageHeader } from '@/widgets/Layout'

interface LegalDocument {
  kind: string
  label: string
  title: string
  body: string
  version: number
  is_published: boolean
  updated_at: string | null
  length: number
  url: string
  /** Образец с пропусками [ВПИШИТЕ: …]. Пока они есть, не публикуется */
  sample: string
}

const KEY = ['documents']

export function DocumentsPage() {
  const { data, isLoading } = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<{ documents: LegalDocument[] }>('/documents'),
  })

  if (isLoading || !data) {
    return (
      <>
        <PageHeader title="Документы" />
        <Skeleton h={280} />
      </>
    )
  }

  return (
    <>
      <PageHeader
        title="Документы"
        subtitle="Оферта и политика. Ссылки на них стоят на странице оплаты: покупатель соглашается с ними до платежа. Без опубликованной оферты оплата не откроется."
      />

      <DocumentTabs documents={data.documents} />
    </>
  )
}

/** Документы вкладками: открыт один, у каждой вкладки видно, опубликован ли.
 *  Два огромных поля подряд читались как одна бесконечная простыня. */
function DocumentTabs({ documents }: { documents: LegalDocument[] }) {
  const [active, setActive] = useState(documents[0]?.kind ?? '')
  const current = documents.find((document) => document.kind === active) ?? documents[0]
  if (!current) return null

  return (
    <div className="flex flex-col gap-4">
      <div className="border-line flex border-b md:gap-1">
        {documents.map((document) => (
          <button
            key={document.kind}
            type="button"
            onClick={() => setActive(document.kind)}
            className={cn(
              '-mb-px flex items-center gap-2 border-b-2 px-3 pt-1 pb-2.5 text-left text-sm transition max-md:px-2 max-md:text-caption',
              document.kind === current.kind
                ? 'border-accent text-ink font-medium'
                : 'text-muted hover:text-ink border-transparent',
            )}
          >
            <span
              className={cn(
                'size-2 shrink-0 rounded-full',
                document.is_published ? 'bg-ok' : 'bg-warn',
              )}
              title={document.is_published ? 'опубликован' : 'не опубликован'}
            />
            {document.label}
          </button>
        ))}
      </div>
      {/* Прячем, а не убираем: несохранённый текст переживает смену вкладки */}
      {documents.map((document) => (
        <div key={document.kind} hidden={document.kind !== current.kind}>
          <DocumentCard document={document} />
        </div>
      ))}
    </div>
  )
}

function DocumentCard({ document }: { document: LegalDocument }) {
  const [title, setTitle] = useState(document.title)
  const [body, setBody] = useState(document.body)
  const [changed, setChanged] = useState(false)

  const save = useAction(
    (publish: boolean) =>
      api.post(`/documents/${document.kind}`, {
        title,
        body,
        publish,
        new_version: publish && changed,
      }),
    { onDone: () => setChanged(false), invalidate: [KEY, ['overview'], ['warnings'], ['integrations'], ['products'], ['payments']] },
  )

  return (
    <Card className="gap-4">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-[220px] flex-1">
          <div className="t-card">{document.label}</div>
          <div className="t-caption mt-0.5">
            {document.version > 0
              ? `редакция ${document.version} · ${num(document.length)} символов · изменён ${dateTime(document.updated_at)}`
              : 'текста ещё нет'}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={document.is_published ? 'ok' : 'neutral'}>
            {document.is_published ? 'опубликован' : 'черновик'}
          </Badge>
          {document.url && (
            <Button onClick={() => window.open(document.url, '_blank')}>
              <ExternalLink size={15} strokeWidth={1.75} /> Открыть
            </Button>
          )}
        </div>
      </div>

      {!document.is_published ? (
        <Notice tone="warn">Документ не опубликован: по его адресу людям нечего прочитать.</Notice>
      ) : null}
      {body.trim() ? null : (
        <div className="bg-surface-2 flex flex-wrap items-center gap-3 rounded-control px-4 py-3">
          <div className="t-caption min-w-[200px] flex-1">
            Нет своего текста? Возьмите образец и впишите данные там, где стоит [ВПИШИТЕ]. Это
            заготовка, а не готовый договор: перед продажами покажите её юристу.
          </div>
          <Button onClick={() => setBody(document.sample)}>Вставить образец</Button>
        </div>
      )}

      <Field label="Заголовок">
        <Input value={title} onChange={setTitle} />
      </Field>

      <div className="flex flex-col gap-1.5">
        <SectionLabel>Текст</SectionLabel>
        <FieldBox>
          <Textarea value={body} onChange={setBody} rows={18} mono />
        </FieldBox>
        {/* Разметка минимальная и предсказуемая: владелец правит текст
            в обычном поле, а не в редакторе с кнопками. */}
        <div className="t-caption">
          Разметка: <code>#</code> — крупный заголовок, <code>##</code> — заголовок
          раздела, пустая строка — новый абзац, строка с тире — пункт списка.
          Нумерованные пункты вида «3.1.» оформляются сами.
        </div>
      </div>

      {document.is_published ? (
        <Toggle on={changed} onChange={setChanged} label="Изменились условия: это новая редакция" />
      ) : null}

      <div className="flex flex-wrap gap-2">
        <Button variant="primary" disabled={save.busy} onClick={() => save.run(true)}>
          Сохранить и опубликовать
        </Button>
        <Button disabled={save.busy} onClick={() => save.run(false)}>
          {document.is_published ? 'Снять с публикации' : 'Сохранить как черновик'}
        </Button>
      </div>
    </Card>
  )
}
