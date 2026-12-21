"""
v1.12.0 桌面端回归测试：
  1. 云盘挂载下载统一进 transfer_manager（单飞、失败保留「失败（下载）」状态）
  2. 分页/目录/搜索/状态筛选（list_files_page）
  3. 本机远程终端开关默认允许 + 可关闭（本地配置）
  4. 会话心跳 20h ECDH 刷新判据
"""

from __future__ import annotations

import os
import time

import pytest

from src.services import mount_sync_service as sync
from src.utils import mount_index
from src.utils import remote_terminal_config


@pytest.fixture()
def mount(tmp_path, monkeypatch) -> dict:
    """挂载点 + 隔离索引"""
    monkeypatch.setattr(mount_index, "_DB_PATH", str(tmp_path / "mount_index.db"))
    # CfAPI 暂存缓存放 USER_DATA_DIR/mount_cache（必须在 storage 之外，避免
    # local_crypto 启动迁移加密 JSON）：测试隔离到 tmp_path
    monkeypatch.setattr(sync, "MOUNT_CACHE_ROOT", str(tmp_path / "mount_cache"))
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
    mgr = _FakeManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    with pytest.raises(TimeoutError):
        sync._fetch_range(mount, "late.bin", 0, 5, guard=lambda: False)
    assert mgr.submitted == [], "guard 先失效时不得提交下载任务"
    with sync._state_lock:
        assert sync._download_failed.get(mount["id"], {}).get("late.bin") == "之前失败"


def test_未失效的下载失败必须记录原因(mount, monkeypatch):
    """审查 8：guard 仍有效时下载失败必须写 `_download_failed`（正向断言）"""
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "realfail.bin", "size": 5, "mtime": 0, "rev": 1, "is_dir": False},
    ])

    class _FailMgr(_FakeManager):
        def __init__(self):
            super().__init__()
            self.result = "failed"

        def submit_download(self, disk_id, rel_path, local_save_path, **kw):  # noqa: ANN001
            tid = f"t-{len(self.submitted) + 1}"
            self.submitted.append({"id": tid, "rel_path": rel_path})
            task = _ProgressTask(tid, "download", local_save_path)
            task.status = type("S", (), {"value": "failed"})()
            task.result_status = "failed"
            task.error = "网络错误"
            task.done_event.set()
            self.tasks.append(task)
            return tid

    mgr = _FailMgr()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    with pytest.raises(RuntimeError, match="网络错误"):
        sync._fetch_range(mount, "realfail.bin", 0, 5)
    with sync._state_lock:
        assert "网络错误" in sync._download_failed.get(mount["id"], {}).get(
            "realfail.bin", "",
        )


def test_失效后的迟到失败不写状态(mount, monkeypatch):
    """审查 N3：guard 已失效时下载失败也不能写 _download_failed（v1.12.3 走传输任务）"""
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "latefail.bin", "size": 5, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    with sync._state_lock:
        sync._download_failed.setdefault(mount["id"], {})["latefail.bin"] = "旧失败"

    class _GuardManager(_FakeManager):
        def __init__(self):
            super().__init__()
            self.result = "failed"

        def wait_for_task(self, task_id, timeout=None):  # noqa: ANN001
            return self.result

    mgr = _GuardManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    with pytest.raises(TimeoutError):
        sync._fetch_range(mount, "latefail.bin", 0, 5, guard=lambda: False)
    with sync._state_lock:
        assert sync._download_failed.get(mount["id"], {}).get("latefail.bin") == "旧失败"


class _ProgressTask(_FakeTask):
    """带 done_event / result_status 的下载任务替身（v1.12.3 等待语义）"""

    def __init__(self, task_id, kind, local_path="", status="completed"):
        super().__init__(task_id, kind, local_path, status=status)
        import threading as _th
        self.done_event = _th.Event()
        self.result_status = "completed"
        self.file_size = 10
        self.transferred = 4


