"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload, ActionResult, EntryPayload, PageResult
from app.services import service_for

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in values
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


# \u8d70\u91cd\u91cf\u534f\u8bae\u7684\u6a21\u5757\u53ca\u5176\u91cd\u91cf\u5b57\u6bb5\uff0c\u8ba1\u91cf\u7248\u5bfc\u51fa\u5728\u539f\u5217\u4e4b\u5916\u5e76\u5217\u516c\u65a4\u5217\uff0c\u4e0d\u66ff\u6362\u539f\u5217\u3002
_MEASURE_MODULES = {"feed_purchase": "\u6570\u91cf", "feed_log": "\u6295\u5582\u91cf"}


@router.get("/{module}/export/metric")
def export_metric_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    """\u8ba1\u91cf\u7248\u5bfc\u51fa\uff1a\u539f\u8f93\u5165\u5217\u4e0e\u516c\u65a4\u5217\u5e76\u5217\uff0c\u8868\u5934\u6ce8\u660e\u53e3\u5f84\uff0c\u6570\u5b57\u4e0d\u6084\u7136\u53d8\u4e49\u3002"""
    service = require_service(module)
    if module not in _MEASURE_MODULES:
        raise HTTPException(status_code=404, detail=f"{module} \u672a\u542f\u7528\u91cd\u91cf\u8ba1\u91cf\u534f\u8bae")
    weight_field = _MEASURE_MODULES[module]
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow([
        f"# \u8ba1\u91cf\u7248\u5bfc\u51fa\uff1a\u300c{weight_field}\u300d\u4e3a\u539f\u59cb\u8f93\u5165\uff0c"
        f"\u300c{weight_field}(kg)\u300d\u4e3a\u7edf\u4e00\u516c\u65a4\u53e3\u5f84\uff0c\u4e24\u5217\u5e76\u5b58\u4e0d\u5f97\u4e92\u76f8\u66ff\u6362"
    ])
    headers = ["id", *service.LIST_FIELDS,
               f"{weight_field}(kg)", f"{weight_field}_unit",
               f"{weight_field}_source", "status"]
    writer.writerow(headers)
    for item in items:
        row = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
               item.get(f"{weight_field}_kg", ""),
               item.get(f"{weight_field}_unit", ""),
               item.get(f"{weight_field}_source", ""),
               item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in row
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="{module}_metric.csv"'},
    )


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload, request: Request) -> ActionResult:
    service = require_service(module)
    # 幂等键优先取请求头，兼容旧客户端放在请求体里的写法。
    request_key = request.headers.get("X-Idempotency-Key") or payload.request_key
    entry, errors, duplicated = service.create_entry(payload.values, request_key)
    if errors:
        prefix = "重复提交已拦截：" if duplicated else ""
        return ActionResult(
            ok=False, duplicated=duplicated,
            message=f"{prefix}{'、'.join(errors)}", entry=entry,
        )
    message = "重复提交命中首次回执，未重复扣减" if duplicated else f"{service.ENTITY}已登记"
    return ActionResult(ok=True, message=message, entry=entry, duplicated=duplicated)


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(module: str, entry_id: int, payload: ActionPayload) -> ActionResult:
    service = require_service(module)
    entry, message = service.run_action(entry_id, payload.action.strip())
    return ActionResult(ok=entry is not None, message=message, entry=entry)
