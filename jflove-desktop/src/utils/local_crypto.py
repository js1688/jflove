"""
本地配置文件加密（KEK/DEK 信封，认证体系 v2.0；v1.11.2 全量加密）

## 要解决什么问题

桌面端的 `session.json` 等本地文件此前是**明文 JSON**，里面含 JWT 与
refresh token。任何能读该文件的进程（同机其他程序、备份工具、安全扫描软件）
都能直接拿到登录凭据。

## 方案：两层密钥（KEK / DEK）

```
客户端生成 DEK(32B)
   │
   ├─→ 用 DEK 加密本地配置文件  →  磁盘上只有密文
   │
   └─→ 上传给服务端，服务端用**主密钥(MK)** 包裹后存库
         （服务端从不持有明文 DEK）

下次启动：
   向服务端要回 DEK  →  服务端用 MK 解包 → 经 ECDH 通道下发
   客户端拿到明文 DEK，用于解密本地文件
```

**安全性说明（诚实边界）**：
- 静态磁盘：只有 `DEK(配置文件)` 密文 + OS 密钥库里的一份 DEK 副本 → 单独读盘无法解密。
- 数据库：只有 `MK(DEK)` → 单独拖库无法解密。
- **两者同时拿到**（数据库 + 主密钥文件）→ 可解密。这是信封方案的固有限制。
- 进程内存：DEK 使用时必然有明文瞬间，**无法防御**内存读取（注入/ptrace）。

## 根密钥（DEK 本地副本）存哪里

1. **优先**用 `keyring`（跨平台标准）：
   - Windows → DPAPI（绑定当前用户账户）
   - macOS   → Keychain
   - Linux   → Secret Service（gnome-keyring / KWallet）
2. keyring 不可用（无图形会话的 Linux / 密钥环损坏）→ **`storage/.local-dek`（0600）兜底**。
   仍然加密，**不退化明文**（v1.11.2 需求 §5：可用性不能靠明文换）。
3. 解密时依次尝试 keyring / 本地密钥文件 —— 兼容「先有 keyring、后来密钥环失效」
   与「换设备后从服务端恢复」两类历史数据。

## 统一读写 API（v1.11.2）

所有 `storage/**/*.json` 配置改成经本模块读写，避免各 service 各写一套
（漏一个就是明文）：

- `read_json(path, default)`：密文解密；明文旧文件**透明读取并就地迁移**为密文；
- `write_json(path, data)`：AES-256-GCM + 原子写 + 敏感文件 0600；
- `migrate_storage_files(dir_path)`：启动扫描迁移（幂等）；
- `storage_encryption_report()`：给界面/脚本看的加密状态；
- `self_test()`：临时文件加解密往返 + 扫描自检。

**为什么本地还要存一份 DEK**：服务端不可达时（离线、服务端重启中）应用仍需
读取本地配置才能启动。本地副本让「离线可用」与「磁盘加密」并存。
"""

import base64
import copy
import json
import os
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from src.utils.logger import get_logger

logger = get_logger(__name__)

#: keyring 服务名（用于定位 DEK 条目）
_KEYRING_SERVICE = "jflove-desktop"

#: AES-GCM nonce 长度
_NONCE_LEN = 12

#: 加密文件的格式版本标记（便于将来升级算法）
_FORMAT_VERSION = 1

#: keyring 不可用时的本地密钥文件名（`storage/.local-dek`，权限 0600）
_LOCAL_DEK_NAME = ".local-dek"

#: 启动迁移时整棵跳过的目录（v1.6 需求明确草稿为明文 + 有清空入口）
_SCRATCH_DIR_NAME = "scratch"

#: 迁移跳过后缀（挂载点迁移标记是空文件，不是 JSON 配置）
_SKIP_SUFFIX = ".migrated"

#: DEK 进程内缓存：(dek, 来源, 本地密钥文件路径)。路径变化（测试注入临时目录）即失效。
_dek_cache: tuple[bytes, str, str] | None = None

#: keyring 不可用的告警只打一次（否则每次读文件都刷一条）
_keyring_warned = False


class LocalCryptoError(ValueError):
    """本地配置加解密失败（继承 ValueError，兼容既有调用方的异常语义）。"""


def _warn_keyring_once(message: str, *args: Any) -> None:
    """keyring 不可用告警去重：首次记录 WARNING，后续静默。"""
    global _keyring_warned
    if _keyring_warned:
        return
    _keyring_warned = True
    logger.warning(message, *args)


# ── 路径与权限 ──────────────────────────────────────


def _storage_dir() -> str:
    """
    每次调用都读 `settings.LOCAL_STORAGE_DIR`（便于测试注入临时目录，
    也避免模块导入时把路径固化死）。
    """
    from src.config.settings import LOCAL_STORAGE_DIR

    return LOCAL_STORAGE_DIR


def _local_dek_path() -> str:
    """本地密钥文件的绝对路径（`storage/.local-dek`）。"""
    return os.path.join(_storage_dir(), _LOCAL_DEK_NAME)


def _chmod_private(path: str) -> None:
    """把敏感文件权限收到 0600（Windows 上 chmod 语义有限，失败只记录）。"""
    if os.name != "posix":
        return
    try:
        os.chmod(path, 0o600)
    except OSError as exc:  # noqa: BLE001 - 权限收紧失败不应让写盘失败
        logger.warning("收紧本地文件权限失败（%s）：%s", type(exc).__name__, path)


