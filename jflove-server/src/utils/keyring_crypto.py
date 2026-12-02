"""
密钥管理与信封加密（KEK/DEK）

职责：
  1. **主密钥（Master Key, MK）持久化**：服务端一次性生成并落盘（权限 600），
     用于包裹敏感字段 —— 目前是 TOTP secret 与客户端 DEK。
  2. **信封加密**：用 MK 派生的对称密钥做 AES-256-GCM 包裹/解包，
     让「数据库泄漏」不等于「敏感字段泄漏」。
  3. **JWT 签名密钥持久化**：见 `jwt_utils`，本模块只负责 MK 与信封。

设计取舍（为什么这样做）：
  - 用 AES-256-GCM 而非 ChaCha20：GCM 在硬件上有 AES-NI 加速，且这是
    「服务端本地静态数据包裹」场景，不涉及跨端协议一致性，选 GCM 更标准。
  - 每个包裹值带独立随机 nonce（12B）与 AAD（用途标签），
    防止「把 A 字段的密文挪到 B 字段」这类混淆攻击。
  - MK 落盘但**不进 git、不进镜像层**（部署侧挂载 volume）。
    MK 泄漏 = 数据库里的 TOTP secret 可解，但**密码哈希仍安全**（bcrypt 不可逆）。

诚实边界：
  - MK 在进程内存里有明文副本（解包时必须如此），因此**无法防御进程内存读取**。
    这是所有服务端静态加密方案的共同极限。
"""

import base64
import os
import stat
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src.config.settings import MASTER_KEY_PATH
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: HKDF 用途盐（与 AGENTS.md §9.3 的会话密钥盐区分开，避免密钥复用）
_MK_KDF_SALT = b"jflove-master-kek-v2"

#: AES-GCM nonce 长度（字节）
_GCM_NONCE_LEN = 12

#: 进程内缓存的主密钥（32 字节）。None 表示尚未加载。
_master_key: bytes | None = None


def _load_or_create_master_key() -> bytes:
    """
    加载主密钥；不存在则生成并落盘。

    文件格式：32 字节原始密钥（二进制），权限 600。
    用原始字节而非 PEM，避免调用方误以为是密钥对。

    :returns: 32 字节主密钥
    :raises RuntimeError: 文件存在但内容损坏
    """
    path = Path(MASTER_KEY_PATH)
    if path.exists():
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise RuntimeError(f"读取主密钥失败: {exc}") from exc
        if len(raw) != 32:
            raise RuntimeError(
                f"主密钥文件损坏（期望 32 字节，实际 {len(raw)} 字节）: {path}"
            )
        return raw

    # 首次运行：生成并原子写入
    raw = os.urandom(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        # 先以 600 权限创建，再写入，避免出现「短暂可读」的窗口
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, raw)
        finally:
            os.close(fd)
        os.replace(tmp, path)
        # 双保险：某些平台 umask 可能影响，显式再设一次
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:  # Windows 上无 POSIX 权限，忽略
            pass
        logger.info("已生成服务端主密钥: %s（请妥善备份，勿提交到版本库）", path)
    except OSError as exc:
        raise RuntimeError(f"写入主密钥失败: {exc}") from exc
    return raw


def get_master_key() -> bytes:
    """
    获取进程内缓存的主密钥（首次调用时加载）。

    :returns: 32 字节主密钥
    """
    global _master_key
    if _master_key is None:
        _master_key = _load_or_create_master_key()
    return _master_key


def _derive_kek(master_key: bytes) -> bytes:
    """
    从主密钥派生用于包裹的 KEK（AES-256 需要 32 字节）。

    :param master_key: 主密钥
    :returns: 32 字节 KEK
    """
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_MK_KDF_SALT,
        info=b"",
    )
    return hkdf.derive(master_key)


def seal_secret(plaintext: str, purpose: str) -> str:
    """
    用主密钥包裹一段敏感明文（如 TOTP secret）。

    输出格式（Base64 编码的整体）：
        [12B nonce][密文 + 16B GCM tag]

    :param plaintext: 待包裹的明文
    :param purpose: 用途标签（作为 AAD），如 `"totp"` / `"dek"`；
                    解包时必须传相同值，否则认证失败 —— 防止密文跨字段挪用。
    :returns: Base64 字符串（可直接存 TEXT 字段）
    """
    kek = _derive_kek(get_master_key())
    nonce = os.urandom(_GCM_NONCE_LEN)
    ciphertext = AESGCM(kek).encrypt(
        nonce, plaintext.encode("utf-8"), purpose.encode("utf-8")
    )
    return base64.b64encode(nonce + ciphertext).decode("ascii")


def open_secret(sealed: str, purpose: str) -> str:
    """
    解开由 `seal_secret` 包裹的密文。

    :param sealed: `seal_secret` 的输出
    :param purpose: 与包裹时一致的用途标签
    :returns: 原始明文
    :raises ValueError: 密文损坏、被篡改、或用途标签不匹配
    """
    if not sealed:
        raise ValueError("密文为空")
    try:
        raw = base64.b64decode(sealed, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("密文格式非法") from exc
    if len(raw) <= _GCM_NONCE_LEN:
        raise ValueError("密文长度非法")
    nonce, ciphertext = raw[:_GCM_NONCE_LEN], raw[_GCM_NONCE_LEN:]
    kek = _derive_kek(get_master_key())
    try:
        plaintext = AESGCM(kek).decrypt(
            nonce, ciphertext, purpose.encode("utf-8")
        )
    except Exception as exc:  # noqa: BLE001
        raise ValueError("密文解包失败（密钥不匹配或数据被篡改）") from exc
    return plaintext.decode("utf-8")


def wrap_dek(dek_b64: str, user_id: int) -> str:
    """
    包裹客户端上传的 DEK（用于本地配置加密）。

    用途标签内嵌 `user_id`，确保 **A 用户的 DEK 密文不能被当作 B 用户的**使用。
    这是一层额外绑定：即使有人把密文行互相复制，解包也会失败。

    :param dek_b64: 客户端生成的 DEK（Base64）
    :param user_id: 归属用户 ID
    :returns: 包裹后的 Base64 字符串
    """
    return seal_secret(dek_b64, f"dek:{user_id}")


def unwrap_dek(wrapped: str, user_id: int) -> str:
    """
    解开 DEK 包裹。

    :param wrapped: `wrap_dek` 的输出
    :param user_id: 归属用户 ID
    :returns: 原始 DEK（Base64）
    :raises ValueError: 解包失败或归属不匹配
    """
    return open_secret(wrapped, f"dek:{user_id}")


def reset_for_tests() -> None:
    """
    清空进程内主密钥缓存（仅供测试用例切换临时目录时使用）。

    ⚠ 生产代码不得调用。
    """
    global _master_key
    _master_key = None
