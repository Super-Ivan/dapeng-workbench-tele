"""提醒批次的请求/响应模型。

批次结果刻意做得很"啰嗦"：数量、渠道明细、跳过原因都要报出来。
提醒是**定时静默执行**的东西 —— 如果只返回一个 `ok`，出问题时没人知道，
而"提醒没发出去"恰恰是最难被用户察觉的故障（他会以为今天真的没事）。
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, Field


class ChannelOutcome(BaseModel):
    """单个渠道在本批次的表现。"""

    channel: str
    sent: int = 0
    failed: int = 0
    skipped: int = 0
    detail: str = ""


class ReminderBatchResult(BaseModel):
    """一次提醒批次的执行结果（m2b §4.2 末尾的"批次汇总"）。"""

    run_date: date
    scan_window_note: str = Field(
        default="扫描状态为 pending / in_progress 的跟进事项，覆盖「明天到期 / 今天到期 / 已超期」三档"
    )

    candidates: int = Field(default=0, description="本批次计算出的待提醒事项数（写入记录层之前）")
    already_logged: int = Field(default=0, description="因幂等约束被跳过的条数（同事项同级别同日期已有记录）")
    recorded: int = Field(default=0, description="实际写入 reminder_log 的条数")
    owners: int = Field(default=0, description="聚合后的推送对象人数（每人每天至多 1 条）")

    channels: list[ChannelOutcome] = Field(default_factory=list)
    message_preview: list[str] = Field(
        default_factory=list, description="每条聚合消息的纯文本正文，便于直接核对提醒内容"
    )


class ReminderLevelCount(BaseModel):
    level: str
    count: int
