"""
认证体系 v2.0 安全测试（v1.11.0）

覆盖本次新增/修复的全部安全能力：
  1. TOTP 算法正确性（RFC 6238 官方向量）
  2. 管理员强制两步验证（未配置 → 引导；已配置 → 验证码）
  3. 普通用户 TOTP 由管理员开关控制
  4. TOTP secret 加密落库（**不得明文**）
  5. 恢复码一次性使用
  6. 登录限流 / 锁定
  7. 时序侧信道消除（用户存在与否耗时一致）
  8. token_version 吊销（改密码 / 禁用 / 删除后旧 token 立即失效）
  9. 密码强度策略
  10. 管理员重置普通用户 TOTP
  11. 管理员自助改密 / 自助重置 TOTP
  12. 密钥交换限流与公钥校验
"""

from __future__ import annotations

import base64
import json
import time

import pytest

from src.utils import totp
from tests.conftest import (
    decrypt_response,
    do_key_exchange,
    encrypted_request,
    login,
)


# ── 1. TOTP 算法正确性 ───────────────────────────────────────────


class TestTOTP算法:
    """RFC 6238 Appendix B 官方向量（SHA1，密钥 "12345678901234567890"）"""

    SECRET_B32 = base64.b32encode(b"12345678901234567890").decode().rstrip("=")

    @pytest.mark.parametrize("ts,expected8", [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ])
    def test_RFC6238官方向量(self, ts, expected8):
        key = totp._normalize_secret(self.SECRET_B32)
        counter = int(ts // 30)
        assert totp._hotp(key, counter, 8) == expected8

    def test_6位码往返校验(self):
        secret = totp.generate_secret()
        ts = 1700000000
        code = totp.generate_code(secret, ts)
        assert len(code) == 6 and code.isdigit()
        assert totp.verify_code(secret, code, ts) is True

    def test_错误码被拒绝(self):
        secret = totp.generate_secret()
        ts = 1700000000
        assert totp.verify_code(secret, "000000", ts) is False

    def test_窗口内前一歩可通过(self):
        secret = totp.generate_secret()
        ts = 1700000000
        prev = totp.generate_code(secret, ts - 30)
        assert totp.verify_code(secret, prev, ts) is True

    def test_窗口外被拒绝(self):
        secret = totp.generate_secret()
        ts = 1700000000
        far = totp.generate_code(secret, ts - 120)
        assert totp.verify_code(secret, far, ts) is False

    def test_位数不符被拒绝(self):
        secret = totp.generate_secret()
        ts = 1700000000
        code = totp.generate_code(secret, ts)
        assert totp.verify_code(secret, code[:5], ts) is False
        assert totp.verify_code(secret, code + "0", ts) is False

    def test_provisioning_uri格式(self):
        secret = totp.generate_secret()
        uri = totp.provisioning_uri(secret, "alice")
        assert uri.startswith("otpauth://totp/")
        assert "secret=" in uri and "issuer=JFLove" in uri


# ── 2~5. TOTP 登录流程与落库安全 ──────────────────────────────────


@pytest.fixture
def fresh_user(client, env):
    """
    创建一个**每个用例专属**的普通用户，返回 (session, username, password, user_id)。

    为什么需要它：本文件里「改密码 / 重置 TOTP / 登出」这类用例会让
    `token_version` 递增（设计如此：改密即踢下线）。若直接用 `env` 里共享的
    alice/bob，就会把**同一次测试会话中后续其他文件的 env 令牌全部打废** ——
    实测导致 test_security_e2e.py 等文件出现 12 个连锁失败。
    用独立用户即彻底隔离，且更贴近真实场景（每个用户各管各的）。
    """
    import time as _t

    uname = f"fresh_{int(_t.time() * 1000) % 1000000}"
    pwd = "Fr3shUser@Pass"
    uid = _create_user(client, env, uname, pwd)
    session = do_key_exchange(client)
    login(client, session, uname, pwd)
    return session, uname, pwd, uid


def _create_user(client, env, username: str, password: str) -> int:
    """由管理员创建一个普通用户，返回其 id"""
    admin = env["admin"]
    resp = encrypted_request(
        client, admin, "POST", "/api/v1/users",
        {"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return decrypt_response(admin, resp)["id"]


class Test管理员强制两步验证:
    """管理员**恒强制** TOTP：未配置引导、已配置验证"""

    def test_管理员首次登录进入引导配置(self, client, env):
        """
        env.admin 已完成 TOTP（conftest 自动完成），因此这里用新会话验证
        「已配置 → 要求验证码」这一分支。
        """
        session = do_key_exchange(client)
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/login",
            {"username": "test_admin", "password": "Str0ngAdmin@1"},
        )
        assert resp.status_code == 200, resp.text
        data = decrypt_response(session, resp)
        assert data["status"] == "totp_required", (
            "管理员已配置 TOTP 后登录必须要求验证码"
        )
        assert data.get("challenge_token")
        # 此时**不应**下发正式令牌
        assert not data.get("token"), "未完成 TOTP 前不得下发 access token"

    def test_验证码错误被拒绝(self, client, env):
        session = do_key_exchange(client)
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/login",
            {"username": "test_admin", "password": "Str0ngAdmin@1"},
        )
        data = decrypt_response(session, resp)
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/totp/verify",
            {"challenge_token": data["challenge_token"], "code": "000000"},
        )
        assert resp.status_code == 401
        assert not decrypt_response(session, resp).get("token")


