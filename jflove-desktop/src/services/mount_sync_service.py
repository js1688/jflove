"""
挂载点同步服务（v1.7.0）

职责：
  - `refresh_mount`：拉增量（`/api/v1/files/journal`）并写入本地索引
  - `reconcile_mount`：全量对账（`/api/v1/files/scan`），兜底"API 外变更"
  - `list_files`：读索引 + 本地存在性 ⇒ `cached` 状态（挂载生效时问挂载实例）
  - `download_file`：提交传输任务（复用 `transfer_manager`）
  - `release_file`：删除本地缓存（不影响远端）
  - `status`：统计已缓存 / 仅在线 / 同步中数量
  - 自动同步（v1.7.0 修复）：`start_auto_sync` / `stop_auto_sync`

自动同步语义（**自动、无需任何按钮**）：
  | 变化 | 行为 |
  | --- | --- |
  | 远端新增 / 修改 | 进入索引；本地缓存过期则删除，下次读取重新下载 |
  | 远端删除 | 本地缓存一并删除 |
  | 本地新增 / 修改（挂载目录内） | 排队上传到远端（FUSE 写入回调 + 定时扫描双保险） |
  | **本地删除 / 删目录** | **只删本地缓存，绝不回传远端**（远端删除只能在文件管理页做） |

设计说明：
  - 「是否已缓存」**由本地文件系统推导**（挂载生效时问挂载实例），不额外维护状态列，
    避免"索引说已缓存、磁盘上却没有"的不一致；
  - 所有函数均为同步阻塞，调用方（桥）应在工作线程执行；自动同步线程内部同样阻塞。
"""

from __future__ import annotations

import os
import stat
import threading
from typing import Callable
import time

from src.config.settings import USER_DATA_DIR
from src.services import file_service
from src.utils import mount_index, mount_vfs
from src.utils.http_client import http_client
from src.utils.logger import get_logger
from src.utils.transfer_manager import transfer_manager

logger = get_logger(__name__)

#: 已启用的系统级挂载会话（mount_id → CfAPI / FUSE 实例）
_vfs: dict[str, object] = {}

#: 正在等待某下载任务完成的区间取数回调数（task_id → 计数）。
#: 单个区间的 CANCEL_FETCH_DATA 不能取消被其他区间共享的同一个下载任务。
_fetch_task_waiters: dict[str, int] = {}

#: 自动同步线程（mount_id → _AutoSync）
_sync_workers: dict[str, "_AutoSync"] = {}

#: 本地变更待上传（mount_id → {rel_path: 发现时刻 monotonic}）
_pending: dict[str, dict[str, float]] = {}

#: 正在传输（mount_id → {rel_path: task_id}）
_syncing: dict[str, dict[str, str]] = {}

#: 上传失败后的退避（mount_id → {rel_path: 可重试时刻 monotonic}）
_retry_at: dict[str, dict[str, float]] = {}

#: 上次兜底扫描时刻（mount_id → monotonic）
_last_scan: dict[str, float] = {}

#: 最近一次拉取内容（mount_id → {rel_path: monotonic}）
_recent_fetch: dict[str, dict[str, float]] = {}

#: 已知「本地有新改动、等待上传」的文件（mount_id → set(rel_path)）
_dirty: dict[str, set[str]] = {}

#: 正在水合（读取触发的下载）的文件（mount_id → set(rel_path)）
_hydrating: dict[str, set[str]] = {}

#: 上传失败的最近原因（mount_id → {rel_path: error}）
_failed: dict[str, dict[str, str]] = {}

#: 下载（水合）失败的最近原因（mount_id → {rel_path: error}）—— v1.12.0
#: 与上传失败分开记：list_files 要据此把文件标成「失败（下载）」而不是回落到「在线」。
_download_failed: dict[str, dict[str, str]] = {}

#: 走下载任务的 rel（mount_id → set）—— v1.12.0 审查 M5：
#: `_reap_transfers` 不能靠 local_path 反查任务（重复任务/任务被 clear 会误判），
#: 以 task_id 反查 + 本集合标记「这个 rel 是下载」。
_download_rels: dict[str, set[str]] = {}

_state_lock = threading.RLock()

#: 下载单飞等待条件（v1.12.0 审查 M4：与 _state_lock 共用递归锁）
_download_cond = threading.Condition(_state_lock)

#: 增量拉取的最大轮数（防御服务端 has_more 异常导致死循环）
_MAX_PAGES = 50

#: 自动同步轮询间隔（秒）
_SYNC_INTERVAL = 2.0
#: 远端增量拉取间隔（秒）
_PULL_INTERVAL = 10.0
#: 兜底全量核对间隔（秒）：清理「远端已被绕过 API 删除、本地索引残留」的条目
_RECONCILE_INTERVAL = 900.0
#: 本地文件需要稳定这么久才上传（秒），避免上传写了一半的文件
_SETTLE_SECONDS = 2.0
#: 上传失败后的重试退避（秒）
_RETRY_BACKOFF = 30.0
#: 兜底扫描间隔（秒）：FUSE 有写回调，扫描只是兜底；CfAPI 没有写回调，扫描是唯一信号
_SCAN_INTERVAL_FUSE = 30.0
_SCAN_INTERVAL_POLL = 10.0
#: 刚水合 / 刚下载的文件在这段时间内不参与上传（防止把「下载」误判成「本地修改」）
_FETCH_GRACE = 20.0
#: 传输多久没有进展就提示「等待中」（秒）
_STALL_SECONDS = 60.0
#: 临时文件后缀（下载中的半成品与续传元数据，不参与上传）
#: v1.12.0 限速实机联调发现：下载断点续传的 `<目标>.jflove-part.json` 不在排除列表里，
#: 会被 30s 兜底扫描当成本地新文件上传到远端（远端多出垃圾文件）。四种都要排除。
_TEMP_SUFFIXES = (".part", ".jflove-part", ".jflove-part.json", ".jflove-part.json.tmp")


def _prefix_of(mount: dict) -> str:
    """挂载点的远端前缀（已去首尾斜杠）"""
    return (mount.get("remote_path") or "").strip().strip("/")


def _to_rel(path: str, prefix: str) -> str | None:
    """
    把"相对磁盘根"的路径转成"相对挂载点根"的路径。

    :returns: 相对路径；不属于该前缀时返回 None
    """
    if not prefix:
        return path.lstrip("/")
    if path == prefix:
        return None
    boundary = prefix + "/"
    if path.startswith(boundary):
        return path[len(boundary):]
    return None


def _local_path(mount: dict, rel_path: str) -> str:
    """相对路径 → 本地绝对路径"""
    return os.path.join(
        mount["local_path"],
        rel_path.replace("/", os.sep),
    )


def _local_root(mount: dict, vfs: object | None = None) -> str:
    """
    本地缓存的**真实**根目录。

    挂载生效时不能用 `mount["local_path"]`：FUSE 下那是视图本身，
    直接遍历会递归进文件系统。挂载实例提供 `local_root()` 指向底层目录。
    """
    vfs = vfs if vfs is not None else _vfs.get(mount["id"])
    if vfs is not None:
        try:
            root = vfs.local_root()
            if root:
                return root
        except Exception as e:  # noqa: BLE001 - 取不到就退回普通路径
            logger.warning("读取挂载底层目录失败：%s", type(e).__name__)
    return mount["local_path"]


def _backing_path(mount: dict, rel_path: str, vfs: object | None = None) -> str:
    """相对路径 → 本地**底层**绝对路径（挂载生效时绕过 FUSE 视图）"""
    vfs = vfs if vfs is not None else _vfs.get(mount["id"])
    if vfs is not None:
        try:
            return vfs.real_path(rel_path)
        except Exception as e:  # noqa: BLE001
            logger.warning("解析底层路径失败 rel=%s: %s", rel_path, type(e).__name__)
    return _local_path(mount, rel_path)


#: CfAPI 下载任务暂存根目录。**必须在 `LOCAL_STORAGE_DIR` 之外**：
#: `local_crypto.migrate_storage_files()` 启动时会递归加密 storage 下所有
#: `*.json`，放在里面会把用户下载的 JSON 内容与 `.jflove-part.json` 续传
#: 元数据改写成密文（v1.12.3 审查 S1）。
MOUNT_CACHE_ROOT = os.path.join(USER_DATA_DIR, "mount_cache")