def _atomic_write_text(path: str, text: str) -> None:
    """
    原子写文本：同目录 `mkstemp` 随机临时文件（创建即 0600）+ fsync + `os.replace`。

    用随机临时名而不是固定的 `<name>.tmp`：既避免上一位崩溃残留的半写文件被覆盖，
    也避免固定临时名在用户可写目录里被符号链接抢占。

    :param path: 目标路径
    :param text: 完整文本内容
    :raises OSError: 写盘失败（原文件保持旧内容，临时文件被清理）
    """
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="jflove-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            # 落盘顺序：先 fsync 内容，再原子替换（断电不会留下半写正式文件）
            os.fsync(f.fileno())
        _chmod_private(tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _chmod_private(path)


# ── DEK 来源：keyring 优先，本地密钥文件兜底 ────────────


def reset_dek_cache() -> None:
    """清空 DEK 进程内缓存与告警去重标记（测试注入临时 storage 目录后调用）。"""
    global _dek_cache, _keyring_warned
    _dek_cache = None
    _keyring_warned = False


#: keyring 读取结果的三种状态
_KEYRING_OK = "ok"
_KEYRING_ABSENT = "absent"
_KEYRING_ERROR = "error"


def _keyring_backend_available() -> bool:
    """
    判断 keyring 是否有**可用后端**（D-1：区分「没有后端」与「读失败」）。

    为什么必须单独判：`keyring.get_password` 在**没有后端**（`fail.Keyring`）
    与**瞬时读失败**（DBus 超时）两种情况下都会抛异常，但处理方式完全相反：
      - 没有后端 ⇒ 这是**正常场景**（无图形会话的 Linux / 容器），
        必须落 `.local-dek` 兜底并**照常运行**（需求 FR-3 明文要求）；
      - 读失败 ⇒ 可能已经存在密钥，**不得**生成新钥覆盖。

    `keyring.backends.fail.Keyring` 的 `priority == 0`，且 `NoKeyringError`
    是它的典型报错 —— 两者任一命中即判定「没有后端」。

    :returns: True 表示有可用后端
    """
    try:
        import keyring
        from keyring.backends import fail as _fail_backend
    except ImportError:
        return False
    try:
        backend = keyring.get_keyring()
    except Exception:  # noqa: BLE001
        return False
    # 没有后端时 keyring 会返回 fail.Keyring（priority 0）
    if isinstance(backend, _fail_backend.Keyring):
        return False
    # **R-1 修复**：`priority` 对 SecretService 是每次访问都做 D-Bus 往返的
    # classproperty —— 会话中途 D-Bus 失联时它会**抛异常**。放在 try 外会把
    # 异常冒泡到 get_or_create_dek / read_json / write_json，且**跳过了
    # `.local-dek` 兜底**（比修复前更糟）。这里必须捕获并当作「后端当前不可用」，
    # 交由上层按 absent/error 语义回落兜底文件。
    try:
        priority = getattr(backend, "priority", 0)
    except Exception:  # noqa: BLE001
        logger.warning("探测密钥库后端优先级失败（将按「当前不可用」处理）")
        return False
    return priority > 0


def _is_no_backend_error(exc: BaseException) -> bool:
    """该异常是否表示「根本没有 keyring 后端」（而非瞬时读失败）。"""
    try:
        from keyring.errors import NoKeyringError
    except ImportError:
        return False
    return isinstance(exc, NoKeyringError)


def _read_keyring_dek_state() -> tuple[str, bytes | None]:
    """
    读 keyring 里的 DEK，**返回三态**而不是 None/抛错两种（v1.11.2 复核 N-4 / D-1 修复）。

    三种状态必须分开，因为后续处理完全不同：
      - `absent`：**没有可用后端**，或后端可用但确实没有条目 → 可以生成新的
        （无后端是正常场景，需求 FR-3 要求落 `.local-dek` 兜底，不能报错）；
      - `error`：**有后端但读不出/损坏** → 不能生成新的（会锁死旧密文），
        但要继续尝试 `.local-dek` 兜底；
      - `ok`：拿到 32 字节密钥。

    :returns: `(状态, dek)`；`dek` 仅在 `ok` 时非 None
    """
    try:
        import keyring
    except ImportError:
        _warn_keyring_once("缺少 keyring 依赖，本地 DEK 将使用密钥文件兜底")
        return _KEYRING_ABSENT, None

    # D-1：先判后端是否可用 —— 无后端是**正常场景**，等价于「没有密钥」
    if not _keyring_backend_available():
        _warn_keyring_once("操作系统没有可用的密钥库后端，本地 DEK 使用密钥文件兜底")
        return _KEYRING_ABSENT, None

    try:
        stored = keyring.get_password(_KEYRING_SERVICE, "local-dek")
    except Exception as exc:  # noqa: BLE001
        # 有后端却抛 NoKeyringError ⇒ 后端在运行中失效，按「无后端」处理
        if _is_no_backend_error(exc):
            _warn_keyring_once(
                "操作系统密钥库后端不可用（%s），本地 DEK 使用密钥文件兜底",
                type(exc).__name__,
            )
            return _KEYRING_ABSENT, None
        # G-2：其余异常是**瞬时读失败**，不能当成「没有密钥」——
        # 否则会生成新钥并覆盖 keyring 原条目，把已有密文永久锁死。
        logger.error(
            "读取操作系统密钥库失败（%s）：按「有密钥但读不到」处理，"
            "本次不生成新密钥", type(exc).__name__,
        )
        return _KEYRING_ERROR, None

    if not stored:
        return _KEYRING_ABSENT, None
    try:
        raw = base64.b64decode(stored, validate=True)
    except Exception:  # noqa: BLE001
        logger.error("密钥库里的 DEK 无法解码（将尝试本地密钥文件兜底）")
        return _KEYRING_ERROR, None
    if len(raw) != 32:
        logger.error("密钥库里的 DEK 长度异常（将尝试本地密钥文件兜底）")
        return _KEYRING_ERROR, None
    return _KEYRING_OK, raw


def _read_keyring_dek() -> bytes | None:
    """
    从操作系统密钥库读 DEK（兼容旧调用方）。

    读不到（含损坏/异常）一律返回 None —— **但不代表"没有密钥"**：
    请用 `_read_keyring_dek_state()` 区分，否则会误生成新密钥锁死旧数据。

    :returns: 32 字节 DEK，或 None
    """
    return _read_keyring_dek_state()[1]


def _write_keyring_dek(dek: bytes) -> bool:
    """
    把 DEK 写入操作系统密钥库。

    :returns: True 表示写入成功；False 表示不可用（调用方改走密钥文件）
    """
    try:
        import keyring
    except ImportError:
        return False

    try:
        keyring.set_password(
            _KEYRING_SERVICE, "local-dek", base64.b64encode(dek).decode("ascii"),
        )
    except Exception as exc:  # noqa: BLE001
        _warn_keyring_once(
            "写入操作系统密钥库失败（%s），改用本地密钥文件", type(exc).__name__,
        )
        return False
    return True


#: 本地密钥文件读取状态
_DEKFILE_OK = "ok"
_DEKFILE_ABSENT = "absent"
_DEKFILE_ERROR = "error"


def _read_local_dek_state() -> tuple[str, bytes | None]:
    """
    读 `storage/.local-dek`，返回**三态**（R7-1）。

    必须区分「不存在」与「存在但读不到」：前者说明从没用过本地密钥文件，
    后者说明**很可能已经有一把密钥**，只是当前读不出来 —— 此时创建新钥
    会覆盖它并让旧密文永久不可解。

    :returns: `(状态, dek)`，状态 ∈ {`ok`, `absent`, `error`}
    """
    path = _local_dek_path()
    if not os.path.exists(path):
        return _DEKFILE_ABSENT, None
    try:
        with open(path, "r", encoding="ascii") as f:
            raw = base64.b64decode(f.read().strip(), validate=True)
    except OSError as exc:
        # 存在但读不到（权限/占用）⇒ error，不能当作"没有"
        logger.error("本地密钥文件不可读（%s）", type(exc).__name__)
        return _DEKFILE_ERROR, None
    except Exception as exc:  # noqa: BLE001
        logger.warning("本地密钥文件损坏（%s）：已忽略", type(exc).__name__)
        return _DEKFILE_ERROR, None
    if len(raw) != 32:
        return _DEKFILE_ERROR, None
    return _DEKFILE_OK, raw


def _read_local_dek() -> bytes | None:
    """从 `storage/.local-dek` 读兜底 DEK（不存在/损坏返回 None，兼容旧调用方）。"""
    return _read_local_dek_state()[1]


def _write_local_dek(dek: bytes) -> None:
    """
    写入兜底密钥文件（0600）。

    :raises OSError: 写盘失败（无法兜底，调用方决定是否终止加密）
    """
    _atomic_write_text(_local_dek_path(), base64.b64encode(dek).decode("ascii"))


#: 可能是密文的历史副本后缀（首启闸门必须一并检查，避免扫描盲区）
#: 注意：`.rekey` 的权威常量是 `_REKEY_SUFFIX`（定义在本文件更下方），
#: 这里用字面量避免前向引用；两者必须保持一致。
_STRAY_SUFFIXES = (".bak", ".old", ".tmp", ".rekey")


def _find_stray_ciphertext(dir_path: str) -> str | None:
    """
    在 `dir_path` 内查找**任何**遗留副本里的加密信封（R7-1）。

    这些文件（`.bak` / `.old` / `.tmp` / `.rekey`）不含 `.json` 后缀，
    原来的首启闸门只扫 `.json`，因此存在"密文只在副本里"的扫描盲区 ——
    此时若判定为"没有密文"就会创建新钥，覆盖旧钥并让副本永久不可解。

    :param dir_path: storage 目录
    :returns: 命中的相对路径，或 None
    """

    def _walk_error(err: OSError) -> None:
        raise err

    for root, dirnames, filenames in os.walk(dir_path, onerror=_walk_error):
        dirnames.sort()
        for name in sorted(filenames):
            if not name.lower().endswith(_STRAY_SUFFIXES):
                continue
            abs_path = os.path.join(root, name)
            try:
                with open(abs_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
            except (OSError, ValueError, UnicodeDecodeError):
                # 读不出来就无法排除是密文 → 按命中处理（保守）
                return os.path.relpath(abs_path, dir_path).replace(os.sep, "/")
            if _is_envelope(raw):
                return os.path.relpath(abs_path, dir_path).replace(os.sep, "/")
    return None


def _has_any_envelope_file() -> bool:
    """
    storage 内是否已存在任一个加密信封文件。

    用于「是否允许创建新 DEK」的判定：**只有完全没有密文时**才可能是一次真正的首启。

    :returns: True 表示已有密文文件（说明这台机器以前用过加密）
    """
    try:
        candidates, _excluded = _storage_json_files(_storage_dir())
    except OSError:
        # 第六轮 N-1：目录读不到时**不能** fail-open（那会让"有密文"被判成"没有"，
        # 进而允许创建新钥覆盖旧钥）。无法确认 ⇒ 按"已有密文"处理。
        logger.error("无法扫描 storage 目录，按「已有密文」处理以避免误创建密钥")
        return True
    for abs_path, _rel in candidates:
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if _is_envelope(raw):
                return True
        except (OSError, ValueError, UnicodeDecodeError):
            # 读不出的文件也可能是密文 ⇒ 保守按"已有密文"处理
            return True
    return False


def get_dek_with_source() -> tuple[bytes, str]:
    """
    取本地 DEK 并返回来源。**只读取，不自动生成**（v1.11.2 第五轮复核 F-1 结构性修复）。

    ## 为什么删除「自动生成」

    早期实现在「任何非 error 态」都会 `os.urandom(32)` 并写回 keyring。这意味着
    **任何一次状态误判都会直接覆盖掉旧密钥**，把已有密文永久锁死。而该判决点
    （keyring 三态）在 G-2 → D-1 → R-1 连续三轮被改错、三轮都引入反向回归
    （`文档记录/代码审查报告/v1.11.2-复核第五轮.md` §5.3）。

    现在把"创建"从读取路径里拿掉：

    - **读取**：只按 keyring → `.local-dek` 顺序取；取不到就抛错，绝不生成。
    - **创建**：只有 `ensure_dek_for_first_run()` 会创建，且必须同时满足
      「无 keyring 条目 + 无 `.local-dek` + storage 内 0 个信封文件」——
      否则一律拒绝（宁可让用户看到错误，也不冒险覆盖现有密钥）。

    :returns: `(dek, source)`，source ∈ {`keyring`, `local-file`}
    :raises LocalCryptoError: 本机还没有密钥（首启需先调用 `ensure_dek_for_first_run`）
    """
    global _dek_cache

    path = _local_dek_path()
    if _dek_cache is not None and _dek_cache[2] == path:
        return _dek_cache[0], _dek_cache[1]

    state, keyring_dek = _read_keyring_dek_state()
    if state == _KEYRING_OK and keyring_dek is not None:
        _dek_cache = (keyring_dek, "keyring", path)
        return keyring_dek, "keyring"

    # 无论 keyring 是 absent 还是 error，都先试本地密钥文件兜底（复核 N-4）
    dek = _read_local_dek()
    if dek is not None:
        _dek_cache = (dek, "local-file", path)
        return dek, "local-file"

    if state == _KEYRING_ERROR:
        raise LocalCryptoError(
            "密钥库里存在 DEK 但当前读不出，且没有可用的本地密钥文件兜底；"
            "为避免把已有密文锁死，本次不生成新密钥。请稍后重试"
        )

    raise LocalCryptoError(
        "本机还没有本地加密密钥；首次使用需先完成初始化"
    )


def deploy_dek(dek: bytes | None = None) -> tuple[bytes, str]:
    """
    **显式**部署一把 DEK（部署脚本 / 运维命令用）。

    :param dek: 32 字节密钥；缺省则生成一把新的
    :returns: `(dek, source)`
    :raises ValueError: 长度非法
    :raises RuntimeError: keyring 与本地密钥文件都写不进去
    """
    raw = dek if dek is not None else os.urandom(32)
    if len(raw) != 32:
        raise ValueError("DEK 必须是 32 字节")
    global _dek_cache
    if _write_keyring_dek(raw):
        _dek_cache = (raw, "keyring", _local_dek_path())
        return raw, "keyring"
    if keyring_required():
        raise RuntimeError(
            "操作系统密钥库不可用，且已设置 JFLOVE_REQUIRE_KEYRING=1：拒绝写本地密钥文件"
        )
    _write_local_dek(raw)
    _dek_cache = (raw, "local-file", _local_dek_path())
    return raw, "local-file"


def keyring_required() -> bool:
    """
    `JFLOVE_REQUIRE_KEYRING=1` 时禁止回退到 `storage/.local-dek`（v1.11.4）。

    用于 Windows 打包版验收 / 高安全部署：密钥库不可用时**明确失败**，
    而不是静默降级成可被离线读取的本地密钥文件。
    """
    import os as _os

    return _os.getenv("JFLOVE_REQUIRE_KEYRING", "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def migrate_local_dek_to_keyring() -> dict:
    """
    把升级用户遗留的 `storage/.local-dek` 迁入操作系统密钥库（v1.11.5 P0-2）。

    背景：旧版 keyring 写入失败会落 `.local-dek`；打包修好后，这些用户仍停留在
    兜底路径。本函数在 keyring 可写时把同一把 DEK 写进 keyring 并删除文件，
    会话数据无需重新加密（DEK 不变）。keyring 不可用则保留文件、不删（不丢数据）。

    **安全前置（v1.11.5 独立审查 S1）**：迁移前必须检查 keyring 里**已有**的值：
      - `absent` → 可以迁；
      - 与 `.local-dek` 相同 → 幂等（只删文件）；
      - **不同** → 说明上一次 DEK 切换曾出现「keyring 写成功、本地文件写失败」导致的两把
        DEK 分叉；此时用旧文件覆盖 keyring 会让新钥加密的数据永久不可解 ⇒ **拒绝迁移**，
        保留两边原样并回报 `keyring-mismatch`（由调用方告警，人工介入）。
    读回不一致时也要把 keyring 恢复为原值（absent 就清掉本次写入），不能留半迁移状态。

    :returns: `{migrated, reason}`；`migrated=True` 表示已迁移并删除旧文件
    """
    path = _local_dek_path()
    if not os.path.exists(path):
        return {"migrated": False, "reason": "no-local-file"}
    state, local_dek = _read_local_dek_state()
    if state != _DEKFILE_OK or local_dek is None:
        return {"migrated": False, "reason": "local-file-unreadable"}
    if keyring_required() and not _keyring_backend_available():
        return {"migrated": False, "reason": "keyring-unavailable"}

    # ── S1：先看 keyring 现有值，分叉时绝不覆盖 ──
    kr_state, kr_existing = _read_keyring_dek_state()
    if kr_state == _KEYRING_ERROR:
        # 读不到 ≠ 没有：不能贸然写入覆盖
        return {"migrated": False, "reason": "keyring-read-error"}
    if kr_state == _KEYRING_OK and kr_existing is not None:
        if kr_existing != local_dek:
            logger.error(
                "本地密钥文件与操作系统密钥库中的 DEK 不一致：拒绝迁移（避免覆盖新钥，"
                "请人工确认哪一把是当前数据所用）"
            )
            return {"migrated": False, "reason": "keyring-mismatch"}
        # 已相同：只需删本地文件（幂等）
        try:
            os.remove(path)
        except OSError:
            logger.warning("迁移后删除 .local-dek 失败（文件仍在，keyring 已持有同一 DEK）")
            return {"migrated": True, "reason": "deleted-failed"}
        global _dek_cache
        _dek_cache = (local_dek, "keyring", path)
        return {"migrated": True, "reason": "already-in-keyring"}

    if not _write_keyring_dek(local_dek):
        return {"migrated": False, "reason": "keyring-write-failed"}
    # 校验读回：只有读回同一把才允许删除旧文件（否则保留兜底，宁可不迁）
    try:
        readback = _read_keyring_dek()
    except Exception:  # noqa: BLE001
        readback = None
    if readback != local_dek:
        logger.error("迁移本地密钥文件失败：密钥库读回值不一致，保留旧文件")
        # 回滚本次写入（原状态是 absent，删掉即可；不把半迁移状态留给后续）
        try:
            import keyring

            keyring.delete_password(_KEYRING_SERVICE, "local-dek")
        except Exception:  # noqa: BLE001
            logger.error("回滚密钥库写入失败：请人工检查 keyring 条目")
        return {"migrated": False, "reason": "readback-mismatch"}
    try:
        os.remove(path)
    except OSError:
        logger.warning("迁移后删除 .local-dek 失败（文件仍在，但 keyring 已持有同一 DEK）")
        return {"migrated": True, "reason": "deleted-failed"}
    _dek_cache = (local_dek, "keyring", path)
    logger.info("已把 storage/.local-dek 迁移到操作系统密钥库并删除旧文件")
    return {"migrated": True, "reason": "ok"}


def ensure_dek_for_first_run() -> tuple[bytes, str]:
    """
    在**确认是全新设备**时创建初始 DEK（唯一允许生成密钥的运行路径）。

    ## 判据必须全部满足（任一不满足即拒绝，且失败方向统一朝"拒绝"）

    1. keyring 状态必须是 `absent`（**读故障 `error` 一律拒绝**，因为读不到 ≠ 没有）；
    2. `storage/.local-dek` 不存在；
    3. storage 目录**可扫描**，且其中 0 个明文/密文配置文件、0 个加密信封。

    第 3 条尤其重要（第六轮复核 N-1）：早期 `_has_any_envelope_file()` 在目录
    不可读时 `return False`（fail-open），于是「读不到目录」被当成「没有密文」，
    再叠加 keyring 暂不可读就可能创建新钥覆盖旧钥。现在所有不确定情况一律
    返回「已有密文」并拒绝创建 —— **宁可让用户看到错误，也不覆盖旧密钥**。

    :returns: `(dek, source)`
    :raises LocalCryptoError: 存在任何"可能已有关键数据"的迹象
    """
    global _dek_cache

    path = _local_dek_path()
    if _dek_cache is not None and _dek_cache[2] == path:
        return _dek_cache[0], _dek_cache[1]

    state, existing = _read_keyring_dek_state()
    if state == _KEYRING_OK or existing is not None:
        raise LocalCryptoError("已存在本地密钥，请走读取路径")
    if state == _KEYRING_ERROR:
        raise LocalCryptoError(
            "密钥库当前不可读，无法确认是否已有密钥；为安全起见拒绝创建新密钥"
        )
    dek_state, dek_value = _read_local_dek_state()
    if dek_value is not None:
        raise LocalCryptoError("已存在本地密钥文件，拒绝创建新的")
    if dek_state == _DEKFILE_ERROR:
        raise LocalCryptoError(
            "本地密钥文件存在但当前不可读，无法确认其中内容；"
            "为安全起见拒绝创建新密钥"
        )

    # 目录不可读 ⇒ 拒绝（无法确认 → 保守）
    try:
        candidates, _excluded = _storage_json_files(_storage_dir())
    except OSError as exc:
        raise LocalCryptoError(
            "无法扫描本地存储目录，无法确认是否已有加密配置；"
            "为安全起见拒绝创建新密钥"
        ) from exc

    # R7-1：除 `*.json` 外，还要检查 `.bak/.rekey/.tmp/.old` 等遗留副本 ——
    # 密文可能只存在于这些文件里（例如恢复备份），只看 `.json` 会造成扫描盲区。
    try:
        stray_ciphertext = _find_stray_ciphertext(_storage_dir())
    except OSError as exc:
        raise LocalCryptoError(
            "无法扫描本地存储目录中的历史副本，无法确认是否已有加密配置；"
            "为安全起见拒绝创建新密钥"
        ) from exc
    if stray_ciphertext:
        raise LocalCryptoError(
            f"本地存储存在加密副本（{stray_ciphertext}），说明此前用过加密；"
            "为免覆盖旧密钥，拒绝创建新密钥"
        )

    # 已有**加密信封** ⇒ 说明用过加密，拒绝创建（避免覆盖旧钥）
    # 只有**明文**文件 ⇒ 说明还是未加密版本，可以安全创建（随后启动迁移会加密它们）
    for abs_path, rel in candidates:
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            # 读不出来就无法排除是密文 → 保守拒绝
            raise LocalCryptoError(
                f"无法解析本地配置文件 {rel}，无法确认是否已加密；"
                "为安全起见拒绝创建新密钥"
            )
        if _is_envelope(raw):
            raise LocalCryptoError(
                "本地存储已有加密配置，说明此前用过加密；为免覆盖旧密钥，拒绝创建新密钥"
            )

    dek = os.urandom(32)
    if _write_keyring_dek(dek):
        logger.info("首次运行：已在操作系统密钥库中创建本地 DEK")
        _dek_cache = (dek, "keyring", path)
        return dek, "keyring"
    if keyring_required():
        # v1.11.4：显式要求密钥库时不得静默降级成可离线读取的密钥文件
        raise RuntimeError(
            "操作系统密钥库不可用，且已设置 JFLOVE_REQUIRE_KEYRING=1："
            "拒绝退回本地密钥文件"
        )
    try:
        _write_local_dek(dek)
    except OSError as exc:
        raise RuntimeError(
            "本地加密不可用：操作系统密钥库与本地密钥文件都写入失败"
        ) from exc
    logger.warning(
        "keyring 不可用：首次运行已创建 storage/.local-dek（权限 0600），仍加密不落明文"
    )
    _dek_cache = (dek, "local-file", path)
    return dek, "local-file"


def get_or_create_dek() -> bytes:
    """
    取本地 DEK：**读取优先，仅真首启才创建**。

    v1.11.2 第六轮复核 A 方案：读取路径（`get_dek_with_source`）**永不创建**；
    只有 `ensure_dek_for_first_run()`（判据全部满足）才会生成。因此任何
    "状态误判"都不会自动覆写已有密钥。

    :returns: 32 字节 DEK
    :raises LocalCryptoError: 没有可用密钥，且不满足首启创建条件
    """
    try:
        return get_dek_with_source()[0]
    except LocalCryptoError:
        return ensure_dek_for_first_run()[0]


def _desktop_dek_source() -> str:
    """
    只读探测当前 DEK 来源（不生成新密钥，供状态展示用）。

    :returns: `keyring` / `local-file` / `none`
    """
    path = _local_dek_path()
    if _dek_cache is not None and _dek_cache[2] == path:
        return _dek_cache[1]
    state, dek = _read_keyring_dek_state()
    if state == _KEYRING_OK and dek is not None:
        return "keyring"
    if _read_local_dek() is not None:
        return "local-file"
    if state == _KEYRING_ERROR:
        return "keyring-error"
    return "none"


def _candidate_deks() -> list[bytes]:
    """
    解密候选密钥：keyring → 本地密钥文件。

    兼容「先写进 keyring、后来密钥环不可用」与「换设备后服务端下发的 DEK
    只落到本地文件」两类历史数据。
    """
    result: list[bytes] = []
    state, keyring_dek = _read_keyring_dek_state()
    if state == _KEYRING_OK and keyring_dek is not None and keyring_dek not in result:
        result.append(keyring_dek)
    local_dek = _read_local_dek()
    if local_dek is not None and local_dek not in result:
        result.append(local_dek)
    return result


def reencrypt_storage_files(
    old_dek: bytes, new_dek: bytes, dir_path: str | None = None
) -> dict:
    """
    把 storage 下**已加密**的 JSON 配置从旧 DEK 切换到新 DEK（**三阶段、可回滚、可恢复**）。

    ## 为什么必须分阶段（v1.11.2 审查 S-1/S-2、复核 N-1/N-2/N-3）

    早期实现「边解密边重写」：中途失败会留下「一半新钥、一半旧钥」，而本机只存一把钥
    ⇒ 另一半永久不可解。现在：

    1. **预检+全量解密**（只读）：任一条用旧 DEK 解不开 ⇒ 立即失败，磁盘不动；
    2. **落盘新 DEK**：失败（keyring 与密钥文件都写不进） ⇒ 磁盘不动；
    3. **staging 重写**：先把所有密文写到同目录 `*.rekey` 临时文件，
       全部成功后才逐个 `os.replace` 替换（原子）；替换阶段尽量短。
       `*.rekey` 残留会在下次调用时被 `_recover_rekey_leftovers()` 处理。

    **N-1 修复**：即使 `plans` 为空（全新设备 / 只有明文 / 空目录）也**必须落盘新 DEK** ——
    否则「换机恢复」拿到服务端 DEK 却存不进去，功能静默失效。

    :param old_dek: 当前本机 DEK
    :param new_dek: 服务端下发、准备切换到的 DEK
    :param dir_path: storage 目录；缺省取 `settings.LOCAL_STORAGE_DIR`
    :returns: `{ok, reencrypted, skipped_plaintext, failed, rolled_back}`
    """
    directory = dir_path if dir_path is not None else _storage_dir()
    _recover_rekey_leftovers(directory)
    candidates, _excluded = _storage_json_files(directory)

    # ── 阶段 1：预检 + 全量解密（不改磁盘） ──
    plans: list[tuple[str, str, Any]] = []
    failed: list[str] = []
    skipped_plaintext = 0
    for abs_path, rel in candidates:
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            failed.append(f"{rel}:{type(exc).__name__}")
            continue
        if not _is_envelope(raw):
            skipped_plaintext += 1
            continue
        try:
            nonce = base64.b64decode(raw["nonce"], validate=True)
            ciphertext = base64.b64decode(raw["ciphertext"], validate=True)
            data = json.loads(
                AESGCM(old_dek).decrypt(nonce, ciphertext, None).decode("utf-8")
            )
        except Exception:  # noqa: BLE001 - 旧密钥解不开 → 整体不切换
            failed.append(rel)
            continue
        plans.append((abs_path, rel, data))

    if failed:
        return {
            "ok": False, "reencrypted": 0,
            "skipped_plaintext": skipped_plaintext,
            "failed": failed, "rolled_back": True,
        }

    # ── 阶段 2：写 journal + 落盘新 DEK（N-1：plans 为空也必须执行） ──
    # journal 记录目标 DEK 指纹与待替换清单：断电/被杀后 `_recover_rekey_leftovers`
    # 能据此判断该"继续"还是"回滚"，而不是盲删副本（复核 G-1）
    try:
        _write_journal(directory, new_dek, [rel for _abs, rel, _d in plans])
    except OSError:
        logger.warning("写 DEK 切换 journal 失败（继续切换，中断后可能需人工恢复）")

    if not _persist_dek(new_dek):
        return {
            "ok": False, "reencrypted": 0,
            "skipped_plaintext": skipped_plaintext,
            "failed": ["<写入新 DEK 失败>"], "rolled_back": True,
        }

    if not plans:
        # 没有需要重写的密文：DEK 已落盘，切换完成
        _clear_journal(directory)
        return {
            "ok": True, "reencrypted": 0,
            "skipped_plaintext": skipped_plaintext,
            "failed": [], "rolled_back": False,
        }

    # ── 阶段 3a：全部写到 staging（不同步替换正式文件） ──
    staged: list[tuple[str, str, Any, str]] = []  # (abs, rel, data, staged_path)
    try:
        for abs_path, rel, data in plans:
            staged_path = abs_path + _REKEY_SUFFIX
            encrypt_file(staged_path, data, new_dek)
            staged.append((abs_path, rel, data, staged_path))
    except Exception as exc:  # noqa: BLE001
        _discard_staged(staged)
        rolled = _rollback_reencrypt(staged, old_dek, new_dek)
        if rolled:
            _clear_journal(directory)
        return {
            "ok": False, "reencrypted": 0,
            "skipped_plaintext": skipped_plaintext,
            "failed": [f"staging:{type(exc).__name__}"],
            "rolled_back": rolled,
        }

    # ── 阶段 3b：原子替换（窗口极小） ──
    replaced: list[tuple[str, str, Any, str]] = []
    try:
        for item in staged:
            abs_path = item[0]
            os.replace(item[3], abs_path)
            _chmod_private(abs_path)
            replaced.append(item)
    except Exception as exc:  # noqa: BLE001
        _discard_staged(staged)
        rolled = _rollback_reencrypt(replaced, old_dek, new_dek)
        if rolled:
            _clear_journal(directory)
        return {
            "ok": False, "reencrypted": 0,
            "skipped_plaintext": skipped_plaintext,
            "failed": [f"replace:{type(exc).__name__}"],
            "rolled_back": rolled,
        }

    _clear_journal(directory)
    return {
        "ok": True, "reencrypted": len(replaced),
        "skipped_plaintext": skipped_plaintext,
        "failed": [], "rolled_back": False,
    }


#: DEK 切换时同目录 staging 文件后缀（`<name>.rekey`）
_REKEY_SUFFIX = ".rekey"

#: 恢复前备份后缀（内容仍是密文）
_PRE_RECOVER_SUFFIX = ".pre-recover.bak"

#: 「切换中」journal 文件名（记录目标 DEK 摘要，用于断电/被杀后自愈）
_REKEY_JOURNAL_NAME = ".rekey-journal"


def _journal_path(dir_path: str) -> str:
    """切换 journal 的绝对路径。"""
    return os.path.join(dir_path, _REKEY_JOURNAL_NAME)


def _dek_fingerprint(dek: bytes) -> str:
    """DEK 指纹（只用于比对，不可反推密钥）。"""
    import hashlib

    return hashlib.sha256(b"jflove-dek-fp" + dek).hexdigest()[:16]


def _write_journal(dir_path: str, target_dek: bytes, files: list[str]) -> None:
    """写「切换中」journal（0600）：记录目标 DEK 指纹与待替换文件清单。"""
    payload = {
        "v": 1,
        "target_fp": _dek_fingerprint(target_dek),
        "files": files,
    }
    _atomic_write_text(
        _journal_path(dir_path), json.dumps(payload, ensure_ascii=False)
    )


def _read_journal(dir_path: str) -> dict | None:
    """读 journal（不存在/损坏返回 None）。"""
    path = _journal_path(dir_path)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _clear_journal(dir_path: str) -> None:
    """删除 journal（尽力而为）。"""
    try:
        os.unlink(_journal_path(dir_path))
    except OSError:
        pass


def _discard_staged(staged: list) -> None:
    """删除 staging 临时文件（尽力而为）。"""
    for item in staged:
        try:
            os.unlink(item[3])
        except OSError:
            pass


def _recover_rekey_leftovers(dir_path: str) -> dict:
    """
    处理上次切换留下的 `*.rekey` 残留与 journal（**不再无条件删除**）。

    ## 为什么不能直接删（复核 G-1）

    阶段 2（落新 DEK）**先于**阶段 3（写 staging / 替换）。若在阶段 2 之后被杀：
    正式文件仍是**旧** DEK 密文 —— 而本机已没有旧 DEK ⇒ 打不开；
    此时 `*.rekey` 是用**新** DEK 加密的，是**唯一**能恢复数据的副本。

    ## 判据为什么必须用 journal（复核 D-3）

    只看「正式文件解不开 + `.rekey` 能解」会误判：如果正式文件其实**更新**
    （用户后来又写过），或被某个候选密钥解不开（而它本身没问题），
    反向替换会把**更新的正式数据覆盖成陈旧副本**。因此：

    1. 有 journal ⇒ 只有 journal 记录的 `target_fp` 与当前 DEK 指纹一致时才恢复；
    2. 无 journal ⇒ **不自动恢复**，只记录并保留副本（保守，避免覆盖）；
    3. 恢复前置 `.pre-recover.bak`（保留被覆盖内容，可人工回退）；
    4. **明文正式文件不参与恢复**（不能把明文覆盖成密文）。

    :param dir_path: storage 目录
    :returns: `{recovered, discarded, kept, unrecoverable}`
    """
    result = {"recovered": 0, "discarded": 0, "kept": 0, "unrecoverable": 0}
    if not os.path.isdir(dir_path):
        return result

    journal = _read_journal(dir_path)
    # 当前 DEK 指纹（用于与 journal 比对）
    current_dek: bytes | None = None
    try:
        current_dek = get_or_create_dek()
    except Exception:  # noqa: BLE001
        current_dek = None
    current_fp = _dek_fingerprint(current_dek) if current_dek else None
    journal_matches = bool(
        journal and current_fp and journal.get("target_fp") == current_fp
    )

    candidates: list[str] = []
    for root, dirs, names in os.walk(dir_path):
        # N-7：不进入草稿目录（草稿明文且不属于加密范围）
        dirs[:] = [d for d in dirs if d != _SCRATCH_DIR_NAME]
        for name in names:
            if name.endswith(_REKEY_SUFFIX):
                candidates.append(os.path.join(root, name))

    for rekey_path in candidates:
        target = rekey_path[: -len(_REKEY_SUFFIX)]
        target_exists = os.path.exists(target)
        # **R-3 修复**：明文正式文件**绝不**参与恢复 —— 否则会把用户可见的明文
        # （哪怕更新）覆盖成密文副本，既丢数据又制造"看起来加密了"的假象。
        if target_exists and _is_plaintext_file(target):
            result["kept"] += 1
            logger.warning(
                "正式文件是明文，保留副本且不覆盖：%s", os.path.basename(target),
            )
            continue
        target_ok = _decryptable(target) if target_exists else False

        if target_ok:
            # 正式文件健康 ⇒ 副本多余，删除
            try:
                os.unlink(rekey_path)
                result["discarded"] += 1
            except OSError:
                result["kept"] += 1
            continue

        # 正式文件打不开（或不存在）：仅在 journal 匹配且副本可解时恢复
        if not journal_matches or not _decryptable(rekey_path):
            result["unrecoverable"] += 1
            logger.error(
                "发现无法自动处理的切换残留（已保留，请勿手工删除）：%s",
                os.path.basename(rekey_path),
            )
            continue

        try:
            # 恢复前保留被覆盖内容（若存在），便于人工回退
            if target_exists:
                # R-5：备份**必须仍是密文**，不能凭空制造明文凭据文件。
                # 三种情况：
                #   ① 正式文件可解  → 用当前 DEK 重新加密后写备份（可回退且仍是密文）；
                #   ② 是信封但解不开 → **原样复制**（内容本来就是密文，安全）；
                #   ③ 是明文        → 不备份（此时前面已因明文分支 continue，走不到这里）。
                try:
                    if _decryptable(target):
                        with open(target, "r", encoding="utf-8") as f:
                            raw_obj = json.load(f)
                        data_obj = _decrypt_envelope(raw_obj)
                        encrypt_file(
                            target + _PRE_RECOVER_SUFFIX, data_obj, current_dek,
                        )
                    else:
                        with open(target, "rb") as src_f:
                            payload = src_f.read()
                        with open(target + _PRE_RECOVER_SUFFIX, "wb") as dst_f:
                            dst_f.write(payload)
                        _chmod_private(target + _PRE_RECOVER_SUFFIX)
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "恢复前备份失败（继续恢复，但不保留回退副本）：%s",
                        os.path.basename(target),
                    )
            os.replace(rekey_path, target)
            _chmod_private(target)
            result["recovered"] += 1
            logger.error(
                "检测到未完成的 DEK 切换，已用残留副本恢复：%s",
                os.path.basename(target),
            )
        except OSError:
            result["kept"] += 1

    if result["recovered"] or (journal_matches and result["discarded"]):
        _clear_journal(dir_path)
    return result


def _persist_dek(dek: bytes) -> bool:
    """
    把 DEK 写入本机（keyring 优先，失败落 0600 密钥文件），并更新进程缓存。

    ## 顺序与回滚（v1.11.2 复核 R-2 修复）

    早期实现「先写 keyring、再同步兜底文件」，兜底同步失败时直接 `return False`
    **却不回滚 keyring** —— 在「只有 keyring 一份 DEK」的机器上（keyring 正常机器的常态），
    旧 DEK 就此永久丢失，而调用方文案还写着「已回滚到旧密钥（本地数据仍可解）」。

    现在的语义：
      1. 先确认**新 DEK 至少能写进一个地方**（keyring 或兜底文件）；
      2. 写成功后**立即同步另一处**；同步失败 ⇒ 把**旧 DEK 写回**已写入的那处，
         再返回 False（保证本机始终只有一把完整可用的 DEK）。

    :param dek: 要落盘的新 DEK
    :returns: True 表示本机已一致地持有该 DEK；False 表示已回滚、未更换
    """
    global _dek_cache

    previous = _dek_cache[0] if _dek_cache is not None else None
    if previous is None:
        # 没有缓存时，尽量从磁盘取回"换之前"的 DEK
        try:
            previous = _read_keyring_dek() or _read_local_dek()
        except Exception:  # noqa: BLE001
            previous = None

    wrote_keyring = _write_keyring_dek(dek)
    if wrote_keyring:
        # keyring 成功 → 必须同步兜底文件；失败则回滚 keyring
        try:
            current = _read_local_dek()
            if current != dek:
                _write_local_dek(dek)
        except OSError as exc:
            logger.error(
                "同步兜底密钥文件失败（%s）：正在回滚密钥库，避免兜底文件陈旧",
                type(exc).__name__,
            )
            if previous is not None and previous != dek:
                if _write_keyring_dek(previous):
                    _dek_cache = (previous, "keyring", _local_dek_path())
                    logger.warning("已将密钥库回滚为原 DEK（本地数据仍可解）")
                else:
                    logger.error("回滚密钥库失败：本机 DEK 可能不一致，请立即人工介入")
            return False
        _dek_cache = (dek, "keyring", _local_dek_path())
        return True

    # keyring 不可用 → 写兜底文件（但 REQUIRE_KEYRING 时同样必须失败关闭，M1）
    if keyring_required():
        logger.error(
            "操作系统密钥库写入失败且已设置 JFLOVE_REQUIRE_KEYRING=1：拒绝写本地密钥文件"
        )
        return False
    try:
        _write_local_dek(dek)
    except OSError:
        return False
    logger.warning("keyring 不可用：DEK 已写入本地密钥文件（权限 0600）")
    _dek_cache = (dek, "local-file", _local_dek_path())
    return True


def _rollback_reencrypt(
    written: list, old_dek: bytes, new_dek: bytes
) -> bool:
    """
    回滚「已经用新 DEK 重写」的文件：先把旧 DEK 写回本机，再用内存明文重写。

    :param written: 已成功用新 DEK 写盘的文件（元组第 0 项是路径、第 2 项是明文）
    :param old_dek: 切换前的 DEK
    :param new_dek: 切换用的新 DEK（仅用于日志）
    :returns: True 表示**全部**回滚成功（数据都能用旧 DEK 解开）
    """
    if not _persist_dek(old_dek):
        logger.error(
            "DEK 切换失败且旧 DEK 无法写回本机：%d 个文件可能不可解，请立即人工介入",
            len(written),
        )
        return False

    rollback_failed = 0
    for item in written:
        abs_path, rel, data = item[0], item[1], item[2]
        try:
            encrypt_file(abs_path, data, old_dek)
        except Exception:  # noqa: BLE001
            rollback_failed += 1
            logger.error("回滚重加密失败，该文件需人工恢复：%s", rel)
    if rollback_failed:
        return False
    if written:
        logger.warning(
            "DEK 切换已回滚（%d 个文件恢复旧密钥），数据保持可解", len(written),
        )
    return True


def save_dek_from_server(dek_b64: str) -> bytes:
    """
    把服务端下发的 DEK 写入本机（用于「换机恢复」场景）。

    **v1.11.2 修复（审查 S-1/S-2、复核 N-1/N-2/N-3）**：
    - 三阶段（预检→落 DEK→staging 重写），任一步失败都回滚；
    - **无密文文件时也必须落盘 DEK**（N-1，否则换机恢复静默失效）；
    - 回滚失败时文案必须明确「数据可能不可解」，不能谎称「未受影响」（N-3）。

    :param dek_b64: 服务端下发的 DEK（Base64）
    :returns: 32 字节 DEK
    :raises ValueError: 格式非法
    :raises RuntimeError: 切换失败（`rolled_back=True` 表示数据仍可解）
    """
    raw = base64.b64decode(dek_b64, validate=True)
    if len(raw) != 32:
        raise ValueError("服务端下发的 DEK 长度非法")

    old_dek = get_or_create_dek()
    if old_dek == raw:
        # G-11：即使 DEK 没变也要跑一次自愈（否则上次中断的残留永远清不掉）
        try:
            _recover_rekey_leftovers(_storage_dir())
        except Exception:  # noqa: BLE001
            logger.warning("DEK 自愈检查失败（不影响本次登录）", exc_info=True)
        return raw

    migration = reencrypt_storage_files(old_dek, raw)
    if not migration["ok"]:
        detail = ", ".join(migration["failed"][:5])
        # F-2（第六轮复核）：不能只看 `rolled_back` 这个布尔就宣称"数据仍可解"。
        # 必须**实测**当前本机密钥能否解开所有密文，能解开才敢这么说。
        verified = _verify_all_decryptable(_storage_dir())
        if migration.get("rolled_back") and verified:
            raise RuntimeError(
                f"切换服务端 DEK 失败，已回滚到旧密钥（已实测本地配置均可解密）：{detail}"
            )
        # N-3：回滚也失败 ⇒ 必须明说，不能谎称"未受影响"
        logger.error(
            "DEK 切换失败且回滚未成功（或回滚后仍有不可解密文件）：%s", detail,
        )
        raise RuntimeError(
            f"切换服务端 DEK 失败且**回滚未成功**，部分本地配置可能无法解密，"
            f"请勿清空密钥并联系维护者：{detail}"
        )
    if migration["reencrypted"]:
        logger.info(
            "已将 %d 个本地配置重加密到服务端 DEK（换机恢复）",
            migration["reencrypted"],
        )
    else:
        logger.info("已落实服务端 DEK（本机暂无需重加密的配置）")
    return raw


def _verify_all_decryptable(dir_path: str | None = None) -> bool:
    """
    实测当前本机密钥能否解开 storage 下**所有**信封文件（F-2）。

    用于在报错文案里区分「确实回滚成功，数据仍可解」与「只是尝试回滚」——
    没有这份实测，任何"仍可解"的说法都是猜测。

    :param dir_path: storage 目录
    :returns: True 表示所有信封文件都能解开（或没有信封文件）
    """
    try:
        directory = dir_path if dir_path is not None else _storage_dir()
        candidates, _excluded = _storage_json_files(directory)
    except OSError:
        return False
    for abs_path, _rel in candidates:
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            return False
        if not _is_envelope(raw):
            continue
        if not _decryptable(abs_path):
            return False
    return True


def dek_to_b64(dek: bytes) -> str:
    """把 DEK 编码成 Base64（上传给服务端用）。"""
    return base64.b64encode(dek).decode("ascii")


# ── 底层信封读写（既有 API，保持签名不变） ──────────────


def _envelope_text(envelope: dict) -> str:
    """信封的磁盘表示：紧凑 JSON（`{"v":1,"nonce":...}`），便于脚本/`cat` 校验。"""
    return json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))


