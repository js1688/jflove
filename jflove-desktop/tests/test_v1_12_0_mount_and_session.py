"""
v1.12.0 桌面端回归测试：
  1. 云盘挂载下载统一进 transfer_manager（单飞、失败保留「失败（下载）」状态）
  2. 分页/目录/搜索/状态筛选（list_files_page）
  3. 本机远程终端开关默认允许 + 可关闭（本地配置）
  4. 会话心跳 20h ECDH 刷新判据
"""

from __future__ import annotations

import time

import pytest

from src.services import mount_sync_service as sync
from src.utils import mount_index
from src.utils import remote_terminal_config


@pytest.fixture()
def mount(tmp_path, monkeypatch) -> dict:
    """挂载点 + 隔离索引"""
    monkeypatch.setattr(mount_index, "_DB_PATH", str(tmp_path / "mount_index.db"))
    local = tmp_path / "local"
    local.mkdir()
    return {
        "id": f"v112-{tmp_path.name}",
        "disk_id": 1,
        "remote_path": "",
        "local_path": str(local),
        "enabled": True,
    }


class _FakeTask:
    """最小传输任务替身（transfer_manager 任务形状）"""

    def __init__(self, task_id: str, kind: str, local_path: str = "",
                 status: str = "running", error: str = "") -> None:
        self.id = task_id
        self.kind = type("K", (), {"value": kind})()
        self.status = type("S", (), {"value": status})()
        self.local_path = local_path
        self.error = error
        self.percent = 0
        self.phase = ""
        self.last_progress_at = time.monotonic()
        self.phase_started_at = time.monotonic()


class _FakeManager:
    """可控的 transfer_manager 替身（记录 submit，返回可控结果）"""

    def __init__(self) -> None:
        self.tasks: list[_FakeTask] = []
        self.submitted: list[dict] = []
        self.result = "completed"

    def submit_download(self, disk_id, rel_path, local_save_path, **kw):  # noqa: ANN001
        tid = f"t-{len(self.submitted) + 1}"
        self.submitted.append({
            "id": tid, "disk_id": disk_id, "rel_path": rel_path,
            "local_path": local_save_path, **kw,
        })
        task = _FakeTask(tid, "download", local_save_path)
        if self.result == "completed":
            task.status = type("S", (), {"value": "completed"})()
            # 模拟文件已落盘
            with open(local_save_path, "wb") as f:
                f.write(b"x" * 10)
        else:
            task.status = type("S", (), {"value": "failed"})()
            task.error = "boom"
        self.tasks.append(task)
        return tid

    def get_task(self, task_id):  # noqa: ANN001
        return next((t for t in self.tasks if t.id == task_id), None)

    def wait_for_task(self, task_id, timeout=None):  # noqa: ANN001
        return self.result


def test_水合走统一传输任务且单飞(mount, monkeypatch):
    """重复水合同一个文件只提交一个下载任务"""
    mgr = _FakeManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "a.bin", "size": 10, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    dest = sync._backing_path(mount, "a.bin")
    sync._download_to_local(mount, "a.bin", dest)
    assert len(mgr.submitted) == 1, "水合必须提交传输任务（不再直接调 file_service）"

    # 任务进行中时再次调用：复用同一个下载任务（_ensure_download_task 单飞）
    running = _FakeTask("t-1", "download", dest, status="running")
    mgr.tasks = [running]
    with sync._state_lock:
        sync._syncing.setdefault(mount["id"], {})["a.bin"] = "t-1"
    mgr.submitted.clear()
    task_id = sync._ensure_download_task(mount, "a.bin")
    assert task_id == "t-1"
    assert mgr.submitted == []


def test_下载失败保留失败态不回落在在线(mount, monkeypatch):
    mgr = _FakeManager()
    mgr.result = "failed"
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "b.bin", "size": 10, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    dest = sync._backing_path(mount, "b.bin")
    with pytest.raises(RuntimeError):
        sync._download_to_local(mount, "b.bin", dest)

    row = {r["rel_path"]: r for r in sync.list_files(mount)}["b.bin"]
    assert row["state"] == "failed"
    assert row["direction"] == "download"
    assert row["error"]
    # 重试：再次提交任务
    sync.retry_download(mount, "b.bin")
    assert len(mgr.submitted) == 2


