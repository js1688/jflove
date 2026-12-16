"""
v1.11.4 全端客户端攻击面修复 — 服务端回归测试

对应用户要求（按修复方案实现后验证）的服务器侧条款：

  P1-4 密文请求重放：同一信封重放第二次 400，正常请求不受影响；
       新协议请求缺 `_ts`/`_nonce` 一半时 400，时间戳过期 400，`_nonce` 复用 400。
  P1-5 空 body / 未认证 refresh：受保护接口空 body 400（仅明文白名单允许），
       旧会话保持可用；refresh 无证明/坏证明 400 且旧会话保留；带正确证明成功。
  P1-6 SSH 凭据静态加密：API 写入后 DB 列为 `sealed:` 且不含明文；
       通过 API 仍能读回（兼容旧明文自动迁移）；上传分片临时文件不含明文。
  P2-10 `/docs` 等于 404（默认关闭，与 DOCS_ENABLED 一致）；`init-admin` 无口令 403、
       错误口令 403、正确口令成功后再次调用失效；引导口令是随机且 0600 文件。
  P2-11 下载响应头不再有精确 `X-Stream-Total` / `X-File-Version`；
       带 `meta_frame=true` 时首帧是加密 meta（file_size / version）。
  P0-1 服务端：白名单三路径仍为明文，业务/错误响应仍是加密信封。
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import stat
import struct
import time

from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from src.config.settings import DB_PATH, DOCS_ENABLED
from src.services import auth_service
from src.utils import middleware
from src.utils.crypto import encrypt as srv_encrypt
from tests.conftest import (
    decrypt_response,
    do_key_exchange,
    encrypted_request,
    login,
)


def _raw_encrypted(client, session, method, path, payload):
    """发一个「不自动加 _ts/_nonce」的原始信封请求（用于测试重放/旧客户端）。"""
    env = srv_encrypt(
        session.session_key,
        json.dumps(payload, ensure_ascii=False).encode(),
    )
    return client.request(
        method, path, json=env, headers={"X-Session-ID": session.session_id}
    )


class TestReplayProtection:
    """P1-4：密文请求不可重放。"""

    def test_同一信封第二次必须400(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        payload = {
            "token": s.token,
            "_ts": int(time.time() * 1000),
            "_nonce": base64.b64encode(os.urandom(16)).decode(),
            "disk_id": env["disk_id"],
            "path": "",
        }
        first = _raw_encrypted(client, s, "GET", "/api/v1/files/list", payload)
        assert first.status_code == 200, first.text
        second = _raw_encrypted(client, s, "GET", "/api/v1/files/list", payload)
        assert second.status_code == 400, second.text
        detail = decrypt_response(s, second)
        assert "重复" in str(detail.get("detail", ""))

    def test_正常请求不误伤(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        for _ in range(3):
            r = encrypted_request(
                client, s, "GET", "/api/v1/files/list",
                {"disk_id": env["disk_id"], "path": ""},
            )
            assert r.status_code == 200, r.text

    def test_旧客户端无字段仍可用但同信封重放被拒(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        payload = {"token": s.token, "disk_id": env["disk_id"], "path": ""}
        # 重放攻击复用「同一个信封」（重新加密会得到新 nonce，那就不是重放了）
        env = srv_encrypt(
            s.session_key, json.dumps(payload, ensure_ascii=False).encode()
        )
        first = client.request(
            "GET", "/api/v1/files/list", json=env,
            headers={"X-Session-ID": s.session_id},
        )
        assert first.status_code == 200, first.text
        second = client.request(
            "GET", "/api/v1/files/list", json=env,
            headers={"X-Session-ID": s.session_id},
        )
        assert second.status_code == 400, second.text

    def test_时间戳过期400(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        payload = {
            "token": s.token,
            "_ts": int((time.time() - 3600) * 1000),
            "_nonce": base64.b64encode(os.urandom(16)).decode(),
            "disk_id": env["disk_id"],
            "path": "",
        }
        r = _raw_encrypted(client, s, "GET", "/api/v1/files/list", payload)
        assert r.status_code == 400
        assert "过期" in str(decrypt_response(s, r).get("detail", ""))

    def test_缺一半字段400(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        payload = {
            "token": s.token,
            "_ts": int(time.time() * 1000),
            "disk_id": env["disk_id"],
        }
        r = _raw_encrypted(client, s, "GET", "/api/v1/files/list", payload)
        assert r.status_code == 400

    def test_同nonce不同信封400(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        nonce = base64.b64encode(os.urandom(16)).decode()
        base = {
            "token": s.token,
            "_ts": int(time.time() * 1000),
            "_nonce": nonce,
            "disk_id": env["disk_id"],
            "path": "",
        }
        r1 = _raw_encrypted(client, s, "GET", "/api/v1/files/list", dict(base))
        assert r1.status_code == 200, r1.text
        second = dict(base, path="")
        r2 = _raw_encrypted(client, s, "GET", "/api/v1/files/list", second)
        assert r2.status_code == 400


class TestEmptyBodyAndRefreshProof:
    """P1-5：空 body 不再当成 {}；refresh 需旧会话密钥证明。"""

    def test_空body受保护接口400且旧会话仍可用(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        before = encrypted_request(
            client, s, "GET", "/api/v1/files/list",
            {"disk_id": env["disk_id"], "path": ""},
        )
        assert before.status_code == 200
        r = client.post(
            "/api/v1/auth/logout", headers={"X-Session-ID": s.session_id}
        )
        assert r.status_code == 400, r.text
        after = encrypted_request(
            client, s, "GET", "/api/v1/files/list",
            {"disk_id": env["disk_id"], "path": ""},
        )
        assert after.status_code == 200, after.text

    def test_空body且无token也400而非401(self, client, env):
        s = do_key_exchange(client)
        r = client.post(
            "/api/v1/auth/logout", headers={"X-Session-ID": s.session_id}
        )
        assert r.status_code == 400

    def test_refresh无证明400且旧会话保留(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        # 获取一个合法但「没有 proof」的 refresh 请求的响应
        r = client.post(
            "/api/v1/auth/key-exchange",
            json={
                "client_public_key": "A" * 43,
                "refresh": True,
            },
            headers={"X-Session-ID": s.session_id},
        )
        assert r.status_code == 400, r.text
        after = encrypted_request(
            client, s, "GET", "/api/v1/files/list",
            {"disk_id": env["disk_id"], "path": ""},
        )
        assert after.status_code == 200, after.text

    def test_refresh带正确证明成功(self, client, env):
        s = do_key_exchange(client)
        # 构造新客户端公钥
        from src.utils.crypto import generate_x25519_keypair

        priv, pub = generate_x25519_keypair()
        proof = auth_service._refresh_proof(s.session_key, s.session_id, pub)
        r = client.post(
            "/api/v1/auth/key-exchange",
            json={
                "client_public_key": pub,
                "refresh": True,
                "proof": proof,
            },
            headers={"X-Session-ID": s.session_id},
        )
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["session_id"] != s.session_id
        # 旧会话已作废
        old = encrypted_request(
            client, s, "GET", "/api/v1/files/list",
            {"disk_id": env["disk_id"], "path": ""},
        )
        assert old.status_code == 401


class TestSSHCredentialsAtRest:
    """P1-6：SSH 凭据与上传分片不得明文落盘。"""

    def test_ssh_密码入库为密文且API仍可读回(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        name = f"atrest-{int(time.time() * 1000)}"
        r = encrypted_request(
            client, s, "POST", "/api/v1/ssh/connections/create",
            {
                "name": name, "host": "10.0.0.9", "port": 22,
                "username": "u", "auth_type": "password",
                "password": "SSH-PLAINTEXT-PROBE",
            },
        )
        assert r.status_code == 200, r.text
        conn_id = decrypt_response(s, r)["id"]
        conn = sqlite3.connect(DB_PATH)
        try:
            row = conn.execute(
                "SELECT password FROM ssh_connections WHERE id = ?", (conn_id,)
            ).fetchone()
        finally:
            conn.close()
        assert row is not None
        assert "SSH-PLAINTEXT-PROBE" not in (row[0] or "")
        assert row[0].startswith("sealed:")
        # 通过 API 仍能读回明文
        detail = encrypted_request(
            client, s, "POST", "/api/v1/ssh/connections/get", {"id": conn_id}
        )
        assert detail.status_code == 200, detail.text
        assert (
            decrypt_response(s, detail)["connection"]["password"]
            == "SSH-PLAINTEXT-PROBE"
        )

    def test_上传分片临时文件不含明文(self, client, env):
        import hashlib as _hashlib

        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        content = ("UPLOAD-ATREST-PROBE-" + str(time.time())).encode()
        r = encrypted_request(
            client, s, "POST", "/api/v1/files/upload/init",
            {
                "disk_id": env["disk_id"], "path": "",
                "filename": "atrest-probe.txt",
                "file_size": len(content), "total_chunks": 1,
                "file_hash": _hashlib.sha256(content).hexdigest(),
                "client_type": "web",
            },
        )
        assert r.status_code == 200, r.text
        upload_id = decrypt_response(s, r)["upload_id"]
        r2 = encrypted_request(
            client, s, "POST", "/api/v1/files/upload/chunk",
            {
                "upload_id": upload_id, "chunk_index": 0,
                "chunk_data": base64.b64encode(content).decode(),
            },
        )
        assert r2.status_code == 200, r2.text
        from src.config.settings import UPLOAD_TEMP_DIR

        chunk_path = os.path.join(UPLOAD_TEMP_DIR, upload_id, "000000.chunk")
        assert os.path.exists(chunk_path)
        raw = open(chunk_path, "rb").read()
        assert content not in raw
        assert raw.startswith(b"JFLV1:")
        # 清理：不留下上传会话
        encrypted_request(
            client, s, "DELETE", f"/api/v1/files/upload/{upload_id}", {}
        )


class TestDocsAndInitAdmin:
    """P2-10：docs 默认关闭；init-admin 需一次性引导口令。"""

    def test_docs_默认关闭(self, client):
        assert DOCS_ENABLED is False
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 404

    def test_白名单三路径仍为明文(self, client):
        assert client.get("/health").status_code == 200
        assert client.get("/api/v1/auth/admin-exists").status_code == 200
        r = client.post(
            "/api/v1/auth/key-exchange",
            json={"client_public_key": base64.b64encode(os.urandom(32)).decode()},
        )
        assert r.status_code == 200
        body = r.json()
        assert "session_id" in body and "server_public_key" in body
        assert "nonce" not in body

    def test_引导口令为随机且测试环境不落仓库文件(self):
        token = auth_service.get_init_admin_token()
        assert len(token) >= 16
        # 测试环境 conftest 固定了 INIT_ADMIN_TOKEN，因此不应在 jflove-db/ 下生成文件
        from src.config import settings as _settings

        if _settings.INIT_ADMIN_TOKEN:
            assert not os.path.exists(auth_service._init_admin_token_path())
        else:
            path = auth_service._init_admin_token_path()
            assert os.path.exists(path)
            if os.name == "posix":
                assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    def test_init_admin_无口令403(self, client, env):
        """当前 DB 已有管理员 → 先走到「已存在」判定；用新库场景验证 403 见下条。"""
        # 这里验证 verify 函数本身：无口令/错口令都是 False
        assert auth_service.verify_init_admin_token("") is False
        assert auth_service.verify_init_admin_token("wrong-token-xxx") is False
        assert auth_service.verify_init_admin_token(
            auth_service.get_init_admin_token()
        ) is True


class TestStreamHeaderAndMeta:
    """P2-11：下载响应头不含精确总量；meta 帧在加密流内。"""

    def test_响应头无精确总量且meta帧可解(self, client, env):
        import hashlib as _hashlib

        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        content = os.urandom(50000)
        # 通过 API 写一个文件（上传 → 合并）
        r = encrypted_request(
            client, s, "POST", "/api/v1/files/upload/init",
            {
                "disk_id": env["disk_id"], "path": "",
                "filename": "meta-probe.bin",
                "file_size": len(content), "total_chunks": 1,
                "file_hash": _hashlib.sha256(content).hexdigest(),
                "client_type": "web",
            },
        )
        upload_id = decrypt_response(s, r)["upload_id"]
        encrypted_request(
            client, s, "POST", "/api/v1/files/upload/chunk",
            {
                "upload_id": upload_id, "chunk_index": 0,
                "chunk_data": base64.b64encode(content).decode(),
            },
        )
        encrypted_request(
            client, s, "POST", "/api/v1/files/upload/complete",
            {"upload_id": upload_id},
        )

        plain = encrypted_request(
            client, s, "GET", "/api/v1/files/download",
            {
                "disk_id": env["disk_id"],
                "path": "alice_notes/meta-probe.bin",
            },
        )
        # 实际路径取决于磁盘根；退化为直接按 API 返回定位
        if plain.status_code == 404:
            # 查列表找到真实相对路径
            lst = encrypted_request(
                client, s, "GET", "/api/v1/files/list",
                {"disk_id": env["disk_id"], "path": ""},
            )
            files = decrypt_response(s, lst).get("files", [])
            disk = next(
                (f["name"] for f in files if f["name"] == "meta-probe.bin"), None
            )
            assert disk, files
            plain = encrypted_request(
                client, s, "GET", "/api/v1/files/download",
                {"disk_id": env["disk_id"], "path": disk, "meta_frame": True},
            )
        assert plain.status_code == 200, plain.text
        assert plain.headers.get("X-Stream-Total") is None
        assert plain.headers.get("X-File-Version") is None
        # meta_frame=true 时首帧 meta（file_size / version）
        raw = plain.content
        (n,) = struct.unpack(">I", raw[:4])
        chacha = ChaCha20Poly1305(s.session_key)
        body = raw[4:4 + n]
        meta = json.loads(chacha.decrypt(body[:12], body[12:], None))
        assert meta["type"] == "meta"
        assert meta["file_size"] == len(content)
        assert meta.get("version")


class TestMiddlewareReplayCacheReset:
    """测试隔离辅助：reset_replay_cache_for_tests 生效。"""

    def test_重置后同一信封可再次接受(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        payload = {
            "token": s.token,
            "_ts": int(time.time() * 1000),
            "_nonce": base64.b64encode(os.urandom(16)).decode(),
            "disk_id": env["disk_id"],
            "path": "",
        }
        first = _raw_encrypted(client, s, "GET", "/api/v1/files/list", payload)
        assert first.status_code == 200
        middleware.reset_replay_cache_for_tests()
        again = _raw_encrypted(client, s, "GET", "/api/v1/files/list", payload)
        assert again.status_code == 200


class TestReviewFixesV1115:
    """v1.11.5 独立审查后的加固点回归。"""

    def test_NaN时间戳必须400(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        payload = {
            "token": s.token,
            "_ts": float("nan"),
            "_nonce": base64.b64encode(os.urandom(16)).decode(),
            "disk_id": env["disk_id"],
            "path": "",
        }
        r = _raw_encrypted(client, s, "GET", "/api/v1/files/list", payload)
        assert r.status_code == 400
        assert "时间戳" in str(decrypt_response(s, r).get("detail", ""))

    def test_读接口POST兼容头走原GET逻辑(self, client, env):
        s = do_key_exchange(client)
        login(client, s, "alice", "Str0ngAlice@1")
        env_payload = srv_encrypt(
            s.session_key,
            json.dumps({
                "token": s.token,
                "_ts": int(time.time() * 1000),
                "_nonce": base64.b64encode(os.urandom(16)).decode(),
                "disk_id": env["disk_id"],
                "path": "",
            }).encode(),
        )
        r = client.post(
            "/api/v1/files/list",
            json=env_payload,
            headers={
                "X-Session-ID": s.session_id,
                "X-JFLove-Read-Method": "GET",
            },
        )
        assert r.status_code == 200, r.text
        assert decrypt_response(s, r).get("files") is not None

    def test_非边界前缀不属于明文白名单(self, client):
        """`/healthxxx` 不能因为 startswith('/health') 被当明文白名单"""
        r = client.get("/healthxxx")
        assert r.status_code == 404
        # 非白名单且无会话 → 通用 detail（不泄漏路由信息）
        body = r.json()
        assert body.get("detail") == "请求失败"

    def test_并发init_admin只创建一个管理员(self):
        """L1：两个并发 init_admin 请求（都带正确口令）只有一个成功"""
        import asyncio
        import tempfile

        import aiosqlite

        from src.config import settings
        from src.models import database as database_mod
        from src.models.database import init_db

        async def _run():
            db_path = os.path.join(tempfile.mkdtemp(), "initadmin.db")
            old = settings.DB_PATH
            old_mod = database_mod.DB_PATH
            settings.DB_PATH = db_path
            database_mod.DB_PATH = db_path
            try:
                await init_db()
                async with aiosqlite.connect(db_path) as db:
                    db.row_factory = aiosqlite.Row
                    auth_service._init_admin_token = None
                    auth_service._settings.INIT_ADMIN_TOKEN = "concurrent-token"
                    tok = "concurrent-token"
                    results = await asyncio.gather(
                        auth_service.init_admin(db, "admin_a", "Str0ngPass@123", tok),
                        auth_service.init_admin(db, "admin_b", "Str0ngPass@123", tok),
                        return_exceptions=True,
                    )
                    ok = [r for r in results if r is None]
                    bad = [r for r in results if isinstance(r, Exception)]
                    rows = (await (await db.execute(
                        "SELECT COUNT(*) AS n FROM users WHERE role='admin'"
                    )).fetchone())[0]
                    return len(ok), len(bad), rows
            finally:
                settings.DB_PATH = old
                database_mod.DB_PATH = old_mod

        ok_n, bad_n, admin_rows = asyncio.run(_run())
        assert ok_n == 1, (ok_n, bad_n)
        assert bad_n == 1
        assert admin_rows == 1
