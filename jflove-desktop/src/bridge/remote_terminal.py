"""
同账号远程终端桥（v1.12.0）

桥方法（挂 `remote_term` 命名空间）：
  - `devices_list`     当前在线设备（含最近在线兜底）
  - `open_device`      在控制端打开某设备的终端（注册到 TerminalHost，返回本地 WS 端口/token）
  - `allow_get`        读本机「允许同账号设备远程打开本机终端」开关
  - `allow_set`        写本机开关；关闭时立即断开已建立的远控会话并通知服务端离线
  - `sync`             登录/恢复后确保连接已建立（host 按本机开关、controller 常驻）

不涉及任何令牌/密钥出 Python：渲染层只拿到本地 WS 端口与一次性 token。
"""

from __future__ import annotations

from typing import Any, Callable

from src.utils.logger import get_logger

logger = get_logger(__name__)


def _terminal_host() -> Any:
    """取现有终端 WebSocket 通道（由 bridge.remote.init_host 创建）"""
    from src.bridge import remote as remote_bridge

    return remote_bridge._require_host()


def _h_devices_list(_p: dict) -> dict:
    """当前同账号在线设备列表（来自 controller WS 推送的缓存）"""
    from src.services import remote_terminal_service as svc

    return {"devices": svc.online_devices()}


def _h_open_device(p: dict) -> dict:
    """控制端打开某设备的远程终端"""
    from src.services import remote_terminal_service as svc

    device_id = str(p.get("device_id") or "")
    if not device_id:
        raise ValueError("缺少设备 ID")
    svc.start_controller()
    result = svc.open_device_terminal(
        device_id,
        host=_terminal_host(),
        cols=int(p.get("cols") or 80),
        rows=int(p.get("rows") or 24),
    )
    # 渲染层按 local_term 事件流把标签置 ready
    try:
        from src.bridge.bridge import publish_event

        publish_event("local_term.session_ready", {"session_id": result["session_id"]})
    except Exception:  # noqa: BLE001
        pass
    return result


def _h_allow_get(_p: dict) -> dict:
    """读取本机允许远程打开终端开关"""
    from src.utils.remote_terminal_config import is_remote_terminal_allowed

    return {"allowed": is_remote_terminal_allowed()}


def _h_allow_set(p: dict) -> dict:
    """写入本机开关；关闭时立即断开已有远控会话"""
    from src.services import remote_terminal_service as svc
    from src.utils.remote_terminal_config import set_remote_terminal_allowed

    allowed = bool(p.get("allowed", False))
    value = set_remote_terminal_allowed(allowed)
    if allowed:
        svc.start_host()
    else:
        # 用户要求：关闭后已连接的会话立即断开
        svc.stop_host(notify_server=True)
        svc.start_controller()
    return {"allowed": value}


def _h_session_close(p: dict) -> dict:
    """关闭控制端远程终端标签时，通知服务端关闭对应远端会话"""
    from src.services import remote_terminal_service as svc

    sid = str(p.get("session_id") or "")
    svc.close_controller_local_session(sid)
    return {"ok": True}


def _h_sync(_p: dict) -> dict:
    """登录/恢复后确保远程终端连接已建立（并接线事件发布 + 上报设备在线）"""
    from src.bridge.bridge import publish_event
    from src.services import remote_terminal_api, remote_terminal_service as svc
    from src.utils.remote_terminal_config import is_remote_terminal_allowed
    from src.utils.session import session_manager

    if not session_manager.is_logged_in():
        return {"ok": False}
    svc.set_publisher(publish_event)
    try:
        remote_terminal_api.report_online()
    except Exception:  # noqa: BLE001 - 上报失败不阻断
        pass
    if is_remote_terminal_allowed():
        svc.start_host()
    svc.start_controller()
    return {"ok": True}


def _h_host_sessions(_p: dict) -> dict:
    """本机当前活跃的远控会话（v1.12.0 审查 M7：B 端可见 + 一键断开）"""
    from src.services import remote_terminal_service as svc

    return {"sessions": svc.list_host_sessions()}


def _h_host_session_close(p: dict) -> dict:
    """B 端断开一个活跃的远控会话"""
    from src.services import remote_terminal_service as svc

    return svc.close_host_session_by_remote(str(p.get("session_id") or ""))


def _h_stop(_p: dict) -> dict:
    """登出/退出时停止所有远程终端连接"""
    from src.services import remote_terminal_service as svc

    svc.stop_host(notify_server=False)
    svc.stop_controller()
    return {"ok": True}


HANDLERS: dict[str, dict[str, Callable[[dict], Any]]] = {
    "remote_term": {
        "devices_list": _h_devices_list,
        "open_device": _h_open_device,
        "allow_get": _h_allow_get,
        "allow_set": _h_allow_set,
        "session_close": _h_session_close,
        "sync": _h_sync,
        "stop": _h_stop,
        "host_sessions": _h_host_sessions,
        "host_session_close": _h_host_session_close,
    },
}

#: 不含必须在 GUI 线程执行的方法（终端会话对象在后台线程注册即可）
MAIN_THREAD_METHODS: set[tuple[str, str]] = set()
