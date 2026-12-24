/**
 * Раскладка панели.
 *
 * Меню одно на все экраны и задаётся здесь, а не на каждой странице:
 * иначе пункты разъезжаются, и человек теряет ориентир при переходе.
 *
 * Раскладок три, и они не косметика, а разное устройство экрана.
 *
 *   монитор    меню слева колонкой, содержимое справа;
 *   планшет    меню сжимается до иконок;
 *   телефон    меню выезжает сбоку по кнопке, поверх содержимого.
 *
 * На телефоне меню именно выезжает, а не стоит постоянно: колонка даже в
 * 64 точки съедает там пятую часть экрана. Закрывается тремя способами —
 * нажатием на пункт, на затемнение и клавишей Escape.
 */

import {
  Tag,
  Radio,
  Workflow,
  ChevronsLeft,
  ChevronsRight,
  Eye,
  Bell,
  CircleHelp,
  FileText,
  LayoutDashboard,
  Link2,
  LogOut,
  Megaphone,
  Menu,
  Plug,
  Receipt,
  Rocket,
  Settings,
  ShieldCheck,
  Users,
  X,
  type LucideIcon,
} from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'

import { api } from '@/shared/api/client'
import { topicFor } from '@/shared/guide/topics'
import { cn } from '@/shared/lib/cn'
import { useMe } from '@/shared/lib/me'
import { Avatar, ICON_BUTTON, MENU_ITEM, POPUP } from '@/shared/ui/primitives'
import { OPEN_EVENT } from '@/widgets/GuideDrawer'

interface MenuItem {
  to: string
  label: string
  Icon: LucideIcon
  ownerOnly?: boolean
  end?: boolean
}

const GROUPS: { title: string; items: MenuItem[] }[] = [
  {
    title: '',
    items: [
      { to: '/start', label: 'Начало работы', Icon: Rocket, ownerOnly: true },
      { to: '/', label: 'Сводка', Icon: LayoutDashboard, end: true },
    ],
  },
  {
    title: 'Клиенты',
    items: [
      { to: '/users', label: 'Пользователи', Icon: Users },
      { to: '/payments', label: 'Заказы', Icon: Receipt },
    ],
  },
  {
    title: 'Продажи',
    items: [
      { to: '/products', label: 'Тарифы', Icon: Tag },
      { to: '/channels', label: 'Каналы', Icon: Radio },
    ],
  },
  {
    title: 'Общение',
    items: [
      { to: '/funnel', label: 'Сообщения бота', Icon: Workflow },
      { to: '/broadcasts', label: 'Рассылки', Icon: Megaphone },
      { to: '/sources', label: 'Метки', Icon: Link2 },
    ],
  },
  {
    title: 'Управление',
    items: [
      { to: '/documents', label: 'Документы', Icon: FileText },
      { to: '/connections', label: 'Подключения', Icon: Plug, ownerOnly: true },
      { to: '/settings', label: 'Настройки', Icon: Settings },
      { to: '/staff', label: 'Доступ', Icon: ShieldCheck },
    ],
  },
]

