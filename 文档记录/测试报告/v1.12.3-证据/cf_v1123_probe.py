"""v1.12.3 Windows CfAPI source-level probe: slow fetch with progress + cache integration."""
import hashlib
import os
import shutil
import sys
import time

sys.path.insert(0, r"C:\jf\app")
from src.utils import mount_cfapi as mc  # noqa: E402

ROOT = r"C:\cf-v1123-probe"
SIZE = 1024 * 1024
CONTENT = bytes((i * 7 + 3) % 251 for i in range(SIZE))
CALLS = []


def fetch_range(rel, offset, length, guard=None, on_progress=None):
    CALLS.append((rel, offset, length))
    for step in range(4):
        time.sleep(0.5)
        if on_progress:
            on_progress(min(SIZE, (step + 1) * 256 * 1024), SIZE)
    if guard is not None and not guard():
        raise TimeoutError("invalidated")
    return CONTENT[offset: offset + length]


if os.path.isdir(ROOT):
    shutil.rmtree(ROOT, ignore_errors=True)
os.makedirs(ROOT, exist_ok=True)
try:
    mc._cldapi.CfUnregisterSyncRoot(ROOT)
except Exception:
    pass
m = mc.WinCfapiMount("v1123probe", ROOT, fetch_range=fetch_range)
print("start=%s external_cache=%s" % (m.start(), getattr(m, "external_cache", None)))
try:
    print("add=%s" % m.add_file("slow.bin", len(CONTENT), 1700000000.0))
    t0 = time.time()
    data = open(os.path.join(ROOT, "slow.bin"), "rb").read()
    print("elapsed=%.1fs len=%d sha_match=%s calls=%s" % (
        time.time() - t0, len(data),
        hashlib.sha256(data).hexdigest() == hashlib.sha256(CONTENT).hexdigest(),
        CALLS,
    ))
    # 无固定总超时路径：timeout=0.1 但 on_progress != None → 仍应等到 2s 取数完成
    t1 = time.time()
    got = m._fetch_with_timeout("slow.bin", 0, 16, timeout=0.1,
                                on_progress=lambda d, t: None)
    print("nofixed_timeout=%.1fs len=%d match=%s" % (
        time.time() - t1, len(got), got == CONTENT[:16]))
finally:
    m.stop()
shutil.rmtree(ROOT, ignore_errors=True)
print("DONE")
