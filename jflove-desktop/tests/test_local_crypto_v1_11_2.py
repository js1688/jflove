"""
v1.11.2 本地存储全量加密用例（统一读写 helper + 启动迁移 + 状态/自检 + 桥）

覆盖点（对应需求 FR-3 / 设计 §3.3~§3.4）：
  1. `write_json` 落盘是紧凑 AES-256-GCM 信封 `{"v":1,"nonce":...,"ciphertext":...}`、
     权限 0600、磁盘不含 JWT 明文；
  2. `read_json` 往返（dict / list / 中文）；文件缺失返回 default 且**不创建文件**；
  3. 明文旧文件读取时**就地迁移**为密文且数据不丢；
  4. keyring 不可用 ⇒ `storage/.local-dek`（0600）兜底，仍能加解密；
  5. `migrate_storage_files`：全量迁移、排除 `scratch/` 与 `*.migrated`、**幂等**、
     非法 JSON 不删数据只记错误；
  6. `storage_encryption_report` 的字段与明文统计；`self_test` 的往返与扫描；
  7. `auth_service` 的明文降级 fallback 已删除（加密失败**不落明文**）；
  8. 桥 `security.localEncryptionStatus` / `localEncryptionSelfTest` 已登记且可调用。

测试全部在 `tmp_path` 下注入 `settings.LOCAL_STORAGE_DIR`，**绝不写真实用户目录**。
"""

from __future__ import annotations

import json
import os
import stat

import pytest

from src.bridge import bridge as bridge_mod
from src.config import settings
from src.utils import local_crypto


@pytest.fixture(autouse=True)
def _isolate_storage(tmp_path, monkeypatch):
    """把 storage 目录与 DEK 缓存都隔离到临时目录（不碰真实用户数据）。"""
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(settings, "LOCAL_STORAGE_DIR", str(storage))
    local_crypto.reset_dek_cache()
    yield storage
    local_crypto.reset_dek_cache()


@pytest.fixture
def _no_keyring(monkeypatch):
    """强制 keyring 不可用，验证「本地密钥文件兜底」路径（首启允许创建）。"""
    monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", lambda: ("absent", None))
    monkeypatch.setattr(local_crypto, "_write_keyring_dek", lambda dek: False)
    local_crypto.reset_dek_cache()
    local_crypto.clear_undecryptable_markers()
    # A 方案后首启需显式走 ensure_dek_for_first_run
    local_crypto.ensure_dek_for_first_run()
    return None


def _plain_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


class TestWriteJson:
    """`write_json` 的磁盘形态：信封 + 0600 + 无明文"""

    def test_落盘为紧凑信封(self, _isolate_storage):
        path = str(_isolate_storage / "session.json")
        local_crypto.write_json(
            path, {"token": "eyJhbGciOiJFUzI1NiJ9.SECRET", "refresh_token": "R_SECRET"},
        )
        raw = _plain_text(path)
        # 验收判据：cat 输出就是 {"v":1,"nonce":...,"ciphertext":...}
        assert raw.startswith('{"v":1,"nonce":"')
        assert '"ciphertext":"' in raw
        envelope = json.loads(raw)
        assert set(envelope.keys()) == {"v", "nonce", "ciphertext"}
        assert envelope["v"] == 1

    def test_磁盘不含JWT明文(self, _isolate_storage):
        path = str(_isolate_storage / "session.json")
        local_crypto.write_json(
            path, {"token": "eyJhbGciOiJFUzI1NiJ9.SECRET_PAYLOAD.SIG", "username": "alice"},
        )
        raw = _plain_text(path)
        for secret in ("eyJhbGciOiJFUzI1NiJ9", "SECRET_PAYLOAD", "alice"):
            assert secret not in raw, f"明文 {secret!r} 出现在磁盘"

    @pytest.mark.skipif(os.name != "posix", reason="Windows 上 chmod 语义有限")
    def test_敏感文件权限0600(self, _isolate_storage):
        path = str(_isolate_storage / "server_history.json")
        local_crypto.write_json(path, ["http://127.0.0.1:8989"])
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


class TestReadJson:
    """读取：密文解密 / 明文迁移 / 默认值"""

    def test_加密往返_字典与列表(self, _isolate_storage):
        d_path = str(_isolate_storage / "a.json")
        l_path = str(_isolate_storage / "b.json")
        data = {"mounts": [{"name": "中文目录", "enabled": True}], "n": 3}
        items = ["http://a:8989", "http://b:8989"]
        local_crypto.write_json(d_path, data)
        local_crypto.write_json(l_path, items)
        assert local_crypto.read_json(d_path) == data
        assert local_crypto.read_json(l_path) == items

    def test_文件不存在返回默认值且不创建文件(self, _isolate_storage):
        path = str(_isolate_storage / "missing.json")
        assert local_crypto.read_json(path, {}) == {}
        assert local_crypto.read_json(path, ["x"]) == ["x"]
        assert local_crypto.read_json(path) is None
        assert not os.path.exists(path), "read_json 不应创建不存在的文件"

    def test_明文旧文件读取时就地迁移且数据不丢(self, _isolate_storage):
        path = str(_isolate_storage / "sync_configs_alice.json")
        legacy = {"configs": [{"id": "abc123", "name": "旧配置", "auto_sync": True}]}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(legacy, f, ensure_ascii=False)

        assert local_crypto.is_encrypted_file(path) is False
        assert local_crypto.read_json(path) == legacy

        # 迁移已发生：文件变成信封，且数据可再次读出
        assert local_crypto.is_encrypted_file(path) is True
        assert local_crypto.read_json(path) == legacy
        assert "旧配置" not in _plain_text(path)

    def test_损坏JSON返回默认值(self, _isolate_storage):
        path = str(_isolate_storage / "broken.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{ not json")
        assert local_crypto.read_json(path, {}) == {}

    def test_错误密钥无法解密时抛错(self, _isolate_storage, monkeypatch, tmp_path):
        path = str(_isolate_storage / "foreign.json")
        local_crypto.encrypt_file(path, {"token": "x"}, os.urandom(32))
        # 没有任何候选密钥能解开它（storage 里无密钥文件、keyring 置空）
        monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", lambda: ("absent", None))
        monkeypatch.setattr(local_crypto, "_read_local_dek", lambda: None)
        with pytest.raises(local_crypto.LocalCryptoError):
            local_crypto.read_json(path)


class TestKeyFileFallback:
    """keyring 不可用 ⇒ `storage/.local-dek`（0600）兜底，**不落明文**"""

    def test_兜底密钥文件生成且保持0600(self, _isolate_storage, _no_keyring):
        dek, source = local_crypto.get_dek_with_source()
        assert source == "local-file"
        assert len(dek) == 32
        dek_file = _isolate_storage / ".local-dek"
        assert dek_file.exists()
        if os.name == "posix":
            assert stat.S_IMODE(os.stat(str(dek_file)).st_mode) == 0o600

    def test_兜底后仍可加密解密(self, _isolate_storage, _no_keyring):
        path = str(_isolate_storage / "session.json")
        local_crypto.write_json(path, {"token": "eyJ_FALLBACK"})
        assert "eyJ_FALLBACK" not in _plain_text(path)
        assert local_crypto.read_json(path) == {"token": "eyJ_FALLBACK"}

    def test_缓存失效后从密钥文件读回同一DEK(self, _isolate_storage, _no_keyring):
        dek1, _ = local_crypto.get_dek_with_source()
        local_crypto.reset_dek_cache()
        dek2, source = local_crypto.get_dek_with_source()
        assert source == "local-file"
        assert dek1 == dek2

    def test_keyring与密钥文件都不可用时抛RuntimeError(self, _isolate_storage, monkeypatch):
        monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", lambda: ("absent", None))
        monkeypatch.setattr(local_crypto, "_write_keyring_dek", lambda dek: False)

        def _boom(_dek):
            raise OSError("磁盘只读")

        monkeypatch.setattr(local_crypto, "_write_local_dek", _boom)
        with pytest.raises(RuntimeError, match="本地加密不可用"):
            local_crypto.get_or_create_dek()


