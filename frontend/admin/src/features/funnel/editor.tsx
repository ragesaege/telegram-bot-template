/**
 * Правка одного блока: текст, фрагменты, кнопки, команда, вложение.
 *
 * Изменения копятся здесь и уходят в черновик одной кнопкой «Сохранить».
 * Файл — исключение, он загружается в черновик сразу, как его выбрали.
 * Подписчики увидят черновик после публикации (см. publish.tsx).
 */

import { useQueryClient } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, Paperclip, Plus, RotateCcw, Send, Trash2 } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import { api, ApiError } from '@/shared/api/client'
import { cn } from '@/shared/lib/cn'
import { useAction } from '@/shared/lib/useAction'
import {
  Badge,
  Button,
  Field,
  FieldBox,
  FormatHint,
  Input,
  Option,
  SectionLabel,
  Select,
  Textarea,
} from '@/shared/ui/primitives'

import { fillExample, targetsFor, type Block, type BlockButton } from './model'
import { TelegramPhone } from './phone'

const KEY = ['funnel']

const ACTIONS: { value: BlockButton['kind']; label: string }[] = [
  { value: 'block', label: 'Переход к следующему блоку' },
  { value: 'url', label: 'Переход по ссылке' },
  { value: 'pay', label: 'Переход к оплате' },
]

function newId() {
  return 'c' + Math.random().toString(16).slice(2, 8)
}

