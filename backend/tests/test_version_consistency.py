"""版本号一致性守卫（D131）。

版本号有两处声明，服务于不同产物，无法共享同一个文件：

- `frontend/package.json` 的 `version` —— 界面显示取它（Brand / 侧栏 / 帮助抽屉 / 设置页）；
- `backend/app/config.py` 的 `app_version` —— `/api/health` 上报取它。

两处各自独立，于是**可以静默不一致**。事实上就发生过：界面显示 v0.19.0 时，
`/api/health` 一直报 0.1.0，差异跨了整整一批版本都没人察觉。

这条测试把两者钉在一起：单独升降任一边都会红灯。与 D83「用测试把『忘了写文档』
从静默疏漏变成红灯」是同一个手法 —— 能自动发现的事，不要靠人记得。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import settings

# backend/tests/xxx.py -> parents[0]=tests, [1]=backend, [2]=仓库根
FRONTEND_PACKAGE_JSON = Path(__file__).resolve().parents[2] / "frontend" / "package.json"


def test_app_version_matches_frontend_package_version() -> None:
    if not FRONTEND_PACKAGE_JSON.exists():
        pytest.skip(f"未找到 {FRONTEND_PACKAGE_JSON}（仅在只带了 backend/ 的环境下会这样）")

    frontend_version = json.loads(FRONTEND_PACKAGE_JSON.read_text(encoding="utf-8"))["version"]

    assert settings.app_version == frontend_version, (
        f"版本号不一致：backend/app/config.py 的 app_version={settings.app_version!r}，"
        f"frontend/package.json 的 version={frontend_version!r}。"
        "发版时两处都要改 —— 界面显示取前端那个，/api/health 上报取后端那个。"
    )
