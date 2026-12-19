"""
用户管理业务逻辑层

处理普通用户的创建、密码修改、启用/禁用、删除操作。
管理员账号受保护，不可被删除或禁用。
"""

import bcrypt
import aiosqlite

from src.repositories import refresh_token_repository, user_repository
from src.utils.logger import get_logger
from src.utils.password_policy import validate_password

logger = get_logger(__name__)


async def _close_remote_terminal_ws(user_id: int) -> None:
    """吊销令牌时一并关闭该用户的远控 WS 长连接（v1.12.0 审查 S3）"""
    try:
        from src.services import remote_terminal_service as _relay

        await _relay.close_user_connections(int(user_id))
    except Exception as exc:  # noqa: BLE001
        logger.debug("关闭远控 WS 连接失败: %s", type(exc).__name__)


async def list_users(db: aiosqlite.Connection) -> list[dict]:
    """
    获取所有用户列表（不含密码哈希），并随列表返回每个用户的 TOTP 状态。

    TOTP 字段随列表一次返回（v1.11.2 设计 §2.1）：管理端「用户管理」页要展示
    「已启用 / 未启用 / 强制启用」，若逐行再调 `get_totp_status` 就是 N+1 次查询。

    口径与 `get_totp_status` 保持一致：
      - `totp_required` 对**管理员账号恒为 True**（管理员恒强制，库里不单独置位）；
      - 普通用户取库值。
    客户端列表会过滤掉管理员行（`role !== 'admin'`），这里仍按真实数据返回。

    老库兼容：`totp_*` 列是 `init_db()` 用 `ALTER TABLE ADD COLUMN` 后补的，
    尚未迁移的目标库里行对象没有这些键。因此用 `r.keys()` 判断列是否存在，
    缺失时按「未启用 / 未强制 / 无配置时间」兜底，**列表接口不因缺列 500**
    （与 `reset_totp` / `get_totp_status` 的写法同源）。

    :param db: 数据库连接
    :returns: 用户信息列表，每项含 id、username、role、enabled、created_at、
        totp_enabled、totp_required、totp_confirmed_at
    """
    rows = await user_repository.list_all(db)
    users: list[dict] = []
    for r in rows:
        keys = r.keys()
        # 老库缺列兜底：列不存在时按"未配置"的默认值返回，不能让整张列表失败。
        totp_enabled = bool(r["totp_enabled"]) if "totp_enabled" in keys else False
        totp_required = bool(r["totp_required"]) if "totp_required" in keys else False
        totp_confirmed_at = r["totp_confirmed_at"] if "totp_confirmed_at" in keys else None
        users.append(
            {
                "id": r["id"],
                "username": r["username"],
                "role": r["role"],
                "enabled": bool(r["enabled"]),
                "created_at": r["created_at"],
                # 管理员恒强制两步验证（与 get_totp_status 口径一致）
                "totp_enabled": totp_enabled,
                "totp_required": totp_required or r["role"] == "admin",
                "totp_confirmed_at": totp_confirmed_at,
            }
        )
    return users


async def create_user(db: aiosqlite.Connection, username: str, password: str) -> int:
    """
    创建普通用户账号，密码使用 bcrypt 哈希存储。

    用户名唯一性口径（v1.5.0）：**只对活跃账号唯一**。
    `users.username` 是普通索引，另有部分唯一索引
    `users_username_active_uidx ... WHERE deleted_at IS NULL` 兜底。
    因此被软删除的历史行不占用用户名 —— 删掉账号后可以用同名重建，
    这是用户反馈「账号删除后添加相同账号会报错」的修复点。

    :param db: 数据库连接
    :param username: 用户名（活跃账号内唯一）
    :param password: 明文密码
    :returns: 新用户的主键 ID
    :raises ValueError: 用户名已存在（仅指活跃账号）
    """
    # 只对**活跃**账号查重：`users.username` 已改为普通索引 +
    # 「活跃行唯一」的部分唯一索引（v1.5.0），被软删除的历史行不再占用用户名，
    # 管理员删了账号可以用同名重建。
    existing = await user_repository.find_by_username(db, username)
    if existing:
        # 文案面向界面展示：明确指出是"已经被占用的活跃账号"，
        # 而不是数据库术语（前端会把它原样弹给用户）。
        raise ValueError(f"用户名「{username}」已存在，请换一个")
    # 密码强度校验（不合规抛 ValueError，消息可直接展示给用户）
    validate_password(password, username=username)
    password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    user_id = await user_repository.create(db, username, password_hash, role="user")
    logger.info("普通用户已创建: %s", username)
    return user_id


