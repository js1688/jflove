"""
TOTP 双因素认证（RFC 6238）

实现说明：
  - 只用 Python 标准库（`hmac` / `hashlib` / `base64` / `secrets`），**不引入外部依赖**。
    理由：认证核心逻辑必须可审计、可完全测试；第三方库的算法实现无法在本仓库内验证。
  - 严格遵循 RFC 4226（HOTP）+ RFC 6238（TOTP）：
      TOTP = HOTP(K, floor((T - T0) / X))
      HOTP 取 HMAC-SHA1 后做「动态截断」（RFC 4226 §5.3）。
  - 密钥采用 Base32 编码（RFC 4648），这是认证器 App 的通用格式。

安全约定（重要）：
  - **TOTP secret 绝不明文落库**。调用方必须先用 `keyring_crypto.seal_secret()`
    做 AES-256-GCM 包裹后再存 `users.totp_secret`，读取时用 `open_secret()` 解开。
  - 校验采用**常数时间比较**（`hmac.compare_digest`），避免时序侧信道。
  - 允许 ±TOTP_WINDOW 个时间步（默认 ±30 秒），容忍客户端时钟漂移。
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from src.config.settings import (
    TOTP_DIGITS,
    TOTP_INTERVAL,
    TOTP_ISSUER,
    TOTP_RECOVERY_CODE_COUNT,
    TOTP_WINDOW,
)

#: Base32 字母表（RFC 4648 §6，不含填充符）
_B32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def generate_secret(length: int = 20) -> str:
    """
    生成一个新的 TOTP 密钥（Base32 编码，无填充）。

    :param length: 原始随机字节数，默认 20 字节（= 160 bit，RFC 4226 §4 建议值）。
    :returns: Base32 字符串（大写，无 `=` 填充，可直接给认证器 App）
    """
    raw = secrets.token_bytes(length)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _normalize_secret(secret_b32: str) -> bytes:
    """
    把 Base32 密钥解码为原始字节。

    认证器 App 展示的密钥常带空格或小写，这里统一清洗并补足填充。

    :param secret_b32: Base32 密钥（可含空格、小写、缺失填充）
    :returns: 原始密钥字节
    :raises ValueError: 密钥不是合法 Base32
    """
    cleaned = secret_b32.replace(" ", "").replace("-", "").strip().upper()
    # 补齐 `=` 填充到 8 的倍数（Base32 要求）
    pad = (-len(cleaned)) % 8
    try:
        return base64.b32decode(cleaned + ("=" * pad))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("TOTP 密钥格式非法") from exc


def _hotp(key: bytes, counter: int, digits: int) -> str:
    """
    计算 HOTP 值（RFC 4226 §5.3）。

    :param key: 原始密钥字节
    :param counter: 计数器值（TOTP 中为时间步序号）
    :param digits: 验证码位数
    :returns: 补零到指定位数的数字字符串
    """
    # 8 字节大端计数器
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    # 动态截断：取最后一字节低 4 位作为偏移
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10 ** digits)).zfill(digits)


def at(
    timestamp: float | None = None,
    interval: int = TOTP_INTERVAL,
    digits: int = TOTP_DIGITS,
) -> int:
    """
    计算某个时间点对应的时间步序号（RFC 6238 的 counter）。

    :param timestamp: Unix 时间戳（秒）；None 表示当前时间
    :param interval: 时间步长（秒）
    :param digits: 未使用，仅为签名对称性保留
    :returns: 时间步序号
    """
    now = time.time() if timestamp is None else float(timestamp)
    return int(now // interval)


def generate_code(secret_b32: str, timestamp: float | None = None) -> str:
    """
    生成指定时刻的 TOTP 验证码（主要用于测试与自检）。

    :param secret_b32: Base32 密钥
    :param timestamp: Unix 时间戳（秒）；None 表示当前时间
    :returns: `TOTP_DIGITS` 位数字字符串
    """
    key = _normalize_secret(secret_b32)
    return _hotp(key, at(timestamp), TOTP_DIGITS)


def verify_code(
    secret_b32: str,
    code: str,
    timestamp: float | None = None,
    window: int = TOTP_WINDOW,
) -> bool:
    """
    校验用户输入的 TOTP 验证码。

    允许 ±`window` 个时间步的偏移，容忍客户端与服务端的时钟漂移与网络延迟。

    :param secret_b32: Base32 密钥
    :param code: 用户输入的验证码（可含空格）
    :param timestamp: Unix 时间戳（秒）；None 表示当前时间
    :param window: 允许前后偏移的时间步数
    :returns: 验证通过返回 True
    """
    if not code:
        return False
    candidate = str(code).replace(" ", "").strip()
    # 位数必须严格匹配，避免 "12345" 被宽松放行
    if not candidate.isdigit() or len(candidate) != TOTP_DIGITS:
        return False
    try:
        key = _normalize_secret(secret_b32)
    except ValueError:
        return False

    base_counter = at(timestamp)
    matched = False
    # 逐窗口计算并**全部**比较（不提前 return），减少时序信息泄漏
    for delta in range(-window, window + 1):
        expected = _hotp(key, base_counter + delta, TOTP_DIGITS)
        if hmac.compare_digest(expected, candidate):
            matched = True
    return matched


def provisioning_uri(secret_b32: str, account_name: str, issuer: str = TOTP_ISSUER) -> str:
    """
    生成认证器 App 可识别的 `otpauth://`  provisioning URI（Key Uri Format）。

    三端都可用它渲染二维码或作为 deep link 直接唤起认证器。

    :param secret_b32: Base32 密钥
    :param account_name: 账号标识（通常是用户名）
    :param issuer: 发行方名称（显示在认证器里）
    :returns: `otpauth://totp/...` 字符串
    """
    # 冒号是 label 的分隔符，**不能编码**（Key Uri Format 要求 `issuer:account`）。
    # 早先 `safe=""` 会得到 `JFLove%3Abob`，非规范（主流认证器容错，但不合标准）。
    label = quote(f"{issuer}:{account_name}", safe=":")
    params = urlencode({
        "secret": secret_b32,
        "issuer": issuer,
        "algorithm": "SHA1",
        "digits": TOTP_DIGITS,
        "period": TOTP_INTERVAL,
    })
    return f"otpauth://totp/{label}?{params}"


def generate_recovery_codes(count: int = TOTP_RECOVERY_CODE_COUNT) -> list[str]:
    """
    生成一次性恢复码（防止管理员忘记 TOTP 导致彻底锁死）。

    格式：`XXXX-XXXX`（去除易混淆字符，16 进制风格但用更安全的随机源）。

    :param count: 生成数量
    :returns: 恢复码列表（**明文**，调用方负责只展示一次并哈希落库）
    """
    codes: list[str] = []
    seen: set[str] = set()
    while len(codes) < count:
        raw = secrets.token_hex(4).upper()  # 8 位十六进制
        code = f"{raw[:4]}-{raw[4:]}"
        if code in seen:
            continue
        seen.add(code)
        codes.append(code)
    return codes


def normalize_recovery_code(code: str) -> str:
    """
    规范化用户输入的恢复码（去空格、统一大写、补回连字符）。

    :param code: 用户输入
    :returns: 规范化后的 9 位字符串（`XXXX-XXXX`）
    """
    cleaned = str(code or "").replace(" ", "").replace("-", "").strip().upper()
    if len(cleaned) == 8:
        return f"{cleaned[:4]}-{cleaned[4:]}"
    return cleaned
