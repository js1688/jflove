"""
用户数据访问层

负责 users 表的所有 CRUD 操作，包含软删除支持。
"""

from datetime import datetime, timezone
import aiosqlite


def _now() -> str:
    """返回当前 UTC 时间的 ISO 格式字符串。"""
    return datetime.now(timezone.utc).isoformat()


async def find_by_username(db: aiosqlite.Connection, username: str) -> aiosqlite.Row | None:
    """
    按用户名查询**活跃**用户（已软删除的历史行不算"存在"）。

    v1.5.0：`users.username` 的列级 UNIQUE 已移除，改为
    「普通索引 + 活跃行部分唯一索引」。因此本函数在活跃行里最多命中一条，
    可以安全地用于登录与查重；被软删除的同名历史行不会干扰。

    调用方若需要"含历史行"的判定，请勿改这里 —— 那样会让登录出现歧义。
    """
    async with db.execute(
        "SELECT * FROM users WHERE username = ? AND deleted_at IS NULL", (username,)
    ) as cur:
        return await cur.fetchone()


async def find_by_id(db: aiosqlite.Connection, user_id: int) -> aiosqlite.Row | None:
    """
    按主键查询未删除用户。

    :param db: 数据库连接
    :param user_id: 用户 ID
    :returns: 用户行数据，不存在则返回 None
    """
    async with db.execute(
        "SELECT * FROM users WHERE id = ? AND deleted_at IS NULL", (user_id,)
    ) as cur:
        return await cur.fetchone()


async def count_admins(db: aiosqlite.Connection) -> int:
    """
    统计未删除的管理员数量，用于判断是否已初始化管理员账号。

    :param db: 数据库连接
    :returns: 管理员数量
    """
    async with db.execute(
        "SELECT COUNT(*) FROM users WHERE role = 'admin' AND deleted_at IS NULL"
    ) as cur:
        row = await cur.fetchone()
        return row[0]


async def create(
    db: aiosqlite.Connection,
    username: str,
    password_hash: str,
    role: str = "user",
) -> int:
    """
    创建新用户。

    :param db: 数据库连接
    :param username: 用户名（唯一）
    :param password_hash: bcrypt 密码哈希
    :param role: 角色，admin 或 user，默认 user
    :returns: 新用户的自增主键 ID
    """
    now = _now()
    async with db.execute(
        "INSERT INTO users (username, password_hash, role, enabled, created_at, updated_at)"
        " VALUES (?, ?, ?, 1, ?, ?)",
        (username, password_hash, role, now, now),
    ) as cur:
        await db.commit()
        return cur.lastrowid


async def list_all(db: aiosqlite.Connection) -> list[aiosqlite.Row]:
    """
    查询所有未删除用户，按创建时间升序排列。

    :param db: 数据库连接
    :returns: 用户行列表
    """
    async with db.execute(
        "SELECT * FROM users WHERE deleted_at IS NULL ORDER BY created_at"
    ) as cur:
        return await cur.fetchall()


async def update_password(db: aiosqlite.Connection, user_id: int, password_hash: str) -> None:
    """
    更新用户密码哈希。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :param password_hash: 新的 bcrypt 密码哈希
    """
    await db.execute(
        "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
        (password_hash, _now(), user_id),
    )
    await db.commit()


async def update_enabled(db: aiosqlite.Connection, user_id: int, enabled: bool) -> None:
    """
    更新用户启用/禁用状态。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :param enabled: True 启用，False 禁用
    """
    await db.execute(
        "UPDATE users SET enabled = ?, updated_at = ? WHERE id = ?",
        (1 if enabled else 0, _now(), user_id),
    )
    await db.commit()


async def soft_delete(db: aiosqlite.Connection, user_id: int) -> None:
    """
    软删除用户，设置 deleted_at 时间戳（遵守 AGENTS.md §5.2 的软删除约定）。

    历史行会保留，但**不再占用用户名**：`users.username` 已去掉列级 UNIQUE，
    唯一性由「活跃行部分唯一索引」保证（只对 `deleted_at IS NULL` 生效），
    因此删除后可以用同名重建。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    """
    await db.execute(
        "UPDATE users SET deleted_at = ?, updated_at = ? WHERE id = ?",
        (_now(), _now(), user_id),
    )
    await db.commit()


async def update_notes_disk_id(
    db: aiosqlite.Connection, user_id: int, disk_id: int | None
) -> None:
    """
    更新用户的笔记存储磁盘配置（仅磁盘 ID，保持 path 不变）。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :param disk_id: 虚拟磁盘 ID，None 表示清除配置
    """
    await db.execute(
        "UPDATE users SET notes_disk_id = ?, updated_at = ? WHERE id = ?",
        (disk_id, _now(), user_id),
    )
    await db.commit()