def test_CfAPI区间水合提交下载任务且进度上报(mount, monkeypatch):
    """v1.12.3：CfAPI 水合经 transfer_manager（任务页可见），等待期间上报进度"""
    class _ExternalVfs:
        external_cache = True

        def is_cached(self, rel):  # noqa: ANN001
            return False

    monkeypatch.setattr(sync, "_vfs", {mount["id"]: _ExternalVfs()})
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "big.bin", "size": 10, "mtime": 0, "rev": 1, "is_dir": False},
    ])

    class _ProgressManager(_FakeManager):
        def submit_download(self, disk_id, rel_path, local_save_path, **kw):  # noqa: ANN001
            tid = f"t-{len(self.submitted) + 1}"
            self.submitted.append({
                "id": tid, "disk_id": disk_id, "rel_path": rel_path,
                "local_path": local_save_path, **kw,
            })
            task = _ProgressTask(tid, "download", local_save_path)
            with open(local_save_path, "wb") as f:
                f.write(b"0123456789")
            task.done_event.set()
            self.tasks.append(task)
            return tid

        def get_task(self, task_id):  # noqa: ANN001
            return next((t for t in self.tasks if t.id == task_id), None)

    mgr = _ProgressManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    seen: list[tuple[int, int]] = []
    data = sync._fetch_range(mount, "big.bin", 2, 5, on_progress=lambda d, t: seen.append((d, t)))
    assert data == b"23456"
    assert len(mgr.submitted) == 1
    assert mgr.submitted[0]["local_path"] == sync._cache_path(mount, "big.bin"), (
        "CfAPI 下载任务必须写独立暂存缓存，不能覆盖占位文件"
    )
    assert mgr.submitted[0]["rel_path"] == "big.bin"


def test_CfAPI缓存命中不重复提交(mount, monkeypatch):
    """暂存缓存完整且与索引大小一致时，后续区间/重复读取不再提交任务"""
    class _ExternalVfs:
        external_cache = True

        def is_cached(self, rel):  # noqa: ANN001
            return False

    monkeypatch.setattr(sync, "_vfs", {mount["id"]: _ExternalVfs()})
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "c.bin", "size": 10, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    cache = sync._cache_path(mount, "c.bin")
    import os as _os
    _os.makedirs(_os.path.dirname(cache), exist_ok=True)
    with open(cache, "wb") as f:
        f.write(b"abcdefghij")
    mgr = _FakeManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    assert sync._fetch_range(mount, "c.bin", 3, 4) == b"defg"
    assert mgr.submitted == []


def test_CfAPI下载完成后状态显示已缓存不回落在在线(mount, monkeypatch):
    """v1.12.3：下载任务完成、缓存完整但占位尚未水合 → 状态 synced，不是 online"""
    class _ExternalVfs:
        external_cache = True

        def is_cached(self, rel):  # noqa: ANN001
            return False

    monkeypatch.setattr(sync, "_vfs", {mount["id"]: _ExternalVfs()})
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "done.bin", "size": 10, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    cache = sync._cache_path(mount, "done.bin")
    import os as _os
    _os.makedirs(_os.path.dirname(cache), exist_ok=True)
    with open(cache, "wb") as f:
        f.write(b"x" * 10)
    row = {r["rel_path"]: r for r in sync.list_files(mount)}["done.bin"]
    assert row["state"] == "synced"
    assert row["cached"] is True
    # 审查 S1：缓存目录必须在 storage 之外（由 fixture 隔离路径体现）
    assert sync._cache_dir(mount["id"]).startswith(str(sync.MOUNT_CACHE_ROOT))


def test_CfAPI下载失败保留失败态不回落在在线(mount, monkeypatch):
    """v1.12.3：下载任务失败必须保留 failed(direction=download) 与原因"""
    class _ExternalVfs:
        external_cache = True

        def is_cached(self, rel):  # noqa: ANN001
            return False

    monkeypatch.setattr(sync, "_vfs", {mount["id"]: _ExternalVfs()})
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "bad.bin", "size": 10, "mtime": 0, "rev": 1, "is_dir": False},
    ])

    class _FailManager(_FakeManager):
        def __init__(self):
            super().__init__()
            self.result = "failed"

        def submit_download(self, disk_id, rel_path, local_save_path, **kw):  # noqa: ANN001
            tid = f"t-{len(self.submitted) + 1}"
            self.submitted.append({"id": tid, "rel_path": rel_path})
            task = _ProgressTask(tid, "download", local_save_path)
            task.status = type("S", (), {"value": "failed"})()
            task.result_status = "failed"
            task.error = "网络错误"
            task.done_event.set()
            self.tasks.append(task)
            return tid

    mgr = _FailManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    with pytest.raises(RuntimeError, match="网络错误"):
        sync._fetch_range(mount, "bad.bin", 0, 5)
    row = {r["rel_path"]: r for r in sync.list_files(mount)}["bad.bin"]
    assert row["state"] == "failed"
    assert row["direction"] == "download"
    assert "网络错误" in row["error"]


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


def test_缓存目录不在本地存储下_避免启动加密迁移(mount):
    """v1.12.3 审查 S1：暂存缓存必须在 LOCAL_STORAGE_DIR 之外（storage 下 *.json 会被加密改写）"""
    from src.config import settings
    cache = sync._cache_dir(mount["id"])
    assert not os.path.abspath(cache).startswith(
        os.path.abspath(settings.LOCAL_STORAGE_DIR) + os.sep,
    )


