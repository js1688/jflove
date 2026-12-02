"""
v1.10.26 会话续期 / 二次登录回归测试

背景（线上 500 事故）：
  `sessions` 是软删除表（AGENTS.md §5.2 要求 `deleted_at`），而 `session_id` 原来带
  **列级 UNIQUE** 约束。`login()` / `refresh_token()` 的流程都是
  「先 revoke()（只置 deleted_at，行仍在）→ 再 create() 用同一 session_id 插入」
  ⇒ 必然撞唯一约束，表现为：

    - 同一会话第二次登录 → 500 `UNIQUE constraint failed: sessions.session_id`
    - `POST /api/v1/auth/refresh` 续期 → **恒定 500**（token 续期彻底不可用）

修复（v1.10.26）：去掉列级 UNIQUE，改由部分唯一索引
`sessions_session_active_uidx ... WHERE deleted_at IS NULL` 只约束活跃行，
业务语义不变（`find_by_session_id` 本来就只查活跃行）。

覆盖点：
  1. 同一会话连续登录两次都 200（不再 500）
  2. refresh 可反复续期，每次都返回新 token
  3. 续期后**新 token 可用**、能访问受保护接口
  4. 同一 session_id 的活跃行恒为 1 条（部分唯一索引仍生效，不产生幽灵会话）
  5. 已吊销（deleted_at 非空）的历史行不影响新会话插入
"""

from __future__ import annotations

import sqlite3


from src.config.settings import DB_PATH
from tests.conftest import (
    do_key_exchange, encrypted_request, decrypt_response, login,
)


#: 本文件专用测试用户（**不复用 env 里的 alice**）
#: 原因：续期/重放用例会吊销该用户全部 refresh token 并递增 token_version，
#: 若使用共享的 alice，会让同一 session 里后续测试文件的 alice token 全部 401。
_OWN_USER = "renew_owner"
_OWN_PASS = "R3newOwn@Pass"


def _ensure_own_user(client, env) -> int:
    """创建本文件专用用户（幂等），返回其 user_id"""
    admin = env["admin"]
    resp = encrypted_request(
        client, admin, "POST", "/api/v1/users",
        {"username": _OWN_USER, "password": _OWN_PASS},
    )
    if resp.status_code == 200:
        return decrypt_response(admin, resp)["id"]
    # 已存在：从用户列表里找回来
    resp = encrypted_request(client, admin, "GET", "/api/v1/users", {})
    assert resp.status_code == 200, resp.text
    for u in decrypt_response(admin, resp)["users"]:
        if u["username"] == _OWN_USER:
            return u["id"]
    raise AssertionError("无法创建或找到专用测试用户")


def _count_sessions(session_id: str) -> tuple[int, int]:
    """返回 (该 session_id 的总行数, 活跃行数)"""
    conn = sqlite3.connect(DB_PATH)
    try:
        total = conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()[0]
        active = conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE session_id = ?"
            " AND deleted_at IS NULL", (session_id,)
        ).fetchone()[0]
        return total, active
    finally:
        conn.close()


class Test同一会话二次登录:
    """修复前：第二次登录必然 500（UNIQUE constraint failed: sessions.session_id）"""

    def test_同一会话连续登录两次都成功(self, client, env):
        """
        同一 session_id 连续登录两次都必须成功。

        旧故障：第二次 500 `UNIQUE constraint failed: sessions.session_id`
        （软删除行 + 列级 UNIQUE 打架）。v1.10.26 改用部分唯一索引后修复。

        注：走 `login()` 辅助函数是为了自动处理 TOTP 两步登录。
        """
        _ensure_own_user(client, env)
        session = do_key_exchange(client)
        for i in (1, 2):
            login(client, session, _OWN_USER, _OWN_PASS)
            assert session.token, f"第 {i} 次登录后 token 为空"

    def test_二次登录后活跃会话仍只有一条(self, client, env):
        """部分唯一索引保证：同一 session_id 不允许两条活跃行"""
        _ensure_own_user(client, env)
        session = do_key_exchange(client)
        for _ in range(3):
            login(client, session, _OWN_USER, _OWN_PASS)
        total, active = _count_sessions(session.session_id)
        assert active == 1, f"活跃会话应为 1 条，实际 {active}（总行数 {total}）"


