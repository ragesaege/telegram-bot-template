"""У каждого значения каждого перечисления есть подпись для панели.

Пропущенная подпись однажды уронила сводку целиком: в журнале задач
появился новый вид задачи, а словаря подписей для него не было.
"""

import enum

import pytest

from app import enums

LABELLED = [
    obj
    for obj in vars(enums).values()
    if isinstance(obj, type) and issubclass(obj, enum.Enum) and "label" in vars(obj)
]


@pytest.mark.parametrize("kind", LABELLED, ids=lambda k: k.__name__)
def test_every_member_has_own_label(kind):
    for member in kind:
        label = member.label
        assert label and label != member.value, f"{kind.__name__}.{member.name} без подписи"
