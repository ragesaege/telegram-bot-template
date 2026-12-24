/**
 * Предпросмотр сообщения на iPhone 15 в интерфейсе Telegram.
 *
 * Не пиксель в пиксель, но узнаваемо: шапка чата с ботом, фон чата,
 * входящее сообщение с файлом и временем, кнопки под ним и поле ввода.
 * Задача — чтобы было видно, как сообщение выглядит у клиента, до того
 * как оно к нему уйдёт.
 */

import { ChevronLeft, FileText, Mic, Music, Paperclip, Play, Smile } from 'lucide-react'

import { cn } from '@/shared/lib/cn'
import { useMe } from '@/shared/lib/me'

import { previewHtml } from './model'

export interface PhoneButton {
  label: string
  /** url — ссылка, auto — кнопка, которую бот добавит сам */
  kind?: 'url' | 'auto' | 'plain'
}

export interface PhoneMedia {
  kind: string
  url: string
  filename: string
}

export function TelegramPhone({
  text,
  buttons,
  media,
  botName,
}: {
  text: string
  buttons: PhoneButton[]
  media?: PhoneMedia | null
  botName?: string
}) {
  const me = useMe()
  const html = previewHtml(text)
  const round = media?.kind === 'video_note'

  return (
    <div className="mx-auto w-[300px] select-none">
      {/* Корпус iPhone 15: скругления, рамка, «островок» */}
      <div className="rounded-[48px] bg-tg-case p-[10px] shadow-2xl ring-1 ring-black/40">
        <div className="relative flex h-[600px] flex-col overflow-hidden rounded-[39px] bg-tg-screen">
          <div className="absolute top-[10px] left-1/2 z-20 h-[28px] w-[96px] -translate-x-1/2 rounded-full bg-black" />

          {/* Строка состояния и шапка чата */}
          <div className="z-10 bg-white/95 px-4 pt-[14px] pb-2 backdrop-blur">
            <div className="flex justify-between px-3 text-xs font-semibold text-black">
              <span>9:41</span>
              <span className="tracking-tight">●●● ▮</span>
            </div>
            <div className="mt-3 flex items-center gap-2">
              <ChevronLeft size={22} className="shrink-0 text-tg-link" />
              <div className="min-w-0 flex-1 text-center">
                <div className="truncate text-sm font-semibold text-black">
                  {botName ?? me?.project_name}
                </div>
                <div className="text-micro text-tg-muted">бот</div>
              </div>
              <img src="/logo.png" alt="" className="size-8 shrink-0 rounded-full" />
            </div>
          </div>

          {/* Чат */}
          <div
            className="tg-wallpaper flex flex-1 flex-col justify-end gap-1 overflow-hidden px-2.5 py-3"
          >
            {round && media ? <RoundNote media={media} /> : null}

            {html || (media && !round) ? (
              <div className="max-w-[86%] overflow-hidden rounded-[16px] rounded-bl-[4px] bg-white shadow-sm">
                {media && !round ? <MediaPart media={media} /> : null}
                {html ? (
                  <div className="relative px-2.5 pt-1.5 pb-1 text-caption text-black">
                    <span
                      className="break-words whitespace-pre-wrap [&_a]:text-tg-link [&_a]:underline [&_code]:font-mono"
                      dangerouslySetInnerHTML={{ __html: html }}
                    />
                    <span className="float-right mt-1.5 ml-2 text-tiny text-tg-muted">12:00</span>
                  </div>
                ) : null}
              </div>
            ) : (
              <div className="mx-auto rounded-full bg-black/20 px-3 py-1 text-micro text-white">
                Напишите текст сообщения
              </div>
            )}

            {buttons.length > 0 ? (
              <div className="flex max-w-[86%] flex-col gap-1">
                {buttons.map((button, index) => (
                  <div
                    key={`${button.label}-${index}`}
                    className={cn(
                      'truncate rounded-[10px] px-2 py-[7px] text-center text-xs font-medium text-white',
                      button.kind === 'auto' ? 'bg-black/15 italic' : 'bg-black/25',
                    )}
                  >
                    {button.label}
                    {button.kind === 'url' ? ' ↗' : ''}
                  </div>
                ))}
              </div>
            ) : null}
          </div>

          {/* Поле ввода */}
          <div className="flex items-center gap-2 bg-white px-3 pt-2 pb-6">
            <Paperclip size={20} className="shrink-0 text-tg-muted" />
            <div className="flex flex-1 items-center rounded-full border border-tg-line px-3 py-1.5 text-caption text-tg-hint">
              Сообщение
              <Smile size={18} className="ml-auto text-tg-muted" />
            </div>
            <Mic size={20} className="shrink-0 text-tg-muted" />
          </div>
          <div className="absolute bottom-[6px] left-1/2 h-[4px] w-[110px] -translate-x-1/2 rounded-full bg-black" />
        </div>
      </div>
    </div>
  )
}

function MediaPart({ media }: { media: PhoneMedia }) {
  if (media.kind === 'photo') {
    return <img src={media.url} alt="" className="block max-h-[260px] w-full object-cover" />
  }
  if (media.kind === 'video') {
    return (
      <div className="relative">
        <video src={media.url} className="block max-h-[260px] w-full bg-black object-cover" muted />
        <div className="absolute inset-0 flex items-center justify-center">
          <span className="flex size-10 items-center justify-center rounded-full bg-black/50 text-white">
            <Play size={18} className="ml-0.5" />
          </span>
        </div>
      </div>
    )
  }
  const Icon = media.kind === 'audio' ? Music : FileText
  return (
    <div className="flex items-center gap-2.5 px-2.5 pt-2.5">
      <span className="flex size-10 shrink-0 items-center justify-center rounded-full bg-tg-link text-white">
        <Icon size={18} />
      </span>
      <div className="min-w-0">
        <div className="truncate text-caption font-medium text-black">{media.filename}</div>
        <div className="text-micro text-tg-muted">{media.kind === 'audio' ? 'Аудио' : 'Документ'}</div>
      </div>
    </div>
  )
}

function RoundNote({ media }: { media: PhoneMedia }) {
  return (
    <div className="relative size-[170px] overflow-hidden rounded-full border-4 border-white shadow">
      <video src={media.url} className="size-full object-cover" muted />
      <div className="absolute inset-0 flex items-center justify-center">
        <Play size={22} className="text-white drop-shadow" />
      </div>
    </div>
  )
}
