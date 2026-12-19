"""
同账号远程终端 · 服务端 REST 接口封装（v1.12.0 · 桌面端）

只做 `http_client` 调用（加密信封由 http_client 自动处理）：
  - report_online：上报本机设备在线
  - list_devices：同账号在线设备列表
  - report_offline：标记本机离线

这些只是 HTTP 客户端方法，不涉及密钥/凭据。
"""

from __future__ import annotations

import platform
from typing import Any

from src.utils.http_client import http_client
from src.utils.logger import get_logger

logger = get_logger(__name__)


def _device_payload() -> dict[str, Any]:
    """本机设备信息（上报用）"""
    from src.config.settings import APP_VERSION
    from src.utils.remote_terminal_config import is_remote_terminal_allowed
    from src.utils.remote_terminal_ws import get_or_create_device_id

    return {
        "device_id": get_or_create_device_id(),
        "name": platform.node() or "",
        "platform": platform.system().lower(),
        "app_version": APP_VERSION,
        "can_host_terminal": is_remote_terminal_allowed(),
    }


def report_online() -> bool:
    """上报本机设备在线"""
    try:
        http_client.post("/api/v1/remote/devices/report", _device_payload())
        return True
    except Exception as exc:  # noqa: BLE001 - 上报失败不阻断登录
        logger.debug("上报设备在线失败: %s", type(exc).__name__)
        return False


def report_offline(device_id: str | None = None) -> bool:
    """把本机（或指定设备）标记离线（服务端会立即断开该设备的远控会话）"""
    try:
        did = device_id or _device_payload()["device_id"]
        http_client.post("/api/v1/remote/devices/offline", {"device_id": did})
        return True
    except Exception as exc:  # noqa: BLE001
        logger.debug("上报设备离线失败: %s", type(exc).__name__)
        return False


def list_devices() -> list[dict]:
    """同账号设备列表（含在线/最近在线）"""
    resp = http_client.post("/api/v1/remote/devices/list", {})
    return list(resp.get("devices") or [])
