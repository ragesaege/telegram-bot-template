"""Публичные страницы оферты и политики.

БЕЗ ВХОДА В ПАНЕЛЬ, и это не упущение. Ссылку на эти страницы человек
получает в боте перед тем, как дать согласие, а на оферту смотрит ещё
и ЮKassa при проверке магазина. Документ, который нельзя прочитать без
пароля, юридически бесполезен.

Наружу отдаётся только опубликованный документ. Черновик отвечает
404: человек не должен прочитать недописанное и согласиться с ним.

--------------------------------------------------------------------------
ПОЧЕМУ СТРАНИЦА СОБИРАЕТСЯ ЗДЕСЬ, А НЕ В ПАНЕЛИ

Это единственная страница проекта, которую читает покупатель, а не
оператор. Она обязана открываться без единого запроса к API, без входа
и без JavaScript — в том числе у того, кто пришёл по ссылке из чата
в браузере Telegram. Панель на React для этого не подходит вовсе:
пустой экран до загрузки скриптов на юридическом документе недопустим.

Каркас поэтому свой и целиком в этом файле — вместе со стилями.
Оформление намеренно скучное: белый лист, чёрный текст, одна синяя
кнопка. Юридический документ читают, чтобы найти в нём условие,
а не чтобы любоваться.

--------------------------------------------------------------------------
РАЗМЕТКА ТЕКСТА

Владелец правит документ в обычном текстовом поле, а не в редакторе
с кнопками. Поэтому разметка минимальная и предсказуемая:

    # Заголовок          — крупный заголовок
    ## Подзаголовок      — заголовок раздела
    пустая строка        — новый абзац
    — пункт              — перечисление

Всё остальное — текст. Он экранируется целиком: документ правит человек,
и однажды вставленный из Word кусок с угловыми скобками не должен
превращаться в разметку страницы, а тем более в чужой скрипт.
"""

from __future__ import annotations

import html
import re

HEADING_RE = re.compile(r"^(#{1,2})\s+(.+)$")

# Пункт договора: «8.», «8.2.», «10.1.» в начале абзаца.
#
# Номер вынимается из текста и ставится на поле отдельно. Иначе абзацы
# начинаются вразнобой — у одних отступ на длину «8.», у других на длину
# «10.2.» — и колонка текста выглядит рваной. Для документа на двадцать
# страниц это разница между «читается» и «глаз соскальзывает».
CLAUSE_RE = re.compile(r"^(\d+(?:\.\d+)*\.)\s+(.+)$", re.S)

# Перечисление внутри пункта. В договорах его набирают тире с новой строки.
BULLET_RE = re.compile(r"^[—–-]\s+(.+)$")


def to_html(body: str) -> str:
    """Текст документа в размеченные абзацы.

    Экранирование идёт ПЕРВЫМ и по всему тексту сразу, до разбора
    заголовков: иначе кусок, вставленный из Word, мог бы принести
    с собой разметку страницы.
    """
    blocks: list[str] = []
    for raw in re.split(r"\n\s*\n", body.replace("\r\n", "\n")):
        block = raw.strip()
        if not block:
            continue

        heading = HEADING_RE.match(block)
        if heading and "\n" not in block:
            level = len(heading.group(1))
            blocks.append(
                f"<h{level + 1}>{html.escape(heading.group(2))}</h{level + 1}>"
            )
            continue

        lines = [line.strip() for line in block.split("\n") if line.strip()]

        # Перечисление целиком — настоящий список, а не абзац с переносами.
        # Списком браузер сам расставит отступы, и пункты перестанут
        # слипаться в сплошное полотно.
        bullets = [BULLET_RE.match(line) for line in lines]
        if lines and all(bullets):
            items = "".join(
                f"<li>{html.escape(match.group(1))}</li>" for match in bullets
            )
            blocks.append(f"<ul>{items}</ul>")
            continue

        text = "<br>".join(html.escape(line) for line in lines)

        # Номер пункта уезжает на поле, текст начинается по общей линии
        clause = CLAUSE_RE.match(text)
        if clause:
            blocks.append(
                f'<p class="clause"><span class="num">{clause.group(1)}</span>'
                f"{clause.group(2)}</p>"
            )
            continue

        blocks.append(f"<p>{text}</p>")

    return "\n".join(blocks)


