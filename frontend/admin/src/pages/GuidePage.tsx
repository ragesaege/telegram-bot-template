/** Инструкция целиком, одной страницей.
 *
 * Содержимое то же, что в боковой справке: один источник на два входа.
 * Панелька — быстро найти во время работы, страница — прочитать целиком
 * или показать другому человеку.
 *
 * Оглавление слева, а не якорями внутри текста: разделов двенадцать, и
 * листать до нужного дольше, чем нажать.
 */

import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'

import { TOPICS, anchorFor } from '@/shared/guide/topics'
import { cn } from '@/shared/lib/cn'
import { Card } from '@/shared/ui/primitives'
import { GuideBody } from '@/widgets/GuideDrawer'
import { PageHeader } from '@/widgets/Layout'

export function GuidePage() {
  const [active, setActive] = useState(anchorFor(TOPICS[0]))

  // Подсветка в оглавлении идёт за прокруткой: иначе на длинной странице
  // непонятно, какой раздел сейчас перед глазами.
  useEffect(() => {
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries.filter((e) => e.isIntersecting)
        if (visible.length > 0) setActive(visible[0].target.id)
      },
      { rootMargin: '-80px 0px -70% 0px' },
    )

    for (const topic of TOPICS) {
      const node = document.getElementById(anchorFor(topic))
      if (node) observer.observe(node)
    }
    return () => observer.disconnect()
  }, [])

  return (
    <>
      <PageHeader
        title="Инструкция"
        subtitle="Как устроена панель и что делать, когда что-то пошло не так"
      />

      <div className="grid grid-cols-[220px_1fr] gap-6 max-[900px]:grid-cols-1">
        {/* Оглавление прилипает к верху: на длинной странице переход в
            другой раздел не должен требовать прокрутки обратно. */}
        <nav className="sticky top-[72px] self-start max-[900px]:static">
          <Card padded={false} className="p-2">
            {TOPICS.map((topic) => (
              <a
                key={anchorFor(topic)}
                href={`#${anchorFor(topic)}`}
                className={cn(
                  'rounded-control block px-3 py-2 text-sm',
                  active === anchorFor(topic)
                    ? 'bg-nav-hover text-ink font-medium'
                    : 'text-text-2 hover:bg-surface-2',
                )}
              >
                {topic.title}
              </a>
            ))}
          </Card>
        </nav>

        <div className="flex min-w-0 flex-col gap-6">
          {TOPICS.map((topic) => (
            <section key={anchorFor(topic)} id={anchorFor(topic)} className="scroll-mt-8">
              <Card className="gap-4">
                <div>
                  <div className="flex flex-wrap items-baseline gap-2">
                    <h2 className="t-section">{topic.title}</h2>
                    {/* Общие статьи не про экран, и вести им некуда. */}
                    {topic.path ? (
                      <Link to={topic.path} className="text-accent text-sm">
                        открыть раздел
                      </Link>
                    ) : null}
                  </div>
                  <div className="t-caption">{topic.summary}</div>
                </div>

                <GuideBody topic={topic} />
              </Card>
            </section>
          ))}
        </div>
      </div>
    </>
  )
}
