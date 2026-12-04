"""重试许可流转：失败上报、许可发放、死信重投、执行回执、人工延期与策略调整。

规则要点：
- 发放许可只看两项：最近完成的尝试次数 < 策略最大次数，且已退避截止。
- 同一失败轮次重复上报只算一次尝试（按 死信编号+失败轮次 去重）。
- 死信重投必须持有有效重投许可；人工延期走独立序号，不占尝试编号。
- 许可发放时快照策略版本与上限；迟到的启动回执按许可上的版本核账。
- 策略调整后，未实际启动的许可作废，可按新规则重新办理；其他死信互不影响。
"""
from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any

from app.store import store

TIME_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%dT%H:%M", "%Y-%m-%d")
ACTIVE_PERMIT_STATUS = ("已发放", "已发出", "已启动")
BACKOFF_UNITS = {"秒": "seconds", "分": "minutes", "分钟": "minutes",
                 "小时": "hours", "天": "days"}


def parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    for fmt in TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def fmt_time(moment: datetime | None) -> str:
    return moment.strftime("%Y-%m-%d %H:%M") if moment else ""


def parse_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def parse_backoff(value: Any) -> timedelta | None:
    """退避间隔支持「300秒」「5分钟」「2小时」「1天」，裸数字按分钟计。"""
    match = re.fullmatch(r"\s*(\d+)\s*(秒|分钟|分|小时|天)?\s*", str(value or ""))
    if not match:
        return None
    amount = int(match.group(1))
    unit = BACKOFF_UNITS.get(match.group(2) or "分钟")
    return timedelta(**{unit: amount})


