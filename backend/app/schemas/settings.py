"""工作台级设置的请求/响应模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

#: 对外地址的来源：db = 库内覆盖；inferred = 按请求上下文推断。
PublicUrlSource = Literal["db", "inferred"]


class PublicUrlOut(BaseModel):
    """对外地址状态。

    三个字段各有用途，缺一不可：

    - `override`：**库内覆盖值**（未设置时为 null）。界面用它回显输入框，
      并区分"用户设过"与"从未设置"。
    - `effective`：**最终生效地址**。界面把它展示给用户 / 拼进提示词，
      不需要自己再按优先级算一遍。
    - `source`：生效值的来源（`db` = 库内覆盖；`inferred` = 从当前请求推断）。
      界面据此提示"当前是自动推断的地址，若采集器在另一台机器上可能连不上"。
    """

    override: str | None = Field(default=None, description="库内覆盖值；null 表示未覆盖（自动推断）")
    effective: str = Field(description="最终生效的对外地址")
    source: PublicUrlSource = Field(
        description="生效来源：db=库内覆盖；inferred=按当前请求上下文推断"
    )


class PublicUrlUpdate(BaseModel):
    """设置 / 清除对外地址覆盖的请求体。

    `public_url` **必填但可为 null**：不传字段是调用错误（422），
    而不是"顺手清掉覆盖" —— 清除必须是一次显式动作（传 null 或空串）。
    """

    public_url: str | None = Field(
        default=...,
        description="http:// 或 https:// 开头的地址；传 null / 空串表示**清除覆盖**（回到自动推断）",
    )


class OnboardingStateOut(BaseModel):
    """新手引导「已看过」标记的当前状态。

    单字段、且**只有 null / 非 null 两种语义**：
    `null` = 从没看过（引导应自动展示）；非空 = 看过的时刻（界面把它当布尔用，
    时间戳只是顺带留下"什么时候看的"）。
    """

    seen_at: datetime | None = Field(
        default=None,
        description="看过的时刻；null 表示从未看过（新手引导应自动展示）",
    )


class OnboardingUpdateIn(BaseModel):
    """更新新手引导「已看过」标记的请求体。

    `seen` **必填**：不传字段是调用错误（422）。理由与 `PublicUrlUpdate` 一致 ——
    写状态必须是一次显式动作，不能靠"漏传字段"顺带改掉。
    """

    seen: bool = Field(
        default=...,
        description="true = 标记为已看过（写入当前时间）；false = 清除标记（供「重新显示引导」）",
    )
