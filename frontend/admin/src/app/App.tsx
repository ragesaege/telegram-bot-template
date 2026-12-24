/**
 * Корень панели: кто вошёл, куда пускать, что показывать.
 *
 * Проверка входа одна на всё приложение: страницы не решают сами, что
 * делать с ответом «не авторизован», поэтому все разделы ведут себя
 * одинаково.
 */

import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { Suspense, lazy, useEffect } from 'react'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'

import { AccessPage } from '@/features/auth/AccessPage'
import { LoginPage, useAuthOptions } from '@/features/auth/LoginPage'
import { BroadcastsPage } from '@/pages/BroadcastsPage'
import { ConnectionsPage } from '@/pages/ConnectionsPage'
import { DocumentsPage } from '@/pages/DocumentsPage'
import { GuidePage } from '@/pages/GuidePage'
import { OverviewPage } from '@/pages/OverviewPage'
import { PaymentsPage } from '@/pages/PaymentsPage'
import { ProductsPage } from '@/pages/ProductsPage'
import { ChannelsPage } from '@/pages/ChannelsPage'
// Холст тяжёлый (React Flow), грузится только когда открыли раздел
const FunnelPage = lazy(() => import('@/pages/FunnelPage').then((m) => ({ default: m.FunnelPage })))
import { SettingsPage } from '@/pages/SettingsPage'
import { SourcesPage } from '@/pages/SourcesPage'
import { StartPage } from '@/pages/StartPage'
import { UserCardPage } from '@/pages/UserCardPage'
import { UsersPage } from '@/pages/UsersPage'
import { api, ApiError, SIGNED_OUT_EVENT } from '@/shared/api/client'
import { MeContext, type Me } from '@/shared/lib/me'
import { PageErrors } from '@/shared/ui/PageErrors'
import { Button, EmptyState, Skeleton } from '@/shared/ui/primitives'
import { ToastHost } from '@/shared/ui/toast'
import { GuideDrawer } from '@/widgets/GuideDrawer'
import { Layout } from '@/widgets/Layout'

const client = new QueryClient({
  defaultOptions: {
    queries: {
      // Не перезапрашивать всё при каждом возврате на вкладку: панель
      // заметно «моргала», а первый запрос после сна вкладки часто падает
      // по сети. Свежие данные приходят при переходе между разделами
      // и после любого действия (useAction перечитывает затронутое).
      refetchOnWindowFocus: false,
      staleTime: 30_000,
      // Раздел без данных показывает экран ошибки (PageErrors). Если данные
      // уже на экране, сбой обновления их не убирает.
      throwOnError: (_error, query) => query.state.data === undefined,
      retry: (count, error) => !(error instanceof ApiError && error.isUnauthorized) && count < 2,
    },
  },
})

/** Сразу после установки: та же панель, но открыты только «Подключения». */
function FirstRun({ projectName }: { projectName: string }) {
  const nobody: Me = {
    username: '',
    display_name: '',
    role: 'owner',
    role_label: '',
    can_edit: true,
    is_owner: true,
    telegram_id: 0,
    project_name: projectName,
  }
  return (
    <MeContext.Provider value={nobody}>
      <Layout name="" role="owner" locked>
        <PageErrors>
          <Routes>
            <Route path="/connections" element={<ConnectionsPage firstRun />} />
            <Route path="*" element={<Navigate to="/connections" replace />} />
          </Routes>
        </PageErrors>
      </Layout>
    </MeContext.Provider>
  )
}

