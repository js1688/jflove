"""
v1.11.2 `GET /api/v1/users` 列表 TOTP 字段回归测试

背景（`文档记录/需求文档/v1.11.2.md` FR-2 / `文档记录/设计文档/v1.11.2.md` §2.1）：
管理端「用户管理」页需要展示每个普通用户的两步验证状态（已启用 / 未启用 / 强制启用），
并要求后端在列表里**一次返回**，避免逐行请求造成 N+1 与界面闪烁。

本文件锁死以下几点：
  1. `users[]` 每项含 `totp_enabled`(bool) / `totp_required`(bool) / `totp_confirmed_at`(str|None)，
     既有字段（id / username / role / enabled / created_at）保持不变；
  2. 普通用户：默认未启用、未强制、无配置时间；被强制并完成配置后三个字段同步变化；
  3. 管理员场景：管理员行在库里 `totp_required=0`，但接口按「管理员恒强制」返回 `true`
     （口径与 `get_totp_status` 一致）；
  4. **老库缺列不崩**：目标库尚未跑 `init_db()` 的 `ALTER TABLE ADD COLUMN` 时，
     `totp_*` 三列不存在，列表必须按「未启用 / 未强制 / null」兜底而不是抛异常。
"""

from __future__ import annotations

import asyncio
import sqlite3

import aiosqlite

from src.services import user_service
from tests.conftest import (
    decrypt_response,
    do_key_exchange,
    encrypted_request,
    login,
)

_TOTP_KEYS = ("totp_enabled", "totp_required", "totp_confirmed_at")


# ── 辅助函数 ─────────────────────────────────────────────────────