class TestMigrateStorageFiles:
    """启动迁移：全量、幂等、排除项不碰、坏文件不删"""

    @pytest.fixture
    def _storage_tree(self, _isolate_storage):
        storage = _isolate_storage
        (storage / "session.json").write_text(
            json.dumps({"token": "eyJ_LEGACY", "username": "alice"}), encoding="utf-8")
        (storage / "sub").mkdir()
        (storage / "sub" / "mounts_default.json").write_text(
            json.dumps({"mounts": [{"id": "m1"}]}), encoding="utf-8")
        # 已加密的文件
        local_crypto.write_json(str(storage / "server_history.json"), ["http://a:8989"])
        # 排除项：草稿目录 / 迁移标记 / 非 JSON
        (storage / "scratch").mkdir()
        (storage / "scratch" / "draft.json").write_text(
            json.dumps({"draft": "明文草稿"}, ensure_ascii=False), encoding="utf-8")
        (storage / "mounts_default.json.migrated").write_text("", encoding="utf-8")
        (storage / "notes.txt").write_text("不是 JSON", encoding="utf-8")
        return storage

    def test_全量迁移明文文件(self, _storage_tree):
        summary = local_crypto.migrate_storage_files(str(_storage_tree))
        assert summary["ok"] is True
        assert sorted(summary["migrated"]) == ["session.json", "sub/mounts_default.json"]
        assert summary["encrypted"] == 1
        assert summary["errors"] == []

        for rel in ("session.json", "sub/mounts_default.json"):
            assert local_crypto.is_encrypted_file(
                str(_storage_tree / rel)) is True, f"{rel} 未迁移为密文"

        # 数据不丢
        assert local_crypto.read_json(
            str(_storage_tree / "session.json"))["username"] == "alice"

    def test_迁移幂等(self, _storage_tree):
        first = local_crypto.migrate_storage_files(str(_storage_tree))
        second = local_crypto.migrate_storage_files(str(_storage_tree))
        assert second["migrated"] == [], "第二次迁移不应再有明文文件被改写"
        assert second["encrypted"] == first["encrypted"] + len(first["migrated"])

    def test_排除草稿与迁移标记(self, _storage_tree):
        local_crypto.migrate_storage_files(str(_storage_tree))
        draft = _storage_tree / "scratch" / "draft.json"
        # 草稿必须保持明文（v1.6 需求：草稿明文 + 清空入口）
        assert "明文草稿" in _plain_text(str(draft))
        assert local_crypto.is_encrypted_file(str(draft)) is False
        assert _plain_text(str(_storage_tree / "notes.txt")) == "不是 JSON"

    def test_非法JSON记错误且不删除(self, _isolate_storage):
        broken = _isolate_storage / "broken.json"
        broken.write_text("{ not json", encoding="utf-8")
        summary = local_crypto.migrate_storage_files(str(_isolate_storage))
        assert summary["ok"] is False
        assert summary["errors"][0]["name"] == "broken.json"
        assert broken.exists(), "迁移失败不得删除原文件"


class TestReportAndSelfTest:
    """状态报告与自检（设置页「本地存储加密」卡片的数据源）"""

    def test_明文字段与计数(self, _isolate_storage):
        local_crypto.write_json(str(_isolate_storage / "a.json"), {"x": 1})
        (_isolate_storage / "plain.json").write_text(
            json.dumps({"token": "eyJ_PLAIN"}), encoding="utf-8")
        report = local_crypto.storage_encryption_report()

        assert report["storage_dir"] == str(_isolate_storage)
        assert report["ok"] is False
        assert report["plaintext_files"] == ["plain.json"]
        assert report["plaintext"] == report["plaintext_files"]
        names = {f["name"]: f for f in report["files"]}
        assert names["a.json"]["encrypted"] is True
        assert names["plain.json"]["encrypted"] is False
        assert names["plain.json"]["bytes"] > 0
        assert report["checked_at"]

    def test_全部密文时ok为真且排除项不计入(self, _isolate_storage):
        local_crypto.write_json(str(_isolate_storage / "a.json"), {"x": 1})
        (_isolate_storage / "scratch").mkdir()
        (_isolate_storage / "scratch" / "s.json").write_text("{}", encoding="utf-8")
        report = local_crypto.storage_encryption_report()
        assert report["ok"] is True
        assert [f["name"] for f in report["files"]] == ["a.json"]
        assert "scratch" in report["excluded"]

    def test_dek来源为本地文件(self, _isolate_storage, _no_keyring):
        local_crypto.write_json(str(_isolate_storage / "a.json"), {"x": 1})
        assert local_crypto.storage_encryption_report()["dek_source"] == "local-file"

    def test_自检往返通过(self, _isolate_storage):
        local_crypto.write_json(str(_isolate_storage / "a.json"), {"x": 1})
        result = local_crypto.self_test()
        assert result["ok"] is True
        assert result["round_trip"] is True
        assert result["plaintext_count"] == 0
        assert "通过" in result["message"]
        # 自检不得在 storage 里留下任何临时文件（.local-dek 只在 keyring 不可用时存在）
        names = sorted(p.name for p in _isolate_storage.iterdir())
        expected = sorted(["a.json", ".local-dek"])
        if not (_isolate_storage / ".local-dek").exists():
            expected = ["a.json"]
        assert names == expected

    def test_存在明文时自检失败(self, _isolate_storage):
        (_isolate_storage / "plain.json").write_text("{}", encoding="utf-8")
        result = local_crypto.self_test()
        assert result["ok"] is False
        assert result["round_trip"] is True
        assert result["plaintext_count"] == 1


class TestAuthServiceNoPlaintextFallback:
    """`auth_service` 必须删除明文降级 fallback（需求 §5 / 宪法「不落明文」）"""

    def test_session写入为密文信封(self, _isolate_storage, monkeypatch):
        from src.services import auth_service

        path = str(_isolate_storage / "session.json")
        monkeypatch.setattr(auth_service, "_SESSION_FILE", path)
        auth_service._write_session_file({"token": "eyJ_SESSION", "username": "alice"})
        raw = _plain_text(path)
        assert "eyJ_SESSION" not in raw
        assert json.loads(raw)["v"] == 1
        assert auth_service._read_session_file() == {
            "token": "eyJ_SESSION", "username": "alice"}

    def test_加密失败不落明文(self, _isolate_storage, monkeypatch):
        from src.services import auth_service

        path = str(_isolate_storage / "session.json")
        monkeypatch.setattr(auth_service, "_SESSION_FILE", path)

        def _boom(_path, _data):
            raise RuntimeError("加密不可用")

        monkeypatch.setattr(local_crypto, "write_json", _boom)
        auth_service._write_session_file({"token": "eyJ_SHOULD_NOT_LAND"})
        assert not os.path.exists(path), "加密失败后不得退回明文写盘"