def encrypt_file(path: str, data: Any, dek: bytes) -> None:
    """
    把任意 JSON 数据加密后原子写入文件。

    文件格式（JSON 外壳，便于识别与版本升级）：
        {"v": 1, "nonce": "<Base64>", "ciphertext": "<Base64>"}

    :param path: 目标文件路径
    :param data: 要写入的 JSON 数据（dict / list 等，序列化后加密）
    :param dek: 32 字节 DEK
    """
    plaintext = json.dumps(data, ensure_ascii=False).encode("utf-8")
    nonce = os.urandom(_NONCE_LEN)
    ciphertext = AESGCM(dek).encrypt(nonce, plaintext, None)
    envelope = {
        "v": _FORMAT_VERSION,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }
    _atomic_write_text(path, _envelope_text(envelope))


#: 信封 nonce 的固定字节数（AES-GCM 12B）
_ENVELOPE_NONCE_LEN = 12
#: 信封 ciphertext 的最小字节数（至少 16B 认证标签）
_ENVELOPE_MIN_CT_LEN = 16


def _is_envelope(raw: Any) -> bool:
    """
    结构判断：是否为**合法**加密信封（不尝试解密）。

    **v1.11.2 审查 M-6 修复**：早期只判 `"nonce" in raw and "ciphertext" in raw`，
    于是 `{"nonce":"","ciphertext":""}` 这种空壳也被当成「已加密」——
    迁移会跳过它、状态卡会报绿色，坏数据被静默保留且判合规。

    现在的判据与 `scripts/verify/check_local_encryption.py::is_envelope` 同强度：
    `v == 1` + 两字段是字符串 + Base64 可解码 + nonce 恰好 12B + ct ≥ 16B。

    :param raw: 反序列化后的 JSON 值
    :returns: True 表示结构上是合法信封（**不代表能解密**，见 `_decryptable`）
    """
    if not isinstance(raw, dict):
        return False
    if raw.get("v") != _FORMAT_VERSION:
        return False
    nonce = raw.get("nonce")
    ciphertext = raw.get("ciphertext")
    if not isinstance(nonce, str) or not isinstance(ciphertext, str):
        return False
    try:
        nonce_raw = base64.b64decode(nonce, validate=True)
        ct_raw = base64.b64decode(ciphertext, validate=True)
    except Exception:  # noqa: BLE001
        return False
    return len(nonce_raw) == _ENVELOPE_NONCE_LEN and len(ct_raw) >= _ENVELOPE_MIN_CT_LEN