def _cache_dir(mount_id: str) -> str:
    """CfAPI 挂载下载任务的本地暂存目录。

    不能直接下载到挂载根目录里的占位文件：`download_to_file` 会先写 `.part`
    再 `os.replace`，把 Windows 占位文件替换成普通文件，破坏 CfAPI 元数据。
    """
    return os.path.join(MOUNT_CACHE_ROOT, mount_id)


def _safe_rel(rel_path: str) -> str:
    """
    校验相对路径并归一化为 `a/b` 形式（拒绝绝对路径与 `..` 穿越）。

    缓存路径由渲染层传入的 rel_path 拼成；不做校验时 `mount.release`
    可借 `../..` 删除 `USER_DATA_DIR` 下任意文件（v1.12.3 审查 S2）。
    """
    text = str(rel_path or "").replace("\\", "/")
    if not text or text.startswith("/"):
        raise ValueError("非法挂载路径")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError("非法挂载路径")
    if ":" in parts[0]:
        raise ValueError("非法挂载路径")
    return "/".join(parts)


def _cache_path(mount: dict, rel_path: str) -> str:
    """相对路径 → CfAPI 暂存缓存文件绝对路径（含路径穿越校验）"""
    rel = _safe_rel(rel_path)
    root = os.path.abspath(_cache_dir(mount["id"]))
    target = os.path.abspath(os.path.join(root, rel.replace("/", os.sep)))
    if os.path.commonpath([root, target]) != root:
        raise ValueError("非法挂载路径")
    return target


def _download_save_path(mount: dict, rel_path: str) -> str:
    """下载任务写盘路径：CfAPI 写独立暂存缓存，FUSE 直接写底层真实路径"""
    vfs = _vfs.get(mount["id"])
    if bool(getattr(vfs, "external_cache", False)):
        return _cache_path(mount, rel_path)
    return _backing_path(mount, rel_path, vfs)


def _cache_ready(
    mount: dict, rel_path: str, vfs: object | None = None,
    expected_size: int | None = None,
) -> bool:
    """CfAPI 暂存缓存是否已完整下载（大小与索引一致）"""
    vfs = vfs if vfs is not None else _vfs.get(mount["id"])
    if not bool(getattr(vfs, "external_cache", False)):
        return False
    try:
        cache = _cache_path(mount, rel_path)
    except ValueError:
        return False
    try:
        if not os.path.isfile(cache):
            return False
        cached_size = os.path.getsize(cache)
    except OSError:
        return False
    if expected_size is None:
        row = next(
            (r for r in mount_index.list_files(mount["id"])
             if r["rel_path"] == rel_path),
            None,
        )
        expected_size = int((row or {}).get("size") or 0)
    return cached_size == int(expected_size)


def _iter_local_files(root: str):
    """遍历本地缓存里的普通文件（跳过下载中的临时文件）"""
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if name.endswith(_TEMP_SUFFIXES):
                continue
            full = os.path.join(dirpath, name)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if rel.startswith("../"):
                continue
            yield rel, st


def _remove_local(mount: dict, rel_path: str) -> bool:
    """删除本地缓存文件（并清理空父目录），**不动远端**"""
    # 渲染层/桥传入的 rel_path 可能带 `..`（v1.12.3 审查 S2）：本地路径
    # 必须限制在挂载根之内，否则 release 可删挂载目录之外的任意文件。
    try:
        safe_rel = _safe_rel(rel_path)
    except ValueError:
        return False
    rel_path = safe_rel
    path = _backing_path(mount, rel_path)
    try:
        root_abs = os.path.abspath(_local_root(mount))
        if os.path.commonpath([root_abs, os.path.abspath(path)]) != root_abs:
            return False
    except ValueError:
        return False

    # CfAPI 下载任务的暂存缓存与挂载目录分离存放：释放/远端删除时一并清理
    cache_removed = False
    try:
        cache = _cache_path(mount, rel_path)
    except ValueError:
        cache = ""
    if cache and os.path.abspath(cache) != os.path.abspath(path):
        for candidate in (
            cache, cache + ".part", cache + ".jflove-part.json",
            cache + ".jflove-part.json.tmp",
        ):
            try:
                if os.path.isfile(candidate):
                    os.remove(candidate)
                    cache_removed = True
            except OSError:
                pass

    if not os.path.isfile(path):
        return cache_removed
    try:
        os.remove(path)
    except OSError as e:
        logger.warning("删除本地缓存失败 rel=%s: %s", rel_path, type(e).__name__)
        return cache_removed

    root = os.path.abspath(_local_root(mount))
    parent = os.path.dirname(path)
    for _ in range(5):
        if os.path.abspath(parent) == root:
            break
        try:
            if os.listdir(parent):
                break
            os.rmdir(parent)
        except OSError:
            break
        parent = os.path.dirname(parent)
    return True


def _cleanup_cfapi_cache(mount: dict) -> int:
    """
    CfAPI：占位已完全水合后删除对应的暂存缓存，避免大文件长期双份占盘。

    占位仍是脱水/部分水合时保留缓存（后续 FETCH_DATA 直接切区间）。
    """
    mount_id = mount["id"]
    vfs = _vfs.get(mount_id)
    if vfs is None or not bool(getattr(vfs, "external_cache", False)):
        return 0
    root = _cache_dir(mount_id)
    if not os.path.isdir(root):
        return 0
    removed = 0
    with _state_lock:
        active = set(_hydrating.get(mount_id, set())) | set(
            _syncing.get(mount_id, {}).keys(),
        )
    for rel, _st in list(_iter_local_files(root)):
        # 正在水合/下载的文件可能仍有回调在读缓存，本轮不删
        if rel in active:
            continue
        try:
            if not vfs.is_cached(rel):
                continue
        except Exception:  # noqa: BLE001 - 判定失败保留缓存
            continue
        try:
            os.remove(os.path.join(root, rel.replace("/", os.sep)))
            removed += 1
        except OSError:
            pass
        for suffix in (".part", ".jflove-part.json", ".jflove-part.json.tmp"):
            try:
                leftover = os.path.join(root, rel.replace("/", os.sep) + suffix)
                if os.path.isfile(leftover):
                    os.remove(leftover)
            except OSError:
                pass
    return removed


def purge_cache(mount_id: str) -> None:
    """删除某挂载点的 CfAPI 下载暂存缓存目录（删除挂载点时调用）"""
    import shutil

    shutil.rmtree(_cache_dir(mount_id), ignore_errors=True)


def note_local_change(mount_id: str, rel_path: str) -> None:
    """
    记录「本挂载点内某文件被新建 / 修改」。

    由 FUSE 写回调在文件系统线程调用，必须**极快返回**：只记录时间戳，
    真正的上传在自动同步线程里做。
    """
    rel = (rel_path or "").strip("/")
    if not rel or rel.endswith(_TEMP_SUFFIXES):
        return
    with _state_lock:
        _pending.setdefault(mount_id, {}).setdefault(rel, time.monotonic())
        _dirty.setdefault(mount_id, set()).add(rel)
        _failed.get(mount_id, {}).pop(rel, None)


def _mark_fetched(mount_id: str, rel_path: str) -> None:
    """记录「刚把远端内容拉到本地」的时刻，供上传判定排他"""
    with _state_lock:
        _recent_fetch.setdefault(mount_id, {})[rel_path] = time.monotonic()


def _recently_fetched(mount_id: str, rel_path: str) -> bool:
    """该文件是否刚被水合 / 下载过（此时不应当作本地修改上传）"""
    with _state_lock:
        stamp = _recent_fetch.get(mount_id, {}).get(rel_path)
    return bool(stamp and time.monotonic() - stamp < _FETCH_GRACE)


def _scan_interval(vfs: object | None) -> float:
    """FUSE 有写回调 ⇒ 扫描可稀疏；其余平台（含 CfAPI）依赖扫描发现变更"""
    if vfs is not None and mount_vfs.backend() == "fuse":
        return _SCAN_INTERVAL_FUSE
    return _SCAN_INTERVAL_POLL


def _is_busy(mount_id: str, rel_path: str) -> bool:
    """该文件是否正在传输或处于失败退避中"""
    with _state_lock:
        if rel_path in _syncing.get(mount_id, {}):
            return True
        until = _retry_at.get(mount_id, {}).get(rel_path)
    return bool(until and time.monotonic() < until)


