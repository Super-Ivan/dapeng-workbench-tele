"""分页上限的前后端一致性守卫。

`frontend/src/api/monitor.ts` 的 `MONITOR_PAGE_MAX` 是**手抄**自后端
`app/enums.py` 的 `PAGE_SIZE_MAX_HEAVY`（看板「取全」按它一页一页地取）。
两处各自独立，于是**可以静默不一致** —— 后端把上限调小、前端还按旧值取，
「取全」会**静默少取**（界面以为拿全了却缺数据）；而
`test_pagination_contract.py` 只读 **OpenAPI schema**、**看不见前端**，不会变红。

这条测试把两者钉在一起：单独改任一边都会红灯。与 `test_version_consistency.py`
（在后端测试里读 `frontend/package.json`）是同一个手法 —— 能自动发现的事，不要靠人记得。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.enums import PAGE_SIZE_MAX_HEAVY

# backend/tests/xxx.py -> parents[0]=tests, [1]=backend, [2]=仓库根
FRONTEND_MONITOR_TS = (
    Path(__file__).resolve().parents[2] / "frontend" / "src" / "api" / "monitor.ts"
)

#: `export const MONITOR_PAGE_MAX = 100;`
_MONITOR_PAGE_MAX_RE = re.compile(r"MONITOR_PAGE_MAX\s*=\s*(\d+)")


def test_frontend_monitor_page_max_matches_backend_heavy_limit() -> None:
    if not FRONTEND_MONITOR_TS.exists():
        pytest.skip(f"未找到 {FRONTEND_MONITOR_TS}（仅在只带了 backend/ 的环境下会这样）")

    match = _MONITOR_PAGE_MAX_RE.search(FRONTEND_MONITOR_TS.read_text(encoding="utf-8"))
    assert match is not None, f"{FRONTEND_MONITOR_TS} 里找不到 MONITOR_PAGE_MAX"

    frontend_max = int(match.group(1))
    assert frontend_max == PAGE_SIZE_MAX_HEAVY, (
        f"分页上限不一致：frontend/src/api/monitor.ts 的 MONITOR_PAGE_MAX={frontend_max}，"
        f"backend/app/enums.py 的 PAGE_SIZE_MAX_HEAVY={PAGE_SIZE_MAX_HEAVY}。"
        "看板「取全」按前端那个值一页页取 —— 后端调小它不会报错，只会静默少取，两处都要改。"
    )
