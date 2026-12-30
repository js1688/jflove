"""
v1.12.4 BUG 修复：桌面端同账号远程终端（在线设备）稳定性回归测试

覆盖 2026-12-30 排查确认的根因：
  1. start_host / start_controller 严格单例：启动中/重连等待期调用不得新建连接；
  2. 打开在线设备时等待连接就绪（不在重连窗口内立刻报「尚未就绪」）；
  3. 控制端早到帧（open_ok 之后、本地会话注册之前）缓冲后补放；
  4. 控制端断连：pending open 立即失败、已打开会话标记 failed；
  5. 被控端 PTY 启动前排队输入、启动后补写；
  6. LocalSession.close 结束整个进程组并回收子进程（不留 bash / 僵尸 / reader 线程）；
  7. TerminalHost 无连接时保留待发输出，连接建立后补发（首屏输出不丢）；
  8. 顶部被顶号（close 4400）识别与退避基础判定。
"""

from __future__ import annotations

import base64
import os
import threading
import time

import pytest


class _FakeConn:
    """替代 RemoteTerminalConnection：只记录生命周期与发送帧"""

    instances: list["_FakeConn"] = []

    def __init__(self, role: str, *, on_frame=None, on_connected=None,
                 on_disconnected=None) -> None:
        self.role = role
        self.on_frame = on_frame
        self.on_connected = on_connected
        self.on_disconnected = on_disconnected
        self.alive = True
        self.connected = False
        self.started = 0
        self.stopped = 0
        self.sent: list[dict] = []
        type(self).instances.append(self)

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1
        self.alive = False
        self.connected = False

    def is_alive(self) -> bool:
        return self.alive and not self.stopped

    def is_connected(self) -> bool:
        return self.connected and not self.stopped

    def send(self, payload: dict) -> bool:
        if not self.is_connected():
            return False
        self.sent.append(payload)
        return True


class _FakeTerminalHost:
    """替代 TerminalHost：记录输出与状态通知"""

    def __init__(self) -> None:
        self.port = 0
        self.registered: dict[str, object] = {}
        self.tokens: dict[str, str] = {}
        self.fed: list[tuple[str, bytes]] = []
        self.notified: list[tuple[str, str, str]] = []
        self.closed: list[str] = []

    def register(self, session_id: str, session: object) -> str:
        token = "tok-" + session_id
        self.registered[session_id] = session
        self.tokens[session_id] = token
        return token

    def feed(self, session_id: str, data: bytes) -> None:
        self.fed.append((session_id, bytes(data)))

    def notify_status(self, session_id: str, phase: str, message: str = "") -> None:
        self.notified.append((session_id, phase, message))

    def close_session(self, session_id: str) -> None:
        self.closed.append(session_id)
        self.registered.pop(session_id, None)


@pytest.fixture()
def svc(monkeypatch):
    """隔离的服务层：假连接类 + 清空内存态"""
    from src.services import remote_terminal_service as service
    from src.utils import remote_terminal_ws as ws_mod

    service.reset_for_tests()
    _FakeConn.instances = []
    monkeypatch.setattr(ws_mod, "RemoteTerminalConnection", _FakeConn)
    yield service
    service.reset_for_tests()
    _FakeConn.instances = []


def test_连续start_controller只保留一条连接(svc):
    """启动中/重连等待期重复调用 start_controller 必须复用同一连接对象"""
    svc.start_controller()
    svc.start_controller()
    assert len(_FakeConn.instances) == 1
    conn = _FakeConn.instances[0]
    assert conn.role == "controller"
    assert conn.started == 1
    assert conn.stopped == 0


def test_旧连接线程仍存活时start_host复用不新建(svc, monkeypatch):
    """重连等待期（is_connected=False 但线程仍活）不得新建 host 连接"""
    from src.utils import remote_terminal_config as cfg

    monkeypatch.setattr(cfg, "is_remote_terminal_allowed", lambda: True)
    assert svc.start_host() is True
    assert svc.start_host() is True
    hosts = [c for c in _FakeConn.instances if c.role == "host"]
    assert len(hosts) == 1
    assert hosts[0].started == 1
    assert hosts[0].stopped == 0