def _decrypt_envelope(raw: dict) -> Any:
    """
    用所有候选密钥尝试解密信封。

    :raises LocalCryptoError: 无可用密钥，或所有密钥都解不开（被篡改/换机）
    """
    candidates = _candidate_deks()
    if not candidates:
        raise LocalCryptoError("本地没有可用的 DEK，无法解密配置")
    last_error: Exception | None = None
    for dek in candidates:
        try:
            nonce = base64.b64decode(raw["nonce"], validate=True)
            ciphertext = base64.b64decode(raw["ciphertext"], validate=True)
            plaintext = AESGCM(dek).decrypt(nonce, ciphertext, None)
            return json.loads(plaintext.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - 换下一把密钥继续试
            last_error = exc
    raise LocalCryptoError(
        "本地配置解密失败（密钥不匹配或文件被篡改）"
    ) from last_error


def decrypt_file(path: str, dek: bytes) -> dict[str, Any]:
    """
    读取并解密文件（指定 DEK 版本，保留给既有调用方/测试）。

    **兼容明文老文件**：如果内容不是加密信封（老版本的明文 JSON），
    原样返回 —— 这样升级不会让用户丢失会话。调用方在首次写入时
    会自动转成加密格式。

    :param path: 文件路径
    :param dek: 32 字节 DEK
    :returns: 解密后的字典；文件不存在返回 {}
    :raises ValueError: 密文损坏或被篡改
    """
    if not os.path.exists(path):
        return {}

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取本地配置失败（按空配置继续）: %s", type(exc).__name__)
        return {}

    if not isinstance(raw, dict):
        return {}

    # 明文老文件（无 nonce/ciphertext）→ 直接返回
    if not _is_envelope(raw):
        return raw

    try:
        nonce = base64.b64decode(raw["nonce"], validate=True)
        ciphertext = base64.b64decode(raw["ciphertext"], validate=True)
        plaintext = AESGCM(dek).decrypt(nonce, ciphertext, None)
        result = json.loads(plaintext.decode("utf-8"))
        return result if isinstance(result, dict) else {}
    except Exception as exc:  # noqa: BLE001
        raise ValueError(
            "本地配置解密失败（密钥不匹配或文件被篡改）"
        ) from exc


def is_encrypted_file(path: str) -> bool:
    """
    判断文件是否已是加密格式（用于迁移提示与测试断言）。

    :param path: 文件路径
    :returns: 是加密信封返回 True
    """
    if not os.path.exists(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return _is_envelope(raw)
    except Exception:  # noqa: BLE001
        return False


# ── 统一读写 API（v1.11.2） ─────────────────────────


def read_json(path: str, default: Any = None) -> Any:
    """
    读取本地 JSON 配置（密文解密；明文旧文件透明读取并**就地迁移**）。

    - 文件不存在 → 返回 `default` 的深拷贝（**不创建文件**）；
    - 明文旧文件 → 读取后立即加密回写（幂等；迁移失败仍返回已读到的数据并告警）；
    - 密文文件 → 依次用 keyring / 本地密钥文件解密。

    :param path: 文件路径
    :param default: 文件不存在或内容损坏时的默认值
    :returns: 反序列化后的数据（任意 JSON 值）
    :raises LocalCryptoError: 密文存在但无法解密（调用方需显式处理）
    """
    if not os.path.exists(path):
        return copy.deepcopy(default)

    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        # 与既有 decrypt_file 的容错口径一致：损坏文件按默认值继续
        logger.warning(
            "读取本地配置失败（按默认值继续）: %s（%s）",
            type(exc).__name__, os.path.basename(path),
        )
        return copy.deepcopy(default)

    if _is_envelope(raw):
        return _decrypt_envelope(raw)

    # 明文旧文件：透明读取 + 就地迁移为密文（旧数据不丢）
    try:
        write_json(path, raw)
        logger.info("已将本地明文配置迁移为密文: %s", os.path.basename(path))
    except Exception as exc:  # noqa: BLE001 - 迁移失败不能吞掉已读到的数据
        logger.error(
            "本地明文配置迁移失败（%s）：%s",
            type(exc).__name__, os.path.basename(path),
        )
    return raw


def write_json(path: str, data: Any) -> None:
    """
    原子写本地 JSON 配置（AES-256-GCM 加密信封 + 权限 0600）。

    :param path: 目标文件路径
    :param data: 任意 JSON 可序列化数据
    :raises RuntimeError: 没有可用 DEK（keyring 与密钥文件都不可用）
    :raises OSError: 写盘失败
    """
    # 写路径用 get_or_create_dek：真首启时会创建，否则只读（A 方案语义）
    dek = get_or_create_dek()
    encrypt_file(path, data, dek)


# ── 启动迁移 / 状态报告 / 自检 ──────────────────────


#: 解密失败的文件路径集合（拒绝覆盖写，防止把「读不出来」当成「没有数据」）
_undecryptable_paths: set[str] = set()


def mark_undecryptable(path: str) -> None:
    """记录一个「密文存在但解不开」的路径（本进程内拒绝再写它）。"""
    _undecryptable_paths.add(os.path.abspath(path))


def is_undecryptable(path: str) -> bool:
    """该路径是否已被判定为「解不开」（写操作必须拒绝）。"""
    return os.path.abspath(path) in _undecryptable_paths


def clear_undecryptable_markers() -> None:
    """清空「解不开」标记（测试隔离 / 用户显式重置后用）。"""
    _undecryptable_paths.clear()


def read_json_or_none(path: str) -> tuple[bool, Any]:
    """
    读取 JSON 配置，并**区分「文件不存在」与「解不开」**（审查 M-8 修复）。

    为 service 层提供一个不吞错的读法：
      - 文件不存在 → `(True, None)`，可以安全地按空数据继续；
      - 读到了（含明文旧文件）→ `(True, data)`；
      - **密文存在但解不开** → `(False, None)`，并记入拒绝写清单。

    为什么必须区分：`read_json` 的合同是「解不开就抛 `LocalCryptoError`」，
    而 service 层普遍 `except Exception: return []` —— 于是「密钥丢了」被当成
    「没有配置」，紧接着的写入会用新密钥覆盖整份旧密文，数据静默消失。

    :param path: 文件路径
    :returns: `(可写, 数据)`；`可写=False` 时调用方**不得覆盖写**
    """
    if not os.path.exists(path):
        return True, None

    # ① 结构不可读（不是合法 JSON）：同样禁止覆盖 —— 里面可能还有用户数据
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        mark_undecryptable(path)
        logger.error(
            "本地配置无法解析，已停止写入以免覆盖数据：%s（%s）",
            os.path.basename(path), type(exc).__name__,
        )
        return False, None

    # ② 密文解不开：禁止覆盖
    try:
        if _is_envelope(raw):
            return True, _decrypt_envelope(raw)
        # 明文旧文件：交由 read_json 处理迁移
        return True, read_json(path, None)
    except Exception as exc:  # noqa: BLE001
        mark_undecryptable(path)
        logger.error(
            "本地配置无法解密，已停止写入以免覆盖数据：%s（%s）",
            os.path.basename(path), type(exc).__name__,
        )
        return False, None


def _still_undecryptable(path: str) -> bool:
    """
    写入前**重新判定**该路径是否真的解不开（复核 N-5 修复）。

    早期实现只用进程内集合标记，一旦标记就永久拒写 —— 于是「密钥环瞬时掉线
    → 恢复后数据本可正常读写」仍被拒写，只能重启进程，从「静默丢数据」
    翻转为「静默不能保存」。现在每次写入前重新试读：能解开就自动清标记。

    :param path: 目标路径
    :returns: True 表示确实解不开（应拒绝写入）
    """
    if not is_undecryptable(path):
        return False
    # 重新试读：可解则解除标记
    ok, _data = read_json_or_none(path)
    if ok:
        _undecryptable_paths.discard(os.path.abspath(path))
        logger.info(
            "本地配置已恢复可解密，解除写入限制：%s", os.path.basename(path),
        )
        return False
    return True


def write_json_guarded(path: str, data: Any) -> bool:
    """
    受保护的写入：若该路径确实解不开，拒绝覆盖并返回 False。

    :param path: 目标路径
    :param data: 要写入的数据
    :returns: True 写入成功；False 因数据不可解密而拒绝
    """
    if _still_undecryptable(path):
        logger.error(
            "拒绝写本地配置（旧数据不可解密，覆盖会永久丢失）：%s",
            os.path.basename(path),
        )
        return False
    write_json(path, data)
    return True


def _storage_json_files(dir_path: str) -> tuple[list[tuple[str, str]], list[str]]:
    """
    扫描目录下的 JSON 配置（跳过 `scratch/` 与 `*.migrated`）。

    :returns: `([(绝对路径, 相对名)], [被排除的相对名])`
    """
    candidates: list[tuple[str, str]] = []
    excluded: list[str] = []
    if not os.path.isdir(dir_path):
        return candidates, excluded

    def _walk_error(err: OSError) -> None:
        """R7-1：`os.walk` 默认**静默跳过**权限错误。

        静默跳过会让 `_storage_json_files` 返回 0 个候选，于是"目录不可读"
        被当成"没有配置文件" ⇒ 首启闸门 fail-open ⇒ 可能覆盖旧密钥。
        这里必须把错误抬出来，让调用方走 fail-closed 分支。
        """
        raise err

    for root, dirnames, filenames in os.walk(dir_path, onerror=_walk_error):
        dirnames.sort()
        for name in list(dirnames):
            if name == _SCRATCH_DIR_NAME:
                rel = os.path.relpath(os.path.join(root, name), dir_path)
                excluded.append(rel.replace(os.sep, "/"))
                dirnames.remove(name)
        for name in sorted(filenames):
            abs_path = os.path.join(root, name)
            rel = os.path.relpath(abs_path, dir_path).replace(os.sep, "/")
            if not name.lower().endswith(".json") or name.endswith(_SKIP_SUFFIX):
                excluded.append(rel)
                continue
            candidates.append((abs_path, rel))
    return candidates, excluded


def migrate_storage_files(dir_path: str | None = None) -> dict:
    """
    把目录下的明文 JSON 配置就地迁移为密文（幂等）。

    - 已是密文 → 计入 `encrypted`，不重写；
    - 明文合法 JSON → 加密回写，计入 `migrated`；
    - 非法 JSON → 计入 `errors`，**保持原文件不动**（不删除用户数据）；
    - `scratch/**` 与 `*.migrated` → 计入 `excluded`，不碰。

    :param dir_path: storage 目录；缺省取 `settings.LOCAL_STORAGE_DIR`
    :returns: `{ok, storage_dir, migrated, encrypted, errors, excluded}`
    """
    directory = dir_path if dir_path is not None else _storage_dir()
    candidates, excluded = _storage_json_files(directory)

    migrated: list[str] = []
    encrypted = 0
    errors: list[dict] = []

    for abs_path, rel in candidates:
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            errors.append({"name": rel, "error": type(exc).__name__})
            logger.warning("迁移跳过非法配置（%s）：%s", type(exc).__name__, rel)
            continue

        if _is_envelope(raw):
            encrypted += 1
            continue

        try:
            write_json(abs_path, raw)
            migrated.append(rel)
        except Exception as exc:  # noqa: BLE001
            errors.append({"name": rel, "error": type(exc).__name__})
            logger.warning("迁移本地配置失败（%s）：%s", type(exc).__name__, rel)

    if migrated:
        logger.info("本地存储加密迁移完成：%d 个文件已转为密文", len(migrated))
    return {
        "ok": not errors,
        "storage_dir": directory,
        "migrated": migrated,
        "encrypted": encrypted,
        "errors": errors,
        "excluded": excluded,
    }


def _decryptable(path: str) -> bool:
    """
    检验一个**信封形态**的文件能否用当前可用 DEK 真正解开。

    为什么不能只看键名（v1.11.2 审查 S-3）：信封是 `{"v","nonce","ciphertext"}`，
    但密钥不对/文件被截断时**结构完全合法**，只看键名会给出「已加密 = PASS」，
    而数据其实一条都读不出来 —— 状态卡会谎报绿色，AC-9 因此失去意义。

    :param path: 文件路径
    :returns: True 表示能解密且反序列化成功
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not _is_envelope(raw):
            return False
        _decrypt_envelope(raw)
        return True
    except Exception:  # noqa: BLE001
        return False


def storage_encryption_report() -> dict:
    """
    本地存储加密状态报告（给设置页「本地存储加密」卡片 / 校验脚本用）。

    每个文件分三态：
      - `encrypted`：信封形态 **且能真正解密**；
      - `plaintext`：不是信封（明文残留）；
      - `undecryptable`：信封形态但解不开（密钥不匹配 / 文件损坏）——
        这是最危险的状态，必须让用户看见，不能算「已加密」。

    :returns: `{ok, dek_source, files[{name, encrypted, undecryptable, bytes,
                plaintext}], plaintext_files, undecryptable_files, excluded,
                storage_dir, checked_at}`
    """
    directory = _storage_dir()
    try:
        candidates, excluded = _storage_json_files(directory)
    except OSError:
        candidates, excluded = [], []

    files: list[dict] = []
    for abs_path, rel in candidates:
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError, UnicodeDecodeError):
            files.append({
                "name": rel, "encrypted": False, "undecryptable": True,
                "bytes": _safe_size(abs_path), "plaintext": False,
            })
            continue

        encrypted = _is_envelope(raw)
        decryptable = _decryptable(abs_path) if encrypted else False
        files.append({
            "name": rel,
            "encrypted": bool(encrypted and decryptable),
            "undecryptable": bool(encrypted and not decryptable),
            "plaintext": not encrypted,
            "bytes": _safe_size(abs_path),
        })

    plaintext = [f["name"] for f in files if f["plaintext"]]
    undecryptable = [f["name"] for f in files if f["undecryptable"]]
    # N-4：状态卡绝不能因为密钥环异常而整块不可用 —— 必须仍能显示"哪里不对"
    try:
        dek_source = _desktop_dek_source()
    except Exception:  # noqa: BLE001
        dek_source = "unavailable"
    # D-7：密钥来源异常（keyring-error / unavailable）时不能报 ok=True ——
    # 此时即便文件结构都合法，也可能一条都解不开
    # R-7：`none` 是「全新安装、还没有任何 DEK」的正常初始态（此时也没有密文文件），
    # 不能判红；只有明确异常态才算不健康。
    dek_healthy = dek_source not in ("keyring-error", "unavailable")
    # v1.11.4：显式要求密钥库时，退回本地密钥文件也必须显示为不健康
    if keyring_required() and dek_source == "local-file":
        dek_healthy = False
    return {
        "ok": not plaintext and not undecryptable and dek_healthy,
        "dek_source": dek_source,
        "keyring_required": keyring_required(),
        "files": files,
        # 两处命名同时下发：需求/脚本用 plaintext_files，设计文档 §3.4 用 plaintext
        "plaintext_files": plaintext,
        "plaintext": plaintext,
        "undecryptable_files": undecryptable,
        "excluded": excluded,
        "storage_dir": directory,
        "checked_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }


def _is_plaintext_file(path: str) -> bool:
    """
    判断文件是否为**明文**（不是加密信封）。

    :param path: 文件路径
    :returns: True 表示是明文（或无法解析为信封）
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return not _is_envelope(raw)
    except (ValueError, UnicodeDecodeError, OSError):
        # F-3 / N-2：解析不出或读不到 ⇒ **不能当作"已加密"**
        # （早期 OSError 返回 False，会让不可读文件被覆盖且无备份）
        return True


def _safe_size(path: str) -> int:
    """取文件大小（失败返回 0，不抛）。"""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def self_test() -> dict:
    """
    本地加密自检：临时文件加密→解密往返 + 真实 storage 目录扫描。

    :returns: `{ok, round_trip, plaintext_count, undecryptable_count, message, dek_source}`
    """
    tmpdir = tempfile.mkdtemp(prefix="jflove-local-crypto-")
    round_trip = False
    ok = False
    plaintext_count = 0
    undecryptable_count = 0
    dek_source = "none"
    message = ""
    try:
        probe_path = os.path.join(tmpdir, "probe.json")
        probe = {"probe": "本地加密自检", "n": 1}
        # 自检必须能独立判断"加密链路是否可用"：这里直接取当前 DEK 做往返，
        # 不走 write_json 的"首启创建"判定 —— 否则本机已有密文时会因
        # 「拒绝创建新密钥」而把自检误判为失败（A 方案的副作用）。
        # 自检只验证"加密链路可用"：优先用现有 DEK；本机确实还没有密钥时
        # 才允许创建（不经过"storage 已有密文就拒绝"的首启闸门，
        # 否则会把"已有密文"误判成自检失败）
        try:
            try:
                probe_dek = get_dek_with_source()[0]
            except LocalCryptoError:
                probe_dek = ensure_dek_for_first_run()[0]
            encrypt_file(probe_path, probe, probe_dek)
            with open(probe_path, "r", encoding="utf-8") as f:
                probe_raw = json.load(f)
            round_trip = _is_envelope(probe_raw) and _decrypt_envelope(probe_raw) == probe
        except Exception as exc:  # noqa: BLE001
            # 没有可用 DEK 时无法做往返，但**仍要继续扫描**：
            # 自检的价值主要在"发现已有密文解不开"，不能因为拿不到密钥就跳过。
            logger.warning("自检无法完成加解密往返（%s），继续扫描现有文件", type(exc).__name__)
            round_trip = False
        if os.name == "posix":
            # 敏感文件权限必须是 0600
            round_trip = round_trip and (
                stat.S_IMODE(os.stat(probe_path).st_mode) == 0o600
            )
        report = storage_encryption_report()
        plaintext_count = len(report["plaintext_files"])
        undecryptable_count = len(report["undecryptable_files"])
        dek_source = report["dek_source"]
        ok = bool(round_trip and report["ok"])
        if ok:
            message = "本地存储加密自检通过：加解密往返正常，全部文件可解密"
        elif undecryptable_count:
            message = (
                f"自检失败：{undecryptable_count} 个文件是信封形态但**无法解密**"
                "（密钥不匹配或文件损坏），请勿清空密钥"
            )
        elif not round_trip:
            message = "本地存储加密自检失败：临时文件加解密往返异常"
        else:
            message = f"加解密往返正常，但 {plaintext_count} 个配置文件仍是明文"
    except Exception as exc:  # noqa: BLE001 - 自检失败要返回结果而不是崩掉界面
        message = f"本地存储加密自检失败：{type(exc).__name__}"
        logger.warning("本地加密自检失败：%s", exc)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    return {
        "ok": bool(ok),
        "round_trip": bool(round_trip),
        "plaintext_count": plaintext_count,
        "undecryptable_count": undecryptable_count,
        "message": message,
        "dek_source": dek_source,
    }