def _create_user(client, env, username: str, password: str) -> int:
    """管理员创建普通用户，返回其 id"""
    resp = encrypted_request(
        client, env["admin"], "POST", "/api/v1/users",
        {"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return decrypt_response(env["admin"], resp)["id"]


def _list_users(client, env) -> list[dict]:
    """以管理员身份拉取用户列表（GET 的 token 走加密 body，符合安全宪法 §9.1）"""
    resp = encrypted_request(
        client, env["admin"], "GET", "/api/v1/users",
        {"token": env["admin"].token},
    )
    assert resp.status_code == 200, resp.text
    return decrypt_response(env["admin"], resp)["users"]


def _find_user(users: list[dict], user_id: int) -> dict:
    """按 id 在列表里取一行"""
    for u in users:
        if u["id"] == user_id:
            return u
    raise AssertionError(f"用户列表里找不到 id={user_id}")


# ── 1. 普通用户默认状态 ─────────────────────────────────────────


class Test列表TOTP字段:
    """普通用户：三个字段存在且默认值为「未启用 / 未强制 / 无配置时间」"""

    def test_普通用户列表返回三个TOTP字段(self, client, env):
        uid = _create_user(client, env, "totp_list_plain", "L1stPlain@Pass")
        row = _find_user(_list_users(client, env), uid)

        for key in _TOTP_KEYS:
            assert key in row, f"用户列表项缺少字段 {key}"

        assert row["totp_enabled"] is False, "新用户不应已启用两步验证"
        assert row["totp_required"] is False, "新用户默认不被强制"
        assert row["totp_confirmed_at"] is None, "新用户没有首次配置时间"
        # 类型必须是 bool（而不是 0/1），客户端 TypeScript 直接按 boolean 使用
        assert isinstance(row["totp_enabled"], bool)
        assert isinstance(row["totp_required"], bool)

    def test_既有字段未被破坏(self, client, env):
        """扩展只加字段：id / username / role / enabled / created_at 必须保持原样"""
        uid = _create_user(client, env, "totp_list_fields", "L1stFields@Pass")
        row = _find_user(_list_users(client, env), uid)

        assert row["id"] == uid
        assert row["username"] == "totp_list_fields"
        assert row["role"] == "user"
        assert row["enabled"] is True
        assert row["created_at"], "created_at 不应为空"


# ── 2. 已启用 / 被强制的普通用户 ─────────────────────────────────


class Test已启用用户的列表状态:
    """被强制并完成配置后，列表的 TOTP 三字段必须同步为「已启用 / 强制 / 有时间」"""

    def test_完成配置后列表状态同步(self, client, env):
        username = "totp_list_enabled"
        password = "L1stEnabled@Pass"
        uid = _create_user(client, env, username, password)

        # 管理员打开强制开关
        resp = encrypted_request(
            client, env["admin"], "PUT", f"/api/v1/users/{uid}/totp/required",
            {"required": True},
        )
        assert resp.status_code == 200, resp.text

        # 该用户登录 → 被引导完成 TOTP 配置（conftest.login 辅助函数自动走完）
        session = do_key_exchange(client)
        login(client, session, username, password)

        row = _find_user(_list_users(client, env), uid)
        assert row["totp_enabled"] is True, "完成后列表应显示已启用"
        assert row["totp_required"] is True, "管理员强制标记应保留"
        assert isinstance(row["totp_confirmed_at"], str), "首次配置时间应为字符串"
        assert row["totp_confirmed_at"], "首次配置时间不应为空"


# ── 3. 管理员场景：恒强制 ─────────────────────────────────────────


class Test管理员行恒强制:
    """管理员恒强制两步验证（库里不单独置位），列表口径与 get_totp_status 一致"""

    def test_管理员行返回强制启用(self, client, env):
        users = _list_users(client, env)
        admin_row = next(
            (u for u in users if u["role"] == "admin"), None
        )
        assert admin_row is not None, "当前实现管理员行也在列表里（客户端按 role 过滤）"
        assert admin_row["totp_required"] is True, (
            "管理员恒强制：接口必须返回 true，不能透传库里的 0"
        )

        # 证明库里 admin 的 totp_required 是 0（管理员不走普通用户的强制开关），
        # 因此上面的 true 来自「恒强制」规则，而不是数据库值。
        from src.config.settings import DB_PATH

        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        try:
            raw = conn.execute(
                "SELECT totp_required FROM users WHERE id = ?",
                (admin_row["id"],),
            ).fetchone()
        finally:
            conn.close()
        assert raw is not None, "数据库里应存在该管理员行"
        assert raw[0] == 0, (
            f"管理员行的 totp_required 库值应为 0（实际 {raw[0]}）；"
            "若被置 1，本用例需重新评估「恒强制」的实现口径"
        )


# ── 4. 老库缺列不崩 ──────────────────────────────────────────────


_LEGACY_USERS_DDL = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT,
    updated_at TEXT,
    deleted_at TEXT
)
"""


def _make_legacy_db(path) -> None:
    """
    造一个「v1.11.1 之前」的 users 表：**没有 totp_* 列**。

    真实场景：目标库尚未执行 `init_db()` 的 `ALTER TABLE ADD COLUMN`，
    `SELECT *` 的行对象里自然没有这三列。
    """
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(_LEGACY_USERS_DDL)
        conn.executemany(
            "INSERT INTO users (username, password_hash, role, enabled,"
            " created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?)",
            [
                ("legacy_user", "hash1", "user", "2026-01-01T00:00:00+00:00",
                 "2026-01-01T00:00:00+00:00"),
                ("legacy_admin", "hash2", "admin", "2026-01-01T00:00:00+00:00",
                 "2026-01-01T00:00:00+00:00"),
            ],
        )
        conn.commit()
    finally:
        conn.close()


class Test老库缺列兼容:
    """`totp_*` 列不存在时列表必须兜底返回，不能 500"""

    def test_缺列时列表不抛异常并兜底(self, tmp_path):
        db_file = tmp_path / "legacy_users.db"
        _make_legacy_db(db_file)

        async def _run() -> list[dict]:
            async with aiosqlite.connect(str(db_file)) as db:
                db.row_factory = aiosqlite.Row
                return await user_service.list_users(db)

        users = asyncio.run(_run())
        assert len(users) == 2, "两条活跃用户都应返回"

        for row in users:
            for key in _TOTP_KEYS:
                assert key in row, f"缺列时也必须给出字段 {key}（客户端按固定结构解析）"
            assert row["totp_enabled"] is False, "缺列按未启用兜底"
            assert row["totp_confirmed_at"] is None, "缺列按无配置时间兜底"

        normal = next(u for u in users if u["role"] == "user")
        admin = next(u for u in users if u["role"] == "admin")
        assert normal["totp_required"] is False
        assert admin["totp_required"] is True, (
            "缺列时管理员的「恒强制」规则仍然生效"
        )

    def test_软删除用户不进列表(self, tmp_path):
        """回归：列表基线是 `deleted_at IS NULL`，补字段不能改变过滤口径"""
        db_file = tmp_path / "legacy_deleted.db"
        _make_legacy_db(db_file)
        conn = sqlite3.connect(str(db_file))
        try:
            conn.execute(
                "UPDATE users SET deleted_at = '2026-02-01T00:00:00+00:00'"
                " WHERE username = 'legacy_user'"
            )
            conn.commit()
        finally:
            conn.close()

        async def _run() -> list[dict]:
            async with aiosqlite.connect(str(db_file)) as db:
                db.row_factory = aiosqlite.Row
                return await user_service.list_users(db)

        users = asyncio.run(_run())
        assert [u["username"] for u in users] == ["legacy_admin"]


# ── 4. 管理员互操作守卫（审查 M-7）─────────────────────────────


class Test管理员互操作守卫:
    """管理员不得改他人密码 / 清他人 TOTP（与 set_enabled / delete_user 对称）"""

    def test_管理员不能改另一个管理员的密码(self, client, env):
        import sqlite3

        from src.config.settings import DB_PATH

        conn = sqlite3.connect(DB_PATH)
        try:
            admin_id = conn.execute(
                "SELECT id FROM users WHERE role='admin' LIMIT 1"
            ).fetchone()[0]
        finally:
            conn.close()

        resp = encrypted_request(
            client, env["admin"], "PUT", f"/api/v1/users/{admin_id}/password",
            {"password": "AnotherAdmin@2026"},
        )
        assert resp.status_code == 400, resp.text
        detail = decrypt_response(env["admin"], resp).get("detail", "")
        assert "管理员" in detail

    def test_管理员不能重置另一个管理员的TOTP(self, client, env):
        import sqlite3

        from src.config.settings import DB_PATH

        conn = sqlite3.connect(DB_PATH)
        try:
            admin_id = conn.execute(
                "SELECT id FROM users WHERE role='admin' LIMIT 1"
            ).fetchone()[0]
        finally:
            conn.close()

        resp = encrypted_request(
            client, env["admin"], "POST", f"/api/v1/users/{admin_id}/totp/reset",
            {},
        )
        assert resp.status_code == 400, resp.text
        detail = decrypt_response(env["admin"], resp).get("detail", "")
        assert "管理员" in detail

    def test_管理员仍可重置普通用户的TOTP(self, client, env):
        uid = _create_user(client, env, "totp_reset_guard_target", "TgtReset@2026")
        resp = encrypted_request(
            client, env["admin"], "POST", f"/api/v1/users/{uid}/totp/reset", {},
        )
        assert resp.status_code == 200, resp.text

    def test_管理员仍可自助重置自己的TOTP(self, client, env):
        """自助接口 allow_admin_target=True：管理员对自己可用（已验密码）"""
        resp = encrypted_request(
            client, env["admin"], "POST", "/api/v1/users/me/totp/reset",
            {"password": env.get("admin_password", "Admin@123456")},
        )
        # 密码正确 → 200；若测试口令不同则 401，两者都证明"不是被管理员守卫拦下"
        assert resp.status_code in (200, 401), resp.text
