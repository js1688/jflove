"""
滚动续期回归测试（v1.11.3）

锁定规则：
  1. 登录时 refresh token 固定签满 30 天（与客户端选择的旧下拉无关）；
  2. `/auth/renew` 每次轮换都重新签满 30 天 —— **不得缩短**；
  3. Access Token 仍是 1 小时硬上限，不受 refresh 策略影响。

背景缺陷：v1.11.0 的 `renew_tokens()` 把 `ttl_seconds` 传成 `None`，
导致首次续约后 refresh token 从用户选的 30 天跌回默认 7 天。
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone

from src.config.settings import (
    DB_PATH,
    JWT_EXPIRE_MAX_SECONDS,
    REFRESH_TOKEN_EXPIRE_DEFAULT_SECONDS,
)
import pytest

from tests.conftest import (
    decrypt_response,
    do_key_exchange,
    encrypted_request,
)


@pytest.fixture
def fresh_session(client):
    """每个用例独立的密钥交换会话（与 test_login_ttl_v1_1_2 同口径）"""
    return do_key_exchange(client)


def _refresh_remaining_seconds(raw_token: str) -> float:
    """按令牌哈希查库，返回 expires_at 距当前 UTC 的剩余秒数"""
    digest = hashlib.sha256(raw_token.encode()).hexdigest()
    con = sqlite3.connect(DB_PATH)
    try:
        row = con.execute(
            "SELECT expires_at FROM refresh_tokens WHERE token_hash = ?"
            " ORDER BY id DESC LIMIT 1",
            (digest,),
        ).fetchone()
    finally:
        con.close()
    assert row, "库中不存在该 refresh token 记录"
    expires_at = datetime.fromisoformat(row[0])
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return (expires_at - datetime.now(timezone.utc)).total_seconds()


class Test滚动刷新令牌:
    """登录与续约都必须签满策略值（30 天）"""

    def test_登录后刷新令牌为30天(self, client, env, fresh_session):
        data = decrypt_response(
            fresh_session,
            encrypted_request(
                client, fresh_session, "POST", "/api/v1/auth/login",
                {
                    "username": "alice",
                    "password": "Str0ngAlice@1",
                    # 旧客户端仍可能传该值：不得影响 refresh 时长
                    "requested_ttl_seconds": 2592000,
                },
            ),
        )
        assert data["status"] == "ok"
        remaining = _refresh_remaining_seconds(data["refresh_token"])
        assert abs(remaining - REFRESH_TOKEN_EXPIRE_DEFAULT_SECONDS) < 60
        assert data["expires_in"] == JWT_EXPIRE_MAX_SECONDS

    def test_连续续约都保持30天且access仍为1小时(
        self, client, env, fresh_session
    ):
        data = decrypt_response(
            fresh_session,
            encrypted_request(
                client, fresh_session, "POST", "/api/v1/auth/login",
                {"username": "alice", "password": "Str0ngAlice@1"},
            ),
        )
        assert data["status"] == "ok"
        fresh_session.token = data["token"]
        refresh = data["refresh_token"]

        for index in range(3):
            renewed = decrypt_response(
                fresh_session,
                encrypted_request(
                    client, fresh_session, "POST", "/api/v1/auth/renew",
                    {"refresh_token": refresh},
                ),
            )
            assert renewed["expires_in"] == JWT_EXPIRE_MAX_SECONDS, (
                f"第 {index + 1} 次续约的 Access TTL 被放宽了"
            )
            remaining = _refresh_remaining_seconds(renewed["refresh_token"])
            assert abs(remaining - REFRESH_TOKEN_EXPIRE_DEFAULT_SECONDS) < 60, (
                f"第 {index + 1} 次续约后 refresh token 只剩 {remaining:.0f}s，"
                "未保持 30 天滚动"
            )
            refresh = renewed["refresh_token"]
            fresh_session.token = renewed["token"]
