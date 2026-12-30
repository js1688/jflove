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

#: 等待控制端 WS 就绪的超时（秒）：点击在线设备时连接可能正在重连，不能立刻报「未就绪」；
#: 覆盖一次 4400 顶号退避（5s→10s + 最多 1s 抖动）后的重连完成
CONNECT_WAIT_SECONDS = 12.0
#: 控制端打开请求（open → open_ok/open_err）超时（秒）
OPEN_TIMEOUT_SECONDS = 20.0
#: 控制端会话注册前早到帧的缓冲上限（每会话）
_EARLY_FRAME_LIMIT = 256
#: 控制端会话注册前早到帧的缓冲会话数上限（超过淘汰最早插入的会话）
_EARLY_FRAME_MAX_SESSIONS = 64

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
#: 控制端会话注册前提前到达的帧：remote_session_id → [frame, ...]
_pending_frames: dict[str, list[dict]] = {}

#: 事件总线回调（由 bridge 注入，向渲染层推送 device.online/devices_changed）
_publish: Callable[[str, dict], None] | None = None

_lock = threading.RLock()
#: 连接对象生命周期锁（start/stop 串行，避免并发创建多条同 role 连接）
_lifecycle_lock = threading.Lock()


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
    with _lifecycle_lock:
        with _lock:
            conn = _host_conn
            _host_conn = None
            sessions = list(_host_sessions.values())
            _host_sessions.clear()
            _host_session_meta.clear()
        # 与 start_host 同锁域串行，避免 stop 期间又被拉起新连接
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


def _on_host_disconnected(conn: Any = None) -> None:
    """
    被控端 WS 断开（服务端踢下线 / 网络断）：本机 shell 会话已无人控制，
    必须全部关闭，否则会成为孤儿进程（v1.12.0 审查 M7 延伸）。
    """
    if conn is not None and _host_conn is not conn:
        # 已被替换/主动停止的旧连接：不得清空当前连接的会话
        return
    with _lock:
        sessions = list(_host_sessions.values())
        _host_sessions.clear()
        _host_session_meta.clear()
    if not sessions:
        return
    for session in sessions:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass
    _emit("remote_terminal.host_sessions", {"sessions": []})


def _on_host_frame(frame: dict, conn: Any = None) -> None:
    """处理被控端收到的业务帧"""
    if conn is not None and _host_conn is not conn:
        return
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
    with _lifecycle_lock:
        # 严格单例：只要旧连接线程还活着（启动中 / 重连等待中）就复用，
        # 不能按瞬时 is_connected() 判定，否则会创建多条同 role 连接互相顶号。
        if _host_conn is not None and _host_conn.is_alive():
            return True
        if _host_conn is not None:
            try:
                _host_conn.stop()
            except Exception:  # noqa: BLE001
                pass
        conn = RemoteTerminalConnection("host")
        # 回调绑定连接实例：旧连接迟到的断开/帧事件不得清空新连接的会话
        conn.on_frame = lambda frame, _c=conn: _on_host_frame(frame, _c)
        conn.on_disconnected = lambda _c=conn: _on_host_disconnected(_c)
        _host_conn = conn
        # 启动也必须在生命周期锁内完成，避免并发调用在 start 前看到 is_alive=False 重复创建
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


def _on_controller_frame(frame: dict, conn: Any = None) -> None:
    """处理控制端收到的业务帧"""
    global _online_devices
    if conn is not None and _controller_conn is not conn:
        return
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
        else:
            # 超时后才到的 open_ok：会话已无人认领，通知服务端清理远端会话
            session_id = str(frame.get("session_id") or "")
            with _lock:
                known = session_id in _controller_sessions
            if session_id and not known:
                _send_controller_close(session_id)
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
    with _lock:
        info = _controller_sessions.get(session_id)
        flushing = info is not None and info.get("flushing")
        if info is None or flushing:
            # 会话映射尚未注册（open_ok 先到、本地会话后建）：先缓冲，注册后补放，
            # 避免被控端首屏输出/ready/error 帧被丢弃；补放期间新帧同样排队保证顺序。
            if ftype in ("data", "status", "error", "close"):
                buf = _pending_frames.get(session_id)
                if buf is None:
                    if len(_pending_frames) >= _EARLY_FRAME_MAX_SESSIONS:
                        _pending_frames.pop(next(iter(_pending_frames)), None)
                    buf = _pending_frames[session_id] = []
                if len(buf) < _EARLY_FRAME_LIMIT:
                    buf.append(dict(frame))
            return
    _apply_controller_frame(session_id, info, frame)


def _apply_controller_frame(session_id: str, info: dict, frame: dict) -> None:
    """把一帧控制端业务帧应用到已注册的本地会话"""
    ftype = str(frame.get("type") or "")
    if ftype == "data":
        raw = base64.b64decode(str(frame.get("b64") or ""))
        host = info.get("host")
        local_sid = info.get("local_session_id")
        if raw and host is not None and local_sid:
            with _lock:
                if _controller_sessions.get(session_id) is not info:
                    return
            host.feed(local_sid, raw)
    elif ftype == "status":
        local_sid = info.get("local_session_id")
        phase = str(frame.get("phase") or "")
        msg = str(frame.get("message") or "")
        if not local_sid:
            return
        if phase == "ready":
            with _lock:
                if _controller_sessions.get(session_id) is not info:
                    return
                # 被控端 PTY/shell 真正就绪：此时才让渲染层把标签置为「已连接」；
                # 持锁 emit 避免与断连清理交错出「session_failed 之后又 ready」
                _emit("local_term.session_ready", {
                    "session_id": local_sid, "message": msg or "已连接",
                })
        elif phase in ("closed", "failed"):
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


