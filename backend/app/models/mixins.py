"""ORM 混入类。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime
from sqlalchemy.orm import Mapped, mapped_column


def now() -> datetime:
    """统一取当前时间。

    时区口径（PROJECT_SPEC §1.4）：全部以部署主机时区为准，主机开 NTP。
    因此这里刻意使用本地时间而非 UTC —— 用户看到的、导出的、比对的都是本地时间，
    单机局域网场景下引入 UTC 只会增加换算错误的机会。
    """
    return datetime.now()


class TimestampMixin:
    """created_at / updated_at 自动维护。"""

    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=now, nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=now, onupdate=now, nullable=False
    )
