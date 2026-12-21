"""v1.12.3 Linux FUSE 源码级实机验证：真实服务端 + 真实 FUSE 挂载 + transfer_manager 任务。"""
import hashlib, os, shutil, sys, tempfile, time
sys.path.insert(0, "jflove-desktop")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["XDG_DATA_HOME"] = tempfile.mkdtemp(prefix="jf1123_linux_")
from src.services import auth_service, mount_service, mount_sync_service
from src.utils import mount_index, mount_vfs
from src.utils.transfer_manager import transfer_manager

auth_service.do_key_exchange("http://127.0.0.1:8989")
assert auth_service.login("vmtest", "Vm@Test1234") is None

root = tempfile.mkdtemp(prefix="jf1123_fuse_")
mount = {
    "id": "fuse-1123", "name": "fuse-1123", "disk_id": 2,
    "remote_path": "mount-1120", "local_path": root, "enabled": True,
}
print("backend", mount_vfs.backend())
mount_sync_service.refresh_mount(mount)
print("reconcile", mount_sync_service.reconcile_mount(mount))
assert mount_sync_service.enable_vfs(mount), "enable_vfs failed"
try:
    files = {r["rel_path"]: r for r in mount_sync_service.list_files(mount)}
    print("files", sorted(files))
    # 读 50MB 文件（走 FUSE 水合 → transfer_manager 下载任务）
    target = "small-1120.bin"
    path = os.path.join(root, target)
    t0 = time.time()
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    sha = h.hexdigest()
    print("read_sec=%.2f sha=%s" % (time.time() - t0, sha))
    tasks = [t for t in transfer_manager.tasks if t.kind.value == "download"]
    print("download_tasks=%d completed=%s filename=%s" % (
        len(tasks), [t.status.value for t in tasks], [t.filename for t in tasks]))
    row = {r["rel_path"]: r for r in mount_sync_service.list_files(mount)}[target]
    print("row_state=%s cached=%s" % (row["state"], row["cached"]))
finally:
    mount_sync_service.disable_vfs(mount["id"])
    shutil.rmtree(root, ignore_errors=True)
print("DONE")
