"""
v1.12.0 服务端回归测试：
  1. 会话密钥过期 401 携带 `X-JFLove-Session-Expired` 布尔头（§2.1）
  2. 开启 TOTP 后旧令牌全部失效（bump token_version + revoke refresh）(§2.2)
  3. 远程设备登记/列表/离线 + 账号隔离（§2.3）
  4. 远程终端 WebSocket 中继：两条连接（host/controller）完成 open/data/close
"""

from __future__ import annotations

from src.models.database import DB_PATH  # noqa: F401  (确保测试 DB 已重定向)
from src.services import auth_service, remote_terminal_service as relay
from tests.conftest import (
    decrypt_response,
    do_key_exchange,
    encrypted_request,
    login,
)


def _register(client, session, device_id: str, **extra):
    body = {
        "device_id": device_id,
        "name": extra.get("name", "dev-" + device_id),
        "platform": extra.get("platform", "linux"),
        "app_version": extra.get("app_version", "1.12.0"),
        "can_host_terminal": extra.get("can_host_terminal", True),
    }
    return encrypted_request(
        client, session, "POST", "/api/v1/remote/devices/report", body
    )


def test_会话过期401带识别头(client, env):
    """session_key 过期后（已不存于内存）401 必须带 X-JFLove-Session-Expired: 1"""
    s = do_key_exchange(client)
    login(client, s, "alice", "Str0ngAlice@1")
    # 模拟会话密钥过期：从服务端内存删除该 session_id
    auth_service._session_store.pop(s.session_id, None)
    resp = client.post(
        "/api/v1/remote/devices/list",
        json={"nonce": "x", "ciphertext": "y"},
        headers={"X-Session-ID": s.session_id},
    )
    assert resp.status_code == 401
    assert resp.headers.get("X-JFLove-Session-Expired") == "1"
    # 响应体不回显 detail（明文兜底）
    assert resp.json() == {"detail": "请求失败"}


def test_正常失效会话不误报过期头(client, env):
    """没有 X-Session-ID 的 401 不应带该头"""
    resp = client.post("/api/v1/remote/devices/list",
                       json={"nonce": "x", "ciphertext": "y"})
    assert resp.status_code == 401
    assert resp.headers.get("X-JFLove-Session-Expired") is None


def test_开启TOTP后旧令牌全部失效(client, env):
    """已登录用户确认开启 TOTP → 旧 access 立即失效、旧 refresh 续约失败"""
    # 新用户，避免影响共享 env 会话
    admin = env["admin"]
    r = encrypted_request(
        client, admin, "POST", "/api/v1/users",
        {"username": "totp_u", "password": "Str0ngTotp@1"},
    )
    assert r.status_code == 200, r.text

    s = do_key_exchange(client)
    login(client, s, "totp_u", "Str0ngTotp@1")
    old_refresh = s.refresh_token

    setup = decrypt_response(
        s,
        encrypted_request(client, s, "POST", "/api/v1/users/me/totp/setup", {}),
    )
    from src.utils import totp

    code = totp.generate_code(setup["secret_base32"])
    confirm = encrypted_request(
        client, s, "POST", "/api/v1/users/me/totp/confirm",
        {"challenge_token": setup["challenge_token"], "code": code},
    )
    assert confirm.status_code == 200, confirm.text

    # 旧 access 已被吊销：用同一 token 调接口应 401
    r = encrypted_request(client, s, "POST", "/api/v1/remote/devices/list", {})
    assert r.status_code == 401

    # 旧 refresh 已被吊销
    s2 = do_key_exchange(client)
    renew = encrypted_request(
        client, s2, "POST", "/api/v1/auth/renew",
        {"refresh_token": old_refresh},
    )
    assert renew.status_code == 401


def test_设备登记列表与账号隔离(client, env):
    alice, bob = env["alice"], env["bob"]
    r = _register(client, alice, "dev-a1", name="公司电脑", platform="windows")
    assert r.status_code == 200
    decrypt_response(alice, r)

    rows = decrypt_response(
        alice,
        encrypted_request(client, alice, "POST", "/api/v1/remote/devices/list", {}),
    )["devices"]
    assert any(d["device_id"] == "dev-a1" for d in rows)

    # bob 看不到 alice 的设备
    rows_b = decrypt_response(
        bob,
        encrypted_request(client, bob, "POST", "/api/v1/remote/devices/list", {}),
    )["devices"]
    assert all(d["device_id"] != "dev-a1" for d in rows_b)

    # 下线：报告 -> offline
    r = encrypted_request(
        client, alice, "POST", "/api/v1/remote/devices/offline",
        {"device_id": "dev-a1"},
    )
    assert r.status_code == 200
    rows2 = decrypt_response(
        alice,
        encrypted_request(client, alice, "POST", "/api/v1/remote/devices/list", {}),
    )["devices"]
    row = next(d for d in rows2 if d["device_id"] == "dev-a1")
    assert row["last_seen_at"] == ""
    assert row["online"] is False


