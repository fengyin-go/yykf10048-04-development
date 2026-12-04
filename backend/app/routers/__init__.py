"""业务路由汇总：重试许可流转为专用入口，其余模块共用一套资源路由。"""
from __future__ import annotations

from app.routers import retryflow, resource

# 流转路由必须先于通配资源路由注册，否则 /api/flow/* 会被 /api/{module} 抢占。
ROUTERS = [retryflow, resource]
