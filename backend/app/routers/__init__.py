"""业务路由汇总：所有模块共用一套资源路由，外加跨模块API路由。"""
from __future__ import annotations

from app.routers import resource
from app.routers import cross_module
from app.routers import measurement

# measurement 含 /api/measurement/... 固定路径，必须排在通配的资源路由之前，
# 否则会被 /api/{module}/{entry_id} 抢先匹配。
ROUTERS = [measurement, resource, cross_module]

# Export resource router for backward compatibility
router = resource.router