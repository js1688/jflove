"""
桌面端会话恢复与滚动续约回归测试（v1.11.3）

锁定规则：
  1. 重启恢复必须把持久化的 `refresh_token` 载入内存（此前漏掉 ⇒ 永不续约）；
  2. Access Token 已过期时先用 refresh token 续约，成功则直接进入主界面；
  3. 只有续约失败才清空本地会话；
  4. 登录不再上传 `requested_ttl_seconds`（登录有效期下拉已移除）；
  5. `effective_expire_at()` 只取服务端 Access Token 的 exp。
"""

from __future__ import annotations

import time

import pytest

from src.services import auth_service
from src.utils import token_manager
from src.utils.http_client import ApiError
from src.utils.session import session_manager


@pytest.fixture(autouse=True)
def _reset_session():
    """每个用例前后都清空单例状态，避免串扰"""
    session_manager.clear()
    yield
    session_manager.clear()


@pytest.fixture
def store(monkeypatch):
    """把 session.json 换成内存 dict，避免读写真实用户凭据"""
    data: dict = {}

    def _read():
        return dict(data)

    def _write(payload):
        data.clear()
        data.update(payload)

    def _clear():
        data.clear()

    monkeypatch.setattr(auth_service, "_read_session_file", _read)
    monkeypatch.setattr(auth_service, "_write_session_file", _write)
    monkeypatch.setattr(auth_service, "_clear_saved_session", _clear)
    return data


def _prime(store: dict, token_expires_at: float) -> None:
    """写入一份"上次登录"的会话并持久化"""
    session_manager.server_url = "http://127.0.0.1:8989"
    session_manager.token = "OLD_ACCESS"
    session_manager.refresh_token = "OLD_REFRESH"
    session_manager.username = "alice"
    session_manager.role = "user"
    session_manager.user_id = 1
    session_manager.token_expires_at = token_expires_at
    auth_service._save_session()
    session_manager.clear()


def test_重启恢复保留refresh_token(store, monkeypatch):
    _prime(store, time.time() + 1800)
    monkeypatch.setattr(auth_service, "do_key_exchange", lambda url: None)
    monkeypatch.setattr(
        auth_service, "_is_session_accepted_by_server", lambda: True
    )

    assert auth_service.try_restore_session() is True
    assert session_manager.token == "OLD_ACCESS"
    assert session_manager.refresh_token == "OLD_REFRESH", (
        "恢复后 refresh_token 为空 ⇒ 之后无法自动续约"
    )


def test_access过期时先续约而不是清会话(store, monkeypatch):
    _prime(store, time.time() - 60)

    def _fake_renew(force=False):
        session_manager.token = "NEW_ACCESS"
        session_manager.refresh_token = "NEW_REFRESH"
        session_manager.token_expires_at = time.time() + 3600
        auth_service._save_session()
        return True

    monkeypatch.setattr(auth_service, "do_key_exchange", lambda url: None)
    monkeypatch.setattr(token_manager, "renew_now", _fake_renew)

    assert auth_service.try_restore_session() is True
    assert session_manager.token == "NEW_ACCESS"
    assert session_manager.refresh_token == "NEW_REFRESH"
    assert store.get("refresh_token") == "NEW_REFRESH"


def test_无refresh_token且access过期才要求重登(store, monkeypatch):
    _prime(store, time.time() - 60)
    store["refresh_token"] = ""
    monkeypatch.setattr(auth_service, "do_key_exchange", lambda url: None)

    assert auth_service.try_restore_session() is False
    assert "token" not in store


def test_服务端拒绝续约时清会话且内存不得假登录(store, monkeypatch):
    _prime(store, time.time() - 60)

    monkeypatch.setattr(auth_service, "do_key_exchange", lambda url: None)
    monkeypatch.setattr(token_manager, "renew_now", lambda force=False: False)
    monkeypatch.setattr(
        token_manager, "last_error",
        lambda: ApiError(401, "刷新令牌已过期，请重新登录"),
    )

    assert auth_service.try_restore_session() is False
    assert session_manager.is_logged_in() is False, (
        "失败关闭：内存会话必须清空，否则界面会以已登录进入死会话"
    )
    assert "token" not in store


def test_网络不可达时保留30天凭据(store, monkeypatch):
    """离线启动不应删除仍可能有效的 refresh token，联网后还能免登录恢复。"""
    _prime(store, time.time() - 60)

    monkeypatch.setattr(auth_service, "do_key_exchange", lambda url: None)
    monkeypatch.setattr(token_manager, "renew_now", lambda force=False: False)
    monkeypatch.setattr(token_manager, "last_error", lambda: None)

    assert auth_service.try_restore_session() is False
    assert session_manager.is_logged_in() is False
    assert store.get("refresh_token") == "OLD_REFRESH", (
        "网络失败不得删除本地 30 天凭据"
    )


def test_effective_expire_at只取token_exp(store):
    session_manager.token_expires_at = 9_000_000_000.0
    session_manager.key_exchange_time = 1_000_000.0
    assert session_manager.effective_expire_at() == 9_000_000_000.0
    session_manager.token_expires_at = 0.0
    assert session_manager.effective_expire_at() == 0.0


def test_登录不再上传有效期字段(monkeypatch):
    from unittest.mock import patch

    fake_token = (
        "eyJ0eXAiOiJKV1QiLCJhbGciOiJFUzI1NiJ9."
        "eyJzdWIiOiIxIiwidXNlcm5hbWUiOiJhbGljZSIsInJvbGUiOiJ1c2VyIiwiZXhwIjo5OTk5OTk5OTk5fQ."
        "sig"
    )
    response = {
        "token": fake_token,
        "username": "alice",
        "role": "user",
        "user_id": 1,
        "expires_in": 3600,
    }
    with patch("src.services.auth_service.http_client") as mock_client:
        mock_client.post.return_value = response
        with patch("src.services.auth_service._save_session"):
            auth_service.login("alice", "pwd")

    payload = mock_client.post.call_args.args[1]
    assert "requested_ttl_seconds" not in payload, (
        "登录有效期下拉已移除，客户端不得再上传该字段"
    )
    assert session_manager.refresh_token == ""
    assert session_manager.token_expires_at > 0


def test_恢复续约必须走单飞管理器不得直接调refresh_token(store, monkeypatch):
    """防重放：直接调 refresh_token() 会经 http_client.ensure_valid() 触发嵌套续约，
    外层再用旧令牌发一次 ⇒ 服务端判重放并吊销全部令牌。"""
    _prime(store, time.time() - 60)

    def _explode():
        raise AssertionError("恢复流程不得直接调用 auth_service.refresh_token()")

    def _fake_renew(force=False):
        session_manager.token = "NEW_ACCESS"
        session_manager.refresh_token = "NEW_REFRESH"
        session_manager.token_expires_at = time.time() + 3600
        return True

    monkeypatch.setattr(auth_service, "do_key_exchange", lambda url: None)
    monkeypatch.setattr(auth_service, "refresh_token", _explode)
    monkeypatch.setattr(token_manager, "renew_now", _fake_renew)

    assert auth_service.try_restore_session() is True
    assert session_manager.token == "NEW_ACCESS"
