/**
 * Telegram в «Подключениях»: строка бота и строка входа в панель.
 *
 * Обе открывают окно одного вида: слева поле, справа шаги, где взять
 * значение. Сохранённый ключ сервер назад не отдаёт, только его хвост,
 * поэтому поле всегда пустое.
 */

import { EllipsisVertical, ExternalLink, ShieldCheck } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'

import { CopyLine, Out } from '@/features/connections/parts'
import { api } from '@/shared/api/client'
import { cn } from '@/shared/lib/cn'
import { dateTime } from '@/shared/lib/format'
import { ONBOARDING } from '@/shared/lib/onboarding'
import { useAction } from '@/shared/lib/useAction'
import { Modal } from '@/shared/ui/Modal'
import {
  Badge,
  Button,
  Card,
  Field,
  ICON_BUTTON,
  Input,
  MENU_ITEM,
  Notice,
  POPUP,
} from '@/shared/ui/primitives'

export interface Connections {
  bot: {
    connected: boolean
    running: boolean
    name: string
    username: string
    link: string
    token_mask: string
    ok: boolean | null
    detail: string
    checked_at: string | null
    problem: string
  }
  login: { ready: boolean; secret_mask: string; allowed_urls: string[] }
  relay: { url: string }
}

export const CONNECTIONS = ['integrations']
const TOUCHED = [CONNECTIONS, ONBOARDING, ['me'], ['auth', 'options']]

const BOT_FATHER = <Out href="https://t.me/BotFather">@BotFather</Out>

export function TelegramCard({ data, firstRun = false }: { data: Connections; firstRun?: boolean }) {
  const [open, setOpen] = useState<'bot' | 'login' | null>(null)
  const { bot, login } = data
  const check = useAction(() => api.post('/integrations/bot/check'), { invalidate: [CONNECTIONS] })
  const trouble = bot.problem || (bot.connected && bot.ok === false ? bot.detail : '')

  return (
    <section className="flex flex-col gap-3">
      <h2 className="t-card">Telegram</h2>
      <Card padded={false} className="gap-0">
        <Line
          icon={<TelegramMark />}
          title={
            bot.connected ? (
              <a
                href={bot.link}
                target="_blank"
                rel="noreferrer"
                className="inline-flex max-w-full items-center gap-1.5"
              >
                <span className="truncate">{bot.name || `@${bot.username}`}</span>
                <ExternalLink size={15} strokeWidth={1.75} className="text-muted shrink-0" />
              </a>
            ) : (
              'Telegram-бот'
            )
          }
          text={
            bot.connected
              ? `@${bot.username} · токен ${bot.token_mask}${bot.checked_at ? ` · проверен ${dateTime(bot.checked_at)}` : ''}`
              : 'Понадобится токен от @BotFather, это минута.'
          }
          badge={<BotBadge bot={bot} />}
          action={
            bot.connected ? (
              <RowMenu
                label="Действия с ботом"
                items={[
                  { title: check.busy ? 'Проверяем…' : 'Проверить', onPick: () => check.run() },
                  { title: 'Изменить токен', onPick: () => setOpen('bot') },
                ]}
              />
            ) : (
              <Button variant="primary" onClick={() => setOpen('bot')}>
                Подключить
              </Button>
            )
          }
        />
        {trouble ? (
          <div className="px-5 pb-4">
            <Notice>{trouble}</Notice>
          </div>
        ) : null}
        {bot.connected ? (
          <div className="border-line border-t">
            <Line
              icon={
                <span className="bg-accent-soft text-accent flex size-10 items-center justify-center rounded-card">
                  <ShieldCheck size={20} strokeWidth={1.75} />
                </span>
              }
              title="Вход в панель"
              text={
                login.ready
                  ? `Через Telegram, без паролей · Client Secret ${login.secret_mask}`
                  : 'Панель узнаёт вас по Telegram. Без этого войти не получится.'
              }
              badge={
                login.ready ? (
                  <Badge tone="neutral">Настроен</Badge>
                ) : (
                  <Badge tone="warn">Нужна настройка</Badge>
                )
              }
              action={
                login.ready ? (
                  <RowMenu
                    label="Действия со входом"
                    items={[
                      ...(firstRun
                        ? []
                        : [{ title: 'Проверить вход', href: '/api/auth/oidc/start' }]),
                      { title: 'Изменить Client Secret', onPick: () => setOpen('login') },
                    ]}
                  />
                ) : (
                  <Button variant="primary" onClick={() => setOpen('login')}>
                    Настроить
                  </Button>
                )
              }
            />
          </div>
        ) : null}
      </Card>
      {open === 'bot' ? <BotDialog bot={bot} onClose={() => setOpen(null)} /> : null}
      {open === 'login' ? <LoginDialog login={login} onClose={() => setOpen(null)} /> : null}
    </section>
  )
}

