"""计量迁移与对账 API：触发回填、查询迁移台账与对账单、导出对账 CSV。"""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse

from app.services.migration import MeasurementMigrationService
from app.services.reconciliation import ReconciliationService

router = APIRouter(prefix="/api/measurement", tags=["计量迁移"])

migration_service = MeasurementMigrationService()
reconciliation_service = ReconciliationService()


@router.post("/migration/run")
def run_migration(run_id: str | None = Query(default=None)) -> dict:
    """执行（或中断后重跑）存量重量回填。已回填记录按台账跳过，不重复换算。"""
    summary = migration_service.run_migration(run_id)
    return {"ok": True, "summary": summary}


@router.get("/migration/runs")
def migration_runs() -> dict:
    return {"ok": True, "runs": migration_service.runs()}


@router.get("/ledger")
def migration_ledger(
    module: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict:
    """计量迁移台账：原值、单位、公斤值、来源、状态与批次。"""
    return {
        "ok": True,
        "items": migration_service.ledger(module=module, status=status),
    }


@router.get("/reconciliation")
def reconciliation(
    switch_date: str = Query(default="2026-12-06", description="切换当日 YYYY-MM-DD"),
) -> dict:
    """计量迁移对账单：供两班交接核对切换当日余量与差额路由。"""
    return {"ok": True, "statement": reconciliation_service.build_statement(switch_date)}


@router.get("/reconciliation/export")
def export_reconciliation(
    switch_date: str = Query(default="2026-12-06"),
) -> StreamingResponse:
    """导出对账单 CSV，顶部保留口径说明，避免数字悄然变义。"""
    statement = reconciliation_service.build_statement(switch_date)
    output = io.StringIO()
    output.write("﻿")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow([
        f"# 计量迁移对账单（切换当日 {switch_date}）",
        "原字段=旧工作台原始输入，公斤值=迁移/录入口径，两者并列不替换",
    ])
    writer.writerow(["模块", "记录ID", "重量字段", "原输入", "公斤值(kg)",
                     "单位", "计量来源", "台账状态", "核对说明/来源追溯"])
    for line in statement["purchase_lines"] + statement["feed_lines"]:
        writer.writerow([
            line["module"], line["entry_id"], line["field"], line["raw_value"],
            line["kg_value"], line["unit"], line["source"],
            line["ledger_status"], line["source_lookup"],
        ])
    writer.writerow([])
    writer.writerow(["饲料类型", "累计采购(kg)", "累计投喂(kg)",
                     f"切换当日投喂(kg) {switch_date}", "余量(kg)"])
    for balance in statement["balances"]:
        writer.writerow([
            balance["feed_type"], balance["purchased_kg"], balance["fed_total_kg"],
            balance["fed_on_switch_day_kg"], balance["remaining_kg"],
        ])
    writer.writerow([])
    writer.writerow(["交班差额路由"])
    writer.writerow(["记录ID", "模块", "原值", "路由", "原因", "再核实入口"])
    for item in statement["handover"]:
        writer.writerow([
            item["entry_id"], item["module"], item["raw_value"],
            item["route"], item["reason"], item["verify_entry"],
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition":
                f'attachment; filename="measurement_reconciliation_{switch_date}.csv"'
        },
    )
