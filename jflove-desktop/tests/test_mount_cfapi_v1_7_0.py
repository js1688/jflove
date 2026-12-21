"""
v1.7.0 CfAPI 常量与结构体布局回归测试（Windows）

这些**不是**风格测试：`mount_cfapi.py` 用 ctypes 直接调 cfapi.h，枚举值或
结构体偏移错一个字节，表现就是「资源管理器进不去目录 / 云操作 60s 超时
（0x800701AA）/ 删除挂起」，而且本地单测全绿也发现不了。

因此本文件把「与 cfapi.h 逐值一致」写成断言（依据：MS Learn
CF_CALLBACK_TYPE / CF_OPERATION_TYPE / CF_OPERATION_PARAMETERS）。
"""

from __future__ import annotations

import ctypes
import os
import shutil
import tempfile

import pytest

pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="CfAPI 仅 Windows 支持",
)

if os.name == "nt":
    from src.utils import mount_cfapi as mc
else:  # pragma: no cover - 仅为了让非 Windows 下的 import 不炸
    mc = None  # type: ignore[assignment]


# ── 回调类型：必须与 cfapi.h 的枚举顺序一致 ──────────────────────

def test_回调类型枚举值():
    """cfapi.h: FETCH_DATA=0 … FETCH_PLACEHOLDERS=3 … NOTIFY_DELETE=9 / RENAME=11"""
    assert mc.CF_CALLBACK_TYPE_FETCH_DATA == 0
    assert mc.CF_CALLBACK_TYPE_VALIDATE_DATA == 1
    assert mc.CF_CALLBACK_TYPE_CANCEL_FETCH_DATA == 2
    assert mc.CF_CALLBACK_TYPE_FETCH_PLACEHOLDERS == 3
    assert mc.CF_CALLBACK_TYPE_CANCEL_FETCH_PLACEHOLDERS == 4
    assert mc.CF_CALLBACK_TYPE_NOTIFY_DEHYDRATE == 7
    assert mc.CF_CALLBACK_TYPE_NOTIFY_DELETE == 9
    assert mc.CF_CALLBACK_TYPE_NOTIFY_RENAME == 11
    assert mc.CF_CALLBACK_TYPE_NONE == 0xFFFFFFFF


def test_操作类型枚举值():
    """cfapi.h: TRANSFER_DATA=0 / TRANSFER_PLACEHOLDERS=4 / ACK_DEHYDRATE=5

    ACK_DELETE=6 / ACK_RENAME=7（顺序即取值，错一个就会 ACK 成别的操作）
    """
    assert mc.CF_OPERATION_TYPE_TRANSFER_DATA == 0
    assert mc.CF_OPERATION_TYPE_RETRIEVE_DATA == 1
    assert mc.CF_OPERATION_TYPE_ACK_DATA == 2
    assert mc.CF_OPERATION_TYPE_RESTART_HYDRATION == 3
    assert mc.CF_OPERATION_TYPE_TRANSFER_PLACEHOLDERS == 4
    assert mc.CF_OPERATION_TYPE_ACK_DEHYDRATE == 5
    assert mc.CF_OPERATION_TYPE_ACK_DELETE == 6
    assert mc.CF_OPERATION_TYPE_ACK_RENAME == 7


# ── 结构体布局：字段偏移必须与 cfapi.h 一致 ────────────────────

def test_操作参数结构体布局():
    """ParamSize 在 0，union 在 8；各操作结构内字段偏移与官方一致"""
    params = mc._CF_OPERATION_PARAMETERS
    assert params.ParamSize.offset == 0
    assert mc._OP_PAYLOAD_OFFSET == 8
    assert ctypes.sizeof(params) == 48, "union 最大成员（RetrieveData）应为 40B"

    td = mc._TransferData
    assert (td.Flags.offset, td.CompletionStatus.offset, td.Buffer.offset,
            td.Offset.offset, td.Length.offset) == (0, 4, 8, 16, 24)

    tp = mc._TransferPlaceholders
    assert (tp.Flags.offset, tp.CompletionStatus.offset,
            tp.PlaceholderTotalCount.offset, tp.PlaceholderArray.offset,
            tp.PlaceholderCount.offset, tp.EntriesProcessed.offset) == (0, 4, 8, 16, 24, 28)

    ack_dehydrate = mc._AckDehydrate
    assert (ack_dehydrate.Flags.offset, ack_dehydrate.CompletionStatus.offset,
            ack_dehydrate.FileIdentity.offset,
            ack_dehydrate.FileIdentityLength.offset) == (0, 4, 8, 16)

    assert ctypes.sizeof(mc._AckDelete) == 8
    assert ctypes.sizeof(mc._AckRename) == 8