def _reap_transfers(mount: dict) -> None:
    """
    回收已结束的传输任务。

    成功：用本地 size/mtime 更新索引，避免下一轮又被判成「本地新增」；
    失败：退避一段时间再重试，避免每 2 秒重复提交。
    """
    mount_id = mount["id"]
    tasks = {t.id: t for t in transfer_manager.tasks}
    done: list[tuple[str, str]] = []
    with _state_lock:
        current = dict(_syncing.get(mount_id, {}))
        # 与 _syncing 同一把锁下快照「下载中」集合：避免第一轮回收与
        # `_fetch_range` / `_download_to_local` 的 `_mark_download_done`
        # 交错后，把已结束的下载误判成上传（会把缓存/占位当本地新增上传）。
        download_snapshot = set(_download_rels.get(mount_id, set()))

    for rel, task_id in current.items():
        # 审查 R3：提交中的占位不是"任务消失"，绝不能当 gone 清掉（否则单飞失效）
        if task_id == "__submitting__":
            continue
        task = tasks.get(task_id)
        if task is None:
            done.append((rel, "gone"))
            continue
        status = getattr(task.status, "value", task.status)
        if status == "completed":
            if rel in _download_rels.get(mount_id, set()):
                # CfAPI 下载任务写的是独立暂存缓存（不是挂载根目录里的占位）：
                # 索引里的 size/mtime 本来就是远端值，不能拿缓存文件的 mtime 覆盖
                # （否则占位 mtime != 索引，会被本地扫描误判为本地修改）。
                done.append((rel, "completed"))
                continue
            path = _backing_path(mount, rel)
            try:
                st = os.stat(path)
                existing = next(
                    (r for r in mount_index.list_files(mount_id) if r["rel_path"] == rel),
                    None,
                )
                mount_index.upsert_files(mount_id, [{
                    "rel_path": rel,
                    "size": int(st.st_size),
                    "mtime": st.st_mtime,
                    "rev": int((existing or {}).get("rev") or 0),
                    "is_dir": False,
                }])
            except OSError:
                pass
            done.append((rel, "completed"))
        elif status in ("failed", "cancelled"):
            done.append((rel, status))

    for rel, reason in done:
        with _state_lock:
            task_id = _syncing.get(mount_id, {}).get(rel) or ""
            is_download = rel in _download_rels.get(mount_id, set())
        task = None
        getter = getattr(transfer_manager, "get_task", None)
        if task_id and getter is not None:
            task = getter(task_id)
        if task is None and task_id:
            task = next(
                (t for t in transfer_manager.tasks
                 if str(getattr(t, "id", "")) == str(task_id)),
                None,
            )
        if task is not None:
            kind = getattr(getattr(task, "kind", None), "value", "upload")
        else:
            kind = "download" if (is_download or rel in download_snapshot) else "upload"
        with _state_lock:
            _syncing.get(mount_id, {}).pop(rel, None)
            if kind == "download":
                # 审查 M5/R4：下载（水合）失败/取消/任务丢失：只记下载失败态，
                # **不能**当上传失败加入 _dirty（否则会被当成本地改动再上传）。
                # 任务被 clear_finished 清掉（gone）按失败保留原因，不回落「在线」。
                if reason == "failed":
                    _download_failed.setdefault(mount_id, {})[rel] = (
                        (getattr(task, "error", "") or "下载失败").strip()
                        if task is not None else "下载失败"
                    )
                elif reason == "gone":
                    _download_failed.setdefault(mount_id, {})[rel] = (
                        _download_failed.get(mount_id, {}).get(rel) or "下载任务已丢失"
                    )
                elif reason == "cancelled":
                    _download_failed.get(mount_id, {}).pop(rel, None)
                else:
                    _download_failed.get(mount_id, {}).pop(rel, None)
                _download_rels.get(mount_id, set()).discard(rel)
                continue
            if reason in ("failed", "cancelled"):
                _retry_at.setdefault(mount_id, {})[rel] = (
                    time.monotonic() + _RETRY_BACKOFF
                )
                _dirty.setdefault(mount_id, set()).add(rel)
                if reason == "failed":
                    _failed.setdefault(mount_id, {})[rel] = (
                        (getattr(task, "error", "") or "上传失败").strip()
                    )
            else:
                _dirty.get(mount_id, set()).discard(rel)
                _failed.get(mount_id, {}).pop(rel, None)
    if done:
        logger.debug("传输回收：%s", done)


def _flush_uploads(mount: dict) -> int:
    """
    把本地新增 / 修改的文件排队上传到远端。

    :returns: 本轮新提交的任务数
    """
    mount_id = mount["id"]
    vfs = _vfs.get(mount_id)
    root = _local_root(mount, vfs)
    if not root or not os.path.isdir(root):
        return 0

    mono = time.monotonic()
    with _state_lock:
        has_pending = bool(_pending.get(mount_id))
        last_scan = _last_scan.get(mount_id, 0.0)
    # 有明确变更通知就立刻处理；否则按兜底间隔整目录扫描
    if not has_pending and mono - last_scan < _scan_interval(vfs):
        return 0
    with _state_lock:
        _last_scan[mount_id] = mono

    rows = {r["rel_path"]: r for r in mount_index.list_files(mount_id)}
    now = time.time()
    submitted = 0

    for rel, st in _iter_local_files(root):
        if _is_busy(mount_id, rel):
            with _state_lock:
                _dirty.setdefault(mount_id, set()).add(rel)
            continue
        if vfs is not None and getattr(vfs, "is_open_for_write", None) is not None:
            try:
                if vfs.is_open_for_write(rel):
                    continue
            except Exception:  # noqa: BLE001 - 判断失败按可上传处理
                pass

        # Windows CfAPI：脱水占位是「普通文件」，但它没有本地内容。
        # 若索引缺失/被重置，扫描会把它当成本地文件 —— 一旦上传就会先触发水合
        # （整文件下载）再传回，纯属浪费。未水合的占位一律跳过。
        if vfs is not None and getattr(vfs, "is_cached", None) is not None:
            try:
                if not vfs.is_cached(rel):
                    continue
            except Exception:  # noqa: BLE001 - 判定失败按可上传处理
                pass

        with _state_lock:
            first_seen = _pending.get(mount_id, {}).get(rel)
        # 文件刚写完 / 刚被通知：等它稳定，避免上传半截内容
        if now - st.st_mtime < _SETTLE_SECONDS:
            continue
        if first_seen is not None and mono - first_seen < _SETTLE_SECONDS:
            continue

        row = rows.get(rel)
        # 刚水合 / 刚下载的文件：CfAPI 水合可能刷新本地 mtime，不能据此判定「本地修改」
        if _recently_fetched(mount_id, rel) and (
            row is None or int(row["size"]) == int(st.st_size)
        ):
            continue
        if row is not None and not row["is_dir"]:
            unchanged = (
                int(row["size"]) == int(st.st_size)
                and abs(float(row["mtime"]) - st.st_mtime) < 1.0
            )
            if unchanged:
                with _state_lock:
                    _pending.get(mount_id, {}).pop(rel, None)
                    _dirty.get(mount_id, set()).discard(rel)
                continue

        remote_dir = "/".join(
            p for p in [_prefix_of(mount), os.path.dirname(rel)] if p
        )
        local = os.path.join(root, rel.replace("/", os.sep))
        try:
            task_id = transfer_manager.submit_upload(
                int(mount["disk_id"]), remote_dir, local,
            )
        except Exception as e:  # noqa: BLE001 - 单个文件失败不应中断整轮
            logger.warning("提交上传失败 rel=%s: %s", rel, type(e).__name__)
            with _state_lock:
                _retry_at.setdefault(mount_id, {})[rel] = mono + _RETRY_BACKOFF
            continue

        with _state_lock:
            _syncing.setdefault(mount_id, {})[rel] = task_id
            _pending.get(mount_id, {}).pop(rel, None)
            _dirty.setdefault(mount_id, set()).add(rel)
            _failed.get(mount_id, {}).pop(rel, None)
        submitted += 1
        logger.info("本地变更已排队上传：%s", rel)

    return submitted