class Test令牌续期:
    """
    v1.11.0 变更：续期改用**独立 refresh token**（一次性轮换）。

    旧版是「拿 access token 换新 access token」，问题在于：
      - 旧 access token 在换发后仍然有效到自然过期（等于没吊销）；
      - 无法检测重放；
      - access token 兼作 refresh token → 有效期被迫拉长到 30 天。
    新版通过 `/auth/renew` + 一次性 refresh token 解决。
    """

    def test_renew返回新token(self, client, env):
        session = do_key_exchange(client)
        _ensure_own_user(client, env)
        login(client, session, _OWN_USER, _OWN_PASS)
        old_token = session.token
        old_refresh = session.refresh_token
        assert old_refresh, "登录响应缺少 refresh_token"

        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/renew",
            {"refresh_token": old_refresh},
        )
        assert resp.status_code == 200, f"renew 失败：{resp.text[:300]}"
        data = decrypt_response(session, resp)
        assert data.get("token"), "renew 响应缺少 token"
        assert data.get("refresh_token"), "renew 响应缺少新 refresh_token"
        assert data["token"] != old_token, "renew 应签发不同的 access token"
        assert data["refresh_token"] != old_refresh, "refresh token 必须轮换"

    def test_可反复续期(self, client, env):
        session = do_key_exchange(client)
        _ensure_own_user(client, env)
        login(client, session, _OWN_USER, _OWN_PASS)
        tokens = {session.token}
        refresh = session.refresh_token
        for i in range(3):
            resp = encrypted_request(
                client, session, "POST", "/api/v1/auth/renew",
                {"refresh_token": refresh},
            )
            assert resp.status_code == 200, (
                f"第 {i + 1} 次 renew 失败：{resp.text[:300]}"
            )
            data = decrypt_response(session, resp)
            session.token = data["token"]
            refresh = data["refresh_token"]
            assert session.token not in tokens, f"第 {i + 1} 次 renew 返回了重复 token"
            tokens.add(session.token)

    def test_续期后新token可访问受保护接口(self, client, env):
        session = do_key_exchange(client)
        _ensure_own_user(client, env)
        login(client, session, _OWN_USER, _OWN_PASS)

        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/renew",
            {"refresh_token": session.refresh_token},
        )
        assert resp.status_code == 200, resp.text
        data = decrypt_response(session, resp)
        session.token = data["token"]
        session.refresh_token = data["refresh_token"]

        resp = encrypted_request(
            client, session, "GET", "/api/v1/files/disks", {},
        )
        assert resp.status_code == 200, (
            f"续期后新 token 不可用：status={resp.status_code} {resp.text[:300]}"
        )
        assert isinstance(decrypt_response(session, resp), dict)

    def test_续期后活跃会话仍只有一条(self, client, env):
        session = do_key_exchange(client)
        _ensure_own_user(client, env)
        login(client, session, _OWN_USER, _OWN_PASS)
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/renew",
            {"refresh_token": session.refresh_token},
        )
        assert resp.status_code == 200, resp.text
        total, active = _count_sessions(session.session_id)
        assert active == 1, f"活跃会话应为 1 条，实际 {active}（总行数 {total}）"

    def test_旧refresh_token重放被拒绝(self, client, env):
        """
        **安全核心**：refresh token 一次性使用。
        重放已用过的令牌 → 判定令牌泄漏 → 吊销该用户全部 refresh token。
        """
        session = do_key_exchange(client)
        _ensure_own_user(client, env)
        login(client, session, _OWN_USER, _OWN_PASS)
        old_refresh = session.refresh_token

        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/renew",
            {"refresh_token": old_refresh},
        )
        assert resp.status_code == 200, resp.text

        # 重放同一个旧 refresh token
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/renew",
            {"refresh_token": old_refresh},
        )
        assert resp.status_code == 401, (
            f"重放旧 refresh token 必须被拒绝，实际 {resp.status_code}"
        )


class Test历史吊销行不阻碍新会话:
    """v1.10.26 修复点保持有效：软删除的历史行不阻碍同一 session_id 再次登录"""

    def test_吊销后再登录可成功(self, client, env):
        session = do_key_exchange(client)
        _ensure_own_user(client, env)
        login(client, session, _OWN_USER, _OWN_PASS)
        # 再次登录（内部会 revoke 旧会话行后 create 新行）
        _ensure_own_user(client, env)
        login(client, session, _OWN_USER, _OWN_PASS)
        assert session.token, "二次登录后 token 为空"