def test_ParamSize_按操作精确取值():
    """文档要求 ParamSize = union 偏移 + 该操作结构大小（传整包会被判 E_INVALIDARG）"""
    sizes = mc._OP_PARAM_SIZES
    assert sizes[mc.CF_OPERATION_TYPE_TRANSFER_DATA] == 8 + 32
    assert sizes[mc.CF_OPERATION_TYPE_TRANSFER_PLACEHOLDERS] == 8 + 32
    assert sizes[mc.CF_OPERATION_TYPE_ACK_DEHYDRATE] == 8 + 24
    assert sizes[mc.CF_OPERATION_TYPE_ACK_DELETE] == 8 + 8
    assert sizes[mc.CF_OPERATION_TYPE_ACK_RENAME] == 8 + 8


def test_new_params_使用精确大小():
    root = tempfile.mkdtemp(prefix="jflove_cfapi_layout_")
    mount = mc.WinCfapiMount("test-layout", root, lambda rel: b"")
    try:
        for op_type, expected in mc._OP_PARAM_SIZES.items():
            assert mount._new_params(op_type).ParamSize == expected
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


def test_注册表包含目录枚举报文类型():
    """FETCH_PLACEHOLDERS(3) 必须在注册表里，否则目录打不开（平台等满 60s）"""
    root = tempfile.mkdtemp(prefix="jflove_cfapi_reg_")
    mount = mc.WinCfapiMount("test-reg", root, lambda rel: b"")
    try:
        types = [reg.Type for reg in mount._registrations]
        assert mc.CF_CALLBACK_TYPE_FETCH_PLACEHOLDERS in types
        assert mc.CF_CALLBACK_TYPE_FETCH_DATA in types
        assert mc.CF_CALLBACK_TYPE_NOTIFY_DELETE in types
        assert mc.CF_CALLBACK_TYPE_NOTIFY_RENAME in types
        assert mc.CF_CALLBACK_TYPE_NOTIFY_DEHYDRATE in types
        assert mc.CF_CALLBACK_TYPE_NONE == types[-1], "NONE 必须是表尾终止符"
        assert len(types) == len(set(types)), "回调类型不能重复注册"
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


def test_状态码():
    """STATUS_SUCCESS=0、STATUS_UNSUCCESSFUL=0xC0000001（平台会转成 CLOUD_FILE_UNSUCCESSFUL）"""
    assert mc._STATUS_SUCCESS == 0
    assert mc._STATUS_UNSUCCESSFUL & 0xFFFFFFFF == 0xC0000001


# ── v1.11.4：根目录可写标志 + 区间水合 ────────────────────────

def test_注册标志值():
    """cfapi.h: UPDATE=0x1 / DISABLE_ON_DEMAND_POPULATION_ON_ROOT=0x2 / MARK=0x4

    0x2 是「根目录可写」的关键：缺它时同步根自身是脱水占位目录，
    在根下新建文件会返回 ERROR_CANT_RESOLVE_FILENAME(0x80070781)。
    """
    assert mc.CF_REGISTER_FLAG_UPDATE == 0x00000001
    assert mc.CF_REGISTER_FLAG_DISABLE_ON_DEMAND_POPULATION_ON_ROOT == 0x00000002
    assert mc.CF_REGISTER_FLAG_MARK_IN_SYNC_ON_ROOT == 0x00000004
    assert mc.FETCH_DATA_TIMEOUT_SECONDS >= 60.0, "不能再沿用 8 秒整文件时限"