def _apply_remote_changes(
    mount: dict,
    upserts: list[dict],
    deletes: list[str],
) -> None:
    """
    把远端变化落到本地缓存，保证「本地 == 远端」。

    - 远端删除 ⇒ 本地缓存删除；
    - 远端修改（服务端 mtime 更新）⇒ 本地缓存过期，删除后下次读取重新下载。
    """
    mount_id = mount["id"]
    vfs = _vfs.get(mount_id)
    with _state_lock:
        dirty = set(_dirty.get(mount_id, set()))
    for rel in deletes:
        if _is_busy(mount_id, rel):
            continue
        if rel in dirty:
            # 本地有尚未上传的改动：宁可保留本地文件（下一轮会重新上传），也不删用户数据
            logger.info("远端已删除但本地有改动，保留本地文件：%s", rel)
            continue
        _remove_local(mount, rel)

    for row in upserts:
        if row.get("is_dir"):
            continue
        rel = row["rel_path"]
        if _is_busy(mount_id, rel):
            continue
        path = _backing_path(mount, rel, vfs)
        try:
            st = os.stat(path)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        remote_mtime = float(row.get("mtime") or 0)
        if remote_mtime > st.st_mtime + 1.0:
            logger.info("远端已更新，丢弃本地旧缓存：%s", rel)
            _remove_local(mount, rel)


def refresh_mount(mount: dict, quiet: bool = False) -> dict:
    """
    拉取增量并更新索引，同时把远端变化落到本地缓存。

    :param mount: 挂载点配置字典
    :param quiet: True 表示由自动同步线程调用，不打印 INFO 日志
    :returns: `{applied, deleted, latest_rev, reset_required}`
    """
    mount_id = mount["id"]
    disk_id = int(mount["disk_id"])
    prefix = _prefix_of(mount)
    since = mount_index.get_last_rev(mount_id)

    # 同一路径可能多次变更：以最后一次为准
    final: dict[str, dict | None] = {}
    latest = since
    reset_required = False

    for _ in range(_MAX_PAGES):
        resp = http_client.post("/api/v1/files/journal", {
            "disk_id": disk_id,
            "prefix": prefix,
            "since_rev": since,
            "limit": 500,
        })
        if resp.get("reset_required"):
            reset_required = True
            break

        changes = resp.get("changes") or []
        for c in changes:
            rel = _to_rel(str(c.get("path", "")), prefix)
            if rel is None:
                continue
            if c.get("op") == "delete":
                final[rel] = None
            else:
                final[rel] = {
                    "rel_path": rel,
                    "size": int(c.get("size") or 0),
                    "mtime": float(c.get("mtime") or 0),
                    "rev": int(c.get("rev") or 0),
                    "is_dir": bool(c.get("is_dir")),
                }

        latest = int(resp.get("latest_rev") or latest)
        if not resp.get("has_more") or not changes:
            break
        since = latest

    if reset_required:
        # 游标过旧：清空索引并全量重建
        mount_index.reset_mount(mount_id)
        return reconcile_mount(mount)

    upserts = [v for v in final.values() if v is not None]
    deletes = [k for k, v in final.items() if v is None]
    mount_index.upsert_files(mount_id, upserts)
    mount_index.delete_files(mount_id, deletes)
    mount_index.set_last_rev(mount_id, latest)
    _apply_remote_changes(mount, upserts, deletes)

    if not quiet:
        logger.info(
            "挂载点增量同步：id=%s 更新=%s 删除=%s rev=%s",
            mount_id, len(upserts), len(deletes), latest,
        )
    sync_placeholders(mount)
    return {
        "applied": len(upserts),
        "deleted": len(deletes),
        "latest_rev": latest,
        "reset_required": False,
    }


def reconcile_mount(mount: dict, quiet: bool = False) -> dict:
    """
    全量对账：用 `/files/scan` 重建索引（发现绕过 API 直接写入磁盘的变更）。

    :param mount: 挂载点配置字典
    :param quiet: True 表示由自动同步线程调用，不打印 INFO 日志
    :returns: `{applied, deleted, latest_rev, reset_required}`
    """
    mount_id = mount["id"]
    disk_id = int(mount["disk_id"])
    prefix = _prefix_of(mount)

    cursor = ""
    seen: set[str] = set()
    rows: list[dict] = []
    latest = 0

    for _ in range(200):
        resp = http_client.post("/api/v1/files/scan", {
            "disk_id": disk_id,
            "prefix": prefix,
            "cursor": cursor,
            "limit": 2000,
        })
        for e in resp.get("entries") or []:
            rel = _to_rel(str(e.get("path", "")), prefix)
            if rel is None or rel in ("", "."):
                continue
            seen.add(rel)
            rows.append({
                "rel_path": rel,
                "size": int(e.get("size") or 0),
                "mtime": float(e.get("mtime") or 0),
                "rev": 0,
                "is_dir": bool(e.get("is_dir")),
            })
        latest = int(resp.get("latest_rev") or latest)
        if not resp.get("has_more"):
            break
        cursor = str(resp.get("next_cursor") or "")
        if not cursor:
            break

    mount_index.upsert_files(mount_id, rows)
    existing = {r["rel_path"] for r in mount_index.list_files(mount_id)}
    stale = [p for p in existing if p not in seen]
    mount_index.delete_files(mount_id, stale)
    mount_index.set_last_rev(mount_id, latest)
    # ⚠ 只更新索引，**不删本地文件**：
    # 「远端清单里没有」既可能是远端删除（应删本地缓存），也可能是
    #   - 本地新建、尚未上传的文件（绝不能删！）
    #   - 服务端磁盘路径配错 / 目录被重建（更不能删！）
    # 真正「远端删除」以 journal 的 delete 事件为准（见 `_apply_remote_changes` 调用点），
    # 那里才允许删除本地缓存。宁可把本地文件重新上传一次，也不能误删用户数据。
    _apply_remote_changes(mount, rows, [])

    if not quiet:
        logger.info(
            "挂载点全量对账：id=%s 文件=%s 清掉=%s rev=%s",
            mount_id, len(rows), len(stale), latest,
        )
    sync_placeholders(mount)
    return {
        "applied": len(rows),
        "deleted": len(stale),
        "latest_rev": latest,
        "reset_required": False,
    }


def _is_cached(
    mount: dict, rel_path: str, local: str, expected_size: int | None = None,
) -> bool:
    """
    判断文件是否已缓存到本地。

    系统挂载生效时**必须问挂载实例**：FUSE / CfAPI 的 stat 会命中远端索引，
    对「仅在线」文件也返回文件类型，`os.path.isfile` 恒为 True。
    """
    vfs = _vfs.get(mount["id"])
    if vfs is not None:
        try:
            if bool(vfs.is_cached(rel_path)):
                return True
        except Exception as e:  # noqa: BLE001 - 判定失败退回文件系统探测
            logger.warning("查询缓存状态失败 rel=%s: %s", rel_path, type(e).__name__)
        # CfAPI：下载任务完成后内容已完整落到本地暂存缓存（平台随时可从缓存
        # 水合占位），不能因为占位尚未写回就显示「在线」——v1.12.3 修复
        # 「大文件下载中→在线」的回落。
        return _cache_ready(mount, rel_path, vfs, expected_size=expected_size)
    return os.path.isfile(local)


def _transfer_progress() -> dict[str, int]:
    """任务 ID → 进度百分比（仅进行中的任务）"""
    result: dict[str, int] = {}
    for task in transfer_manager.tasks:
        status = getattr(task.status, "value", task.status)
        if status in ("pending", "hashing", "running"):
            result[task.id] = task.percent
    return result


