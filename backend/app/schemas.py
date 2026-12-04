"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None


class FailureReportPayload(BaseModel):
    """上报失败轮次：同一失败轮次重复提交只算一次尝试。"""

    死信编号: str
    失败轮次: str
    完成时间: str
    处理结果: str = "失败"
    策略名称: str | None = None


class PermitIssuePayload(BaseModel):
    """发放重投许可：按最大次数与退避截止判定。"""

    死信编号: str
    业务时间: str | None = None


class DispatchPayload(BaseModel):
    """死信重投发出：须持有有效重投许可。"""

    死信编号: str
    业务时间: str | None = None


class ExtensionPayload(BaseModel):
    """人工延期：顺延退避截止，不占用尝试编号。"""

    死信编号: str
    延期至: str
    业务时间: str | None = None


class ReceiptPayload(BaseModel):
    """执行器回执：启动回执补登实际启动时间，结果回执回写尝试台账。"""

    许可编号: str
    回执类型: str
    实际启动时间: str | None = None
    处理结果: str | None = None
    业务时间: str | None = None


class PolicyAdjustPayload(BaseModel):
    """调整策略：上限/退避任一项变化即产生新版本。"""

    策略名称: str
    最大次数: str | None = None
    退避间隔: str | None = None
    业务时间: str | None = None