def _send_controller_close(remote_session_id: str) -> None:
    """直接向服务端发 close（无本地会话映射时用：超时后的迟到 open_ok 清理）"""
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
    with _lock:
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

    with _lifecycle_lock:
        if _controller_conn is not None and _controller_conn.is_alive():
            return
        if _controller_conn is not None:
            try:
                _controller_conn.stop()
            except Exception:  # noqa: BLE001
                pass
        conn = RemoteTerminalConnection("controller")
        conn.on_frame = lambda frame, _c=conn: _on_controller_frame(frame, _c)
        conn.on_disconnected = lambda _c=conn: _on_controller_disconnected(_c)
        _controller_conn = conn
        # 启动在锁内完成，避免并发调用在 start 前看到 is_alive=False 重复创建
        conn.start()


def wait_controller_connected(timeout: float = CONNECT_WAIT_SECONDS) -> bool:
    """等待控制端连接就绪（带超时）；连接可能在重连等待期，不能瞬时判定"""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        conn = _controller_conn
        if conn is not None and conn.is_connected():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _fail_pending_opens(message: str) -> None:
    """让所有等待 open_ok 的打开请求立即失败（断连 / 停止控制端时调用）"""
    with _lock:
        pending_list = list(_pending_opens.values())
        _pending_opens.clear()
    for pending in pending_list:
        pending["ok"] = False
        pending["error"] = message
        pending["event"].set()


def _on_controller_disconnected(conn: Any = None) -> None:
    """控制端 WS 断开：未完成打开立即失败、已打开远端标签标记断开（不留假「已连接」）"""
    if conn is not None and _controller_conn is not conn:
        return
    with _lock:
        sessions = list(_controller_sessions.items())
        _controller_sessions.clear()
        _pending_frames.clear()
    _fail_pending_opens("远程终端连接已断开")
    for _remote_sid, info in sessions:
        host = info.get("host")
        local_sid = str(info.get("local_session_id") or "")
        if not local_sid:
            continue
        if host is not None:
            try:
                host.notify_status(local_sid, "failed", "远程终端连接已断开")
            except Exception:  # noqa: BLE001
                pass
            try:
                host.close_session(local_sid)
            except Exception:  # noqa: BLE001
                pass
        _emit("local_term.session_failed", {
            "session_id": local_sid, "message": "远程终端连接已断开",
        })


def stop_controller() -> None:
    """停止控制端连接并清理控制端会话"""
    global _controller_conn
    with _lifecycle_lock:
        with _lock:
            conn = _controller_conn
            _controller_conn = None
            sessions = list(_controller_sessions.values())
            _controller_sessions.clear()
            _pending_frames.clear()
        if conn is not None:
            try:
                conn.stop()
            except Exception:  # noqa: BLE001
                pass
        # 与 start_controller/open_device_terminal 同锁域：只让停止前的在途请求失败
        _fail_pending_opens("远程终端已停止")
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
    # 连接可能处于启动/重连窗口：复用同一连接对象并等待就绪，禁止因这次点击新建连接
    start_controller()
    if not wait_controller_connected(CONNECT_WAIT_SECONDS):
        raise RuntimeError("远程终端连接尚未就绪，请稍后重试")
    conn = _controller_conn
    if conn is None or not conn.is_connected():
        raise RuntimeError("远程终端连接尚未就绪，请稍后重试")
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
    if not event.wait(timeout=OPEN_TIMEOUT_SECONDS):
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
    try:
        with _lock:
            # 注册与断连清理在同一把锁上串行：若本例连接已断开/被替换，
            # 不能再登记「幽灵会话」（标签会永远停在连接中）
            if _controller_conn is not conn or not conn.is_connected():
                raise RuntimeError("远程终端连接已断开")
            _controller_sessions[remote_session_id] = {
                "host": host,
                "local_session_id": local_session_id,
                "device_id": device_id,
                "flushing": True,
            }
        _flush_early_frames(remote_session_id)
        with _lock:
            alive = remote_session_id in _controller_sessions
        if not alive:
            # 早到 close 已在补放阶段结束会话（服务端/被控端已关闭）
            raise RuntimeError("远程终端会话已结束")
    except Exception:
        # 清理已注册的会话/缓冲/服务端会话，避免异常早到帧留下幽灵状态
        _notify_controller_close(remote_session_id)
        _close_controller_session(remote_session_id)
        try:
            host.close_session(local_session_id)
        except Exception:  # noqa: BLE001
            pass
        raise
    return {
        "session_id": local_session_id,
        "remote_session_id": remote_session_id,
        "port": host.port,
        "token": token,
    }


def _flush_early_frames(remote_session_id: str) -> None:
    """按到达顺序补放会话注册前早到的帧（补放期间新帧继续追加到队列尾部）"""
    while True:
        with _lock:
            info = _controller_sessions.get(remote_session_id)
            if info is None:
                _pending_frames.pop(remote_session_id, None)
                return
            buf = _pending_frames.get(remote_session_id)
            if not buf:
                info["flushing"] = False
                _pending_frames.pop(remote_session_id, None)
                return
            frame = buf.pop(0)
        _apply_controller_frame(remote_session_id, info, frame)


def _close_controller_session(remote_session_id: str) -> None:
    """清理一个控制端会话"""
    with _lock:
        info = _controller_sessions.pop(remote_session_id, None)
        _pending_frames.pop(remote_session_id, None)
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
        _pending_frames.clear()
        _host_sessions.clear()
