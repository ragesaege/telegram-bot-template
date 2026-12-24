"""Проверка и подстраховка разметки Telegram.

Telegram принимает лишь узкий набор тегов и отказывается доставлять
сообщение, если разметка сломана: незакрытый тег, чужой тег, одинокий
символ «<». Для рассылки на тысячи человек это означает ноль доставленных
писем и непонятную ошибку в отчёте.

Здесь два уровня защиты:

  1. ПРОВЕРКА ПРИ ВВОДЕ. Оператор видит ошибку сразу в панели,
     с номером строки, а не через час на отчёте о рассылке.

  2. ЗАПАСНОЙ ПУТЬ ПРИ ОТПРАВКЕ. Если Telegram всё же отказал, сообщение
     уходит повторно простым текстом без разметки. Лучше письмо без
     жирного шрифта, чем ни одного письма.
"""

from __future__ import annotations

import html
import logging
import re
from html.parser import HTMLParser

log = logging.getLogger(__name__)

# То, что Telegram понимает в режиме HTML
ALLOWED_TAGS = {
    "b", "strong", "i", "em", "u", "ins", "s", "strike", "del",
    "a", "code", "pre", "span", "tg-spoiler", "blockquote", "tg-emoji",
}

# Теги без закрывающей пары в Telegram не встречаются, но браузерная
# привычка писать <br> слишком сильна — предупреждаем отдельно
KNOWN_HTML_BUT_UNSUPPORTED = {"br", "p", "div", "ul", "li", "ol", "h1", "h2", "h3", "font"}

_TAG_RE = re.compile(r"</?([a-zA-Z][\w-]*)[^>]*>")


class _Checker(HTMLParser):
    """Считает открытые теги и запоминает всё подозрительное."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[tuple[str, int]] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        line = self.getpos()[0]
        if tag in KNOWN_HTML_BUT_UNSUPPORTED:
            self.errors.append(
                f"Строка {line}: тег <{tag}> Telegram не поддерживает. "
                "Для нового абзаца просто нажмите Enter."
            )
            return
        if tag not in ALLOWED_TAGS:
            self.errors.append(
                f"Строка {line}: неизвестный тег <{tag}>. "
                "Если это просто текст, замените «<» на &lt;"
            )
            return
        if tag == "a" and not any(name == "href" for name, _ in attrs):
            self.errors.append(f"Строка {line}: у ссылки <a> нет адреса href")
        self.stack.append((tag, line))

    def handle_endtag(self, tag: str) -> None:
        line = self.getpos()[0]
        if tag in KNOWN_HTML_BUT_UNSUPPORTED:
            return
        if tag not in ALLOWED_TAGS:
            self.errors.append(f"Строка {line}: неизвестный закрывающий тег </{tag}>")
            return
        if not self.stack:
            self.errors.append(
                f"Строка {line}: закрывающий </{tag}> без открывающего <{tag}>"
            )
            return
        open_tag, open_line = self.stack.pop()
        if open_tag != tag:
            self.errors.append(
                f"Строка {line}: закрыт </{tag}>, а открыт был <{open_tag}> "
                f"в строке {open_line}. Теги нельзя перекрещивать."
            )

    def handle_startendtag(self, tag: str, attrs) -> None:
        self.errors.append(
            f"Строка {self.getpos()[0]}: тег <{tag}/> Telegram не поддерживает"
        )


def validate(text: str) -> list[str]:
    """Список проблем разметки. Пустой список — текст можно отправлять."""
    if not text or not text.strip():
        return []

    errors: list[str] = []

    # Одинокие «<» и «>» — самая частая причина отказа. HTMLParser
    # их молча проглатывает, поэтому ищем отдельно.
    for line_number, line in enumerate(text.split("\n"), start=1):
        stripped = _TAG_RE.sub("", line)
        stripped = re.sub(r"&[a-zA-Z]+;|&#\d+;", "", stripped)
        if "<" in stripped or ">" in stripped:
            errors.append(
                f"Строка {line_number}: одинокий символ «<» или «>». "
                "Telegram примет их только как &lt; и &gt;"
            )

    checker = _Checker()
    try:
        checker.feed(text)
        checker.close()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Разметку не удалось разобрать: {exc}")
        return errors

    errors.extend(checker.errors)

    for tag, line in checker.stack:
        errors.append(f"Строка {line}: тег <{tag}> не закрыт — нужен </{tag}>")

    # Показываем не больше пяти: длинный список только пугает
    return errors[:5]


class _Stripper(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


# Формулировки Telegram, означающие «разметку принять не могу».
# Держатся здесь, а не в отправке, потому что запасной путь нужен
# в двух местах сразу: в рассылке и в ответах на кнопки.
MARKUP_ERROR_MARKERS = (
    "can't parse entities",
    "unsupported start tag",
    "unmatched end tag",
    "can't find end tag",
    "can't find end of the entity",
    "entity_bounds_invalid",
)


def is_markup_error(exception: BaseException) -> bool:
    """Telegram отверг сообщение именно из-за разметки."""
    text = str(exception).lower()
    return any(marker in text for marker in MARKUP_ERROR_MARKERS)


def to_plain(text: str) -> str:
    """Тот же текст без разметки — для запасной отправки.

    Ссылки разворачиваем в «текст (адрес)»: иначе из сообщения пропадает
    единственный способ куда-то перейти.
    """
    if not text:
        return ""

    def unwrap_link(match: re.Match) -> str:
        href, inner = match.group(1), match.group(2)
        inner = re.sub(r"<[^>]+>", "", inner).strip()
        if not inner or inner == href:
            return href
        return f"{inner} ({href})"

    result = re.sub(
        r'<a\s+href="([^"]+)"[^>]*>(.*?)</a>', unwrap_link, text, flags=re.S | re.I
    )

    stripper = _Stripper()
    try:
        stripper.feed(result)
        stripper.close()
        result = "".join(stripper.parts)
    except Exception:  # noqa: BLE001
        # Разметка настолько сломана, что парсер не справился —
        # срезаем всё, что похоже на теги, грубой силой
        result = re.sub(r"<[^>]*>", "", result)
        result = html.unescape(result)

    # Больше двух пустых строк подряд Telegram схлопывает всё равно
    return re.sub(r"\n{3,}", "\n\n", result).strip()