def _next_id(rows: list[dict]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _find_deadletter(rows: list[dict], dl_no: str) -> dict | None:
    return next((row for row in rows if str(row.get("死信编号", "")) == dl_no), None)


def _find_policy(rows: list[dict], name: Any) -> dict | None:
    name = str(name or "").strip()
    if not name:
        return None
    return next((row for row in rows
                 if str(row.get("策略名称", "")).strip() == name
                 and row.get("status") != "已撤回"), None)


def _completed_attempts(attempt_rows: list[dict], dl_no: str) -> list[dict]:
    return [row for row in attempt_rows
            if str(row.get("死信编号", "")) == dl_no and row.get("status") != "已撤回"]


def _active_redrive_permit(permit_rows: list[dict], dl_no: str) -> dict | None:
    return next((row for row in permit_rows
                 if str(row.get("死信编号", "")) == dl_no
                 and row.get("许可类型") == "重投"
                 and row.get("status") in ACTIVE_PERMIT_STATUS), None)


def _effective_deadline(dl_row: dict, policy: dict | None,
                        attempt_rows: list[dict]) -> datetime | None:
    """退避截止 = 最近完成时间 + 策略退避间隔，再与人工延期截止取较晚者。"""
    dl_no = str(dl_row.get("死信编号", ""))
    done_times = [parse_time(row.get("完成时间"))
                  for row in _completed_attempts(attempt_rows, dl_no)]
    done_times = [moment for moment in done_times if moment]
    deadline = None
    if done_times and policy is not None:
        backoff = parse_backoff(policy.get("退避间隔"))
        if backoff is not None:
            deadline = max(done_times) + backoff
    extended = parse_time(dl_row.get("人工延期截止"))
    if extended and (deadline is None or extended > deadline):
        deadline = extended
    return deadline


def _refresh_deadletter(dl_row: dict, retry_rows: list[dict],
                        attempt_rows: list[dict]) -> None:
    """把台账口径的尝试次数、最近完成时间与退避截止回写死信条目。"""
    dl_no = str(dl_row.get("死信编号", ""))
    completed = _completed_attempts(attempt_rows, dl_no)
    dl_row["重投次数"] = len(completed)
    done_times = [parse_time(row.get("完成时间")) for row in completed]
    done_times = [moment for moment in done_times if moment]
    dl_row["最近完成时间"] = fmt_time(max(done_times)) if done_times else ""
    policy = _find_policy(retry_rows, dl_row.get("策略名称"))
    deadline = _effective_deadline(dl_row, policy, attempt_rows)
    dl_row["退避截止"] = fmt_time(deadline)


def report_failure(dl_no: str, round_no: str, done_at_text: str,
                   result: str = "失败", policy_name: str | None = None,
                   source: str = "失败上报") -> tuple[bool, str, dict | None]:
    """上报失败轮次：写入尝试台账，同一轮次重复上报不计次数。"""
    done_at = parse_time(done_at_text)
    if done_at is None:
        return False, f"完成时间无法解析：{done_at_text}", None
    with store.edit("attempt", "deadletter"):
        dl_row = _find_deadletter(store.rows("deadletter"), dl_no)
        if dl_row is None:
            return False, f"死信 {dl_no} 不存在", None
        attempts = store.rows("attempt")
        duplicate = next((row for row in attempts
                          if str(row.get("死信编号", "")) == dl_no
                          and str(row.get("失败轮次", "")) == str(round_no)
                          and row.get("status") != "已撤回"), None)
        if duplicate is not None:
            count = len(_completed_attempts(attempts, dl_no))
            return True, f"失败轮次 {round_no} 重复上报，尝试次数仍为 {count}", duplicate
        if policy_name:
            dl_row["策略名称"] = policy_name
        seq = max((parse_int(row.get("尝试序号")) or 0
                   for row in _completed_attempts(attempts, dl_no)), default=0) + 1
        entry_id = _next_id(attempts)
        row = {"id": entry_id, "台账编号": f"ATT-{entry_id:04d}",
               "死信编号": dl_no, "失败轮次": str(round_no), "尝试序号": seq,
               "完成时间": fmt_time(done_at), "处理结果": result, "来源": source,
               "附注": "", "status": "已登记", "pending": True, "abnormal": False}
        attempts.append(row)
        _refresh_deadletter(dl_row, store.rows("retry"), attempts)
        dl_row["重投状态"] = "待办理"
        return True, f"已登记第 {seq} 次尝试（失败轮次 {round_no}）", row


def issue_permit(dl_no: str, now: datetime | None = None) -> tuple[bool, str, dict | None]:
    """发放重投许可：按最大次数与退避截止两项规则判定。"""
    now = now or datetime.now()
    with store.edit("permit", "deadletter"):
        dl_row = _find_deadletter(store.rows("deadletter"), dl_no)
        if dl_row is None:
            return False, f"死信 {dl_no} 不存在", None
        policy = _find_policy(store.rows("retry"), dl_row.get("策略名称"))
        if policy is None:
            return False, f"死信 {dl_no} 未绑定有效重试策略，无法发放许可", None
        permits = store.rows("permit")
        active = _active_redrive_permit(permits, dl_no)
        if active is not None:
            return False, f"已存在进行中的重投许可 {active.get('许可编号')}，不得重复发放", None
        max_attempts = parse_int(policy.get("最大次数"))
        if max_attempts is None:
            return False, f"策略「{policy.get('策略名称')}」的最大次数无法解析", None
        completed = len(_completed_attempts(store.rows("attempt"), dl_no))
        if completed >= max_attempts:
            return False, f"已达最大次数（{completed}/{max_attempts}），不得发放重投许可", None
        deadline = _effective_deadline(dl_row, policy, store.rows("attempt"))
        if deadline is not None and now < deadline:
            return False, f"未到退避截止 {fmt_time(deadline)}，不得发放重投许可", None
        version = parse_int(policy.get("策略版本")) or 1
        entry_id = _next_id(permits)
        row = {"id": entry_id, "许可编号": f"RP-{entry_id:04d}", "死信编号": dl_no,
               "许可类型": "重投", "尝试序号": completed + 1,
               "策略名称": policy.get("策略名称"), "策略版本": version,
               "上限快照": max_attempts, "退避快照": str(policy.get("退避间隔", "")),
               "退避截止": fmt_time(deadline), "发放时间": fmt_time(now),
               "发出时间": "", "启动时间": "", "处理结果": "", "核账结论": "",
               "附注": "", "status": "已发放", "pending": True, "abnormal": False}
        permits.append(row)
        dl_row["重投状态"] = "许可已发"
        return True, (f"已发放第 {completed + 1} 次重投许可 {row['许可编号']}"
                      f"（策略v{version}，上限{max_attempts}）"), row


def dispatch(dl_no: str, now: datetime | None = None) -> tuple[bool, str, dict | None]:
    """死信重投：凭有效重投许可发出任务，无许可不得发出。"""
    now = now or datetime.now()
    with store.edit("permit", "deadletter"):
        dl_row = _find_deadletter(store.rows("deadletter"), dl_no)
        if dl_row is None:
            return False, f"死信 {dl_no} 不存在", None
        permit = _active_redrive_permit(store.rows("permit"), dl_no)
        if permit is None:
            return False, f"死信 {dl_no} 无有效重试许可，不得发出", None
        if permit.get("status") != "已发放":
            return True, f"许可 {permit.get('许可编号')} 已发出，请勿重复操作", permit
        permit["status"] = "已发出"
        permit["发出时间"] = fmt_time(now)
        dl_row["重投状态"] = "已发出"
        return True, (f"死信 {dl_no} 已凭许可 {permit.get('许可编号')} 发出"
                      f"（第{permit.get('尝试序号')}次尝试）"), permit


def extend(dl_no: str, till_text: str, now: datetime | None = None) -> tuple[bool, str, dict | None]:
    """人工延期：顺延退避截止，走 EX 独立序号，不占用尝试编号。"""
    till = parse_time(till_text)
    if till is None:
        return False, f"延期时间无法解析：{till_text}", None
    now = now or datetime.now()
    with store.edit("permit", "deadletter"):
        dl_row = _find_deadletter(store.rows("deadletter"), dl_no)
        if dl_row is None:
            return False, f"死信 {dl_no} 不存在", None
        permits = store.rows("permit")
        serial = 1
        while any(str(row.get("死信编号", "")) == dl_no
                  and str(row.get("尝试序号", "")) == f"EX-{serial}"
                  for row in permits):
            serial += 1
        policy = _find_policy(store.rows("retry"), dl_row.get("策略名称"))
        version = parse_int(policy.get("策略版本")) if policy else None
        entry_id = _next_id(permits)
        row = {"id": entry_id, "许可编号": f"RP-{entry_id:04d}", "死信编号": dl_no,
               "许可类型": "人工延期", "尝试序号": f"EX-{serial}",
               "策略名称": dl_row.get("策略名称", ""), "策略版本": version or 1,
               "上限快照": "", "退避快照": "", "退避截止": fmt_time(till),
               "发放时间": fmt_time(now), "发出时间": "", "启动时间": "",
               "处理结果": "", "核账结论": "人工延期不占用尝试编号",
               "附注": "", "status": "已核销", "pending": False, "abnormal": False}
        permits.append(row)
        dl_row["人工延期截止"] = fmt_time(till)
        _refresh_deadletter(dl_row, store.rows("retry"), store.rows("attempt"))
        return True, f"已办理人工延期至 {fmt_time(till)}（EX-{serial}，不占用尝试编号）", row


def receive_receipt(permit_no: str, receipt_type: str,
                    started_at_text: str | None = None, result: str | None = None,
                    now: datetime | None = None) -> tuple[bool, str, dict | None]:
    """执行器回执：启动回执补登实际启动时间并按许可版本核账，结果回执回写尝试台账。"""
    now = now or datetime.now()
    with store.edit("permit", "attempt", "deadletter"):
        permit = next((row for row in store.rows("permit")
                       if str(row.get("许可编号", "")) == permit_no), None)
        if permit is None:
            return False, f"许可 {permit_no} 不存在", None
        if permit.get("许可类型") != "重投":
            return False, f"许可 {permit_no} 为人工延期，不接收执行回执", None
        dl_no = str(permit.get("死信编号", ""))
        dl_row = _find_deadletter(store.rows("deadletter"), dl_no)
        seq = permit.get("尝试序号")
        if receipt_type == "启动":
            if permit.get("status") == "已核销":
                return False, f"许可 {permit_no} 已核销，启动回执无效", None
            if permit.get("启动时间"):
                return True, f"许可 {permit_no} 启动回执重复，已忽略", permit
            started_at = now
            if started_at_text:
                started_at = parse_time(started_at_text)
                if started_at is None:
                    return False, f"实际启动时间无法解析：{started_at_text}", None
            permit["启动时间"] = fmt_time(started_at)
            permit["核账结论"] = (f"第{seq}次尝试消耗策略v{permit.get('策略版本')}"
                              f"上限（{permit.get('上限快照')}）")
            if permit.get("status") == "已作废":
                note = "迟到启动回执，按许可版本核账"
                permit["附注"] = "；".join(part for part in
                                          [permit.get("附注", ""), note] if part)
            permit["status"] = "已启动"
            if dl_row is not None:
                dl_row["重投状态"] = "执行中"
            return True, f"已登记启动回执：{permit['核账结论']}", permit
        if receipt_type == "结果":
            if permit.get("status") == "已核销":
                return True, f"许可 {permit_no} 结果回执重复，已忽略", permit
            outcome = (result or "失败").strip() or "失败"
            permit["处理结果"] = outcome
            permit["status"] = "已核销"
            permit["pending"] = False
            if not permit.get("启动时间"):
                note = "未见启动回执"
                permit["附注"] = "；".join(part for part in
                                          [permit.get("附注", ""), note] if part)
            attempts = store.rows("attempt")
            round_no = f"R{seq}"
            if not any(str(row.get("死信编号", "")) == dl_no
                       and str(row.get("失败轮次", "")) == round_no
                       and row.get("status") != "已撤回" for row in attempts):
                entry_id = _next_id(attempts)
                attempts.append({"id": entry_id, "台账编号": f"ATT-{entry_id:04d}",
                                 "死信编号": dl_no, "失败轮次": round_no, "尝试序号": seq,
                                 "完成时间": fmt_time(now), "处理结果": outcome,
                                 "来源": "执行器回执", "附注": "",
                                 "status": "已登记", "pending": True, "abnormal": False})
            if dl_row is not None:
                _refresh_deadletter(dl_row, store.rows("retry"), attempts)
                dl_row["重投状态"] = "已完成" if outcome == "成功" else "待办理"
            return True, f"许可 {permit_no} 已核销，第{seq}次尝试结果（{outcome}）已回写尝试台账", permit
        return False, f"未知回执类型：{receipt_type}", None


def adjust_policy(policy_name: str, max_attempts: Any = None, backoff: Any = None,
                  now: datetime | None = None) -> tuple[bool, str, dict | None]:
    """调整策略上限/退避：版本+1，未实际启动的重投许可作废，可按新规则重办。"""
    now = now or datetime.now()
    with store.edit("retry", "permit"):
        policy = _find_policy(store.rows("retry"), policy_name)
        if policy is None:
            return False, f"重试策略「{policy_name}」不存在", None
        if max_attempts is not None and str(max_attempts).strip() != "":
            parsed = parse_int(max_attempts)
            if parsed is None:
                return False, f"最大次数无法解析：{max_attempts}", None
            policy["最大次数"] = str(parsed)
        if backoff is not None and str(backoff).strip() != "":
            if parse_backoff(backoff) is None:
                return False, f"退避间隔无法解析：{backoff}", None
            policy["退避间隔"] = str(backoff).strip()
        old_version = parse_int(policy.get("策略版本")) or 1
        new_version = old_version + 1
        history = policy.get("版本历史") or [{
            "版本": old_version, "最大次数": str(policy.get("最大次数", "")),
            "退避间隔": str(policy.get("退避间隔", "")), "生效时间": ""}]
        history = [dict(item) for item in history]
        policy["策略版本"] = new_version
        history.append({"版本": new_version, "最大次数": str(policy.get("最大次数", "")),
                        "退避间隔": str(policy.get("退避间隔", "")),
                        "生效时间": fmt_time(now)})
        policy["版本历史"] = history
        voided = 0
        for permit in store.rows("permit"):
            if (str(permit.get("策略名称", "")) == str(policy.get("策略名称", ""))
                    and permit.get("许可类型") == "重投"
                    and permit.get("status") in ("已发放", "已发出")
                    and not permit.get("启动时间")):
                permit["status"] = "已作废"
                permit["pending"] = False
                note = f"策略v{new_version}生效，未启动许可作废，可按新规则重新办理"
                permit["附注"] = "；".join(part for part in
                                          [permit.get("附注", ""), note] if part)
                voided += 1
        return True, (f"策略「{policy_name}」已调整至 v{new_version}"
                      f"（上限{policy.get('最大次数')}，退避{policy.get('退避间隔')}），"
                      f"作废未启动许可 {voided} 张，其他死信可按新规则办理"), policy
