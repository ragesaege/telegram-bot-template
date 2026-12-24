/**
 * Тарифы: что продаётся, почём и что открывает покупка.
 *
 * Раскладка: карточками в ряд, цена
 * крупно, правка по кнопке. Состав тарифа собирается из любых позиций:
 * каналы из раздела «Каналы», файлы, загруженные здесь же, и токены.
 */

import { useQuery } from '@tanstack/react-query'
import { FileUp, Info, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'

import { api } from '@/shared/api/client'
import { num } from '@/shared/lib/format'
import { useAction } from '@/shared/lib/useAction'
import {
  Badge,
  Button,
  Card,
  Field,
  FieldBox,
  FormatHint,
  Input,
  Notice,
  SectionLabel,
  Skeleton,
  Textarea,
  Toggle,
} from '@/shared/ui/primitives'
import { Modal } from '@/shared/ui/Modal'
import { PageHeader } from '@/widgets/Layout'

interface Tariff {
  id: number
  code: string
  title: string
  subtitle: string | null
  button_title: string | null
  description: string | null
  price: number
  price_label: string
  is_active: boolean
  sort_order: number
  grants: string[]
  tokens: number
  grants_labels: string[]
  paid_count: number
  buyers_count: number
}

interface TariffsData {
  products: Tariff[]
  options: Option[]
  files: ProductFile[]
  problem: { text: string; link: string; action: string } | null
}

interface Option {
  value: string
  label: string
  kind: 'channel' | 'file'
}

interface ProductFile {
  id: number
  title: string
  filename: string
  size: number
  tariffs: string[]
}

const KEY = ['products']

export function ProductsPage() {
  const [adding, setAdding] = useState(false)
  const { data, isLoading } = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<TariffsData>('/products'),
  })

  if (isLoading || !data) {
    return (
      <>
        <PageHeader title="Тарифы" />
        <Skeleton h={280} />
      </>
    )
  }

  return (
    <>
      <PageHeader
        title="Тарифы"
        subtitle="Что бот продаёт и что открывает покупка. Правка цены не меняет уже оплаченное."
        actions={
          <Button variant="primary" onClick={() => setAdding((v) => !v)}>
            <Plus size={16} strokeWidth={2} /> Новый тариф
          </Button>
        }
      />

      {data.problem && (
        <div className="mb-4">
          <Notice tone="warn">
            {data.problem.text}{' '}
            <Link to={data.problem.link} className="underline">
              {data.problem.action}
            </Link>
          </Notice>
        </div>
      )}

      {adding && <NewTariffCard options={data.options} onDone={() => setAdding(false)} />}

      <div className="grid items-start gap-4 [grid-template-columns:repeat(auto-fit,minmax(320px,1fr))]">
        {data.products.map((tariff) => (
          <TariffCard key={tariff.id} tariff={tariff} options={data.options} />
        ))}
      </div>

      <FilesCard files={data.files} />

      <div className="t-caption mt-5 flex items-start gap-2">
        <Info size={15} className="mt-0.5 shrink-0" />
        <span>
          Удалить можно тариф, по которому ещё не было платежей. Тариф с оплатами только
          снимается с продажи: купленные доступы продолжают работать. Возвраты — в кабинете
          платёжной системы.
        </span>
      </div>
    </>
  )
}