// ---------------------------------------------------------------------------
//  Строка и её меню
// ---------------------------------------------------------------------------

function Line({
  icon,
  title,
  text,
  badge,
  action,
}: {
  icon: ReactNode
  title: ReactNode
  text: string
  badge: ReactNode
  action: ReactNode
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-3 px-5 py-4 max-[680px]:px-4">
      {icon}
      <div className="min-w-[180px] flex-1">
        <div className="t-label">{title}</div>
        <div className="t-caption">{text}</div>
      </div>
      <div className="flex items-center gap-3 max-[680px]:w-full max-[680px]:justify-between">
        {badge}
        {action}
      </div>
    </div>
  )
}

function TelegramMark() {
  return (
    <span className="flex size-10 shrink-0 items-center justify-center rounded-card bg-tg text-white">
      <svg viewBox="0 0 24 24" className="size-6 fill-current" aria-hidden="true">
        <path d="M9.04 15.6 8.9 19.5c.4 0 .58-.17.8-.38l1.92-1.84 3.98 2.92c.73.4 1.25.19 1.45-.67l2.62-12.3c.24-1.1-.4-1.53-1.12-1.27L3.1 10.04c-1.05.4-1.03.99-.18 1.25l3.95 1.23 9.18-5.79c.43-.28.83-.13.5.16" />
      </svg>
    </span>
  )
}

function BotBadge({ bot }: { bot: Connections['bot'] }) {
  if (bot.problem || (bot.connected && bot.ok === false)) return <Badge tone="err">Ошибка</Badge>
  if (!bot.connected) return <Badge tone="neutral">Не подключён</Badge>
  return bot.running ? <Badge tone="ok">Подключён</Badge> : <Badge tone="warn">Запускается</Badge>
}

interface MenuItem {
  title: string
  onPick?: () => void
  href?: string
}

function RowMenu({ label, items }: { label: string; items: MenuItem[] }) {
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const close = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false)
    }
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && setOpen(false)
    document.addEventListener('pointerdown', close)
    window.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', close)
      window.removeEventListener('keydown', onKey)
    }
  }, [open])

  return (
    <div ref={box} className="relative">
      <button
        type="button"
        aria-label={label}
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        className={ICON_BUTTON}
      >
        <EllipsisVertical size={18} />
      </button>
      {open ? (
        <div className={cn(POPUP, 'top-full right-0 mt-1 w-56')}>
          {items.map((item) =>
            item.href ? (
              <a key={item.title} href={item.href} className={MENU_ITEM}>
                {item.title}
              </a>
            ) : (
              <button
                key={item.title}
                type="button"
                className={MENU_ITEM}
                onClick={() => {
                  setOpen(false)
                  item.onPick?.()
                }}
              >
                {item.title}
              </button>
            ),
          )}
        </div>
      ) : null}
    </div>
  )
}

// ---------------------------------------------------------------------------
//  Окна: слева поле, справа шаги
// ---------------------------------------------------------------------------

interface Step {
  title: string
  text: ReactNode
}

function KeyDialog({
  title,
  help,
  steps,
  busy,
  ready,
  onSave,
  onClose,
  children,
}: {
  title: string
  help: string
  steps: Step[]
  busy: boolean
  ready: boolean
  onSave: () => void
  onClose: () => void
  children: ReactNode
}) {
  return (
    <Modal title={title} onClose={onClose} wide>
      <form
        className="-mx-6 -my-5 grid min-h-full md:grid-cols-[1fr_minmax(0,430px)]"
        onSubmit={(event) => {
          event.preventDefault()
          if (ready && !busy) onSave()
        }}
      >
        <div className="flex flex-col gap-5 px-6 py-5">
          {children}
          <div className="mt-auto flex flex-wrap justify-end gap-2 pt-2">
            <Button onClick={onClose}>Отменить</Button>
            <Button type="submit" variant="primary" disabled={!ready || busy}>
              {busy ? 'Проверяем…' : 'Сохранить'}
            </Button>
          </div>
        </div>
        <div className="bg-surface-2 border-line border-l px-6 py-5 max-md:border-t max-md:border-l-0 md:rounded-br-card">
          <h3 className="t-card mb-4">{help}</h3>
          <ol className="flex flex-col">
            {steps.map((step, index) => (
              <li key={step.title} className="relative flex gap-3.5 pb-5 last:pb-0">
                {index < steps.length - 1 ? (
                  <span className="bg-line absolute top-7 bottom-0 left-[13px] w-0.5" />
                ) : null}
                <span className="border-line-strong bg-surface text-accent z-10 flex size-7 shrink-0 items-center justify-center rounded-full border text-caption font-semibold">
                  {index + 1}
                </span>
                <div className="min-w-0 flex-1 pt-0.5">
                  <div className="text-sm font-semibold">{step.title}</div>
                  <div className="t-caption mt-1">{step.text}</div>
                </div>
              </li>
            ))}
          </ol>
        </div>
      </form>
    </Modal>
  )
}