async def update_password(
    db: aiosqlite.Connection, user_id: int, new_password: str
) -> None:
    """
    修改指定用户的密码。

    口径（v1.11.2 审查 M-7）：管理员**不能通过本接口改另一个管理员的密码** ——
    否则任一管理员可静默接管他人账号，而 `set_enabled` / `delete_user` 早已禁止
    操作管理员，三者必须对称。管理员改**自己**的密码走 `/users/me/password`（验原密码）。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :param new_password: 新明文密码，内部重新 bcrypt 哈希
    :raises ValueError: 用户不存在 / 目标为管理员账号 / 密码不合规
    """
    user = await user_repository.find_by_id(db, user_id)
    if not user:
        raise ValueError("用户不存在")
    if user["role"] == "admin":
        raise ValueError("不能修改管理员账号的密码；请由该管理员本人自助修改")
    validate_password(new_password, username=user["username"])
    password_hash = bcrypt.hashpw(new_password.encode(), bcrypt.gensalt()).decode()
    await user_repository.update_password(db, user_id, password_hash)
    # 安全要求：改密码后该用户**所有已登录设备**必须重新登录。
    # 手段 = 递增 token_version（让全部 Access Token 失效）+ 吊销全部 refresh token。
    await user_repository.bump_token_version(db, user_id)
    await refresh_token_repository.revoke_all_for_user(db, user_id)
    await _close_remote_terminal_ws(user_id)
    logger.info("用户密码已更新并吊销全部令牌: id=%d", user_id)


async def set_enabled(
    db: aiosqlite.Connection, user_id: int, enabled: bool
) -> None:
    """
    启用或禁用用户账号（管理员账号不可操作）。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :param enabled: True 启用，False 禁用
    :raises ValueError: 用户不存在或目标为管理员账号
    """
    user = await user_repository.find_by_id(db, user_id)
    if not user:
        raise ValueError("用户不存在")
    if user["role"] == "admin":
        raise ValueError("不能禁用管理员账号")
    await user_repository.update_enabled(db, user_id, enabled)
    if not enabled:
        # 禁用即刻生效：递增 token_version + 吊销 refresh token，
        # 否则该用户手里的旧令牌会一直有效到自然过期（最长 1 小时）。
        await user_repository.bump_token_version(db, user_id)
        await refresh_token_repository.revoke_all_for_user(db, user_id)
        await _close_remote_terminal_ws(user_id)
        logger.info("用户已禁用并吊销全部令牌: id=%d", user_id)


async def delete_user(db: aiosqlite.Connection, user_id: int) -> None:
    """
    软删除用户账号（管理员账号不可删除）。

    保留软删除以遵守 AGENTS.md §5.2「必备字段 deleted_at（软删除）」。
    副作用：`users.username` 是全局唯一约束、不区分是否删除，所以该用户名会
    被历史行占用、无法再次创建 —— 这一点由 `create_user` 给出明确提示。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :raises ValueError: 用户不存在或目标为管理员账号
    """
    user = await user_repository.find_by_id(db, user_id)
    if not user:
        raise ValueError("用户不存在")
    if user["role"] == "admin":
        raise ValueError("不能删除管理员账号")
    await user_repository.soft_delete(db, user_id)
    await user_repository.bump_token_version(db, user_id)
    await refresh_token_repository.revoke_all_for_user(db, user_id)
    await _close_remote_terminal_ws(user_id)
    logger.info("用户已删除并吊销全部令牌: id=%d", user_id)


# ── 认证体系 v2.0（v1.11.0）：TOTP 管理与自助改密 ────────────────────


