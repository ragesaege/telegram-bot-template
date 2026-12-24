/**
 * Заказы: кто что купил, открылся ли доступ и вручён ли чек.
 *
 * Чек вручную нужен, только если самозанятый принимает оплату через ЮKassa:
 * она за него чеки не пробивает, а вручить их обязательно (ст. 14 закона
 * 422-ФЗ). Для таких заказов есть отправка ссылки и фильтр «ждут чека».
 */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'

import { api } from '@/shared/api/client'
import { useAction } from '@/shared/lib/useAction'
import { PAYMENT_TONE, dateTime, num, plural, rub, shorten } from '@/shared/lib/format'
import {
  Badge,
  Button,
  Chips,
  ClientChip,
  EmptyState,
  FieldBox,
  Input,
  Notice,
  Pager,
  Skeleton,
  TBody,
  TCell,
  THead,
  TRow,
  Table,
  Toolbar,
} from '@/shared/ui/primitives'
import { PageHeader } from '@/widgets/Layout'

interface PaymentRow {
  id: number
  user_id: number
  user_name: string | null
  created_at: string | null
  granted_at: string | null
  tariff_title: string | null
  tariff_code: string | null
  amount: number
  status: string
  status_label: string
  can_recheck: boolean
  hold_reason: string | null
  refunded_amount: number
  receipt_sent_at: string | null
  receipt_by: 'provider' | 'seller' | 'manual'
  provider_title: string
  can_mark_refund: boolean
  is_test: boolean
}

interface PaymentsData {
  payments: PaymentRow[]
  statuses: { value: string; label: string; count: number }[]
  counts_all: number
  no_receipt: number
  page: number
  pages: number
  total: number
  problem: { text: string; link: string; action: string } | null
}

