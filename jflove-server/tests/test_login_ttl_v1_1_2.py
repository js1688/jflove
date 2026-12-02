"""
登录 TTL 与令牌时效测试（认证体系 v2.0，v1.11.0 重写）

**相对旧版（v1.1.4）的规则变更**：
  - 旧：Access Token 默认 1 天、上限 30 天。
  - 新：Access Token **默认 1 小时、硬上限 1 小时**（不可突破）。
        长期登录由 refresh token（7~30 天）承担，通过 `/auth/renew` 无感续约。

本文件锁定新规则：
  1. 不传 requested_ttl_seconds → 默认 3600s
  2. 传 ≤3600 的合法值 → 按请求值签发（误差 ≤30s）
  3. 传 >3600 的值 → clamp 到 3600（**不允许突破 1 小时**）
  4. 传 0 / 负数 → clamp 到下限 60
  5. 传字符串数字 → 正确解析
  6. 传非数字字符串 → 视为 None 走默认值
  7. 响应 expires_in 与 JWT exp 一致
  8. 登录响应包含 refresh_token
"""

from __future__ import annotations

import base64
import json
import time

import pytest

from tests.conftest import (
    decrypt_response,
    do_key_exchange,
    encrypted_request,
)

#: v1.11.0 硬上限（与 settings.JWT_EXPIRE_MAX_SECONDS 一致）
MAX_TTL = 3600
DEFAULT_TTL = 3600
MIN_TTL = 60


def _decode_jwt_exp(token: str) -> float:
    """不验证签名地解码 JWT exp 字段（仅测试使用）"""
    parts = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=="))
    return float(payload["exp"])


def _do_login(client, session, username: str, password: str,
              requested_ttl_seconds=None):
    """执行加密登录，返回解密后的响应字典"""
    body = {"username": username, "password": password}
    if requested_ttl_seconds is not None:
        body["requested_ttl_seconds"] = requested_ttl_seconds
    resp = encrypted_request(
        client, session, "POST", "/api/v1/auth/login", body,
    )
    assert resp.status_code == 200, resp.text
    return decrypt_response(session, resp)


@pytest.fixture
def fresh_session(client):
    """每个用例独立的 key-exchange session"""
    return do_key_exchange(client)


class Test默认TTL:
    """客户端不传 requested_ttl_seconds 时，服务端按默认 1 小时签发"""

    def test_不传ttl字段_签发1小时(self, client, env, fresh_session):
        data = _do_login(client, fresh_session, "alice", "Str0ngAlice@1")
        exp = _decode_jwt_exp(data["token"])
        assert abs(exp - (time.time() + DEFAULT_TTL)) < 30

    def test_响应expires_in为3600(self, client, env, fresh_session):
        data = _do_login(client, fresh_session, "alice", "Str0ngAlice@1")
        assert data["expires_in"] == DEFAULT_TTL


class Test合法TTL真生效:
    """≤1 小时的合法 TTL 按请求签发"""

    @pytest.mark.parametrize("ttl", [60, 600, 1800, 3600])
    def test_合法TTL值按请求签发(self, client, env, fresh_session, ttl):
        data = _do_login(
            client, fresh_session, "alice", "Str0ngAlice@1",
            requested_ttl_seconds=ttl,
        )
        exp = _decode_jwt_exp(data["token"])
        assert abs(exp - (time.time() + ttl)) < 30
        assert data["expires_in"] == ttl


class TestTTL硬上限:
    """**核心安全约束**：无论客户端请求多大，Access Token 都不会超过 1 小时"""

    @pytest.mark.parametrize("ttl", [3601, 86400, 604800, 2592000, 99999999])
    def test_超过1小时被clamp到3600(self, client, env, fresh_session, ttl):
        data = _do_login(
            client, fresh_session, "alice", "Str0ngAlice@1",
            requested_ttl_seconds=ttl,
        )
        assert data["expires_in"] == MAX_TTL
        exp = _decode_jwt_exp(data["token"])
        # 令牌实际过期时间距现在不超过 1 小时（+30s 容差）
        assert exp - time.time() <= MAX_TTL + 30

    def test_请求30天也不得超过1小时(self, client, env, fresh_session):
        """← 这条是 v1.11.0 的安全核心：旧版允许 30 天，新版必须拒绝"""
        data = _do_login(
            client, fresh_session, "alice", "Str0ngAlice@1",
            requested_ttl_seconds=2592000,
        )
        assert data["expires_in"] == MAX_TTL, "Access Token 绝不能是 30 天"
        exp = _decode_jwt_exp(data["token"])
        assert exp - time.time() <= MAX_TTL + 30


class TestTTL下限:
    """0 / 负数被 clamp 到下限"""

    @pytest.mark.parametrize("ttl", [0, -1, -9999])
    def test_零值和负数被clamp到下限60(self, client, env, fresh_session, ttl):
        data = _do_login(
            client, fresh_session, "alice", "Str0ngAlice@1",
            requested_ttl_seconds=ttl,
        )
        assert data["expires_in"] == MIN_TTL


class TestTTL类型容错:
    """非法类型不报错，按默认值处理"""

    def test_字符串数字被正确解析(self, client, env, fresh_session):
        data = _do_login(
            client, fresh_session, "alice", "Str0ngAlice@1",
            requested_ttl_seconds="1800",
        )
        assert data["expires_in"] == 1800

    @pytest.mark.parametrize("bad", ["abc", "12.5.6", "nan"])
    def test_非数字字符串视为None走默认(self, client, env, fresh_session, bad):
        data = _do_login(
            client, fresh_session, "alice", "Str0ngAlice@1",
            requested_ttl_seconds=bad,
        )
        assert data["expires_in"] == DEFAULT_TTL


class Test响应字段:
    """响应字段完整性"""

    def test_响应包含expires_in字段(self, client, env, fresh_session):
        data = _do_login(client, fresh_session, "alice", "Str0ngAlice@1")
        assert "expires_in" in data

    def test_expires_in与JWT_exp一致(self, client, env, fresh_session):
        data = _do_login(client, fresh_session, "alice", "Str0ngAlice@1")
        exp = _decode_jwt_exp(data["token"])
        assert abs(exp - (time.time() + data["expires_in"])) < 30

    def test_登录响应包含refresh_token(self, client, env, fresh_session):
        """v1.11.0：登录必须同时下发 refresh token（否则无法无感续约）"""
        data = _do_login(client, fresh_session, "alice", "Str0ngAlice@1")
        assert data.get("refresh_token"), "登录响应缺少 refresh_token"

    def test_登录响应status为ok(self, client, env, fresh_session):
        """普通用户未启用 TOTP 时，登录直接返回 ok"""
        data = _do_login(client, fresh_session, "alice", "Str0ngAlice@1")
        assert data.get("status") == "ok"
