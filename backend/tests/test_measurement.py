"""重量协议迁移专项测试：回填、并发、幂等、去重、对账单与旧值回查。"""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient


class MeasurementMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        db_path = str(Path(cls.tempdir.name) / "workbench.sqlite3")
        cls._patch = patch.dict(os.environ, {"WORKBENCH_DB": db_path})
        cls._patch.start()
        from app.main import app  # noqa: WPS433 - 必须在设置环境变量后导入
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.tempdir.cleanup()
        cls._patch.stop()

    def _find(self, module: str, entry_id: int):
        resp = self.client.get(f"/api/{module}/{entry_id}")
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    # ---------- 1. A8 回填：0.8t -> 800kg，原值与来源同时可查 ----------

    def test_01_a8_migrated_to_800kg_with_raw_value_kept(self):
        a8_before = self._find("feed_purchase", 8)
        self.assertEqual(a8_before["数量"], "0.8t")
        self.assertNotIn("数量_kg", a8_before)

        resp = self.client.post("/api/measurement/migration/run")
        self.assertEqual(resp.status_code, 200)
        summary = resp.json()["summary"]
        self.assertGreaterEqual(summary["migrated"], 1)

        a8 = self._find("feed_purchase", 8)
        # 原输入一字不动，旧工作台读到的还是 0.8t
        self.assertEqual(a8["数量"], "0.8t")
        self.assertEqual(a8["数量_kg"], 800)
        self.assertEqual(a8["数量_unit"], "t")
        self.assertEqual(a8["数量_source"], "legacy_text")

        ledger = self.client.get(
            "/api/measurement/ledger", params={"module": "feed_purchase"}
        ).json()["items"]
        a8_ledger = next(item for item in ledger if item["entry_id"] == 8)
        self.assertEqual(a8_ledger["status"], "migrated")
        self.assertEqual(a8_ledger["raw_value"], "0.8t")
        self.assertEqual(a8_ledger["kg"], 800.0)
        self.assertTrue(a8_ledger["run_id"])

    # ---------- 2. A9 无单位：挂起核查，不猜单位、不回填 ----------

    def test_02_a9_unknown_unit_pending_review(self):
        a9 = self._find("feed_purchase", 9)
        self.assertEqual(a9["数量"], "0.8")
        self.assertNotIn("数量_kg", a9)
        ledger = self.client.get(
            "/api/measurement/ledger",
            params={"module": "feed_purchase", "status": "pending_review"},
        ).json()["items"]
        a9_ledger = next(item for item in ledger if item["entry_id"] == 9)
        self.assertEqual(a9_ledger["status"], "pending_review")
        self.assertIsNone(a9_ledger["kg"])
        self.assertIn("缺少单位", a9_ledger["reason"])
        # 业务记录仍不应出现任何猜测出来的公斤值
        a9_after = self._find("feed_purchase", 9)
        self.assertNotIn("数量_kg", a9_after)

    # ---------- 3. 重跑幂等：800kg 不会被二次放大 ----------

    def test_03_rerun_does_not_double_convert(self):
        first = self.client.post("/api/measurement/migration/run").json()["summary"]
        second = self.client.post("/api/measurement/migration/run").json()["summary"]
        self.assertGreater(first["processed"], 0)
        # 第二次没有新增 migrated（全部按台账跳过）
        self.assertEqual(second["migrated"], 0)
        a8 = self._find("feed_purchase", 8)
        self.assertEqual(a8["数量_kg"], 800)
        self.assertNotEqual(a8["数量_kg"], 800000)
        ledger = self.client.get(
            "/api/measurement/ledger", params={"module": "feed_purchase"}
        ).json()["items"]
        a8_rows = [item for item in ledger if item["entry_id"] == 8]
        self.assertEqual(len(a8_rows), 1)

    # ---------- 4. 旧页面 120kg 文本提交：保留原值，补公斤协议字段 ----------

    def test_04_legacy_page_text_submission(self):
        payload = {
            "values": {
                "饲料类型": "膨化配合饲料", "投喂量": "120kg",
                "投喂时间": "2026-12-06 07:00", "投喂区域": "AQUA-001",
                "操作员": "第一班-旧页面",
            }
        }
        resp = self.client.post("/api/feed_log", json=payload)
        data = resp.json()
        self.assertTrue(data["ok"], data)
        entry = data["entry"]
        self.assertEqual(entry["投喂量"], "120kg")
        self.assertEqual(entry["投喂量_kg"], 120)
        self.assertEqual(entry["投喂量_source"], "legacy_text")
        self.__class__.legacy_feed_id = entry["id"]

        # 同一幂等键重放两次：第二次回放首次回执，不新增记录、不重复扣减
        keyed_payload = {
            "values": {
                "饲料类型": "冰鲜杂鱼", "投喂量": "60kg",
                "投喂时间": "2026-12-06 07:30", "投喂区域": "AQUA-002",
                "操作员": "幂等键-旧页面",
            }
        }
        headers = {"X-Idempotency-Key": "shift1-feed-120-keyed"}
        first_keyed = self.client.post("/api/feed_log", headers=headers, json=keyed_payload)
        second_keyed = self.client.post("/api/feed_log", headers=headers, json=keyed_payload)
        self.assertTrue(first_keyed.json()["ok"])
        self.assertTrue(second_keyed.json()["duplicated"])
        self.assertEqual(
            first_keyed.json()["entry"]["id"],
            second_keyed.json()["entry"]["id"],
        )

        listing = self.client.get("/api/feed_log?size=200").json()
        matching = [
            item for item in listing["items"]
            if item.get("操作员") == "幂等键-旧页面"
        ]
        self.assertEqual(len(matching), 1)

    # ---------- 5. 新计量页面：数字按公斤入库；同班次同笔新旧页面各交一次只算一笔 ----------

    def test_05_new_metric_page_numeric_submission(self):
        # 新页面用数字把旧页面那笔 120kg 再交一次：指纹相同，拒绝重复入库、不重复扣减
        duplicate = self.client.post(
            "/api/feed_log",
            headers={"X-Client-Variant": "metric"},
            json={
                "values": {
                    "饲料类型": "膨化配合饲料", "投喂量": 120,
                    "投喂时间": "2026-12-06 07:00", "投喂区域": "AQUA-001",
                    "操作员": "第一班-旧页面",
                }
            },
        ).json()
        self.assertFalse(duplicate["ok"])
        self.assertIn("重复提交", duplicate["message"])
        self.assertIsNotNone(duplicate["entry"])
        self.assertEqual(duplicate["entry"]["投喂量_kg"], 120)

        # 另一班的新页面提交成功，数字按公斤，来源标记为新计量页
        ok = self.client.post(
            "/api/feed_log",
            headers={"X-Client-Variant": "metric"},
            json={
                "values": {
                    "饲料类型": "膨化配合饲料", "投喂量": 150,
                    "投喂时间": "2026-12-06 16:00", "投喂区域": "AQUA-002",
                    "操作员": "第二班-新计量页",
                }
            },
        ).json()
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["entry"]["投喂量_kg"], 150)
        self.assertEqual(ok["entry"]["投喂量_unit"], "kg")
        self.assertEqual(ok["entry"]["投喂量_source"], "kg_entry")
        self.__class__.new_feed_id = ok["entry"]["id"]

    # ---------- 6. 回填与旧页面领用并发：互不覆盖，台账与业务一致 ----------

    def test_06_concurrent_migration_and_legacy_submission(self):
        errors: list[Exception] = []

        def migrate():
            try:
                self.client.post("/api/measurement/migration/run")
            except Exception as exc:  # pragma: no cover - 并发失败留痕
                errors.append(exc)

        def legacy_submit():
            try:
                self.client.post(
                    "/api/feed_log",
                    headers={"X-Idempotency-Key": "concurrent-legacy-001"},
                    json={
                        "values": {
                            "饲料类型": "冰鲜杂鱼", "投喂量": "80kg",
                            "投喂时间": "2026-12-06 12:00",
                            "投喂区域": "AQUA-003", "操作员": "并发-旧页面",
                        }
                    },
                )
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        t1 = threading.Thread(target=migrate)
        t2 = threading.Thread(target=legacy_submit)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        self.assertEqual(errors, [])

        a8 = self._find("feed_purchase", 8)
        self.assertEqual(a8["数量"], "0.8t")
        self.assertEqual(a8["数量_kg"], 800)
        rows = self.client.get("/api/feed_log?size=200").json()["items"]
        concurrent = next(
            item for item in rows
            if item.get("操作员") == "并发-旧页面"
        )
        self.assertEqual(concurrent["投喂量"], "80kg")
        self.assertEqual(concurrent["投喂量_kg"], 80)

        # 再跑一次迁移，把并发期间新增的投喂也纳入台账
        self.client.post("/api/measurement/migration/run")
        ledger = self.client.get(
            "/api/measurement/ledger", params={"module": "feed_log"}
        ).json()["items"]
        self.assertTrue(
            any(item["entry_id"] == concurrent["id"]
                and item["status"] == "migrated"
                and item["kg"] == 80.0
                for item in ledger)
        )

    # ---------- 7. 历史导出顶部数字不变义；计量版导出并列公斤列 ----------

    def test_07_legacy_export_unchanged_and_metric_export_adds_kg(self):
        legacy_csv = self.client.get("/api/feed_purchase/export").text
        self.assertIn("0.8t", legacy_csv)
        header_line = legacy_csv.splitlines()[0].lstrip("﻿")
        self.assertNotIn("kg", header_line.split(","))

        metric_csv = self.client.get("/api/feed_purchase/export/metric").text
        self.assertIn("0.8t", metric_csv)
        self.assertIn("800", metric_csv)
        self.assertIn("计量版导出", metric_csv.splitlines()[0])

        feed_legacy = self.client.get("/api/feed_log/export").text
        self.assertIn("120kg", feed_legacy)

    # ---------- 8. 对账单：切换当日余量、A9 待办路由、核实入口 ----------

    def test_08_reconciliation_statement(self):
        statement = self.client.get(
            "/api/measurement/reconciliation",
            params={"switch_date": "2026-12-06"},
        ).json()["statement"]

        purchase = next(
            line for line in statement["purchase_lines"]
            if line["entry_id"] == 8
        )
        self.assertTrue(purchase["consistent"])
        self.assertEqual(purchase["kg_value"], 800)
        self.assertIn("0.8t", purchase["raw_lookup"])
        self.assertIn("800kg", purchase["source_lookup"])

        a9_routes = [
            item for item in statement["handover"]
            if item["entry_id"] == 9 and item["module"] == "feed_purchase"
        ]
        self.assertTrue(a9_routes)
        self.assertEqual(a9_routes[0]["route"], "新账待办")
        self.assertIn("计量迁移对账", a9_routes[0]["verify_entry"])

        balances = statement["balances"]
        self.assertTrue(balances)
        for balance in balances:
            self.assertIn("remaining_kg", balance)
        self.assertIn("旧工作台", statement["handover_note"])
        self.assertIn("计量迁移对账", statement["handover_note"])

        # 对账单可导出
        export_resp = self.client.get(
            "/api/measurement/reconciliation/export",
            params={"switch_date": "2026-12-06"},
        )
        self.assertEqual(export_resp.status_code, 200)
        self.assertIn("text/csv", export_resp.headers["content-type"])
        self.assertIn("交班差额路由", export_resp.text)

    # ---------- 9. 库存核对走公斤口径，确认过的 120kg 不被重复扣 ----------

    def test_09_availability_uses_kg_and_no_double_deduction(self):
        before = self.client.get(
            "/api/cross/feed/availability",
            params={"feed_type": "膨化配合饲料"},
        ).json()["availability"]
        # 同幂等键重放，库存数字不变
        payload = {
            "values": {
                "饲料类型": "膨化配合饲料", "投喂量": "120kg",
                "投喂时间": "2026-12-06 07:00", "投喂区域": "AQUA-001",
                "操作员": "第一班-旧页面",
            }
        }
        self.client.post(
            "/api/feed_log",
            headers={"X-Idempotency-Key": "shift1-feed-120-keyed"},
            json=payload,
        )
        after = self.client.get(
            "/api/cross/feed/availability",
            params={"feed_type": "膨化配合饲料"},
        ).json()["availability"]
        self.assertEqual(before["total_fed_kg"], after["total_fed_kg"])
        # A8 的 800kg 已进入采购口径
        self.assertGreaterEqual(after["total_purchased_kg"], 800)

    # ---------- 10. 无法解析的单位在登记入口直接报错，不污染台账 ----------

    def test_10_unparseable_weight_rejected_at_create(self):
        resp = self.client.post("/api/feed_log", json={
            "values": {
                "饲料类型": "配合粉料", "投喂量": "一批",
                "投喂时间": "2026-12-06 18:00", "投喂区域": "AQUA-001",
            }
        })
        data = resp.json()
        self.assertFalse(data["ok"])
        self.assertIn("重量", data["message"])

    # ---------- 11. 迁移批次可追溯，中断状态有记录 ----------

    def test_11_migration_runs_listed(self):
        runs = self.client.get("/api/measurement/migration/runs").json()["runs"]
        self.assertGreaterEqual(len(runs), 2)
        self.assertTrue(all(run["status"] in ("completed", "interrupted")
                            for run in runs))

    # ---------- 12. 中断恢复：第二个模块失败后重跑，已回填的不放大 ----------

    def test_12_interrupted_run_resumes_without_double_conversion(self):
        from app.services.migration import MeasurementMigrationService

        service = MeasurementMigrationService()
        original_migrate_one = service._migrate_one

        def failing_migrate_one(db, module, field, row, run_id):
            if module == "feed_log":
                # 强制第二个模块在事务内抛错，模拟迁移在 feed_log 中断；
                # 先处理的 feed_purchase 已提交，不受影响。
                raise RuntimeError("模拟迁移中断")
            return original_migrate_one(db, module, field, row, run_id)

        service._migrate_one = failing_migrate_one
        try:
            with self.assertRaises(RuntimeError):
                service.run_migration()
        finally:
            service._migrate_one = original_migrate_one

        # 中断批次被标记，feed_purchase（先处理的模块）已提交的回填仍然有效
        runs = self.client.get("/api/measurement/migration/runs").json()["runs"]
        self.assertTrue(any(run["status"] == "interrupted" for run in runs))
        self.assertEqual(self._find("feed_purchase", 8)["数量_kg"], 800)

        # 恢复后重跑：采购模块按台账跳过，投喂模块补齐回填；A8 仍是 800，不会放大
        resume = self.client.post("/api/measurement/migration/run").json()["summary"]
        self.assertGreater(resume["processed"], 0)
        self.assertEqual(self._find("feed_purchase", 8)["数量_kg"], 800)
        a8_ledger = [
            item for item in self.client.get(
                "/api/measurement/ledger",
                params={"module": "feed_purchase"}).json()["items"]
            if item["entry_id"] == 8
        ]
        self.assertEqual(len(a8_ledger), 1)
        self.assertEqual(a8_ledger[0]["kg"], 800.0)


if __name__ == "__main__":
    unittest.main()
