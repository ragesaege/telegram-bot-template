/**
 * Сообщения бота: все тексты и кнопки на одном холсте.
 *
 * Слева холст: каждое сообщение — карточка, стрелки — куда ведут кнопки.
 * Нажали на карточку — справа её редактор. Карточки двигаются мышью,
 * их место запоминается на сервере и одинаково у всех, кто работает
 * в панели.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ReactFlowProvider, useReactFlow, type Edge } from '@xyflow/react'
import { LayoutGrid, Maximize2, Minimize2, Plus } from 'lucide-react'
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router-dom'

import {
  FunnelActionsContext,
  FunnelCanvas,
  type FunnelActions,
} from '@/features/funnel/canvas'
import { BlockEditor, editorKey, useUnsaved } from '@/features/funnel/editor'
import { toFlow, type FunnelData } from '@/features/funnel/model'
import { PublishBar } from '@/features/funnel/publish'
import { RemindersSheet } from '@/features/funnel/reminders'
import { api, ApiError } from '@/shared/api/client'
import { useCanEdit } from '@/shared/lib/me'
import { useAction } from '@/shared/lib/useAction'
import { Button, Chips, Skeleton } from '@/shared/ui/primitives'
import { Modal } from '@/shared/ui/Modal'
import { useToast } from '@/shared/ui/toast'
import { PageHeader } from '@/widgets/Layout'

const KEY = ['funnel']

const ACCEPT: Record<string, string> = {
  photo: 'image/jpeg,image/png,image/webp',
  video: 'video/*',
  video_note: 'video/mp4',
  audio: 'audio/*',
  document: '.pdf,.doc,.docx,.xls,.xlsx,.zip,.txt,application/pdf',
}

export function FunnelPage() {
  // Лист живёт в адресе: ссылку на напоминания можно переслать, а «назад»
  // возвращает на тот же лист.
  const [params, setParams] = useSearchParams()
  const sheet = params.get('sheet') === 'reminders' ? 'reminders' : 'funnel'
  const tabs = (
    <div className="mb-4">
      <Chips
        value={sheet}
        onChange={(next) => setParams(next === 'reminders' ? { sheet: next } : {}, { replace: true })}
        items={[
          { value: 'funnel', label: 'Воронка' },
          { value: 'reminders', label: 'Напоминания' },
        ]}
      />
    </div>
  )

  if (sheet === 'reminders') {
    return (
      <>
        <PageHeader
          title="Сообщения бота"
          subtitle="Что бот пишет клиентам сам, через заданное время. Нажмите на напоминание, чтобы изменить."
        />
        {tabs}
        <RemindersSheet />
      </>
    )
  }

  return (
    <ReactFlowProvider>
      <Funnel tabs={tabs} />
    </ReactFlowProvider>
  )
}

function Funnel({ tabs }: { tabs: ReactNode }) {
  const client = useQueryClient()
  const toast = useToast()
  const canEdit = useCanEdit()
  const [selected, setSelected] = useState<string | null>(null)
  const [full, setFull] = useState(false)
  const [fitKey, setFitKey] = useState(0)
  const [deleting, setDeleting] = useState<string | null>(null)
  const unsaved = useUnsaved(() => setSelected(null))
  const fileInput = useRef<HTMLInputElement>(null)
  const pendingMedia = useRef<{ key: string; kind: string } | null>(null)
  const reactFlow = useReactFlow()

  const { data, isLoading } = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<FunnelData>('/funnel'),
  })

  // Escape закрывает режим во весь экран
  useEffect(() => {
    if (!full) return
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && setFull(false)
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [full])

  const flow = useMemo(() => (data ? toFlow(data.blocks) : { nodes: [], edges: [] }), [data])
  const block = data?.blocks.find((b) => b.key === selected) ?? null

  const create = useAction(
    (body: { source?: string; x?: number; y?: number }) =>
      api.post<{ key: string; message: string }>('/funnel/blocks', body).then((result) => {
        setSelected(result.key)
        return result
      }),
    { invalidate: [KEY] },
  )
  const relayout = useAction(() =>
    api
      .post('/funnel/layout/reset')
      .then(() => client.invalidateQueries({ queryKey: KEY }))
      .then(() => setFitKey((value) => value + 1)),
  )

  const duplicate = useAction(
    (key: string) =>
      api.post<{ key: string; message: string }>(`/funnel/blocks/${key}/duplicate`).then((result) => {
        setSelected(result.key)
        return result
      }),
    { invalidate: [KEY] },
  )
  const resetBlock = useAction((key: string) => api.post(`/funnel/blocks/${key}/reset`), {
    invalidate: [KEY],
  })
  const remove = useAction((key: string) => api.delete(`/funnel/blocks/${key}`), {
    invalidate: [KEY],
    onDone: () => {
      setDeleting(null)
      setSelected(null)
    },
  })
  const upload = useAction(
    ({ key, kind, file }: { key: string; kind: string; file: File }) => {
      const form = new FormData()
      form.append('file', file)
      return api.upload(`/funnel/blocks/${key}/media?kind=${kind}`, form)
    },
    { invalidate: [KEY] },
  )

  const latest = useRef({
    duplicate: duplicate.run,
    detach: (_id: string) => {},
    reset: (_key: string) => {},
  })
  latest.current = {
    duplicate: duplicate.run,
    reset: (key: string) => {
      if (confirm('Вернуть исходный текст этого сообщения? Ваши кнопки останутся.')) resetBlock.run(key)
    },
    detach: (edgeId: string) => {
      const edge = flow.edges.find((item) => item.id === edgeId)
      if (edge) disconnect(edge, false)
    },
  }

  const actions = useMemo<FunnelActions>(
    () => ({
      edit: setSelected,
      duplicate: (key) => latest.current.duplicate(key),
      detach: (edgeId) => latest.current.detach(edgeId),
      reset: (key) => latest.current.reset(key),
      askDelete: setDeleting,
      pickMedia: (key, kind) => {
        pendingMedia.current = { key, kind }
        const input = fileInput.current
        if (!input) return
        input.accept = ACCEPT[kind] ?? ''
        input.click()
      },
    }),
    [],
  )

  /** Сохранить кнопки блока сразу, без редактора: так работает холст. */
  async function saveButtons(key: string, buttons: unknown[]) {
    if (!canEdit) return
    try {
      await api.patch(`/funnel/blocks/${key}`, { buttons })
      await client.invalidateQueries({ queryKey: KEY })
    } catch (error) {
      toast(error instanceof ApiError ? error.message : 'Не удалось сохранить связь.', 'err')
    }
  }

  function connect(source: string, handle: string | null, target: string) {
    if (!data) return
    const from = data.blocks.find((b) => b.key === source)
    const to = data.blocks.find((b) => b.key === target)
    if (!from || !to || source === target) return
    if (!to.targetable) {
      toast(`В «${to.title}» кнопкой попасть нельзя: бот показывает его сам.`, 'err')
      return
    }

    if (handle === 'new') {
      void saveButtons(source, [
        ...from.buttons,
        { text: to.title.slice(0, 40), kind: 'block', target, url: null },
      ])
      return
    }
    if (handle?.startsWith('btn:')) {
      const id = handle.slice(4)
      const button = from.buttons.find((b) => b.id === id)
      if (!button || button.kind !== 'block') {
        toast('Эта кнопка ведёт туда, куда её направил бот, её не перецепить.', 'err')
        return
      }
      void saveButtons(
        source,
        from.buttons.map((b) => (b.id === id ? { ...b, target } : b)),
      )
    }
  }

  function disconnect(edge: Edge, ask = true) {
    if (!data || !edge.data?.own) return
    const from = data.blocks.find((b) => b.key === edge.source)
    if (!from) return
    const id = edge.data.buttonId as string
    if (
      ask &&
      !confirm('Отцепить кнопку? Она останется в блоке, но бот её не покажет, пока не подключите.')
    )
      return
    void saveButtons(
      edge.source,
      from.buttons.map((b) => (b.id === id ? { ...b, target: null } : b)),
    )
  }

  function move(key: string, position: { x: number; y: number }) {
    if (!canEdit) return
    // Положение сохраняем молча и без перечитывания: холст уже стоит как надо
    client.setQueryData<FunnelData>(KEY, (old) =>
      old
        ? {
            ...old,
            blocks: old.blocks.map((b) => (b.key === key ? { ...b, ...position } : b)),
          }
        : old,
    )
    api.post(`/funnel/blocks/${key}/position`, position).catch(() => undefined)
  }

  if (isLoading || !data) {
    return (
      <>
        <PageHeader title="Сообщения бота" />
        <Skeleton h={520} />
      </>
    )
  }

  return (
    <>
      <PageHeader
        title="Сообщения бота"
        subtitle="Все тексты и кнопки бота. Нажмите на блок, чтобы изменить. Число в углу — сколько клиентов видели сообщение."
        actions={
          <>
            <Button
              variant="primary"
              disabled={create.busy}
              onClick={() => {
                // Новый блок появляется посреди того, что сейчас на экране
                const box = document.querySelector('.react-flow')?.getBoundingClientRect()
                const center = box
                  ? reactFlow.screenToFlowPosition({
                      x: box.left + box.width / 2,
                      y: box.top + box.height / 2,
                    })
                  : undefined
                create.run(center ? { x: center.x - 118, y: center.y - 60 } : {})
              }}
            >
              <Plus size={16} strokeWidth={2} /> Новый блок
            </Button>
            <Button
              disabled={relayout.busy}
              title="Вернуть карточки на места по умолчанию"
              onClick={() => {
                if (confirm('Расставить карточки заново? Ваше расположение сбросится.'))
                  relayout.run()
              }}
            >
              <LayoutGrid size={16} /> Расставить
            </Button>
          </>
        }
      />
      {tabs}
      <PublishBar changes={data.changes} />

      <div className="flex gap-4">
        <div className="relative min-w-0 flex-1">
          <FunnelActionsContext.Provider value={actions}>
          <FunnelCanvas
            nodes={flow.nodes}
            edges={flow.edges}
            selected={selected}
            fitKey={fitKey}
            onSelect={setSelected}
            onConnect={connect}
            onDropNew={(source, position) => create.run({ source, ...position })}
            onDisconnect={disconnect}
            onMove={move}
            full={full}
            fullToggle={
              <Button size="sm" className="shrink-0" onClick={() => setFull((v) => !v)}>
                {full ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
                {full ? 'Свернуть' : 'Во весь экран'}
              </Button>
            }
          />
          </FunnelActionsContext.Provider>
        </div>

      </div>

      <input
        ref={fileInput}
        type="file"
        className="hidden"
        data-testid="block-file"
        onChange={(event) => {
          const file = event.target.files?.[0]
          const target = pendingMedia.current
          if (file && target) upload.run({ ...target, file })
          event.target.value = ''
        }}
      />

      {block ? (
        <Modal size="xl" title={block.title} onClose={unsaved.close}>
          <BlockEditor
            key={editorKey(block)}
            block={block}
            blocks={data.blocks}
            tariffs={data.tariffs}
            onAskDelete={setDeleting}
            onDirty={unsaved.mark}
          />
        </Modal>
      ) : null}

      {deleting ? (
        <DeleteDialog
          busy={remove.busy}
          live={data.blocks.find((b) => b.key === deleting)?.status !== 'new'}
          onCancel={() => setDeleting(null)}
          onConfirm={() => remove.run(deleting)}
        />
      ) : null}
    </>
  )
}

function DeleteDialog({
  busy,
  live,
  onCancel,
  onConfirm,
}: {
  busy: boolean
  /** Блок уже видят подписчики */
  live: boolean
  onCancel: () => void
  onConfirm: () => void
}) {
  return (
    <Modal
      title="Удалить блок?"
      onClose={onCancel}
      footer={
        <>
          <Button onClick={onCancel}>Отмена</Button>
          <Button variant="danger" disabled={busy} onClick={onConfirm}>
            Удалить
          </Button>
        </>
      }
    >
      <div className="text-muted text-sm">
        {live
          ? 'Подписчики видят его до публикации, потом он пропадёт из бота. '
          : 'Это действие нельзя отменить. '}
        Кнопки, которые вели в этот блок, отключатся.
      </div>
    </Modal>
  )
}