def test_缓存路径拒绝穿越(mount):
    """v1.12.3 审查 S2：rel_path 带 .. / 绝对路径必须拒绝"""
    for bad in ("../victim.txt", "a/../../victim.txt", "/etc/passwd",
                "C:/Windows/win.ini", ""):
        with pytest.raises(ValueError):
            sync._cache_path(mount, bad)
    assert sync._cache_path(mount, "a/b.bin").endswith(os.path.join("a", "b.bin"))


def test_release穿越路径不能删除存储配置(mount, tmp_path):
    """v1.12.3 审查 S2：mount.release 传入穿越 rel 不得删掉 storage 之外的 victim"""
    victim = tmp_path / "victim.txt"
    victim.write_text("keep")
    # local_path = tmp_path/local；`../victim.txt` 才正好指到 tmp_path/victim.txt
    sync.release_file(mount, "../victim.txt")
    assert victim.read_text() == "keep"
    sync.release_file(mount, "../../victim.txt")
    assert victim.read_text() == "keep"


def test_取消区间只失效重叠的在途取数(mount, monkeypatch):
    """中等 3：共享下载任务的其他区间不能被单个 CANCEL 连带取消"""
    import threading as _th

    class _ExternalVfs:
        external_cache = True

        def is_cached(self, rel):  # noqa: ANN001
            return False

        def hydrate_async(self, rel):  # noqa: ANN001
            return True

    monkeypatch.setattr(sync, "_vfs", {mount["id"]: _ExternalVfs()})
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "shared.bin", "size": 4, "mtime": 0, "rev": 1, "is_dir": False},
    ])

    class _SlowManager(_FakeManager):
        def __init__(self):
            super().__init__()
            self.cancelled = []

        def submit_download(self, disk_id, rel_path, local_save_path, **kw):  # noqa: ANN001
            tid = f"t-{len(self.submitted) + 1}"
            self.submitted.append({"id": tid, "rel_path": rel_path,
                                   "local_path": local_save_path, **kw})
            task = _ProgressTask(tid, "download", local_save_path)
            task.status = type("S", (), {"value": "running"})()
            task.done_event.clear()
            self.tasks.append(task)
            return tid

        def cancel(self, task_id):  # noqa: ANN001
            self.cancelled.append(task_id)
            for t in self.tasks:
                if t.id == task_id:
                    t.result_status = "cancelled"
                    t.done_event.set()

    mgr = _SlowManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    barrier = _th.Barrier(2)
    order: list[int] = []
    order_lock = _th.Lock()

    def _wait(task_id, guard=None, on_progress=None):  # noqa: ANN001
        barrier.wait(timeout=5)
        with order_lock:
            order.append(1)
            idx = len(order) - 1
        if idx == 0:
            # 第一个到达的区间被平台取消（CANCEL_FETCH_DATA）
            return "invalidated"
        task = mgr.get_task(task_id)
        with open(sync._cache_path(mount, "shared.bin"), "wb") as f:
            f.write(b"abcd")
        task.result_status = "completed"
        task.done_event.set()
        return "completed"

    monkeypatch.setattr(sync, "_wait_download_task", _wait)
    results: list = []

    def _call(off):  # noqa: ANN001
        try:
            results.append(("ok", sync._fetch_range(mount, "shared.bin", off, 2)))
        except Exception as e:  # noqa: BLE001
            results.append((type(e).__name__, str(e)))

    t1 = _th.Thread(target=_call, args=(0,))
    t2 = _th.Thread(target=_call, args=(2,))
    t1.start()
    t2.start()
    t1.join(10)
    t2.join(10)
    ok = [r for r in results if r[0] == "ok"]
    assert len(ok) == 1 and ok[0][1] in (b"ab", b"cd"), results
    assert mgr.cancelled == [], "其他区间仍在等，不能取消共享下载任务"
    assert len(mgr.submitted) == 1
    with sync._state_lock:
        assert sync._download_failed.get(mount["id"], {}).get("shared.bin") is None


def test_clear_finished后陈旧任务重新提交(mount, monkeypatch):
    """中等 5：get_task 返回 None（已 clear_finished）不能当测试替身复用"""
    mgr = _FakeManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr)
    mount_index.upsert_files(mount["id"], [
        {"rel_path": "stale.bin", "size": 10, "mtime": 0, "rev": 1, "is_dir": False},
    ])
    with sync._state_lock:
        sync._syncing.setdefault(mount["id"], {})["stale.bin"] = "gone-task"

    class _NoTaskManager(_FakeManager):
        def get_task(self, task_id):  # noqa: ANN001
            return None

    mgr2 = _NoTaskManager()
    monkeypatch.setattr(sync, "transfer_manager", mgr2)
    tid = sync._ensure_download_task(mount, "stale.bin")
    assert tid != "gone-task" and len(mgr2.submitted) == 1
