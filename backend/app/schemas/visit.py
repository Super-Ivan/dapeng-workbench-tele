"""走访记录与跟进事项的请求/响应模型。"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.enums import Priority
from app.services.derivation import today


# ============================================================
# 校验器：日期口径（m2b §2.2 / §6）
# ============================================================


def _reject_future_visit(value: date) -> date:
    """走访日期不可晚于当天（m2b 验收 7）。"""
    if value > today():
        raise ValueError("走访日期不可晚于今天")
    return value


# ============================================================
# 跟进事项
# ============================================================


class FollowUpInlineInput(BaseModel):
    """走访表单里内联录入的跟进事项。

    字段比独立创建少：`customer_id` 由走访带入，`visit_id` 由服务端回填。
    """

    content: str = Field(min_length=5, max_length=500)
    due_date: date
    priority: Priority = Priority.MEDIUM
    status_note: str | None = Field(default=None, max_length=300)

    @field_validator("due_date")
    @classmethod
    def _check_due(cls, value: date) -> date:
        if value < today():
            raise ValueError("截止日期不可早于今天")
        return value


class FollowUpCreate(BaseModel):
    """独立创建跟进事项（不挂在走访下）。"""

    customer_id: int
    owner_manager_id: int | None = None
    content: str = Field(min_length=5, max_length=500)
    due_date: date
    priority: Priority = Priority.MEDIUM
    status_note: str | None = Field(default=None, max_length=300)

    @field_validator("due_date")
    @classmethod
    def _check_due(cls, value: date) -> date:
        if value < today():
            raise ValueError("截止日期不可早于今天")
        return value


class FollowUpUpdate(BaseModel):
    """编辑跟进事项。

    **截止日期只在用户主动改动时校验「不可早于今天」**（m2b §2.2 修正）：
    否则编辑一条已过期事项（比如只改优先级）会被无故拦下。因此这里不做
    schema 级校验，改由服务层拿当前值比对后决定是否校验。
    """

    content: str | None = Field(default=None, min_length=5, max_length=500)
    due_date: date | None = None
    priority: Priority | None = None
    owner_manager_id: int | None = None


class FollowUpStatusUpdate(BaseModel):
    status: str
    status_note: str | None = Field(default=None, max_length=300)


class FollowUpOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    visit_id: int | None = None
    customer_id: int
    customer_name: str | None = None
    owner_manager_id: int | None = None
    owner_manager_name: str | None = None
    content: str
    due_date: date
    priority: str
    status: str
    status_note: str | None = None
    days_remaining: int | None = Field(default=None, description="负数表示已超期天数")
    created_at: datetime | None = None


class BatchCompleteRequest(BaseModel):
    ids: list[int] = Field(min_length=1)


class BatchCompleteResult(BaseModel):
    completed: int
    skipped: int
    detail: str


# ============================================================
# 走访记录
# ============================================================


class VisitBase(BaseModel):
    visit_date: date
    our_participants: list[str] = Field(min_length=1, description="我方参与人员，至少 1 人")
    their_participants: list[str] | None = None
    summary: str = Field(min_length=20, max_length=2000)
    key_conclusions: str | None = Field(default=None, max_length=1000)

    @field_validator("visit_date")
    @classmethod
    def _check_visit_date(cls, value: date) -> date:
        return _reject_future_visit(value)

    @field_validator("our_participants")
    @classmethod
    def _clean_our_participants(cls, value: list[str]) -> list[str]:
        # 前端标签输入容易留下空白项，这里统一清洗；清洗后为空则报错
        cleaned = [item.strip() for item in value if item and item.strip()]
        if not cleaned:
            raise ValueError("我方参与人员至少填写 1 人")
        return cleaned

    @field_validator("their_participants")
    @classmethod
    def _clean_their_participants(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [item.strip() for item in value if item and item.strip()]
        return cleaned or None


class VisitCreate(VisitBase):
    customer_id: int
    owner_manager_id: int | None = Field(
        default=None, description="留空则取客户当前客户经理（写入时快照，m2b §2.4）"
    )
    follow_ups: list[FollowUpInlineInput] = Field(default_factory=list)


class VisitUpdate(BaseModel):
    """编辑走访。字段全可选（PATCH 语义）。"""

    visit_date: date | None = None
    our_participants: list[str] | None = None
    their_participants: list[str] | None = None
    summary: str | None = Field(default=None, min_length=20, max_length=2000)
    key_conclusions: str | None = Field(default=None, max_length=1000)
    owner_manager_id: int | None = None

    @field_validator("visit_date")
    @classmethod
    def _check_visit_date(cls, value: date | None) -> date | None:
        return None if value is None else _reject_future_visit(value)


class VisitListItem(BaseModel):
    id: int
    customer_id: int
    customer_name: str | None = None
    visit_date: date
    our_participants: list[str] = Field(default_factory=list)
    summary: str
    owner_manager_id: int | None = None
    owner_manager_name: str | None = None
    follow_up_count: int = 0
    created_at: datetime | None = None


class VisitDetail(VisitListItem):
    their_participants: list[str] | None = None
    key_conclusions: str | None = None
    follow_ups: list[FollowUpOut] = Field(default_factory=list)


class VisitDeleteRequest(BaseModel):
    delete_follow_ups: bool = Field(
        default=False, description="true 则连同其下跟进事项一并删除，false 保留为独立事项"
    )