class TestServiceWiring:
    """各 service 的落盘统一走 helper（抽查三个最易残留明文的位置）"""

    def test_快捷键偏好落盘为密文(self, _isolate_storage, monkeypatch):
        from src.bridge import editor as editor_bridge

        path = str(_isolate_storage / "shortcuts.json")
        monkeypatch.setattr(settings, "SHORTCUTS_FILE", path)
        payload = {"version": 1, "bindings": {"file.save": "Ctrl+S"}}
        editor_bridge._h_editor_shortcuts_save(payload)
        assert "Ctrl+S" not in _plain_text(path)
        assert editor_bridge._h_editor_shortcuts_load({}) == payload

    def test_文件关联偏好落盘为密文(self, _isolate_storage, monkeypatch):
        from src.services import file_assoc_service

        path = str(_isolate_storage / "file_assoc.json")
        monkeypatch.setattr(settings, "FILE_ASSOC_FILE", path)
        # 直接验证写入路径（读取路径由既有 v1.6.0 用例覆盖）
        file_assoc_service._write_selected(["json", "log"])
        assert "selected" not in _plain_text(path)
        assert local_crypto.read_json(path) == {
            "version": file_assoc_service.CONFIG_VERSION, "selected": ["json", "log"]}

    def test_服务端地址历史落盘为密文(self, _isolate_storage, monkeypatch):
        from pathlib import Path

        from src.services import server_history_service

        hist = Path(_isolate_storage) / "server_history.json"
        monkeypatch.setattr(server_history_service, "_HISTORY_FILE", hist)
        server_history_service.record("http://127.0.0.1:8989")
        assert "127.0.0.1" not in _plain_text(str(hist))
        assert server_history_service.list_history() == ["http://127.0.0.1:8989"]


class TestBridgeRegistration:
    """桥 `security.*` 的登记与契约（渲染层唯一的状态来源）"""

    def test_两个方法已登记且不在主线程集合(self):
        assert "localEncryptionStatus" in bridge_mod.WHITELIST["security"]
        assert "localEncryptionSelfTest" in bridge_mod.WHITELIST["security"]
        main_thread = (
            bridge_mod.media_bridge.MAIN_THREAD_METHODS
            | bridge_mod.sync_bridge.MAIN_THREAD_METHODS
            | bridge_mod.transfer_bridge.MAIN_THREAD_METHODS
            | bridge_mod.editor_bridge.MAIN_THREAD_METHODS
            | bridge_mod.remote_bridge.MAIN_THREAD_METHODS
        )
        assert ("security", "localEncryptionStatus") not in main_thread
        assert ("security", "localEncryptionSelfTest") not in main_thread

    def test_状态方法返回报告(self, _isolate_storage):
        result = bridge_mod._h_security_local_encryption_status({})
        for key in ("ok", "dek_source", "files", "plaintext_files",
                    "excluded", "storage_dir", "checked_at"):
            assert key in result
        # 不返回任何密钥内容（宪法 §9.6）
        assert ".local-dek" not in json.dumps(result["files"], ensure_ascii=False)

    def test_自检方法返回结果(self, _isolate_storage):
        result = bridge_mod._h_security_local_encryption_self_test({})
        for key in ("ok", "round_trip", "plaintext_count", "message"):
            assert key in result


class TestServerDekAdoption:
    """服务端下发旧 DEK（换机恢复）时，必须先重加密再切换。"""

    def test_切换服务端DEK前重加密本地配置(self, _isolate_storage, monkeypatch):
        import base64

        # 内存版 keyring：切换后必须仍然只保留一把 DEK，避免读到旧钥匙
        store: dict[str, bytes] = {}
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state",
            lambda: (("ok", store["dek"]) if store.get("dek") else ("absent", None)),
        )
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek",
            lambda dek: (store.__setitem__("dek", dek), True)[1],
        )
        local_crypto.reset_dek_cache()

        path = str(_isolate_storage / "session.json")
        data = {"token": "SECRET_JWT", "username": "alice"}
        local_crypto.write_json(path, data)
        old_dek = local_crypto.get_or_create_dek()
        assert local_crypto.read_json(path) == data

        new_dek = os.urandom(32)
        local_crypto.save_dek_from_server(base64.b64encode(new_dek).decode())

        # 切换后仍可解密，且 DEK 已变成服务端下发的那把
        assert local_crypto.read_json(path) == data
        assert local_crypto.get_or_create_dek() == new_dek
        assert store["dek"] == new_dek
        assert old_dek != new_dek


class TestDekSwitchFailurePaths:
    """审查 S-1/S-2：切换 DEK 失败时本地数据必须保持可解。"""

    @pytest.fixture
    def _mem_keyring(self, monkeypatch):
        store: dict[str, bytes] = {}
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state",
            lambda: (("ok", store["dek"]) if store.get("dek") else ("absent", None)),
        )
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek",
            lambda dek: (store.__setitem__("dek", dek), True)[1],
        )
        local_crypto.reset_dek_cache()
        return store

    def _foreign_file(self, storage, name: str, dek: bytes) -> None:
        import base64 as b64

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = os.urandom(12)
        ct = AESGCM(dek).encrypt(nonce, b'{"x":1}', None)
        with open(os.path.join(str(storage), name), "w", encoding="utf-8") as f:
            json.dump({
                "v": 1,
                "nonce": b64.b64encode(nonce).decode(),
                "ciphertext": b64.b64encode(ct).decode(),
            }, f)

    def test_有外来密钥文件时整体放弃且磁盘不变(self, _isolate_storage, _mem_keyring):
        import base64 as b64

        path = str(_isolate_storage / "session.json")
        local_crypto.write_json(path, {"token": "SECRET"})
        old_dek = local_crypto.get_or_create_dek()
        self._foreign_file(_isolate_storage, "z_foreign.json", os.urandom(32))

        before = {
            n: open(os.path.join(str(_isolate_storage), n), encoding="utf-8").read()
            for n in os.listdir(str(_isolate_storage))
        }
        with pytest.raises(RuntimeError):
            local_crypto.save_dek_from_server(b64.b64encode(os.urandom(32)).decode())

        after = {
            n: open(os.path.join(str(_isolate_storage), n), encoding="utf-8").read()
            for n in os.listdir(str(_isolate_storage))
        }
        assert before == after, "切换被放弃时磁盘不得被修改"
        assert _mem_keyring["dek"] == old_dek, "本机密钥不得被替换"
        assert local_crypto.read_json(path) == {"token": "SECRET"}

    def test_新密钥写不进本机时数据仍可解(self, _isolate_storage, _mem_keyring, monkeypatch):
        import base64 as b64

        path = str(_isolate_storage / "session.json")
        local_crypto.write_json(path, {"token": "SECRET"})
        local_crypto.get_or_create_dek()
        before = open(path, encoding="utf-8").read()

        monkeypatch.setattr(local_crypto, "_write_keyring_dek", lambda dek: False)

        def _boom(_dek):
            raise OSError("mock disk full")

        monkeypatch.setattr(local_crypto, "_write_local_dek", _boom)

        with pytest.raises(RuntimeError):
            local_crypto.save_dek_from_server(b64.b64encode(os.urandom(32)).decode())

        assert open(path, encoding="utf-8").read() == before
        assert local_crypto.read_json(path) == {"token": "SECRET"}

    def test_状态报告对不可解文件必须报失败(self, _isolate_storage, _mem_keyring):
        self._foreign_file(_isolate_storage, "corrupt.json", os.urandom(32))
        report = local_crypto.storage_encryption_report()
        assert report["ok"] is False
        assert report["undecryptable_files"] == ["corrupt.json"]
        result = local_crypto.self_test()
        assert result["ok"] is False
        assert result["undecryptable_count"] == 1

    def test_密钥库条目损坏时不得静默生成新密钥(self, _isolate_storage, monkeypatch):
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state", lambda: ("error", None),
        )
        local_crypto.reset_dek_cache()
        with pytest.raises(local_crypto.LocalCryptoError):
            local_crypto.get_or_create_dek()