function Shell() {
  const me = useQuery<Me>({
    queryKey: ['me'],
    queryFn: () => api.get<Me>('/auth/me'),
    throwOnError: false,
  })

  // Страница входа — только когда сервер прямо ответил «нужно войти».
  // Сетевой сбой после сна вкладки не означает выход из учётной записи.
  const signedOut = me.error instanceof ApiError && me.error.status === 401

  const options = useAuthOptions(signedOut)

  // Любой раздел получил 401 — переспрашиваем «кто я». Сессии и правда
  // нет — покажется вход; это был единичный сбой — ничего не изменится.
  const refetchMe = me.refetch
  useEffect(() => {
    const onSignedOut = () => void refetchMe()
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut)
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut)
  }, [refetchMe])

  // Вкладка подписана именем проекта: у владельца может быть не один бот
  const projectName = me.data?.project_name
  useEffect(() => {
    if (projectName) document.title = projectName
  }, [projectName])

  if (me.isLoading) {
    return (
      <div className="mx-auto flex max-w-[900px] flex-col gap-3 p-8">
        <Skeleton h={40} />
        <Skeleton h={120} />
        <Skeleton h={240} />
      </div>
    )
  }

  if (signedOut) {
    if (options.isLoading) return null
    if (options.data?.setup) return <FirstRun projectName={options.data.project_name} />
    return <LoginPage subtitle="Панель администратора" />
  }

  // Первая загрузка не удалась по другой причине — сервер недоступен.
  // Это не повод просить войти: сессия, скорее всего, в порядке.
  if (!me.data) {
    return (
      <div className="flex min-h-dvh flex-col items-center justify-center gap-3 p-6 text-center">
        <div className="t-heading">Панель не отвечает</div>
        <div className="t-caption max-w-[360px]">
          Проверьте интернет. Если всё в порядке, сервер, скорее всего, обновляется — это
          минута.
        </div>
        <Button onClick={() => void me.refetch()}>
          Повторить
        </Button>
      </div>
    )
  }

  return (
    <MeContext.Provider value={me.data}>
      <Layout name={me.data.display_name} role={me.data.role} canEdit={me.data.can_edit}>
      <PageErrors>
      <Routes>
        <Route path="/" element={<OverviewPage />} />
        <Route path="/start" element={me.data.is_owner ? <StartPage /> : <Navigate to="/" replace />} />
        <Route path="/users" element={<UsersPage />} />
        <Route path="/users/:id" element={<UserCardPage />} />
        <Route path="/payments" element={<PaymentsPage />} />
        <Route path="/products" element={<ProductsPage />} />
        <Route path="/channels" element={<ChannelsPage />} />
        <Route
          path="/funnel"
          element={
            <Suspense fallback={<Skeleton h={520} />}>
              <FunnelPage />
            </Suspense>
          }
        />
        {/* Старый адрес напоминаний: ссылки на него остались
            в инструкции и в предупреждениях сводки. */}
        <Route
          path="/followups"
          element={<Navigate to="/funnel?sheet=reminders" replace />}
        />
        <Route path="/broadcasts" element={<BroadcastsPage />} />
        <Route path="/sources" element={<SourcesPage />} />
        <Route path="/documents" element={<DocumentsPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route
          path="/connections"
          element={
            me.data.is_owner ? (
              <ConnectionsPage />
            ) : (
              <EmptyState
                title="Подключения открывает только владелец"
                hint="Здесь хранятся ключи бота, платёжной системы и нейросети. Передайте владельцу, что нужно подключить."
              />
            )
          }
        />
        <Route path="/staff" element={<AccessPage />} />
        <Route path="/guide" element={<GuidePage />} />
        {/* Неизвестный адрес ведёт на сводку, а не на пустой экран:
            чаще всего это старая закладка. */}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      </PageErrors>

      {/* Справка поверх раскладки, а не внутри страницы: она нужна
          в любом разделе и не должна зависеть от того, что страница
          успела отрисовать. */}
      <GuideDrawer />
      </Layout>
    </MeContext.Provider>
  )
}

export function App() {
  return (
    <QueryClientProvider client={client}>
      <ToastHost>
        <BrowserRouter>
          <Shell />
        </BrowserRouter>
      </ToastHost>
    </QueryClientProvider>
  )
}