async def reset_totp(
    db: aiosqlite.Connection, user_id: int, *, allow_admin_target: bool = False
) -> dict:
    """
    重置指定用户的 TOTP 配置（管理员对普通用户 / 用户对自身）。

    口径（v1.11.2 审查 M-7）：默认**拒绝目标为管理员** —— 否则任一管理员可清掉
    另一管理员的 TOTP，配合已知密码即可绕过两步验证。管理员重置**自己**时由
    自助接口传 `allow_admin_target=True`（且必须先验当前密码）。

    重置后：
      - `totp_secret` / 恢复码清空，`totp_enabled` 置 0；
      - `totp_required` **保持不变** —— 若原本被强制开启，
        用户下次登录会重新进入「引导配置」流程，而不是直接放行；
      - 递增 `token_version` 并吊销 refresh token，强制该用户重新登录，
        因为重置 TOTP 属于安全事件（通常是「手机丢了」）。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :returns: {"username": str, "was_enabled": bool, "still_required": bool}
    :raises ValueError: 用户不存在
    """
    user = await user_repository.find_by_id(db, user_id)
    if not user:
        raise ValueError("用户不存在")
    if user["role"] == "admin" and not allow_admin_target:
        raise ValueError("不能重置其他管理员的两次验证；请由该管理员本人自助重置")
    keys = user.keys()
    was_enabled = bool(user["totp_enabled"]) if "totp_enabled" in keys else False
    still_required = bool(user["totp_required"]) if "totp_required" in keys else False

    await user_repository.clear_totp(db, user_id)
    await user_repository.bump_token_version(db, user_id)
    await refresh_token_repository.revoke_all_for_user(db, user_id)
    await _close_remote_terminal_ws(user_id)
    logger.info(
        "已重置用户 TOTP: id=%d（原状态 enabled=%s, required=%s）",
        user_id, was_enabled, still_required,
    )
    return {
        "username": user["username"],
        "was_enabled": was_enabled,
        "still_required": still_required,
    }


async def set_totp_required(
    db: aiosqlite.Connection, user_id: int, required: bool
) -> None:
    """
    设置「是否强制该用户启用 TOTP」（管理员开关）。

    注意：**管理员账号永远强制**，不通过本函数控制（见 `auth_service.login`：
    管理员的 `totp_required` 恒视作 1）。本函数仅对普通用户有意义。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :param required: True 强制启用
    :raises ValueError: 用户不存在，或目标为管理员（管理员恒强制，无需设置）
    """
    user = await user_repository.find_by_id(db, user_id)
    if not user:
        raise ValueError("用户不存在")
    if user["role"] == "admin":
        raise ValueError("管理员账号始终强制两步验证，无需单独设置")
    await user_repository.set_totp_required(db, user_id, required)
    logger.info("设置用户 TOTP 强制开关: id=%d required=%s", user_id, required)


async def change_own_password(
    db: aiosqlite.Connection,
    user_id: int,
    old_password: str,
    new_password: str,
) -> None:
    """
    自助修改密码（**管理员与普通用户都可用**）。

    为什么需要验证旧密码：防止「会话被劫持后攻击者直接改密锁死账号」。
    这是自助改密接口的必须环节，管理员改**他人**密码时才不需要旧密码。

    改密后递增 `token_version` 并吊销全部 refresh token —— 所有设备重新登录。

    :param db: 数据库连接
    :param user_id: 当前登录用户 ID
    :param old_password: 原密码（必须校验）
    :param new_password: 新密码（受强度策略约束）
    :raises ValueError: 用户不存在 / 原密码错误 / 新密码不合规 / 新旧相同
    """
    user = await user_repository.find_by_id(db, user_id)
    if not user:
        raise ValueError("用户不存在")
    if not bcrypt.checkpw(old_password.encode(), user["password_hash"].encode()):
        raise ValueError("原密码错误")
    if old_password == new_password:
        raise ValueError("新密码不能与原密码相同")
    validate_password(new_password, username=user["username"])

    password_hash = bcrypt.hashpw(new_password.encode(), bcrypt.gensalt()).decode()
    await user_repository.update_password(db, user_id, password_hash)
    await user_repository.bump_token_version(db, user_id)
    await refresh_token_repository.revoke_all_for_user(db, user_id)
    await _close_remote_terminal_ws(user_id)
    logger.info("用户自助修改密码成功并吊销全部令牌: id=%d", user_id)