class TestRecheckRegressions:
    """复核报告 N-1~N-6 的回归（每条都必须"能失败"）。"""

    @pytest.fixture
    def _mem_keyring(self, monkeypatch):
        store: dict[str, bytes] = {}
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state",
            lambda: (("ok", store["dek"]) if store.get("dek") else ("absent", None)),
        )
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek",
            lambda dek: (store.__setitem__("dek", dek), True)[1],
        )
        local_crypto.reset_dek_cache()
        local_crypto.clear_undecryptable_markers()
        return store

    # ── N-1：空 storage 时也必须落实服务端 DEK ──
    def test_N1_空目录也落实服务端DEK(self, _isolate_storage, _mem_keyring):
        import base64 as b64

        # 先在本机生成一把（模拟全新设备首次登录）
        local_crypto.get_or_create_dek()
        local_dek = _mem_keyring["dek"]

        server_dek = os.urandom(32)
        local_crypto.save_dek_from_server(b64.b64encode(server_dek).decode())

        assert _mem_keyring["dek"] == server_dek, "空 storage 时也必须落实服务端 DEK"
        assert _mem_keyring["dek"] != local_dek
        assert local_crypto.get_or_create_dek() == server_dek

    def test_N1_只有明文旧文件也落实DEK(self, _isolate_storage, _mem_keyring):
        import base64 as b64

        with open(os.path.join(str(_isolate_storage), "legacy.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"old": True}, f)
        local_crypto.get_or_create_dek()
        server_dek = os.urandom(32)
        local_crypto.save_dek_from_server(b64.b64encode(server_dek).decode())
        assert _mem_keyring["dek"] == server_dek

    # ── N-3：回滚失败时必须明说「可能不可解」 ──
    def test_N3_回滚失败文案不得谎称未受影响(self, _isolate_storage, _mem_keyring, monkeypatch):
        import base64 as b64

        # 两个文件：第一个替换成功、第二个失败 ⇒ 真的"半更新"，
        # 此时若回滚也失败，才是有数据风险的真实场景
        a = os.path.join(str(_isolate_storage), "a.json")
        b = os.path.join(str(_isolate_storage), "b.json")
        local_crypto.write_json(a, {"k": "a"})
        local_crypto.write_json(b, {"k": "b"})
        local_crypto.get_or_create_dek()

        real_replace = os.replace
        state = {"n": 0}

        def _flaky_replace(src, dst):
            if str(src).endswith(local_crypto._REKEY_SUFFIX):
                state["n"] += 1
                if state["n"] >= 2:      # 第一个成功，第二个失败
                    raise OSError("mock replace failure")
            return real_replace(src, dst)

        monkeypatch.setattr(os, "replace", _flaky_replace)

        # staging 写成功；回滚写旧 DEK 时失败（磁盘满场景）
        calls = {"n": 0}
        real_encrypt = local_crypto.encrypt_file

        def _flaky_encrypt(path, data, dek):
            calls["n"] += 1
            if calls["n"] > 2:           # 前两次是 staging
                raise OSError("mock disk full")
            return real_encrypt(path, data, dek)

        monkeypatch.setattr(local_crypto, "encrypt_file", _flaky_encrypt)
        # 连 keyring 写回旧钥也失败 ⇒ 回滚彻底失败
        monkeypatch.setattr(local_crypto, "_write_keyring_dek", lambda d: False)
        monkeypatch.setattr(local_crypto, "_write_local_dek", lambda d: None)

        with pytest.raises(RuntimeError) as exc:
            local_crypto.save_dek_from_server(b64.b64encode(os.urandom(32)).decode())
        msg = str(exc.value)
        assert "回滚未成功" in msg, f"回滚失败必须明说，实际文案：{msg}"
        assert "仍可解" not in msg, f"回滚失败不得给安全文案：{msg}"

    # ── N-4：keyring 条目坏但 .local-dek 可用 → 必须回落成功 ──
    def test_N4_keyring坏但兜底文件可用时仍可解密(self, _isolate_storage, monkeypatch):
        # 先造一把兜底文件（keyring 完全不可用）
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state", lambda: ("absent", None),
        )
        monkeypatch.setattr(local_crypto, "_write_keyring_dek", lambda dek: False)
        local_crypto.reset_dek_cache()
        dek = local_crypto.get_or_create_dek()
        path = str(_isolate_storage / "session.json")
        local_crypto.write_json(path, {"token": "REAL"})
        assert os.path.exists(local_crypto._local_dek_path()), "兜底文件应存在"

        # 再让 keyring 报 error（兜底文件仍在）
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state", lambda: ("error", None),
        )
        local_crypto.reset_dek_cache()

        assert local_crypto.get_or_create_dek() == dek, "必须回落到 .local-dek"
        assert local_crypto.read_json(path) == {"token": "REAL"}

    def test_N4_状态报告在密钥异常时不得整块抛错(self, _isolate_storage, monkeypatch):
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state", lambda: ("error", None),
        )
        local_crypto.reset_dek_cache()
        report = local_crypto.storage_encryption_report()  # 不得抛错
        assert isinstance(report, dict)
        assert "dek_source" in report

    # ── N-5：故障恢复后必须能重新写入 ──
    def test_N5_故障恢复后可重新写入(self, _isolate_storage, _mem_keyring):
        path = str(_isolate_storage / "sync.json")
        local_crypto.write_json(path, {"configs": [{"id": "A"}]})
        good = _mem_keyring["dek"]

        # 模拟密钥瞬时错乱 → 读取失败并打标
        _mem_keyring["dek"] = os.urandom(32)
        local_crypto.reset_dek_cache()
        ok, _ = local_crypto.read_json_or_none(path)
        assert ok is False
        assert local_crypto.is_undecryptable(path)

        # 恢复密钥后：读取恢复 + 允许再次写入（标记自动解除）
        _mem_keyring["dek"] = good
        local_crypto.reset_dek_cache()
        assert local_crypto.write_json_guarded(path, {"configs": [{"id": "B"}]}) is True
        assert local_crypto.read_json(path) == {"configs": [{"id": "B"}]}

    # ── N-6：shortcuts 不得在解不开时被覆盖 ──
    def test_N6_快捷键解不开时拒绝覆盖(self, _isolate_storage, _mem_keyring, monkeypatch):
        from src.bridge import editor
        from src.config import settings

        path = os.path.join(str(_isolate_storage), "shortcuts.json")
        monkeypatch.setattr(settings, "SHORTCUTS_FILE", path)
        local_crypto.write_json(path, {"version": 3, "bindings": {"save": "Ctrl+S"}})
        before = open(path, encoding="utf-8").read()

        _mem_keyring["dek"] = os.urandom(32)
        local_crypto.reset_dek_cache()

        loaded = editor._h_editor_shortcuts_load({})
        assert loaded == {"version": 0, "bindings": {}}, "解不开时回落默认键位"

        with pytest.raises(ValueError):
            editor._h_editor_shortcuts_save({"version": 1, "bindings": {"save": "Ctrl+K"}})
        assert open(path, encoding="utf-8").read() == before, "原文件不得被覆盖"

    # ── N-2：staging 残留必须可自愈 ──
    def test_N2_staging残留会被清理(self, _isolate_storage, _mem_keyring):
        path = os.path.join(str(_isolate_storage), "a.json")
        local_crypto.write_json(path, {"k": "a"})
        leftover = path + local_crypto._REKEY_SUFFIX
        with open(leftover, "w", encoding="utf-8") as f:
            f.write('{"v":1,"nonce":"x","ciphertext":"y"}')

        import base64 as b64

        local_crypto.save_dek_from_server(b64.b64encode(os.urandom(32)).decode())
        assert not os.path.exists(leftover), "残留 staging 必须被清理"


