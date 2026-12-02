"""
Refresh Token 数据访问层

职责：refresh token 的落库、查询、一次性消费、按用户吊销。

设计要点（对应设计文档「令牌职责分离」）：
  - **只存 SHA256 哈希**，明文令牌只在签发时返回给客户端一次。
  - 一次性消费：`mark_used()` 置 `used_at`；再次出现同哈希即判定重放。
  - 重放处置由 service 层决定（吊销该用户全部 refresh token）。
  - 软删除遵循 AGENTS.md §5.2；业务吊销用 `revoked_at`（与 `deleted_at` 区分）。
"""

from datetime import datetime, timezone
import aiosqlite


def _now() -> str:
    """返回当前 UTC 时间的 ISO 格式字符串。"""
    return datetime.now(timezone.utc).isoformat()


async def create(
    db: aiosqlite.Connection,
    user_id: int,
    token_hash: str,
    session_id: str,
    expires_at: str,
) -> int:
    """
    插入一条 refresh token 记录。

    :param db: 数据库连接
    :param user_id: 归属用户
    :param token_hash: 令牌的 SHA256 十六进制哈希
    :param session_id: 签发时的会话 ID（用于关联/审计）
    :param expires_at: 过期时间（ISO 字符串）
    :returns: 新行主键
    """
    now = _now()
    async with db.execute(
        "INSERT INTO refresh_tokens"
        " (user_id, token_hash, session_id, expires_at, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, token_hash, session_id, expires_at, now, now),
    ) as cur:
        await db.commit()
        return cur.lastrowid


async def find_by_hash(
    db: aiosqlite.Connection, token_hash: str
) -> aiosqlite.Row | None:
    """
    按哈希查询**未删除**的 refresh token（含已吊销/已使用的行）。

    调用方需要自己判断 `used_at` / `revoked_at` / `expires_at`，
    因为「已使用」是重放判定的关键证据，不能被查询层过滤掉。

    :param db: 数据库连接
    :param token_hash: 令牌哈希
    :returns: 行数据或 None
    """
    async with db.execute(
        "SELECT * FROM refresh_tokens WHERE token_hash = ? AND deleted_at IS NULL"
        " ORDER BY id DESC LIMIT 1",
        (token_hash,),
    ) as cur:
        return await cur.fetchone()


async def mark_used(db: aiosqlite.Connection, token_id: int) -> None:
    """
    标记某条 refresh token 已被消费（一次性语义）。

    :param db: 数据库连接
    :param token_id: 行主键
    """
    now = _now()
    await db.execute(
        "UPDATE refresh_tokens SET used_at = ?, updated_at = ? WHERE id = ?",
        (now, now, token_id),
    )
    await db.commit()


async def revoke(db: aiosqlite.Connection, token_id: int) -> None:
    """
    按主键吊销单条 refresh token。

    :param db: 数据库连接
    :param token_id: 行主键
    """
    now = _now()
    await db.execute(
        "UPDATE refresh_tokens SET revoked_at = ?, updated_at = ? WHERE id = ?",
        (now, now, token_id),
    )
    await db.commit()


async def revoke_all_for_user(db: aiosqlite.Connection, user_id: int) -> int:
    """
    吊销某用户**全部活跃** refresh token（踢下线 / 检测到重放时使用）。

    :param db: 数据库连接
    :param user_id: 目标用户
    :returns: 受影响行数
    """
    now = _now()
    async with db.execute(
        "UPDATE refresh_tokens SET revoked_at = ?, updated_at = ?"
        " WHERE user_id = ? AND revoked_at IS NULL AND deleted_at IS NULL",
        (now, now, user_id),
    ) as cur:
        affected = cur.rowcount
    await db.commit()
    return affected


async def count_active_for_user(db: aiosqlite.Connection, user_id: int) -> int:
    """
    统计某用户当前活跃（未吊销、未使用、未过期）的 refresh token 数量。

    用于「会话管理 / 设备列表」与测试断言。

    :param db: 数据库连接
    :param user_id: 目标用户
    :returns: 活跃令牌数
    """
    now = _now()
    async with db.execute(
        "SELECT COUNT(*) FROM refresh_tokens"
        " WHERE user_id = ? AND revoked_at IS NULL AND used_at IS NULL"
        " AND deleted_at IS NULL AND expires_at > ?",
        (user_id, now),
    ) as cur:
        row = await cur.fetchone()
        return row[0]


async def consume_atomically(db: aiosqlite.Connection, token_id: int) -> bool:
    """
    **原子地**把某条 refresh token 标记为已消费（CAS）。

    为什么必须有它（M-3 缺陷）：
      原先流程是「`find_by_hash` 读到 used_at=None → 业务校验 → `mark_used` 写入」，
      检查与写入之间存在窗口。两个并发续约请求**都能读到 used_at=None**
      （实测两次并发均通过检查），于是同一个一次性令牌被消费两次 ——
      既违背「一次性」语义，也让重放检测失效。

    本方法把判定与写入合并成**单条 UPDATE**：
      `UPDATE ... SET used_at=? WHERE id=? AND used_at IS NULL`
    SQLite 对单条 UPDATE 加写锁，`rowcount` 告诉我们是否抢到。

    :param db: 数据库连接
    :param token_id: 行主键
    :returns: True 表示本次调用成功消费（抢到）；False 表示已被别人消费
    """
    now = _now()
    async with db.execute(
        "UPDATE refresh_tokens SET used_at = ?, updated_at = ?"
        " WHERE id = ? AND used_at IS NULL",
        (now, now, token_id),
    ) as cur:
        rowcount = cur.rowcount
    await db.commit()
    return rowcount == 1