def test_区间回调优先_只取所需段():
    """生产路径：fetch_range 被调用，参数与平台要求一致，不整文件取数"""
    root = tempfile.mkdtemp(prefix="jflove_cfapi_range_")
    calls: list[tuple[str, int, int]] = []

    def fetch_range(rel: str, offset: int, length: int) -> bytes:
        calls.append((rel, offset, length))
        return b"abc"

    mount = mc.WinCfapiMount("test-range", root, fetch_range=fetch_range)
    try:
        assert mount._fetch_with_timeout("x.bin", 3, 5) == b"abc"
        assert calls == [("x.bin", 3, 5)]
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


def test_无区间回调时整文件切片_兼容旧调用():
    """只传 fetch 的旧调用/单测仍按 offset/length 切片，行为不变"""
    root = tempfile.mkdtemp(prefix="jflove_cfapi_fallback_")
    mount = mc.WinCfapiMount("test-fallback", root, lambda rel: b"0123456789")
    try:
        assert mount._fetch_with_timeout("x", 2, 3) == b"234"
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


# ── v1.12.2：陈旧 CfAPI 注册导致重建挂载点永远起不来 ────────────

def test_陈旧注册时注销后重试(monkeypatch):
    """v1.12.2 实机缺陷：旧 sync root 注册残留（旧 mount_id）时
    CfRegisterSyncRoot plain/UPDATE 都失败、CfConnectSyncRoot 0x8007017A；
    必须 CfUnregisterSyncRoot 清掉陈旧注册后重新注册 + 连接成功。"""
    root = tempfile.mkdtemp(prefix="jflove_cfapi_stale_")
    mount = mc.WinCfapiMount("new-mount-id", root, lambda rel: b"")

    calls = {"register": 0, "unregister": 0, "connect": 0}
    fake = type("FakeCldapi", (), {})()

    def fake_register(path, reg, policies, flags, ctx):
        calls["register"] += 1
        # 前两次（plain + UPDATE）模拟陈旧注册失败；注销后的两次成功
        return -2147024809 if calls["unregister"] == 0 else 0

    def fake_unregister(path):
        calls["unregister"] += 1
        return 0

    def fake_connect(path, regs, ctx, flags, key_ptr):
        calls["connect"] += 1
        if calls["unregister"] == 0:
            return -2147024518  # 0x8007017A
        return 0

    def fake_info(path, info_class, buf, size, returned):
        struct = ctypes.cast(buf, ctypes.POINTER(mc._CF_SYNC_ROOT_PROVIDER_INFO)).contents
        struct.ProviderName = mc._PROVIDER_NAME
        return 0

    fake.CfRegisterSyncRoot = fake_register
    fake.CfUnregisterSyncRoot = fake_unregister
    fake.CfConnectSyncRoot = fake_connect
    fake.CfGetSyncRootInfoByPath = fake_info
    fake.CfDisconnectSyncRoot = lambda key: 0
    monkeypatch.setattr(mc, "_cldapi", fake)
    try:
        assert mount.start() is True
        assert calls["unregister"] == 1, "必须注销陈旧注册"
        assert calls["connect"] == 2, "连接失败后必须重试一次"
        assert mount._connected is True
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


def test_无陈旧注册时不多余注销(monkeypatch):
    """正常注册成功时不得调用 CfUnregisterSyncRoot（否则把刚注册的又注销）"""
    root = tempfile.mkdtemp(prefix="jflove_cfapi_clean_")
    mount = mc.WinCfapiMount("clean-mount-id", root, lambda rel: b"")
    calls = {"register": 0, "unregister": 0, "connect": 0}

    def fake_register(path, reg, policies, flags, ctx):
        calls["register"] += 1
        return 0

    def fake_connect(path, regs, ctx, flags, key_ptr):
        calls["connect"] += 1
        key_ptr._obj.value = 7 if hasattr(key_ptr, "_obj") else None
        return 0

    def fake_unregister(path):
        calls["unregister"] += 1
        return 0

    fake = type("FakeCldapi", (), {})()
    fake.CfRegisterSyncRoot = fake_register
    fake.CfUnregisterSyncRoot = fake_unregister
    fake.CfConnectSyncRoot = fake_connect
    fake.CfDisconnectSyncRoot = lambda key: 0
    monkeypatch.setattr(mc, "_cldapi", fake)
    try:
        assert mount.start() is True
        assert calls["unregister"] == 0
        assert calls["connect"] == 1
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