function sizeLabel(bytes: number) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} КБ`
  return `${(bytes / 1024 / 1024).toFixed(1).replace('.', ',')} МБ`
}

/** Когда редактору начинать заново: пришёл другой текст или другие кнопки.
 *  Файл, просмотры и пометка черновика набранное не сбрасывают. */
export function editorKey(block: Block) {
  const { key, title, text, command, fragments, buttons } = block
  return JSON.stringify([key, title, text, command, fragments.map((f) => f.value), buttons])
}

/** Окно с редактором переспросит, если закрыть его с несохранённой правкой. */
export function useUnsaved(onClose: () => void) {
  const dirty = useRef(false)
  return {
    mark: useCallback((value: boolean) => {
      dirty.current = value
    }, []),
    close: () => {
      if (!dirty.current || confirm('Закрыть без сохранения? Правки пропадут.')) onClose()
    },
  }
}

/** Напоминание: тот же блок, но вместо команды запуска — своё условие. */
export interface ReminderParts {
  /** Что показать на месте «Как клиент попадает в блок» */
  trigger: ReactNode
  dirty: boolean
  invalid: boolean
  /** Сохранить условие запуска, вызывается после сохранения блока */
  save: () => Promise<unknown>
  /** Подпись под кнопками, зависит от того, какие они сейчас */
  note: (buttons: BlockButton[]) => ReactNode
}

export function BlockEditor({
  block,
  blocks,
  tariffs,
  onAskDelete,
  onDirty,
  compact = false,
  onState,
  reminder,
}: {
  block: Block
  blocks: Block[]
  tariffs: { value: string; label: string }[]
  onAskDelete?: (key: string) => void
  onDirty?: (dirty: boolean) => void
  /** Встроенный режим (рассылка): без названия, команды и кнопок
   *  «Сохранить»/«Удалить», изменения сохраняются сами. */
  compact?: boolean
  onState?: (state: { text: string; saving: boolean; error: string | null }) => void
  reminder?: ReminderParts
}) {
  const [title, setTitle] = useState(block.title)
  const [text, setText] = useState(block.text)
  const [command, setCommand] = useState(block.command ?? '')
  const [commandMode, setCommandMode] = useState(Boolean(block.command))
  const [fragments, setFragments] = useState<Record<string, string>>(
    Object.fromEntries(block.fragments.map((f) => [f.key, f.value])),
  )
  const [buttons, setButtons] = useState<BlockButton[]>(block.buttons)
  const fileRef = useRef<HTMLInputElement>(null)

  const targets = useMemo(() => targetsFor(blocks, block.key), [blocks, block.key])
  const titleOf = (key: string | null) => blocks.find((b) => b.key === key)?.title ?? '—'

  // Что ушло на сервер последним. Сервер мог подровнять текст (лишние
  // пробелы), и без этого сохранённое считалось бы правкой.
  const [saved, setSaved] = useState('')
  const typed = JSON.stringify([title, text, command, buttons, fragments])
  const dirty =
    (typed !== saved &&
      (title !== block.title ||
        text !== block.text ||
        command !== (block.command ?? '') ||
        JSON.stringify(buttons) !== JSON.stringify(block.buttons) ||
        block.fragments.some((f) => (fragments[f.key] ?? '') !== f.value))) ||
    Boolean(reminder?.dirty)
  useEffect(() => {
    onDirty?.(dirty)
    return () => onDirty?.(false)
  }, [dirty, onDirty])

  const refresh = reminder ? [KEY, ['followups']] : [KEY]
  const actions = reminder
    ? [...ACTIONS, { value: 'stop' as const, label: 'Отключить напоминания клиенту' }]
    : ACTIONS

  const persist = async () => {
    const result = await api.patch(`/funnel/blocks/${block.key}`, {
      title,
      ...(block.text_editable ? { text } : {}),
      ...(block.system || reminder ? {} : { command }),
      fragments,
      buttons,
    })
    if (reminder) await reminder.save()
    setSaved(typed)
    return result as never
  }
  const save = useAction(persist, { invalidate: refresh })
  // Приходит то, что сейчас на экране, поэтому сначала сохраняем
  const test = useAction(
    async () => {
      if (dirty) await persist()
      return api.post<{ message: string }>(`/funnel/blocks/${block.key}/test`)
    },
    { invalidate: refresh },
  )
  const reset = useAction(() => api.post(`/funnel/blocks/${block.key}/reset`), {
    invalidate: [KEY],
  })
  const upload = useAction(
    (file: File) => {
      const form = new FormData()
      form.append('file', file)
      return api.upload(`/funnel/blocks/${block.key}/media`, form)
    },
    { invalidate: refresh },
  )
  const dropMedia = useAction(() => api.delete(`/funnel/blocks/${block.key}/media`), {
    invalidate: refresh,
  })

  const patchButton = (id: string, change: Partial<BlockButton>) =>
    setButtons((list) => list.map((b) => (b.id === id ? { ...b, ...change } : b)))

  const moveButton = (id: string, step: -1 | 1) =>
    setButtons((list) => {
      const index = list.findIndex((b) => b.id === id)
      const next = index + step
      if (next < 0 || next >= list.length) return list
      const copy = [...list]
      ;[copy[index], copy[next]] = [copy[next], copy[index]]
      return copy
    })

  const ownButtons = buttons.filter((b) => b.kind !== 'system')

  // Встроенный режим: сохраняем сами, через паузу после последней правки
  const [autoState, setAutoState] = useState<{ saving: boolean; error: string | null }>({
    saving: false,
    error: null,
  })
  useEffect(() => {
    if (!compact) return
    onState?.({ text, ...autoState })
  }, [compact, text, autoState, onState])
  // Что точно лежит на сервере; null — запрос в пути или не удался.
  // Сравнивать с block нельзя: он помнит только то, с чем редактор открыли,
  // и возврат к исходному тексту не сохранялся бы.
  const stored = useRef<string | null>(JSON.stringify({ text: block.text, buttons: block.buttons }))
  const unsent = useRef<{ text: string; buttons: BlockButton[] } | null>(null)
  // Сохранения идут по очереди: раннее не затрёт позднее
  const queue = useRef<Promise<unknown>>(Promise.resolve())
  const turn = useRef(0)
  const push = (value: { text: string; buttons: BlockButton[] }) => {
    const mine = ++turn.current
    unsent.current = null
    stored.current = null
    const request = queue.current
      .catch(() => undefined)
      .then(() => api.patch(`/funnel/blocks/${block.key}`, value))
    queue.current = request
    return request.then(() => {
      if (mine === turn.current) stored.current = JSON.stringify(value)
    })
  }
  useEffect(() => {
    if (!compact) return
    unsent.current = null
    if (JSON.stringify({ text, buttons }) === stored.current) {
      setAutoState((state) => (state.saving || state.error ? { saving: false, error: null } : state))
      return
    }
    setAutoState({ saving: true, error: null })
    unsent.current = { text, buttons }
    let current = true
    const timer = setTimeout(() => {
      push({ text, buttons })
        .then(() => {
          if (current) setAutoState({ saving: false, error: null })
        })
        .catch((error: unknown) => {
          if (!current) return
          setAutoState({
            saving: false,
            error: error instanceof ApiError ? error.message : 'Не удалось сохранить.',
          })
        })
    }, 700)
    return () => {
      current = false
      clearTimeout(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [compact, text, buttons, block.key])
  // Ушли раньше, чем прошла пауза: последнюю правку не теряем
  const client = useQueryClient()
  useEffect(
    () => () => {
      if (!unsent.current) return
      void push(unsent.current)
        .then(() => client.invalidateQueries({ queryKey: KEY }))
        .catch(() => undefined)
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )

  return (
    <div className="grid gap-x-8 gap-y-4 lg:grid-cols-[minmax(0,1fr)_320px]">
    <div
      className={cn(
        'flex min-w-0 flex-col gap-5',
        // В окне форма прокручивается сама, а кнопки внизу видны всегда
        !compact && 'lg:max-h-[calc(min(90dvh,900px)-190px)] lg:overflow-y-auto lg:pr-3',
      )}
    >
      {compact ? null : (
      <>
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            {reminder ? null : (
              <Badge tone={block.system ? 'neutral' : 'ok'}>{block.system ? 'системный' : 'свой блок'}</Badge>
            )}
            <span className="t-caption">{reminder ? 'получили' : 'видели'}: {block.views} чел.</span>
          </div>
          {block.hint ? <div className="t-caption mt-2">{block.hint}</div> : null}
        </div>

      </div>

      <Field label="Название на холсте" hint="Клиент его не видит, оно для вас.">
        <Input value={title} onChange={setTitle} />
      </Field>

      {reminder ? reminder.trigger : (
      <div className="flex flex-col gap-2">
        <SectionLabel>Как клиент попадает в блок</SectionLabel>
        {block.system ? (
          <div className="bg-surface-2 rounded-control px-3 py-2.5 text-sm">
            {block.entry.length > 0
              ? `По команде ${block.entry.join(', ')}, а также по кнопкам из других блоков.`
              : 'Бот показывает его сам в нужный момент (например, после оплаты).'}
            <div className="t-caption mt-1">Системный блок: условие запуска задано ботом и не меняется.</div>
          </div>
        ) : (
          <>
            {(
              [
                ['button', 'Только по кнопке из другого блока', 'Клиент попадёт сюда, нажав кнопку, которая ведёт в этот блок'],
                ['command', 'Ещё и по команде', 'Клиент пишет боту команду, например /about, и получает это сообщение'],
              ] as const
            ).map(([value, title, hint]) => {
              const on = value === 'command' ? commandMode : !commandMode
              return (
                <Option
                  key={value}
                  name={`entry-${block.key}`}
                  on={on}
                  title={title}
                  text={hint}
                  onPick={() => {
                    setCommandMode(value === 'command')
                    if (value === 'button') setCommand('')
                  }}
                />
              )
            })}
            {commandMode ? (
              <Field label="Команда" hint="Латиница, цифры и «_», например /about. /start, /menu и /help заняты.">
                <Input value={command} onChange={setCommand} placeholder="/about" />
              </Field>
            ) : null}
          </>
        )}
      </div>
      )}
      </>
      )}

      {block.text_editable ? (
        <div className="flex flex-col gap-2">
          <Field label="Текст сообщения">
            <Textarea value={text} onChange={setText} rows={7} />
          </Field>
          <div className="t-caption flex justify-between">
            <span>
              Подстановки:{' '}
              {block.placeholders.map((p, index) => (
                <span key={p.name}>
                  {index ? ', ' : ''}
                  <button
                    type="button"
                    className="text-accent font-mono"
                    title={p.hint}
                    onClick={() => setText((value) => value + `{${p.name}}`)}
                  >
                    {`{${p.name}}`}
                  </button>
                </span>
              ))}
            </span>
            <span className="tabular-nums">{text.length}/4000</span>
          </div>
          <FormatHint />
        </div>
      ) : null}

      {block.fragments.length > 0 ? (
        <div className="flex flex-col gap-3">
          <SectionLabel>Части экрана</SectionLabel>
          {block.fragments.map((fragment) => (
            <Field key={fragment.key} label={fragment.title} hint={fragment.hint || undefined}>
              <Textarea
                rows={2}
                value={fragments[fragment.key] ?? ''}
                onChange={(value) => setFragments((all) => ({ ...all, [fragment.key]: value }))}
              />
            </Field>
          ))}
        </div>
      ) : null}

      {block.media_allowed ? (
        <div className="flex flex-col gap-2">
          <SectionLabel>Вложение</SectionLabel>
          {block.media ? (
            <div className="border-line flex items-center gap-2 rounded-card border px-3 py-2">
              <Paperclip size={15} className="text-muted shrink-0" />
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm">{block.media.filename}</div>
                <div className="t-caption">
                  {block.media.kind_label} · {sizeLabel(block.media.size)}
                </div>
              </div>
              <Button variant="danger" disabled={dropMedia.busy} onClick={() => dropMedia.run()}>
                Убрать
              </Button>
            </div>
          ) : null}
          <input
            ref={fileRef}
            type="file"
            className="hidden"
            accept="image/*,video/*,audio/*,.pdf,.doc,.docx,.xls,.xlsx,.zip,.txt"
            onChange={(event) => {
              const file = event.target.files?.[0]
              if (file) upload.run(file)
              event.target.value = ''
            }}
          />
          <div>
            <Button disabled={upload.busy} onClick={() => fileRef.current?.click()}>
              <Paperclip size={15} /> {block.media ? 'Заменить файл' : 'Прикрепить файл'}
            </Button>
          </div>
          <div className="t-caption">
            Фото, видео, аудио или документ до 20 МБ. Текст уйдёт подписью к файлу, а если он
            длиннее 1024 знаков — следом отдельным сообщением.
          </div>
        </div>
      ) : null}

      <div className="flex flex-col gap-2">
        <SectionLabel>Кнопки</SectionLabel>

        {buttons.map((button, index) =>
          button.kind === 'system' ? (
            <div key={button.id} className="border-line flex flex-col gap-1.5 rounded-card border p-3">
              <Input
                value={button.text}
                onChange={(value) => patchButton(button.id, { text: value })}
              />
              <div className="t-caption">
                {button.target ? `Ведёт: ${titleOf(button.target)}. ` : ''}
                {button.hint ?? ''}
              </div>
            </div>
          ) : (
            <div key={button.id} className="border-line flex flex-col gap-2 rounded-card border p-3">
              <div className="flex items-center gap-1">
                <FieldBox className="flex-1 px-2.5 py-1.5">
                  <Input
                    value={button.text}
                    onChange={(value) => patchButton(button.id, { text: value })}
                    placeholder="Подпись кнопки"
                  />
                </FieldBox>
                <IconButton label="Выше" disabled={index === 0} onClick={() => moveButton(button.id, -1)}>
                  <ArrowUp size={15} />
                </IconButton>
                <IconButton
                  label="Ниже"
                  disabled={index === buttons.length - 1}
                  onClick={() => moveButton(button.id, 1)}
                >
                  <ArrowDown size={15} />
                </IconButton>
                <IconButton
                  label="Удалить кнопку"
                  onClick={() => setButtons((list) => list.filter((b) => b.id !== button.id))}
                >
                  <Trash2 size={15} />
                </IconButton>
              </div>
              <div className="flex flex-col gap-1.5">
                <SectionLabel>Действие на кнопке</SectionLabel>
                {actions.map((action) => (
                  <label key={action.value} className="flex cursor-pointer items-center gap-2 text-sm">
                    <input
                      type="radio"
                      className="accent-accent h-4 w-4"
                      name={`action-${button.id}`}
                      checked={button.kind === action.value}
                      onChange={() =>
                        patchButton(button.id, { kind: action.value, target: null, url: null })
                      }
                    />
                    {action.label}
                  </label>
                ))}
              </div>
              {button.kind === 'url' ? (
                <FieldBox className="px-2.5 py-1.5">
                  <Input
                    value={button.url ?? ''}
                    onChange={(value) => patchButton(button.id, { url: value })}
                    placeholder="https://…"
                  />
                </FieldBox>
              ) : button.kind === 'pay' ? (
                <Select
                  value={button.target ?? ''}
                  placeholder="Выберите тариф"
                  options={tariffs}
                  onChange={(value) => patchButton(button.id, { target: value || null })}
                />
              ) : button.kind === 'stop' ? (
                <div className="t-caption">
                  Клиент нажмёт, и напоминания ему больше приходить не будут.
                </div>
              ) : (
                <Select
                  value={button.target ?? ''}
                  placeholder="Выберите блок"
                  options={targets}
                  onChange={(value) => patchButton(button.id, { target: value || null })}
                />
              )}
              {(button.kind === 'block' || button.kind === 'pay') && !button.target ? (
                <div className="t-caption text-warn">Не подключена — бот её не покажет.</div>
              ) : null}
            </div>
          ),
        )}

        {reminder?.note(buttons)}

        {block.auto.map((row) => (
          <div
            key={row.label}
            className="border-line-strong text-muted rounded-card border border-dashed px-3 py-2 text-sm"
          >
            {row.label}: {row.items.length ? row.items.join(', ') : 'пока нет'}
            <div className="t-caption">
              Бот подставит сам{row.when ? `, ${row.when}` : ''}. {row.hint}
            </div>
          </div>
        ))}

        {block.custom_buttons ? (
          <div>
            <Button
              disabled={ownButtons.length >= 8}
              onClick={() =>
                setButtons((list) => [
                  ...list,
                  { id: newId(), text: '', kind: 'block', target: null, url: null },
                ])
              }
            >
              <Plus size={15} /> Добавить кнопку
            </Button>
          </div>
        ) : buttons.length === 0 && block.auto.length === 0 ? (
          <div className="t-caption">Под этим сообщением кнопок нет.</div>
        ) : null}
      </div>

    </div>

    <div className="lg:sticky lg:top-0 lg:self-start">
      <div className="t-caption mb-2 text-center">Так увидит клиент</div>
      <Preview text={block.text_editable ? text : ''} buttons={buttons} auto={block.auto} media={block.media} />
    </div>

      {compact ? (
        <div className={cn('lg:col-span-2', autoState.error ? 'text-err text-sm' : 't-caption')}>
          {autoState.error ?? (autoState.saving ? 'Сохраняю…' : 'Изменения сохраняются сами')}
        </div>
      ) : (
      <div className="bg-surface border-line sticky -bottom-5 -mx-6 -mb-5 flex flex-wrap gap-2 border-t px-6 py-3 lg:static lg:col-span-2 lg:mx-0 lg:mb-0 lg:px-0 lg:pb-0">
        <Button
          variant="primary"
          disabled={!dirty || save.busy || Boolean(reminder?.invalid)}
          onClick={() => save.run()}
        >
          Сохранить
        </Button>
        {block.testable ? (
          <Button
            disabled={test.busy || Boolean(reminder?.invalid)}
            title="Сообщение придёт вам в Telegram, подписчики его не увидят"
            onClick={() => test.run()}
          >
            <Send size={15} /> Отправить себе
          </Button>
        ) : null}
        {block.system ? (
          <Button
            disabled={reset.busy}
            onClick={() => {
              if (confirm('Вернуть исходный текст этого сообщения? Ваши кнопки останутся.'))
                reset.run()
            }}
          >
            <RotateCcw size={15} /> Исходный текст
          </Button>
        ) : (
          <Button variant="danger" onClick={() => onAskDelete?.(block.key)}>
            <Trash2 size={15} /> Удалить блок
          </Button>
        )}
      </div>
      )}
    </div>
  )
}

function IconButton({
  children,
  label,
  onClick,
  disabled,
}: {
  children: React.ReactNode
  label: string
  onClick: () => void
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      disabled={disabled}
      onClick={onClick}
      className="text-muted hover:text-ink hover:bg-surface-2 rounded p-1.5 disabled:opacity-30"
    >
      {children}
    </button>
  )
}

/** Как сообщение будет выглядеть в Telegram: на iPhone, в настоящем порядке. */
function Preview({
  text,
  buttons,
  auto,
  media,
}: {
  text: string
  buttons: BlockButton[]
  auto: Block['auto']
  media: Block['media']
}) {
  const system = buttons.filter((b) => b.kind === 'system')
  const own = buttons.filter((b) => b.kind !== 'system')
  const shown = (list: BlockButton[]) =>
    list
      .filter(
        (b) =>
          b.text.trim() &&
          (b.kind === 'system' || b.kind === 'stop' || b.target || b.url),
      )
      .map((b) => ({ label: fillExample(b.text), kind: b.kind === 'url' ? ('url' as const) : ('plain' as const) }))
  return (
    <TelegramPhone
      text={text}
      media={media ? { kind: media.kind, url: `/api/media/${media.id}`, filename: media.filename } : null}
      buttons={[
        ...shown(system),
        ...auto.flatMap((row) => row.items.map((label) => ({ label, kind: 'auto' as const }))),
        ...shown(own),
      ]}
    />
  )
}
