"""
v1.12.0 桌面端远程终端 / 会话恢复链 回归测试（不联网，不起真实 WS 线程）
"""

from __future__ import annotations


def test_远程终端配置路径与默认值(tmp_path, monkeypatch):
    from src.config import settings
    from src.utils import remote_terminal_config as cfg

    monkeypatch.setattr(settings, "LOCAL_STORAGE_DIR", str(tmp_path))
    assert cfg.load_config() == {cfg.KEY_ALLOW_REMOTE_TERMINAL: True}
    assert cfg.is_remote_terminal_allowed() is True


def test_关闭开关立即停止host并通知服务端(tmp_path, monkeypatch):
    from src.config import settings
    from src.services import remote_terminal_service as svc
    from src.utils import remote_terminal_config as cfg

    monkeypatch.setattr(settings, "LOCAL_STORAGE_DIR", str(tmp_path))
    cfg.set_remote_terminal_allowed(True)
    calls: list[str] = []
    # bridge handler allow_set(False) 必须调用 stop_host（立即断开）
    import src.bridge.remote_terminal as rt
    monkeypatch.setattr(svc, "stop_host", lambda **k: calls.append("stop_host"))
    monkeypatch.setattr(svc, "start_controller", lambda: calls.append("start_controller"))
    rt._h_allow_set({"allowed": False})
    assert "stop_host" in calls
    assert cfg.is_remote_terminal_allowed() is False


def test_在线设备树节点已接入UI():
    import os as _os

    root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
    page = open(_os.path.join(root, "ui/src/pages/remote/RemotePage.tsx"), encoding="utf-8").read()
    assert 'label="在线设备"' in page
    assert "openRemoteTerminal" in page


def test_设备ID持久化与解密失败降级():
    from src.utils.remote_terminal_ws import get_or_create_device_id

    dev = get_or_create_device_id()
    assert dev and len(dev) >= 16
    # 第二次读取同一个 ID（缓存/落盘）
    assert get_or_create_device_id() == dev


def test_encrypt_decrypt_frame_roundtrip():
    from src.utils import remote_terminal_ws as ws
    from src.utils.session import session_manager

    old_key = session_manager.session_key
    try:
        session_manager.session_key = b"k" * 32
        raw = ws._encrypt_frame({"type": "ping"})
        assert ws._decrypt_frame(raw) == {"type": "ping"}
        session_manager.session_key = b"x" * 32
        assert ws._decrypt_frame(raw) is None
    finally:
        session_manager.session_key = old_key


def test_会话过期头被桌面http客户端识别(monkeypatch):
    """v1.12.0：401 + X-JFLove-Session-Expired: 1 → 触发 resync 重发"""
    from src.utils.http_client import HttpClient

    client = HttpClient()

    class _Resp:
        status_code = 401
        headers = {"X-JFLove-Session-Expired": "1"}

        def close(self):
            pass

    calls = {"resync": 0, "send": 0}

    def fake_resync():
        calls["resync"] += 1

    def fake_send():
        calls["send"] += 1
        if calls["send"] == 1:
            return _Resp()
        return _Resp()

    monkeypatch.setattr(client, "_try_resync_ecdh", fake_resync)
    resp = client._send_with_auto_resync(fake_send)
    assert calls["resync"] == 1
    assert resp.status_code == 401  # 第二次仍 401 由上层处理


def test_pending任务取消会置done_event(qapp):
    """审查 S5：取消 pending 任务必须 set done_event，wait_for_task 不能永久阻塞"""
    from src.utils.transfer_manager import TaskStatus, TransferManager, TaskKind, TransferTask

    old = TransferManager.MAX_CONCURRENT
    try:
        TransferManager.MAX_CONCURRENT = 0  # 不调度，让任务停在 pending
        tm = TransferManager()
        tm._tasks["t1"] = TransferTask(
            id="t1", kind=TaskKind.DOWNLOAD, filename="a.bin", disk_id=1,
            rel_path="a.bin", local_path="/tmp/a.bin",
        )
        tm._task_order.append("t1")
        tm.cancel("t1")
        task = tm._tasks["t1"]
        assert task.status == TaskStatus.CANCELLED
        assert task.done_event.is_set() is True
        assert tm.wait_for_task("t1", timeout=0.1) == "cancelled"
    finally:
        TransferManager.MAX_CONCURRENT = old


def test_本机活跃远控会话可列出并断开(monkeypatch):
    """审查 M7：B 端 list_host_sessions / close_host_session_by_remote"""
    from src.services import remote_terminal_service as svc

    class _FakeSession:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    svc.reset_for_tests()
    fake = _FakeSession()
    svc._host_sessions["s1"] = fake
    svc._host_session_meta["s1"] = {
        "session_id": "s1", "controller_device_id": "c1",
        "name": "公司电脑", "platform": "linux", "started_at": 1.0,
    }
    assert [s["session_id"] for s in svc.list_host_sessions()] == ["s1"]
    res = svc.close_host_session_by_remote("s1")
    assert res["ok"] is True
    assert fake.closed is True
    assert svc.list_host_sessions() == []


def test_被控端WS断开时关闭全部本机shell会话():
    """审查：服务端踢下线/断线后，本机 shell 会话必须关闭（不留孤儿进程）"""
    from src.services import remote_terminal_service as svc

    class _FakeSession:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    svc.reset_for_tests()
    a, b = _FakeSession(), _FakeSession()
    with svc._lock:
        svc._host_sessions["s1"] = a
        svc._host_sessions["s2"] = b
        svc._host_session_meta["s1"] = {"session_id": "s1"}
        svc._host_session_meta["s2"] = {"session_id": "s2"}
    svc._on_host_disconnected()
    assert a.closed and b.closed
    assert svc.list_host_sessions() == []


