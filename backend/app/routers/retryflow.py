"""重试许可流转接口：发放、重投、回执、延期与策略调整的专用入口。

路由层只做参数传递，判定与状态流转全部在 app/services 内完成。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter

from app.schemas import (ActionResult, DispatchPayload, ExtensionPayload,
                         FailureReportPayload, PermitIssuePayload,
                         PolicyAdjustPayload, ReceiptPayload)
from app.services import service_for
from app.services.permitflow import parse_time

router = APIRouter(prefix="/api/flow", tags=["重试许可流转"])


def _business_moment(text: str | None) -> datetime:
    return parse_time(text) if text else datetime.now()


@router.post("/failures", response_model=ActionResult)
def report_failure(payload: FailureReportPayload) -> ActionResult:
    service = service_for("deadletter")
    ok, message, entry = service.report_failure(
        payload.死信编号.strip(), payload.失败轮次.strip(), payload.完成时间.strip(),
        result=payload.处理结果.strip() or "失败",
        policy_name=(payload.策略名称 or "").strip() or None,
    )
    return ActionResult(ok=ok, message=message, entry=entry)


@router.post("/permits", response_model=ActionResult)
def issue_permit(payload: PermitIssuePayload) -> ActionResult:
    service = service_for("permit")
    ok, message, entry = service.issue(payload.死信编号.strip(),
                                       _business_moment(payload.业务时间))
    return ActionResult(ok=ok, message=message, entry=entry)


@router.post("/dispatch", response_model=ActionResult)
def dispatch(payload: DispatchPayload) -> ActionResult:
    service = service_for("deadletter")
    ok, message, entry = service.dispatch(payload.死信编号.strip(),
                                          _business_moment(payload.业务时间))
    return ActionResult(ok=ok, message=message, entry=entry)


@router.post("/extensions", response_model=ActionResult)
def extend(payload: ExtensionPayload) -> ActionResult:
    service = service_for("deadletter")
    ok, message, entry = service.extend(payload.死信编号.strip(), payload.延期至.strip(),
                                        _business_moment(payload.业务时间))
    return ActionResult(ok=ok, message=message, entry=entry)


@router.post("/receipts", response_model=ActionResult)
def receive_receipt(payload: ReceiptPayload) -> ActionResult:
    service = service_for("permit")
    ok, message, entry = service.receive_receipt(
        payload.许可编号.strip(), payload.回执类型.strip(),
        started_at=(payload.实际启动时间 or "").strip() or None,
        result=(payload.处理结果 or "").strip() or None,
        now=_business_moment(payload.业务时间),
    )
    return ActionResult(ok=ok, message=message, entry=entry)


@router.post("/policies/adjust", response_model=ActionResult)
def adjust_policy(payload: PolicyAdjustPayload) -> ActionResult:
    service = service_for("retry")
    ok, message, entry = service.adjust(
        payload.策略名称.strip(),
        max_attempts=(payload.最大次数 or "").strip() or None,
        backoff=(payload.退避间隔 or "").strip() or None,
        now=_business_moment(payload.业务时间),
    )
    return ActionResult(ok=ok, message=message, entry=entry)