def test_旧连接线程已死时start_controller替换并停止旧对象(svc, monkeypatch):
    """连接线程真的退出后才允许新建，且旧对象必须被 stop"""
    svc.start_controller()
    first = _FakeConn.instances[0]
    first.alive = False
    svc.start_controller()
    assert len(_FakeConn.instances) == 2
    assert first.stopped == 1
    assert _FakeConn.instances[1].started == 1


def test_并发start_controller只创建一个连接(svc):
    """生命周期锁内完成创建+start：并发调用不会出现两条同 role 连接（审查 S1）"""
    barrier = threading.Barrier(8)

    def _worker():
        barrier.wait()
        svc.start_controller()

    threads = [threading.Thread(target=_worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert len([c for c in _FakeConn.instances if c.role == "controller"]) == 1


def test_旧连接迟到的断开回调不清空新连接的会话(svc, monkeypatch):
    """连接实例绑定回调：旧连接断连不得清空新连接已建立的会话"""
    svc.start_controller()
    old = _FakeConn.instances[0]
    old.alive = False
    svc.start_controller()
    assert len(_FakeConn.instances) == 2
    new_conn = _FakeConn.instances[1]
    new_conn.connected = True
    with svc._lock:
        svc._controller_sessions["r-new"] = {
            "host": _FakeTerminalHost(), "local_session_id": "l-new", "device_id": "dev",
        }
    # 旧连接迟到的断连回调（带旧实例）必须被忽略
    svc._on_controller_disconnected(old)
    assert "r-new" in svc._controller_sessions
    # 旧连接迟到的帧也必须被忽略
    svc._on_controller_frame({"type": "status", "session_id": "r-new",
                              "phase": "closed", "message": "x"}, old)
    assert "r-new" in svc._controller_sessions


def test_重连窗口内打开在线设备等待就绪后成功(svc):
    """controller 正在重连（is_connected=False）时打开：等待就绪后正常发出 open"""
    svc.start_controller()
    conn = _FakeConn.instances[0]
    host = _FakeTerminalHost()
    result_box: dict = {}

    # 0.25s 后连接就绪（模拟重连 / 首次握手完成）
    def _mark_connected():
        time.sleep(0.25)
        conn.connected = True

    threading.Thread(target=_mark_connected, daemon=True).start()

    # 收到 open 后回 open_ok（模拟服务端）
    def _reply():
        deadline = time.time() + 5
        while time.time() < deadline:
            opens = [f for f in conn.sent if f.get("type") == "open"]
            if opens:
                req = opens[0]["request_id"]
                svc._on_controller_frame({
                    "type": "open_ok", "request_id": req,
                    "session_id": "remote-ok-1", "device_id": "dev-b",
                })
                return
            time.sleep(0.02)

    threading.Thread(target=_reply, daemon=True).start()

    def _open():
        try:
            result_box["result"] = svc.open_device_terminal(
                "dev-b", host=host, cols=80, rows=24,
            )
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = exc

    t = threading.Thread(target=_open, daemon=True)
    t.start()
    t.join(timeout=8)
    assert not t.is_alive(), "open_device_terminal 未在超时内返回"
    assert "error" not in result_box, result_box.get("error")
    result = result_box["result"]
    assert result["remote_session_id"] == "remote-ok-1"
    assert result["session_id"] in host.registered
    assert len([f for f in conn.sent if f.get("type") == "open"]) == 1


def test_打开遇到控制端断连立即失败(svc):
    """open 发出后控制端断开：pending open 立即失败，不干等 20s"""
    svc.start_controller()
    conn = _FakeConn.instances[0]
    conn.connected = True
    host = _FakeTerminalHost()
    result_box: dict = {}

    def _drop():
        deadline = time.time() + 5
        while time.time() < deadline:
            if any(f.get("type") == "open" for f in conn.sent):
                conn.connected = False
                svc._on_controller_disconnected()
                return
            time.sleep(0.02)

    threading.Thread(target=_drop, daemon=True).start()

    def _open():
        try:
            svc.open_device_terminal("dev-b", host=host)
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = exc

    t0 = time.monotonic()
    t = threading.Thread(target=_open, daemon=True)
    t.start()
    t.join(timeout=5)
    elapsed = time.monotonic() - t0
    assert not t.is_alive()
    assert isinstance(result_box.get("error"), RuntimeError)
    assert "断开" in str(result_box["error"])
    assert elapsed < 3.0, f"断连后仍等待了 {elapsed:.2f}s"


def test_stop_controller立即唤醒等待中的打开请求(svc):
    """登出/停止控制端时，在途 open 请求必须立即失败，不等 20s 超时（审查 M3）"""
    svc.start_controller()
    conn = _FakeConn.instances[0]
    conn.connected = True
    host = _FakeTerminalHost()
    result_box: dict = {}

    def _stop():
        deadline = time.time() + 5
        while time.time() < deadline:
            if any(f.get("type") == "open" for f in conn.sent):
                svc.stop_controller()
                return
            time.sleep(0.02)

    threading.Thread(target=_stop, daemon=True).start()

    def _open():
        try:
            svc.open_device_terminal("dev-b", host=host)
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = exc

    t0 = time.monotonic()
    t = threading.Thread(target=_open, daemon=True)
    t.start()
    t.join(timeout=5)
    elapsed = time.monotonic() - t0
    assert not t.is_alive()
    assert isinstance(result_box.get("error"), RuntimeError)
    assert elapsed < 3.0, f"停止控制端后仍等待了 {elapsed:.2f}s"


def test_早到帧在会话注册后补放(svc):
    """open_ok 之后、本地会话注册之前到达的 data 帧不能丢"""
    svc.start_controller()
    conn = _FakeConn.instances[0]
    conn.connected = True
    host = _FakeTerminalHost()
    payload = base64.b64encode(b"EARLY_PROMPT").decode()

    # 先缓存一帧早到的 data（模拟被控端在控制端建会话前就吐出首屏）
    svc._on_controller_frame({
        "type": "data", "session_id": "remote-early-1", "b64": payload,
    })

    result_box: dict = {}

    def _reply():
        deadline = time.time() + 5
        while time.time() < deadline:
            opens = [f for f in conn.sent if f.get("type") == "open"]
            if opens:
                req = opens[0]["request_id"]
                svc._on_controller_frame({
                    "type": "open_ok", "request_id": req,
                    "session_id": "remote-early-1", "device_id": "dev-b",
                })
                return
            time.sleep(0.02)

    threading.Thread(target=_reply, daemon=True).start()

    def _open():
        try:
            result_box["result"] = svc.open_device_terminal("dev-b", host=host)
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = exc

    t = threading.Thread(target=_open, daemon=True)
    t.start()
    t.join(timeout=8)
    assert not t.is_alive()
    assert "error" not in result_box, result_box.get("error")
    local_sid = result_box["result"]["session_id"]
    assert host.fed == [(local_sid, b"EARLY_PROMPT")], host.fed


def test_早到close帧结束会话并拒绝打开(svc):
    """open_ok 与本地注册之间到达的 close 帧必须缓冲并在注册时结束会话（第二轮复核 M4 残留）"""
    svc.start_controller()
    conn = _FakeConn.instances[0]
    conn.connected = True
    host = _FakeTerminalHost()
    result_box: dict = {}

    # 先缓存一帧早到的 close（服务端在被控端断开/被替换时会立即发 close）
    svc._on_controller_frame({"type": "close", "session_id": "remote-early-close-1"})

    def _reply():
        deadline = time.time() + 5
        while time.time() < deadline:
            opens = [f for f in conn.sent if f.get("type") == "open"]
            if opens:
                req = opens[0]["request_id"]
                svc._on_controller_frame({
                    "type": "open_ok", "request_id": req,
                    "session_id": "remote-early-close-1", "device_id": "dev-b",
                })
                return
            time.sleep(0.02)

    threading.Thread(target=_reply, daemon=True).start()

    def _open():
        try:
            result_box["result"] = svc.open_device_terminal("dev-b", host=host)
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = exc

    t = threading.Thread(target=_open, daemon=True)
    t.start()
    t.join(timeout=8)
    assert not t.is_alive()
    assert isinstance(result_box.get("error"), RuntimeError)
    assert "已结束" in str(result_box["error"])
    assert svc._controller_sessions == {}
    assert svc._pending_frames == {}
    assert host.registered == {}


def test_补放坏帧会清理会话与缓冲(svc):
    """早到帧损坏（base64 非法）导致补放异常时必须完整清理，不留幽灵会话（第二轮复核轻微 5）"""
    svc.start_controller()
    conn = _FakeConn.instances[0]
    conn.connected = True
    host = _FakeTerminalHost()
    result_box: dict = {}
    svc._on_controller_frame({
        "type": "data", "session_id": "remote-bad-1", "b64": "!!!not-base64!!!",
    })

    def _reply():
        deadline = time.time() + 5
        while time.time() < deadline:
            opens = [f for f in conn.sent if f.get("type") == "open"]
            if opens:
                req = opens[0]["request_id"]
                svc._on_controller_frame({
                    "type": "open_ok", "request_id": req,
                    "session_id": "remote-bad-1", "device_id": "dev-b",
                })
                return
            time.sleep(0.02)

    threading.Thread(target=_reply, daemon=True).start()

    def _open():
        try:
            result_box["result"] = svc.open_device_terminal("dev-b", host=host)
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = exc

    t = threading.Thread(target=_open, daemon=True)
    t.start()
    t.join(timeout=8)
    assert not t.is_alive()
    assert "error" in result_box
    assert svc._controller_sessions == {}
    assert svc._pending_frames == {}
    assert host.registered == {}


def test_断连后不再注册幽灵会话(svc):
    """open_ok 与本地注册之间发生断连：注册校验失败并清理已注册的宿主会话（审查 M2）"""
    svc.start_controller()
    conn = _FakeConn.instances[0]
    conn.connected = True
    host = _FakeTerminalHost()
    result_box: dict = {}
    dropped = threading.Event()

    def _reply_then_drop():
        deadline = time.time() + 5
        while time.time() < deadline:
            opens = [f for f in conn.sent if f.get("type") == "open"]
            if opens:
                req = opens[0]["request_id"]
                # 先让打开线程收到成功，再在它注册前断连
                svc._on_controller_frame({
                    "type": "open_ok", "request_id": req,
                    "session_id": "remote-race-1", "device_id": "dev-b",
                })
                # 让打开线程走一步（可能已注册或尚未），随后断连
                time.sleep(0.001)
                conn.connected = False
                svc._on_controller_disconnected(conn)
                dropped.set()
                return
            time.sleep(0.02)

    threading.Thread(target=_reply_then_drop, daemon=True).start()

    def _open():
        try:
            result_box["result"] = svc.open_device_terminal("dev-b", host=host)
        except Exception as exc:  # noqa: BLE001
            result_box["error"] = exc

    t = threading.Thread(target=_open, daemon=True)
    t.start()
    t.join(timeout=8)
    assert dropped.wait(2.0), "断连回调未执行"
    assert not t.is_alive()
    if "result" in result_box:
        # 若注册刚好在断连之前完成：断连清理必须已经把会话移除且宿主会话被关闭
        assert svc._controller_sessions == {}
        assert host.registered == {}
    else:
        # 注册校验拦住：必须报连接断开，且不留下会话/宿主通道
        assert isinstance(result_box.get("error"), RuntimeError)
        assert "断开" in str(result_box["error"])
        assert svc._controller_sessions == {}
        assert host.registered == {}


def test_控制端status_ready发出就绪事件(svc, monkeypatch):
    """被控端 PTY 就绪（status ready）后才发 local_term.session_ready"""
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(svc, "_emit", lambda topic, payload: events.append((topic, payload)))
    host = _FakeTerminalHost()
    with svc._lock:
        svc._controller_sessions["r-ready"] = {
            "host": host, "local_session_id": "local-ready", "device_id": "dev-b",
        }
    svc._on_controller_frame({
        "type": "status", "session_id": "r-ready", "phase": "ready",
        "message": "已打开",
    })
    ready = [e for e in events if e[0] == "local_term.session_ready"]
    assert ready and ready[0][1]["session_id"] == "local-ready"
    assert "r-ready" in svc._controller_sessions  # ready 不结束会话


def test_控制端断连时已打开会话标记失败(svc, monkeypatch):
    """controller 断开后，已打开的远端标签不能继续显示「已连接」"""
    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(svc, "_emit", lambda topic, payload: events.append((topic, payload)))
    host = _FakeTerminalHost()
    with svc._lock:
        svc._controller_sessions["r-drop"] = {
            "host": host, "local_session_id": "local-drop", "device_id": "dev-b",
        }
    svc._on_controller_disconnected()
    assert svc._controller_sessions == {}
    assert ("local-drop", "failed", "远程终端连接已断开") in host.notified
    assert "local-drop" in host.closed
    failed = [e for e in events if e[0] == "local_term.session_failed"]
    assert failed and failed[0][1]["session_id"] == "local-drop"
    assert "断开" in failed[0][1]["message"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY 才有的行为")
def test_关闭远程终端后LocalSession无残留shell与僵尸(tmp_path):
    """关闭会话必须结束交互式 bash 并 wait 回收，reader 线程也要退出"""
    from src.services.local_terminal_service import LocalSession

    session = LocalSession({
        "shell_path": "/bin/bash", "args": "--noprofile --norc", "cwd": str(tmp_path),
    })
    phases: list[str] = []
    session.on_status = lambda phase, _i, _m: phases.append(phase)
    session.open()
    try:
        assert session._proc is not None
        pid = session._proc.pid
        time.sleep(0.2)
        assert session._proc.poll() is None
        session.close()
        deadline = time.time() + 3
        while time.time() < deadline and session._proc.poll() is None:
            time.sleep(0.05)
        assert session._proc.poll() is not None, f"bash pid={pid} 未退出"
        if session._reader is not None:
            session._reader.join(timeout=2)
            assert not session._reader.is_alive(), "reader 线程未退出"
        assert phases.count("closed") == 1, phases
    finally:
        session.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY 才有的行为")
def test_LocalSession_启动前输入排队就绪后执行(tmp_path):
    """PTY 尚未启动时收到的输入不能丢，启动后补写并执行"""
    from src.services.local_terminal_service import LocalSession

    chunks: list[bytes] = []
    session = LocalSession({
        "shell_path": "/bin/sh", "cwd": str(tmp_path),
    }, on_output=lambda data: chunks.append(data))
    # open() 之前写入（等价于被控端收到 open 后、PTY 起来前控制端已开始敲字）
    session.write(b"echo PRE_OPEN_OK\n")
    session.open()
    try:
        deadline = time.time() + 5
        while time.time() < deadline:
            if b"PRE_OPEN_OK" in b"".join(chunks):
                break
            time.sleep(0.05)
        assert b"PRE_OPEN_OK" in b"".join(chunks), b"".join(chunks)[-200:]
    finally:
        session.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY 才有的行为")
def test_LocalSession_先关闭再open不再启动shell(tmp_path):
    """被控端 open 线程尚未跑起来就被关闭：不得再创建 shell（审查 M8）"""
    from src.services.local_terminal_service import LocalSession

    session = LocalSession({"shell_path": "/bin/sh", "cwd": str(tmp_path)})
    session.close()
    session.open()
    assert session._proc is None
    assert session._reader is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX PTY 才有的行为")
def test_LocalSession_启动前排队输入有上限(tmp_path):
    """PTY 未就绪时大量粘贴输入不能无限累积（第二轮复核 M8 残留）"""
    from src.services import local_terminal_service as lts

    session = lts.LocalSession({"shell_path": "/bin/sh", "cwd": str(tmp_path)})
    try:
        payload = b"x" * (lts.PENDING_INPUT_LIMIT + 4096) + b"TAIL"
        session.write(payload)
        assert len(session._pending_input) == lts.PENDING_INPUT_LIMIT
        assert bytes(session._pending_input).endswith(b"TAIL")
    finally:
        session.close()


def test_TerminalHost无连接时保留输出待新连接补发(qapp):
    """渲染层尚未连上时，终端首屏输出必须保留到新连接建立后再发"""

    class _Sock:
        def __init__(self) -> None:
            self.binary: list[bytes] = []

        def sendBinaryMessage(self, payload) -> None:  # noqa: N802 - 对齐 Qt 命名
            self.binary.append(bytes(payload))

    from src.components.terminal_host import TerminalHost

    host = TerminalHost()
    try:
        host.register("s-early", object())
        host.feed("s-early", b"FIRST_SCREEN")
        host._flush_pending()
        assert bytes(host._pending.get("s-early") or b"") == b"FIRST_SCREEN"
        sock = _Sock()
        host._sockets["s-early"] = sock
        host._flush_session("s-early")
        assert sock.binary == [b"FIRST_SCREEN"]
        assert not host._pending.get("s-early")
        # 会话关闭后迟到的输出不再重建 pending
        host.close_session("s-early")
        host.feed("s-early", b"LATE")
        host._flush_pending()
        assert "s-early" not in host._pending
    finally:
        host.shutdown()


def test_TerminalHost无连接缓冲有上限(qapp):
    """渲染层长时间连不上时待发缓冲不能无限增长（审查 M9）"""
    from src.components import terminal_host as th

    host = th.TerminalHost()
    try:
        host.register("s-limit", object())
        chunk = b"x" * (th.PENDING_LIMIT_BYTES // 2)
        host.feed("s-limit", chunk)
        host.feed("s-limit", chunk)
        host.feed("s-limit", b"TAIL")
        host._flush_pending()
        pending = host._pending.get("s-limit") or bytearray()
        assert len(pending) <= th.PENDING_LIMIT_BYTES
        assert bytes(pending).endswith(b"TAIL")
    finally:
        host.shutdown()


def test_TerminalHost旧socket断开不清新socket(qapp):
    """同一会话重连后，旧 socket 的迟到 disconnected 不得把新 socket 清掉（审查 M9）"""
    from src.components.terminal_host import TerminalHost

    host = TerminalHost()
    try:
        host.register("s-reconn", object())

        class _Sock:
            def close(self) -> None:
                pass

        old_sock, new_sock = _Sock(), _Sock()
        host._sockets["s-reconn"] = new_sock
        host._on_disconnected("s-reconn", old_sock)
        assert host._sockets.get("s-reconn") is new_sock
        host._on_disconnected("s-reconn", new_sock)
        assert "s-reconn" not in host._sockets
    finally:
        host.shutdown()


def test_服务端顶号关闭码识别():
    """close 4400（同槽位被替换）才按顶号退避"""
    from src.utils.remote_terminal_ws import _is_superseded

    class _Close:
        def __init__(self, code: int) -> None:
            self.code = code

    class _Exc(Exception):
        def __init__(self, code: int | None) -> None:
            self.rcvd = _Close(code) if code is not None else None

    assert _is_superseded(_Exc(4400)) is True
    assert _is_superseded(_Exc(1000)) is False
    assert _is_superseded(_Exc(None)) is False
    assert _is_superseded(RuntimeError("x")) is False


def test_被顶号退避递增且稳定后复位():
    """4400 顶号指数退避到 60s 封顶；普通断线复位 5s；稳定 ≥30s 后顶号从 10s 起步（M10）"""
    from src.utils.remote_terminal_ws import (
        MAX_RECONNECT_SECONDS,
        RECONNECT_SECONDS,
        STABLE_CONNECTION_SECONDS,
        _next_backoff,
    )

    b = RECONNECT_SECONDS
    seq = []
    for _ in range(5):
        b = _next_backoff(b, True, 0.0)
        seq.append(b)
    assert seq == [10.0, 20.0, 40.0, 60.0, MAX_RECONNECT_SECONDS], seq
    assert _next_backoff(60.0, False, 0.0) == RECONNECT_SECONDS
    assert _next_backoff(60.0, True, STABLE_CONNECTION_SECONDS) == 10.0
