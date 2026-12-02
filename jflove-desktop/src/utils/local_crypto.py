"""
本地配置文件加密（KEK/DEK 信封，认证体系 v2.0）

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
   向服务端要回 MK(DEK) 包裹值  →  服务端解包？不，服务端只存包裹值
   实际流程：服务端返回 MK(DEK)，客户端无法解（没有 MK）
```

⚠ 上面的描述有个前提错误，实际设计如下（**服务端解包后经 ECDH 通道下发**）：

```
客户端 ↔ 服务端（已建立 ECDH 加密通道）
  1. 客户端生成 DEK，用 ECDH 通道上传 → 服务端 MK 包裹后存库
  2. 后续启动：客户端经 ECDH 通道请求 DEK → 服务端用 MK 解包 → 经通道下发
  3. 客户端拿到明文 DEK，用于解密本地文件
```

**安全性说明（诚实边界）**：
- 静态磁盘：只有 `DEK(配置文件)` 密文 + OS 密钥库里的一份 DEK 副本 → 单独读盘无法解密。
- 数据库：只有 `MK(DEK)` → 单独拖库无法解密。
- **两者同时拿到**（数据库 + 主密钥文件）→ 可解密。这是信封方案的固有限制。
- 进程内存：DEK 使用时必然有明文瞬间，**无法防御**内存读取（注入/ptrace）。

## 根密钥（DEK 本地副本）存哪里

用 `keyring`（跨平台标准）：
  - Windows → DPAPI（绑定当前用户账户）
  - macOS   → Keychain
  - Linux   → Secret Service（gnome-keyring / KWallet）

**为什么本地还要存一份 DEK**：服务端不可达时（离线、服务端重启中）应用仍需
读取本地配置才能启动。本地副本让「离线可用」与「磁盘加密」并存。
"""

import base64
import json
import os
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


def _keyring_username() -> str:
    """
    返回 keyring 里使用的条目名。

    用固定的 "local-dek" 而不是用户名 —— 因为读取配置时可能还不知道
    当前登录的是哪个账号（正是要从配置里读出来）。一台机器一个密钥即可。

    :returns: keyring 条目名
    """
    return "local-dek"


def get_or_create_dek() -> bytes:
    """
    从操作系统密钥库读取 DEK；不存在则生成并写入。

    :returns: 32 字节 DEK
    :raises RuntimeError: keyring 不可用（如无图形会话的 Linux）
    """
    try:
        import keyring
    except ImportError as exc:
        raise RuntimeError(
            "缺少 keyring 依赖，无法启用本地配置加密"
        ) from exc

    try:
        stored = keyring.get_password(_KEYRING_SERVICE, _keyring_username())
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"操作系统密钥库不可用（{type(exc).__name__}）。"
            "Linux 无图形会话时请确保已启动 Secret Service（gnome-keyring）。"
        ) from exc

    if stored:
        try:
            raw = base64.b64decode(stored, validate=True)
        except Exception:  # noqa: BLE001
            logger.warning("密钥库中的 DEK 格式损坏，将重新生成")
            raw = b""
        if len(raw) == 32:
            return raw

    dek = os.urandom(32)
    try:
        keyring.set_password(
            _KEYRING_SERVICE, _keyring_username(),
            base64.b64encode(dek).decode("ascii"),
        )
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"写入操作系统密钥库失败: {type(exc).__name__}") from exc
    logger.info("已在操作系统密钥库中生成新的本地 DEK")
    return dek


def save_dek_from_server(dek_b64: str) -> bytes:
    """
    把服务端下发的 DEK 写入操作系统密钥库（用于「换机恢复」场景）。

    :param dek_b64: 服务端下发的 DEK（Base64）
    :returns: 32 字节 DEK
    :raises ValueError: 格式非法
    """
    import keyring

    raw = base64.b64decode(dek_b64, validate=True)
    if len(raw) != 32:
        raise ValueError("服务端下发的 DEK 长度非法")
    keyring.set_password(
        _KEYRING_SERVICE, _keyring_username(),
        base64.b64encode(raw).decode("ascii"),
    )
    return raw


def dek_to_b64(dek: bytes) -> str:
    """把 DEK 编码成 Base64（上传给服务端用）。"""
    return base64.b64encode(dek).decode("ascii")


def encrypt_file(path: str, data: dict[str, Any], dek: bytes) -> None:
    """
    把字典加密后原子写入文件。

    文件格式（JSON 外壳，便于识别与版本升级）：
        {"v": 1, "nonce": "<Base64>", "ciphertext": "<Base64>"}

    :param path: 目标文件路径
    :param data: 要写入的字典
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

    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(envelope, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def decrypt_file(path: str, dek: bytes) -> dict[str, Any]:
    """
    读取并解密文件。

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
    if "nonce" not in raw or "ciphertext" not in raw:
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
        return isinstance(raw, dict) and "nonce" in raw and "ciphertext" in raw
    except Exception:  # noqa: BLE001
        return False