class TestSecondRecheckRegressions:
    """第二轮复核 G-1/G-2/G-3/G-5/G-11 的回归（每条都必须能失败）。"""

    @pytest.fixture
    def _mem_keyring(self, monkeypatch):
        store: dict[str, bytes] = {}
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state",
            lambda: (("ok", store["dek"]) if store.get("dek") else ("absent", None)),
        )
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek",
            lambda dek: (store.__setitem__("dek", dek), True)[1],
        )
        local_crypto.reset_dek_cache()
        local_crypto.clear_undecryptable_markers()
        return store

    # ── G-1：阶段 2 后中断，.rekey 是唯一副本，必须反向替换而不是删除 ──
    def test_G1_残留副本必须能救回数据(self, _isolate_storage, _mem_keyring):
        a = os.path.join(str(_isolate_storage), "a.json")
        local_crypto.write_json(a, {"k": "a"})
        old = _mem_keyring["dek"]

        new = os.urandom(32)
        local_crypto._persist_dek(new)          # 模拟阶段 2 已完成
        # 模拟阶段 3a 写出 staging 后被 kill（正式文件仍是旧 DEK）
        local_crypto.encrypt_file(a + local_crypto._REKEY_SUFFIX, {"k": "a"}, new)
        # D-3：恢复必须凭 journal（记录目标 DEK 指纹），否则不自动覆盖
        local_crypto._write_journal(str(_isolate_storage), new, ["a.json"])

        assert local_crypto._decryptable(a) is False, "正式文件此时应已打不开"
        assert local_crypto._decryptable(a + local_crypto._REKEY_SUFFIX) is True

        result = local_crypto._recover_rekey_leftovers(str(_isolate_storage))
        assert result["recovered"] == 1, "必须用残留副本恢复，而不是删除"
        assert local_crypto.read_json(a) == {"k": "a"}
        assert not os.path.exists(a + local_crypto._REKEY_SUFFIX)
        assert old != new

    def test_G1_正式文件可解时残留才可删(self, _isolate_storage, _mem_keyring):
        a = os.path.join(str(_isolate_storage), "a.json")
        local_crypto.write_json(a, {"k": "a"})
        dek = _mem_keyring["dek"]
        # 残留与正式文件同用当前 DEK（多余副本）
        local_crypto.encrypt_file(a + local_crypto._REKEY_SUFFIX, {"k": "a"}, dek)
        result = local_crypto._recover_rekey_leftovers(str(_isolate_storage))
        assert result["discarded"] == 1
        assert local_crypto.read_json(a) == {"k": "a"}

    # ── G-2：真实 keyring 读故障不得静默换钥 ──
    def test_G2_keyring读故障不得静默换钥(self, _isolate_storage, monkeypatch):
        store = {"dek": None}

        def _ok_state():
            return ("ok", store["dek"]) if store["dek"] else ("absent", None)

        monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", _ok_state)
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek",
            lambda dek: (store.__setitem__("dek", dek), True)[1],
        )
        local_crypto.reset_dek_cache()
        dek_a = local_crypto.get_or_create_dek()
        path = os.path.join(str(_isolate_storage), "s.json")
        local_crypto.write_json(path, {"token": "REAL"})

        # 瞬时读故障：必须报 error，而不是 absent
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state", lambda: ("error", None),
        )
        monkeypatch.setattr(local_crypto, "_write_local_dek", lambda d: None)
        local_crypto.reset_dek_cache()

        with pytest.raises(local_crypto.LocalCryptoError):
            local_crypto.get_or_create_dek()
        assert store["dek"] == dek_a, "keyring 条目不得被覆盖"

        # 恢复后可解
        monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", _ok_state)
        local_crypto.reset_dek_cache()
        assert local_crypto.read_json(path) == {"token": "REAL"}

    # ── G-3：keyring 更新时必须同步兜底文件 ──
    def test_G3_换钥时同步兜底密钥文件(self, _isolate_storage, _mem_keyring):
        import base64 as b64
        import json as _json

        # 先造一个"陈旧"的兜底文件
        stale = os.urandom(32)
        with open(local_crypto._local_dek_path(), "w", encoding="ascii") as f:
            f.write(b64.b64encode(stale).decode())

        local_crypto.get_or_create_dek()
        new = os.urandom(32)
        local_crypto.save_dek_from_server(b64.b64encode(new).decode())

        with open(local_crypto._local_dek_path(), "r", encoding="ascii") as f:
            on_disk = b64.b64decode(_json.loads(_json.dumps(f.read().strip())))
        assert on_disk == new, "兜底文件必须同步为当前 DEK"

    # ── G-5：session 解不开时登出不得覆盖 ──
    def test_G5_登出清理不得覆盖不可解会话(self, _isolate_storage, _mem_keyring):
        from src.services import auth_service

        path = os.path.join(str(_isolate_storage), "session.json")
        local_crypto.write_json(path, {"token": "SECRET", "username": "alice"})
        before = open(path, encoding="utf-8").read()

        _mem_keyring["dek"] = os.urandom(32)
        local_crypto.reset_dek_cache()

        auth_service._SESSION_FILE = path
        auth_service._clear_saved_session()

        assert open(path, encoding="utf-8").read() == before, "不可解会话不得被覆盖"

    # ── G-11：DEK 未变时也要自愈残留 ──
    def test_G11_同DEK也要自愈残留(self, _isolate_storage, _mem_keyring):
        import base64 as b64

        a = os.path.join(str(_isolate_storage), "a.json")
        local_crypto.write_json(a, {"k": "a"})
        cur = _mem_keyring["dek"]
        local_crypto.encrypt_file(a + local_crypto._REKEY_SUFFIX, {"k": "a"}, cur)

        local_crypto.save_dek_from_server(b64.b64encode(cur).decode())
        assert not os.path.exists(a + local_crypto._REKEY_SUFFIX), "同一把 DEK 也要清理残留"