function NewTariffCard({ options, onDone }: { options: Option[]; onDone: () => void }) {
  const [title, setTitle] = useState('')
  const [buttonTitle, setButtonTitle] = useState('')
  const [price, setPrice] = useState('')
  const [grants, setGrants] = useState<string[]>([])
  const [tokens, setTokens] = useState('')

  const create = useAction(
    () =>
      api.post('/products', {
        title,
        button_title: buttonTitle,
        price: price.replace(/\s/g, '').replace(',', '.') || '0',
        grants,
        tokens: Number(tokens) || 0,
      }),
    { invalidate: [KEY, ['overview']], onDone },
  )

  return (
    <Card className="mb-4 gap-4">
      <h2 className="t-card">Новый тариф</h2>
      <div className="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(200px,1fr))]">
        <Field label="Название" hint="Полное, на карточке тарифа">
          <Input value={title} onChange={setTitle} placeholder="Курс по лепке цветов" />
        </Field>
        <Field label="Название на кнопке" hint="Коротко, до 20 знаков">
          <Input value={buttonTitle} onChange={setButtonTitle} placeholder="Лепка цветов" />
        </Field>
        <Field label="Цена, ₽" hint="Можно писать «2 490»">
          <Input value={price} onChange={setPrice} placeholder="2490" inputMode="decimal" />
        </Field>
      </div>
      <GrantsPicker
        options={options}
        value={grants}
        onChange={setGrants}
        tokens={tokens}
        onTokens={setTokens}
      />
      <div className="t-caption">
        Тариф создаётся выключенным: проверьте описание и включите продажу переключателем.
      </div>
      <div className="flex flex-wrap gap-2">
        <Button
          variant="primary"
          disabled={!title.trim() || (grants.length === 0 && !Number(tokens)) || create.busy}
          onClick={() => create.run()}
        >
          Создать
        </Button>
        <Button onClick={onDone}>Отмена</Button>
      </div>
    </Card>
  )
}

