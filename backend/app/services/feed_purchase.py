"""饲料采购领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

计量协议：``数量`` 保留原输入（旧页面文本或新页面数字），另写
``数量_kg / 数量_unit / 数量_source`` 三个协议字段，旧工作台与历史导出
读到的仍是原来的输入。
"""
from __future__ import annotations

from typing import Any

from app.measurement import WeightParseError, apply_weight_fields
from app.services.base import BaseModuleService
from app.store import store


class FeedPurchaseService(BaseModuleService):
    MODULE = "feed_purchase"
    ENTITY = "采购记录"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["采购日期", "供应商", "饲料类型", "数量", "单价", "质检报告", "经办人"]
    REQUIRED_FIELDS = ["采购日期", "供应商", "饲料类型"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "提交采购记录": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    WEIGHT_FIELD = "数量"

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
