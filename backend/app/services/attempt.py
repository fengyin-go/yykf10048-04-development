"""尝试台账领域服务：登记即走失败上报口径，同一失败轮次只记一次尝试。"""
from __future__ import annotations

from app.services import permitflow
from app.services.base import BaseModuleService


class AttemptService(BaseModuleService):
    MODULE = "attempt"
    ENTITY = "尝试记录"
    OPERATION_TERM = "台账确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["台账编号", "死信编号", "失败轮次", "尝试序号", "完成时间", "处理结果", "来源", "附注"]
    REQUIRED_FIELDS = ["死信编号", "失败轮次", "完成时间"]
    STATUS_ORDER = ["已登记", "已确认", "已撤回"]
    ACTION_RULES = {"台账确认": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values):
        dl_no = str(values.get("死信编号") or "").strip()
        round_no = str(values.get("失败轮次") or "").strip()
        done_at = str(values.get("完成时间") or "").strip()
        missing = [field for field, value in
                   (("死信编号", dl_no), ("失败轮次", round_no), ("完成时间", done_at))
                   if not value]
        if missing:
            return None, missing
        ok, message, entry = permitflow.report_failure(
            dl_no, round_no, done_at,
            result=str(values.get("处理结果") or "失败"),
            policy_name=values.get("策略名称") or None,
            source="人工登记",
        )
        return (entry, []) if ok else (None, [message])
