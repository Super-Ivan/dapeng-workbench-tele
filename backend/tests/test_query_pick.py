"""`pick` 的契约单测（P2 相位）。

`pick` 是「条件字典 → 条件列表」的唯一出口：它把 `None` 之外的条件**原样**按
插入顺序取出，并可排除某一维度自身（facets 的"去掉自己"）。

这些断言的最终对象是迁移后的 `services.query.pick` —— 与迁移前的
`services.facets.pick` 是**同一份实现**（原样搬运，逻辑零改动）。
"""

from __future__ import annotations

from app.services.query import pick


class _Falsy:
    """假值但**非 None** 的条件替身：用来证明 `pick` 不按真值过滤。"""

    def __init__(self, name: str) -> None:
        self.name = name

    def __bool__(self) -> bool:  # noqa: D105
        return False


def test_none_is_dropped():
    assert pick({"a": None}) == []
    assert pick({"a": None, "b": None}) == []


def test_falsy_but_not_none_is_kept():
    cond = _Falsy("c")
    assert pick({"a": cond}) == [cond]
    # 0 / "" 也是假值但非 None：一并保留
    assert pick({"a": 0, "b": ""}) == [0, ""]


def test_exclude_removes_named_key():
    a, b = _Falsy("a"), _Falsy("b")
    assert pick({"a": a, "b": b}, exclude="a") == [b]


def test_exclude_unknown_key_is_noop():
    a, b = _Falsy("a"), _Falsy("b")
    assert pick({"a": a, "b": b}, exclude="不存在") == [a, b]


def test_returns_dict_insertion_order():
    a, b, c = _Falsy("a"), _Falsy("b"), _Falsy("c")
    assert pick({"c": c, "a": a, "b": b}) == [c, a, b]