def test_帧加解密往返():
    key = b"k" * 32
    raw = relay.encode_frame(key, {"type": "data", "b64": "aGVsbG8="})
    assert relay.decode_frame(key, raw) == {"type": "data", "b64": "aGVsbG8="}
    # 密钥不对 / 篡改 → None
    assert relay.decode_frame(b"x" * 32, raw) is None
    assert relay.decode_frame(key, "not-json") is None


def test_设备列表仅返回在线连接(client, env):
    alice_id = env["alice_id"]
    relay.reset_for_tests()
    assert relay.device_list(alice_id) == []
    conn = relay._Conn(ws=object(), user_id=alice_id, device_id="dev-online",
                       role="host", name="在线机", can_host_terminal=True)
    import asyncio

    async def _run():
        await relay.register_conn(conn)
        rows = relay.device_list(alice_id)
        assert [r["device_id"] for r in rows] == ["dev-online"]
        await relay.unregister_conn(conn)

    asyncio.run(_run())


def test_websocket中继_设备在线与打开会话(client, env):
    """两条 WS 连接（host + controller）完成 hello / devices / open / open_ok"""
    import json as _json

    from src.utils.crypto import encrypt as _enc
    from tests.conftest import do_key_exchange as _kex, login as _login

    # 用新的加密会话（WS 的 handshake 需要 X-Session-ID 对应未过期 key）
    s_host = _kex(client)
    _login(client, s_host, "alice", "Str0ngAlice@1")
    s_ctrl = _kex(client)
    _login(client, s_ctrl, "alice", "Str0ngAlice@1")
    relay.reset_for_tests()

    def enc(session, payload):
        return _json.dumps(_enc(session.session_key, _json.dumps(payload).encode()))

    def dec(session, raw):
        from src.utils.crypto import decrypt as _dec
        obj = _json.loads(raw)
        return _json.loads(_dec(session.session_key, obj["nonce"], obj["ciphertext"]))

    with client.websocket_connect(
        "/api/v1/remote/ws", headers={"X-Session-ID": s_host.session_id}
    ) as host_ws:
        host_ws.send_text(enc(s_host, {
            "type": "hello", "token": s_host.token, "device_id": "dev-ws-host",
            "role": "host", "name": "被测机", "platform": "linux",
            "can_host_terminal": True,
        }))
        ack = dec(s_host, host_ws.receive_text())
        assert ack["type"] == "ack" and ack["role"] == "host"
        assert relay.get_conn(env["alice_id"], "dev-ws-host") is not None

        with client.websocket_connect(
            "/api/v1/remote/ws", headers={"X-Session-ID": s_ctrl.session_id}
        ) as ctrl_ws:
            ctrl_ws.send_text(enc(s_ctrl, {
                "type": "hello", "token": s_ctrl.token, "device_id": "dev-ws-ctrl",
                "role": "controller",
            }))
            got = []
            for _ in range(2):
                frame = dec(s_ctrl, ctrl_ws.receive_text())
                got.append(frame["type"])
            assert "ack" in got and "devices" in got, got

            # controller 发起 open
            ctrl_ws.send_text(enc(s_ctrl, {
                "type": "open", "request_id": "req-1", "device_id": "dev-ws-host",
                "cols": 80, "rows": 24,
            }))
            # host 侧应收到 open 帧
            open_frame = None
            for _ in range(3):
                f = dec(s_host, host_ws.receive_text())
                if f.get("type") == "open":
                    open_frame = f
                    break
            assert open_frame is not None
            sid = open_frame["session_id"]
            # host 回传数据 → controller 收到
            host_ws.send_text(enc(s_host, {
                "type": "data", "session_id": sid, "b64": "aGVsbG8=",
            }))
            data_frame = None
            for _ in range(4):
                f = dec(s_ctrl, ctrl_ws.receive_text())
                if f.get("type") == "data":
                    data_frame = f
                    break
            assert data_frame is not None and data_frame["b64"] == "aGVsbG8="

    relay.reset_for_tests()