_STYLE = """
:root {
  --ink: #16191d;
  --ink-fade: #6b7280;
  --line: #e5e7eb;
  --accent: #2f6fe4;
  --accent-dark: #2558b8;
}

* { box-sizing: border-box; }

body {
  margin: 0;
  background: #ffffff;
  color: var(--ink);
  font: 400 17px/1.65 -apple-system, BlinkMacSystemFont, "Segoe UI",
        Roboto, "Helvetica Neue", Arial, sans-serif;
  -webkit-text-size-adjust: 100%;
}

/* Всё резиновое: на телефоне поля узкие, на десктопе колонка
   не расползается шире комфортной длины строки. Снизу большой
   запас — там висит кнопка возврата. */
.shell {
  width: 100%;
  max-width: 820px;
  margin: 0 auto;
  padding: clamp(24px, 5vw, 56px) clamp(18px, 5vw, 32px) 110px;
}

h1 {
  font-size: clamp(24px, 5vw, 34px);
  line-height: 1.25;
  margin: 0 0 24px;
  padding-bottom: 20px;
  border-bottom: 1px solid var(--line);
  font-weight: 680;
}

h2 { font-size: clamp(19px, 3.4vw, 23px); margin: 34px 0 12px; font-weight: 660; }
h3 { font-size: clamp(17px, 3vw, 19px); margin: 26px 0 10px; font-weight: 620; }

p { margin: 0 0 14px; }

/* Номер пункта уезжает на поле, текст начинается по общей линии.
   Без этого абзацы начинаются вразнобой — у «8.» один отступ,
   у «10.2.» другой, — и колонка выглядит рваной. */
.clause { padding-left: 3.4em; position: relative; }
.clause .num {
  position: absolute;
  left: 0;
  color: var(--ink-fade);
  font-variant-numeric: tabular-nums;
}

ul { margin: 0 0 14px; padding-left: 1.3em; }
li { margin-bottom: 7px; }

a { color: var(--accent); }

/*
  Кнопка прижата к низу экрана, а не к концу текста.

  Документ длинный, и человек закрывает его, не дочитав, — это норма.
  Кнопка в самом низу страницы означала бы «пролистай двадцать
  страниц, чтобы вернуться».

  Подложка с градиентом не ловит нажатия (pointer-events), иначе
  она перекрывала бы текст под собой.
*/
.back {
  position: fixed;
  left: 0; right: 0; bottom: 0;
  padding: 16px 16px calc(16px + env(safe-area-inset-bottom));
  text-align: center;
  background: linear-gradient(to bottom, rgba(255, 255, 255, 0), #fff 45%);
  pointer-events: none;
}
.back a {
  display: inline-block;
  padding: 13px 28px;
  border-radius: 10px;
  background: var(--accent);
  color: #fff;
  font-size: 16px;
  font-weight: 560;
  text-decoration: none;
  box-shadow: 0 8px 22px rgba(47, 111, 228, .22);
  pointer-events: auto;
}
.back a:hover { background: var(--accent-dark); }

@media (max-width: 640px) {
  body { font-size: 16px; line-height: 1.6; }

  /* Висячая нумерация на телефоне съедает шестую часть ширины —
     номер возвращается в строку */
  .clause { padding-left: 0; }
  .clause .num { position: static; margin-right: .4em; }
}

@media print {
  .shell { max-width: none; padding: 0; }
  .back { display: none; }
}
"""


def _page(title: str, body_html: str, bot_link: str) -> str:
    """Собрать страницу.

    Номер редакции на странице не печатается: он живёт в адресе и в
    записи о согласии, а человеку, пришедшему прочитать условия, эта
    цифра ничего не говорит — только добавляет вопрос «а была ли другая».
    """
    safe_title = html.escape(title)
    back = (
        f'<div class="back"><a href="{html.escape(bot_link, quote=True)}">'
        "Вернуться в бот</a></div>"
        if bot_link
        else ""
    )
    return (
        "<!doctype html>\n"
        '<html lang="ru">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="robots" content="noindex">\n'
        f"<title>{safe_title}</title>\n"
        f"<style>{_STYLE}</style>\n"
        "</head>\n"
        "<body>\n"
        f'<main class="shell">\n<h1>{safe_title}</h1>\n{body_html}\n</main>\n'
        f"{back}\n"
        "</body>\n</html>"
    )