def list_files(mount: dict) -> list[dict]:
    """
    列出挂载点的全部远端文件，并标记本地状态与传输进度。

    :param mount: 挂载点配置字典
    :returns: 每项含 rel_path / size / mtime / is_dir / cached / state / progress /
              direction / error

    `state` 取值：
      - `synced`      已同步（本地有实体，且与远端一致）
      - `pending`     待上传（本地有改动，排队中）
      - `hashing`     校验中（上传前先算 SHA256；进度按字节计，到 100% 后**才开始上传**）
      - `uploading`   上传中（`progress` 为 0-100）
      - `finalizing`  服务端处理中（分片已传完，正在合并 + 校验；大文件可能持续数十秒）
      - `downloading` 下载中（读取触发的按需下载，或手动预取）
      - `failed`      传输失败（`error` 为原因，30s 后自动重试）
      - `online`      在线（本地无实体，读取时自动下载）
    """
    mount_id = mount["id"]
    with _state_lock:
        syncing = dict(_syncing.get(mount_id, {}))
        dirty = set(_dirty.get(mount_id, set()))
        hydrating = set(_hydrating.get(mount_id, set()))
        failed = dict(_failed.get(mount_id, {}))
        download_failed = dict(_download_failed.get(mount_id, {}))

    tasks = {t.id: t for t in transfer_manager.tasks}
    progress = _transfer_progress()

    rows = mount_index.list_files(mount_id)
    # 关键：**本地新建、尚未上传完成的文件还不在索引里**。
    # 不补出来的话，用户完全看不到「正在上传什么」。
    known = {r["rel_path"] for r in rows}
    for rel in sorted((dirty | set(syncing) | set(failed)) - known):
        path = _backing_path(mount, rel)
        try:
            st = os.stat(path)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        rows.append({
            "rel_path": rel,
            "size": int(st.st_size),
            "mtime": st.st_mtime,
            "rev": 0,
            "is_dir": False,
        })

    result: list[dict] = []
    for row in sorted(rows, key=lambda r: r["rel_path"]):
        rel = row["rel_path"]
        local = _local_path(mount, rel)
        task_id = syncing.get(rel)
        task = tasks.get(task_id) if task_id else None
        kind = getattr(getattr(task, "kind", None), "value", "upload")
        task_status = getattr(getattr(task, "status", None), "value", "")

        if task_id is not None:
            if kind == "download":
                state, direction = "downloading", "download"
            elif task_status == "hashing":
                # 校验阶段进度也会到 100%，不单独标出来会被误认为「传完了」
                state, direction = "hashing", "upload"
            elif getattr(task, "phase", "") == "finalizing":
                # 分片已传完：服务端正在合并/校验，远端目录此时还看不到成品
                state, direction = "finalizing", "upload"
            else:
                state, direction = "uploading", "upload"
            percent = progress.get(task_id, 0)
        elif rel in hydrating:
            state, direction, percent = "downloading", "download", 0
        elif rel in failed:
            state, direction, percent = "failed", "upload", 0
        elif rel in dirty:
            state, direction, percent = "pending", "upload", 0
        elif rel in download_failed and not _is_cached(
            mount, rel, local, expected_size=int(row.get("size") or 0),
        ):
            # v1.12.0：下载（水合）失败必须保留失败态与原因，不能静默回落为「在线」
            state, direction, percent = "failed", "download", 0
        elif _is_cached(mount, rel, local, expected_size=int(row.get("size") or 0)):
            state, direction, percent = "synced", "", 100
        else:
            state, direction, percent = "online", "", 0

        stalled_for = 0
        elapsed = 0
        if task is not None:
            now = time.monotonic()
            if state == "finalizing":
                # 合并阶段服务端无法上报百分比：显示「已处理 N 秒」，不判为卡住
                elapsed = int(now - getattr(task, "phase_started_at", now))
            elif state in ("hashing", "uploading", "downloading"):
                last = getattr(task, "last_progress_at", 0.0)
                if last and now - last > _STALL_SECONDS:
                    stalled_for = int(now - last)

        result.append({
            **row,
            # 审查 L3：下载失败不代表已缓存
            "cached": state in ("synced", "uploading", "pending", "failed")
            and not (state == "failed" and direction == "download"),
            "state": state,
            "direction": direction,
            "progress": percent,
            "error": download_failed.get(rel) or failed.get(rel, ""),
            "stalled": stalled_for,
            "elapsed": elapsed,
            "local_path": local,
        })
    return result


def list_files_page(
    mount: dict,
    *,
    dir_path: str = "",
    query: str = "",
    state: str = "",
    offset: int = 0,
    limit: int = 100,
) -> dict:
    """
    分页读挂载点文件（v1.12.0：大目录页面用）。

    与 `list_files` 同口径（状态、进度、失败原因一致），但支持目录过滤、
    搜索与分页；返回 `{files, total, offset, limit, dir_path, query, state}`。

    :param mount: 挂载点配置字典
    :param dir_path: 只看该目录的直接子项（空 = 根目录）；目录本身始终返回
    :param query: 文件路径关键字（大小写不敏感）
    :param state: 状态筛选（synced/online/downloading/failed/...；空 = 全部）
    :param offset: 从第几项开始
    :param limit: 每页数量（1~1000）
    """
    rows = list_files(mount)
    dir_norm = (dir_path or "").strip("/")
    query_low = (query or "").strip().lower()

    # 目录视图：该目录的直接子项（文件 + 直接子目录汇总行）
    if dir_norm:
        direct: list[dict] = []
        seen_dirs: set[str] = set()
        for row in rows:
            rel = row["rel_path"]
            if not rel.startswith(dir_norm + "/"):
                continue
            rest = rel[len(dir_norm) + 1:]
            if "/" in rest:
                name = rest.split("/", 1)[0]
                if name in seen_dirs:
                    continue
                seen_dirs.add(name)
                direct.append({
                    "rel_path": f"{dir_norm}/{name}",
                    "size": 0, "mtime": 0, "rev": 0, "is_dir": True,
                    "cached": False, "state": "online",
                    "direction": "", "progress": 0, "error": "",
                    "stalled": 0, "elapsed": 0,
                    "local_path": _local_path(mount, f"{dir_norm}/{name}"),
                })
            else:
                direct.append(row)
    else:
        direct = []
        seen_dirs = set()
        for row in rows:
            rel = row["rel_path"]
            if "/" in rel:
                name = rel.split("/", 1)[0]
                if name in seen_dirs:
                    continue
                seen_dirs.add(name)
                direct.append({
                    "rel_path": name,
                    "size": 0, "mtime": 0, "rev": 0, "is_dir": True,
                    "cached": False, "state": "online",
                    "direction": "", "progress": 0, "error": "",
                    "stalled": 0, "elapsed": 0,
                    "local_path": _local_path(mount, name),
                })
            else:
                direct.append(row)

    filtered = direct
    if query_low:
        # 搜索跨整个挂载点（不局限当前目录的直接子项），匹配完整相对路径
        filtered = [r for r in rows if query_low in r["rel_path"].lower()]
        if state:
            filtered = [r for r in filtered if r["state"] == state]
    elif state:
        filtered = [r for r in filtered if r["state"] == state]
    filtered.sort(key=lambda r: r["rel_path"])
    total = len(filtered)
    start = max(0, int(offset))
    size = max(1, min(1000, int(limit or 100)))
    return {
        "files": filtered[start:start + size],
        "total": total,
        "offset": start,
        "limit": size,
        "dir_path": dir_norm,
        "query": query or "",
        "state": state or "",
    }


def _ensure_download_task(mount: dict, rel_path: str, target: dict | None = None) -> str:
    """
    取得（或提交）该文件的下载任务 —— **按 mount_id + rel_path 单飞**（v1.12.0）。

    所有挂载下载（手动预取 / FUSE 水合 / 重试）都走这里，统一进
    `transfer_manager`（有进度、可取消、失败可重试、断点续传、任务页可见）。

    审查 M4 修复：在持锁期间写入占位 `_syncing[rel] = "__submitting__"`，
    其他并发线程在 Condition 上等待提交方回填 task_id 后复用 —— 不会重复提交。

    :param mount: 挂载点配置
    :param rel_path: 相对挂载点根路径
    :param target: 索引行（可省略，函数内会查）
    :returns: 任务 ID
    :raises ValueError: 文件不在索引中
    """
    mount_id = mount["id"]
    with _download_cond:
        while True:
            task_id = _syncing.get(mount_id, {}).get(rel_path)
            if task_id == "__submitting__":
                # 另一线程正在提交：等它回填（最多 10 秒）
                if not _download_cond.wait(timeout=10):
                    raise TimeoutError("等待下载任务提交超时")
                continue
            if task_id:
                existing = getattr(transfer_manager, "get_task", None)
                if existing is None:
                    # 测试替身（无 get_task）：按旧语义认为任务在跑
                    return task_id
                task = existing(task_id)
                if task is not None:
                    status = getattr(getattr(task, "status", None), "value", "")
                    if status in ("pending", "hashing", "running"):
                        return task_id
                # task 已不存在（clear_finished 清掉）或已结束：陈旧登记，重新提交。
                # v1.12.3 审查：此前把 None 当"测试替身"直接返回过期 task_id，
                # 导致下一次水合直接失败「下载任务已丢失」。
            # 抢到提交权（占位）
            _syncing.setdefault(mount_id, {})[rel_path] = "__submitting__"
            _download_rels.setdefault(mount_id, set()).add(rel_path)
            # 注意：不要在这里清 `_download_failed` —— 新任务成功后才清
            # （v1.12.3 审查：提交前清会把旧失败原因丢掉，invalidated 后又没重新下）。
            break

    try:
        if target is None:
            target = next(
                (r for r in mount_index.list_files(mount_id)
                 if r["rel_path"] == rel_path),
                None,
            )
        if target is None:
            raise ValueError("文件不在挂载点索引中，请先刷新")

        local = _download_save_path(mount, rel_path)
        parent = os.path.dirname(local)
        if parent:
            os.makedirs(parent, exist_ok=True)
        remote_rel = _remote_rel(mount, rel_path)
        task_id = transfer_manager.submit_download(
            int(mount["disk_id"]),
            remote_rel,
            local,
            filename=os.path.basename(rel_path),
            file_size=int(target.get("size") or 0),
            remote_mtime=float(target.get("mtime") or 0),
        )
    except Exception:
        with _download_cond:
            if _syncing.get(mount_id, {}).get(rel_path) == "__submitting__":
                _syncing[mount_id].pop(rel_path, None)
            _download_rels.get(mount_id, set()).discard(rel_path)
            _download_cond.notify_all()
        raise

    with _download_cond:
        _syncing.setdefault(mount_id, {})[rel_path] = task_id
        _download_rels.setdefault(mount_id, set()).add(rel_path)
        _download_cond.notify_all()
    _mark_fetched(mount_id, rel_path)
    return task_id