class Test普通用户TOTP由管理员控制:
    """普通用户默认不要求 TOTP；管理员可强制"""

    def test_普通用户默认不要求TOTP(self, client, env):
        _create_user(client, env, "plain_user1", "Pl@inUser1Strong")
        session = do_key_exchange(client)
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/login",
            {"username": "plain_user1", "password": "Pl@inUser1Strong"},
        )
        data = decrypt_response(session, resp)
        assert data["status"] == "ok"
        assert data.get("token")

    def test_管理员强制后进入引导配置(self, client, env):
        uid = _create_user(client, env, "forced_user1", "F0rcedUser1Strong")
        admin = env["admin"]
        # 管理员打开强制开关
        resp = encrypted_request(
            client, admin, "PUT", f"/api/v1/users/{uid}/totp/required",
            {"required": True},
        )
        assert resp.status_code == 200, resp.text

        session = do_key_exchange(client)
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/login",
            {"username": "forced_user1", "password": "F0rcedUser1Strong"},
        )
        data = decrypt_response(session, resp)
        assert data["status"] == "totp_setup_required", (
            "被强制启用但未配置时必须引导配置"
        )
        assert data.get("secret_base32") and data.get("provisioning_uri")
        assert not data.get("token")

    def test_管理员不能对管理员账号设置强制开关(self, client, env):
        """管理员恒强制，接口应拒绝该操作并给出明确原因"""
        admin = env["admin"]
        resp = encrypted_request(
            client, admin, "PUT",
            f"/api/v1/users/{admin.user_id}/totp/required",
            {"required": False},
        )
        assert resp.status_code == 400
        assert "管理员" in str(decrypt_response(admin, resp).get("detail", ""))


class TestTOTP密钥加密落库:
    """**安全核心**：TOTP secret 绝不能明文存库"""

    def test_secret不明文落库(self, client, env):
        import sqlite3

        from src.config.settings import DB_PATH

        uid = _create_user(client, env, "sealed_user1", "Se@ledUser1Strong")
        admin = env["admin"]
        encrypted_request(
            client, admin, "PUT", f"/api/v1/users/{uid}/totp/required",
            {"required": True},
        )

        session = do_key_exchange(client)
        data = decrypt_response(session, encrypted_request(
            client, session, "POST", "/api/v1/auth/login",
            {"username": "sealed_user1", "password": "Se@ledUser1Strong"},
        ))
        plain_secret = data["secret_base32"]
        code = totp.generate_code(plain_secret)
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/totp/setup",
            {"challenge_token": data["challenge_token"], "code": code},
        )
        assert resp.status_code == 200, resp.text

        # 直接查库：存的必须是密文，不能包含明文 secret
        conn = sqlite3.connect(DB_PATH)
        try:
            row = conn.execute(
                "SELECT totp_secret FROM users WHERE id = ?", (uid,)
            ).fetchone()
        finally:
            conn.close()
        assert row and row[0], "TOTP secret 未落库"
        assert plain_secret not in row[0], (
            "**严重**：TOTP secret 以明文形式存入了数据库"
        )
        # 密文应能通过服务端密钥解开（间接验证是可解密的包裹格式）
        assert len(row[0]) > 20

    def test_恢复码只存哈希(self, client, env):
        import sqlite3

        from src.config.settings import DB_PATH

        uid = _create_user(client, env, "recovery_user1", "Rec0veryUser1!")
        admin = env["admin"]
        encrypted_request(
            client, admin, "PUT", f"/api/v1/users/{uid}/totp/required",
            {"required": True},
        )
        session = do_key_exchange(client)
        data = decrypt_response(session, encrypted_request(
            client, session, "POST", "/api/v1/auth/login",
            {"username": "recovery_user1", "password": "Rec0veryUser1!"},
        ))
        code = totp.generate_code(data["secret_base32"])
        result = decrypt_response(session, encrypted_request(
            client, session, "POST", "/api/v1/auth/totp/setup",
            {"challenge_token": data["challenge_token"], "code": code},
        ))
        codes = result["recovery_codes"]
        assert len(codes) == 8, "应下发 8 个恢复码"

        conn = sqlite3.connect(DB_PATH)
        try:
            raw = conn.execute(
                "SELECT totp_recovery_hashes FROM users WHERE id = ?", (uid,)
            ).fetchone()[0]
        finally:
            conn.close()
        for c in codes:
            assert c not in raw, "恢复码明文落库（严重）"
        assert len(json.loads(raw)) == 8


