# 重试许可流转场景测试：发放规则、失败轮次去重、策略版本核账、人工延期。
from datetime import datetime

import pytest

from app.services import SERVICES
from app.store import store


@pytest.fixture()
def bench(tmp_path, monkeypatch):
    """每个用例一套独立的内存级数据，互不影响。"""
    old_path = store.path
    monkeypatch.setenv("WORKBENCH_DB", str(tmp_path / "bench.sqlite3"))
    store.__init__()
    yield store
    store.path = old_path


def at(hhmm: str) -> datetime:
    hour, minute = map(int, hhmm.split(":"))
    return datetime(2026, 12, 4, hour, minute)


def make_policy(name="订单重试", cap="5", backoff="5分钟"):
    svc = SERVICES["retry"]
    entry, missing = svc.create_entry(
        {"策略名称": name, "最大次数": cap, "退避间隔": backoff,
         "死信去向": "", "负责人": "", "附注": ""})
    assert not missing
    return entry


def make_deadletter(dl_no, policy="订单重试"):
    svc = SERVICES["deadletter"]
    entry, missing = svc.create_entry(
        {"死信编号": dl_no, "原始队列": "订单队列", "失败原因": "执行超时",
         "重投次数": "0", "策略名称": policy, "负责人": "", "附注": ""})
    assert not missing
    return entry


def dl_row(dl_no):
    return next(row for row in store.rows("deadletter") if row["死信编号"] == dl_no)


def permit_row(permit_no):
    return next(row for row in store.rows("permit") if row["许可编号"] == permit_no)


def attempt_rows(dl_no):
    return [row for row in store.rows("attempt") if row["死信编号"] == dl_no]


class TestPermitRules:
    def test_backoff_deadline_blocks_permit(self, bench):
        """第三次失败 10:00，退避 5 分钟，10:04 拿不到许可，10:05 可以。"""
        make_policy()
        make_deadletter("D56")
        dl = SERVICES["deadletter"]
        pm = SERVICES["permit"]
        dl.report_failure("D56", "R1", "2026-12-04 08:00")
        dl.report_failure("D56", "R2", "2026-12-04 09:00")
        dl.report_failure("D56", "R3", "2026-12-04 10:00")
        assert dl_row("D56")["退避截止"] == "2026-12-04 10:05"

        ok, message, _ = pm.issue("D56", at("10:04"))
        assert not ok and "退避截止" in message

        ok, message, permit = pm.issue("D56", at("10:05"))
        assert ok and permit["尝试序号"] == 4
        assert permit["策略版本"] == 1 and permit["上限快照"] == 5

    def test_same_round_reported_twice_counts_once(self, bench):
        """同一失败轮次重复上报，尝试次数仍算 3。"""
        make_policy()
        make_deadletter("D56")
        dl = SERVICES["deadletter"]
        dl.report_failure("D56", "R1", "2026-12-04 08:00")
        dl.report_failure("D56", "R2", "2026-12-04 09:00")
        dl.report_failure("D56", "R3", "2026-12-04 10:00")
        ok, message, dup = dl.report_failure("D56", "R3", "2026-12-04 10:00")
        assert ok and "重复" in message
        assert dl_row("D56")["重投次数"] == 3
        assert len(attempt_rows("D56")) == 3
        assert dup["尝试序号"] == 3

    def test_dispatch_requires_permit(self, bench):
        """死信队列用重试许可决定是否发出任务。"""
        make_policy()
        make_deadletter("D56")
        dl = SERVICES["deadletter"]
        ok, message, _ = dl.dispatch("D56", at("10:00"))
        assert not ok and "无有效重试许可" in message

    def test_manual_extension_uses_own_sequence(self, bench):
        """人工延期不占用尝试编号，且延期截止前不得发放许可。"""
        make_policy()
        make_deadletter("D56")
        dl = SERVICES["deadletter"]
        pm = SERVICES["permit"]
        dl.report_failure("D56", "R1", "2026-12-04 10:00")

        ok, message, ext = dl.extend("D56", "2026-12-04 10:20", at("10:02"))
        assert ok and ext["尝试序号"] == "EX-1"
        assert dl_row("D56")["退避截止"] == "2026-12-04 10:20"

        ok, message, _ = pm.issue("D56", at("10:15"))
        assert not ok and "退避截止" in message

        ok, message, permit = pm.issue("D56", at("10:21"))
        assert ok and permit["尝试序号"] == 2  # 延期没有吃掉尝试编号