def test_同device_id的host与controller不互相覆盖(client, env):
    """审查 S1：桌面端同机 host/controller 共用一个 device_id，注册表必须按 role 分桶"""
    import asyncio

    async def _run():
        user_id = env["alice_id"]
        relay.reset_for_tests()
        host = relay._Conn(ws=object(), user_id=user_id, device_id="same-machine",
                           role="host", name="本机", can_host_terminal=True)
        ctrl = relay._Conn(ws=object(), user_id=user_id, device_id="same-machine",
                           role="controller")
        await relay.register_conn(host)
        await relay.register_conn(ctrl)
        ids = [d["device_id"] for d in relay.device_list(user_id)]
        assert ids == ["same-machine"], ids
        assert relay.get_conn(user_id, "same-machine", "host") is host
        assert relay.get_conn(user_id, "same-machine", "controller") is ctrl

    asyncio.run(_run())


def test_跨账号会话帧转发被拒绝(client, env):
    """审查 S2：peer_of 必须校验会话归属（user_id + 参与角色）"""
    import asyncio

    async def _run():
        victim = env["alice_id"]
        attacker = env["bob_id"]
        relay.reset_for_tests()
        v_host = relay._Conn(ws=object(), user_id=victim, device_id="victim-host",
                             role="host")
        v_ctrl = relay._Conn(ws=object(), user_id=victim, device_id="ctrl-X",
                             role="controller")
        a_ctrl = relay._Conn(ws=object(), user_id=attacker, device_id="ctrl-X",
                             role="controller")
        await relay.register_conn(v_host)
        await relay.register_conn(v_ctrl)
        await relay.register_conn(a_ctrl)
        sid = relay.create_session(victim, "ctrl-X", "victim-host")
        # 攻击者（其他账号）用相同 device_id 解析应失败
        assert relay.peer_of(sid, attacker, "ctrl-X", "controller") == ("", None)
        # 受害者自己可以
        peer_id, peer = relay.peer_of(sid, victim, "ctrl-X", "controller")
        assert peer_id == "victim-host" and peer is v_host

    asyncio.run(_run())


def test_关闭允许开关立即会话清理并通知对端(client, env):
    """审查 S4：drop_sessions_for 必须把 close 帧写到对端连接（session_key 存在时）"""
    import asyncio

    class _FakeWS:
        def __init__(self):
            self.sent = []

        async def send_text(self, text):
            self.sent.append(text)

    async def _run():
        user_id = env["alice_id"]
        relay.reset_for_tests()
        key = b"k" * 32
        host = relay._Conn(ws=_FakeWS(), user_id=user_id, device_id="h1", role="host")
        host.session_key = key
        ctrl = relay._Conn(ws=_FakeWS(), user_id=user_id, device_id="c1",
                           role="controller")
        ctrl.session_key = key
        await relay.register_conn(host)
        await relay.register_conn(ctrl)
        relay.create_session(user_id, "c1", "h1")
        await relay.drop_sessions_for(user_id, "h1", "host")
        assert ctrl.ws.sent, "被控端关闭后控制器必须收到 close 帧"
        frame = relay.decode_frame(key, ctrl.ws.sent[-1])
        assert frame and frame["type"] == "close"
        assert relay.stats()["sessions"] == 0

    asyncio.run(_run())


def test_登出吊销后远控WS被关闭(client, env):
    """审查 S3：close_user_connections / 登出后既有远控连接被关闭"""
    import asyncio

    class _FakeWS:
        def __init__(self):
            self.closed = None

        async def close(self, code=1000):
            self.closed = code

        async def send_text(self, text):
            pass

    async def _run():
        relay.reset_for_tests()
        ws = _FakeWS()
        conn = relay._Conn(ws=ws, user_id=777, device_id="d1", role="host")
        await relay.register_conn(conn)
        assert relay.get_conn(777, "d1", "host") is conn
        n = await relay.close_user_connections(777)
        assert n == 1
        assert ws.closed == 4401
        assert relay.get_conn(777, "d1", "host") is None

    asyncio.run(_run())