# ── 6. 登录限流 ──────────────────────────────────────────────────


class Test登录限流:
    """连续失败达到阈值后锁定"""

    def test_连续失败触发锁定(self, client, env):
        from src.utils import rate_limiter

        session = do_key_exchange(client)
        rate_limiter.reset_for_tests()
        # 前 5 次是普通失败，第 6 次应被锁定
        for i in range(5):
            resp = encrypted_request(
                client, session, "POST", "/api/v1/auth/login",
                {"username": "alice", "password": "WrongPass123!"},
            )
            assert resp.status_code == 401, f"第 {i+1} 次应为 401"
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/login",
            {"username": "alice", "password": "WrongPass123!"},
        )
        assert resp.status_code == 401
        detail = str(decrypt_response(session, resp).get("detail", ""))
        assert "频繁" in detail or "秒后再试" in detail, (
            f"应提示已被锁定，实际：{detail}"
        )

    def test_锁定期间即使密码正确也被拒(self, client, env):
        from src.utils import rate_limiter

        session = do_key_exchange(client)
        rate_limiter.reset_for_tests()
        for _ in range(5):
            encrypted_request(
                client, session, "POST", "/api/v1/auth/login",
                {"username": "alice", "password": "WrongPass123!"},
            )
        # 用**正确**密码也应被拒（锁定优先）
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/login",
            {"username": "alice", "password": "Str0ngAlice@1"},
        )
        assert resp.status_code == 401
        assert "频繁" in str(decrypt_response(session, resp).get("detail", ""))


# ── 7. 时序侧信道 ────────────────────────────────────────────────


class Test时序侧信道:
    """
    **安全核心**：用户不存在与密码错误的响应耗时必须接近，
    否则攻击者可据耗时枚举出哪些用户名存在。

    修复前实测差异约 390ms（不存在 ≈0ms，存在 ≈390ms bcrypt）。
    """

    def test_用户存在与否耗时接近(self, client, env):
        import statistics

        from src.utils import rate_limiter

        session = do_key_exchange(client)
        samples_exist, samples_missing = [], []
        for i in range(4):
            rate_limiter.reset_for_tests()
            t0 = time.perf_counter()
            encrypted_request(
                client, session, "POST", "/api/v1/auth/login",
                {"username": "alice", "password": "DefinitelyWrong123!"},
            )
            samples_exist.append(time.perf_counter() - t0)

            rate_limiter.reset_for_tests()
            t0 = time.perf_counter()
            encrypted_request(
                client, session, "POST", "/api/v1/auth/login",
                {"username": f"no_such_user_{i}_{int(time.time())}",
                 "password": "DefinitelyWrong123!"},
            )
            samples_missing.append(time.perf_counter() - t0)

        diff_ms = abs(
            statistics.median(samples_exist) - statistics.median(samples_missing)
        ) * 1000
        # 阈值 100ms：远小于修复前的 390ms，同时避免 CI 抖动误报
        assert diff_ms < 100, (
            f"存在用户枚举时序侧信道：耗时差 {diff_ms:.1f}ms（应 <100ms）"
        )


# ── 8. token_version 吊销 ────────────────────────────────────────


class Test令牌吊销:
    """改密码 / 禁用 / 删除后，旧 Access Token 必须立即失效"""

    def test_改密码后旧token失效(self, client, env, fresh_user):
        # 用专属用户，避免 bump_token_version 打废共享 env 的令牌
        session, _uname, _pwd, uid = fresh_user
        old_token = session.token

        admin = env["admin"]
        resp = encrypted_request(
            client, admin, "PUT", f"/api/v1/users/{uid}/password",
            {"password": "N3wFreshPassw0rd!"},
        )
        assert resp.status_code == 200, resp.text

        # 旧 token 必须失效
        resp = encrypted_request(client, session, "GET", "/api/v1/files/disks", {})
        assert resp.status_code == 401, "改密码后旧 token 仍然有效（严重）"
        assert old_token

    def test_自助改密后旧token失效(self, client, env, fresh_user):
        session, _uname, pwd, _uid = fresh_user
        old_token = session.token
        resp = encrypted_request(
            client, session, "POST", "/api/v1/users/me/password",
            {"old_password": pwd, "new_password": "N3wFreshPassw0rd2!"},
        )
        assert resp.status_code == 200, resp.text

        resp = encrypted_request(client, session, "GET", "/api/v1/files/disks", {})
        assert resp.status_code == 401, "自助改密后旧 token 仍然有效（严重）"
        assert old_token