def test_分页目录搜索状态筛选(mount, monkeypatch):
    mgr = _FakeManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    rows = [
        {"rel_path": "docs/a.txt", "size": 1, "mtime": 0, "rev": 1, "is_dir": False},
        {"rel_path": "docs/b.txt", "size": 1, "mtime": 0, "rev": 1, "is_dir": False},
        {"rel_path": "docs/sub/c.txt", "size": 1, "mtime": 0, "rev": 1, "is_dir": False},
        {"rel_path": "root.txt", "size": 1, "mtime": 0, "rev": 1, "is_dir": False},
    ]
    mount_index.upsert_files(mount["id"], rows)

    # 根目录列出直接子项：root.txt + docs 目录
    page = sync.list_files_page(mount, dir_path="", offset=0, limit=100)
    assert {f["rel_path"] for f in page["files"]} == {"root.txt", "docs"}
    assert page["total"] == 2

    # docs 目录：a.txt, b.txt + sub 目录
    page = sync.list_files_page(mount, dir_path="docs", offset=0, limit=100)
    assert {f["rel_path"] for f in page["files"]} == {"docs/a.txt", "docs/b.txt", "docs/sub"}

    # 搜索
    page = sync.list_files_page(mount, query="c.txt", offset=0, limit=100)
    assert [f["rel_path"] for f in page["files"]] == ["docs/sub/c.txt"]

    # 分页（目录视图 limit=1）
    page = sync.list_files_page(mount, dir_path="docs", offset=0, limit=1)
    assert len(page["files"]) == 1 and page["total"] == 3


def test_分页状态筛选(mount, monkeypatch):
    mgr = _FakeManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "z.bin", "size": 5, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    page = sync.list_files_page(mount, state="online", offset=0, limit=10)
    assert [f["rel_path"] for f in page["files"]] == ["z.bin"]
    page = sync.list_files_page(mount, state="synced", offset=0, limit=10)
    assert page["files"] == []


def test_本机远程终端开关默认允许且可关闭(tmp_path, monkeypatch):
    from src.config import settings

    monkeypatch.setattr(settings, "LOCAL_STORAGE_DIR", str(tmp_path))
    remote_terminal_config.reset_for_tests()
    assert remote_terminal_config.is_remote_terminal_allowed() is True
    assert remote_terminal_config.set_remote_terminal_allowed(False) is False
    assert remote_terminal_config.is_remote_terminal_allowed() is False
    assert remote_terminal_config.set_remote_terminal_allowed(True) is True
    assert remote_terminal_config.is_remote_terminal_allowed() is True


def test_会话心跳20h刷新判据():
    from src.utils.session_heartbeat import needs_key_refresh

    now = 1_000_000.0
    assert needs_key_refresh(0, now) is False
    assert needs_key_refresh(now - 3600, now) is False
    assert needs_key_refresh(now - 19 * 3600, now) is False
    assert needs_key_refresh(now - 20 * 3600, now) is True
    assert needs_key_refresh(now - 25 * 3600, now) is True


def test_下载单飞并发不重复提交(mount, monkeypatch):
    """审查 M4：并发调用 _ensure_download_task 只提交一次下载任务"""
    import threading

    class _SlowSubmitManager(_FakeManager):
        def __init__(self):
            super().__init__()
            self.lock = threading.Lock()

        def submit_download(self, disk_id, rel_path, local_save_path, **kw):
            import time as _t
            _t.sleep(0.05)
            with self.lock:
                tid = super().submit_download(disk_id, rel_path, local_save_path, **kw)
                # 并发期间任务仍在进行（未被回收）
                self.tasks[-1].status = type("S", (), {"value": "running"})()
                return tid

    mgr = _SlowSubmitManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "race.bin", "size": 10, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    results: list[str] = []
    barrier = threading.Barrier(4)

    def run():
        barrier.wait()
        results.append(sync._ensure_download_task(mount, "race.bin"))

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(set(results)) == 1, results
    assert len(mgr.submitted) == 1