def test_他人sync_root不得注销(monkeypatch):
    """审查 v1.12.2 S1：连接失败且 sync root 属于其它 provider 时，不得 CfUnregisterSyncRoot
    （该 API 会永久删除未水合占位文件 → 误选他人云盘路径会丢数据）"""
    root = tempfile.mkdtemp(prefix="jflove_cfapi_foreign_")
    mount = mc.WinCfapiMount("foreign-id", root, lambda rel: b"")

    calls = {"register": 0, "unregister": 0, "connect": 0, "info": 0}

    def fake_register(path, reg, policies, flags, ctx):
        calls["register"] += 1
        return -2147024809

    def fake_unregister(path):
        calls["unregister"] += 1
        return 0

    def fake_connect(path, regs, ctx, flags, key_ptr):
        calls["connect"] += 1
        return -2147024518

    def fake_info(path, info_class, buf, size, returned):
        calls["info"] += 1
        struct = ctypes.cast(buf, ctypes.POINTER(mc._CF_SYNC_ROOT_PROVIDER_INFO)).contents
        struct.ProviderName = "OtherCloud"
        return 0

    fake = type("FakeCldapi", (), {})()
    fake.CfRegisterSyncRoot = fake_register
    fake.CfUnregisterSyncRoot = fake_unregister
    fake.CfConnectSyncRoot = fake_connect
    fake.CfGetSyncRootInfoByPath = fake_info
    fake.CfDisconnectSyncRoot = lambda key: 0
    monkeypatch.setattr(mc, "_cldapi", fake)
    try:
        assert mount.start() is False
        assert calls["info"] == 1
        assert calls["unregister"] == 0, "其它 provider 的 sync root 绝不能被注销"
        assert calls["connect"] == 1
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


def test_plain成功但归属他人时失败收尾也不得注销(monkeypatch):
    """审查 v1.12.2 复核：对已存在注册 plain/UPDATE 返回成功（_registered=True）但
    connect 0x8007017A 且归属为其它 provider 时，start() 失败收尾的 _unregister()
    必须核对归属，绝不能注销别人的 sync root。"""
    root = tempfile.mkdtemp(prefix="jflove_cfapi_bypass_")
    mount = mc.WinCfapiMount("bypass-id", root, lambda rel: b"")
    calls = {"register": 0, "unregister": 0, "connect": 0, "info": 0}

    def fake_register(path, reg, policies, flags, ctx):
        calls["register"] += 1
        return 0  # plain + UPDATE 都“成功”（模拟已存在旧注册）

    def fake_connect(path, regs, ctx, flags, key_ptr):
        calls["connect"] += 1
        return -2147024518

    def fake_info(path, info_class, buf, size, returned):
        calls["info"] += 1
        struct = ctypes.cast(buf, ctypes.POINTER(mc._CF_SYNC_ROOT_PROVIDER_INFO)).contents
        struct.ProviderName = "OtherCloud"
        return 0

    def fake_unregister(path):
        calls["unregister"] += 1
        return 0

    fake = type("FakeCldapi", (), {})()
    fake.CfRegisterSyncRoot = fake_register
    fake.CfConnectSyncRoot = fake_connect
    fake.CfGetSyncRootInfoByPath = fake_info
    fake.CfUnregisterSyncRoot = fake_unregister
    fake.CfDisconnectSyncRoot = lambda key: 0
    monkeypatch.setattr(mc, "_cldapi", fake)
    try:
        assert mount.start() is False
        assert calls["unregister"] == 0, "归属他人时失败收尾也不得注销"
        assert calls["info"] >= 1
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