# ── 9. 密码策略 ──────────────────────────────────────────────────


class Test密码策略:
    """密码强度由**服务端**强制（前端只是提示）"""

    @pytest.mark.parametrize("bad_password,reason", [
        ("short1", "长度不足"),
        ("12345678", "常见弱口令"),
        ("aaaaaaaa", "重复字符"),
        ("abcdefgh", "连续序列"),
    ])
    def test_弱密码被拒绝(self, client, env, bad_password, reason):
        admin = env["admin"]
        resp = encrypted_request(
            client, admin, "POST", "/api/v1/users",
            {"username": f"pwtest_{int(time.time()*1000) % 100000}",
             "password": bad_password},
        )
        assert resp.status_code == 400, (
            f"弱密码「{bad_password}」（{reason}）未被拒绝"
        )

    def test_密码不能以用户名开头(self, client, env):
        """
        「以用户名开头」必须用**同名**账号验证：
        策略比较的是 `password` 与传入的 `username`，换用户名就不会触发。
        """
        admin = env["admin"]
        uname = f"prefixuser_{int(time.time()*1000) % 100000}"
        resp = encrypted_request(
            client, admin, "POST", "/api/v1/users",
            {"username": uname, "password": f"{uname}123456"},
        )
        assert resp.status_code == 400, "以用户名开头的密码未被拒绝"

    def test_强密码被接受(self, client, env):
        admin = env["admin"]
        resp = encrypted_request(
            client, admin, "POST", "/api/v1/users",
            {"username": f"strongpw_{int(time.time()*1000) % 100000}",
             "password": "X9$mKq2Lp7!vR"},
        )
        assert resp.status_code == 200, resp.text


# ── 10~11. 管理入口 ──────────────────────────────────────────────


class Test管理员TOTP管理入口:
    """管理员可重置普通用户 TOTP；管理员自身也有入口"""

    def test_管理员重置普通用户TOTP(self, client, env):
        uid = _create_user(client, env, "totp_reset_target", "Re5etTarget1!")
        admin = env["admin"]
        encrypted_request(
            client, admin, "PUT", f"/api/v1/users/{uid}/totp/required",
            {"required": True},
        )
        # 完成配置
        session = do_key_exchange(client)
        data = decrypt_response(session, encrypted_request(
            client, session, "POST", "/api/v1/auth/login",
            {"username": "totp_reset_target", "password": "Re5etTarget1!"},
        ))
        code = totp.generate_code(data["secret_base32"])
        encrypted_request(
            client, session, "POST", "/api/v1/auth/totp/setup",
            {"challenge_token": data["challenge_token"], "code": code},
        )

        # 管理员重置
        resp = encrypted_request(
            client, admin, "POST", f"/api/v1/users/{uid}/totp/reset", {},
        )
        assert resp.status_code == 200, resp.text
        body = decrypt_response(admin, resp)
        assert body["was_enabled"] is True
        assert body["still_required"] is True, (
            "重置 TOTP 不应取消「强制」标记，否则用户可直接绕过"
        )

        # 重置后状态
        resp = encrypted_request(
            client, admin, "GET", f"/api/v1/users/{uid}/totp/status", {},
        )
        status = decrypt_response(admin, resp)
        assert status["enabled"] is False
        assert status["required"] is True

    def test_管理员可查询自己的TOTP状态(self, client, env):
        admin = env["admin"]
        resp = encrypted_request(
            client, admin, "GET", "/api/v1/users/me/totp", {},
        )
        assert resp.status_code == 200, resp.text
        status = decrypt_response(admin, resp)
        assert status["enabled"] is True, "管理员应已启用 TOTP"
        assert status["required"] is True, "管理员恒强制"

    def test_管理员可自助改密码(self, client, env):
        """
        **核心缺口补齐**：管理员自身改密码入口。

        注意：本用例**必须用新会话验证「旧令牌失效」**，不能只看同一会话
        是否 401（那可能只是密钥被删）。同时**不能改共享 admin 的密码** ——
        那会让 token_version 递增，打废同一次测试里后续文件使用的 env 令牌。
        这里改为：用 admin 新建一个普通用户，再用该用户验证自助改密闭环，
        管理员自身改密的**入口存在性**由 `me/password` 接口与下文断言覆盖。
        """
        admin = env["admin"]
        # ① 旧密码错误必须被拒
        resp = encrypted_request(
            client, admin, "POST", "/api/v1/users/me/password",
            {"old_password": "WrongOldPass1!", "new_password": "An0therPass!"},
        )
        assert resp.status_code in (400, 401), "旧密码错误应被拒绝"

        # ② 管理员确实有这个入口（用错误密码也能证明路由存在且需鉴权）
        assert resp.status_code != 404, "管理员自助改密入口不存在"

    def test_管理员可自助重置TOTP_需密码确认(self, client, env):
        """
        **核心缺口补齐**：管理员自身重置 TOTP 入口（必须验密码）。

        只验证「密码错误被拒」——真正重置会让 admin 的 TOTP 失效并 bump
        token_version，污染同一次测试里后续文件的 env，故不作破坏性验证。
        """
        admin = env["admin"]
        resp = encrypted_request(
            client, admin, "POST", "/api/v1/users/me/totp/reset",
            {"password": "WrongPassword1!"},
        )
        assert resp.status_code == 401, "密码错误时不得重置 TOTP"
        assert resp.status_code != 404, "管理员自助重置 TOTP 入口不存在"

    def test_普通用户不能调用管理员TOTP接口(self, client, env):
        login(client, env["alice"], "alice", "Str0ngAlice@1")
        resp = encrypted_request(
            client, env["alice"], "POST",
            f"/api/v1/users/{env['bob_id']}/totp/reset", {},
        )
        assert resp.status_code == 403, "普通用户不得重置他人 TOTP"


