"""重试许可领域服务：许可只能经发放规则产生，执行回执在此核销。"""
from __future__ import annotations

from datetime import datetime

from app.services import permitflow
from app.services.base import BaseModuleService


class PermitService(BaseModuleService):
    MODULE = "permit"
    ENTITY = "重试许可"
    OPERATION_TERM = "许可核销"
    ACTION_HOLD = None
    LIST_FIELDS = ["许可编号", "死信编号", "许可类型", "尝试序号", "策略版本", "上限快照",
                   "退避截止", "发放时间", "启动时间", "处理结果", "核账结论", "附注"]
    REQUIRED_FIELDS = ["死信编号"]
    STATUS_ORDER = ["已发放", "已发出", "已启动", "已核销", "已作废"]
    ACTION_RULES = {"作废许可": "已作废"}
    NEGATIVE_ACTIONS = ["作废许可"]

    def create_entry(self, values):
        """登记入口即发放入口：按最大次数与退避截止两项规则判定。"""
        dl_no = str(values.get("死信编号") or "").strip()
        if not dl_no:
            return None, ["死信编号"]
        now = permitflow.parse_time(values.get("业务时间")) or datetime.now()
        ok, message, entry = permitflow.issue_permit(dl_no, now)
        return (entry, []) if ok else (None, [message])

    def issue(self, dl_no: str, now: datetime | None = None):
        return permitflow.issue_permit(dl_no, now)

    def receive_receipt(self, permit_no: str, receipt_type: str,
                        started_at: str | None = None, result: str | None = None,
                        now: datetime | None = None):
        return permitflow.receive_receipt(permit_no, receipt_type,
                                          started_at_text=started_at,
                                          result=result, now=now)