class TestThirdRecheckRegressions:
    """第三轮复核 D-1/D-3/D-4/D-5/D-7 的回归。"""

    @pytest.fixture
    def _mem_keyring(self, monkeypatch):
        store: dict[str, bytes] = {}
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state",
            lambda: (("ok", store["dek"]) if store.get("dek") else ("absent", None)),
        )
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek",
            lambda dek: (store.__setitem__("dek", dek), True)[1],
        )
        local_crypto.reset_dek_cache()
        local_crypto.clear_undecryptable_markers()
        return store

    def test_D1_无keyring后端必须能首启并落兜底文件(self, _isolate_storage, monkeypatch):
        """真实 fail.Keyring（无后端）是**正常场景**，必须照常落 .local-dek。"""
        import types

        import keyring
        from keyring.backends import fail

        class _NoBackendKR:
            def get_keyring(self):
                return fail.Keyring()

            def get_password(self, service, username):
                raise keyring.errors.NoKeyringError("no backend")

            def set_password(self, service, username, value):
                raise keyring.errors.NoKeyringError("no backend")

        monkeypatch.setitem(
            __import__("sys").modules, "keyring", types.SimpleNamespace(
                get_keyring=_NoBackendKR().get_keyring,
                get_password=_NoBackendKR().get_password,
                set_password=_NoBackendKR().set_password,
                errors=keyring.errors,
                backends=keyring.backends,
            ),
        )
        local_crypto.reset_dek_cache()
        local_crypto.clear_undecryptable_markers()

        dek = local_crypto.get_or_create_dek()
        assert len(dek) == 32
        assert os.path.exists(local_crypto._local_dek_path()), "必须落兜底密钥文件"

        path = os.path.join(str(_isolate_storage), "s.json")
        local_crypto.write_json(path, {"token": "REAL"})
        assert local_crypto.read_json(path) == {"token": "REAL"}

    def test_D1_真实读故障仍不得静默换钥(self, _isolate_storage, monkeypatch):
        """有后端但 get_password 抛非 NoKeyringError ⇒ 必须报 error，不得生成新钥。"""
        import types

        import keyring

        store: dict[str, bytes] = {}

        class _FlakyKR:
            fail_read = False

            def get_keyring(self):
                class _B:
                    priority = 5
                return _B()

            def get_password(self, service, username):
                if self.fail_read:
                    raise RuntimeError("DBus timeout")
                v = store.get("value")
                return v.decode() if v else None

            def set_password(self, service, username, value):
                store["value"] = value.encode()

        kr = _FlakyKR()
        monkeypatch.setitem(
            __import__("sys").modules, "keyring",
            types.SimpleNamespace(
                get_keyring=kr.get_keyring,
                get_password=kr.get_password,
                set_password=kr.set_password,
                errors=keyring.errors,
                backends=keyring.backends,
            ),
        )
        local_crypto.reset_dek_cache()
        dek_a = local_crypto.get_or_create_dek()
        path = os.path.join(str(_isolate_storage), "s.json")
        local_crypto.write_json(path, {"token": "REAL"})

        kr.fail_read = True
        local_crypto.reset_dek_cache()
        # 无兜底文件时：必须抛错且不覆盖 keyring
        import base64 as b64

        before = store["value"]
        if os.path.exists(local_crypto._local_dek_path()):
            os.unlink(local_crypto._local_dek_path())
        with pytest.raises(local_crypto.LocalCryptoError):
            local_crypto.get_or_create_dek()
        assert store["value"] == before, "keyring 不得被覆盖"
        assert b64.b64decode(store["value"]) == dek_a

        kr.fail_read = False
        local_crypto.reset_dek_cache()
        assert local_crypto.read_json(path) == {"token": "REAL"}

    def test_D3_无journal时不自动反向覆盖(self, _isolate_storage, _mem_keyring):
        """没有 journal 时不得凭"副本可解"去覆盖正式文件（可能覆盖更新数据）。"""
        a = os.path.join(str(_isolate_storage), "a.json")
        local_crypto.write_json(a, {"payload": "NEWER-DATA"})
        new = os.urandom(32)
        # 构造：正式文件用别的钥（打不开），副本用当前钥（能开）但没有 journal
        local_crypto.encrypt_file(a + local_crypto._REKEY_SUFFIX, {"payload": "STALE"}, new)
        _mem_keyring["dek"] = new
        local_crypto.reset_dek_cache()

        before = open(a, "rb").read()
        result = local_crypto._recover_rekey_leftovers(str(_isolate_storage))
        assert result["recovered"] == 0, "无 journal 不得自动覆盖"
        assert open(a, "rb").read() == before, "正式文件不得被改动"
        assert os.path.exists(a + local_crypto._REKEY_SUFFIX), "副本必须保留待人工"

    def test_D5_兜底同步失败必须中止换钥(self, _isolate_storage, _mem_keyring, monkeypatch):
        a = os.path.join(str(_isolate_storage), "a.json")
        local_crypto.write_json(a, {"k": "a"})
        local_crypto.get_or_create_dek()
        before = open(a, "rb").read()

        monkeypatch.setattr(
            local_crypto, "_write_local_dek",
            lambda d: (_ for _ in ()).throw(OSError("mock disk full")),
        )
        cur = _mem_keyring["dek"]
        _mem_keyring["dek"] = os.urandom(32)   # 制造"兜底与 keyring 不一致"
        local_crypto.reset_dek_cache()
        local_crypto._dek_cache = (cur, "keyring", local_crypto._local_dek_path())
        # 直接测 _persist_dek 的语义
        assert local_crypto._persist_dek(os.urandom(32)) is False
        assert open(a, "rb").read() == before

    def test_D7_密钥来源异常时报告不得报ok(self, _isolate_storage, monkeypatch):
        local_crypto.write_json(os.path.join(str(_isolate_storage), "a.json"), {"k": 1})
        monkeypatch.setattr(
            local_crypto, "_desktop_dek_source", lambda: "keyring-error",
        )
        report = local_crypto.storage_encryption_report()
        assert report["ok"] is False, "密钥来源异常不得报 ok=True"