def test_心跳超时判定保留60秒(client, env):
    """审查 S6：last_seen 超过 60s 判离线（客户端已加每 20s ping 保活）"""
    from src.services import remote_terminal_service as r

    r.reset_for_tests()
    conn = r._Conn(ws=object(), user_id=1, device_id="d", role="host")
    conn.last_seen = __import__("time").monotonic() - 61
    r._conns.setdefault(1, {})[(("d", "host"))] = conn
    assert r.device_list(1) == []
    conn.last_seen = __import__("time").monotonic()
    assert [d["device_id"] for d in r.device_list(1)] == ["d"]
    r.reset_for_tests()


def test_被替换的旧连接被关闭且不能发起会话(client, env):
    """审查 R1：同 (device_id, role) 新连接替换旧连接时必须关闭旧 WS 并置 superseded"""
    import asyncio

    class _FakeWS:
        def __init__(self):
            self.closed = None

        async def close(self, code=1000):
            self.closed = code

        async def send_text(self, text):
            pass

    async def _run():
        user_id = env["alice_id"]
        relay.reset_for_tests()
        old = relay._Conn(ws=_FakeWS(), user_id=user_id, device_id="d1", role="controller")
        new = relay._Conn(ws=_FakeWS(), user_id=user_id, device_id="d1", role="controller")
        await relay.register_conn(old)
        await relay.register_conn(new)
        assert old.superseded is True
        assert old.ws.closed is not None, "被替换的旧连接必须关闭"
        assert relay.is_current_conn(old) is False
        assert relay.is_current_conn(new) is True
        # 旧连接再次 unregister 不得清掉新连接
        assert relay.get_conn(user_id, "d1", "controller") is new
        await relay.unregister_conn(old)
        assert relay.get_conn(user_id, "d1", "controller") is new

    asyncio.run(_run())


def test_审计结束写ended_at(client, env):
    """审查 R2：_finish_session_audit 必须带 user_id，ended_at 真正写入"""
    import asyncio

    async def _run():
        from src.controllers import remote_terminal_controller as ctl
        from src.models import database
        from src.repositories import remote_device_repository as repo

        import aiosqlite

        db = await aiosqlite.connect(database.DB_PATH)
        db.row_factory = aiosqlite.Row
        try:
            row_id = await repo.create_terminal_session(
                db, env["alice_id"], "c1", "h1",
            )
            ctl._audit_rows["s-test"] = (row_id, env["alice_id"])
            await ctl._finish_session_audit("s-test")
            row = await (await db.execute(
                "SELECT ended_at FROM remote_terminal_sessions WHERE id = ?", (row_id,)
            )).fetchone()
            assert row["ended_at"] is not None
        finally:
            await db.close()

    asyncio.run(_run())


def test_被替换旧连接断开不抹新连接在线状态(client, env):
    """审查 N1：旧 host 的 finally 收尾不得把新连接的 last_seen 写成 NULL"""
    import asyncio

    from src.controllers import remote_terminal_controller as ctl

    from src.repositories import remote_device_repository as device_repo

    class _FakeWS:
        def __init__(self):
            self.closed = None

        async def close(self, code=1000):
            self.closed = code

        async def send_text(self, text):
            pass

    async def _run():
        user_id = env["alice_id"]
        relay.reset_for_tests()
        old = relay._Conn(ws=_FakeWS(), user_id=user_id, device_id="d-n1", role="host")
        new = relay._Conn(ws=_FakeWS(), user_id=user_id, device_id="d-n1", role="host")
        await relay.register_conn(old)
        await relay.register_conn(new)
        # 旧连接 finally 走同一收尾；DB last_seen 不能被旧连接抹掉
        import aiosqlite
        from src.models import database

        db = await aiosqlite.connect(database.DB_PATH)
        db.row_factory = aiosqlite.Row
        try:
            await device_repo.upsert_device(db, user_id, "d-n1", name="n1")
            await ctl._ws_touch_host(user_id, "d-n1", new)
            await ctl._finalize_conn(old)
            row = await (await db.execute(
                "SELECT last_seen_at FROM remote_devices WHERE user_id = ? AND device_id = ?",
                (user_id, "d-n1"),
            )).fetchone()
            assert row["last_seen_at"], "旧连接收尾不得清掉新连接的 last_seen_at"
        finally:
            await db.close()
        assert relay.get_conn(user_id, "d-n1", "host") is new

    asyncio.run(_run())


