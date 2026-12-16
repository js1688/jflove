"""
v1.11.4 P0-2：Windows 打包版 keyring 不可用 — 桌面端回归

覆盖：
  1. `migrate_local_dek_to_keyring()`：升级用户的 `.local-dek` 写入 keyring
     后删除旧文件；keyring 读回不一致则保留旧文件（不丢密钥）。
  2. `JFLOVE_REQUIRE_KEYRING=1` 时 keyring 不可用 → 首次运行**拒绝**退回
     `.local-dek`（RuntimeError），状态报告 `keyring_required=true` 且不健康。
  3. 打包参数：`build.py` 收集 keyring 子模块与数据；产物门禁检查
     `keyring/backends/Windows.py` 与 `win32ctypes`。
  4. requirements 声明 Windows 后端依赖 `pywin32-ctypes`。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from src.config import settings
from src.utils import local_crypto

_DESKTOP_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _isolate_storage(tmp_path, monkeypatch):
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(settings, "LOCAL_STORAGE_DIR", str(storage))
    monkeypatch.delenv("JFLOVE_REQUIRE_KEYRING", raising=False)
    local_crypto.reset_dek_cache()
    yield storage
    local_crypto.reset_dek_cache()


def _mem_keyring(monkeypatch):
    """内存版 keyring 替身（与真实 keyring 的 get/set 语义一致）。"""
    box = {"dek": None, "writes": 0}

    def _read():
        return ("ok", box["dek"]) if box["dek"] is not None else ("absent", None)

    def _write(dek):
        box["writes"] += 1
        box["dek"] = dek
        return True

    monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", _read)
    monkeypatch.setattr(local_crypto, "_read_keyring_dek", lambda: box["dek"])
    monkeypatch.setattr(local_crypto, "_write_keyring_dek", _write)
    return box


class TestMigrateOldLocalDek:
    def test_旧local_dek迁入keyring并删除(self, monkeypatch, _isolate_storage):
        import os

        box = _mem_keyring(monkeypatch)
        old = os.urandom(32)
        with open(_isolate_storage / ".local-dek", "w", encoding="utf-8") as f:
            f.write(__import__("base64").b64encode(old).decode())
        monkeypatch.setattr(local_crypto, "_read_local_dek_state", lambda: ("ok", old))

        result = local_crypto.migrate_local_dek_to_keyring()

        assert result["migrated"] is True
        assert box["dek"] == old
        assert not os.path.exists(_isolate_storage / ".local-dek")

    def test_读回不一致保留旧文件(self, monkeypatch, _isolate_storage):
        import os

        old = os.urandom(32)
        with open(_isolate_storage / ".local-dek", "w", encoding="utf-8") as f:
            f.write(__import__("base64").b64encode(old).decode())
        monkeypatch.setattr(local_crypto, "_read_local_dek_state", lambda: ("ok", old))
        monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", lambda: ("absent", None))
        monkeypatch.setattr(local_crypto, "_write_keyring_dek", lambda dek: True)
        monkeypatch.setattr(local_crypto, "_read_keyring_dek", lambda: os.urandom(32))

        result = local_crypto.migrate_local_dek_to_keyring()

        assert result["migrated"] is False
        assert result["reason"] == "readback-mismatch"
        assert os.path.exists(_isolate_storage / ".local-dek")

    def test_keyring已有不同DEK时拒绝迁移(self, monkeypatch, _isolate_storage):
        """S1：keyring 已有不同 DEK（历史分叉）→ 不得用旧文件覆盖，保留两边原样"""
        import os

        old = os.urandom(32)
        other = os.urandom(32)
        with open(_isolate_storage / ".local-dek", "w", encoding="utf-8") as f:
            f.write(__import__("base64").b64encode(old).decode())
        monkeypatch.setattr(local_crypto, "_read_local_dek_state", lambda: ("ok", old))
        monkeypatch.setattr(
            local_crypto, "_read_keyring_dek_state", lambda: ("ok", other)
        )
        written = []
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek", lambda dek: written.append(dek) or True
        )

        result = local_crypto.migrate_local_dek_to_keyring()

        assert result == {"migrated": False, "reason": "keyring-mismatch"}
        assert written == [], "分叉时不得写 keyring 覆盖"
        assert os.path.exists(_isolate_storage / ".local-dek")

    def test_keyring已有相同DEK时幂等删除旧文件(self, monkeypatch, _isolate_storage):
        import os

        old = os.urandom(32)
        with open(_isolate_storage / ".local-dek", "w", encoding="utf-8") as f:
            f.write(__import__("base64").b64encode(old).decode())
        monkeypatch.setattr(local_crypto, "_read_local_dek_state", lambda: ("ok", old))
        monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", lambda: ("ok", old))
        writes = []
        monkeypatch.setattr(
            local_crypto, "_write_keyring_dek", lambda dek: writes.append(dek) or True
        )

        result = local_crypto.migrate_local_dek_to_keyring()

        assert result["migrated"] is True
        assert result["reason"] == "already-in-keyring"
        assert writes == []
        assert not os.path.exists(_isolate_storage / ".local-dek")

    def test_无旧文件时noop(self):
        result = local_crypto.migrate_local_dek_to_keyring()
        assert result == {"migrated": False, "reason": "no-local-file"}


class TestRequireKeyring:
    def test_require时keyring不可用拒绝降级(self, monkeypatch, _isolate_storage):
        monkeypatch.setenv("JFLOVE_REQUIRE_KEYRING", "1")
        monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", lambda: ("absent", None))
        monkeypatch.setattr(local_crypto, "_write_keyring_dek", lambda dek: False)

        with pytest.raises(RuntimeError) as exc:
            local_crypto.ensure_dek_for_first_run()

        assert "密钥库" in str(exc.value)
        assert not (_isolate_storage / ".local-dek").exists()

    def test_require时报告不健康(self, monkeypatch, _isolate_storage):
        import os

        monkeypatch.setenv("JFLOVE_REQUIRE_KEYRING", "1")
        monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", lambda: ("absent", None))
        monkeypatch.setattr(local_crypto, "_write_keyring_dek", lambda dek: False)
        # 直接写一份 .local-dek 让状态报告来源为 local-file
        import base64

        with open(_isolate_storage / ".local-dek", "w", encoding="utf-8") as f:
            f.write(base64.b64encode(os.urandom(32)).decode())
        local_crypto.reset_dek_cache()

        report = local_crypto.storage_encryption_report()

        assert report["keyring_required"] is True
        assert report["dek_source"] == "local-file"
        assert report["ok"] is False


class TestPersistDekStrict:
    def test_persist_dek在require时keyring失败不写本地文件(self, monkeypatch, _isolate_storage):
        monkeypatch.setenv("JFLOVE_REQUIRE_KEYRING", "1")
        monkeypatch.setattr(local_crypto, "_write_keyring_dek", lambda dek: False)
        monkeypatch.setattr(local_crypto, "_read_keyring_dek_state", lambda: ("absent", None))
        ok = local_crypto._persist_dek(b"k" * 32)
        assert ok is False
        assert not (_isolate_storage / ".local-dek").exists()


class TestPackaging:
    def _load_build(self):
        name = "jflove_desktop_build_keyring_v1114"
        if name in sys.modules:
            return sys.modules[name]
        spec = importlib.util.spec_from_file_location(name, _DESKTOP_ROOT / "build.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    def test_requirements声明win32后端(self):
        req = (_DESKTOP_ROOT / "requirements.txt").read_text(encoding="utf-8")
        assert "pywin32-ctypes" in req
        assert "keyring" in req

    def test_build收集keyring子模块与数据(self):
        src = (_DESKTOP_ROOT / "build.py").read_text(encoding="utf-8")
        assert '"--collect-submodules", "keyring"' in src
        assert '"--collect-data", "keyring"' in src
        assert "assert_keyring_bundled" in src

    def test_产物门禁缺Windows_backend时中止(self, tmp_path, monkeypatch):
        build = self._load_build()
        dist = tmp_path / "dist"
        (dist / "JFLove" / "_internal").mkdir(parents=True)
        monkeypatch.setattr(build, "DIST_DIR", dist)
        monkeypatch.setattr(build, "APP_NAME", "JFLove")

        with pytest.raises(SystemExit) as exc:
            build.assert_keyring_bundled("onedir")
        assert exc.value.code == 1

        # 补齐关键文件后放行
        kb = dist / "JFLove" / "_internal" / "keyring" / "backends"
        kb.mkdir(parents=True)
        (kb / "Windows.py").write_text("", encoding="utf-8")
        build.assert_keyring_bundled("onedir")

    def test_产物门禁认PYZ模块清单(self, tmp_path, monkeypatch):
        """v1.11.6：PyInstaller 把纯 Python 模块打进 PYZ.pyz，不能只看 .py 文件"""
        build = self._load_build()
        dist = tmp_path / "dist"
        (dist / "JFLove" / "_internal").mkdir(parents=True)
        monkeypatch.setattr(build, "DIST_DIR", dist)
        monkeypatch.setattr(build, "APP_NAME", "JFLove")
        monkeypatch.setattr(
            build, "_pyz_module_names",
            lambda _d: {"keyring.backends.Windows", "win32ctypes", "json"},
        )
        build.assert_keyring_bundled("onedir")
