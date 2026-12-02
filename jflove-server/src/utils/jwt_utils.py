"""
JWT 工具模块（认证体系 v2.0）

相对旧版的**核心变更**：
  1. **签名密钥持久化**：启动时从 `JWT_KEY_PATH` 加载 EC P-256 密钥对，
     文件不存在则生成并落盘（权限 600）。旧版每次启动随机生成，
     导致「服务端一重启，所有已签发令牌全部验签失败」
     —— 这正是用户反馈的「每次更新服务端都要重新登录」的根因。
  2. **Access Token 短命**：硬上限 `JWT_EXPIRE_MAX_SECONDS`（1 小时），
     客户端传更大的 `requested_ttl_seconds` 会被 clamp，无法突破。
  3. **`ver` 声明**：令牌携带 `users.token_version` 快照，
     服务端校验时比对 —— 改密码 / 踢人 / 禁用时递增该值即可让旧令牌立即失效。
     这是「无状态 JWT 也能主动吊销」的标准做法。

安全说明：
  - 只持久化**签名密钥**；`session_key` 仍仅存内存（前向保密，AGENTS.md §9.2 第 6 条）。
  - 签名密钥文件**不得进 git、不得进镜像层**，部署侧挂载 volume。
  - 算法锁死为配置值（`algorithms=[...]`），防 alg confusion 攻击。
"""

import os
import stat
from datetime import datetime, timezone, timedelta
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric.ec import (
    generate_private_key, SECP256R1
)
from cryptography.hazmat.primitives import serialization

from src.config.settings import (
    JWT_ALGORITHM,
    JWT_EXPIRE_DEFAULT_SECONDS,
    JWT_EXPIRE_MAX_SECONDS,
    JWT_EXPIRE_MIN_SECONDS,
    JWT_KEY_PATH,
)
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: 进程内缓存的密钥对象
_ec_private_key = None
_ec_public_key = None
_PRIVATE_PEM: bytes | None = None
_PUBLIC_PEM: bytes | None = None


def _load_or_create_signing_key() -> tuple[object, object, bytes, bytes]:
    """
    加载（或首次生成）EC P-256 签名密钥对。

    :returns: (私钥对象, 公钥对象, 私钥 PEM, 公钥 PEM)
    :raises RuntimeError: 密钥文件损坏
    """
    path = Path(JWT_KEY_PATH)
    if path.exists():
        try:
            key_bytes = path.read_bytes()
        except OSError as exc:
            raise RuntimeError(f"读取 JWT 签名密钥失败: {exc}") from exc
        try:
            private_key = serialization.load_pem_private_key(key_bytes, password=None)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                f"JWT 签名密钥文件损坏，无法解析: {path}（{exc}）"
            ) from exc
        public_key = private_key.public_key()
        logger.info("已加载 JWT 签名密钥: %s", path)
    else:
        # 首次运行：生成并原子落盘
        private_key = generate_private_key(SECP256R1())
        public_key = private_key.public_key()
        key_bytes = private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            # 600 权限创建，避免「短暂可读」窗口
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, key_bytes)
            finally:
                os.close(fd)
            os.replace(tmp, path)
            try:
                os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:  # Windows 无 POSIX 权限
                pass
            logger.info("已生成 JWT 签名密钥: %s（请妥善备份，勿提交版本库）", path)
        except OSError as exc:
            raise RuntimeError(f"写入 JWT 签名密钥失败: {exc}") from exc

    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = public_key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_key, public_key, private_pem, public_pem


def _ensure_keys() -> None:
    """惰性初始化密钥（首次调用时加载，避免 import 期就做磁盘 IO）。"""
    global _ec_private_key, _ec_public_key, _PRIVATE_PEM, _PUBLIC_PEM
    if _PRIVATE_PEM is not None:
        return
    (
        _ec_private_key, _ec_public_key, _PRIVATE_PEM, _PUBLIC_PEM,
    ) = _load_or_create_signing_key()


def clamp_ttl(ttl_seconds: int | None) -> int:
    """
    把请求的 Access Token TTL 收敛到 [MIN, MAX]。

    :param ttl_seconds: 客户端请求值（None → 默认值）
    :returns: 实际生效的 TTL（秒），**绝不会超过 1 小时**
    """
    if ttl_seconds is None:
        return JWT_EXPIRE_DEFAULT_SECONDS
    return max(
        JWT_EXPIRE_MIN_SECONDS,
        min(int(ttl_seconds), JWT_EXPIRE_MAX_SECONDS),
    )


def create_token(
    user_id: int,
    username: str,
    role: str,
    ttl_seconds: int | None = None,
    token_version: int = 0,
) -> tuple[str, int]:
    """
    签发 Access Token（ES256，无状态）。

    :param user_id: 用户 ID，写入 `sub`
    :param username: 用户名，写入 `username`
    :param role: 角色（admin / user），写入 `role`
    :param ttl_seconds: 请求的有效期；会被 clamp 到 [MIN, MAX]（≤1 小时）
    :param token_version: 用户当前的 `token_version`，写入 `ver`；
                          校验时比对，不匹配即视为已吊销
    :returns: (token, 实际 TTL 秒数)
    """
    _ensure_keys()
    effective = clamp_ttl(ttl_seconds)
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "ver": int(token_version),
        "iat": now,
        "exp": now + timedelta(seconds=effective),
    }
    token = jwt.encode(payload, _PRIVATE_PEM, algorithm=JWT_ALGORITHM)
    return token, effective


def verify_token(token: str) -> dict:
    """
    验证并解码 JWT 令牌（只验签 + 验过期，不查库）。

    :param token: JWT 字符串
    :returns: 解码后的 payload
    :raises jwt.ExpiredSignatureError: 令牌过期
    :raises jwt.InvalidTokenError: 令牌无效（含签名不匹配）
    """
    _ensure_keys()
    return jwt.decode(token, _PUBLIC_PEM, algorithms=[JWT_ALGORITHM])


def reset_for_tests() -> None:
    """
    丢弃进程内密钥缓存，强制下次调用重新加载（仅测试用）。

    ⚠ 生产代码不得调用。
    """
    global _ec_private_key, _ec_public_key, _PRIVATE_PEM, _PUBLIC_PEM
    _ec_private_key = None
    _ec_public_key = None
    _PRIVATE_PEM = None
    _PUBLIC_PEM = None
