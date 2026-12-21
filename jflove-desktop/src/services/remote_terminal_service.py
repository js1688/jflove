"""
同账号设备远程终端服务（v1.12.0 · 桌面端）

职责：
  - **被控端（host）**：登录后保持到服务端 `/api/v1/remote/ws` 的连接（默认开启，
    设置里可关闭）；收到 `open` 后用 `local_terminal_service.LocalSession`
    启动本机 shell；shell 输出经 WS `data` 帧回传，控制器 `data`/`resize`/`close`
    写回本机会话。
  - **控制端（controller）**：连接同一端点，维护在线设备列表；`open_device()`
    发起 `open`，服务端 `open_ok` 后把该会话注册到 `TerminalHost`（渲染层用
    与现有终端完全一致的本地 WebSocket 连接）；本机 WebSocket 的输入/resize/close
    由桥转发为 WS `data`/`resize`/`close`。
  - 关闭本地「允许远程打开本机终端」开关：立即关闭 host 连接（服务端踢掉该
    设备 -> 断开其参与的全部会话），并通知服务端 `devices/offline`。

安全：
  - WS 帧用当前 `session_manager.session_key` 加密（路线 A，与 REST 同一边界）；
  - 不把终端内容写入日志；只记 device_id / session_id。
"""

from __future__ import annotations

import base64
import threading
import time
import uuid
from typing import Any, Callable

from src.utils.logger import get_logger

logger = get_logger(__name__)

#: 当前 host 连接对象
_host_conn: Any = None
#: 当前 controller 连接对象
_controller_conn: Any = None

#: 在线设备列表（来自 controller WS 的 devices 帧）
_online_devices: list[dict] = []

#: 本机被控会话：session_id → LocalSession
_host_sessions: dict[str, Any] = {}
#: 本机被控会话元数据：session_id → {controller_device_id, name, platform, started_at}
_host_session_meta: dict[str, dict] = {}
#: 控制端本地会话：session_id → {remote_session_id, device_id, ...}
_controller_sessions: dict[str, dict] = {}

#: 事件总线回调（由 bridge 注入，向渲染层推送 device.online/devices_changed）
_publish: Callable[[str, dict], None] | None = None

_lock = threading.RLock()


def set_publisher(fn: Callable[[str, dict], None] | None) -> None:
    """注入事件发布函数（bridge.publish_event）"""
    global _publish
    _publish = fn


def _emit(topic: str, payload: dict) -> None:
    if _publish is not None:
        try:
            _publish(topic, payload)
        except Exception:  # noqa: BLE001 - 事件失败不影响主流程
            pass


def online_devices() -> list[dict]:
    """当前在线设备列表快照"""
    with _lock:
        return [dict(d) for d in _online_devices]


# ── 被控端（host） ────────────────────────────────────


def _host_reset() -> None:
    """清理 host 运行态（测试/停用用）"""
    global _host_conn
    with _lock:
        conn = _host_conn
        _host_conn = None
        sessions = list(_host_sessions.values())
        _host_sessions.clear()
        _host_session_meta.clear()
    if conn is not None:
        try:
            conn.stop()
        except Exception:  # noqa: BLE001
            pass
    for session in sessions:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass


def _on_host_disconnected() -> None:
    """
    被控端 WS 断开（服务端踢下线 / 网络断）：本机 shell 会话已无人控制，
    必须全部关闭，否则会成为孤儿进程（v1.12.0 审查 M7 延伸）。
    """
    with _lock:
        sessions = list(_host_sessions.values())
        _host_sessions.clear()
        _host_session_meta.clear()
    for session in sessions:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass
    _emit("remote_terminal.host_sessions", {"sessions": []})


def _on_host_frame(frame: dict) -> None:
    """处理被控端收到的业务帧"""
    ftype = str(frame.get("type") or "")
    session_id = str(frame.get("session_id") or "")
    if ftype == "open":
        _host_open_session(frame)
        return
    if not session_id:
        return
    session = _host_sessions.get(session_id)
    if session is None:
        return
    try:
        if ftype == "data":
            raw = base64.b64decode(str(frame.get("b64") or ""))
            if raw:
                session.write(raw)
        elif ftype == "resize":
            session.resize(int(frame.get("cols") or 80), int(frame.get("rows") or 24))
        elif ftype == "close":
            _close_host_session(session_id)
    except Exception as exc:  # noqa: BLE001 - 单帧失败不影响会话
        logger.debug("被控端处理帧失败: %s", type(exc).__name__)