def test_控制器收到status_closed时向渲染层发session_status(monkeypatch):
    """实机联调发现 E1：被控端断开/关开关后控制端标签不关闭 → 必须发 local_term.session_status"""
    from src.services import remote_terminal_service as svc

    class _FakeHost:
        def __init__(self):
            self.notified = []

        def notify_status(self, sid, phase, msg=""):
            self.notified.append((sid, phase, msg))

    host = _FakeHost()
    svc.reset_for_tests()
    events = []
    sent = []
    monkeypatch.setattr(svc, "_emit", lambda topic, payload: events.append((topic, payload)))
    monkeypatch.setattr(svc, "_controller_conn", type("C", (), {
        "send": lambda self, p: sent.append(p),
    })())

    with svc._lock:
        svc._controller_sessions["remote-1"] = {
            "host": host, "local_session_id": "local-1", "device_id": "dev-b",
        }
    svc._on_controller_frame({
        "type": "status", "session_id": "remote-1", "phase": "closed",
        "message": "对方已断开",
    })
    assert host.notified == [("local-1", "closed", "对方已断开")]
    closed = [e for e in events if e[0] == "local_term.session_status"
              and e[1].get("session_id") == "local-1"]
    assert closed and closed[0][1]["phase"] == "closed"
    # 审查 v1.12.1 M1：controller 会话必须清理 + 通知服务端 close（结束审计）
    assert "remote-1" not in svc._controller_sessions
    assert any(f.get("type") == "close" and f.get("session_id") == "remote-1"
               for f in sent), sent


def test_控制器收到error帧时标记会话失败并清理(monkeypatch):
    """审查 v1.12.1 M2：被控端启动失败（error 帧）也要收尾，不能停在「已连接」"""
    from src.services import remote_terminal_service as svc

    class _FakeHost:
        def __init__(self):
            self.notified = []

        def notify_status(self, sid, phase, msg=""):
            self.notified.append((sid, phase, msg))

    host = _FakeHost()
    svc.reset_for_tests()
    events = []
    sent = []
    monkeypatch.setattr(svc, "_emit", lambda topic, payload: events.append((topic, payload)))
    monkeypatch.setattr(svc, "_controller_conn", type("C", (), {
        "send": lambda self, p: sent.append(p),
    })())
    with svc._lock:
        svc._controller_sessions["remote-3"] = {
            "host": host, "local_session_id": "local-3", "device_id": "dev-b",
        }
    svc._on_controller_frame({
        "type": "error", "session_id": "remote-3", "message": "无法启动 shell",
    })
    assert host.notified and host.notified[0][1] == "failed"
    failed = [e for e in events if e[0] == "local_term.session_failed"]
    assert failed and failed[0][1].get("session_id") == "local-3"
    assert "remote-3" not in svc._controller_sessions
    assert any(f.get("type") == "close" for f in sent)


def test_控制器收到close帧时向渲染层发session_status(monkeypatch):
    """实机联调发现 E1：收到 close 帧同样要关闭渲染层标签"""
    from src.services import remote_terminal_service as svc

    class _FakeHost:
        def __init__(self):
            self.closed = []

        def close_session(self, sid):
            self.closed.append(sid)

    host = _FakeHost()
    svc.reset_for_tests()
    events = []
    monkeypatch.setattr(svc, "_emit", lambda topic, payload: events.append((topic, payload)))
    with svc._lock:
        svc._controller_sessions["remote-2"] = {
            "host": host, "local_session_id": "local-2", "device_id": "dev-b",
        }
    svc._on_controller_frame({"type": "close", "session_id": "remote-2"})
    assert host.closed == ["local-2"]
    closed = [e for e in events if e[0] == "local_term.session_status"]
    assert closed and closed[0][1]["phase"] == "closed"


def test_status_closed只发一次close帧(monkeypatch):
    """审查 v1.12.1 复核 N1′：status closed → helper 发一次 + host.close_session 不再发第二次"""
    from src.services import remote_terminal_service as svc

    class _FakeSession:
        def close(self):
            pass

    class _FakeHost:
        def __init__(self):
            self.closed = []

        def notify_status(self, sid, phase, msg=""):
            pass

        def close_session(self, sid):
            # 真实 host.close_session 会调 session.close() → _RemoteSession.close()
            self.closed.append(sid)
            svc._notify_controller_close("remote-9")

    host = _FakeHost()
    svc.reset_for_tests()
    sent = []
    monkeypatch.setattr(svc, "_emit", lambda topic, payload: None)
    monkeypatch.setattr(svc, "_controller_conn", type("C", (), {
        "send": lambda self, p: sent.append(p),
    })())
    with svc._lock:
        svc._controller_sessions["remote-9"] = {
            "host": host, "local_session_id": "local-9", "device_id": "dev-b",
        }
    svc._on_controller_frame({
        "type": "status", "session_id": "remote-9", "phase": "closed",
        "message": "对方已断开",
    })
    closes = [f for f in sent if f.get("type") == "close"]
    assert len(closes) == 1, f"close 帧应只发一次，实际 {len(closes)}"
    assert "remote-9" not in svc._controller_sessions
    svc.reset_for_tests()