function TariffCard({ tariff, options }: { tariff: Tariff; options: Option[] }) {
  const [editing, setEditing] = useState(false)
  const [title, setTitle] = useState(tariff.title)
  const [subtitle, setSubtitle] = useState(tariff.subtitle ?? '')
  const [buttonTitle, setButtonTitle] = useState(tariff.button_title ?? '')
  const [description, setDescription] = useState(tariff.description ?? '')
  const [price, setPrice] = useState(String(tariff.price || ''))
  const [grants, setGrants] = useState<string[]>(tariff.grants)
  const [tokens, setTokens] = useState(String(tariff.tokens || ''))

  // Окно всегда открывается с тем, что сохранено: недописанная и
  // брошенная «Отменой» правка не должна всплыть в следующий раз.
  const openEditor = () => {
    setTitle(tariff.title)
    setSubtitle(tariff.subtitle ?? '')
    setButtonTitle(tariff.button_title ?? '')
    setDescription(tariff.description ?? '')
    setPrice(String(tariff.price || ''))
    setGrants(tariff.grants)
    setTokens(String(tariff.tokens || ''))
    setEditing(true)
  }

  const save = useAction(
    () =>
      api.patch(`/products/${tariff.id}`, {
        title,
        subtitle,
        button_title: buttonTitle,
        description,
        price: price.replace(/\s/g, '').replace(',', '.') || '0',
        grants,
        tokens: Number(tokens) || 0,
      }),
    { invalidate: [KEY, ['overview']], onDone: () => setEditing(false) },
  )

  // Переключатель продажи сохраняется сразу, а не ждёт кнопку:
  // «снять с продажи» делают в тот момент, когда это нужно немедленно.
  const toggleActive = useAction(
    (value: boolean) => api.patch(`/products/${tariff.id}`, { is_active: value }),
    { invalidate: [KEY, ['overview']] },
  )

  const remove = useAction(() => api.delete(`/products/${tariff.id}`), {
    invalidate: [KEY, ['overview']],
  })

  return (
    <Card className="gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="t-card">{tariff.title}</span>
        {tariff.paid_count > 0 && (
          // Платежи и люди — разные числа: один человек может купить
          // два тарифа.
          <Badge tone="ok">
            {num(tariff.paid_count)} продаж
            {tariff.buyers_count && tariff.buyers_count !== tariff.paid_count
              ? ` · ${num(tariff.buyers_count)} чел.`
              : ''}
          </Badge>
        )}
      </div>

      {/* Цена крупно: главный вопрос к этому экрану — «почём сейчас
          продаётся». */}
      <div>
        <div className="t-num">{tariff.price_label}</div>
        <div className="t-caption mt-1.5">
          кнопка «{tariff.button_title || tariff.title} · {tariff.price_label}» · код {tariff.code}
          {tariff.subtitle ? ` · ${tariff.subtitle}` : ''}
        </div>
      </div>

      <div className="flex flex-wrap gap-1.5">
        {tariff.grants_labels.map((label) => (
          <Chip key={label}>{label}</Chip>
        ))}
        {tariff.price <= 0 && <Chip tone="err">цена не задана</Chip>}
      </div>

      <div className="bg-line h-px" />

      <Toggle
        on={tariff.is_active}
        busy={toggleActive.busy}
        onChange={(value) => toggleActive.run(value)}
        label={tariff.is_active ? 'Продаётся в боте' : 'Снят с продажи'}
      />

      <div className="flex flex-wrap gap-2">
        {(
          <>
            <Button onClick={openEditor}>
              <Pencil size={15} strokeWidth={1.75} /> Изменить
            </Button>
            {/* Тариф с платежами не удаляется: история покупок должна
                остаться, а незавершённый платёж ещё могут доплатить. */}
            {tariff.paid_count === 0 && (
              <Button
                variant="danger"
                disabled={remove.busy}
                onClick={() => {
                  if (confirm(`Удалить тариф «${tariff.title}»?`)) remove.run()
                }}
              >
                <Trash2 size={15} strokeWidth={1.75} /> Удалить
              </Button>
            )}
          </>
        )}
      </div>

      {editing ? (
        <Modal
          wide
          title={`Тариф «${tariff.title}»`}
          onClose={() => setEditing(false)}
          footer={
            <>
              <Button onClick={() => setEditing(false)}>Отмена</Button>
              <Button
                variant="primary"
                disabled={save.busy || (grants.length === 0 && !Number(tokens)) || !title.trim()}
                onClick={() => save.run()}
              >
                Сохранить
              </Button>
            </>
          }
        >
          <div className="grid gap-6 md:grid-cols-[1.4fr_1fr]">
            <div className="flex flex-col gap-3">
              <Field label="Название" hint="Полное, на карточке тарифа">
                <Input value={title} onChange={setTitle} />
              </Field>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="Название на кнопке" hint="До 20 знаков, рядом встанет цена">
                  <Input value={buttonTitle} onChange={setButtonTitle} placeholder={title.slice(0, 20)} />
                </Field>
                <Field label="Цена, ₽" hint="Можно «2 490» или «2490,00»">
                  <Input value={price} onChange={setPrice} inputMode="decimal" />
                </Field>
              </div>
              <Field label="Подзаголовок" hint="Короткая строка под названием на карточке тарифа">
                <Input value={subtitle} onChange={setSubtitle} />
              </Field>
              <div className="flex flex-col gap-1.5">
                <SectionLabel>Описание</SectionLabel>
                <FieldBox>
                  <Textarea value={description} onChange={setDescription} rows={9} />
                </FieldBox>
                <div className="t-caption">
                  Текст карточки тарифа в боте. Цену и кнопку оплаты бот добавит сам.
                </div>
                <FormatHint />
              </div>
            </div>
            <div className="bg-surface-2 rounded-card p-4">
              <GrantsPicker
        options={options}
        value={grants}
        onChange={setGrants}
        tokens={tokens}
        onTokens={setTokens}
      />
            </div>
          </div>
        </Modal>
      ) : null}
    </Card>
  )
}

function Chip({ children, tone }: { children: React.ReactNode; tone?: 'err' }) {
  return (
    <Badge tone={tone} className="h-auto min-h-5 py-0.5 whitespace-normal">
      {children}
    </Badge>
  )
}

const GROUPS: { kind: Option['kind']; title: string; empty?: string }[] = [
  { kind: 'channel', title: 'Каналы', empty: 'Каналов пока нет: добавьте бота в канал, он появится в разделе «Каналы».' },
  { kind: 'file', title: 'Файлы', empty: 'Файлов пока нет: загрузите PDF в блоке «Файлы» ниже.' },
]

