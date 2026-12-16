"""工作台侧的「保守兜底匹配」—— 对采集侧没匹配到项目的事件做确定性兜底。

## 为什么需要这个模块（以及它为什么是**例外**）

ADR-008 / D79 把「匹配」划归采集侧：工作台只定义契约、提供项目池基准
（`services/ingest.py` 的 `build_project_reference`），不替采集侧算 `project_id`。
这条分工在正常情况下是对的 —— 采集侧更了解原文语境。

但实测里会出现一类**静默漏配**：采集侧没给 `project_id`（漏算、保守、或根本没做匹配），
事件于是永久落在「未归类」，看板上被归到错误的分组却**没有任何报错**。
负责人已确认：在工作台侧加**一层刻意保守的兜底**，只补空、绝不覆盖。

本模块就是那一层。它与采集侧的匹配**共用同一套信号口径**（别名 ×3、地理锚点 ×2、
主体锚点 ×1、标题里出现别名 ×1，见 `build_project_reference` 的 usage 文案），
但是一个**确定性纯函数** —— 不引入 LLM、不联网、不查库（项目池由调用方预加载传入）。

## 为什么「从严」（这是本模块最重要的取舍）

> **误关联比不关联更糟。**

- 不关联 = 事件标「未归类」，界面显式可见，人工一眼能补；
- 误关联 = 事件被塞进一个**错误项目的分组**，看板数字和它下方的事件列表对不上，
  而且**很难被发现** —— 因为看起来"匹配上了、一切正常"。

因此判据不是"谁分高谁赢"，而是「**高分 + 领先**」：

1. `score >= MIN_SCORE`（默认 10）—— 必须有足够多的独立信号；
2. `top - second >= MIN_MARGIN`（默认 3）—— 与第二名拉开差距，避免模棱两可。

两条**同时**满足才写入；否则宁可不匹配。权重口径本身也偏保守：单一别名（3 分）
或单一地理锚点（2 分）都到不了 10 分门槛，至少需要两三类信号叠加。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable, NamedTuple

logger = logging.getLogger(__name__)

# ============================================================
# 信号权重 —— 复用采集契约的既有口径，不另立一套
# ============================================================
#
# 与 `services/ingest_contract.py` 里给采集侧的匹配指引保持**同一套数字**：
# 「别名命中 ×3 分，地理锚点命中 ×2 分，主体锚点命中 ×1 分，标题里出现别名 ×1 分」。
# 复用而非重定义的理由：工作台兜底与采集侧匹配必须"看到同一份事实、给出同一类判断"，
# 否则同一条事件两侧结论不一致，排查时无从对账。
ALIAS_WEIGHT = 3
GEOGRAPHY_WEIGHT = 2
ENTITY_WEIGHT = 1
TITLE_ALIAS_BONUS = 1

#: 兜底匹配的最低总分。10 = 至少两三独立信号叠加：
#: 例如「别名×2 + 地理×2」（6+4）或「别名×3 + 标题」（9+1）。
#: 单一别名（3）或单一地理锚点（2）远达不到 —— **刻意的**：单信号命中太容易靠巧合，
#: 而错误的项目关联比「未归类」更难被发现。
DEFAULT_MIN_SCORE = 10

#: 第一名与第二名的最小分差。差距不足 3 分说明有两个项目"差不多像"，
#: 此时正确做法是**不猜**（留「未归类」），而不是赌一个。
DEFAULT_MIN_MARGIN = 3

#: 兜底命中的溯源信息在 `monitor_events.raw_data` 里的保留键。
#:
#: 前缀 `_` 与 `ingest.DOWNGRADE_KEY`（`_downgraded`）同属**工作台写入**的命名空间，
#: 采集层的 raw_data 不会用这个前缀。有此键 = 这条事件的 project_id 是**工作台兜底**补的，
#: 无此键 = 要么是采集侧自己填的，要么压根没匹配上。事后可查、可统计、可回滚。
AUTO_MATCH_RAW_KEY = "_workbench_auto_match"


class ProjectAnchor(NamedTuple):
    """预加载后的单个项目锚点（纯数据，不持有 ORM 会话）。

    做成不可变 NamedTuple 是为了强调：这是**一批事件共用的只读基准**，
    在遍历事件时绝不该被修改（否则第 2 条事件的判断会被第 1 条污染）。
    """

    project_id: str
    aliases: tuple[str, ...]
    geography_anchors: tuple[str, ...]
    entity_anchors: tuple[str, ...]


class MatchOutcome(NamedTuple):
    """匹配结果三元组：命中项目 / 分数 / 信号类别说明。

    - `project_id is None` 表示**未命中**（可能分不够，也可能被第二名逼近）；
    - `score` 即使在未命中时也返回**第一名**的分数，便于日志与回填脚本展示"差多少"；
    - `matched_by` 是命中信号的类别串（如 `alias+geography+title_alias`），
      用于溯源"凭什么判给它"，未命中时为 None。
    """

    project_id: str | None
    score: int
    matched_by: str | None


# ============================================================
# 预加载（每批一次，别每条事件查库）
# ============================================================


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """同时支持 ORM 对象与 dict（项目池在两条路径上的形态不同）。"""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _str_list(value: Any) -> tuple[str, ...]:
    """把 JSON 列（可能是 None / 字符串 / 混合列表）归一为**去重且保序**的字符串元组。

    去重是必须的：同一别名在数据里重复出现时，不能重复计分 ——
    契约里那句「同一个别名反复出现不等于可信」正是这个意思。
    非字符串条目（脏数据）直接丢弃，不让它把匹配器带崩。
    """
    if not value:
        return ()
    if isinstance(value, str):
        value = [value]

    seen: list[str] = []
    for item in value:
        if isinstance(item, str):
            text = item.strip()
            if text and text not in seen:
                seen.append(text)
    return tuple(seen)


def build_anchor_index(projects: Iterable[Any]) -> list[ProjectAnchor]:
    """把项目池预加载成匹配索引（**每个批次只调用一次**）。

    - 接受 ORM `Project` 或 dict（`GET /api/ingest/projects` 的形态）；
    - `is_active` 为 False 的项目**直接排除** —— 与 `build_project_reference` 同口径
      （`WHERE is_active IS TRUE`）：停用项目是"不再关注"，不该继续被兜底命中；
    - 缺 `is_active` 键（如 dict 形态）视为启用。

    性能：锚点解析（JSON → 元组、去重）是纯计算，调用方在事件循环外做一次即可，
    绝不能放进逐条事件的循环里查库。
    """
    index: list[ProjectAnchor] = []
    for project in projects:
        if not _field(project, "is_active", True):
            continue
        project_id = _field(project, "id")
        if not project_id:
            continue
        index.append(
            ProjectAnchor(
                project_id=str(project_id),
                aliases=_str_list(_field(project, "aliases")),
                geography_anchors=_str_list(_field(project, "geography_anchors")),
                entity_anchors=_str_list(_field(project, "entity_anchors")),
            )
        )
    return index


# ============================================================
# 打分（确定性纯函数）
# ============================================================


def normalize_text(value: str | None) -> str:
    """归一化匹配文本：**去掉全部空白 + 转小写**。

    与 `ingest.compute_content_hash` 的归一化方向一致（都去空白），
    但这里额外转小写 —— 匹配是"这里像不像"，大小写不改变语义；
    而指纹是"是不是同一条"，转小写会误合并「一期/二期」，所以那边故意不做。
    """
    if not value:
        return ""
    return re.sub(r"\s+", "", value).lower()


def _hit_anchors(anchors: tuple[str, ...], text: str) -> list[str]:
    """返回在 `text` 里出现的锚点原文（子串匹配，确定性）。"""
    return [anchor for anchor in anchors if (key := normalize_text(anchor)) and key in text]


def _score_project(project: ProjectAnchor, body: str, head: str) -> tuple[int, str]:
    """给单个项目打分，返回 `(分数, 信号类别串)`。"""
    alias_hits = _hit_anchors(project.aliases, body)
    geography_hits = _hit_anchors(project.geography_anchors, body)
    entity_hits = _hit_anchors(project.entity_anchors, body)
    title_hit = bool(_hit_anchors(project.aliases, head))

    score = (
        ALIAS_WEIGHT * len(alias_hits)
        + GEOGRAPHY_WEIGHT * len(geography_hits)
        + ENTITY_WEIGHT * len(entity_hits)
        + (TITLE_ALIAS_BONUS if title_hit else 0)
    )

    categories: list[str] = []
    if alias_hits:
        categories.append("alias")
    if geography_hits:
        categories.append("geography")
    if entity_hits:
        categories.append("entity")
    if title_hit:
        categories.append("title_alias")
    return score, "+".join(categories)


def match_event(
    *,
    title: str,
    anchors: Iterable[ProjectAnchor],
    summary: str | None = None,
    extra_text: str | None = None,
    min_score: int = DEFAULT_MIN_SCORE,
    min_margin: int = DEFAULT_MIN_MARGIN,
) -> MatchOutcome:
    """对一条事件跑确定性兜底匹配，返回 `(project_id | None, score, matched_by)`。

    输入是事件文本（`title` / `summary` / 可选 `extra_text`）与**预加载**的项目锚点。
    全程纯计算、不查库、不联网、不用 LLM —— 同一条输入永远得到同一个结果。

    判据（**两条都要满足**，缺一即不匹配）：

    1. 第一名分数 `>= min_score`；
    2. 第一名与第二名分差 `>= min_margin`（只有一个候选时第二名按 0 计）。

    平局时按 `project_id` 排序只是为了让"谁是第一"确定、可复现；
    真正的裁决者是领先量：平局必然因分差不足而**不匹配**。
    """
    body = normalize_text(" ".join(part for part in (title, summary, extra_text) if part))
    head = normalize_text(title)

    scored: list[tuple[int, str, str]] = []
    for project in anchors:
        score, matched_by = _score_project(project, body, head)
        if score > 0:
            scored.append((score, project.project_id, matched_by))

    if not scored or not body:
        return MatchOutcome(None, 0, None)

    # 分数降序；同分按 project_id 升序 —— 仅用于结果可复现，不改变判据。
    scored.sort(key=lambda item: (-item[0], item[1]))
    top_score, top_id, top_by = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0

    if top_score < min_score:
        return MatchOutcome(None, top_score, None)

    if top_score - second_score < min_margin:
        # 模棱两可 → 不猜。这条日志是刻意留的：它让"本来可能误关联"的次数可见。
        logger.info(
            "兜底匹配放弃：领先不足（top=%s %s，second=%s，需差≥%s）",
            top_score,
            top_id,
            second_score,
            min_margin,
        )
        return MatchOutcome(None, top_score, None)

    return MatchOutcome(top_id, top_score, top_by)


def merge_auto_match_note(
    raw_data: dict | None,
    *,
    project_id: str,
    score: int,
    matched_by: str | None,
) -> dict:
    """把兜底命中写进 `raw_data` 的保留键，供事后溯源。

    与 `ingest.merge_downgrade_notes` 不同，这里**不做 setdefault**：
    `_workbench_auto_match` 是工作台专属命名空间，不存在"采集层先给了一个"的情况，
    覆盖只会发生在同一事件被重复兜底（不该发生）时。保留采集层的其它键。
    """
    merged = dict(raw_data or {})
    merged[AUTO_MATCH_RAW_KEY] = {
        "project_id": project_id,
        "score": score,
        "matched_by": matched_by,
    }
    return merged