def _trigger_cfapi_hydrate(mount: dict, rel_path: str) -> None:
    """CfAPI：下载任务提交后触发占位水合（把暂存缓存内容写回占位）"""
    vfs = _vfs.get(mount["id"])
    if vfs is None or not bool(getattr(vfs, "external_cache", False)):
        return
    hydrate = getattr(vfs, "hydrate_async", None)
    if hydrate is None:
        return
    try:
        hydrate(rel_path)
    except Exception as e:  # noqa: BLE001 - 触发水合失败由状态/重试兜底
        logger.warning("触发 CfAPI 水合失败 rel=%s: %s", rel_path, type(e).__name__)


def download_file(mount: dict, rel_path: str) -> dict:
    """
    提交下载任务（把远端文件缓存到本地目录）。

    v1.12.0：改走 `_ensure_download_task`（同一文件单飞；已有进行中的任务直接复用）。

    :param mount: 挂载点配置字典
    :param rel_path: 相对挂载点根的路径
    :returns: `{task_id, local_path}`
    :raises ValueError: 文件不在索引中
    """
    task_id = _ensure_download_task(mount, rel_path)
    _trigger_cfapi_hydrate(mount, rel_path)
    return {"task_id": task_id, "local_path": _local_path(mount, rel_path)}


def retry_download(mount: dict, rel_path: str) -> dict:
    """
    重试一个下载失败的文件（v1.12.0）。

    清理下载失败态后重新提交/复用下载任务。
    """
    with _state_lock:
        _download_failed.get(mount["id"], {}).pop(rel_path, None)
        _retry_at.get(mount["id"], {}).pop(rel_path, None)
    task_id = _ensure_download_task(mount, rel_path)
    _trigger_cfapi_hydrate(mount, rel_path)
    return {"task_id": task_id, "local_path": _local_path(mount, rel_path)}


def release_file(mount: dict, rel_path: str) -> dict:
    """
    释放本地缓存（删除本地文件，**不影响远端**）。

    :param mount: 挂载点配置字典
    :param rel_path: 相对挂载点根的路径
    :returns: `{removed}`
    """
    # 必须用底层路径：挂载生效时 `local_path` 是 FUSE 视图，
    # `os.path.isfile` 会命中索引、对「仅在线」文件也返回 True。
    removed = _remove_local(mount, rel_path)
    return {"removed": removed}


def _remote_rel(mount: dict, rel_path: str) -> str:
    """相对挂载点根的路径 → 磁盘内完整相对路径"""
    return "/".join(p for p in [_prefix_of(mount), rel_path] if p)


def _wait_download_task(
    task_id: str,
    guard: "Callable[[], bool] | None" = None,
    on_progress: "Callable[[int, int], None] | None" = None,
) -> str:
    """
    等待下载任务结束（CfAPI 区间水合用），期间持续上报进度。

    不传固定总超时：大文件在慢链路上的下载可能远超 120 秒；平台回调超时由
    `CfReportProviderProgress` 续命（见 `mount_cfapi`），任务失败/取消或
    `guard` 失效（回调已被平台撤销）立即结束等待。

    :param task_id: 传输任务 ID
    :param guard: 可选；返回 False 表示该次取数已取消/被取代
    :param on_progress: 可选；进度回调 fn(已传输字节, 总字节)
    :returns: completed / failed / cancelled / missing / invalidated
    """
    task = None
    getter = getattr(transfer_manager, "get_task", None)
    if getter is not None:
        task = getter(task_id)
    if task is None:
        return "missing"
    last_report = 0.0
    done = getattr(task, "done_event", None)
    while True:
        if guard is not None and not guard():
            return "invalidated"
        status_value = getattr(getattr(task, "status", None), "value", "")
        finished = (
            done.is_set() if done is not None
            else status_value in ("completed", "failed", "cancelled")
        )
        if finished:
            return task.result_status or status_value or "failed"
        if on_progress is not None:
            now = time.monotonic()
            if now - last_report >= 0.5:
                last_report = now
                try:
                    on_progress(int(task.transferred), int(task.file_size))
                except Exception:  # noqa: BLE001 - 进度上报失败不影响下载
                    pass
        if done is not None:
            done.wait(timeout=0.2)
        else:
            time.sleep(0.2)


def _fetch_range(
    mount: dict, rel_path: str, offset: int, length: int,
    guard: "Callable[[], bool] | None" = None,
    on_progress: "Callable[[int, int], None] | None" = None,
) -> bytes:
    """
    CfAPI 水合回调：通过传输任务下载整文件到暂存缓存，再返回平台要求的区间。

    v1.12.3：不再直接调 `file_service.download_range`（绕过 `transfer_manager`，
    传输任务页没有记录、不可取消/重试）。现在：
      1. `_ensure_download_task` 提交/复用同一文件的下载任务（单飞）；
      2. 等待任务结束，期间 `on_progress` 上报进度（供 CfAPI 重置平台 60s 超时）；
      3. 成功后从暂存缓存切出 `[offset, offset+length)` 交给平台写回占位；
      4. 失败保留 `_download_failed`（界面显示「失败（下载）」），不回落「在线」。

    审查 R5：`guard` 为「本次取数仍有效」的检查回调，失效时**不做**任何成功侧效应。

    :param mount: 挂载点配置
    :param rel_path: 相对挂载点根的路径
    :param offset: 起始偏移
    :param length: 期望字节数
    :param guard: 可选；返回 False 表示该次取数已被取消/取代
    :param on_progress: 可选；进度回调 fn(已完成字节, 总字节)
    :returns: 该区间明文（文件尾可能短于 length）
    """
    mount_id = mount["id"]
    with _state_lock:
        _hydrating.setdefault(mount_id, set()).add(rel_path)
    try:
        if guard is not None and not guard():
            raise TimeoutError("区间取数已被取消")

        # 缓存命中：平台对同一文件可能分多次回调（不同区间），暂存缓存已完整
        # 且与索引大小一致时直接切区间，不重复提交下载任务。
        vfs = _vfs.get(mount_id)
        if bool(getattr(vfs, "external_cache", False)):
            with _state_lock:
                busy = rel_path in _syncing.get(mount_id, {})
            row = next(
                (r for r in mount_index.list_files(mount_id)
                 if r["rel_path"] == rel_path),
                None,
            )
            expected_size = int((row or {}).get("size") or -1)
            if (
                expected_size >= 0
                and not busy
                and _cache_ready(mount, rel_path, vfs, expected_size=expected_size)
            ):
                cache = _cache_path(mount, rel_path)
                with open(cache, "rb") as f:
                    f.seek(max(0, int(offset)))
                    data = f.read(max(0, int(length)))
                if guard is not None and not guard():
                    raise TimeoutError("区间取数已被取消")
                with _state_lock:
                    _download_failed.get(mount_id, {}).pop(rel_path, None)
                _mark_fetched(mount_id, rel_path)
                return data

        try:
            task_id = _ensure_download_task(mount, rel_path)
        except Exception as e:
            if guard is not None and not guard():
                raise TimeoutError("区间取数已被取消") from e
            with _state_lock:
                _download_failed.setdefault(mount_id, {})[rel_path] = (
                    str(e) or "下载失败"
                )
            raise

        with _state_lock:
            _fetch_task_waiters[task_id] = _fetch_task_waiters.get(task_id, 0) + 1
        try:
            result = _wait_download_task(
                task_id, guard=guard, on_progress=on_progress,
            )
        finally:
            with _state_lock:
                left = _fetch_task_waiters.get(task_id, 1) - 1
                if left <= 0:
                    _fetch_task_waiters.pop(task_id, None)
                else:
                    _fetch_task_waiters[task_id] = left
        if result == "invalidated":
            # 平台撤销了**本区间**的取数（CANCEL_FETCH_DATA 可能只是子区间）。
            # 只有没有任何其他区间还在等这个共享下载任务时才取消它；
            # 同时清掉本文件的单飞登记，避免下一次回调复用正在取消的任务。
            with _state_lock:
                still_waiting = _fetch_task_waiters.get(task_id, 0)
            if still_waiting <= 0:
                cancel = getattr(transfer_manager, "cancel", None)
                if cancel is not None:
                    try:
                        cancel(task_id)
                    except Exception:  # noqa: BLE001 - 取消失败不影响本次返回
                        pass
                _mark_download_done(mount_id, rel_path, task_id)
            raise TimeoutError("区间取数已被取消")
        if result != "completed":
            missing = result == "missing"
            if guard is not None and not guard():
                raise TimeoutError("区间取数已被取消")
            task = None
            getter = getattr(transfer_manager, "get_task", None)
            if getter is not None and not missing:
                task = getter(task_id)
            err = ""
            if task is not None:
                err = (getattr(task, "error", "") or "").strip()
            if not err:
                err = "下载任务已丢失" if missing else (
                    "下载已取消" if result == "cancelled" else "下载失败"
                )
            with _state_lock:
                _download_failed.setdefault(mount_id, {})[rel_path] = err
            _mark_download_done(mount_id, rel_path, task_id)
            raise RuntimeError(err)

        cache = _cache_path(mount, rel_path)
        try:
            with open(cache, "rb") as f:
                f.seek(max(0, int(offset)))
                data = f.read(max(0, int(length)))
        except OSError as e:
            if guard is not None and not guard():
                raise TimeoutError("区间取数已被取消") from e
            with _state_lock:
                _download_failed.setdefault(mount_id, {})[rel_path] = (
                    "本地缓存读取失败"
                )
            raise ValueError("本地缓存读取失败") from e
        _mark_download_done(mount_id, rel_path, task_id)
        with _state_lock:
            _download_failed.get(mount_id, {}).pop(rel_path, None)
        _mark_fetched(mount_id, rel_path)
        return data
    finally:
        with _state_lock:
            _hydrating.get(mount_id, set()).discard(rel_path)


def _download_to_local(mount: dict, rel_path: str, dest: str) -> None:
    """
    FUSE 水合回调：把远端文件**流式写入**目标路径（v1.12.0 统一走传输任务）。

    旧实现在这里直接调 `file_service.download_file`，绕过了 `transfer_manager`：
    传输任务页看不到、无法取消/重试，失败后状态直接回落「在线」（用户反馈
    「下载一会儿就从下载中变为在线」）。现在改为：
      1. 通过 `_ensure_download_task` 提交/复用**同一个**下载任务；
      2. 等待任务结束（`wait_for_task`，不依赖 Qt 事件循环）；
      3. 成功才标记已取；失败保留下载失败态并抛出（文件系统返回 EIO）。

    :param mount: 挂载点配置
    :param rel_path: 相对挂载点根的路径
    :param dest: 目标绝对路径（底层真实路径）
    """
    mount_id = mount["id"]
    with _state_lock:
        _hydrating.setdefault(mount_id, set()).add(rel_path)
    try:
        task_id = _ensure_download_task(mount, rel_path)
        wait = getattr(transfer_manager, "wait_for_task", None)
        if wait is not None:
            try:
                # 大文件兜底给足 30 分钟（保留原有限时，任务卡死时 FUSE 读
                # 不能无限阻塞；任务失败/取消会正常结束 done_event）。
                result = wait(task_id, timeout=1800)
            except TimeoutError as exc:
                with _state_lock:
                    _download_failed.setdefault(mount_id, {})[rel_path] = str(exc)
                _mark_download_done(mount_id, rel_path, task_id)
                raise RuntimeError("下载超时") from exc
            if result != "completed":
                task = None
                getter = getattr(transfer_manager, "get_task", None)
                if getter is not None:
                    task = getter(task_id)
                err = (getattr(task, "error", "") or "下载失败") if task else "下载失败"
                with _state_lock:
                    _download_failed.setdefault(mount_id, {})[rel_path] = err
                _mark_download_done(mount_id, rel_path, task_id)
                raise RuntimeError(err)
        else:
            # 兼容测试替身（无 wait_for_task）：按旧语义直接写盘
            file_service.download_file(
                int(mount["disk_id"]), _remote_rel(mount, rel_path), dest,
            )
        _mark_download_done(mount_id, rel_path, task_id)
        with _state_lock:
            _download_failed.get(mount_id, {}).pop(rel_path, None)
        _mark_fetched(mount_id, rel_path)
    finally:
        with _state_lock:
            _hydrating.get(mount_id, set()).discard(rel_path)


def _mark_download_done(mount_id: str, rel_path: str, task_id: str) -> None:
    """清理下载任务登记（成功 / 失败均调用；失败原因由 `_download_failed` 保留）"""
    with _state_lock:
        cur = _syncing.get(mount_id, {})
        if cur.get(rel_path) == task_id:
            cur.pop(rel_path, None)
        _download_rels.get(mount_id, set()).discard(rel_path)


def enable_vfs(mount: dict) -> bool:
    """
    启用挂载点：启动自动同步，并在可能时建立系统级挂载。

    自动同步（上传本地新增 / 修改、把远端变化落到本地）**不依赖**系统挂载：
    即使 CfAPI / FUSE 不可用，挂载点的本地目录也应保持与远端一致。

    :param mount: 挂载点配置
    :returns: 是否建立了系统级挂载（False 时上层降级为应用内视图）
    """
    mid = mount["id"]
    start_auto_sync(mount)

    if not mount_vfs.is_available():
        return False

    if _vfs.get(mid) is not None:
        return True

    vfs = mount_vfs.create_mount(
        mid,
        mount["local_path"],
        fetch_range=lambda rel, off, ln, guard=None, on_progress=None: _fetch_range(
            mount, rel, off, ln, guard=guard, on_progress=on_progress),
        download_to=lambda rel, dest: _download_to_local(mount, rel, dest),
        listing=lambda: mount_index.list_files(mid),
        on_local_change=lambda rel: note_local_change(mid, rel),
    )
    if not vfs.start():
        return False
    _vfs[mid] = vfs
    sync_placeholders(mount)
    logger.info("系统挂载已启用：id=%s backend=%s", mid, mount_vfs.backend())
    return True


def restore_mounts(mounts: list[dict]) -> dict:
    """
    恢复「配置为已启用」的挂载点。

    CfAPI 注册会留在系统里，FUSE 挂载则随进程消失；进程异常退出还会留下
    不可访问的死挂载点。进入挂载页时调用本函数，可把状态拉回配置期望：
    `enable_vfs` 内部会先清理残留挂载再重新挂载。

    :param mounts: 挂载点配置列表
    :returns: `{restored, failed}`
    """
    restored = 0
    failed = 0
    for mount in mounts:
        if not mount.get("enabled"):
            continue
        if _vfs.get(mount.get("id", "")) is not None:
            continue
        try:
            ok = enable_vfs(mount)
        except Exception as e:  # noqa: BLE001 - 单个挂载点失败不应拖垮列表
            logger.warning("恢复挂载点失败 id=%s: %s",
                           mount.get("id"), type(e).__name__)
            ok = False
        if ok:
            restored += 1
        else:
            failed += 1
    if restored or failed:
        logger.info("恢复已启用的系统挂载：成功=%s 失败=%s", restored, failed)
    return {"restored": restored, "failed": failed}