/** Состав тарифа: каналы, файлы и токены в любом сочетании. */
function GrantsPicker({
  options,
  value,
  onChange,
  tokens,
  onTokens,
}: {
  options: Option[]
  value: string[]
  onChange: (value: string[]) => void
  tokens: string
  onTokens: (value: string) => void
}) {
  const flip = (code: string) =>
    onChange(value.includes(code) ? value.filter((item) => item !== code) : [...value, code])

  return (
    <div className="flex flex-col gap-3">
      <SectionLabel>Что получает покупатель</SectionLabel>
      {GROUPS.map((group) => {
        const items = options.filter((option) => option.kind === group.kind)
        return (
          <div key={group.kind} className="flex flex-col gap-1.5">
            <div className="t-caption">{group.title}</div>
            {items.length === 0 ? <div className="t-caption">{group.empty}</div> : null}
            {items.map((option) => (
              <label key={option.value} className="flex cursor-pointer items-center gap-2.5 text-sm">
                <input
                  type="checkbox"
                  className="accent-accent h-4 w-4 shrink-0"
                  checked={value.includes(option.value)}
                  onChange={() => flip(option.value)}
                />
                <span className="min-w-0 break-words">{option.label}</span>
              </label>
            ))}
          </div>
        )
      })}
      <Field
        label="Токены на баланс"
        hint="Ими платят за нейросеть в боте. Тариф только с токенами можно покупать много раз"
      >
        <Input
          value={tokens}
          onChange={(value) => onTokens(value.replace(/\D/g, '').slice(0, 6))}
          placeholder="0"
          inputMode="numeric"
        />
      </Field>
    </div>
  )
}

