"""投喂记录领域服务：关联养殖区和饲料采购，校验投喂量合理性。

计量协议
--------
``投喂量`` 永远保存原输入：旧页面的 ``120kg`` 文本与新页面的数字都能回查；
同时写入 ``投喂量_kg`` 等协议字段，对账单和库存按公斤口径核算。

去重
----
* 幂等键（同一提交重试）：由基类事务里的 ``idempotency_keys`` 表回放回执；
* 业务指纹（同一班同一笔投喂，新旧页面各交一次）：饲料类型/投喂时间/区域/
  操作员/公斤值相同且未撤回的记录视为同一笔，第二次提交不再入库、不重复扣减。
"""
from __future__ import annotations

import re
from typing import Any

from app.measurement import WeightParseError, apply_weight_fields, weight_kg
from app.services.base import BaseModuleService
from app.store import store


class FeedLogService(BaseModuleService):
    MODULE = "feed_log"
    ENTITY = "投喂批次"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["饲料类型", "投喂量", "投喂时间", "投喂区域", "操作员", "风向风力", "备注"]
    REQUIRED_FIELDS = ["饲料类型", "投喂量", "投喂时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "提交投喂批次": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    WEIGHT_FIELD = "投喂量"
    MAX_SINGLE_FEED_KG = 5000

    @staticmethod
    def _fingerprint(entry: dict[str, Any]) -> tuple[Any, ...]:
        """同一班同一笔投喂的业务指纹；按公斤值比对，120kg 与数字 120 视为同一笔。"""
        return (
            str(entry.get("饲料类型", "")).strip(),
            str(entry.get("投喂时间", "")).strip(),
            str(entry.get("投喂区域", "")).strip(),
            str(entry.get("操作员", "")).strip(),
            entry.get("投喂量_kg"),
        )

    def get_feed_availability(self, feed_type: str) -> dict[str, Any]:
        """查询饲料采购库存是否匹配投喂需求，统一按公斤口径核算。"""
        purchases = store.rows("feed_purchase")
        matching = [r for r in purchases
                    if feed_type and feed_type.casefold() in str(r.get("饲料类型", "")).casefold()]
        total_purchased = 0.0
        for row in matching:
            kg = row.get("数量_kg")
            if kg is None:
                kg = weight_kg(row.get("数量"))
            if kg is not None:
                total_purchased += float(kg)
        feed_logs = store.rows("feed_log")
        total_fed = 0.0
        for row in feed_logs:
            if not (feed_type and feed_type.casefold()
                    in str(row.get("饲料类型", "")).casefold()):
                continue
            kg = row.get("投喂量_kg")
            if kg is None:
                kg = weight_kg(row.get("投喂量"))
            if kg is not None:
                total_fed += float(kg)
        return {
            "feed_type": feed_type,
            "total_purchased_kg": total_purchased,
            "total_fed_kg": total_fed,
            "remaining_kg": max(0.0, total_purchased - total_fed),
        }

    def get_zone_feed_history(self, zone: str) -> list[dict[str, Any]]:
        """查询指定养殖区的投喂历史。"""
        all_logs = store.rows("feed_log")
        return [
            row for row in all_logs
            if str(row.get("投喂区域", "")) == zone
        ]

    def create_entry(
        self,
        values: dict[str, Any],
        request_key: str | None = None,
    ) -> tuple[dict[str, Any] | None, list[str], bool]:
        try:
            values = apply_weight_fields(values, self.WEIGHT_FIELD)
        except WeightParseError as exc:
            return None, [str(exc)], False
        with store.edit(self.MODULE) as db:
            if request_key:
                cached = store.idempotency_get(db, request_key)
                if cached is not None:
                    return cached.get("entry"), cached.get("errors", []), True
            entry, errors = self._create_entry(values)
            if request_key:
                store.idempotency_put(
                    db, request_key, self.MODULE,
                    entry.get("id") if entry else None,
                    {"entry": entry, "errors": errors},
                )
            return entry, errors, False

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        errors: list[str] = []
        kg = values.get("投喂量_kg")
        if kg is not None:
            if float(kg) <= 0:
                errors.append("投喂量必须大于0")
            if float(kg) > self.MAX_SINGLE_FEED_KG:
                errors.append("单次投喂量不宜超过5000kg")
        else:
            # 协议字段缺失时回退到旧文本校验，保证旧页面行为不变。
            amount = str(values.get("投喂量", ""))
            match = re.search(r"[\d.]+", amount)
            if match and float(match.group()) <= 0:
                errors.append("投喂量必须大于0")
            if match and float(match.group()) > self.MAX_SINGLE_FEED_KG:
                errors.append("单次投喂量不宜超过5000kg")
        feed_zone = str(values.get("投喂区域", ""))
        if feed_zone:
            aquafarms = store.rows("aquafarm")
            if not any(feed_zone == str(r.get("海域编号", "")) or feed_zone == str(r.get("id", ""))
                      for r in aquafarms):
                errors.append(f"投喂区域 {feed_zone} 未在养殖区登记中找到")
        if errors:
            return None, errors
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        fingerprint = self._fingerprint(values)
        duplicate = next(
            (row for row in rows
             if row.get("status") != "已撤回" and self._fingerprint(row) == fingerprint),
            None,
        )
        if duplicate is not None:
            # 同一班同一笔投喂已存在（可能来自另一版本页面），回放原记录、不重复扣减。
            return duplicate, ["该班次该笔投喂已登记，重复提交未重复扣减"]
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        # 计量协议四元组随业务记录一起保存，旧字段仍是原输入。
        for suffix in ("_kg", "_unit", "_source"):
            key = f"{self.WEIGHT_FIELD}{suffix}"
            if key in values:
                entry[key] = values[key]
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []
