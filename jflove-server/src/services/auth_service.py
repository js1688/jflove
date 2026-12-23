"""
认证业务逻辑层（认证体系 v2.0）

相对旧版的**核心变更**：
  1. **双令牌**：Access Token（≤1h，无状态）+ Refresh Token（30 天滚动，一次性，可吊销）
  2. **登录状态机**：未认证 → 凭据校验中 → 需配置TOTP / 需TOTP / 已认证
     中间态用短期 `challenge_token` 承载，**不是**正式 access token
  3. **token_version 吊销**：改密码 / 踢人 / 禁用 → 旧令牌立即失效
  4. **时序侧信道消除**：用户不存在时也跑一次 bcrypt，消除 ~390ms 差异
  5. **限流**：登录与密钥交换双维度计数
  6. **登出**：真正清理会话密钥 + 吊销 refresh token

会话密钥安全说明：
  - 会话密钥（session_key）仅存于内存字典，不落库（前向保密，§9.2 第 6 条）。
  - 服务重启后所有客户端须重新执行密钥交换 —— 但**JWT 签名密钥已持久化**，
    因此重启不会导致用户掉线（客户端会静默重新交换密钥）。
  - 私钥（X25519）用完即丢，不持久化。
"""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from datetime import datetime, timezone, timedelta

import bcrypt
import aiosqlite

from src.config import settings as _settings
from src.config.settings import (
    REFRESH_TOKEN_EXPIRE_DEFAULT_SECONDS,
    SESSION_EXPIRE_HOURS,
    TOTP_CHALLENGE_TTL_SECONDS,
    TOTP_MAX_ATTEMPTS,
)
from src.repositories import (
    refresh_token_repository,
    session_repository,
    user_repository,
)
from src.utils import keyring_crypto, rate_limiter, totp
from src.utils.crypto import generate_x25519_keypair, derive_session_key
from src.utils.jwt_utils import create_token, verify_token
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: 内存会话存储：session_id -> (session_key, 到期时间戳)
#: 旧版是 `dict[str, bytes]`，只增不减 → 可被无限 key-exchange 撑爆内存。
#: 现在带 TTL，由 `prune_expired_sessions()` 周期清理（复用现成的清理循环）。
_session_store: dict[str, tuple[bytes, float]] = {}

#: 登录中间态：challenge_token -> 上下文
#: 内容：user_id / username / role / 下一步动作 / 过期时间 / 失败次数
_challenges: dict[str, dict] = {}

#: 首次初始化管理员的一次性引导口令（v1.11.4）。
#: 优先用环境变量 `JFLOVE_INIT_ADMIN_TOKEN`；未设置时首次使用随机生成并写到
#: `jflove-db/init-admin-token.txt`（0600），成功后立即作废（文件也删除）。
_init_admin_token: str | None = None


# ── 时序防护用的哑哈希 ────────────────────────────────────────────
# 用户不存在时也要执行一次 bcrypt，否则「不存在≈0ms、存在≈390ms」
# 会形成可被利用的用户枚举侧信道。该哈希在模块加载时生成一次。
_DUMMY_HASH = bcrypt.hashpw(b"jflove-dummy-password", bcrypt.gensalt()).decode()


# ── 会话密钥管理 ─────────────────────────────────────────────────


def _now_ts() -> float:
    """返回当前 Unix 时间戳（秒）。"""
    return time.time()


async def check_admin_exists(db: aiosqlite.Connection) -> bool:
    """
    检查系统中是否已存在管理员账号。

    :param db: 数据库连接
    :returns: True 表示已有管理员
    """
    return await user_repository.count_admins(db) > 0


def _init_admin_token_path() -> str:
    """引导口令落盘路径（与主密钥同目录，0600）。"""
    return os.path.join(
        os.path.dirname(_settings.MASTER_KEY_PATH), "init-admin-token.txt"
    )