function sizeLabel(bytes: number) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} КБ`
  return `${(bytes / 1024 / 1024).toFixed(1).replace('.', ',')} МБ`
}

function FilesCard({ files }: { files: ProductFile[] }) {
  const [uploading, setUploading] = useState(false)

  return (
    <Card className="mt-4 gap-4">
      <div className="flex flex-wrap items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 className="t-card">Файлы для продажи</h2>
          <div className="t-caption mt-1">
            Методички, прайсы, схемы: PDF или другой документ до 20 МБ.
          </div>
        </div>
        <Button variant="primary" onClick={() => setUploading(true)}>
          <FileUp size={15} strokeWidth={1.75} /> Загрузить файл
        </Button>
      </div>

      <ol className="t-caption grid gap-2 sm:grid-cols-3">
        <li className="bg-surface-2 rounded-control px-3 py-2">
          <b className="text-ink">1. Загрузите файл</b> кнопкой справа и дайте ему короткое название.
        </li>
        <li className="bg-surface-2 rounded-control px-3 py-2">
          <b className="text-ink">2. Отметьте его в тарифе:</b> «Изменить» → «Что получает покупатель» →
          «Файлы».
        </li>
        <li className="bg-surface-2 rounded-control px-3 py-2">
          <b className="text-ink">3. Готово:</b> бот пришлёт файл сразу после оплаты, и он останется
          кнопкой в /menu.
        </li>
      </ol>

      {files.length === 0 ? (
        <div className="t-caption">Файлов пока нет.</div>
      ) : (
        files.map((file) => <FileRow key={file.id} file={file} />)
      )}

      {uploading ? <UploadDialog onClose={() => setUploading(false)} /> : null}
    </Card>
  )
}

function UploadDialog({ onClose }: { onClose: () => void }) {
  const [file, setFile] = useState<File | null>(null)
  const [title, setTitle] = useState('')
  const pick = useRef<HTMLInputElement>(null)

  const add = useAction(
    () => {
      const form = new FormData()
      form.append('title', title.trim())
      form.append('file', file as File)
      return api.upload('/products/files', form)
    },
    { invalidate: [KEY], onDone: onClose },
  )

  const choose = (next: File | undefined) => {
    if (!next) return
    setFile(next)
    // Название по имени файла: его почти всегда оставляют как есть
    if (!title.trim()) setTitle(next.name.replace(/\.[^.]+$/, '').replace(/[_-]+/g, ' ').slice(0, 24))
  }

  const tooBig = file !== null && file.size > 20 * 1024 * 1024
  const tooLong = title.trim().length > 24

  return (
    <Modal
      title="Загрузить файл"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Отмена</Button>
          <Button
            variant="primary"
            disabled={!file || !title.trim() || tooBig || tooLong || add.busy}
            onClick={() => add.run()}
          >
            Загрузить
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <input
          ref={pick}
          type="file"
          className="hidden"
          accept=".pdf,.doc,.docx,.xls,.xlsx,.zip,.txt,application/pdf"
          onChange={(event) => {
            choose(event.target.files?.[0])
            event.target.value = ''
          }}
        />
        <button
          type="button"
          onClick={() => pick.current?.click()}
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event) => {
            event.preventDefault()
            choose(event.dataTransfer.files?.[0])
          }}
          className="border-line-strong hover:border-accent hover:bg-accent-soft flex flex-col items-center gap-2 rounded-card border-2 border-dashed px-4 py-8 text-center"
        >
          <FileUp size={26} strokeWidth={1.5} className="text-accent" />
          {file ? (
            <>
              <span className="t-label break-all">{file.name}</span>
              <span className="t-caption">{sizeLabel(file.size)} · нажмите, чтобы выбрать другой</span>
            </>
          ) : (
            <>
              <span className="t-label">Выберите файл или перетащите сюда</span>
              <span className="t-caption">PDF, Word, Excel, ZIP до 20 МБ</span>
            </>
          )}
        </button>
        {tooBig ? <div className="text-err text-sm">Файл больше 20 МБ, сожмите его.</div> : null}

        <Field
          label="Название на кнопке в боте"
          hint={tooLong ? 'Не длиннее 24 знаков' : 'Коротко, до 24 знаков, например «Прайс-лист»'}
        >
          <Input value={title} onChange={setTitle} placeholder="Методичка" />
        </Field>
      </div>
    </Modal>
  )
}

function FileRow({ file }: { file: ProductFile }) {
  const [title, setTitle] = useState(file.title)
  const pick = useRef<HTMLInputElement>(null)

  const rename = useAction(() => api.patch(`/products/files/${file.id}`, { title }), {
    invalidate: [KEY],
  })
  const replace = useAction(
    (next: File) => {
      const form = new FormData()
      form.append('file', next)
      return api.upload(`/products/files/${file.id}/replace`, form)
    },
    { invalidate: [KEY] },
  )
  const remove = useAction(() => api.delete(`/products/files/${file.id}`), { invalidate: [KEY] })

  return (
    <div className="border-line flex flex-col gap-2 rounded-card border p-3">
      <div className="flex items-center gap-2">
        <FieldBox className="min-w-0 flex-1">
          <Input value={title} onChange={setTitle} />
        </FieldBox>
        <Button
          disabled={rename.busy || !title.trim() || title === file.title}
          onClick={() => rename.run()}
        >
          Сохранить
        </Button>
      </div>
      <div className="t-caption break-words">
        {file.filename} · {sizeLabel(file.size)}
        {file.tariffs.length > 0 ? ` · в тарифах: ${file.tariffs.join(', ')}` : ' · не входит в тарифы'}
      </div>
      <input
        ref={pick}
        type="file"
        className="hidden"
        accept=".pdf,.doc,.docx,.xls,.xlsx,.zip,.txt,application/pdf"
        onChange={(event) => {
          const next = event.target.files?.[0]
          if (next) replace.run(next)
          event.target.value = ''
        }}
      />
      <div className="flex flex-wrap gap-2">
        <Button disabled={replace.busy} onClick={() => pick.current?.click()}>
          <RefreshCw size={15} strokeWidth={1.75} /> Заменить файл
        </Button>
        <Button
          variant="danger"
          disabled={remove.busy}
          onClick={() => {
            if (confirm(`Удалить файл «${file.title}»?`)) remove.run()
          }}
        >
          <Trash2 size={15} strokeWidth={1.75} /> Удалить
        </Button>
      </div>
    </div>
  )
}
