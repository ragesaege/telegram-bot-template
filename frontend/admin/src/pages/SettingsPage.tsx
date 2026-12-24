/** Настройки: тексты бота и всё, что правится без разработчика. */

import { useQuery } from '@tanstack/react-query'
import { RotateCcw } from 'lucide-react'
import { useEffect, useState } from 'react'

import { api } from '@/shared/api/client'
import { useAction } from '@/shared/lib/useAction'
import {
  Badge,
  Button,
  Card,
  FieldBox,
  FormatHint,
  Input,
  Skeleton,
  Textarea,
  Toggle,
} from '@/shared/ui/primitives'
import { PageHeader } from '@/widgets/Layout'

interface Param {
  key: string
  title: string
  kind: string
  section: string
  hint: string
  default: string
  value: string
  is_default: boolean
}

const KEY = ['settings']

export function SettingsPage() {
  const { data, isLoading } = useQuery({
    queryKey: KEY,
    queryFn: () => api.get<{ sections: string[]; params: Param[] }>('/settings'),
  })

  // Правки держим в одном месте: сохраняется всё разом.
  // Так владелец правит три текста подряд и один раз нажимает кнопку.
  const [draft, setDraft] = useState<Record<string, string | boolean>>({})
  useEffect(() => setDraft({}), [data])

  const save = useAction(() => api.post('/settings/save', { values: draft }), {
    invalidate: [KEY, ['overview'], ['warnings'], ['me'], ['onboarding']],
    onDone: () => setDraft({}),
  })
  const reset = useAction((key: string) => api.post(`/settings/reset/${key}`), {
    invalidate: [KEY],
  })

  if (isLoading || !data) {
    return (
      <>
        <PageHeader title="Настройки" />
        <Skeleton h={320} />
      </>
    )
  }

  const value = (param: Param) =>
    param.key in draft ? draft[param.key] : param.kind === 'bool' ? param.value === '1' : param.value

  const set = (key: string, next: string | boolean) =>
    setDraft((prev) => ({ ...prev, [key]: next }))

  const dirty = Object.keys(draft).length > 0

  return (
    <>
      <PageHeader
        title="Настройки"
        actions={
          <Button variant="primary" disabled={!dirty || save.busy} onClick={() => save.run()}>
            {dirty ? 'Сохранить' : 'Всё сохранено'}
          </Button>
        }
      />

      <div className="flex flex-col gap-6">
        {data.sections.map((section) => (
          <Card key={section} className="gap-5">
            <h2 className="t-card">{section}</h2>

            {data.params
              .filter((param) => param.section === section)
              .map((param) => (
                <div key={param.key} className="flex flex-col gap-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="t-label">{param.title}</span>
                    {/* Пометка нужна владельцу: по ней видно, что он уже
                        правил, а что осталось заводским. */}
                    {!param.is_default && <Badge tone="accent">изменён</Badge>}
                    {param.kind === 'textarea' && !param.is_default && (
                      <Button
                        variant="link"
                        onClick={() => {
                          if (confirm(`Вернуть «${param.title}» к заводскому тексту?`))
                            reset.run(param.key)
                        }}
                        className="text-muted hover:text-ink font-normal"
                      >
                        <RotateCcw size={13} strokeWidth={1.75} /> вернуть заводской
                      </Button>
                    )}
                  </div>

                  {param.hint && <div className="t-caption">{param.hint}</div>}

                  {param.kind === 'bool' ? (
                    <Toggle
                      on={Boolean(value(param))}
                      onChange={(next) => set(param.key, next)}
                    />
                  ) : param.kind === 'textarea' ? (
                    <>
                      <FieldBox>
                        <Textarea
                          value={String(value(param))}
                          onChange={(next) => set(param.key, next)}
                          rows={6}
                        />
                      </FieldBox>
                      <FormatHint />
                    </>
                  ) : (
                    <FieldBox>
                      <Input
                        value={String(value(param))}
                        onChange={(next) => set(param.key, next)}
                        inputMode={param.kind === 'int' ? 'numeric' : undefined}
                      />
                    </FieldBox>
                  )}
                </div>
              ))}
          </Card>
        ))}
      </div>

      {/* Кнопка продублирована внизу: разделов много, и прокручивать
          обратно наверх ради сохранения — лишнее движение. */}
      <div className="mt-6">
        <Button variant="primary" disabled={!dirty || save.busy} onClick={() => save.run()}>
          {dirty ? 'Сохранить' : 'Всё сохранено'}
        </Button>
      </div>
    </>
  )
}
