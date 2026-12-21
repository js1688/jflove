"""
Windows CfAPI 挂载驱动（v1.7.0）

> 平台门面在 `src/utils/mount_vfs.py`；本模块只在 Windows 上可 import
> （模块级 `ctypes.WinDLL` 在其它平台不存在），调用方请走门面的 `create_mount`。

把「本地缓存目录」注册成 Windows 云同步根（Cloud Files sync root）：
  - 远端文件以**占位**形式出现在资源管理器，带云状态（仅在线 / 已缓存）；
  - 用户打开占位时触发 `FETCH_DATA` 回调，驱动按需下载并写回内容。

实现路线（已由 `jflove-desktop/poc/cfapi/cfapi_probe.py` 三步判据验证，退出码 0）：
  1. `CfRegisterSyncRoot` 注册；
  2. `CfConnectSyncRoot` 连接并登记 `FETCH_DATA` 回调；
  3. 创建占位：先建真实文件（truncate 到目标大小）→ `CfConvertToPlaceholder`
     （`MARK_IN_SYNC | DEHYDRATE`）→ 文件变脱水占位；
  4. 读取占位 → 回调 → `CfExecute(TRANSFER_DATA)` 写回。

限制（如实登记）：
  - 回调里整文件读入内存再切片；超大文件（几百 MB 以上）会占用大量内存，
    后续应改为分块流式（按 `RequiredFileOffset/Length` 拉取范围）。
  - 回调在系统线程执行，内部用同步 HTTP（阻塞该线程，不影响 GUI）。
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as _FutureTimeoutError
from ctypes import wintypes
from typing import Callable

from src.utils.logger import get_logger

logger = get_logger(__name__)

_cldapi = ctypes.WinDLL("cldapi", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# 以下常量必须与 cfapi.h 的枚举**逐值一致**，否则回调会注册到别的类型上、
# CfExecute 会按错的操作类型解析载荷 —— 表现就是平台等满 60s 后报
# 0x800701AA「云操作未在超时时间结束之前完成」，且该目录之后不再回调。
# 依据：MS Learn CF_CALLBACK_TYPE / CF_OPERATION_TYPE（枚举顺序即取值）。
CF_CALLBACK_TYPE_FETCH_DATA = 0
CF_CALLBACK_TYPE_VALIDATE_DATA = 1
CF_CALLBACK_TYPE_CANCEL_FETCH_DATA = 2
CF_CALLBACK_TYPE_FETCH_PLACEHOLDERS = 3
CF_CALLBACK_TYPE_CANCEL_FETCH_PLACEHOLDERS = 4
CF_CALLBACK_TYPE_NOTIFY_FILE_OPEN_COMPLETION = 5
CF_CALLBACK_TYPE_NOTIFY_FILE_CLOSE_COMPLETION = 6
CF_CALLBACK_TYPE_NOTIFY_DEHYDRATE = 7
CF_CALLBACK_TYPE_NOTIFY_DEHYDRATE_COMPLETION = 8
CF_CALLBACK_TYPE_NOTIFY_DELETE = 9
CF_CALLBACK_TYPE_NOTIFY_DELETE_COMPLETION = 10
CF_CALLBACK_TYPE_NOTIFY_RENAME = 11
CF_CALLBACK_TYPE_NOTIFY_RENAME_COMPLETION = 12
CF_CALLBACK_TYPE_NONE = 0xFFFFFFFF

CF_OPERATION_TYPE_TRANSFER_DATA = 0
CF_OPERATION_TYPE_RETRIEVE_DATA = 1
CF_OPERATION_TYPE_ACK_DATA = 2
CF_OPERATION_TYPE_RESTART_HYDRATION = 3
CF_OPERATION_TYPE_TRANSFER_PLACEHOLDERS = 4
CF_OPERATION_TYPE_ACK_DEHYDRATE = 5
CF_OPERATION_TYPE_ACK_DELETE = 6
CF_OPERATION_TYPE_ACK_RENAME = 7
CF_CONNECT_FLAG_NONE = 0
CF_CREATE_FLAG_NONE = 0
CF_CONVERT_FLAG_MARK_IN_SYNC = 1
CF_CONVERT_FLAG_DEHYDRATE = 2

#: 注册标志（cfapi.h）。**0x2 是根目录可写的关键**：不加它时同步根自身会参与
#: 「按需填充」，被平台标记成脱水占位目录（FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS），
#: 在该根下直接新建文件/目录会被拒绝为 ERROR_CANT_RESOLVE_FILENAME(0x80070781)；
#: 子目录是普通目录所以能写 —— 表现为「根目录放不进文件、跟堡垒一样」。
#: 0x1 用于更新**已存在**的旧注册：plain register 对已注册根会返回成功但**不改 flags**。
CF_REGISTER_FLAG_UPDATE = 0x00000001
CF_REGISTER_FLAG_DISABLE_ON_DEMAND_POPULATION_ON_ROOT = 0x00000002
CF_REGISTER_FLAG_MARK_IN_SYNC_ON_ROOT = 0x00000004

#: 单次水合回调的等待上限（秒）。
#: 真机实测（v1.11.4 复现）：顺序读时平台可能一次要求**整个文件**
#: （如 16MB 的 `RequiredLength` 就是 16MB），因此不能沿用旧的 8 秒；
#: 平台自身约 120 秒超时，这里取同一量级，让慢链路（如 300KB/s 下的 15MB≈50s）
#: 有机会传完，又不至于让系统线程无限等待。
FETCH_DATA_TIMEOUT_SECONDS = 120.0
_GENERIC_READ_WRITE = 0x80000000 | 0x40000000
#: 脱水占位的文件属性标记（Windows 10+）：置位表示「内容不在本地，读取时需回调水合」
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
_INVALID_HANDLE = ctypes.c_void_p(-1).value

#: NTSTATUS：成功 / 通用失败。平台会把非 STATUS_CLOUD_FILE_* 的失败码统一转成
#: STATUS_CLOUD_FILE_UNSUCCESSFUL，所以这里不必猜具体的 * 码，回 0xC0000001 即可。
_STATUS_SUCCESS = 0
_STATUS_UNSUCCESSFUL = -1073741823  # 0xC0000001 = STATUS_UNSUCCESSFUL


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class _CF_CALLBACK_INFO(ctypes.Structure):
    _fields_ = [
        ("StructSize", wintypes.DWORD),
        ("ConnectionKey", ctypes.c_longlong),
        ("CallbackContext", ctypes.c_void_p),
        ("VolumeGuidName", wintypes.LPCWSTR),
        ("VolumeDosName", wintypes.LPCWSTR),
        ("VolumeSerialNumber", wintypes.DWORD),
        ("SyncRootFileId", ctypes.c_longlong),
        ("SyncRootIdentity", ctypes.c_void_p),
        ("SyncRootIdentityLength", wintypes.DWORD),
        ("FileId", ctypes.c_longlong),
        ("FileSize", ctypes.c_longlong),
        ("FileIdentity", ctypes.c_void_p),
        ("FileIdentityLength", wintypes.DWORD),
        ("NormalizedPath", wintypes.LPCWSTR),
        ("TransferKey", ctypes.c_longlong),
        ("PriorityHint", ctypes.c_ubyte),
        ("CorrelationVector", ctypes.c_void_p),
        ("ProcessInfo", ctypes.c_void_p),
        ("RequestKey", ctypes.c_longlong),
    ]


class _FetchDataParams(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("RequiredFileOffset", ctypes.c_longlong),
        ("RequiredLength", ctypes.c_longlong),
        ("OptionalFileOffset", ctypes.c_longlong),
        ("OptionalLength", ctypes.c_longlong),
        ("LastDehydrationTime", ctypes.c_longlong),
        ("LastDehydrationReason", wintypes.DWORD),
    ]


class _CancelFetchDataParams(ctypes.Structure):
    """CANCEL_FETCH_DATA 的区间（可能是 FETCH_DATA 请求的子集）"""
    _fields_ = [
        ("FileOffset", ctypes.c_longlong),
        ("Length", ctypes.c_longlong),
    ]


class _CancelParams(ctypes.Structure):
    """CF_CALLBACK_PARAMETERS.Cancel（Flags + Cancel.FetchData 子区间）"""
    _fields_ = [
        ("Flags", wintypes.ULONG),
        ("FetchData", _CancelFetchDataParams),
    ]


class _CF_CALLBACK_PARAMETERS_CANCEL(ctypes.Structure):
    """CANCEL_FETCH_DATA 回调参数布局（与 CF_CALLBACK_PARAMETERS 等大）"""
    _fields_ = [
        ("ParamSize", wintypes.ULONG),
        ("Cancel", _CancelParams),
    ]


class _CF_CALLBACK_PARAMETERS(ctypes.Structure):
    _fields_ = [
        ("ParamSize", wintypes.ULONG),
        ("FetchData", _FetchDataParams),
    ]


class _CF_OPERATION_INFO(ctypes.Structure):
    _fields_ = [
        ("StructSize", wintypes.ULONG),
        ("Type", wintypes.ULONG),
        ("ConnectionKey", ctypes.c_longlong),
        ("TransferKey", ctypes.c_longlong),
        ("CorrelationVector", ctypes.c_void_p),
        ("SyncStatus", ctypes.c_void_p),
        ("RequestKey", ctypes.c_longlong),
    ]


class _TransferData(ctypes.Structure):
    """CF_OPERATION_PARAMETERS.TransferData（官方字段顺序：Flags/CompletionStatus/Buffer/Offset/Length）"""
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("CompletionStatus", wintypes.LONG),
        ("Buffer", ctypes.c_void_p),
        ("Offset", ctypes.c_longlong),
        ("Length", ctypes.c_longlong),
    ]


class _RetrieveData(ctypes.Structure):
    """RETRIEVE_DATA（本实现不发，保留是为了让 union 尺寸与 cfapi.h 一致）"""
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Buffer", ctypes.c_void_p),
        ("Offset", ctypes.c_longlong),
        ("Length", ctypes.c_longlong),
        ("ReturnedLength", ctypes.c_longlong),
    ]


class _AckData(ctypes.Structure):
    """ACK_DATA（本实现不发，尺寸对齐用）"""
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("CompletionStatus", wintypes.LONG),
        ("Offset", ctypes.c_longlong),
        ("Length", ctypes.c_longlong),
    ]


class _RestartHydration(ctypes.Structure):
    """RESTART_HYDRATION（本实现不发，尺寸对齐用）"""
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("FsMetadata", ctypes.c_void_p),
        ("FileIdentity", ctypes.c_void_p),
        ("FileIdentityLength", wintypes.DWORD),
    ]


class _AckDehydrate(ctypes.Structure):
    """ACK_DEHYDRATE：必须带回 FileIdentity，否则「释放空间」无法完成"""
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("CompletionStatus", wintypes.LONG),
        ("FileIdentity", ctypes.c_void_p),
        ("FileIdentityLength", wintypes.DWORD),
    ]


class _AckRename(ctypes.Structure):
    """ACK_RENAME"""
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("CompletionStatus", wintypes.LONG),
    ]


class _AckDelete(ctypes.Structure):
    """ACK_DELETE"""
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("CompletionStatus", wintypes.LONG),
    ]


class _TransferPlaceholders(ctypes.Structure):
    """TRANSFER_PLACEHOLDERS：用于回答「目录内容是否齐全」"""
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("CompletionStatus", wintypes.LONG),
        ("PlaceholderTotalCount", ctypes.c_longlong),
        ("PlaceholderArray", ctypes.c_void_p),
        ("PlaceholderCount", wintypes.DWORD),
        ("EntriesProcessed", wintypes.DWORD),
    ]


class _OpPayload(ctypes.Union):
    _fields_ = [
        ("TransferData", _TransferData),
        ("RetrieveData", _RetrieveData),
        ("AckData", _AckData),
        ("RestartHydration", _RestartHydration),
        ("TransferPlaceholders", _TransferPlaceholders),
        ("AckDehydrate", _AckDehydrate),
        ("AckRename", _AckRename),
        ("AckDelete", _AckDelete),
    ]


class _CF_OPERATION_PARAMETERS(ctypes.Structure):
    """cfapi.h: `ULONG ParamSize; union {...}`；ParamSize 必须是「Payload 偏移 + 该操作结构大小」"""
    _fields_ = [
        ("ParamSize", wintypes.ULONG),
        ("_align", wintypes.ULONG),
        ("Payload", _OpPayload),
    ]


#: union 在 CF_OPERATION_PARAMETERS 内的偏移（x64 下为 8）
_OP_PAYLOAD_OFFSET = _CF_OPERATION_PARAMETERS.Payload.offset

#: 每种操作要求的 ParamSize（文档要求"精确大小"，传整包大小会被判 E_INVALIDARG）
_OP_PARAM_SIZES = {
    CF_OPERATION_TYPE_TRANSFER_DATA:
        _OP_PAYLOAD_OFFSET + ctypes.sizeof(_TransferData),
    CF_OPERATION_TYPE_TRANSFER_PLACEHOLDERS:
        _OP_PAYLOAD_OFFSET + ctypes.sizeof(_TransferPlaceholders),
    CF_OPERATION_TYPE_ACK_DEHYDRATE:
        _OP_PAYLOAD_OFFSET + ctypes.sizeof(_AckDehydrate),
    CF_OPERATION_TYPE_ACK_DELETE:
        _OP_PAYLOAD_OFFSET + ctypes.sizeof(_AckDelete),
    CF_OPERATION_TYPE_ACK_RENAME:
        _OP_PAYLOAD_OFFSET + ctypes.sizeof(_AckRename),
}


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _CF_SYNC_REGISTRATION(ctypes.Structure):
    _fields_ = [
        ("StructSize", wintypes.DWORD),
        ("ProviderName", wintypes.LPCWSTR),
        ("ProviderVersion", wintypes.LPCWSTR),
        ("SyncRootIdentity", ctypes.c_void_p),
        ("SyncRootIdentityLength", wintypes.DWORD),
        ("FileIdentity", ctypes.c_void_p),
        ("FileIdentityLength", wintypes.DWORD),
        ("ProviderId", _GUID),
    ]


class _CF_HYDRATION_POLICY(ctypes.Structure):
    _fields_ = [("Primary", ctypes.c_uint32), ("Modifier", ctypes.c_uint32)]


class _CF_POPULATION_POLICY(ctypes.Structure):
    _fields_ = [("Primary", ctypes.c_uint32), ("Modifier", ctypes.c_uint32)]


class _CF_SYNC_POLICIES(ctypes.Structure):
    _fields_ = [
        ("StructSize", wintypes.DWORD),
        ("Hydration", _CF_HYDRATION_POLICY),
        ("Population", _CF_POPULATION_POLICY),
        ("InSync", ctypes.c_uint32),
        ("HardLink", ctypes.c_uint32),
        ("PlaceholderManagement", ctypes.c_uint32),
    ]


_CF_CALLBACK = ctypes.WINFUNCTYPE(
    None, ctypes.POINTER(_CF_CALLBACK_INFO), ctypes.POINTER(_CF_CALLBACK_PARAMETERS),
)


class _CF_CALLBACK_REGISTRATION(ctypes.Structure):
    _fields_ = [("Type", wintypes.DWORD), ("Callback", _CF_CALLBACK)]


_PROVIDER_ID = _GUID(
    0x4A464C56, 0x3137, 0x0001,
    (ctypes.c_ubyte * 8)(0x9A, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77),
)
#: 本应用注册 sync root 时使用的 provider 名（cfapi.h CF_SYNC_REGISTRATION.ProviderName）。
#: 注销陈旧注册前必须核对它 —— CfUnregisterSyncRoot 会**永久删除未水合占位文件**，
#: 不能因为「连接失败」就把别人的 sync root 注销掉（v1.12.2 审查 S1）。
_PROVIDER_NAME = "JFLove"
#: cfapi.h CF_SYNC_ROOT_INFO_CLASS 的 CF_SYNC_ROOT_INFO_PROVIDER 取值（2）
CF_SYNC_ROOT_INFO_PROVIDER = 2


class _CF_SYNC_ROOT_PROVIDER_INFO(ctypes.Structure):
    """cfapi.h: {ProviderStatus, ProviderName[256], ProviderVersion[256]}"""
    _fields_ = [
        ("ProviderStatus", ctypes.c_uint32),
        ("ProviderName", ctypes.c_wchar * 256),
        ("ProviderVersion", ctypes.c_wchar * 256),
    ]


_cldapi.CfGetSyncRootInfoByPath.argtypes = [
    wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p,
    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
]
_cldapi.CfGetSyncRootInfoByPath.restype = ctypes.c_long

_cldapi.CfRegisterSyncRoot.argtypes = [
    wintypes.LPCWSTR, ctypes.POINTER(_CF_SYNC_REGISTRATION),
    ctypes.POINTER(_CF_SYNC_POLICIES), wintypes.DWORD, ctypes.c_void_p,
]
_cldapi.CfRegisterSyncRoot.restype = ctypes.c_long
_cldapi.CfUnregisterSyncRoot.argtypes = [wintypes.LPCWSTR]
_cldapi.CfUnregisterSyncRoot.restype = ctypes.c_long
_cldapi.CfConnectSyncRoot.argtypes = [
    wintypes.LPCWSTR, ctypes.POINTER(_CF_CALLBACK_REGISTRATION),
    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_longlong),
]
_cldapi.CfConnectSyncRoot.restype = ctypes.c_long
_cldapi.CfDisconnectSyncRoot.argtypes = [ctypes.c_longlong]
_cldapi.CfDisconnectSyncRoot.restype = ctypes.c_long
_cldapi.CfConvertToPlaceholder.argtypes = [
    wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
    ctypes.POINTER(ctypes.c_longlong), ctypes.c_void_p,
]
_cldapi.CfConvertToPlaceholder.restype = ctypes.c_long
_cldapi.CfExecute.argtypes = [
    ctypes.POINTER(_CF_OPERATION_INFO), ctypes.POINTER(_CF_OPERATION_PARAMETERS),
]
_cldapi.CfExecute.restype = ctypes.c_long
_cldapi.CfReportProviderProgress.argtypes = [
    ctypes.c_longlong, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_longlong,
]
_cldapi.CfReportProviderProgress.restype = ctypes.c_long
_cldapi.CfHydratePlaceholder.argtypes = [
    wintypes.HANDLE, ctypes.c_longlong, ctypes.c_longlong,
    wintypes.DWORD, ctypes.c_void_p,
]
_cldapi.CfHydratePlaceholder.restype = ctypes.c_long
_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


def is_available() -> bool:
    """当前平台是否支持 CfAPI（仅 Windows）"""
    return os.name == "nt"


class WinCfapiMount:
    """
    单个挂载点的 CfAPI 会话。

    :param sync_root: 本地缓存目录（必须已存在）
    :param fetch: `fetch(rel_path) -> bytes`，取**整个文件**（兼容旧调用与单测）
    :param fetch_range: `fetch_range(rel_path, offset, length) -> bytes`，
                        按平台要求的区间取数。**生产必须传它**：整文件取数在慢链路
                        下会超过回调时限，导致大文件永远打不开
    """

    def __init__(
        self,
        mount_id: str,
        sync_root: str,
        fetch: Callable[[str], bytes] | None = None,
        on_local_change: Callable[[str], None] | None = None,
        fetch_range: Callable[[str, int, int], bytes] | None = None,
    ):
        # on_local_change 在 CfAPI 下不使用（没有写入回调），保留参数以统一工厂契约
        self.mount_id = mount_id
        self.sync_root = os.path.abspath(sync_root)
        self._fetch = fetch
        self._fetch_range = fetch_range
        #: 下载任务写到挂载根目录之外的暂存缓存（见 mount_sync_service._cache_path），
        #: 由 FETCH_DATA 回调从缓存读区间写回占位，避免破坏 CfAPI 占位元数据。
        self.external_cache = True
        self._connection_key = 0
        self._registered = False
        self._connected = False
        self._closed = False
        # 回调在系统线程执行：下载走线程池 + 超时，避免资源管理器被慢请求卡死。
        # v1.12.0 审查 M12：池从 4 提到 16，避免 4 个慢区间占满后后续回调只能排队。
        self._pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="jflove-vfs")
        self._lifecycle_lock = threading.Lock()
        #: v1.12.0：fetch 请求号 → 是否已失效（超时/取消后迟到的结果作废）。
        #: 注意：不能靠"新请求让旧请求失效" —— 多个 FETCH_DATA 回调会并发读不同区间。
        self._fetch_gen = 0
        self._fetch_invalidated: set[int] = set()
        #: 取数代际 → 相对路径（CANCEL_FETCH_DATA 按路径让在途取数失效）
        self._fetch_rel: dict[int, tuple[str, int, int]] = {}
        self._fetch_gen_lock = threading.Lock()
        # 必须持有回调引用，否则会被 GC 回收（系统线程回调崩溃）
        self._cb_fetch = _CF_CALLBACK(self._on_fetch_data)
        self._cb_placeholders = _CF_CALLBACK(self._on_fetch_placeholders)
        self._cb_cancel_placeholders = _CF_CALLBACK(self._on_cancel_placeholders)
        self._cb_delete = _CF_CALLBACK(self._on_delete)
        self._cb_rename = _CF_CALLBACK(self._on_rename)
        self._cb_dehydrate = _CF_CALLBACK(self._on_dehydrate)
        self._cb_cancel_fetch = _CF_CALLBACK(self._on_cancel_fetch_data)
        self._registrations = (_CF_CALLBACK_REGISTRATION * 8)(
            _CF_CALLBACK_REGISTRATION(CF_CALLBACK_TYPE_FETCH_DATA, self._cb_fetch),
            _CF_CALLBACK_REGISTRATION(
                CF_CALLBACK_TYPE_CANCEL_FETCH_DATA, self._cb_cancel_fetch,
            ),
            _CF_CALLBACK_REGISTRATION(
                CF_CALLBACK_TYPE_FETCH_PLACEHOLDERS, self._cb_placeholders,
            ),
            _CF_CALLBACK_REGISTRATION(
                CF_CALLBACK_TYPE_CANCEL_FETCH_PLACEHOLDERS,
                self._cb_cancel_placeholders,
            ),
            _CF_CALLBACK_REGISTRATION(CF_CALLBACK_TYPE_NOTIFY_DELETE, self._cb_delete),
            _CF_CALLBACK_REGISTRATION(CF_CALLBACK_TYPE_NOTIFY_RENAME, self._cb_rename),
            _CF_CALLBACK_REGISTRATION(CF_CALLBACK_TYPE_NOTIFY_DEHYDRATE, self._cb_dehydrate),
            _CF_CALLBACK_REGISTRATION(CF_CALLBACK_TYPE_NONE, _CF_CALLBACK()),
        )

    # ── 生命周期 ──────────────────────────────────

    def _sync_root_owner(self) -> str | None:
        """
        查该路径当前 sync root 的 provider 名（cfapi.h CfGetSyncRootInfoByPath）。

        :returns: provider 名；查询失败返回 None（调用方不得据此注销）
        """
        info = _CF_SYNC_ROOT_PROVIDER_INFO()
        returned = wintypes.DWORD(0)
        hr = _cldapi.CfGetSyncRootInfoByPath(
            self.sync_root, CF_SYNC_ROOT_INFO_PROVIDER, ctypes.byref(info),
            ctypes.sizeof(info), ctypes.byref(returned),
        )
        if hr < 0:
            logger.warning("CfGetSyncRootInfoByPath 失败 mount=%s hr=0x%08X",
                           self.mount_id, hr & 0xFFFFFFFF)
            return None
        return str(info.ProviderName)

    def _register(self, reg, policies, register_flags: int) -> bool:
        """
        调 CfRegisterSyncRoot：plain + UPDATE 两遍（v1.11.4 行为保留）。

        :returns: 任一路成功返回 True
        """
        hr = _cldapi.CfRegisterSyncRoot(
            self.sync_root, ctypes.byref(reg), ctypes.byref(policies),
            register_flags, None,
        )
        if hr < 0:
            logger.warning(
                "CfRegisterSyncRoot 未成功 mount=%s hr=0x%08X（尝试更新已存在的注册）",
                self.mount_id, hr & 0xFFFFFFFF,
            )
        hr_update = _cldapi.CfRegisterSyncRoot(
            self.sync_root, ctypes.byref(reg), ctypes.byref(policies),
            register_flags | CF_REGISTER_FLAG_UPDATE, None,
        )
        if hr_update < 0:
            logger.warning(
                "CfRegisterSyncRoot 更新未成功 mount=%s hr=0x%08X（沿用现有注册）",
                self.mount_id, hr_update & 0xFFFFFFFF,
            )
        # 任一路成功都说明注册可用；失败时仍尝试连接（旧注册可能仍然有效）
        ok = hr >= 0 or hr_update >= 0
        self._registered = ok
        return ok

    def _retry_after_clearing_stale(
        self, reg, policies, register_flags: int, connect_hr: int,
    ):
        """
        CfConnectSyncRoot 失败后的陈旧注册清理 + 重试（v1.12.2）。

        只有确认该 sync root 的 provider 是 **本应用**（ProviderName == JFLove）
        才允许注销：CfUnregisterSyncRoot 会永久删除未水合占位文件，误选他人
        云盘同步根路径时可能造成对方数据丢失（审查 S1）。
        注销失败时不再重试（继续只会再失败）。

        :returns: (hr, key) 重试结果；不满足注销条件或注销失败返回 None
        """
        owner = self._sync_root_owner()
        if owner != _PROVIDER_NAME:
            logger.warning(
                "CfConnectSyncRoot 失败 mount=%s hr=0x%08X；sync root 归属=%r "
                "不是本应用，拒绝注销（可能是其它云盘的同步根）",
                self.mount_id, connect_hr & 0xFFFFFFFF, owner,
            )
            return None
        stale_hr = _cldapi.CfUnregisterSyncRoot(self.sync_root)
        if stale_hr < 0:
            logger.warning(
                "注销陈旧注册失败 mount=%s hr=0x%08X（放弃重试）",
                self.mount_id, stale_hr & 0xFFFFFFFF,
            )
            return None
        logger.warning(
            "CfConnectSyncRoot 失败 mount=%s；注销本应用陈旧注册 hr=0x%08X 后重试",
            self.mount_id, stale_hr & 0xFFFFFFFF,
        )
        self._register(reg, policies, register_flags)
        key = ctypes.c_longlong(0)
        hr = _cldapi.CfConnectSyncRoot(
            self.sync_root, self._registrations, None,
            CF_CONNECT_FLAG_NONE, ctypes.byref(key),
        )
        return hr, key

    def start(self) -> bool:
        """注册并连接 sync root；成功返回 True"""
        if not is_available():
            return False
        os.makedirs(self.sync_root, exist_ok=True)

        reg = _CF_SYNC_REGISTRATION()
        reg.StructSize = ctypes.sizeof(_CF_SYNC_REGISTRATION)
        reg.ProviderName = _PROVIDER_NAME
        reg.ProviderVersion = "1.7.0"
        root_id = self.mount_id.encode("utf-8")
        root_buf = ctypes.create_string_buffer(root_id, len(root_id))
        reg.SyncRootIdentity = ctypes.cast(root_buf, ctypes.c_void_p)
        reg.SyncRootIdentityLength = len(root_id)
        reg.ProviderId = _PROVIDER_ID
        self._root_buf = root_buf

        policies = _CF_SYNC_POLICIES()
        policies.StructSize = ctypes.sizeof(_CF_SYNC_POLICIES)
        policies.Hydration.Primary = 1  # PROGRESSIVE
        policies.Population.Primary = 1  # FULL

        # 关键修复（v1.11.4）：
        #   ① 注册必须带 CF_REGISTER_FLAG_DISABLE_ON_DEMAND_POPULATION_ON_ROOT，
        #      否则同步根自身是「按需填充」的脱水占位目录，根下无法新建；
        #   ② 对**已存在**的旧注册，plain register 会返回成功但不更新 flags，
        #      必须再用 CF_REGISTER_FLAG_UPDATE 更新一次（实测 flags 0→2 生效）。
        #
        # v1.12.2 实机缺陷（Windows VM 复现）：上次运行异常退出 / 挂载点被删后重建时，
        # 同一路径的旧 sync root 注册仍在（SyncRootIdentity 是旧 mount_id），
        # 新 mount_id 的 plain register 返回 0x80070057、UPDATE 也失败，
        # CfConnectSyncRoot 返回 0x8007017A —— 挂载点永远起不来（system_mount=false）。
        # 修法：连接失败时先确认该 sync root 属于本应用（ProviderName），
        # 再 CfUnregisterSyncRoot 清掉陈旧注册、重新注册 + 连接。
        register_flags = CF_REGISTER_FLAG_DISABLE_ON_DEMAND_POPULATION_ON_ROOT
        self._register(reg, policies, register_flags)
        key = ctypes.c_longlong(0)
        hr = _cldapi.CfConnectSyncRoot(
            self.sync_root, self._registrations, None,
            CF_CONNECT_FLAG_NONE, ctypes.byref(key),
        )
        if hr < 0:
            retried = self._retry_after_clearing_stale(
                reg, policies, register_flags, hr,
            )
            if retried is not None:
                hr, key = retried
        if hr < 0:
            logger.warning("CfConnectSyncRoot 失败 mount=%s hr=0x%08X",
                           self.mount_id, hr & 0xFFFFFFFF)
            self._unregister(verify_owner=True)
            return False
        self._connection_key = key.value
        self._connected = True
        # 连接成功即视为「本进程负责注销」：哪怕是上一次运行遗留的注册，
        # 退出时也要清掉，否则下次启动又会撞上同一条陈旧注册。
        self._registered = True
        logger.info("CfAPI 挂载就绪 mount=%s root=%s", self.mount_id, self.sync_root)
        return True

    def stop(self) -> None:
        """断开连接并注销（幂等；退出应用前必须调用，否则目录会一直被接管）"""
        with self._lifecycle_lock:
            self._closed = True
            if self._connected:
                _cldapi.CfDisconnectSyncRoot(self._connection_key)
                self._connected = False
            self._unregister()
        self._pool.shutdown(wait=False)

    def _unregister(self, verify_owner: bool = False) -> None:
        """
        注销 sync root。

        :param verify_owner: 为 True 时先确认该 sync root 属于本应用（ProviderName ==
            JFLove）才注销。**启动失败的收尾必须传 True**：对已存在的旧注册，
            CfRegisterSyncRoot 的 plain 调用可能返回成功（v1.11.4 注释），随后
            CfConnectSyncRoot 失败；如果不核对归属就注销，会把别人的 sync root
            及其未水合占位文件一并删掉（v1.12.2 审查 S1 的绕过路径）。
            `stop()` 只在连接成功后调用，连接成功即证明注册属于本应用，无需再查。
        """
        if not self._registered:
            return
        if verify_owner and self._sync_root_owner() != _PROVIDER_NAME:
            logger.warning(
                "拒绝注销 mount=%s：sync root 不属于本应用",
                self.mount_id,
            )
            self._registered = False
            return
        _cldapi.CfUnregisterSyncRoot(self.sync_root)
        self._registered = False

    # ── 占位管理 ──────────────────────────────────

    def add_file(self, rel_path: str, size: int, mtime: float) -> bool:
        """
        在 sync root 下创建一个**脱水占位**。

        :param rel_path: 相对路径（`/` 分隔）
        :param size: 远端文件大小
        :param mtime: 远端 mtime（Unix 秒）
        :returns: 是否成功
        """
        local = os.path.join(self.sync_root, rel_path.replace("/", os.sep))
        parent = os.path.dirname(local)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.exists(local):
            return True

        try:
            # 先建真实文件并 truncate 到目标大小（内容随后被脱水清空）
            with open(local, "wb") as f:
                f.truncate(max(0, int(size)))
            if mtime:
                os.utime(local, (mtime, mtime))
        except OSError as e:
            logger.warning("创建占位文件失败（本地）: %s", type(e).__name__)
            return False

        handle = _kernel32.CreateFileW(
            local, _GENERIC_READ_WRITE, 0, None,
            _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None,
        )
        if handle == _INVALID_HANDLE:
            logger.warning("打开占位文件失败（error=%s）", ctypes.get_last_error())
            return False
        try:
            identity = rel_path.encode("utf-8")
            id_buf = ctypes.create_string_buffer(identity, len(identity))
            usn = ctypes.c_longlong(0)
            hr = _cldapi.CfConvertToPlaceholder(
                handle,
                ctypes.cast(id_buf, ctypes.c_void_p),
                len(identity),
                CF_CONVERT_FLAG_MARK_IN_SYNC | CF_CONVERT_FLAG_DEHYDRATE,
                ctypes.byref(usn),
                None,
            )
        finally:
            _kernel32.CloseHandle(handle)

        if hr < 0:
            logger.warning("CfConvertToPlaceholder 失败 rel=%s hr=0x%08X",
                           rel_path, hr & 0xFFFFFFFF)
            # 失败时删掉残留的真实文件，避免用户看到一堆 0 内容的普通文件
            try:
                os.remove(local)
            except OSError:
                pass
            return False
        return True

    def local_root(self) -> str:
        """本地缓存的真实根路径（CfAPI 下就是 sync root 本身）"""
        return self.sync_root

    def real_path(self, rel: str) -> str:
        """相对路径 → 本地真实路径（与 FUSE 实现同名同义）"""
        if not rel:
            return self.sync_root
        return os.path.join(self.sync_root, rel.replace("/", os.sep))

    def note_change(self, rel_path: str) -> None:
        """CfAPI 没有写入回调：本地变更由上层定时扫描发现"""

    def begin_write(self, rel_path: str) -> None:
        """CfAPI 无写句柄跟踪（占位以保持接口一致）"""

    def end_write(self, rel_path: str) -> None:
        """CfAPI 无写句柄跟踪（占位以保持接口一致）"""

    def is_open_for_write(self, rel_path: str) -> bool:
        """CfAPI 无法判断写入状态，恒为 False（依靠 mtime 稳定性判断）"""
        return False

    def is_cached(self, rel_path: str) -> bool:
        """
        该占位的内容是否**已在本机**（已水合）。

        不能只看「文件存在」：CfAPI 的脱水占位同样是普通文件（只是内容不在本地）。
        用 `FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS` 判定 —— 置位 = 仅在云端。
        """
        local = os.path.join(self.sync_root, rel_path.replace("/", os.sep))
        try:
            info = os.stat(local)
        except OSError:
            return False
        if not (info.st_mode & 0o170000) == 0o100000:  # 非普通文件
            return False
        attrs = getattr(info, "st_file_attributes", 0)
        return not (attrs & _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)

    def remove_file(self, rel_path: str) -> None:
        """删除占位（本地文件）"""
        local = os.path.join(self.sync_root, rel_path.replace("/", os.sep))
        try:
            if os.path.isfile(local):
                os.remove(local)
        except OSError:
            pass

    def hydrate_async(self, rel_path: str) -> bool:
        """
        异步触发占位水合（v1.12.3：手动重试 / 预取下载完成后让占位真正落内容）。

        同步读回调 `FETCH_DATA` 会复用/等待下载任务，并把暂存缓存里的区间写回占位。
        这里在后台线程同步调用 `CfHydratePlaceholder`（整文件），避免阻塞调用方。

        :returns: 是否已发起（文件不存在 / 平台调用失败返回 False）
        """
        local = os.path.join(self.sync_root, rel_path.replace("/", os.sep))
        if self._closed or not os.path.isfile(local):
            return False

        def _run() -> None:
            handle = _kernel32.CreateFileW(
                local, _GENERIC_READ_WRITE,
                wintypes.DWORD(0x7),  # FILE_SHARE_READ|WRITE|DELETE
                None, _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None,
            )
            if handle == _INVALID_HANDLE:
                logger.warning("触发水合失败：打开占位失败 rel=%s error=%s",
                               rel_path, ctypes.get_last_error())
                return
            try:
                hr = _cldapi.CfHydratePlaceholder(
                    handle, 0, -1, 0, None,  # CF_EOF=-1：整个文件
                )
                if hr < 0:
                    logger.warning("CfHydratePlaceholder 失败 rel=%s hr=0x%08X",
                                   rel_path, hr & 0xFFFFFFFF)
            except Exception as e:  # noqa: BLE001 - 后台线程不能抛
                logger.warning("CfHydratePlaceholder 异常 rel=%s: %s",
                               rel_path, type(e).__name__)
            finally:
                _kernel32.CloseHandle(handle)

        threading.Thread(
            target=_run, name=f"jflove-hydrate-{self.mount_id}", daemon=True,
        ).start()
        return True

    # ── 系统回调 ──────────────────────────────────

    def _on_cancel_fetch_data(self, info_ptr, params_ptr) -> None:  # noqa: ANN001
        """CANCEL_FETCH_DATA：平台不再需要某区间，只让**重叠区间**的在途取数失效。

        文档：Cancel.FetchData 可能是对应 FETCH_DATA 的子集（只取消一部分），
        同文件其它区间的回调仍在等同一个共享下载任务，不能一起失效。
        """
        try:
            info = info_ptr.contents
            rel = self._identity_of(info)
            if not rel:
                return
            cancel_offset = cancel_length = None
            try:
                if params_ptr:
                    # 注意：平台给的 ParamSize 是文档口径「Cancel.FetchData
                    # 大小 + 两个 ULONG」= 24（≠ ctypes 结构对齐后的 32），不能
                    # 用 sizeof 做门槛；指针指向的是完整的 CF_CALLBACK_PARAMETERS，
                    # 直接读字段即可。
                    params = ctypes.cast(
                        params_ptr, ctypes.POINTER(_CF_CALLBACK_PARAMETERS_CANCEL),
                    ).contents
                    cancel_offset = int(params.Cancel.FetchData.FileOffset)
                    cancel_length = int(params.Cancel.FetchData.Length)
            except Exception as e:  # noqa: BLE001 - 解析失败退回「整文件」口径
                logger.warning("解析 CANCEL_FETCH_DATA 区间失败：%s",
                               type(e).__name__)
            with self._fetch_gen_lock:
                for g, (r, off, ln) in self._fetch_rel.items():
                    if r != rel:
                        continue
                    if cancel_offset is None or cancel_length is None:
                        self._fetch_invalidated.add(g)
                        continue
                    if cancel_length <= 0:
                        continue
                    # 区间有交集即失效（平台可能只撤回部分字节）
                    if off < cancel_offset + cancel_length and \
                            cancel_offset < off + ln:
                        self._fetch_invalidated.add(g)
        except Exception as e:  # noqa: BLE001
            logger.warning("CANCEL_FETCH_DATA 回调异常: %s", type(e).__name__)

    def _on_fetch_data(self, info_ptr, params_ptr) -> None:  # noqa: ANN001
        """
        FETCH_DATA：按需取远端内容并写回。

        远端失败时**也要回一个失败状态**（不写数据），否则平台要等满 60s
        才报 0x800701AA，并把该文件/目录挂在「请求超时」状态。
        """
        try:
            info = info_ptr.contents
            params = params_ptr.contents
            rel = self._identity_of(info)
            if not rel or self._closed:
                return

            offset = int(params.FetchData.RequiredFileOffset)
            length = int(params.FetchData.RequiredLength)

            # 进度上报：`CfReportProviderProgress` 周期调用会重置平台对
            # FETCH_DATA 回调的 60 秒超时（MS Learn 文档明确说明）。
            conn_key = int(info.ConnectionKey)
            transfer_key = int(info.TransferKey)
            file_size = int(info.FileSize or 0)

            def _report(done: int, total: int) -> None:
                total_bytes = file_size or int(total or 0)
                if total_bytes <= 0:
                    return
                try:
                    _cldapi.CfReportProviderProgress(
                        conn_key, transfer_key,
                        total_bytes, min(int(done), total_bytes),
                    )
                except Exception:  # noqa: BLE001 - 进度上报失败不影响下载
                    pass

            chunk = b""
            status = _STATUS_SUCCESS
            try:
                if length > 0:
                    # 生产路径：只取平台要求的那一段；下载由传输任务完成
                    chunk = self._fetch_with_timeout(
                        rel, offset, length, on_progress=_report,
                    )
            except Exception as e:  # noqa: BLE001 - 远端不可达必须快速失败
                status = _STATUS_UNSUCCESSFUL
                logger.warning("水合失败 rel=%s: %s", rel, type(e).__name__)
            if status == _STATUS_SUCCESS and length > 0 and not chunk:
                # 远端内容比占位短（或返回空）：按失败处理，避免把 0 字节当「水合成功」
                status = _STATUS_UNSUCCESSFUL
                logger.warning("水合内容为空 rel=%s offset=%s length=%s",
                               rel, offset, length)

            buf = ctypes.create_string_buffer(chunk, len(chunk)) if chunk else None
            op_params = self._new_params(CF_OPERATION_TYPE_TRANSFER_DATA)
            td = op_params.Payload.TransferData
            td.Flags = 0
            td.CompletionStatus = status
            td.Buffer = ctypes.cast(buf, ctypes.c_void_p) if buf is not None else None
            td.Offset = offset
            td.Length = len(chunk)
            # 平台可能在等待期间已撤销该请求（超时/取消）：此时 CfExecute 返回
            # 失败并只记日志，不再额外写回。
            self._cf_execute(info, CF_OPERATION_TYPE_TRANSFER_DATA, op_params)
        except Exception as e:  # noqa: BLE001 - 回调不能抛异常到系统线程
            logger.warning("FETCH_DATA 回调异常: %s", type(e).__name__)

    def _on_fetch_placeholders(self, info_ptr, params_ptr) -> None:  # noqa: ANN001
        """
        目录枚举（FETCH_PLACEHOLDERS）：回答「不再补充任何占位」。

        **这是「目录打不开」的关键回调**：挂载根与其中的目录都是占位目录，
        资源管理器进入目录时平台必须收到本回调的完成应答，否则等满 60s
        报 0x800701AA「云操作未在超时时间结束之前完成」，之后该目录不再回调。

        占位文件已由 `add_file` 物理建好（Population=FULL 不需要平台再补），
        因此回 0 条即「目录内容齐全」。**不设** `DISABLE_ON_DEMAND_POPULATION`：
        只有确实完整时才该置位，置位后平台永久不再回调该目录。
        """
        try:
            info = info_ptr.contents
            op_params = self._new_params(CF_OPERATION_TYPE_TRANSFER_PLACEHOLDERS)
            tp = op_params.Payload.TransferPlaceholders
            tp.Flags = 0
            tp.CompletionStatus = _STATUS_SUCCESS
            tp.PlaceholderTotalCount = 0
            tp.PlaceholderArray = None
            tp.PlaceholderCount = 0
            tp.EntriesProcessed = 0
            self._cf_execute(info, CF_OPERATION_TYPE_TRANSFER_PLACEHOLDERS, op_params)
        except Exception as e:  # noqa: BLE001
            logger.warning("FETCH_PLACEHOLDERS 回调异常: %s", type(e).__name__)

    def _on_cancel_placeholders(self, info_ptr, params_ptr) -> None:  # noqa: ANN001
        """CANCEL_FETCH_PLACEHOLDERS：平台已撤销枚举请求，无需应答（仅留日志便于排查）"""
        logger.info("平台取消了目录枚举请求 mount=%s", self.mount_id)

    def _on_delete(self, info_ptr, params_ptr) -> None:  # noqa: ANN001
        """删除通知：必须 ACK，否则资源管理器会挂起（本版只删本地，不动远端）"""
        try:
            info = info_ptr.contents
            op_params = self._new_params(CF_OPERATION_TYPE_ACK_DELETE)
            ack = op_params.Payload.AckDelete
            ack.Flags = 0
            ack.CompletionStatus = _STATUS_SUCCESS
            self._cf_execute(info, CF_OPERATION_TYPE_ACK_DELETE, op_params)
        except Exception as e:  # noqa: BLE001
            logger.warning("ACK_DELETE 回调异常: %s", type(e).__name__)

    def _on_rename(self, info_ptr, params_ptr) -> None:  # noqa: ANN001
        """重命名通知：ACK 让操作立即完成"""
        try:
            info = info_ptr.contents
            op_params = self._new_params(CF_OPERATION_TYPE_ACK_RENAME)
            ack = op_params.Payload.AckRename
            ack.Flags = 0
            ack.CompletionStatus = _STATUS_SUCCESS
            self._cf_execute(info, CF_OPERATION_TYPE_ACK_RENAME, op_params)
        except Exception as e:  # noqa: BLE001
            logger.warning("ACK_RENAME 回调异常: %s", type(e).__name__)

    def _on_dehydrate(self, info_ptr, params_ptr) -> None:  # noqa: ANN001
        """脱水通知：ACK 让「释放空间」立即完成；必须带回 FileIdentity"""
        try:
            info = info_ptr.contents
            op_params = self._new_params(CF_OPERATION_TYPE_ACK_DEHYDRATE)
            ack = op_params.Payload.AckDehydrate
            ack.Flags = 0
            ack.CompletionStatus = _STATUS_SUCCESS
            ack.FileIdentity = info.FileIdentity
            ack.FileIdentityLength = info.FileIdentityLength
            self._cf_execute(info, CF_OPERATION_TYPE_ACK_DEHYDRATE, op_params)
        except Exception as e:  # noqa: BLE001
            logger.warning("ACK_DEHYDRATE 回调异常: %s", type(e).__name__)

    def _new_params(self, op_type: int) -> _CF_OPERATION_PARAMETERS:
        """构造 CF_OPERATION_PARAMETERS，并把 ParamSize 设为该操作的**精确**大小"""
        params = _CF_OPERATION_PARAMETERS()
        params.ParamSize = _OP_PARAM_SIZES[op_type]
        return params

    def _cf_execute(
        self,
        info: _CF_CALLBACK_INFO,
        op_type: int,
        op_params: _CF_OPERATION_PARAMETERS,
    ) -> None:
        """统一执行 CfExecute；失败必须留痕（失败等于没应答，60s 后平台判超时）"""
        op_info = self._op_info(info, op_type)
        hr = _cldapi.CfExecute(ctypes.byref(op_info), ctypes.byref(op_params))
        if hr < 0:
            logger.warning(
                "CfExecute 失败 mount=%s type=%s hr=0x%08X",
                self.mount_id, op_type, hr & 0xFFFFFFFF,
            )

    def _op_info(self, info: _CF_CALLBACK_INFO, op_type: int) -> _CF_OPERATION_INFO:
        """构造 CF_OPERATION_INFO（连接键 / 传输键 / 请求键 / 关联向量均来自回调）"""
        op = _CF_OPERATION_INFO()
        op.StructSize = ctypes.sizeof(_CF_OPERATION_INFO)
        op.Type = op_type
        op.ConnectionKey = info.ConnectionKey
        op.TransferKey = info.TransferKey
        op.CorrelationVector = info.CorrelationVector
        op.RequestKey = info.RequestKey
        return op

    def _next_fetch_gen(self, rel: str = "", offset: int = 0,
                        length: int = 0) -> int:
        """开始一次新的取数：返回本请求的编号"""
        with self._fetch_gen_lock:
            self._fetch_gen += 1
            gen = self._fetch_gen
            self._fetch_rel[gen] = (rel, int(offset), int(length))
            # 清理过老的已失效集合（只保留最近一小段，防止无限增长）
            if len(self._fetch_invalidated) > 256:
                cutoff = gen - 256
                self._fetch_invalidated = {
                    g for g in self._fetch_invalidated if g > cutoff
                }
            if len(self._fetch_rel) > 512:
                cutoff = gen - 512
                self._fetch_rel = {
                    g: r for g, r in self._fetch_rel.items() if g > cutoff
                }
                self._fetch_invalidated = {
                    g for g in self._fetch_invalidated if g > cutoff
                }
            return gen

    def _invalidate_fetch(self, gen: int) -> None:
        """让指定请求的在途取数结果失效（超时/取消后调用）"""
        with self._fetch_gen_lock:
            self._fetch_invalidated.add(gen)

    def _is_fetch_current(self, gen: int) -> bool:
        """该请求的结果是否仍有效（未被超时/取消）"""
        with self._fetch_gen_lock:
            return gen not in self._fetch_invalidated

    def _fetch_with_timeout(
        self,
        rel: str,
        offset: int = 0,
        length: int = 0,
        timeout: float | None = FETCH_DATA_TIMEOUT_SECONDS,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> bytes:
        """
        在线程池里取**平台要求的区间**。

        - 有 `fetch_range`（生产）⇒ 走传输任务下载整文件到暂存缓存后切区间；
          生产路径 `_fetch_range` 支持 `on_progress`，等待期间持续调用
          `CfReportProviderProgress` 重置平台 60s 超时，因此**不设固定总超时**
          （`timeout=None`，任务失败/取消或 guard 失效结束）。
        - 只有 `fetch`（旧调用/单测）⇒ 整文件下载后切片，保持兼容（带 timeout）。

        v1.12.0 审查 M12：超时只从**真正开始执行**计起（排队等待不算），
        且每次提交带代际号 —— 超时/被取代的结果直接判失败，不会再写回成功。
        """
        if self._closed:
            raise TimeoutError("挂载已关闭")
        gen = self._next_fetch_gen(rel, offset, length)
        started = threading.Event()
        params: dict = {}
        if self._fetch_range is not None:
            try:
                import inspect as _inspect

                params = dict(_inspect.signature(self._fetch_range).parameters)
            except (TypeError, ValueError):
                params = {}
        supports_progress = "on_progress" in params

        def _run_range() -> bytes:
            started.set()
            # 审查 R5：把「本次取数仍有效」的检查下传，迟到的成功不得清失败态
            kwargs: dict = {}
            if "guard" in params:
                kwargs["guard"] = lambda: self._is_fetch_current(gen)
            if supports_progress and on_progress is not None:
                kwargs["on_progress"] = on_progress
            if kwargs:
                return self._fetch_range(rel, offset, length, **kwargs)
            return self._fetch_range(rel, offset, length)

        def _run_whole() -> bytes:
            started.set()
            return self._fetch(rel)

        if self._fetch_range is not None:
            future: Future = self._pool.submit(_run_range)
        elif self._fetch is not None:
            future = self._pool.submit(_run_whole)
        else:
            raise ValueError("未提供 fetch_range / fetch")

        # 先等任务真正开始（排队阶段不受限时约束）
        while not started.wait(timeout=0.05):
            if self._closed:
                future.cancel()
                self._invalidate_fetch(gen)
                raise TimeoutError("挂载已关闭")
            if future.done():
                break
        if self._closed:
            future.cancel()
            self._invalidate_fetch(gen)
            raise TimeoutError("挂载已关闭")

        # 生产区间路径（支持进度上报）不设固定总超时：由传输任务失败/取消、
        # 平台 CANCEL_FETCH_DATA 或挂载关闭结束等待。
        effective_timeout = timeout
        if supports_progress and on_progress is not None:
            effective_timeout = None
        deadline = None if effective_timeout is None else time.monotonic() + effective_timeout
        while True:
            if future.done():
                # 任务已结束：直接取结果/异常（包括取数内部抛出的 TimeoutError）
                data = future.result()
                break
            if self._closed:
                future.cancel()
                self._invalidate_fetch(gen)
                raise TimeoutError("挂载已关闭")
            if deadline is not None and time.monotonic() >= deadline:
                future.cancel()
                self._invalidate_fetch(gen)
                raise TimeoutError("区间取数超时")
            if not self._is_fetch_current(gen):
                raise TimeoutError("区间取数已被取消")
            try:
                data = future.result(timeout=0.2)
                break
            except _FutureTimeoutError:
                continue
        if not self._is_fetch_current(gen):
            raise TimeoutError("区间取数已被取消")
        if self._fetch_range is None and length > 0:
            # 兼容路径：整文件下载后只回平台要的那一段
            return data[offset: offset + length]
        return data

    def _identity_of(self, info: _CF_CALLBACK_INFO) -> str:
        """从 FileIdentity 读回相对路径（创建占位时写入的 UTF-8 路径）"""
        if info.FileIdentity and info.FileIdentityLength:
            raw = ctypes.string_at(info.FileIdentity, info.FileIdentityLength)
            return raw.decode("utf-8", "replace")
        # 兜底：用绝对路径相对 sync root 计算
        path = info.NormalizedPath or ""
        try:
            return os.path.relpath(path, self.sync_root).replace(os.sep, "/")
        except ValueError:
            return ""
