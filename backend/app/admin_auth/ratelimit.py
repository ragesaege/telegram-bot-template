"""Ограничение частоты: скользящее окно в памяти процесса.

Панель обслуживает один процесс, поэтому общего хранилища не нужно.
Если процессов станет несколько — каждому своё окно, и предел фактически
умножится на их число; тогда переносить в Redis.
"""

from __future__ import annotations

import time
from collections import deque

_hits: dict[str, deque[float]] = {}


def allow(key: str, *, limit: int, window_seconds: int) -> bool:
    """Записать попытку. False — предел исчерпан, попытку не засчитываем."""
    now = time.monotonic()
    queue = _hits.setdefault(key, deque())
    while queue and queue[0] <= now - window_seconds:
        queue.popleft()
    if len(queue) >= limit:
        return False
    queue.append(now)

    # Словарь не должен расти бесконечно от сканеров с тысячи адресов
    if len(_hits) > 10_000:
        for stale in [k for k, q in _hits.items() if not q or q[-1] <= now - window_seconds]:
            _hits.pop(stale, None)
    return True