function BotDialog({ bot, onClose }: { bot: Connections['bot']; onClose: () => void }) {
  const [token, setToken] = useState('')
  const [warnings, setWarnings] = useState<string[] | null>(null)
  const save = useAction(
    async (confirm: boolean) => {
      const answer = await api.post<{ message?: string; needs_confirm?: boolean; warnings?: string[] }>(
        '/integrations/bot',
        { token, confirm },
      )
      if (answer.needs_confirm) {
        setWarnings(answer.warnings ?? [])
        return undefined
      }
      onClose()
      return answer
    },
    { invalidate: TOUCHED },
  )

  if (warnings)
    return (
      <Modal
        title="Подключить этого бота?"
        onClose={() => setWarnings(null)}
        footer={
          <>
            <Button onClick={() => setWarnings(null)}>Оставить как есть</Button>
            <Button variant="danger" disabled={save.busy} onClick={() => save.run(true)}>
              Подключить
            </Button>
          </>
        }
      >
        <div className="flex flex-col gap-3 t-body">
          {warnings.map((text) => (
            <p key={text}>{text}</p>
          ))}
        </div>
      </Modal>
    )

  return (
    <KeyDialog
      title={bot.connected ? 'Изменить токен бота' : 'Подключить Telegram-бота'}
      help="Где взять токен"
      steps={[
        {
          title: 'Откройте @BotFather',
          text: <>В Telegram найдите {BOT_FATHER}, это официальный бот с синей галочкой.</>,
        },
        {
          title: 'Создайте бота',
          text: (
            <>
              Отправьте <b>/newbot</b>, затем имя, его видят люди, и адрес латиницей, в конце{' '}
              <b>bot</b>. Бот уже есть? <b>/mybots</b> → ваш бот → API Token.
            </>
          ),
        },
        {
          title: 'Скопируйте токен',
          text: (
            <>
              Он в ответе отдельной строкой вида <b>цифры:буквы</b>. Нажмите на неё, и она
              скопируется.
            </>
          ),
        },
      ]}
      busy={save.busy}
      ready={token.trim() !== ''}
      onSave={() => save.run(false)}
      onClose={onClose}
    >
      <Field
        label="Токен бота"
        hint="Токен даёт полную власть над ботом. Никому его не отправляйте, даже помощнику в чате."
      >
        <Input
          value={token}
          onChange={setToken}
          placeholder={bot.connected ? bot.token_mask : '1234567890:AAE…'}
          className="secret"
        />
      </Field>
    </KeyDialog>
  )
}

function LoginDialog({ login, onClose }: { login: Connections['login']; onClose: () => void }) {
  const [secret, setSecret] = useState('')
  const save = useAction(() => api.post('/integrations/login', { secret }), {
    invalidate: TOUCHED,
    onDone: onClose,
  })
  return (
    <KeyDialog
      title="Вход в панель через Telegram"
      help="Где взять Client Secret"
      steps={[
        {
          title: 'Откройте настройки входа',
          text: (
            <>
              {BOT_FATHER} → <b>/mybots</b> → ваш бот → Bot Settings → Login Widget.
            </>
          ),
        },
        {
          title: 'Добавьте два адреса в Allowed URLs',
          text: (
            <div className="mt-2 flex flex-col gap-2">
              {login.allowed_urls.map((url) => (
                <CopyLine key={url} value={url} />
              ))}
            </div>
          ),
        },
        { title: 'Скопируйте Client Secret', text: 'Он там же. Вставьте его в поле.' },
      ]}
      busy={save.busy}
      ready={secret.trim() !== ''}
      onSave={() => save.run()}
      onClose={onClose}
    >
      <div className="t-caption">
        Паролей в панели нет: войдёт только тот, чей Telegram в списке доступа.
      </div>
      <Field label="Client Secret">
        <Input
          value={secret}
          onChange={setSecret}
          placeholder={login.secret_mask}
          className="secret"
        />
      </Field>
    </KeyDialog>
  )
}
