"""计量迁移服务：把饲料采购/投喂台账里的存量文本重量回填为公斤计量。

设计要点
--------
* 每个模块在同一把模块级应用锁、单个写事务内完成回填；迁移期间该模块的
  业务登记在锁外等待，迁移提交后业务基于最新 JSON 写入，互不覆盖。
  模块表是整表 JSON 存储，仅靠 SQLite 页锁不能保证读-改-写语义，需要这把锁；
* 回填只写协议字段（``数量_kg`` 等），原字段（``数量``）一字不动，旧工作台
  和历史导出读到的仍是原输入；
* ``migration_ledger`` 台账保存原值、单位、公斤值、来源和状态，重跑先查台账：
  已回填的记录只跳过、不重复换算（0.8t 不会被二次放大成 800000kg）；
* 无法辨认单位的记录（A9）记为 ``pending_review``，业务记录不写任何公斤值，
  单独留待人工核查。
"""
from __future__ import annotations

import uuid
from typing import Any

from app.measurement import WeightParseError, parse_legacy_text
from app.store import Store, store

# 需要迁移的模块及其重量字段。
MIGRATION_TARGETS: dict[str, str] = {
    "feed_purchase": "数量",
    "feed_log": "投喂量",
}


class MeasurementMigrationService:
    def __init__(self, data_store: Store | None = None):
        self.store = data_store or store

    def _migrate_one(
        self, db, module: str, field: str, row: dict[str, Any], run_id: str
    ) -> str:
        """回填单条记录，返回台账状态。调用方已持有该记录的写事务。"""
        entry_id = int(row["id"])
        raw = row.get(field)
        existing = self.store.ledger_find(db, module, entry_id, field)
        if existing is not None:
            # 重跑防护：台账里已有结论就不再换算，只回传既有状态。
            # 即便协议字段被人误改过，也以台账首次确认的公斤值为准重新对齐。
            status = existing["status"]
            if status == "migrated" and existing["kg"] is not None:
                kg_field = f"{field}_kg"
                if row.get(kg_field) != existing["kg"]:
                    row[kg_field] = existing["kg"]
                    row[f"{field}_unit"] = existing["unit"]
                    row[f"{field}_source"] = existing["source"] or "legacy_text"
            # 已处理过的记录在本次批次里一律算跳过，不重复计入 migrated。
            return f"skipped_{status}" if status == "migrated" else status

        raw_text = "" if raw is None else str(raw)
        try:
            parsed = parse_legacy_text(raw)
        except WeightParseError as exc:
            self.store.ledger_upsert(
                db, module=module, entry_id=entry_id, field=field,
                raw_value=raw_text, unit=None, kg=None, source=None,
                status="pending_review", reason=str(exc), run_id=run_id,
            )
            return "pending_review"

        kg_field = f"{field}_kg"
        if row.get(kg_field) is not None and float(row[kg_field]) != float(parsed["kg"]):
            # 业务记录里已有不同公斤值：不覆盖，挂差异核查，避免静默改账。
            self.store.ledger_upsert(
                db, module=module, entry_id=entry_id, field=field,
                raw_value=raw_text, unit=parsed["unit"], kg=parsed["kg"],
                source=parsed["source"], status="discrepancy",
                reason=(f"文本解析为{parsed['kg']}kg，"
                        f"但记录已有公斤值{row[kg_field]}kg，需人工核对"),
                run_id=run_id,
            )
            return "discrepancy"

        row[kg_field] = parsed["kg"]
        row[f"{field}_unit"] = parsed["unit"]
        row[f"{field}_source"] = parsed["source"]
        self.store.ledger_upsert(
            db, module=module, entry_id=entry_id, field=field,
            raw_value=raw_text, unit=parsed["unit"], kg=parsed["kg"],
            source=parsed["source"], status="migrated",
            reason="", run_id=run_id,
        )
        return "migrated"

    def _classify(self, status: str, summary: dict[str, Any],
                  module_summary: dict[str, int]) -> None:
        summary["processed"] += 1
        if status == "migrated":
            summary["migrated"] += 1
            module_summary["migrated"] += 1
        elif status == "pending_review":
            summary["pending_review"] += 1
            module_summary["pending_review"] += 1
        elif status == "discrepancy":
            summary["discrepancy"] += 1
            module_summary["discrepancy"] += 1
        else:
            # 含 skipped_migrated / skipped_pending_review 等重跑跳过项
            summary["skipped"] += 1
            module_summary["skipped"] += 1

    def run_migration(self, run_id: str | None = None) -> dict[str, Any]:
        """执行一次全量回填；可安全重跑，已处理记录按台账跳过。

        每个模块一个独立事务，中途中断只回滚当前模块尚未提交的部分，
        其他模块已提交的回填和台账不受影响；重跑时当前模块按台账断点继续，
        已回填的记录不会被二次换算。
        """
        run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        self.store.start_run(run_id)
        summary: dict[str, Any] = {
            "run_id": run_id,
            "processed": 0,
            "migrated": 0,
            "skipped": 0,
            "pending_review": 0,
            "discrepancy": 0,
            "by_module": {},
        }
        interrupted = False
        for module, field in MIGRATION_TARGETS.items():
            module_summary = {"migrated": 0, "skipped": 0,
                              "pending_review": 0, "discrepancy": 0}
            try:
                # 整模块持锁 + 单事务：迁移期间该模块的业务登记在锁外等待，
                # 迁移快照不会覆盖并发新记录；业务提交在迁移提交后基于最新 JSON 进行。
                with self.store.module_lock(module):
                    with self.store.edit(module) as db:
                        records = self.store.rows(module)
                        for row in records:
                            # 新协议页面登记的纯公斤记录也进台账，方便对账单全覆盖；
                            # 空重量字段（草稿）直接跳过。
                            if row.get(field) in (None, ""):
                                continue
                            status = self._migrate_one(db, module, field, row, run_id)
                            self._classify(status, summary, module_summary)
            except Exception:
                # 当前模块整体回滚，标记批次 interrupted；其他模块结果保留，可重跑。
                interrupted = True
                self.store.finish_run(run_id, "interrupted", summary)
                raise
            summary["by_module"][module] = module_summary
        self.store.finish_run(
            run_id, "interrupted" if interrupted else "completed", summary)
        return summary

    def ledger(self, module: str | None = None,
               status: str | None = None) -> list[dict[str, Any]]:
        return self.store.ledger_list(module, status)

    def runs(self) -> list[dict[str, Any]]:
        return self.store.list_runs()
