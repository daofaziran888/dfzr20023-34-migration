"""计量迁移对账单：两班交接时核对采购回填、投喂扣减与切换当日余量。

对账单回答三件事：

1. 每条存量重量的原值、识别单位、公斤值和来源能否同时查到（旧值不丢、新值可溯）；
2. 旧页面与新页面提交的投喂有没有把同一班同一笔算两次（按公斤口径与业务指纹核对）；
3. 切换当日饲料余量是多少，出现差额时该进旧账补核还是新账待办、从哪个入口再核实。
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.measurement import weight_kg
from app.services.feed_log import FeedLogService
from app.store import store


def _kg_text(value: Any) -> str:
    """整数公斤去掉小数点（800.0 -> 800kg），非整数保留原值。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return f"{value}kg"


class ReconciliationService:
    def __init__(self):
        self.feed_log = FeedLogService()

    # ---------------- 明细核对 ----------------

    def _record_lines(self, module: str, field: str) -> list[dict[str, Any]]:
        kg_field = f"{field}_kg"
        ledger = {
            (item["entry_id"], item["field"]): item
            for item in store.ledger_list(module)
        }
        lines: list[dict[str, Any]] = []
        for row in store.rows(module):
            if row.get(field) in (None, ""):
                continue
            entry_id = int(row["id"])
            item = ledger.get((entry_id, field))
            raw = str(row.get(field))
            kg = row.get(kg_field)
            reparsed = weight_kg(raw)
            line = {
                "module": module,
                "entry_id": entry_id,
                "field": field,
                "raw_value": raw,
                "kg_value": kg,
                "unit": row.get(f"{field}_unit"),
                "source": row.get(f"{field}_source"),
                "ledger_status": item["status"] if item else "not_migrated",
                "ledger_reason": item["reason"] if item else "尚未回填，等待迁移批次处理",
                "raw_lookup": f"{module}/{entry_id} 的原字段「{field}」仍为：{raw}",
            }
            if item and item["status"] == "migrated":
                line["source_lookup"] = (
                    f"台账 {module}#{entry_id}：原值「{item['raw_value']}」"
                    f"→ {_kg_text(item['kg'])}（单位 {item['unit']}，来源 {item['source']}，"
                    f"批次 {item['run_id']}）"
                )
                # 回填值与按原值重新解析的结果必须一致，防止静默漂移。
                line["consistent"] = (
                    reparsed is not None and float(reparsed) == float(item["kg"])
                )
            else:
                line["source_lookup"] = (
                    "暂无迁移来源，见计量迁移台账状态：" + line["ledger_status"]
                )
                line["consistent"] = False
            lines.append(line)
        return lines

    # ---------------- 投喂去重核对 ----------------

    def _feed_dedup_check(self) -> list[dict[str, Any]]:
        seen: dict[tuple[Any, ...], dict[str, Any]] = {}
        findings: list[dict[str, Any]] = []
        for row in store.rows("feed_log"):
            if row.get("投喂量") in (None, "") or row.get("status") == "已撤回":
                continue
            fingerprint = FeedLogService._fingerprint(row)
            if fingerprint in seen:
                first = seen[fingerprint]
                findings.append({
                    "entry_id": row["id"],
                    "duplicate_of": first["id"],
                    "feed_type": row.get("饲料类型"),
                    "feed_time": row.get("投喂时间"),
                    "zone": row.get("投喂区域"),
                    "kg": row.get("投喂量_kg"),
                    "status": "duplicate_blocked" if row.get("_dedup_blocked")
                    else "needs_review",
                    "message": "同一班同一笔投喂出现两条记录，重复的一笔不得再次扣减",
                })
            else:
                seen[fingerprint] = row
        return findings

    # ---------------- 切换当日余量 ----------------

    def _balance(self, switch_date: str) -> list[dict[str, Any]]:
        purchased = defaultdict(float)
        for row in store.rows("feed_purchase"):
            kg = row.get("数量_kg")
            if kg is None:
                kg = weight_kg(row.get("数量"))
            if kg is not None:
                purchased[str(row.get("饲料类型", ""))] += float(kg)
        fed = defaultdict(float)
        fed_switch_day = defaultdict(float)
        for row in store.rows("feed_log"):
            if row.get("status") == "已撤回":
                continue
            kg = row.get("投喂量_kg")
            if kg is None:
                kg = weight_kg(row.get("投喂量"))
            if kg is None:
                continue
            feed_type = str(row.get("饲料类型", ""))
            fed[feed_type] += float(kg)
            if str(row.get("投喂时间", "")).startswith(switch_date):
                fed_switch_day[feed_type] += float(kg)
        feed_types = sorted(set(purchased) | set(fed))
        return [
            {
                "feed_type": feed_type,
                "purchased_kg": purchased.get(feed_type, 0.0),
                "fed_total_kg": fed.get(feed_type, 0.0),
                "fed_on_switch_day_kg": fed_switch_day.get(feed_type, 0.0),
                "remaining_kg": max(0.0, purchased.get(feed_type, 0.0)
                                    - fed.get(feed_type, 0.0)),
            }
            for feed_type in feed_types
        ]

    def build_statement(self, switch_date: str) -> dict[str, Any]:
        """生成完整对账单。``switch_date`` 取切换当日（YYYY-MM-DD）。"""
        purchase_lines = self._record_lines("feed_purchase", "数量")
        feed_lines = self._record_lines("feed_log", "投喂量")
        dedup_findings = self._feed_dedup_check()
        balances = self._balance(switch_date)

        pending_review = [
            line for line in purchase_lines + feed_lines
            if line["ledger_status"] in ("pending_review", "discrepancy", "not_migrated")
        ]
        inconsistent = [
            line for line in purchase_lines + feed_lines
            if line["ledger_status"] == "migrated" and not line["consistent"]
        ]

        # 交班路由：差额该进旧账补核还是新账待办。
        handover_items = []
        for line in pending_review:
            if line["ledger_status"] == "pending_review":
                handover_items.append({
                    "entry_id": line["entry_id"],
                    "module": line["module"],
                    "raw_value": line["raw_value"],
                    "route": "新账待办",
                    "reason": "单位无法辨认（如 A9），业务记录未回填公斤值，"
                              "挂计量迁移台账 pending_review 待人工核查",
                    "verify_entry": "在「计量迁移对账」页按台账单号核查原单据后补录单位",
                })
            elif line["ledger_status"] == "discrepancy":
                handover_items.append({
                    "entry_id": line["entry_id"],
                    "module": line["module"],
                    "raw_value": line["raw_value"],
                    "route": "旧账补核",
                    "reason": line["ledger_reason"],
                    "verify_entry": "回旧工作台该模块核对原始输入与纸质单据，确认后再修台账",
                })
            else:
                handover_items.append({
                    "entry_id": line["entry_id"],
                    "module": line["module"],
                    "raw_value": line["raw_value"],
                    "route": "新账待办",
                    "reason": "尚未被迁移批次处理，重跑回填后自动销项",
                    "verify_entry": "在「计量迁移对账」页触发回填重跑",
                })
        for finding in dedup_findings:
            handover_items.append({
                "entry_id": finding["entry_id"],
                "module": "feed_log",
                "raw_value": f"{finding['kg']}kg",
                "route": "旧账补核",
                "reason": finding["message"],
                "verify_entry": f"对照投喂批次 #{finding['duplicate_of']} 的原始提交确认是否同一笔",
            })

        return {
            "switch_date": switch_date,
            "purchase_lines": purchase_lines,
            "feed_lines": feed_lines,
            "dedup_findings": dedup_findings,
            "balances": balances,
            "pending_review_count": len(pending_review),
            "inconsistent_count": len(inconsistent),
            "handover": handover_items,
            "handover_note": (
                "存量核实入口：原输入回旧工作台「饲料采购/投喂记录」页面查原字段；"
                "公斤值与迁移来源在「计量迁移对账」页按台账记录回查，两处必须对得上。"
            ),
        }