def test_回收不清理提交中占位(mount, monkeypatch):
    """审查 R3：_reap_transfers 不能把 __submitting__ 占位当 gone 清掉"""
    class _SlowSubmit(_FakeManager):
        def submit_download(self, disk_id, rel_path, local_save_path, **kw):
            return super().submit_download(disk_id, rel_path, local_save_path, **kw)

    mgr = _SlowSubmit()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    with sync._state_lock:
        sync._syncing.setdefault(mount["id"], {})["p.bin"] = "__submitting__"
    sync._reap_transfers(mount)
    with sync._state_lock:
        assert sync._syncing.get(mount["id"], {}).get("p.bin") == "__submitting__"
        sync._syncing[mount["id"]].pop("p.bin", None)


def test_下载完成清理download_rels且gone记为失败(mount, monkeypatch):
    """审查 R4：_mark_download_done 清 _download_rels；gone 的下载记为失败（不回落在线）"""
    mgr = _FakeManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "g.bin", "size": 5, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    with sync._state_lock:
        sync._download_rels.setdefault(mount["id"], set()).add("g.bin")
        sync._syncing.setdefault(mount["id"], {})["g.bin"] = "gone-task"
    sync._reap_transfers(mount)
    with sync._state_lock:
        assert "g.bin" not in sync._download_rels.get(mount["id"], set())
        assert sync._download_failed.get(mount["id"], {}).get("g.bin")
    row = {r["rel_path"]: r for r in sync.list_files(mount)}["g.bin"]
    assert row["state"] == "failed" and row["direction"] == "download"


def test_超时后迟到成功不改变状态(mount, monkeypatch):
    """审查 R5：_fetch_range 的 guard 返回 False 时不给成功侧效应"""
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "late.bin", "size": 5, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    with sync._state_lock:
        sync._download_failed.setdefault(mount["id"], {})["late.bin"] = "之前失败"
    monkeypatch.setattr(sync.file_service, "download_range",
                        lambda *a, **k: b"12345")
    with pytest.raises(TimeoutError):
        sync._fetch_range(mount, "late.bin", 0, 5, guard=lambda: False)
    with sync._state_lock:
        assert sync._download_failed.get(mount["id"], {}).get("late.bin") == "之前失败"


def test_失效后的迟到失败不写状态(mount, monkeypatch):
    """审查 N3：guard 已失效时 download_range 抛错也不能写 _download_failed"""
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "latefail.bin", "size": 5, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    with sync._state_lock:
        sync._download_failed.setdefault(mount["id"], {})["latefail.bin"] = "旧失败"
    monkeypatch.setattr(sync.file_service, "download_range",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("晚到网络错误")))
    with pytest.raises(RuntimeError):
        sync._fetch_range(mount, "latefail.bin", 0, 5, guard=lambda: False)
    with sync._state_lock:
        assert sync._download_failed.get(mount["id"], {}).get("latefail.bin") == "旧失败"
    # 未失效的真实失败仍要记录
    with pytest.raises(RuntimeError):
        sync._fetch_range(mount, "latefail.bin", 0, 5, guard=lambda: True)
    with sync._state_lock:
        assert "晚到网络错误" in (sync._download_failed.get(mount["id"], {}) or {}).get(
            "latefail.bin", ""
        )


def test_下载续传元数据不被当作本地新文件上传(mount, tmp_path):
    """v1.12.0 实机联调发现：*.jflove-part.json 会被兜底扫描当新文件上传 → 远端垃圾。"""
    root = tmp_path / "scan"
    root.mkdir()
    (root / "a.bin").write_bytes(b"x")
    (root / "a.bin.jflove-part.json").write_text("{}")
    (root / "a.bin.jflove-part.json.tmp").write_text("{}")
    (root / "a.bin.part").write_bytes(b"y")
    (root / "a.bin.jflove-part").write_bytes(b"z")
    names = [rel for rel, _st in sync._iter_local_files(str(root))]
    assert names == ["a.bin"], names