def _host_open_session(frame: dict) -> None:
    """被控端收到 open：启动本机 shell 并回传 ready"""
    from src.services import local_terminal_service

    session_id = str(frame.get("session_id") or "")
    if not session_id:
        return
    cols = int(frame.get("cols") or 80)
    rows = int(frame.get("rows") or 24)

    def on_output(data: bytes) -> None:
        conn = _host_conn
        if conn is None:
            return
        conn.send({
            "type": "data",
            "session_id": session_id,
            "b64": base64.b64encode(data).decode("ascii"),
        })

    def on_status(phase: str, _idx: int, message: str) -> None:
        if phase in ("ready", "closed", "failed"):
            conn = _host_conn
            if conn is not None:
                conn.send({
                    "type": "status",
                    "session_id": session_id,
                    "phase": phase,
                    "message": message,
                })
            if phase in ("closed", "failed"):
                _close_host_session(session_id)

    session = local_terminal_service.LocalSession(
        None, cols=cols, rows=rows, on_output=on_output, on_status=on_status,
    )
    with _lock:
        _host_sessions[session_id] = session
        _host_session_meta[session_id] = {
            "session_id": session_id,
            "controller_device_id": str(frame.get("device_id") or ""),
            "name": str(frame.get("name") or ""),
            "platform": str(frame.get("platform") or ""),
            "started_at": time.time(),
        }
    _emit("remote_terminal.host_sessions", {"sessions": list_host_sessions()})

    def run() -> None:
        try:
            session.open()
        except Exception as exc:  # noqa: BLE001 - 启动失败回传错误
            conn = _host_conn
            if conn is not None:
                conn.send({
                    "type": "error",
                    "session_id": session_id,
                    "message": f"本机终端启动失败: {exc}",
                })
            _close_host_session(session_id)

    threading.Thread(target=run, name="remote-term-host-open", daemon=True).start()


def _close_host_session(session_id: str) -> None:
    """关闭一个被控会话（shell 进程清理）"""
    with _lock:
        session = _host_sessions.pop(session_id, None)
        _host_session_meta.pop(session_id, None)
    if session is not None:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass
    _emit("remote_terminal.host_sessions", {"sessions": list_host_sessions()})


def list_host_sessions() -> list[dict]:
    """本机当前活跃的远控会话（审查 M7：B 端可见）"""
    with _lock:
        return [dict(v) for v in _host_session_meta.values()]


def close_host_session_by_remote(session_id: str) -> dict:
    """B 端一键断开某个远控会话（关闭本机 shell + 通知控制端）"""
    if session_id not in _host_sessions:
        return {"ok": False, "message": "会话不存在"}
    _close_host_session(session_id)
    conn = _host_conn
    if conn is not None:
        conn.send({"type": "status", "session_id": session_id,
                   "phase": "closed", "message": "对方已断开"})
    return {"ok": True}


def start_host() -> bool:
    """
    启动被控端连接（默认开启开关时调用；幂等）。

    :returns: True 已启动；False 本机开关关闭
    """
    global _host_conn
    from src.utils.remote_terminal_config import is_remote_terminal_allowed
    from src.utils.remote_terminal_ws import RemoteTerminalConnection

    if not is_remote_terminal_allowed():
        return False
    with _lock:
        if _host_conn is not None and _host_conn.is_connected():
            return True
        conn = RemoteTerminalConnection(
            "host", on_frame=_on_host_frame, on_disconnected=_on_host_disconnected,
        )
        _host_conn = conn
    conn.start()
    return True


def stop_host(*, notify_server: bool = True) -> None:
    """
    停止被控端连接并清理全部被控会话。

    :param notify_server: 是否调用 `devices/offline` 让服务端立即断开该设备
        （关闭本机开关 / 退出登录时必须 True，用户要求「立即断开已连接会话」）
    """
    _host_reset()
    if notify_server:
        try:
            from src.services import remote_terminal_api
            from src.utils.remote_terminal_ws import get_or_create_device_id

            remote_terminal_api.report_offline(get_or_create_device_id())
        except Exception as exc:  # noqa: BLE001 - 通知失败由 WS 断开兜底
            logger.debug("通知服务端设备离线失败: %s", type(exc).__name__)


# ── 控制端（controller） ──────────────────────────────


