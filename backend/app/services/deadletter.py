"""死信队列领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

死信凭重试许可重投：上报失败写尝试台账，重投必须持有有效许可，
人工延期走独立序号、不占用尝试编号。
"""
from __future__ import annotations

from datetime import datetime

from app.services import permitflow
from app.services.base import BaseModuleService


class DeadletterService(BaseModuleService):
    MODULE = "deadletter"
    ENTITY = "死信"
    OPERATION_TERM = "死信确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["死信编号", "原始队列", "失败原因", "重投次数", "策略名称",
                   "重投状态", "退避截止", "负责人", "附注"]
    REQUIRED_FIELDS = ["死信编号", "原始队列", "失败原因"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"死信确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_create(self, entry):
        entry.setdefault("重投状态", "待办理")
        if not entry.get("重投状态"):
            entry["重投状态"] = "待办理"

    def report_failure(self, dl_no: str, round_no: str, done_at: str,
                       result: str = "失败", policy_name: str | None = None):
        """上报失败轮次：写尝试台账，同一轮次重复上报只算一次。"""
        return permitflow.report_failure(dl_no, round_no, done_at,
                                         result=result, policy_name=policy_name)

    def dispatch(self, dl_no: str, now: datetime | None = None):
        """重投发出：必须持有有效重投许可。"""
        return permitflow.dispatch(dl_no, now)

    def extend(self, dl_no: str, till: str, now: datetime | None = None):
        """人工延期：顺延退避截止，不占用尝试编号。"""
        return permitflow.extend(dl_no, till, now)
