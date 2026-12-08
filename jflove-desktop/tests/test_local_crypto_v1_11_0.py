"""
本地配置加密测试（认证体系 v2.0，v1.11.0）

覆盖点：
  1. 加解密往返正确
  2. **磁盘上不出现明文**（token / refresh token / 任何业务字段）
  3. 错误密钥被拒绝
  4. 密文被篡改被拒绝
  5. 明文老文件向后兼容（升级不丢会话）
  6. DEK 长度/格式校验
  7. keyring 不可用时的降级路径
"""

from __future__ import annotations

import json
import os

import pytest

from src.utils import local_crypto


class Test加解密往返:
    """基本的加密 → 解密正确性"""

    def test_往返一致(self, tmp_path):
        dek = os.urandom(32)
        path = str(tmp_path / "session.json")
        data = {
            "token": "SECRET_JWT",
            "refresh_token": "SECRET_REFRESH",
            "username": "alice",
            "user_id": 7,
        }
        local_crypto.encrypt_file(path, data, dek)
        assert local_crypto.decrypt_file(path, dek) == data

    def test_文件不存在返回空字典(self, tmp_path):
        dek = os.urandom(32)
        assert local_crypto.decrypt_file(str(tmp_path / "nope.json"), dek) == {}


class Test磁盘不留明文:
    """
    **安全核心**：加密后的文件不得包含任何敏感明文。

    这是本特性存在的唯一理由 —— 一旦明文泄漏，"加密"就是自欺欺人。
    """

    def test_token不出现在磁盘(self, tmp_path):
        dek = os.urandom(32)
        path = str(tmp_path / "session.json")
        local_crypto.encrypt_file(
            path,
            {"token": "eyJhbGciOiJFUzI1NiJ9.SECRET_PAYLOAD.SIG",
             "refresh_token": "ANOTHER_SECRET_VALUE"},
            dek,
        )
        raw = open(path, encoding="utf-8").read()
        assert "eyJhbGciOiJFUzI1NiJ9" not in raw, "明文 JWT 出现在磁盘"
        assert "SECRET_PAYLOAD" not in raw
        assert "ANOTHER_SECRET_VALUE" not in raw, "明文 refresh token 出现在磁盘"

    def test_文件名与内容都是信封格式(self, tmp_path):
        dek = os.urandom(32)
        path = str(tmp_path / "session.json")
        local_crypto.encrypt_file(path, {"a": 1}, dek)
        envelope = json.loads(open(path, encoding="utf-8").read())
        assert set(envelope.keys()) >= {"v", "nonce", "ciphertext"}
        assert local_crypto.is_encrypted_file(path) is True


class Test密钥与完整性:
    """错误密钥、篡改都必须被拒绝"""

    def test_错误密钥被拒绝(self, tmp_path):
        path = str(tmp_path / "session.json")
        local_crypto.encrypt_file(path, {"token": "x"}, os.urandom(32))
        with pytest.raises(ValueError):
            local_crypto.decrypt_file(path, os.urandom(32))

    def test_篡改密文被拒绝(self, tmp_path):
        dek = os.urandom(32)
        path = str(tmp_path / "session.json")
        local_crypto.encrypt_file(path, {"token": "x"}, dek)

        envelope = json.loads(open(path, encoding="utf-8").read())
        # 翻转 ciphertext 最后一个字符，破坏 GCM tag
        ct = envelope["ciphertext"]
        envelope["ciphertext"] = ct[:-2] + ("AA" if ct[-2:] != "AA" else "BB")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(envelope, f)

        with pytest.raises(ValueError):
            local_crypto.decrypt_file(path, dek)


class Test向后兼容:
    """明文老文件必须还能读（升级不丢会话）"""

    def test_明文老文件可读(self, tmp_path):
        dek = os.urandom(32)
        path = str(tmp_path / "session.json")
        legacy = {"token": "OLD_PLAINTEXT_TOKEN", "username": "bob"}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(legacy, f)

        assert local_crypto.decrypt_file(path, dek) == legacy
        assert local_crypto.is_encrypted_file(path) is False

    def test_损坏JSON按空配置处理(self, tmp_path):
        dek = os.urandom(32)
        path = str(tmp_path / "session.json")
        open(path, "w", encoding="utf-8").write("{ not valid json")
        assert local_crypto.decrypt_file(path, dek) == {}


class TestDEK格式:
    """DEK 编解码与长度约束"""

    def test_dek_to_b64往返(self):
        dek = os.urandom(32)
        b64 = local_crypto.dek_to_b64(dek)
        import base64

        assert base64.b64decode(b64) == dek
        assert len(b64) == 44  # 32 字节的 Base64 长度

    def test_服务端下发长度非法被拒绝(self):
        import base64

        # 16 字节（AES-128 长度）不是本项目约定的 32 字节
        bad = base64.b64encode(b"x" * 16).decode()
        with pytest.raises(ValueError):
            local_crypto.save_dek_from_server(bad)


class TestKeyring降级:
    """
    v1.11.2：keyring 不可用时**不再降级明文**，改用 `storage/.local-dek`（0600）兜底。

    理由：需求 §5 明确「可用性不能靠明文换」——仍然加密，只是密钥来源改为本地文件。
    完整兜底/迁移/报告用例见 `test_local_crypto_v1_11_2.py`。
    """

    def test_keyring不可用时落本地密钥文件(self, monkeypatch, tmp_path):
        from src.config import settings

        monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", lambda: ("absent", None))
        monkeypatch.setattr(local_crypto, "_write_keyring_dek", lambda dek: False)
        monkeypatch.setattr(settings, "LOCAL_STORAGE_DIR", str(tmp_path))
        local_crypto.reset_dek_cache()

        # v1.11.2 第五轮复核 A 方案：读取路径不再自动生成，
        # 首启必须显式走 ensure_dek_for_first_run()
        dek, source = local_crypto.ensure_dek_for_first_run()
        assert len(dek) == 32
        assert source == "local-file"
        assert (tmp_path / ".local-dek").exists()
        # 读回路径应拿到同一把（不再创建）
        assert local_crypto.get_dek_with_source()[0] == dek