class TestFourthRecheckRegressions:
    """第四轮复核 R-1/R-2/R-3/R-5/R-7 的回归。"""

    @pytest.fixture
    def _mem_keyring(self, monkeypatch):
        store: dict[str, bytes] = {}
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state",
            lambda: (("ok", store["dek"]) if store.get("dek") else ("absent", None)),
        )
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek",
            lambda dek: (store.__setitem__("dek", dek), True)[1],
        )
        local_crypto.reset_dek_cache()
        local_crypto.clear_undecryptable_markers()
        return store

    def test_R1_优先级探测抛异常不得冒泡(self, _isolate_storage, _mem_keyring, monkeypatch):
        """R-1：`backend.priority` 在 D-Bus 失联时会抛异常，必须吞掉并回落兜底。"""
        import keyring

        class _Boom:
            @property
            def priority(self):
                raise FileNotFoundError("dbus gone")

            def get_password(self, *a):
                raise FileNotFoundError("dbus gone")

            def set_password(self, *a):
                raise FileNotFoundError("dbus gone")

        monkeypatch.setattr(keyring, "get_keyring", lambda: _Boom())
        # 不应抛异常
        assert local_crypto._keyring_backend_available() is False

    def test_R2_兜底同步失败必须回滚密钥库(self, _isolate_storage, _mem_keyring, monkeypatch):
        """R-2：兜底文件写失败时，必须把旧 DEK 写回 keyring，数据仍可解。"""
        import base64 as b64

        path = os.path.join(str(_isolate_storage), "cfg.json")
        local_crypto.write_json(path, {"payload": "DATA"})
        dek_a = _mem_keyring["dek"]
        assert local_crypto.read_json(path) == {"payload": "DATA"}

        monkeypatch.setattr(
            local_crypto, "_write_local_dek",
            lambda d: (_ for _ in ()).throw(OSError("disk full")),
        )
        with pytest.raises(RuntimeError):
            local_crypto.save_dek_from_server(b64.b64encode(os.urandom(32)).decode())

        assert _mem_keyring["dek"] == dek_a, "必须回滚到旧 DEK"
        assert local_crypto.read_json(path) == {"payload": "DATA"}, "数据仍可解"

    def test_R3_明文正式文件不得被副本覆盖(self, _isolate_storage, _mem_keyring):
        """R-3：正式文件是明文时，绝不能用密文副本覆盖它。"""
        import json as _json

        path = os.path.join(str(_isolate_storage), "a.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(_json.dumps({"payload": "NEWER-PLAINTEXT"}))
        dek = local_crypto.get_or_create_dek()
        local_crypto._write_journal(str(_isolate_storage), dek, ["a.json"])
        local_crypto.encrypt_file(
            path + local_crypto._REKEY_SUFFIX, {"payload": "STALE"}, dek,
        )
        before = open(path, encoding="utf-8").read()

        result = local_crypto._recover_rekey_leftovers(str(_isolate_storage))
        assert result["recovered"] == 0
        assert open(path, encoding="utf-8").read() == before, "明文不得被覆盖"
        assert os.path.exists(path + local_crypto._REKEY_SUFFIX), "副本应保留"

    def test_R5_恢复备份必须是密文且0600(self, _isolate_storage, _mem_keyring):
        """R-5：恢复前备份不能落明文（早期 os.replace 会制造 0644 明文凭据）。"""
        import json as _json

        path = os.path.join(str(_isolate_storage), "b.json")
        local_crypto.write_json(path, {"payload": "SECRET"})
        dek = _mem_keyring["dek"]
        if os.path.exists(local_crypto._local_dek_path()):
            os.unlink(local_crypto._local_dek_path())

        foreign = os.urandom(32)
        local_crypto.encrypt_file(path, {"payload": "OLD"}, foreign)
        local_crypto.encrypt_file(path + local_crypto._REKEY_SUFFIX, {"payload": "NEW"}, dek)
        local_crypto._write_journal(str(_isolate_storage), dek, ["b.json"])

        result = local_crypto._recover_rekey_leftovers(str(_isolate_storage))
        assert result["recovered"] == 1
        bak = path + local_crypto._PRE_RECOVER_SUFFIX
        assert os.path.exists(bak)
        content = open(bak, encoding="utf-8").read()
        assert local_crypto._is_envelope(_json.loads(content)), "备份必须是密文"
        assert "SECRET" not in content and "OLD" not in content
        assert stat.S_IMODE(os.stat(bak).st_mode) == 0o600

    def test_R7_全新安装none不判红(self, _isolate_storage, monkeypatch):
        monkeypatch.setattr(local_crypto, "_desktop_dek_source", lambda: "none")
        report = local_crypto.storage_encryption_report()
        assert report["ok"] is True, "全新安装（无 DEK、无密文）不应判红"


class TestFifthRecheckRegressions:
    """第五轮复核 A/C 方案与 F-2/F-3 的回归。"""

    @pytest.fixture
    def _mem_keyring(self, monkeypatch):
        store: dict[str, bytes] = {}
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state",
            lambda: (("ok", store["dek"]) if store.get("dek") else ("absent", None)),
        )
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek",
            lambda dek: (store.__setitem__("dek", dek), True)[1],
        )
        local_crypto.reset_dek_cache()
        local_crypto.clear_undecryptable_markers()
        return store

    def test_A_读取路径绝不生成新密钥(self, _isolate_storage, _mem_keyring):
        """A 方案：get_dek_with_source 不得自动创建（否则误判即覆盖旧钥）。"""
        local_crypto.reset_dek_cache()
        with pytest.raises(local_crypto.LocalCryptoError):
            local_crypto.get_dek_with_source()
        assert not _mem_keyring.get("dek"), "读取路径不得写入 keyring"

    def test_A_已有密文时拒绝创建(self, _isolate_storage, _mem_keyring):
        """storage 已有密文 ⇒ 即便 keyring 空也不能创建（防止覆盖未知旧钥）。"""
        local_crypto.ensure_dek_for_first_run()
        local_crypto.write_json(
            os.path.join(str(_isolate_storage), "a.json"), {"k": 1},
        )
        # 清空 keyring + 缓存，模拟"密钥丢了但有密文"
        _mem_keyring.clear()
        local_crypto.reset_dek_cache()
        if os.path.exists(local_crypto._local_dek_path()):
            os.unlink(local_crypto._local_dek_path())

        with pytest.raises(local_crypto.LocalCryptoError):
            local_crypto.ensure_dek_for_first_run()

    def test_A_首启才允许创建(self, _isolate_storage, _mem_keyring):
        local_crypto.reset_dek_cache()
        dek, source = local_crypto.ensure_dek_for_first_run()
        assert len(dek) == 32
        assert source in ("keyring", "local-file")
        assert local_crypto.get_dek_with_source()[0] == dek

    def test_F3_解析失败的文件按明文保护(self, _isolate_storage, _mem_keyring):
        """F-3：无法解析的正式文件不能被当作"已加密"而允许覆盖。"""
        local_crypto.ensure_dek_for_first_run()
        path = os.path.join(str(_isolate_storage), "broken.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{not valid json")
        assert local_crypto._is_plaintext_file(path) is True

        dek = local_crypto.get_or_create_dek()
        local_crypto._write_journal(str(_isolate_storage), dek, ["broken.json"])
        local_crypto.encrypt_file(path + local_crypto._REKEY_SUFFIX, {"x": 1}, dek)
        before = open(path, encoding="utf-8").read()
        result = local_crypto._recover_rekey_leftovers(str(_isolate_storage))
        assert result["recovered"] == 0
        assert open(path, encoding="utf-8").read() == before

    def test_C_本版本不自动接管服务端DEK(self, _isolate_storage, _mem_keyring, monkeypatch):
        """C 方案：服务端已有 DEK 时不得在本机换钥（数据须始终可解）。"""
        from src.services import auth_service

        local_crypto.ensure_dek_for_first_run()
        local_path = os.path.join(str(_isolate_storage), "cfg.json")
        local_crypto.write_json(local_path, {"payload": "DATA"})
        before_dek = _mem_keyring["dek"]

        import base64 as _b64

        server_dek = _b64.b64encode(os.urandom(32)).decode()
        monkeypatch.setattr(
            auth_service.http_client, "get",
            lambda *a, **k: {"has_dek": True, "dek": server_dek},
        )
        monkeypatch.setattr(auth_service, "http_client", auth_service.http_client)

        auth_service._sync_dek_with_server()

        assert _mem_keyring["dek"] == before_dek, "不得静默换钥"
        assert local_crypto.read_json(local_path) == {"payload": "DATA"}


