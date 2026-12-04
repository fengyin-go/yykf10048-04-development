"""重试策略领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

策略承载重投许可的两项判定规则（最大次数、退避间隔），每次调整产生新版本；
许可发放时快照当时版本，迟到回执按许可上的版本核账。
"""
from __future__ import annotations

from datetime import datetime

from app.services import permitflow
from app.services.base import BaseModuleService


class RetryService(BaseModuleService):
    MODULE = "retry"
    ENTITY = "重试策略"
    OPERATION_TERM = "策略确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["策略名称", "最大次数", "退避间隔", "死信去向", "负责人", "附注"]
    REQUIRED_FIELDS = ["策略名称", "最大次数", "退避间隔"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"策略确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_create(self, entry):
        entry["策略版本"] = 1
        entry["版本历史"] = [{
            "版本": 1,
            "最大次数": str(entry.get("最大次数", "")),
            "退避间隔": str(entry.get("退避间隔", "")),
            "生效时间": "",
        }]

    def adjust(self, policy_name: str, max_attempts=None, backoff=None,
               now: datetime | None = None):
        """调整上限/退避：版本+1，未实际启动的许可作废，可按新规则重办。"""
        return permitflow.adjust_policy(policy_name, max_attempts=max_attempts,
                                        backoff=backoff, now=now)