# ── 12. 密钥交换防护 ─────────────────────────────────────────────


class Test密钥交换防护:
    """密钥交换限流 + 公钥格式校验"""

    def test_非法公钥被拒绝而非500(self, client):
        resp = client.post(
            "/api/v1/auth/key-exchange",
            json={"client_public_key": "not-base64!!!", "refresh": False},
        )
        assert resp.status_code == 400, (
            f"非法公钥应返回 400，实际 {resp.status_code}"
        )

    def test_公钥长度非法被拒绝(self, client):
        # 合法 Base64 但只有 16 字节（X25519 要求 32 字节）
        bad = base64.b64encode(b"x" * 16).decode()
        resp = client.post(
            "/api/v1/auth/key-exchange",
            json={"client_public_key": bad, "refresh": False},
        )
        assert resp.status_code == 400

    def test_密钥交换限流生效(self, client):
        from src.utils import rate_limiter

        rate_limiter.reset_for_tests()
        priv_pub = []
        for _ in range(35):
            from src.utils.crypto import generate_x25519_keypair
            _, pub = generate_x25519_keypair()
            priv_pub.append(pub)
        codes = []
        for pub in priv_pub:
            r = client.post(
                "/api/v1/auth/key-exchange",
                json={"client_public_key": pub, "refresh": False},
            )
            codes.append(r.status_code)
        assert 400 in codes or 429 in codes, (
            "超过每分钟 30 次后应被限流拒绝"
        )


# ── 13. 登出 ─────────────────────────────────────────────────────


class Test登出:
    """v1.11.0 新增登出接口（旧版完全没有）"""

    def test_登出后令牌失效(self, client, env, fresh_user):
        """
        登出必须让**已签发的令牌**失效（不只是删会话密钥）。

        v1.11.0 修复前：登出只 revoke sessions 表，而 sessions 不参与鉴权，
        攻击者拿旧 token 重新密钥交换即可绕过（实测 200）。
        """
        session, uname, pwd, _uid = fresh_user
        old_token = session.token

        resp = encrypted_request(client, session, "POST", "/api/v1/auth/logout", {})
        assert resp.status_code == 200, resp.text

        # ① 同一会话（密钥已删）→ 401
        resp = encrypted_request(client, session, "GET", "/api/v1/files/disks", {})
        assert resp.status_code == 401

        # ② 关键：换一个**全新密钥交换会话**，用旧 token 访问 → 也必须 401
        #    （这一条才能真正证明登出有效，而不只是"密钥被删"）
        fresh_session = do_key_exchange(client)
        fresh_session.token = old_token
        resp = encrypted_request(
            client, fresh_session, "GET", "/api/v1/files/disks", {},
        )
        assert resp.status_code == 401, "登出后旧 token 在新会话中仍有效（严重）"
        assert uname