class TestSixthRecheckRegressions:
    """第六轮复核 N-1（fail-open 创建闸门）/ F-2（回滚文案）的回归。"""

    @pytest.fixture
    def _mem_keyring(self, monkeypatch):
        store: dict[str, bytes] = {}
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state",
            lambda: (("ok", store["dek"]) if store.get("dek") else ("absent", None)),
        )
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek",
            lambda dek: (store.__setitem__("dek", dek), True)[1],
        )
        local_crypto.reset_dek_cache()
        local_crypto.clear_undecryptable_markers()
        return store

    def test_N1_目录不可读时拒绝创建_且不写keyring(self, _isolate_storage, _mem_keyring, monkeypatch):
        """N-1：目录扫描失败必须 fail-closed（旧实现会返回 False 进而创建）。"""
        monkeypatch.setattr(
            local_crypto, "_storage_json_files",
            lambda *a, **k: (_ for _ in ()).throw(OSError("unreadable")),
        )
        local_crypto.reset_dek_cache()
        with pytest.raises(local_crypto.LocalCryptoError):
            local_crypto.ensure_dek_for_first_run()
        assert not _mem_keyring.get("dek"), "拒绝时不得写入 keyring"

    def test_N1_无法解析的配置文件也拒绝创建(self, _isolate_storage, _mem_keyring):
        path = os.path.join(str(_isolate_storage), "broken.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{not json")
        local_crypto.reset_dek_cache()
        with pytest.raises(local_crypto.LocalCryptoError):
            local_crypto.ensure_dek_for_first_run()
        assert not _mem_keyring.get("dek")

    def test_N1_已有密文时拒绝创建(self, _isolate_storage, _mem_keyring):
        local_crypto.ensure_dek_for_first_run()
        local_crypto.write_json(
            os.path.join(str(_isolate_storage), "a.json"), {"k": 1},
        )
        _mem_keyring.clear()
        local_crypto.reset_dek_cache()
        if os.path.exists(local_crypto._local_dek_path()):
            os.unlink(local_crypto._local_dek_path())
        with pytest.raises(local_crypto.LocalCryptoError):
            local_crypto.ensure_dek_for_first_run()

    def test_N1_空目录真首启可创建(self, _isolate_storage, _mem_keyring):
        local_crypto.reset_dek_cache()
        dek, source = local_crypto.ensure_dek_for_first_run()
        assert len(dek) == 32
        assert source in ("keyring", "local-file")

    def test_N1_只有明文旧文件允许创建(self, _isolate_storage, _mem_keyring):
        with open(os.path.join(str(_isolate_storage), "legacy.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"a": 1}, f)
        local_crypto.reset_dek_cache()
        dek, _source = local_crypto.ensure_dek_for_first_run()
        assert len(dek) == 32

    def test_F2_只有实测可解才声称仍可解(self, _isolate_storage, _mem_keyring, monkeypatch):
        """F-2：`rolled_back=True` 但实测不可解时，文案不得说"仍可解"。"""
        import base64 as b64

        path = os.path.join(str(_isolate_storage), "cfg.json")
        local_crypto.write_json(path, {"payload": "DATA"})
        local_crypto.get_or_create_dek()

        # 让替换失败（rolled_back 分支），同时让"实测可解"返回 False
        monkeypatch.setattr(
            local_crypto, "reencrypt_storage_files",
            lambda *a, **k: {
                "ok": False, "reencrypted": 0, "skipped_plaintext": 0,
                "failed": ["x.json:OSError"], "rolled_back": True,
            },
        )
        monkeypatch.setattr(local_crypto, "_verify_all_decryptable", lambda *a, **k: False)

        with pytest.raises(RuntimeError) as exc:
            local_crypto.save_dek_from_server(b64.b64encode(os.urandom(32)).decode())
        msg = str(exc.value)
        assert "仍可解" not in msg, f"实测不可解却声称仍可解：{msg}"
        assert "回滚未成功" in msg


class TestSeventhRecheckRegressions:
    """第七轮复核 R7-1（真实文件系统上 fail-closed 不可达）的回归。"""

    @pytest.fixture
    def _mem_keyring(self, monkeypatch):
        store: dict[str, bytes] = {}
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state",
            lambda: (("ok", store["dek"]) if store.get("dek") else ("absent", None)),
        )
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek",
            lambda dek: (store.__setitem__("dek", dek), True)[1],
        )
        local_crypto.reset_dek_cache()
        local_crypto.clear_undecryptable_markers()
        return store

    def test_R7_1_真实目录权限错误必须被抬出(self, _isolate_storage, _mem_keyring):
        """`os.walk` 默认静默跳过权限错误 ⇒ 会被当成"没有配置文件"（fail-open）。"""
        locked = os.path.join(str(_isolate_storage), "locked")
        os.makedirs(locked)
        with open(os.path.join(locked, "x.json"), "w", encoding="utf-8") as f:
            json.dump({"a": 1}, f)
        os.chmod(locked, 0o000)
        try:
            with pytest.raises(OSError):
                local_crypto._storage_json_files(str(_isolate_storage))
            local_crypto.reset_dek_cache()
            with pytest.raises(local_crypto.LocalCryptoError):
                local_crypto.ensure_dek_for_first_run()
            assert not _mem_keyring.get("dek"), "拒绝时不得写入 keyring"
        finally:
            os.chmod(locked, 0o755)

    def test_R7_1_密文只在历史副本时也拒绝创建(self, _isolate_storage, _mem_keyring):
        """密文可能只存在于 `.bak/.rekey/.tmp` —— 只看 `.json` 会漏判。"""
        import base64 as b64

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = os.urandom(12)
        ct = AESGCM(os.urandom(32)).encrypt(nonce, b'{"secret":1}', None)
        bak = os.path.join(str(_isolate_storage), "old.json.pre-recover.bak")
        with open(bak, "w", encoding="utf-8") as f:
            json.dump({
                "v": 1,
                "nonce": b64.b64encode(nonce).decode(),
                "ciphertext": b64.b64encode(ct).decode(),
            }, f)

        local_crypto.reset_dek_cache()
        with pytest.raises(local_crypto.LocalCryptoError):
            local_crypto.ensure_dek_for_first_run()
        assert not _mem_keyring.get("dek")

    def test_R7_1_本地密钥文件不可读时拒绝创建(self, _isolate_storage, _mem_keyring):
        """`.local-dek` 存在但读不到 ⇒ 不能当作"没有密钥"。"""
        import base64 as _b64

        path = local_crypto._local_dek_path()
        with open(path, "w", encoding="ascii") as f:
            f.write(_b64.b64encode(os.urandom(32)).decode())
        os.chmod(path, 0o000)
        try:
            local_crypto.reset_dek_cache()
            with pytest.raises(local_crypto.LocalCryptoError):
                local_crypto.ensure_dek_for_first_run()
            assert not _mem_keyring.get("dek")
        finally:
            os.chmod(path, 0o600)