async def update_notes_config(
    db: aiosqlite.Connection,
    user_id: int,
    disk_id: int | None,
    notes_path: str = "",
) -> None:
    """
    更新用户的笔记存储磁盘 ID 和子目录路径。

    :param db: 数据库连接
    :param user_id: 目标用户 ID
    :param disk_id: 虚拟磁盘 ID，None 表示清除配置
    :param notes_path: 磁盘内的子目录相对路径，空字符串表示磁盘根目录
    """
    await db.execute(
        "UPDATE users SET notes_disk_id = ?, notes_path = ?, updated_at = ? WHERE id = ?",
        (disk_id, notes_path.strip("/") if notes_path else "", _now(), user_id),
    )
    await db.commit()


# ── 认证体系 v2.0（v1.11.0）：token 吊销与 TOTP ─────────────────────


async def bump_token_version(db: aiosqlite.Connection, user_id: int) -> int:
    """
    递增用户的 `token_version`，使该用户**已签发的全部 Access Token 立即失效**。

    这是无状态 JWT 的标准吊销手段：令牌里的 `ver` 与库里的值不匹配即拒绝。
    适用范围：改密码 / 管理员踢人 / 禁用账号 / 重置 TOTP。

    :param db: 数据库连接
    :param user_id: 目标用户
    :returns: 递增后的新版本号（用户不存在返回 -1）
    """
    await db.execute(
        "UPDATE users SET token_version = token_version + 1, updated_at = ?"
        " WHERE id = ?",
        (_now(), user_id),
    )
    await db.commit()
    async with db.execute(
        "SELECT token_version FROM users WHERE id = ?", (user_id,)
    ) as cur:
        row = await cur.fetchone()
        return row[0] if row else -1


async def update_totp_secret(
    db: aiosqlite.Connection,
    user_id: int,
    sealed_secret: str,
    recovery_hashes_json: str,
) -> None:
    """
    写入 TOTP 密钥（**必须是已包裹的密文**）与恢复码哈希。

    此操作会把 `totp_enabled` 置 1 并记录 `totp_confirmed_at`
    —— 只有用户首次验证通过后才会调用。

    :param db: 数据库连接
    :param user_id: 目标用户
    :param sealed_secret: `keyring_crypto.seal_secret()` 的输出
    :param recovery_hashes_json: 恢复码哈希的 JSON 数组字符串
    """
    now = _now()
    await db.execute(
        "UPDATE users SET totp_secret = ?, totp_enabled = 1,"
        " totp_confirmed_at = ?, totp_recovery_hashes = ?, updated_at = ?"
        " WHERE id = ?",
        (sealed_secret, now, recovery_hashes_json, now, user_id),
    )
    await db.commit()


async def clear_totp(db: aiosqlite.Connection, user_id: int) -> None:
    """
    清除用户的 TOTP 配置（重置 / 关闭）。

    `totp_required` **不动** —— 若管理员强制开启，重置后用户下次登录
    仍会进入「引导配置」流程，而不是直接放行。

    :param db: 数据库连接
    :param user_id: 目标用户
    """
    now = _now()
    await db.execute(
        "UPDATE users SET totp_secret = NULL, totp_enabled = 0,"
        " totp_confirmed_at = NULL, totp_recovery_hashes = NULL, updated_at = ?"
        " WHERE id = ?",
        (now, user_id),
    )
    await db.commit()


async def set_totp_required(
    db: aiosqlite.Connection, user_id: int, required: bool
) -> None:
    """
    设置「该用户是否被强制启用 TOTP」（管理员开关）。

    :param db: 数据库连接
    :param user_id: 目标用户
    :param required: True 强制启用
    """
    await db.execute(
        "UPDATE users SET totp_required = ?, updated_at = ? WHERE id = ?",
        (1 if required else 0, _now(), user_id),
    )
    await db.commit()


async def list_totp_required_users(db: aiosqlite.Connection) -> list[aiosqlite.Row]:
    """
    列出所有被强制启用 TOTP 的活跃用户（用于管理端展示与审计）。

    :param db: 数据库连接
    :returns: 用户行列表
    """
    async with db.execute(
        "SELECT * FROM users WHERE totp_required = 1 AND deleted_at IS NULL"
    ) as cur:
        return await cur.fetchall()


# ── 认证体系 v2.0：客户端本地配置加密用的 DEK ─────────────────────


async def save_wrapped_dek(
    db: aiosqlite.Connection, user_id: int, wrapped_dek: str
) -> None:
    """
    保存用户的 DEK 包裹值（已用服务端主密钥包裹）。

    :param db: 数据库连接
    :param user_id: 目标用户
    :param wrapped_dek: `keyring_crypto.wrap_dek()` 的输出
    """
    await db.execute(
        "UPDATE users SET wrapped_dek = ?, updated_at = ? WHERE id = ?",
        (wrapped_dek, _now(), user_id),
    )
    await db.commit()


async def get_wrapped_dek(
    db: aiosqlite.Connection, user_id: int
) -> str | None:
    """
    读取用户的 DEK 包裹值。

    :param db: 数据库连接
    :param user_id: 目标用户
    :returns: 包裹后的字符串；未初始化返回 None
    """
    async with db.execute(
        "SELECT wrapped_dek FROM users WHERE id = ? AND deleted_at IS NULL",
        (user_id,),
    ) as cur:
        row = await cur.fetchone()
        return row[0] if row and row[0] else None
