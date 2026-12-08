"""
v1.1.1 登录有效期持久化测试
v1.1.5 重构：改用 JSON 文件存储替代 QSettings

覆盖点：
  1. save / load_local_session_max_seconds 的 JSON 文件往返
  2. 不存在记录时返回默认值
  3. 损坏配置回退到默认值
"""

from __future__ import annotations

import json
import os
import tempfile

import pytest

from src.config.settings import LOCAL_SESSION_TTL_DEFAULT
from src.services import auth_service


@pytest.fixture(autouse=True)
def _isolate_session_file(monkeypatch):
    """每个用例使用独立的临时 session.json 文件，避免串扰"""
    tmp_dir = tempfile.mkdtemp()
    tmp_file = os.path.join(tmp_dir, "session.json")
    monkeypatch.setattr("src.services.auth_service._SESSION_FILE", tmp_file)
    # v1.11.2：keyring 不可用时 DEK 兜底文件也写这个临时目录，不碰真实用户数据
    from src.config import settings
    from src.utils import local_crypto

    monkeypatch.setattr(settings, "LOCAL_STORAGE_DIR", tmp_dir)
    local_crypto.reset_dek_cache()
    yield
    # 清理临时目录
    try:
        os.remove(tmp_file)
        os.rmdir(tmp_dir)
    except Exception:
        pass


class TestLocalSessionMaxSecondsPersistence:

    def test_未保存时load返回默认值(self) -> None:
        assert auth_service.load_local_session_max_seconds() == LOCAL_SESSION_TTL_DEFAULT

    def test_save后load能拿到原值(self) -> None:
        auth_service.save_local_session_max_seconds(7200)
        assert auth_service.load_local_session_max_seconds() == 7200

    def test_save后可正确读回值(self) -> None:
        """
        v1.11.0 起 session.json 改为**加密存储**，因此不能再直接 `json.load`
        断言明文键 —— 改为通过公开读取接口验证值正确，并额外断言
        「磁盘上确实是密文」。

        （原用例直接读明文 JSON，属加密改造后必然过期的旧期望。）
        """
        auth_service.save_local_session_max_seconds(28800)
        assert auth_service.load_local_session_max_seconds() == 28800

        # 磁盘上必须是加密信封，且不含明文键
        with open(auth_service._SESSION_FILE, "r", encoding="utf-8") as f:
            raw = f.read()
        envelope = json.loads(raw)
        assert "nonce" in envelope and "ciphertext" in envelope, (
            "session.json 未加密（信封格式缺失）"
        )
        assert "local_session_max_seconds" not in raw, (
            "session.json 出现明文键，加密未生效"
        )

    def test_损坏值回退默认(self) -> None:
        # 直接写一个损坏的 JSON
        os.makedirs(os.path.dirname(auth_service._SESSION_FILE), exist_ok=True)
        with open(auth_service._SESSION_FILE, "w", encoding="utf-8") as f:
            json.dump({"local_session_max_seconds": "not-a-number"}, f)
        assert auth_service.load_local_session_max_seconds() == LOCAL_SESSION_TTL_DEFAULT

    def test_non_existent_file_returns_default(self) -> None:
        """文件不存在时返回默认值"""
        assert auth_service.load_local_session_max_seconds() == LOCAL_SESSION_TTL_DEFAULT
