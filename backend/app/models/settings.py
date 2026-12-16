"""工作台级设置。

## 为什么单独建一张表，而不是塞回 `.env`

对外地址（`WORKBENCH_PUBLIC_URL`）原先只存在于环境变量里，带来一个实测问题：
部署时填的占位域名错了就**恒错**，而改它必须改 `.env` 并重启容器 ——
一个纯展示性配置却要停服改环境，且改错了没有任何界面能纠正。

因此把「工作台上的公共设置」提升为**可被界面维护的数据**：
`.env` 只作为**首启种子**，此后以库内值为准（见 `services/settings.py`）。

## 单行表的约定

与 `monitor.Region` 一致：应用层约束 `id=1` 且**不自动增长**，
不允许多行。刻意不加数据库级 CHECK —— SQLite 加约束要走 batch 重建表，
收益（挡住一个只有本应用会写的表）远小于复杂度。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.mixins import TimestampMixin


class AppSettings(Base, TimestampMixin):
    """工作台级设置（单行，`id=1`）。

    字段：

    - `public_url`（工作台对外地址）留空表示**不覆盖**，由请求上下文自动推断
      （见 `services/settings.effective_public_url`）。
    - `onboarding_seen_at`（**新手引导已看过**的标记）为 NULL 表示**从没看过**，
      引导仍应展示；非空表示使用者已在某个时刻确认过，不必再自动弹出。
      这是**部署级**标记（整张表就一行），不区分用户 —— 工作台是单部署、小团队场景，
      每个使用者各自记一份引导状态属于过度设计。
    """

    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False, default=1)
    public_url: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
        comment="工作台对外地址覆盖值（http(s):// 开头，无尾斜杠）；NULL = 不覆盖，自动推断",
    )
    onboarding_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="新手引导「已看过」的时间；NULL = 从未看过（引导应自动展示）",
    )

    def __repr__(self) -> str:
        return (
            f"<AppSettings public_url={self.public_url!r} "
            f"onboarding_seen_at={self.onboarding_seen_at!r}>"
        )