async def get_totp_status(db: aiosqlite.Connection, user_id: int) -> dict:
    """
    查询某用户的 TOTP 状态（供管理端与「我的账号」页展示）。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :returns: {"enabled": bool, "required": bool, "confirmed_at": str|None}
    :raises ValueError: 用户不存在
    """
    user = await user_repository.find_by_id(db, user_id)
    if not user:
        raise ValueError("用户不存在")
    keys = user.keys()

    def _get(name, default=None):
        return user[name] if name in keys else default

    return {
        "enabled": bool(_get("totp_enabled", 0)),
        "required": bool(_get("totp_required", 0)) or user["role"] == "admin",
        "confirmed_at": _get("totp_confirmed_at"),
    }


async def begin_totp_setup(db: aiosqlite.Connection, user_id: int) -> dict:
    """
    为已登录用户发起 TOTP 配置（**自助开启**，或管理员重置后重新配置）。

    与登录时的「引导配置」区别：这条路径用户已经持有有效令牌，
    由「我的账号 → 开启两步验证」触发。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :returns: {"secret_base32", "provisioning_uri", "challenge_token", "expires_in"}
    :raises ValueError: 用户不存在 / 已启用
    """
    from src.config.settings import TOTP_CHALLENGE_TTL_SECONDS
    from src.services import auth_service
    from src.utils import totp

    user = await user_repository.find_by_id(db, user_id)
    if not user:
        raise ValueError("用户不存在")
    keys = user.keys()
    if "totp_enabled" in keys and user["totp_enabled"]:
        raise ValueError("两步验证已启用，如需变更请先重置")

    secret = totp.generate_secret()
    challenge_token, _ctx = auth_service._new_challenge(
        "totp_setup", user, pending_secret=secret
    )
    return {
        "secret_base32": secret,
        "provisioning_uri": totp.provisioning_uri(secret, user["username"]),
        "challenge_token": challenge_token,
        "expires_in": TOTP_CHALLENGE_TTL_SECONDS,
    }


async def confirm_totp_for_logged_in_user(
    db: aiosqlite.Connection,
    user_id: int,
    challenge_token: str,
    code: str,
) -> list[str]:
    """
    已登录用户确认 TOTP 配置（验证一次验证码后落库）。

    :param db: 数据库连接
    :param user_id: 当前登录用户 ID
    :param challenge_token: `begin_totp_setup` 返回的中间态令牌
    :param code: 6 位验证码
    :returns: 恢复码列表（**只在此时展示一次**）
    :raises ValueError: 中间态无效 / 归属不符 / 验证码错误
    """
    import hashlib
    import json

    from src.services import auth_service
    from src.utils import keyring_crypto, totp

    ctx = auth_service._get_challenge(challenge_token)
    if ctx["state"] != "totp_setup":
        raise ValueError("当前状态不允许完成两步验证配置")
    if int(ctx["user_id"]) != int(user_id):
        raise ValueError("配置会话与当前用户不匹配")

    secret = ctx.get("pending_secret")
    if not secret:
        auth_service._consume_challenge(challenge_token)
        raise ValueError("配置会话已失效，请重新发起")

    if not totp.verify_code(secret, code):
        ctx["attempts"] += 1
        if ctx["attempts"] >= 3:
            auth_service._consume_challenge(challenge_token)
            raise ValueError("验证码错误次数过多，请重新发起配置")
        raise ValueError("验证码错误，请确认认证器已正确扫描")

    sealed = keyring_crypto.seal_secret(secret, "totp")
    recovery_codes = totp.generate_recovery_codes()
    hashes = [
        hashlib.sha256(totp.normalize_recovery_code(c).encode()).hexdigest()
        for c in recovery_codes
    ]
    await user_repository.update_totp_secret(db, user_id, sealed, json.dumps(hashes))
    # v1.12.0：认证方式变更（开启 TOTP）属于安全事件 —— 与改密 / 重置 TOTP 一致，
    # 递增 token_version 并吊销全部 refresh token，全部设备必须重新登录。
    await user_repository.bump_token_version(db, user_id)
    await refresh_token_repository.revoke_all_for_user(db, user_id)
    await _close_remote_terminal_ws(user_id)
    auth_service._consume_challenge(challenge_token)
    logger.info("用户已自助启用 TOTP 并吊销全部令牌: id=%d", user_id)
    return recovery_codes