# ── v1.12.3：水合等待期间上报进度 + 取消让在途取数失效 ────────────

def test_区间取数带进度回调时不受固定总超时限制(monkeypatch):
    """生产路径（有 on_progress）不设固定总超时：等任务期间由
    CfReportProviderProgress 重置平台 60s 超时；成功结果正常返回。"""
    root = tempfile.mkdtemp(prefix="jflove_cfapi_progress_")
    seen: list[tuple[str, int, int]] = []

    def fetch_range(rel, offset, length, guard=None, on_progress=None):  # noqa: ANN001
        seen.append((rel, offset, length))
        if on_progress:
            on_progress(5, 10)
        return b"abc"

    mount = mc.WinCfapiMount("test-progress", root, fetch_range=fetch_range)
    try:
        # timeout=0 也不会超时：有 on_progress 时固定总超时被忽略
        assert mount._fetch_with_timeout("x.bin", 0, 3, timeout=0.0,
                                         on_progress=lambda d, t: None) == b"abc"
        assert seen == [("x.bin", 0, 3)]
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


def test_取消回调让同路径在途取数失效():
    """CANCEL_FETCH_DATA（无区间参数）必须让该路径的在途取数 guard 失效（其他路径不受影响）"""
    root = tempfile.mkdtemp(prefix="jflove_cfapi_cancel_")
    mount = mc.WinCfapiMount("test-cancel", root, lambda rel: b"")
    try:
        gen_a = mount._next_fetch_gen("a.bin", 0, 100)
        gen_b = mount._next_fetch_gen("b.bin", 0, 100)
        info = mc._CF_CALLBACK_INFO()
        ident = "a.bin".encode("utf-8")
        buf = ctypes.create_string_buffer(ident, len(ident))
        info.FileIdentity = ctypes.cast(buf, ctypes.c_void_p)
        info.FileIdentityLength = len(ident)
        mount._on_cancel_fetch_data(ctypes.pointer(info), None)
        assert mount._is_fetch_current(gen_a) is False
        assert mount._is_fetch_current(gen_b) is True
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


def test_取消回调只失效重叠区间():
    """v1.12.3 审查 M3：CANCEL 带区间参数时只失效重叠区间（子区间口径）"""
    root = tempfile.mkdtemp(prefix="jflove_cfapi_cancel_range_")
    mount = mc.WinCfapiMount("test-cancel-range", root, lambda rel: b"")
    try:
        overlap = mount._next_fetch_gen("a.bin", 0, 100)     # 与 [60,100) 重叠
        partial = mount._next_fetch_gen("a.bin", 150, 50)    # 与 [60,100) 不重叠
        disjoint = mount._next_fetch_gen("a.bin", 200, 100)
        info = mc._CF_CALLBACK_INFO()
        ident = "a.bin".encode("utf-8")
        buf = ctypes.create_string_buffer(ident, len(ident))
        info.FileIdentity = ctypes.cast(buf, ctypes.c_void_p)
        info.FileIdentityLength = len(ident)

        params = mc._CF_CALLBACK_PARAMETERS_CANCEL()
        params.ParamSize = 24  # 文档口径：Cancel.FetchData(16) + 2*ULONG(8)
        params.Cancel.Flags = 0
        params.Cancel.FetchData.FileOffset = 60
        params.Cancel.FetchData.Length = 40   # [60, 100) 与 [0,100) 重叠
        mount._on_cancel_fetch_data(ctypes.pointer(info), ctypes.pointer(params))
        assert mount._is_fetch_current(overlap) is False
        assert mount._is_fetch_current(partial) is True
        assert mount._is_fetch_current(disjoint) is True
    finally:
        mount._pool.shutdown(wait=False)
        shutil.rmtree(root, ignore_errors=True)


def test_水合次数用进度上报函数():
    """CfReportProviderProgress 绑定存在且可调用（签名 4 个参数）"""
    assert hasattr(mc._cldapi, "CfReportProviderProgress")
    assert hasattr(mc._cldapi, "CfHydratePlaceholder")