export function PaymentsPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const status = params.get('status') ?? ''
  const page = Number(params.get('page') ?? 1)

  const key = ['payments', status, page]
  const { data, isLoading } = useQuery({
    queryKey: key,
    queryFn: () => api.get<PaymentsData>(`/payments?status=${status}&page=${page}`),
  })

  const recheck = useAction((id: number) => api.post(`/payments/${id}/recheck`), {
    invalidate: [['payments'], ['overview']],
  })

  const confirmHeld = useAction((id: number) => api.post(`/payments/${id}/confirm`), {
    invalidate: [['payments'], ['overview']],
  })

  const refunded = useAction((id: number) => api.post(`/payments/${id}/refunded`), {
    invalidate: [['payments'], ['overview']],
  })

  const setStatus = (value: string) => {
    setParams(value ? { status: value } : {})
  }

  if (isLoading || !data) {
    return (
      <>
        <PageHeader title="Заказы" />
        <Skeleton h={320} />
      </>
    )
  }

  return (
    <>
      <PageHeader
        title="Заказы"
        subtitle="Кто что купил, открылся ли доступ и отправлен ли чек. Комиссии и возвраты — в кабинете платёжной системы. Полный возврат через ЮKassa закрывает доступ сам, возврат через Prodamus отметьте здесь."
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

      {data.no_receipt > 0 && status !== 'no_receipt' && (
        <div className="mb-4">
          <Notice tone="warn">
            Чек не отправлен по {num(data.no_receipt)}{' '}
            {plural(data.no_receipt, 'оплате', 'оплатам', 'оплатам')}. Самозанятый обязан вручить его
            покупателю: откройте фильтр «ждут чека».
          </Notice>
        </div>
      )}

      <Chips
        value={status}
        onChange={setStatus}
        items={[
          { value: '', label: 'все', count: data.counts_all },
          ...(data.no_receipt > 0 || status === 'no_receipt'
            ? [{ value: 'no_receipt', label: 'ждут чека', count: data.no_receipt }]
            : []),
          ...data.statuses.map((item) => ({
            value: item.value,
            label: item.label,
            count: item.count,
          })),
        ]}
      />

      <Toolbar
        left={`Найдено: ${num(data.total)}`}
        right={
          <>
            <Button onClick={() => window.open('/api/export/payments', '_blank')}>
              Выгрузить всё
            </Button>
            <Button onClick={() => window.open('/api/export/payments?only_paid=1', '_blank')}>
              Только оплаченные
            </Button>
          </>
        }
      />

      {data.payments.length === 0 ? (
        <EmptyState
          title={
            status === 'no_receipt'
              ? 'Все чеки отправлены'
              : status
                ? 'С таким статусом заказов нет'
                : 'Платежей пока нет'
          }
          hint={
            status === 'no_receipt'
              ? 'Новые оплаты появятся здесь, пока по ним не уйдёт чек.'
              : status
                ? undefined
                : 'Они появятся здесь сразу после первой покупки.'
          }
        />
      ) : (
        <Table>
          <THead
            columns={[
              '№',
              'Создан',
              { label: 'Покупатель', primary: true },
              { label: 'Сумма', right: true },
              'Статус',
              'Доступ',
              'Чек',
            ]}
          />
          <TBody>
            {data.payments.map((payment) => (
              <TRow key={payment.id} onClick={() => navigate(`/users/${payment.user_id}`)}>
                <TCell muted nowrap>
                  {payment.id}
                </TCell>
                <TCell muted nowrap>
                  {dateTime(payment.created_at)}
                </TCell>
                <TCell>
                  {/* Что куплено — второй строкой под именем: названия
                      тарифов длинные, своя колонка отбирала бы ширину. */}
                  <ClientChip
                    name={payment.user_name ?? `id ${payment.user_id}`}
                    caption={shorten(payment.tariff_title ?? payment.tariff_code, 42) || 'тариф удалён'}
                  />
                </TCell>
                <TCell right nowrap>
                  {rub(payment.amount)}
                  {payment.refunded_amount > 0 && (
                    <div className="t-caption">возврат {rub(payment.refunded_amount)}</div>
                  )}
                </TCell>
                <TCell>
                  {/* Действия рядом со статусом: в своей колонке справа их на
                      ноутбуке не было видно без прокрутки. */}
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 whitespace-nowrap max-md:justify-end">
                    <Badge className="whitespace-nowrap" tone={PAYMENT_TONE[payment.status] ?? 'neutral'}>
                      {payment.status_label}
                    </Badge>
                    {/* Пришла не та сумма: скидка это или ошибка, решает владелец. */}
                    {payment.hold_reason && (
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={confirmHeld.busy}
                        onClick={() => {
                          if (confirm(`${payment.hold_reason}. Всё равно открыть доступ?`))
                            confirmHeld.run(payment.id)
                        }}
                      >
                        Открыть доступ
                      </Button>
                    )}
                    {payment.can_mark_refund && (
                      <Button
                        size="sm"
                        disabled={refunded.busy}
                        onClick={() => {
                          if (
                            confirm(
                              'Отметить возврат? Доступ по этому заказу закроется. Сами деньги вернуть нужно в кабинете Prodamus.',
                            )
                          )
                            refunded.run(payment.id)
                        }}
                      >
                        Отметить возврат
                      </Button>
                    )}
                    {/* Отмена в ЮKassa окончательная, спрашивать там нечего.
                        По оплаченным проверка подхватывает возврат, если
                        уведомление о нём не дошло. */}
                    {['pending', 'waiting_for_capture', 'succeeded'].includes(payment.status) &&
                      !payment.hold_reason &&
                      payment.can_recheck && (
                      <Button
                        size="sm"
                        disabled={recheck.busy}
                        onClick={() => recheck.run(payment.id)}
                        title="Спросить у ЮKassa настоящее состояние платежа"
                      >
                        Проверить
                      </Button>
                    )}
                  </div>
                  {payment.is_test && <div className="t-caption mt-1">тестовый, без денег</div>}
                  {payment.hold_reason && <div className="t-caption mt-1">{payment.hold_reason}</div>}
                </TCell>
                <TCell muted nowrap>
                  {payment.granted_at ? (
                    dateTime(payment.granted_at)
                  ) : payment.status === 'succeeded' ? (
                    // Оплачен, но доступ не открыт — строка, которая
                    // требует действия прямо сейчас.
                    <Badge tone="err">не открыт</Badge>
                  ) : (
                    '—'
                  )}
                </TCell>
                <TCell muted nowrap stack={payment.status === 'succeeded' && !payment.receipt_sent_at && payment.receipt_by === 'manual'}>
                  {payment.status !== 'succeeded' ? (
                    '—'
                  ) : payment.receipt_by === 'provider' ? (
                    `формирует ${payment.provider_title}`
                  ) : payment.receipt_by === 'seller' ? (
                    'в вашей кассе'
                  ) : payment.receipt_sent_at ? (
                    dateTime(payment.receipt_sent_at)
                  ) : (
                    // Ссылку из «Моего налога» вставляют прямо сюда: чек
                    // вручают сразу после продажи, лишний экран между
                    // оплатой и отправкой только мешает.
                    <ReceiptInline paymentId={payment.id} />
                  )}
                </TCell>
              </TRow>
            ))}
          </TBody>
        </Table>
      )}

      <Pager
        page={data.page}
        pages={data.pages}
        onPage={(next) => navigate(`/payments?status=${status}&page=${next}`)}
      />
    </>
  )
}

/** Ссылка на чек и отправка — в строке платежа. */
function ReceiptInline({ paymentId }: { paymentId: number }) {
  const [url, setUrl] = useState('')
  const ready = url.trim().startsWith('https://')

  const send = useAction(() => api.post(`/payments/${paymentId}/receipt`, { url: url.trim() }), {
    invalidate: [['payments'], ['overview']],
    onDone: () => setUrl(''),
  })

  return (
    <div className="flex min-w-[130px] flex-col gap-1.5 min-[1500px]:min-w-[260px] min-[1500px]:flex-row min-[1500px]:items-center max-md:min-w-0">
      {/* label: нажатие рядом с полем ставит курсор, а не открывает карточку */}
      <label className="min-w-0 flex-1">
        <FieldBox className="py-1.5">
          <Input value={url} onChange={setUrl} placeholder="ссылка на чек" />
        </FieldBox>
      </label>
      <Button variant="primary" disabled={!ready || send.busy} onClick={() => send.run()}>
        Отправить
      </Button>
    </div>
  )
}