def get_init_admin_token() -> str:
    """
    返回本次初始化管理员所需的引导口令。

    口径：
      - 设置了 `JFLOVE_INIT_ADMIN_TOKEN` → 始终以它为准；
      - 否则首次调用生成随机口令并写入 0600 文件；已有文件则复用其中内容；
      - 管理员创建成功后调用 `invalidate_init_admin_token()` 作废。
    """
    global _init_admin_token
    env_token = str(getattr(_settings, "INIT_ADMIN_TOKEN", "") or "").strip()
    if env_token:
        return env_token
    if _init_admin_token:
        return _init_admin_token
    path = _init_admin_token_path()
    try:
        if os.path.exists(path):
            # v1.11.5：读到既有口令文件时先确认它确实是 0600（被改宽则收紧）
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            with open(path, "r", encoding="utf-8") as f:
                saved = f.read().strip()
            if saved:
                _init_admin_token = saved
                return saved
    except OSError:
        pass
    token = secrets.token_urlsafe(24)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (token + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        # O_CREAT 不会改变既有文件的 mode（若被预置成 0644 则 0600 不生效）
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError as exc:
        raise RuntimeError(
            "初始化管理员需要一次性引导口令，但口令文件写入失败；"
            "请设置环境变量 JFLOVE_INIT_ADMIN_TOKEN 后重启"
        ) from exc
    _init_admin_token = token
    return token


def invalidate_init_admin_token() -> None:
    """管理员创建成功后作废一次性引导口令（环境变量指定的不落盘，不予清除）。"""
    global _init_admin_token
    _init_admin_token = None
    env_token = str(getattr(_settings, "INIT_ADMIN_TOKEN", "") or "").strip()
    if env_token:
        return
    try:
        os.remove(_init_admin_token_path())
    except OSError:
        pass


def verify_init_admin_token(token: str) -> bool:
    """校验初始化管理员引导口令（常量时间比较）。"""
    expected = get_init_admin_token()
    return bool(token) and hmac.compare_digest(str(token), expected)


#: init-admin 串行化锁（v1.11.5 L1）：空库两个并发请求（都带正确口令）不能各建一个管理员
_init_admin_lock: asyncio.Lock | None = None


def _init_admin_guard() -> asyncio.Lock:
    """返回守卫 init-admin 的进程内锁（延迟创建，事件循环内使用）。"""
    global _init_admin_lock
    if _init_admin_lock is None:
        _init_admin_lock = asyncio.Lock()
    return _init_admin_lock


async def init_admin(
    db: aiosqlite.Connection, username: str, password: str, bootstrap_token: str = ""
) -> None:
    """
    初始化管理员账号（仅允许创建一次）。

    v1.11.5：必须提供与服务器一致的一次性引导口令（避免空库首个调用者直接接管）；
    检查「是否已存在」与创建在同一把锁内完成，避免并发请求各建一个管理员。

    :param db: 数据库连接
    :param username: 管理员用户名
    :param password: 明文密码（内部 bcrypt 哈希存储）
    :param bootstrap_token: 一次性引导口令
    :raises ValueError: 管理员已存在、引导口令错误，或密码强度不合规
    """
    async with _init_admin_guard():
        if await check_admin_exists(db):
            raise ValueError("管理员账号已存在")
        if not verify_init_admin_token(bootstrap_token):
            raise PermissionError(
                "初始化管理员需要一次性引导口令（见服务端启动日志打印的口令文件："
                "本地部署 jflove-db/init-admin-token.txt，Docker 部署 /data/init-admin-token.txt；"
                "或部署时设置的 JFLOVE_INIT_ADMIN_TOKEN）"
            )
        # 密码策略校验（不合规抛 ValueError，消息可直接展示）
        from src.utils.password_policy import validate_password

        validate_password(password, username=username)
        password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
        await user_repository.create(db, username, password_hash, role="admin")
        invalidate_init_admin_token()
        logger.info("管理员账号已创建: %s", username)


async def key_exchange(client_public_key: str, client_ip: str = "unknown") -> dict:
    """
    执行 X25519 密钥交换，派生会话密钥并存入内存。

    :param client_public_key: 客户端 X25519 公钥（Base64）
    :param client_ip: 客户端 IP（用于限流）
    :returns: {"session_id": str, "server_public_key": str}
    :raises ValueError: 限流触顶或公钥非法
    """
    rate_limiter.check_key_exchange_allowed(client_ip)

    # 公钥长度校验：X25519 公钥必须是 32 字节，否则 from_public_bytes 抛异常
    # 会变成 500。这里提前拦截，返回明确的 400。
    try:
        raw = base64.b64decode(client_public_key, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("客户端公钥格式非法") from exc
    if len(raw) != 32:
        raise ValueError("客户端公钥长度非法（X25519 公钥必须为 32 字节）")

    private_key, server_public_key = generate_x25519_keypair()
    session_id = str(uuid.uuid4())
    session_key = derive_session_key(private_key, client_public_key)
    _session_store[session_id] = (session_key, _now_ts() + SESSION_EXPIRE_HOURS * 3600)
    logger.info("密钥交换完成，session_id=%s", session_id)
    return {"session_id": session_id, "server_public_key": server_public_key}


def _refresh_proof(session_key: bytes, session_id: str, client_public_key: str) -> str:
    """
    计算刷新会话所需的旧会话密钥证明。

    协议：`HMAC-SHA256(session_key, session_id + "|" + client_public_key)` 的
    URL-safe Base64（去掉 `=`）。无证明者无法顶掉受害者会话（v1.11.4）。
    """
    message = (session_id + "|" + client_public_key).encode("utf-8")
    digest = hmac.new(session_key, message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


async def refresh_key_exchange(
    old_session_id: str,
    client_public_key: str,
    client_ip: str = "unknown",
    proof: str = "",
) -> dict:
    """
    刷新会话密钥：验证旧会话密钥证明后，废弃旧会话密钥并重新交换。

    :param old_session_id: 旧会话 ID
    :param client_public_key: 新的客户端公钥（Base64）
    :param client_ip: 客户端 IP
    :param proof: `_refresh_proof()` 生成的旧会话密钥证明
    :returns: {"session_id": str, "server_public_key": str}
    :raises ValueError: 缺少/非法证明，或旧会话不存在
    """
    old_key = get_session_key(old_session_id)
    if not old_key:
        raise ValueError("旧会话不存在或已过期，请重新登录")
    expected = _refresh_proof(old_key, old_session_id, client_public_key)
    if not proof or not hmac.compare_digest(str(proof), expected):
        raise ValueError("刷新会话需要旧会话密钥证明")
    _session_store.pop(old_session_id, None)
    return await key_exchange(client_public_key, client_ip)


def get_session_key(session_id: str) -> bytes | None:
    """
    获取会话密钥；已过期则顺手清理并返回 None。

    :param session_id: 会话 UUID
    :returns: 32 字节会话密钥，不存在或已过期返回 None
    """
    entry = _session_store.get(session_id)
    if entry is None:
        return None
    key, expires_at = entry
    if expires_at <= _now_ts():
        _session_store.pop(session_id, None)
        return None
    return key


def remove_session_key(session_id: str) -> None:
    """
    从内存中移除会话密钥（登出 / 强制失效）。

    :param session_id: 会话 UUID
    """
    _session_store.pop(session_id, None)


def prune_expired_sessions() -> int:
    """
    清理过期的内存会话密钥与登录中间态。

    由 `main.py` 的后台清理循环周期调用。旧版 `_session_store` **只增不减**，
    可被 key-exchange 无限撑大内存 —— 这是本次修复的一个副作用问题。

    :returns: 清理掉的会话数量
    """
    now = _now_ts()
    expired = [sid for sid, (_, exp) in _session_store.items() if exp <= now]
    for sid in expired:
        _session_store.pop(sid, None)

    expired_challenges = [
        cid for cid, ctx in _challenges.items() if ctx["expires_at"] <= now
    ]
    for cid in expired_challenges:
        _challenges.pop(cid, None)

    if expired or expired_challenges:
        logger.info(
            "清理过期会话 %d 个、登录中间态 %d 个",
            len(expired), len(expired_challenges),
        )
    return len(expired)


def session_store_size() -> int:
    """返回当前内存会话数量（供健康检查/测试观测）。"""
    return len(_session_store)


# ── 令牌签发辅助 ─────────────────────────────────────────────────


def _hash_token(token: str) -> str:
    """
    计算令牌的 SHA256 十六进制哈希（refresh token 落库用）。

    :param token: 明文令牌
    :returns: 64 位十六进制哈希
    """
    return hashlib.sha256(token.encode()).hexdigest()


async def _issue_refresh_token(
    db: aiosqlite.Connection,
    user_id: int,
    session_id: str,
) -> str:
    """
    签发并落库一个 refresh token（明文只返回一次）。

    **有效期固定为服务端策略值（30 天滚动）**：登录与每次续约都签满 30 天，
    不接受客户端指定时长。Access Token 的 1 小时硬上限由
    `_issue_access_token` 单独 clamp，两者职责分离。

    :param db: 数据库连接
    :param user_id: 归属用户
    :param session_id: 关联会话 ID
    :returns: 明文 refresh token
    """
    raw = secrets.token_urlsafe(48)
    expires_at = (
        datetime.now(timezone.utc)
        + timedelta(seconds=REFRESH_TOKEN_EXPIRE_DEFAULT_SECONDS)
    ).isoformat()
    await refresh_token_repository.create(
        db, user_id, _hash_token(raw), session_id, expires_at
    )
    return raw


async def _issue_access_token(
    db: aiosqlite.Connection,
    user_row,
    ttl_seconds: int | None = None,
) -> tuple[str, int]:
    """
    签发 Access Token（携带当前 `token_version`）。

    :param db: 数据库连接
    :param user_row: users 表行
    :param ttl_seconds: 请求的 TTL；被 clamp 到 ≤1 小时
    :returns: (token, 实际 TTL)
    """
    version = user_row["token_version"] if "token_version" in user_row.keys() else 0
    return create_token(
        user_row["id"], user_row["username"], user_row["role"],
        ttl_seconds=ttl_seconds, token_version=int(version or 0),
    )


def _totp_state(user_row) -> tuple[bool, bool]:
    """
    解析用户的 TOTP 状态。

    **管理员账号恒强制两步验证**（`role == "admin"` 时 `required` 恒为 True）——
    这是产品的硬性安全要求：管理员权限最大，不允许用「管理员忘记开」当借口
    绕过两步验证。普通用户由管理员的 `totp_required` 开关控制。

    :param user_row: users 表行
    :returns: (是否已启用, 是否被强制要求)
    """
    keys = user_row.keys()

    def _get(name: str, default=0):
        return user_row[name] if name in keys else default

    enabled = bool(_get("totp_enabled", 0)) and bool(_get("totp_secret"))
    # 管理员恒强制，不读 totp_required（避免出现「管理员被误关」）
    is_admin = user_row["role"] == "admin"
    required = True if is_admin else bool(_get("totp_required", 0))
    return enabled, required


def _new_challenge(state: str, user_row, **extra) -> tuple[str, dict]:
    """
    创建登录中间态。

    :param state: 下一步动作（`totp_verify` / `totp_setup`）
    :param user_row: users 表行
    :param extra: 额外上下文
    :returns: (challenge_token, 上下文)
    """
    cid = secrets.token_urlsafe(32)
    ctx = {
        "user_id": user_row["id"],
        "username": user_row["username"],
        "role": user_row["role"],
        "state": state,
        "expires_at": _now_ts() + TOTP_CHALLENGE_TTL_SECONDS,
        "attempts": 0,
    }
    ctx.update(extra)
    _challenges[cid] = ctx
    return cid, ctx


def _get_challenge(challenge_token: str) -> dict:
    """
    取出并校验登录中间态。

    :param challenge_token: 客户端回传的中间态令牌
    :returns: 上下文
    :raises ValueError: 不存在或已过期
    """
    ctx = _challenges.get(challenge_token)
    if ctx is None:
        raise ValueError("登录会话已失效，请重新登录")
    if ctx["expires_at"] <= _now_ts():
        _challenges.pop(challenge_token, None)
        raise ValueError("登录会话已过期，请重新登录")
    return ctx


def _consume_challenge(challenge_token: str) -> None:
    """消耗掉中间态（成功或彻底失败后调用）。"""
    _challenges.pop(challenge_token, None)


# ── 登录状态机 ───────────────────────────────────────────────────


async def login(
    db: aiosqlite.Connection,
    username: str,
    password: str,
    session_id: str,
    requested_ttl_seconds: int | None = None,
    client_ip: str = "unknown",
) -> dict:
    """
    登录第一步：校验用户名密码。

    返回三种结果之一（由 `status` 字段区分）：
      - `ok`：直接拿到令牌（未启用 TOTP）
      - `totp_required`：需要输入 6 位验证码
      - `totp_setup_required`：需要先完成 TOTP 配置（管理员强制或用户已开启但未配置）

    :param db: 数据库连接
    :param username: 用户名
    :param password: 明文密码
    :param session_id: 当前密钥交换会话 ID
    :param requested_ttl_seconds: 请求的 Access Token TTL（≤1h）
    :param client_ip: 客户端 IP（限流用）
    :returns: 登录结果字典
    :raises ValueError: 凭据错误 / 账号禁用 / 被限流
    """
    normalized = username.strip().lower()
    rate_limiter.check_login_allowed(normalized, client_ip)

    user = await user_repository.find_by_username(db, username.strip())

    # ── 时序侧信道消除 ──
    # 用户不存在时也执行一次 bcrypt，让失败耗时与「存在但密码错」一致。
    # 实测差异：不处理时 0ms vs 392ms，足以枚举出哪些用户名存在。
    if not user:
        bcrypt.checkpw(password.encode(), _DUMMY_HASH.encode())
        rate_limiter.record_login_failure(normalized, client_ip)
        raise ValueError("用户名或密码错误")

    # 「已软删除的账号绝不允许登录」——即使将来查询口径变化也不会漏
    if user["deleted_at"]:
        bcrypt.checkpw(password.encode(), _DUMMY_HASH.encode())
        rate_limiter.record_login_failure(normalized, client_ip)
        raise ValueError("用户名或密码错误")

    if not bcrypt.checkpw(password.encode(), user["password_hash"].encode()):
        rate_limiter.record_login_failure(normalized, client_ip)
        raise ValueError("用户名或密码错误")

    # 密码正确后才检查启用状态 —— 顺序很重要：
    # 先判禁用会让攻击者在密码错误时也能区分「禁用账号」与「不存在账号」。
    if not user["enabled"]:
        raise ValueError("账号已被禁用")

    rate_limiter.record_login_success(normalized)

    totp_enabled, totp_required = _totp_state(user)

    # 分支 A：已被要求启用 TOTP 但尚未配置 → 引导配置
    if totp_required and not totp_enabled:
        secret = totp.generate_secret()
        challenge_token, _ctx = _new_challenge(
            "totp_setup", user, pending_secret=secret
        )
        return {
            "status": "totp_setup_required",
            "challenge_token": challenge_token,
            "secret_base32": secret,
            "provisioning_uri": totp.provisioning_uri(secret, user["username"]),
            "expires_in": TOTP_CHALLENGE_TTL_SECONDS,
            "message": "管理员要求启用两步验证，请先完成配置",
        }

    # 分支 B：已启用 TOTP → 要求验证码
    if totp_enabled:
        challenge_token, _ctx = _new_challenge("totp_verify", user)
        return {
            "status": "totp_required",
            "challenge_token": challenge_token,
            "expires_in": TOTP_CHALLENGE_TTL_SECONDS,
            "message": "请输入两步验证码",
        }

    # 分支 C：无需 TOTP → 直接签发令牌
    return await _complete_login(
        db, user, session_id, requested_ttl_seconds, client_ip
    )


async def _complete_login(
    db: aiosqlite.Connection,
    user_row,
    session_id: str,
    requested_ttl_seconds: int | None,
    client_ip: str,
) -> dict:
    """
    完成登录：签发 Access Token + Refresh Token，记录会话。

    :param db: 数据库连接
    :param user_row: users 表行
    :param session_id: 会话 ID
    :param requested_ttl_seconds: Access Token TTL
    :param client_ip: 客户端 IP（仅日志用）
    :returns: 登录成功响应
    """
    access_token, effective_ttl = await _issue_access_token(
        db, user_row, requested_ttl_seconds
    )
    refresh_token = await _issue_refresh_token(
        db, user_row["id"], session_id
    )
    token_hash = _hash_token(access_token)
    expires_at = (
        datetime.now(timezone.utc) + timedelta(hours=SESSION_EXPIRE_HOURS)
    ).isoformat()
    await session_repository.revoke(db, session_id)
    await session_repository.create(
        db, user_row["id"], session_id, token_hash, expires_at
    )
    logger.info(
        "用户登录成功: %s（Access TTL=%ds，ip=%s）",
        user_row["username"], effective_ttl, client_ip,
    )
    return {
        "status": "ok",
        "token": access_token,
        "refresh_token": refresh_token,
        "role": user_row["role"],
        "username": user_row["username"],
        "user_id": user_row["id"],
        "expires_in": effective_ttl,
    }


async def verify_totp_login(
    db: aiosqlite.Connection,
    challenge_token: str,
    code: str,
    session_id: str,
    requested_ttl_seconds: int | None = None,
    client_ip: str = "unknown",
) -> dict:
    """
    登录第二步：校验 TOTP 验证码，成功后签发正式令牌。

    :param db: 数据库连接
    :param challenge_token: 登录第一步返回的中间态令牌
    :param code: 6 位验证码（或恢复码）
    :param session_id: 会话 ID
    :param requested_ttl_seconds: Access Token TTL
    :param client_ip: 客户端 IP
    :returns: 登录成功响应
    :raises ValueError: 验证码错误 / 中间态失效 / 尝试次数超限
    """
    ctx = _get_challenge(challenge_token)
    if ctx["state"] != "totp_verify":
        raise ValueError("当前登录步骤不允许验证两步验证码")

    # ── 必须限流（S-4 缺陷）──
    # 原实现只靠「单个 challenge 3 次失败即销毁」保护，但攻击者可以
    # **重新提交用户名密码拿一个新 challenge**，于是 3 次上限被无限重置。
    # 6 位码仅 100 万种，实测可无限尝试（36 次 0 限流）。
    # 这里复用登录的「用户名 + IP」双维度计数，使爆破速率受限。
    username_key = str(ctx.get("username", "")).strip().lower()
    # 用 **TOTP 专用**计数（与密码登录隔离）：
    # 密码登录成功会清 `record_login_success(username)`，若共用同一 key，
    # 攻击者每轮「重新密码登录拿 challenge」就会把自己的 TOTP 失败计数清掉。
    # 实测曾导致换 IP 后 45 次错误验证码 0 拦截。
    rate_limiter.check_totp_allowed(username_key, client_ip)

    user = await user_repository.find_by_id(db, ctx["user_id"])
    if not user or not user["enabled"] or user["deleted_at"]:
        _consume_challenge(challenge_token)
        raise ValueError("用户不存在或已被禁用")

    if not _totp_state(user)[0]:
        _consume_challenge(challenge_token)
        raise ValueError("该账号未启用两步验证，请重新登录")

    # 解密 TOTP 密钥（库里存的是 AES-GCM 包裹后的密文）
    try:
        secret = keyring_crypto.open_secret(user["totp_secret"], "totp")
    except ValueError:
        logger.error("用户 %s 的 TOTP 密钥无法解密", user["username"])
        _consume_challenge(challenge_token)
        raise ValueError("两步验证配置异常，请联系管理员重置")

    ok = totp.verify_code(secret, code)
    if not ok:
        ok = await _try_recovery_code(db, user, code)

    if not ok:
        ctx["attempts"] += 1
        # 计入「用户名 + IP」维度的失败次数（与密码登录共用同一个限流器，
        # 使「反复重新登录刷 challenge」无法绕过爆破上限）
        rate_limiter.record_totp_failure(username_key)
        if ctx["attempts"] >= TOTP_MAX_ATTEMPTS:
            _consume_challenge(challenge_token)
            logger.warning("用户 %s 连续 TOTP 验证失败，中间态已销毁", user["username"])
            raise ValueError("验证码错误次数过多，请重新登录")
        raise ValueError("验证码错误")

    _consume_challenge(challenge_token)
    rate_limiter.record_totp_success(username_key)
    return await _complete_login(
        db, user, session_id, requested_ttl_seconds, client_ip
    )


async def _try_recovery_code(
    db: aiosqlite.Connection, user_row, code: str
) -> bool:
    """
    尝试用恢复码登录（一次性，用后即作废）。

    :param db: 数据库连接
    :param user_row: users 表行
    :param code: 用户输入的恢复码
    :returns: 匹配成功返回 True
    """
    keys = user_row.keys()
    if "totp_recovery_hashes" not in keys or not user_row["totp_recovery_hashes"]:
        return False
    try:
        hashes = json.loads(user_row["totp_recovery_hashes"])
    except (TypeError, ValueError):
        return False
    if not isinstance(hashes, list):
        return False

    normalized = totp.normalize_recovery_code(code)
    target = hashlib.sha256(normalized.encode()).hexdigest()
    if target not in hashes:
        return False

    # 一次性：用过即从列表移除
    remaining = [h for h in hashes if h != target]
    await db.execute(
        "UPDATE users SET totp_recovery_hashes = ?, updated_at = ? WHERE id = ?",
        (json.dumps(remaining), datetime.now(timezone.utc).isoformat(), user_row["id"]),
    )
    await db.commit()
    logger.warning("用户 %s 使用恢复码登录（剩余 %d 个）",
                   user_row["username"], len(remaining))
    return True


async def confirm_totp_setup(
    db: aiosqlite.Connection,
    challenge_token: str,
    code: str,
    session_id: str,
    requested_ttl_seconds: int | None = None,
    client_ip: str = "unknown",
) -> dict:
    """
    完成 TOTP 配置：验证用户输入的验证码，落库密钥与恢复码，然后签发令牌。

    这是「开启了 TOTP 但未配置」分支的收尾步骤 —— 必须验证一次
    才能确认用户真的把密钥导入认证器了，否则会把自己锁在外面。

    :param db: 数据库连接
    :param challenge_token: 配置中间态令牌
    :param code: 用户输入的 6 位验证码
    :param session_id: 会话 ID
    :param requested_ttl_seconds: Access Token TTL
    :param client_ip: 客户端 IP
    :returns: 登录成功响应（额外含 recovery_codes，**只展示这一次**）
    :raises ValueError: 验证码错误 / 中间态失效
    """
    ctx = _get_challenge(challenge_token)
    if ctx["state"] != "totp_setup":
        raise ValueError("当前登录步骤不允许完成两步验证配置")

    secret = ctx.get("pending_secret")
    if not secret:
        _consume_challenge(challenge_token)
        raise ValueError("配置会话已失效，请重新登录")

    if not totp.verify_code(secret, code):
        ctx["attempts"] += 1
        if ctx["attempts"] >= TOTP_MAX_ATTEMPTS:
            _consume_challenge(challenge_token)
            raise ValueError("验证码错误次数过多，请重新登录")
        raise ValueError("验证码错误，请确认认证器已正确扫描")

    user = await user_repository.find_by_id(db, ctx["user_id"])
    if not user or not user["enabled"] or user["deleted_at"]:
        _consume_challenge(challenge_token)
        raise ValueError("用户不存在或已被禁用")

    # 包裹后落库（绝不明文存 TOTP secret）
    sealed = keyring_crypto.seal_secret(secret, "totp")
    recovery_codes = totp.generate_recovery_codes()
    recovery_hashes = [
        hashlib.sha256(totp.normalize_recovery_code(c).encode()).hexdigest()
        for c in recovery_codes
    ]
    await user_repository.update_totp_secret(
        db, user["id"], sealed, json.dumps(recovery_hashes)
    )
    # v1.12.0 审查 M11：登录期首次配置 TOTP 同样属于认证方式变更 ——
    # 在签发新令牌**之前**吊销该用户此前的全部令牌（新令牌随后按新 version 签发）。
    await user_repository.bump_token_version(db, user["id"])
    await refresh_token_repository.revoke_all_for_user(db, user["id"])
    await _close_remote_terminal_ws(int(user["id"]))
    _consume_challenge(challenge_token)

    # 重新读取用户行：token_version 已递增，新令牌必须携带新 version
    user = await user_repository.find_by_id(db, ctx["user_id"]) or user
    result = await _complete_login(
        db, user, session_id, requested_ttl_seconds, client_ip
    )
    result["recovery_codes"] = recovery_codes
    logger.info("用户 %s 已完成 TOTP 配置", user["username"])
    return result


async def renew_tokens(
    db: aiosqlite.Connection,
    refresh_token: str,
    session_id: str,
    client_ip: str = "unknown",
) -> dict:
    """
    用 refresh token 换一组新令牌（**一次性轮换**）。

    安全特性（RFC 6819 §5.2.2.3）：
      - 每个 refresh token 只能用一次；
      - 若检测到「已使用过的 token 再次出现」→ 判定令牌被盗，
        **吊销该用户全部 refresh token** 并要求重新登录。

    :param db: 数据库连接
    :param refresh_token: 明文 refresh token
    :param session_id: 当前会话 ID
    :param client_ip: 客户端 IP
    :returns: {"token": 新 access, "refresh_token": 新 refresh, "expires_in": int}
    :raises ValueError: 令牌无效 / 已使用（重放）/ 已吊销 / 已过期
    """
    if not refresh_token:
        raise ValueError("缺少刷新令牌")

    token_hash = _hash_token(refresh_token)
    row = await refresh_token_repository.find_by_hash(db, token_hash)
    if not row:
        raise ValueError("刷新令牌无效")

    now = datetime.now(timezone.utc)

    # ── 重放检测：已使用过的令牌再次出现 = 令牌可能已泄漏 ──
    if row["used_at"]:
        revoked = await refresh_token_repository.revoke_all_for_user(
            db, row["user_id"]
        )
        await user_repository.bump_token_version(db, row["user_id"])
        await _close_remote_terminal_ws(int(row["user_id"]))
        logger.warning(
            "检测到 refresh token 重放（user_id=%s），已吊销该用户 %d 个令牌",
            row["user_id"], revoked,
        )
        raise ValueError("检测到异常登录，请重新登录")

    if row["revoked_at"]:
        raise ValueError("刷新令牌已失效，请重新登录")

    # 过期判断（expires_at 是 ISO 字符串，统一按 UTC 比较）
    try:
        expires_at = datetime.fromisoformat(row["expires_at"])
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValueError("刷新令牌记录异常，请重新登录")
    if expires_at <= now:
        raise ValueError("刷新令牌已过期，请重新登录")

    user = await user_repository.find_by_id(db, row["user_id"])
    if not user or not user["enabled"] or user["deleted_at"]:
        await refresh_token_repository.revoke(db, row["id"])
        raise ValueError("用户不存在或已被禁用")

    # ── 一次性消费旧令牌（**必须原子**）──
    #
    # M-3 缺陷：原先是「先 `find_by_hash` 判 used_at=None → 业务校验 → `mark_used`」，
    # 检查与写入之间有窗口；实测两个并发续约请求都能通过检查，
    # 于是同一个一次性令牌被消费两次，重放检测失效。
    # 这里改为 CAS：单条 `UPDATE ... WHERE used_at IS NULL`，
    # rowcount==1 才说明本次抢到；否则说明已被并发请求消费 ——
    # 按**重放**处理（吊销该用户全部令牌），而不是静默放行。
    if not await refresh_token_repository.consume_atomically(db, row["id"]):
        revoked = await refresh_token_repository.revoke_all_for_user(
            db, row["user_id"]
        )
        await user_repository.bump_token_version(db, row["user_id"])
        await _close_remote_terminal_ws(int(row["user_id"]))
        logger.warning(
            "并发/重放消费 refresh token（user_id=%s），已吊销 %d 个令牌",
            row["user_id"], revoked,
        )
        raise ValueError("检测到异常登录，请重新登录")

    access_token, effective_ttl = await _issue_access_token(db, user, None)
    # 滚动续期：新 refresh token 同样签满 30 天（不缩短用户可用的会话窗口）。
    new_refresh = await _issue_refresh_token(db, user["id"], session_id)

    token_hash_new = _hash_token(access_token)
    session_expires = (
        datetime.now(timezone.utc) + timedelta(hours=SESSION_EXPIRE_HOURS)
    ).isoformat()
    await session_repository.revoke(db, session_id)
    await session_repository.create(
        db, user["id"], session_id, token_hash_new, session_expires
    )

    logger.info("令牌续约成功: %s（ip=%s）", user["username"], client_ip)
    return {
        "token": access_token,
        "refresh_token": new_refresh,
        "expires_in": effective_ttl,
    }


async def logout(
    db: aiosqlite.Connection, session_id: str, token: str = ""
) -> None:
    """
    登出：**吊销该用户全部令牌**（所有设备一并下线）+ 清理当前会话记录。

    ## 语义（v1.11.0 定案，与旧文档不同）

    本实现采用**「登出即全设备下线」**：

      - 递增 `users.token_version` → 该用户**已签发的全部 Access Token 立即失效**
      - `revoke_all_for_user` → 该用户**全部 Refresh Token 作废**，无法再续约

    **为什么选这个而不是「只退当前设备」**：无状态 JWT 无法单独吊销某一个
    access token（除非维护每令牌黑名单）。而「只清当前会话记录」在旧实现里
    等于**什么都没做**（`sessions` 表不参与鉴权），登出后令牌照样有效 ——
    那是个真实漏洞（审查 S-2）。宁可「登出得干净一点」，也不能留一个
    「点了退出但还能用」的假登出。

    ⚠ 早期 docstring 写的是「仅清理当前会话、不踢其他设备」，
    与本实现**相反**，已修正。设计文档 §6 同步更新。

    重要时序约束：**不能在这里立即删除内存会话密钥**。
    控制器需要在返回前用该密钥加密响应体（`encrypt_response`），
    若先删密钥会导致「登出成功但响应 401」——
    调用方拿不到确认，误以为登出失败。
    因此本函数只吊销数据库会话记录；内存密钥由
    `remove_session_key()` 在控制器发送响应后调用。

    :param db: 数据库连接
    :param session_id: 当前会话 ID
    :param token: 当前 access token（可选，用于定位会话记录）
    """
    if session_id:
        await session_repository.revoke(db, session_id)

    # ── 必须让**已签发的 access token 立即失效** ──
    #
    # 历史缺陷（S-2）：原实现只 revoke sessions 表，但 `sessions` **不参与鉴权**
    # （`get_current_user` 只查 users），所以登出对 access token 毫无影响。
    # 之前「登出后 401」的假象来自中间件（session_key 被删），
    # 攻击者拿旧 token 重新做一次密钥交换即可绕过。
    #
    # 正确做法：从 token 解析出 user_id 并递增 token_version（无状态吊销），
    # 同时吊销该用户全部 refresh token，确保**无法续约**。
    user_id = None
    if token:
        try:
            payload = verify_token(token)
            user_id = int(payload["sub"])
        except Exception:  # noqa: BLE001
            user_id = None
    if user_id is not None:
        await user_repository.bump_token_version(db, user_id)
        await refresh_token_repository.revoke_all_for_user(db, user_id)
        await _close_remote_terminal_ws(user_id)

    logger.info("用户登出（已吊销令牌），session_id=%s", session_id)


async def _close_remote_terminal_ws(user_id: int) -> None:
    """
    吊销令牌时一并关闭该用户的远控 WS 长连接（v1.12.0 审查 S3）。

    认证吊销必须覆盖长连接：否则登出/改密/TOTP 变更后，已建立的
    远程终端 WebSocket 仍可继续收发帧。
    """
    try:
        from src.services import remote_terminal_service as _relay

        await _relay.close_user_connections(int(user_id))
    except Exception as exc:  # noqa: BLE001 - 清理失败不影响令牌吊销
        logger.debug("关闭远控 WS 连接失败: %s", type(exc).__name__)


async def get_current_user(db: aiosqlite.Connection, token: str) -> dict:
    """
    从 JWT 解析并验证当前用户（含 `token_version` 校验）。

    :param db: 数据库连接
    :param token: JWT 令牌
    :returns: {"id", "username", "role"}
    :raises ValueError: 令牌无效/过期/已吊销，或用户不存在/禁用
    """
    try:
        payload = verify_token(token)
    except Exception:
        raise ValueError("令牌无效或已过期")

    user_id = int(payload["sub"])
    user = await user_repository.find_by_id(db, user_id)
    if not user or user["enabled"] == 0 or user["deleted_at"]:
        raise ValueError("用户不存在或已被禁用")

    # token_version 校验：改密码 / 踢人 / 禁用后，旧令牌立即失效
    keys = user.keys()
    current_version = user["token_version"] if "token_version" in keys else 0

    # ⚠ 缺少 `ver` 声明 = 认证体系 v2.0 之前签发的历史令牌，**一律拒绝**。
    # 不要用 `payload.get("ver", 0)` 兜底为 0 —— 那会让「无 ver 的旧令牌」
    # 与「token_version=0 的正常令牌」等价，等于给历史令牌开后门。
    # 正常情况下这些令牌已因签名密钥变更而失效，但显式拒绝不依赖该隐式假设。
    if "ver" not in payload:
        raise ValueError("登录状态已失效，请重新登录")

    token_version = int(payload.get("ver", 0))
    if int(current_version or 0) != token_version:
        raise ValueError("登录状态已失效，请重新登录")

    return {"id": user["id"], "username": user["username"], "role": user["role"]}


async def reset_for_tests() -> None:
    """清空内存会话与中间态（仅测试用）。"""
    _session_store.clear()
    _challenges.clear()
    rate_limiter.reset_for_tests()


# ── 认证体系 v2.0：客户端本地配置加密（DEK 分发）──────────────────────


async def get_dek_package(
    db: aiosqlite.Connection, user_id: int
) -> dict:
    """
    获取用户的 DEK 包裹值（客户端用来解密本地配置文件）。

    安全模型（KEK/DEK 信封）：
      - **DEK 由客户端生成**，服务端从不持有明文 DEK。
      - 服务端只存 `MK(DEK)`（主密钥包裹值），所以**数据库泄漏 ≠ DEK 泄漏**
        —— 攻击者还需要主密钥文件才能解开。
      - 客户端把 DEK 存进操作系统密钥库（Windows DPAPI / macOS Keychain /
        Linux Secret Service），磁盘上只有 `DEK(配置文件)` 密文。
      - 结果：单独拿到磁盘文件无法解密；单独拿到数据库也无法解密。

    ⚠ **下发内容说明（易错点）**：
      服务端存的是 `MK(DEK)`，客户端**没有 MK，解不开它**。
      因此本接口在返回前用 MK **解包**，把**明文 DEK** 放进
      `dek` 字段下发 —— 该响应本身就走在 ECDH+ChaCha20 加密通道里，
      明文 DEK 不会以明文出现在网络上。
      不要为了"看起来更安全"改成下发 `wrapped_dek`：那样客户端拿到的是
      一坨自己解不开的密文，换设备恢复功能会**静默失效**。

    :param db: 数据库连接
    :param user_id: 当前登录用户
    :returns: {"has_dek": bool, "dek": str|None}（`dek` 为 Base64 明文 DEK）
    """
    wrapped = await user_repository.get_wrapped_dek(db, user_id)
    if not wrapped:
        return {"has_dek": False, "dek": None}

    try:
        dek_b64 = keyring_crypto.unwrap_dek(wrapped, user_id)
    except ValueError:
        # 主密钥换过 / 密文损坏。
        #
        # ⚠ 不要静默伪装成「未初始化」：那会让客户端以为可以安全地生成新 DEK
        # 并覆盖，从而**永久丢失**旧 DEK —— 旧配置再也解不开（M-1 缺陷）。
        # 这里显式告警 + 返回错误标记，由客户端决定是否让用户确认重置。
        logger.error(
            "用户 %d 的 DEK 无法解包（主密钥可能已更换）；"
            "本地加密配置将无法解密，需用户确认后重置", user_id,
        )
        return {"has_dek": True, "dek": None, "decrypt_failed": True}

    return {"has_dek": True, "dek": dek_b64}


async def set_dek_package(
    db: aiosqlite.Connection, user_id: int, dek_b64: str
) -> dict:
    """
    保存客户端上传的 DEK（服务端用主密钥包裹后存储）。

    :param db: 数据库连接
    :param user_id: 当前登录用户
    :param dek_b64: 客户端生成的 DEK（Base64，32 字节）
    :returns: {"ok": True}
    :raises ValueError: DEK 格式非法
    """
    import base64 as _b64

    # 校验：必须是合法的 32 字节 Base64（AES-256 密钥长度）
    try:
        raw = _b64.b64decode(dek_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("DEK 格式非法（必须是 Base64）") from exc
    if len(raw) != 32:
        raise ValueError("DEK 长度非法（必须为 32 字节）")

    wrapped = keyring_crypto.wrap_dek(dek_b64, user_id)
    await user_repository.save_wrapped_dek(db, user_id, wrapped)
    logger.info("用户 DEK 已保存: user_id=%d", user_id)
    return {"ok": True}


async def clear_dek_package(
    db: aiosqlite.Connection, user_id: int
) -> dict:
    """
    清除用户的 DEK（用于「重置本地加密」场景）。

    注意：清除后**客户端本地配置文件将无法解密**，属于破坏性操作，
    调用方必须让用户明确确认。

    :param db: 数据库连接
    :param user_id: 当前登录用户
    :returns: {"ok": True}
    """
    await user_repository.save_wrapped_dek(db, user_id, "")
    logger.info("用户 DEK 已清除: user_id=%d", user_id)
    return {"ok": True}