def test_open期间连接锁阻止替换插入_不产生孤儿会话(client, env, monkeypatch):
    """
    审查 N1/N2 结构修复：open 全程持有连接槽位锁 —— 替换连接必须等 open 结束，
    不会出现「open 发了、close 没发」的孤儿 shell；替换后会话被清理并通知 host。
    """
    import asyncio

    class _FakeWS:
        def __init__(self):
            self.sent = []

        async def send_text(self, text):
            self.sent.append(text)

    async def _run():
        from src.controllers import remote_terminal_controller as ctl
        from src.repositories import remote_device_repository as repo

        user_id = env["alice_id"]
        relay.reset_for_tests()
        key = b"k" * 32
        host = relay._Conn(ws=_FakeWS(), user_id=user_id, device_id="h-n2", role="host")
        host.session_key = key
        ctrl = relay._Conn(ws=_FakeWS(), user_id=user_id, device_id="c-n2",
                           role="controller")
        ctrl.session_key = key
        await relay.register_conn(host)
        await relay.register_conn(ctrl)

        entered, release = asyncio.Event(), asyncio.Event()

        async def _slow_create(db, uid, controller, host_id):
            entered.set()
            await release.wait()
            return 1

        monkeypatch.setattr(repo, "create_terminal_session", _slow_create)

        open_task = asyncio.create_task(ctl._handle_open(ctrl, {
            "type": "open", "request_id": "r-n2", "device_id": "h-n2",
            "cols": 80, "rows": 24,
        }))
        await entered.wait()
        new_ctrl = relay._Conn(ws=_FakeWS(), user_id=user_id, device_id="c-n2",
                               role="controller")
        new_ctrl.session_key = key
        replace_task = asyncio.create_task(relay.register_conn(new_ctrl))
        await asyncio.sleep(0.05)
        # 连接锁生效：替换必须等待 open 结束
        assert replace_task.done() is False, "替换不得插入进行中的 open"
        release.set()
        await open_task
        await replace_task
        # open 完成后：会话产生过，替换时被清理并通知 host close
        assert relay.stats()["sessions"] == 0
        assert relay.get_conn(user_id, "c-n2", "controller") is new_ctrl
        host_frames = [relay.decode_frame(key, f) for f in host.ws.sent]
        kinds = [f.get("type") for f in host_frames if f]
        assert kinds == ["open", "close"], kinds

    asyncio.run(_run())


def test_drop_sessions_for_取连接锁不与open并发插入(client, env):
    """审查 R5-1：关闭开关/下线清理必须等 open 结束（取 connection_guard）"""
    import asyncio

    async def _run():
        user_id = env["alice_id"]
        relay.reset_for_tests()
        host = relay._Conn(ws=object(), user_id=user_id, device_id="h-r51", role="host")
        await relay.register_conn(host)
        gate = relay.connection_guard(user_id, "h-r51", "host")
        await gate.acquire()
        task = asyncio.create_task(relay.drop_sessions_for(user_id, "h-r51", "host"))
        await asyncio.sleep(0.05)
        assert task.done() is False, "drop_sessions_for 必须等待连接槽位锁"
        gate.release()
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(_run())


def test_取消open不会泄漏连接锁(client, env):
    """审查 R5-2：等第二把锁时被取消，第一把锁必须释放"""
    import asyncio

    async def _run():
        from src.controllers import remote_terminal_controller as ctl

        user_id = env["alice_id"]
        relay.reset_for_tests()
        ctrl = relay._Conn(ws=object(), user_id=user_id, device_id="c-r52",
                           role="controller")
        await relay.register_conn(ctrl)
        # 占住 host 槽位锁，让 open 卡在第二把锁
        host_gate = relay.connection_guard(user_id, "h-r52", "host")
        await host_gate.acquire()
        task = asyncio.create_task(ctl._handle_open(ctrl, {
            "type": "open", "request_id": "r", "device_id": "h-r52",
        }))
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        # 控制端槽位的锁必须已释放：再拿一次应立即成功
        ctrl_gate = relay.connection_guard(user_id, "c-r52", "controller")
        assert await asyncio.wait_for(ctrl_gate.acquire(), timeout=1) is True
        ctrl_gate.release()
        host_gate.release()

    asyncio.run(_run())


def test_guard表有界(client, env):
    """审查 R5-4：connection_guard 表不能无限增长（超过阈值清掉不活跃槽位）"""
    relay.reset_for_tests()
    for i in range(600):
        relay.connection_guard(999, f"dev-{i}", "host")
    assert len(relay._conn_guards) <= 512 + 1
    relay.reset_for_tests()