export function Layout({
  children,
  name,
  role,
  canEdit = true,
  locked = false,
}: {
  children: ReactNode
  name: string
  role: string
  canEdit?: boolean
  /** До первого входа: видно всё меню, открыты только «Подключения» */
  locked?: boolean
}) {
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const brand = useMe()?.project_name
  const [menuOpen, setMenuOpen] = useState(false)
  // Свернуть меню до иконок — по кнопке, и запомнить выбор в браузере:
  // кто свернул, тот хочет больше места и в следующий раз
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem('sidebar-collapsed') === '1'
    } catch {
      return false
    }
  })
  const toggleCollapsed = () =>
    setCollapsed((value) => {
      try {
        localStorage.setItem('sidebar-collapsed', value ? '0' : '1')
      } catch {
        /* без хранилища — просто не запомнится */
      }
      return !value
    })

  // Раздел выдачи доступа виден только владельцу панели. Прятать его —
  // не защита, защита стоит на сервере; это чтобы администратор не
  // натыкался на пункт, который ему всегда отказывает.
  const isOwner = role === 'owner'

  // Переход закрывает меню сам: оставить его открытым поверх новой
  // страницы значит заставить закрывать вручную каждый раз.
  useEffect(() => setMenuOpen(false), [pathname])

  useEffect(() => {
    if (!menuOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenuOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [menuOpen])

  const logout = async () => {
    await api.post('/auth/logout').catch(() => {})
    navigate('/login', { replace: true })
    window.location.reload()
  }

  return (
    <div className="flex min-h-screen">
      {/* Шапка только на телефоне: на широком экране её роль выполняет
          само боковое меню. */}
      <header className="border-line bg-surface fixed top-0 right-0 left-0 z-30 hidden h-[calc(3.5rem+env(safe-area-inset-top))] items-center gap-2 border-b px-2 pt-[env(safe-area-inset-top)] max-[680px]:flex">
        <button
          onClick={() => setMenuOpen(true)}
          title="Меню"
          className="text-ink flex h-11 w-11 items-center justify-center"
        >
          <Menu size={22} strokeWidth={1.75} />
        </button>
        <img src="/logo.png" alt="" className="rounded-control size-7" />
        <div className="min-w-0 flex-1 truncate t-card">{brand}</div>
        {locked ? null : <TopActions name={name} isOwner={isOwner} onLogout={logout} />}
      </header>

      {/* Затемнение под выехавшим меню. Нажатие по нему закрывает —
          привычнее, чем целиться в крестик. */}
      {menuOpen && (
        <div
          onClick={() => setMenuOpen(false)}
          className="bg-scrim fixed inset-0 z-40 hidden max-[680px]:block"
        />
      )}

      <aside
        className={cn(
          'w-sidebar border-line bg-surface-2 sticky top-0 z-20 flex h-dvh shrink-0 flex-col border-r',
          'max-[900px]:w-16',
          collapsed && 'min-[681px]:w-16',
          // Сворачивается плавно, а не прыжком
          'min-[681px]:transition-[width] min-[681px]:duration-300 min-[681px]:ease-in-out',
          'max-[680px]:fixed max-[680px]:z-50 max-[680px]:w-sidebar max-[680px]:transition-transform',
          menuOpen ? 'max-[680px]:translate-x-0' : 'max-[680px]:-translate-x-full',
        )}
      >
        {/* Обрезка — здесь, а не на самом aside. Блоки внутри постоянной
            ширины (см. nav), и без обрезки свёрнутое меню показывало их
            целиком поверх страницы: подсветку пункта, разделители, подвал.
            На aside обрезку ставить нельзя — она срезала бы кружок
            сворачивания, который торчит за его правый край. */}
        <div className="flex h-full min-h-0 w-full flex-col overflow-hidden">
        <div className="border-line flex w-sidebar shrink-0 items-center gap-2.5 px-[18px] pt-4 pb-3 max-[680px]:pt-[calc(1rem+env(safe-area-inset-top))]">
          {/* Знак панели: по нему вкладка узнаётся среди десятка других,
              а меню перестаёт начинаться с пустого места. */}
          <img src="/logo.png" alt="" className="rounded-control size-7 shrink-0" />
          <div
            className={cn(
              'min-w-0 flex-1 whitespace-nowrap transition-opacity duration-200 max-[900px]:opacity-0 max-[680px]:opacity-100',
              collapsed && 'min-[681px]:opacity-0',
            )}
          >
            <div className="truncate text-sm font-semibold">{brand}</div>
            <div className="text-muted text-xs">Панель администратора</div>
          </div>
          <button
            onClick={() => setMenuOpen(false)}
            title="Закрыть"
            className="text-muted hover:text-ink hidden max-[680px]:block"
          >
            <X size={20} strokeWidth={1.5} />
          </button>
        </div>

        {/* Ширина содержимого постоянная, а видно его столько, сколько
            позволяет ширина меню. Так при сворачивании ничего не
            переставляется: панель закрывается справа налево, а подписи
            уезжают за край, вместо того чтобы исчезнуть разом. */}
        <nav className="flex w-sidebar shrink-0 flex-1 flex-col gap-3.5 overflow-x-hidden overflow-y-auto px-2 pt-1 pb-4 [scrollbar-width:none]">
          {GROUPS.map((group, groupIndex) => (
            <div key={groupIndex} className="flex flex-col gap-px">
              {group.title ? (
                <div
                  className={cn(
                    'text-muted h-[22px] px-3.5 pt-0.5 text-xs font-medium whitespace-nowrap transition-opacity duration-200',
                    'max-[900px]:opacity-0 max-[680px]:opacity-100',
                    collapsed && 'min-[681px]:opacity-0',
                  )}
                >
                  {group.title}
                </div>
              ) : null}
              {group.items
                .filter((item) => !item.ownerOnly || isOwner)
                .map(({ to, label, Icon, end }) => (
                  <NavLink
                    key={to}
                    to={to}
                    end={end}
                    title={locked && to !== '/connections' ? `${label}: откроется после входа` : label}
                    aria-disabled={locked && to !== '/connections'}
                    onClick={(event) => {
                      if (locked && to !== '/connections') event.preventDefault()
                    }}
                    className={({ isActive }) =>
                      cn(
                        'rounded-control flex h-[34px] shrink-0 items-center gap-3 px-4 text-sm whitespace-nowrap',
                        // Свёрнутое меню: подсветка — квадрат вокруг иконки,
                        // а не полоса, срезанная краем меню
                        'max-[900px]:min-[681px]:w-12',
                        collapsed && 'min-[681px]:w-12',
                        'max-[680px]:h-11',
                        isActive
                          ? 'bg-nav-hover text-ink font-medium'
                          : 'text-text-2 hover:bg-nav-hover',
                        locked && to !== '/connections' && 'cursor-default opacity-40',
                      )
                    }
                  >
                    <Icon size={16} strokeWidth={1.75} className="shrink-0" />
                    <span
                      className={cn(
                        'transition-opacity duration-200 max-[900px]:opacity-0 max-[680px]:opacity-100',
                        collapsed && 'min-[681px]:opacity-0',
                      )}
                    >
                      {label}
                    </span>
                  </NavLink>
                ))}
            </div>
          ))}
        </nav>

        {/* Свернуть меню — внизу, подписью, как в привычных панелях.
            На планшете меню и так узкое, на телефоне выезжает: там
            кнопка не нужна. */}
        <div className="border-line w-sidebar shrink-0 border-t p-2 max-[900px]:hidden">
          <button
            onClick={toggleCollapsed}
            title={collapsed ? 'Развернуть меню' : 'Свернуть меню'}
            className={cn(
              'rounded-control text-text-2 hover:bg-nav-hover flex h-[34px] w-full items-center gap-3 px-4 text-sm whitespace-nowrap',
              collapsed && 'w-12',
            )}
          >
            {collapsed ? (
              <ChevronsRight size={16} strokeWidth={1.75} className="shrink-0" />
            ) : (
              <ChevronsLeft size={16} strokeWidth={1.75} className="shrink-0" />
            )}
            <span className={cn('transition-opacity duration-200', collapsed && 'opacity-0')}>
              Свернуть меню
            </span>
          </button>
        </div>
        </div>
      </aside>

      <main className="min-w-0 flex-1 px-10 pb-16 max-[1200px]:px-6 max-[680px]:px-4 max-[680px]:pt-[calc(4.5rem+env(safe-area-inset-top))] max-[680px]:pb-[calc(2.5rem+env(safe-area-inset-bottom))]">
        {/* Шапка во всю ширину рабочей области: справка, уведомления,
            профиль стоят у правого края экрана, а не над кнопками страницы. */}
        <div className="bg-bg sticky top-0 z-20 -mx-10 mb-3 flex h-[60px] items-center justify-end px-10 max-[1200px]:-mx-6 max-[1200px]:px-6 max-[680px]:hidden">
          {locked ? null : <TopActions name={name} isOwner={isOwner} onLogout={logout} />}
        </div>
        {/* Предел ширины: строку во весь большой монитор глаз теряет
            на обратном ходе. */}
        <div className="mx-auto w-full max-w-[1680px]">
          {/* Иначе выключенные кнопки выглядят как поломка панели */}
          {!canEdit && (
            <div className="bg-surface-2 text-text-2 rounded-control mb-5 flex items-center gap-2.5 px-3 py-2.5 text-caption">
              <Eye size={17} strokeWidth={1.75} className="shrink-0" />
              <span>
                Режим просмотра. У роли «Наблюдатель» нет прав на изменения —
                данные и выгрузки доступны, кнопки действий выключены.
              </span>
            </div>
          )}
          {children}
        </div>
      </main>
    </div>
  )
}

export function PageHeader({
  title,
  subtitle,
  actions,
}: {
  title: string
  subtitle?: string
  actions?: ReactNode
}) {
  return (
    <div className="mb-6 flex flex-wrap items-start gap-4">
      <div className="min-w-0 flex-1">
        <h1 className="t-page">{title}</h1>
        {subtitle ? <div className="t-caption mt-1 max-w-prose">{subtitle}</div> : null}
      </div>
      {/* На телефоне кнопка растягивается на всю ширину: по узкой кнопке
          в углу промахиваются пальцем. */}
      {actions ? (
        <div className="flex gap-2 max-[680px]:w-full max-[680px]:[&>*]:flex-1">{actions}</div>
      ) : null}
    </div>
  )
}

/** Кто вошёл: кружок с буквой справа сверху, по нажатию — имя, роль и «Выйти». */
function UserMenu({
  name,
  isOwner,
  onLogout,
}: {
  name: string
  isOwner: boolean
  onLogout: () => void
}) {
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

  const role = useMe()?.role_label

  return (
    <div ref={box} className="relative">
      <button
        onClick={() => setOpen((value) => !value)}
        title={name}
        aria-label="Профиль"
        aria-expanded={open}
        className="hover:ring-accent-soft rounded-full hover:ring-4"
      >
        <Avatar name={name} />
      </button>
      {open ? (
        <div className={cn(POPUP, 'top-full right-0 z-50 mt-2 w-60')}>
          <div className="border-line-soft mb-1 border-b px-2.5 pt-1.5 pb-2.5">
            <div className="truncate text-sm font-semibold">{name}</div>
            <div className="t-caption">{role || (isOwner ? 'Владелец' : '')}</div>
          </div>
          <button
            onClick={onLogout}
            className={MENU_ITEM}
          >
            <LogOut size={16} strokeWidth={1.75} /> Выйти
          </button>
        </div>
      ) : null}
    </div>
  )
}

function TopActions(props: { name: string; isOwner: boolean; onLogout: () => void }) {
  return (
    <div className="flex items-center gap-1">
      <HelpButton />
      <Notifications />
      <div className="w-1" />
      <UserMenu {...props} />
    </div>
  )
}

/** Справка по разделу, а где её нет — вся инструкция. */
function HelpButton() {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  return (
    <button
      title="Справка"
      aria-label="Справка"
      className={ICON_BUTTON}
      onClick={() => {
        if (topicFor(pathname)) window.dispatchEvent(new Event(OPEN_EVENT))
        else navigate('/guide')
      }}
    >
      <CircleHelp size={17} strokeWidth={1.75} />
    </button>
  )
}

interface Warning {
  level: string
  text: string
  link: string
  action: string
}

/** Незакрытые вопросы со сводки на любой странице: курс без канала,
 *  неотправленные чеки, выключенная оплата. */
function Notifications() {
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  const { data } = useQuery({
    queryKey: ['warnings'],
    queryFn: () => api.get<{ warnings: Warning[] }>('/overview/warnings'),
    refetchInterval: 60_000,
    throwOnError: false,
  })
  const items = data?.warnings ?? []
  const urgent = items.filter((item) => item.level !== 'info').length

  useEffect(() => {
    if (!open) return
    const close = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', close)
    return () => document.removeEventListener('pointerdown', close)
  }, [open])

  return (
    <div ref={box} className="relative">
      <button
        title="Уведомления"
        aria-label="Уведомления"
        aria-expanded={open}
        className={ICON_BUTTON}
        onClick={() => setOpen((value) => !value)}
      >
        <Bell size={17} strokeWidth={1.75} />
        {urgent > 0 ? (
          <span className="bg-err absolute top-1 right-1 flex min-w-4 items-center justify-center rounded-full px-1 text-tiny leading-4 font-semibold text-white">
            {urgent}
          </span>
        ) : null}
      </button>
      {open ? (
        <div
          className={cn(
            POPUP,
            'top-full right-0 z-50 mt-2 w-[min(360px,calc(100vw-24px))] max-[680px]:-right-11',
          )}
        >
          <div className="border-line-soft mb-1 border-b px-2.5 pt-1.5 pb-2.5 text-sm font-semibold">Уведомления</div>
          {items.length === 0 ? (
            <div className="t-caption px-4 py-6 text-center">Всё в порядке, вопросов нет.</div>
          ) : (
            <div className="max-h-[60vh] overflow-y-auto">
              {items.map((item, index) => (
                <button
                  key={index}
                  onClick={() => {
                    setOpen(false)
                    navigate(item.link)
                  }}
                  className={cn(MENU_ITEM, 'items-start gap-2.5')}
                >
                  <span
                    className={cn(
                      'mt-1.5 size-2 shrink-0 rounded-full',
                      item.level === 'danger' ? 'bg-err' : item.level === 'warning' ? 'bg-warn' : 'bg-line-strong',
                    )}
                  />
                  <span className="min-w-0">
                    <span className="block">{item.text}</span>
                    <span className="text-accent text-xs">{item.action} →</span>
                  </span>
                </button>
              ))}
            </div>
          )}
        </div>
      ) : null}
    </div>
  )
}