class TestPolicyAdjustAndReconcile:
    def _prepare_d56(self):
        make_policy()
        make_deadletter("D56")
        make_deadletter("D57")
        dl = SERVICES["deadletter"]
        dl.report_failure("D56", "R1", "2026-12-04 08:00")
        dl.report_failure("D56", "R2", "2026-12-04 09:00")
        dl.report_failure("D56", "R3", "2026-12-04 10:00")
        dl.report_failure("D57", "R1", "2026-12-04 09:30")
        return dl

    def test_full_scenario(self, bench):
        """D56 第四次许可发出后回包丢失、上限调为 3：不能开始第五次，
        D57 按自己的次数重投；迟到回执补登后按许可版本核账。"""
        dl = self._prepare_d56()
        pm = SERVICES["permit"]
        rt = SERVICES["retry"]

        # 第四次许可发出，执行器回包丢失
        ok, _, p4 = pm.issue("D56", at("10:05"))
        assert ok and p4["尝试序号"] == 4
        ok, _, _ = dl.dispatch("D56", at("10:05"))
        assert ok and permit_row(p4["许可编号"])["status"] == "已发出"

        # D57 在调整前也拿到一张许可（未发出、未启动）
        ok, _, p57_old = pm.issue("D57", at("09:36"))
        assert ok and p57_old["策略版本"] == 1

        # 管理员将上限改为 3：未启动许可作废，D57 重投资格不受影响
        ok, message, policy = rt.adjust("订单重试", max_attempts="3", now=at("10:10"))
        assert ok and policy["策略版本"] == 2
        assert permit_row(p4["许可编号"])["status"] == "已作废"
        assert permit_row(p57_old["许可编号"])["status"] == "已作废"

        # D56 已完成 3 次，新上限 3：不能再办
        ok, message, _ = pm.issue("D56", at("10:20"))
        assert not ok and "最大次数" in message

        # D57 按自己的次数（1/3）重新办理，未启动的许可按新规则再办
        ok, message, p57_new = pm.issue("D57", at("10:20"))
        assert ok and p57_new["尝试序号"] == 2
        assert p57_new["策略版本"] == 2 and p57_new["上限快照"] == 3

        # 执行器补送实际启动时间：许可账核清该次启动消耗的是 v1 上限
        ok, message, p4r = pm.receive_receipt(
            p4["许可编号"], "启动", started_at="2026-12-04 10:06", now=at("10:30"))
        assert ok and p4r["status"] == "已启动"
        assert p4r["启动时间"] == "2026-12-04 10:06"
        assert p4r["核账结论"] == "第4次尝试消耗策略v1上限（5）"

        # 结果回执回写尝试台账，第四次失败落账
        ok, message, _ = pm.receive_receipt(
            p4["许可编号"], "结果", result="失败", now=at("10:31"))
        assert ok
        assert dl_row("D56")["重投次数"] == 4
        assert [row["尝试序号"] for row in attempt_rows("D56")] == [1, 2, 3, 4]

        # 不能开始第五次（4/3 已超上限）
        ok, message, _ = pm.issue("D56", at("10:40"))
        assert not ok and "最大次数" in message

    def test_unstarted_permit_reissued_under_new_rules(self, bench):
        """未实际启动的许可作废后可按新规则再次办理，序号不重发。"""
        dl = self._prepare_d56()
        pm = SERVICES["permit"]
        rt = SERVICES["retry"]

        ok, _, old = pm.issue("D57", at("09:36"))
        assert ok and old["尝试序号"] == 2
        rt.adjust("订单重试", max_attempts="3", now=at("10:10"))
        assert permit_row(old["许可编号"])["status"] == "已作废"

        ok, _, new = pm.issue("D57", at("10:20"))
        assert ok and new["许可编号"] != old["许可编号"]
        assert new["尝试序号"] == 2 and new["策略版本"] == 2

    def test_duplicate_receipts_are_idempotent(self, bench):
        """重复回执不重复落账。"""
        dl = self._prepare_d56()
        pm = SERVICES["permit"]
        ok, _, p4 = pm.issue("D56", at("10:05"))
        dl.dispatch("D56", at("10:05"))
        pm.receive_receipt(p4["许可编号"], "启动",
                           started_at="2026-12-04 10:06", now=at("10:06"))
        ok, message, again = pm.receive_receipt(
            p4["许可编号"], "启动", started_at="2026-12-04 10:07", now=at("10:07"))
        assert ok and "重复" in message
        assert again["启动时间"] == "2026-12-04 10:06"

        pm.receive_receipt(p4["许可编号"], "结果", result="失败", now=at("10:31"))
        ok, message, _ = pm.receive_receipt(
            p4["许可编号"], "结果", result="失败", now=at("10:32"))
        assert ok and "重复" in message
        assert dl_row("D56")["重投次数"] == 4

    def test_double_issue_rejected_while_permit_active(self, bench):
        """已有进行中的许可时不得重复发放。"""
        dl = self._prepare_d56()
        pm = SERVICES["permit"]
        ok, _, _ = pm.issue("D56", at("10:05"))
        assert ok
        ok, message, _ = pm.issue("D56", at("10:06"))
        assert not ok and "不得重复发放" in message


class TestModuleRegistry:
    def test_new_modules_registered(self, bench):
        assert "attempt" in SERVICES and "permit" in SERVICES
        assert "attempt" in store.module_names()
        assert "permit" in store.module_names()

    def test_attempt_create_dedupes_round(self, bench):
        """通用登记入口同样遵守同一失败轮次只算一次。"""
        make_policy()
        make_deadletter("D56")
        svc = SERVICES["attempt"]
        entry, missing = svc.create_entry(
            {"死信编号": "D56", "失败轮次": "R1", "完成时间": "2026-12-04 10:00"})
        assert entry is not None and not missing
        again, missing = svc.create_entry(
            {"死信编号": "D56", "失败轮次": "R1", "完成时间": "2026-12-04 10:00"})
        assert again["id"] == entry["id"]
        assert dl_row("D56")["重投次数"] == 1