def _on_controller_frame(frame: dict) -> None:
    """处理控制端收到的业务帧"""
    global _online_devices
    ftype = str(frame.get("type") or "")
    if ftype == "devices":
        with _lock:
            _online_devices = list(frame.get("devices") or [])
        _emit("remote_terminal.devices", {"devices": online_devices()})
        return
    if ftype == "open_ok":
        request_id = str(frame.get("request_id") or "")
        with _lock:
            pending = _pending_opens.pop(request_id, None)
        if pending is not None:
            pending["ok"] = True
            pending["session_id"] = str(frame.get("session_id") or "")
            pending["event"].set()
        return
    if ftype == "open_err":
        request_id = str(frame.get("request_id") or "")
        with _lock:
            pending = _pending_opens.pop(request_id, None)
        if pending is not None:
            pending["ok"] = False
            pending["error"] = str(frame.get("message") or "打开失败")
            pending["event"].set()
        return
    session_id = str(frame.get("session_id") or "")
    if not session_id:
        return
    info = _controller_sessions.get(session_id)
    if info is None:
        return
    if ftype == "data":
        raw = base64.b64decode(str(frame.get("b64") or ""))
        host = info.get("host")
        local_sid = info.get("local_session_id")
        if raw and host is not None and local_sid:
            host.feed(local_sid, raw)
    elif ftype == "status":
        local_sid = info.get("local_session_id")
        phase = str(frame.get("phase") or "")
        msg = str(frame.get("message") or "")
        if local_sid and phase in ("closed", "failed"):
            _end_controller_session(session_id, local_sid, phase, msg)
    elif ftype == "error":
        local_sid = info.get("local_session_id")
        _end_controller_session(
            session_id, str(local_sid or ""), "failed",
            str(frame.get("message") or ""),
        )
    elif ftype == "close":
        local_sid = info.get("local_session_id")
        _close_controller_session(session_id)
        if local_sid:
            _emit("local_term.session_status", {
                "session_id": local_sid, "phase": "closed",
                "message": "对端已断开",
            })


def _notify_controller_close(remote_session_id: str) -> None:
    """向服务端发 close 帧（同一会话只发一次，避免 status/error/close 多路径重复）"""
    with _lock:
        info = _controller_sessions.get(remote_session_id)
        if info is None or info.get("close_sent"):
            return
        info["close_sent"] = True
    conn = _controller_conn
    if conn is not None:
        conn.send({"type": "close", "session_id": remote_session_id})


def _end_controller_session(
    remote_session_id: str, local_session_id: str, phase: str, message: str,
) -> None:
    """
    结束一个控制端会话（审查 v1.12.1 M1/M2/L3）。

    被控端主动结束（status closed/failed）或启动失败（error 帧）时必须：
      1. 终端通道发 exit（画面停更，不留在「已连接」）；
      2. 渲染层按阶段收尾：closed → 关标签；failed → 标签标「已断开」；
      3. 清理 `_controller_sessions` 并通知服务端（让中继 pop 会话 + 写审计 ended_at）。
    """
    info = _controller_sessions.get(remote_session_id)
    if info is None:
        return
    host = info.get("host")
    if host is not None and local_session_id:
        try:
            host.notify_status(local_session_id, phase, message)
        except Exception:  # noqa: BLE001
            pass
    if phase == "closed":
        _emit("local_term.session_status", {
            "session_id": local_session_id, "phase": "closed", "message": message,
        })
    else:
        # 渲染层只对 closed 自动关标签；failed 走 session_failed 把标签标「已断开」
        _emit("local_term.session_failed", {
            "session_id": local_session_id, "message": message or "会话已结束",
        })
    _notify_controller_close(remote_session_id)
    _close_controller_session(remote_session_id)


def start_controller() -> None:
    """启动控制端连接（幂等；登录后调用）"""
    global _controller_conn
    from src.utils.remote_terminal_ws import RemoteTerminalConnection

    with _lock:
        if _controller_conn is not None and _controller_conn.is_connected():
            return
        conn = RemoteTerminalConnection("controller", on_frame=_on_controller_frame)
        _controller_conn = conn
    conn.start()


def stop_controller() -> None:
    """停止控制端连接并清理控制端会话"""
    global _controller_conn
    with _lock:
        conn = _controller_conn
        _controller_conn = None
        sessions = list(_controller_sessions.values())
        _controller_sessions.clear()
    if conn is not None:
        try:
            conn.stop()
        except Exception:  # noqa: BLE001
            pass
    for info in sessions:
        host = info.get("host")
        local_sid = info.get("local_session_id")
        if host is not None and local_sid:
            try:
                host.close_session(local_sid)
            except Exception:  # noqa: BLE001
                pass


