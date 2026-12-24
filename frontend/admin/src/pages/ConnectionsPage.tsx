/**
 * Подключения: бот, вход через Telegram, платежи, нейросеть, связь с Telegram.
 *
 * Сразу после установки вкладка открыта без входа (firstRun): войти ещё
 * нельзя, пока не подключён бот. Тогда здесь только строка Telegram.
 */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'

import { AiCard } from '@/features/connections/AiCard'
import { PaymentsCard } from '@/features/connections/PaymentsCard'
import { CONNECTIONS, TelegramCard, type Connections } from '@/features/connections/TelegramCard'
import { api } from '@/shared/api/client'
import { useAction } from '@/shared/lib/useAction'
import { PageErrors } from '@/shared/ui/PageErrors'
import { Button, Field, Input, Skeleton, buttonClass } from '@/shared/ui/primitives'
import { PageHeader } from '@/widgets/Layout'

export function ConnectionsPage({ firstRun = false }: { firstRun?: boolean }) {
  const { data } = useQuery({
    queryKey: CONNECTIONS,
    queryFn: () => api.get<Connections>('/integrations'),
    // Бот поднимается с новым токеном сам, за несколько секунд — ждём его
    refetchInterval: (query) => {
      const bot = query.state.data?.bot
      return bot?.connected && !bot.running ? 3000 : false
    },
  })

  return (
    <>
      <PageHeader
        title="Подключения"
        subtitle={
          firstRun
            ? 'Подключите бота и настройте вход. После входа откроются остальные разделы.'
            : 'Ключи хранятся на вашем сервере в зашифрованном виде. Панель показывает только последние знаки.'
        }
      />
      {data ? (
        <div className="flex max-w-[760px] flex-col gap-6">
          <TelegramCard data={data} firstRun={firstRun} />
          {firstRun ? (
            data.login.ready ? (
              <a
                href="/api/auth/oidc/start"
                className={buttonClass('primary', 'h-10 self-start px-5 text-sm max-[680px]:w-full')}
              >
                Войти через Telegram
              </a>
            ) : null
          ) : (
            <>
              <PageErrors>
                <PaymentsCard />
              </PageErrors>
              <PageErrors>
                <AiCard />
              </PageErrors>
              <RelayCard url={data.relay.url} />
            </>
          )}
        </div>
      ) : (
        <Skeleton h={320} />
      )}
    </>
  )
}

// ---------------------------------------------------------------------------
//  Связь с Telegram
// ---------------------------------------------------------------------------

function RelayCard({ url }: { url: string }) {
  const [value, setValue] = useState(url)
  const save = useAction(() => api.post('/integrations/relay', { url: value }), {
    invalidate: [CONNECTIONS],
  })
  return (
    <details className="border-line rounded-card bg-surface border" open={Boolean(url)}>
      <summary className="cursor-pointer px-6 py-4 t-label max-md:px-4">
        Связь с Telegram{url ? ': через переходник' : ''}
      </summary>
      <div className="flex flex-col gap-3 px-6 pb-6 max-md:px-4">
        <div className="t-caption">
          Обычно ничего менять не нужно. С некоторых серверов Telegram недоступен, тогда бот ходит
          к нему через ваш переходник на Cloudflare. Как его создать, подскажет Codex: попросите
          «настрой переходник к Telegram».
        </div>
        <Field label="Адрес переходника">
          <Input value={value} onChange={setValue} placeholder="https://имя.workers.dev" />
        </Field>
        <div>
          <Button disabled={value.trim() === url || save.busy} onClick={() => save.run()}>
            {save.busy ? 'Проверяем…' : 'Проверить и сохранить'}
          </Button>
        </div>
      </div>
    </details>
  )
}