def disable_vfs(mount_id: str) -> None:
    """停用挂载点：先停自动同步，再解除系统级挂载"""
    stop_auto_sync(mount_id)
    vfs = _vfs.pop(mount_id, None)
    if vfs is None:
        return
    try:
        vfs.stop()
    except Exception as e:  # noqa: BLE001
        logger.warning("停止系统挂载失败：%s", type(e).__name__)


def disable_all_vfs() -> None:
    """
    解除**全部**系统级挂载。

    必须在应用退出前调用：只结束进程而不注销，Windows 上目录会继续被
    Cloud Filter 接管（资源管理器进不去、也删不掉，v1.7.0 实测缺陷）；
    Linux 上则会残留 FUSE 挂载点，同样不可用。
    """
    for mount_id in list(_vfs.keys()):
        disable_vfs(mount_id)
    for mount_id in list(_sync_workers.keys()):
        stop_auto_sync(mount_id)


def sync_placeholders(mount: dict) -> int:
    """
    按索引把远端文件补成占位（幂等：已存在的跳过）。

    :returns: 本次新增的占位数
    """
    vfs = _vfs.get(mount["id"])
    if vfs is None:
        return 0
    count = 0
    for row in mount_index.list_files(mount["id"]):
        if row["is_dir"]:
            continue
        if vfs.add_file(row["rel_path"], int(row["size"]), float(row["mtime"])):
            count += 1
    return count


def status(mount: dict) -> dict:
    """
    统计挂载点状态（供界面显示「还有多少没同步」）。

    :returns: `{total, synced, online, pending, uploading, downloading, failed,
               local_path, active}`

    `active` 是正在传输的文件列表（最多 20 条）：
    `{rel_path, direction: upload|download, progress, size, error}`。
    """
    rows = [r for r in list_files(mount) if not r["is_dir"]]
    counts = {
        "synced": 0, "online": 0, "pending": 0,
        "hashing": 0, "uploading": 0, "finalizing": 0, "downloading": 0, "failed": 0,
    }
    active: list[dict] = []
    for row in rows:
        state = row["state"]
        if state in counts:
            counts[state] += 1
        if state in ("hashing", "uploading", "finalizing", "downloading"):
            active.append({
                "rel_path": row["rel_path"],
                "direction": row["direction"],
                "progress": row["progress"],
                "size": row["size"],
                "error": "",
                "stalled": row.get("stalled", 0),
                "elapsed": row.get("elapsed", 0),
            })
        elif state == "failed":
            active.append({
                "rel_path": row["rel_path"],
                "direction": "upload",
                "progress": 0,
                "size": row["size"],
                "error": row.get("error", ""),
            })

    active.sort(key=lambda a: (a["direction"], a["rel_path"]))
    return {
        "total": len(rows),
        # 兼容旧字段：cached 现在等于「已同步」
        "cached": counts["synced"],
        **counts,
        "local_path": mount.get("local_path", ""),
        "active": active[:20],
        "active_total": len(active),
    }


class _AutoSync(threading.Thread):
    """
    单个挂载点的自动同步线程。

    每 `_SYNC_INTERVAL` 秒：
      1. 回收已结束的传输任务；
      2. 每 `_PULL_INTERVAL` 秒拉一次远端增量并落到本地；
      3. 扫描本地新增 / 修改并排队上传。

    「删除」不参与上传：FUSE 侧删除不回调，扫描也只看存在的文件。
    """

    def __init__(self, mount: dict):
        super().__init__(daemon=True, name=f"jflove-sync-{mount['id']}")
        self.mount_id = mount["id"]
        self._mount = mount
        self._stop = threading.Event()
        self._last_pull = 0.0
        self._last_reconcile = time.monotonic()
        # 启动后先做一次全量核对：索引可能残留「远端已删除」的条目（journal 重放），
        # 那些条目会让本地真实改动被误判成「未变化」而永远不上传。
        self._need_initial_sync = True

    def run(self) -> None:
        logger.info("自动同步已启动：id=%s", self.mount_id)
        while not self._stop.wait(_SYNC_INTERVAL):
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001 - 线程不能因单轮失败退出
                logger.warning("自动同步失败 id=%s: %s",
                               self.mount_id, type(e).__name__)
        logger.info("自动同步已停止：id=%s", self.mount_id)

    def _tick(self) -> None:
        from src.utils.session import session_manager

        if not session_manager.is_logged_in():
            return
        if self._need_initial_sync:
            self._need_initial_sync = False
            try:
                reconcile_mount(self._mount, quiet=True)
                logger.info("启动全量核对完成：id=%s", self.mount_id)
            except Exception as e:  # noqa: BLE001 - 断网时保持本地可用
                logger.warning("启动全量核对失败 id=%s: %s",
                               self.mount_id, type(e).__name__)
                self._need_initial_sync = True
        if time.monotonic() - self._last_pull >= _PULL_INTERVAL:
            self._last_pull = time.monotonic()
            try:
                refresh_mount(self._mount, quiet=True)
            except Exception as e:  # noqa: BLE001 - 断网时保持本地可用
                logger.warning("拉取远端增量失败 id=%s: %s",
                               self.mount_id, type(e).__name__)
        if time.monotonic() - self._last_reconcile >= _RECONCILE_INTERVAL:
            self._last_reconcile = time.monotonic()
            try:
                # 低频全量核对：兜底「远端被绕过 API 修改 / 删除」造成的索引残留
                reconcile_mount(self._mount, quiet=True)
            except Exception as e:  # noqa: BLE001
                logger.warning("全量核对失败 id=%s: %s",
                               self.mount_id, type(e).__name__)
        _reap_transfers(self._mount)
        _flush_uploads(self._mount)
        try:
            _cleanup_cfapi_cache(self._mount)
        except Exception as e:  # noqa: BLE001 - 清理失败不影响同步
            logger.warning("清理挂载暂存缓存失败 id=%s: %s",
                           self.mount_id, type(e).__name__)

    def stop(self) -> None:
        """请求停止并等待线程退出（幂等）"""
        self._stop.set()
        if self.is_alive():
            self.join(timeout=5.0)


def ensure_auto_sync() -> int:
    """
    保证「配置为已启用」的挂载点都已挂载并运行自动同步。

    供应用启动 / 定时兜底调用：挂载与同步**不依赖用户打开挂载页**
    （否则用户以为在同步，实际什么都没发生）。

    :returns: 本次恢复的挂载点数量
    """
    from src.services import mount_service
    from src.utils.session import session_manager

    if not session_manager.is_logged_in():
        return 0
    try:
        mounts = mount_service.list_mounts()
    except Exception as e:  # noqa: BLE001 - 配置读取失败不影响应用运行
        logger.warning("读取挂载点配置失败：%s", type(e).__name__)
        return 0

    restored = 0
    for mount in mounts:
        if not mount.get("enabled"):
            continue
        mid = mount.get("id", "")
        with _state_lock:
            running = mid in _sync_workers and _sync_workers[mid].is_alive()
        if running and (mid in _vfs or not mount_vfs.is_available()):
            continue
        try:
            if enable_vfs(mount):
                restored += 1
            elif not running:
                start_auto_sync(mount)
                restored += 1
        except Exception as e:  # noqa: BLE001
            logger.warning("恢复挂载点失败 id=%s: %s", mid, type(e).__name__)
    return restored


def start_auto_sync(mount: dict) -> None:
    """启动挂载点的自动同步线程（幂等）"""
    mount_id = mount["id"]
    with _state_lock:
        existing = _sync_workers.get(mount_id)
        if existing is not None and existing.is_alive():
            return
        worker = _AutoSync(mount)
        _sync_workers[mount_id] = worker
    worker.start()


def stop_auto_sync(mount_id: str) -> None:
    """停止挂载点的自动同步线程并清理运行态（幂等）"""
    with _state_lock:
        worker = _sync_workers.pop(mount_id, None)
    if worker is not None:
        worker.stop()
    with _state_lock:
        _pending.pop(mount_id, None)
        _syncing.pop(mount_id, None)
        _retry_at.pop(mount_id, None)
        _last_scan.pop(mount_id, None)
        _recent_fetch.pop(mount_id, None)
        _dirty.pop(mount_id, None)
        _hydrating.pop(mount_id, None)
        _failed.pop(mount_id, None)
        _download_failed.pop(mount_id, None)
        _download_rels.pop(mount_id, None)


def stop_all_auto_sync() -> None:
    """停止全部自动同步线程（退出应用前调用）"""
    for mount_id in list(_sync_workers.keys()):
        stop_auto_sync(mount_id)