#: 等待 open_ok 的请求：request_id → {event, ok, session_id, error}
_pending_opens: dict[str, dict] = {}


def open_device_terminal(
    device_id: str,
    *,
    host: Any,
    cols: int = 80,
    rows: int = 24,
) -> dict:
    """
    控制端打开某设备的远程终端。

    :param device_id: 目标在线设备 ID
    :param host: `TerminalHost` 实例（用于给渲染层建立本地 WS 通道）
    :param cols: 初始列数
    :param rows: 初始行数
    :returns: `{session_id, port, token}`（session_id 是本地会话 ID）
    """
    conn = _controller_conn
    if conn is None or not conn.is_connected():
        raise RuntimeError("远程终端连接尚未就绪")
    request_id = uuid.uuid4().hex
    event = threading.Event()
    pending = {"event": event, "ok": False, "session_id": "", "error": ""}
    with _lock:
        _pending_opens[request_id] = pending
    sent = conn.send({
        "type": "open", "request_id": request_id, "device_id": device_id,
        "cols": cols, "rows": rows,
    })
    if not sent:
        with _lock:
            _pending_opens.pop(request_id, None)
        raise RuntimeError("发送打开请求失败")
    if not event.wait(timeout=20):
        with _lock:
            _pending_opens.pop(request_id, None)
        raise TimeoutError("打开远程终端超时")
    if not pending.get("ok"):
        raise RuntimeError(pending.get("error") or "打开远程终端失败")

    remote_session_id = str(pending.get("session_id") or "")
    local_session_id = uuid.uuid4().hex

    class _RemoteSession:
        """渲染层终端通道背后的会话对象（输入/尺寸/关闭转成 WS 帧）"""

        def __init__(self, remote_id: str, device: str) -> None:
            self.remote_id = remote_id
            self.device_id = device

        def write(self, data: bytes) -> None:
            c = _controller_conn
            if c is not None:
                c.send({
                    "type": "data", "session_id": self.remote_id,
                    "b64": base64.b64encode(data).decode("ascii"),
                })

        def resize(self, cols: int, rows: int) -> None:
            conn_ = _controller_conn
            if conn_ is not None:
                conn_.send({
                    "type": "resize", "session_id": self.remote_id,
                    "cols": int(cols), "rows": int(rows),
                })

        def close(self) -> None:
            _notify_controller_close(self.remote_id)
            _close_controller_session(self.remote_id)

        def nudge_redraw(self) -> None:
            return None

    session = _RemoteSession(remote_session_id, device_id)
    token = host.register(local_session_id, session)
    with _lock:
        _controller_sessions[remote_session_id] = {
            "host": host,
            "local_session_id": local_session_id,
            "device_id": device_id,
        }
    return {
        "session_id": local_session_id,
        "remote_session_id": remote_session_id,
        "port": host.port,
        "token": token,
    }


def _close_controller_session(remote_session_id: str) -> None:
    """清理一个控制端会话"""
    with _lock:
        info = _controller_sessions.pop(remote_session_id, None)
    if info is None:
        return
    host = info.get("host")
    local_sid = info.get("local_session_id")
    if host is not None and local_sid:
        try:
            host.close_session(local_sid)
        except Exception:  # noqa: BLE001
            pass


def close_controller_local_session(local_session_id: str) -> bool:
    """渲染层关闭标签时：按本地会话 ID 找到远端会话并通知关闭"""
    with _lock:
        remote_id = None
        for rid, info in _controller_sessions.items():
            if info.get("local_session_id") == local_session_id:
                remote_id = rid
                break
    if remote_id is None:
        return False
    _notify_controller_close(remote_id)
    _close_controller_session(remote_id)
    return True


def close_controller_local_session_by_remote(remote_session_id: str) -> None:
    """按远端会话 ID 清理本地标签（设备离线事件）"""
    info = _controller_sessions.get(remote_session_id)
    if info is None:
        return
    _close_controller_session(remote_session_id)


def reset_for_tests() -> None:
    """清空内存态（仅测试用）"""
    global _online_devices
    stop_host(notify_server=False)
    stop_controller()
    with _lock:
        _online_devices = []
        _pending_opens.clear()
        _controller_sessions.clear()
        _host_sessions.clear()
