"""
同账号远程设备与终端会话数据访问层（v1.12.0）

两张表：
  - `remote_devices`：设备登记（device_id / 名称 / 平台 / 版本 / 是否可被控 / 最后在线）
  - `remote_terminal_sessions`：远控终端会话审计（只记元数据，**不存终端内容**）

硬约束：
  1. 所有读写都带 `user_id` 条件（按账号隔离）；他人记录按不存在处理。
  2. 软删除遵循 `AGENTS.md §5.2`；唯一性由部分唯一索引
     `remote_devices_user_device_active_uidx WHERE deleted_at IS NULL` 保证。
  3. `last_seen_at` 只用于「最近在线」展示与离线判定，不存任何终端数据。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import aiosqlite


def _now() -> str:
    """当前 UTC 时间的 ISO 字符串（与既有表口径一致）"""
    return datetime.now(timezone.utc).isoformat()


async def upsert_device(
    db: aiosqlite.Connection,
    user_id: int,
    device_id: str,
    name: str = "",
    platform: str = "",
    app_version: str = "",
    can_host_terminal: bool = True,
    last_seen_at: str | None = None,
) -> None:
    """
    登记设备或更新其信息（按 `user_id + device_id` 找活跃行）。

    :param db: 数据库连接
    :param user_id: 归属账号
    :param device_id: 客户端生成的设备 ID（随机 UUID）
    :param name: 设备显示名（默认主机名）
    :param platform: 平台（windows / linux）
    :param app_version: 客户端版本
    :param can_host_terminal: 是否允许被远程打开本机终端（客户端本机开关状态的上报）
    :param last_seen_at: 最后在线时间（缺省为当前时间）
    """
    seen = last_seen_at or _now()
    async with db.execute(
        "SELECT id FROM remote_devices"
        " WHERE user_id = ? AND device_id = ? AND deleted_at IS NULL",
        (user_id, device_id),
    ) as cur:
        row = await cur.fetchone()
    if row is None:
        async with db.execute(
            "INSERT INTO remote_devices"
            " (user_id, device_id, name, platform, app_version,"
            "  can_host_terminal, last_seen_at, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user_id, device_id, name, platform, app_version,
                1 if can_host_terminal else 0, seen, seen, seen,
            ),
        ):
            pass
    else:
        await db.execute(
            "UPDATE remote_devices SET name = ?, platform = ?, app_version = ?,"
            " can_host_terminal = ?, last_seen_at = ?, updated_at = ?"
            " WHERE id = ? AND user_id = ?",
            (
                name, platform, app_version, 1 if can_host_terminal else 0,
                seen, seen, row["id"], user_id,
            ),
        )
    await db.commit()


async def touch_device(
    db: aiosqlite.Connection,
    user_id: int,
    device_id: str,
    *,
    can_host_terminal: bool | None = None,
) -> None:
    """更新设备最后在线时间（心跳/报告/WS 连接时调用）"""
    now = _now()
    if can_host_terminal is None:
        await db.execute(
            "UPDATE remote_devices SET last_seen_at = ?, updated_at = ?"
            " WHERE user_id = ? AND device_id = ? AND deleted_at IS NULL",
            (now, now, user_id, device_id),
        )
    else:
        await db.execute(
            "UPDATE remote_devices SET last_seen_at = ?, can_host_terminal = ?,"
            " updated_at = ? WHERE user_id = ? AND device_id = ? AND deleted_at IS NULL",
            (now, 1 if can_host_terminal else 0, now, user_id, device_id),
        )
    await db.commit()


async def list_devices(db: aiosqlite.Connection, user_id: int) -> list[dict[str, Any]]:
    """列出某账号的全部活跃设备（按最后在线倒序）"""
    async with db.execute(
        "SELECT device_id, name, platform, app_version, can_host_terminal,"
        " last_seen_at, created_at, updated_at FROM remote_devices"
        " WHERE user_id = ? AND deleted_at IS NULL"
        " ORDER BY last_seen_at DESC, id DESC",
        (user_id,),
    ) as cur:
        rows = await cur.fetchall()
    result: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["can_host_terminal"] = bool(item.get("can_host_terminal"))
        result.append(item)
    return result


async def find_device(
    db: aiosqlite.Connection, user_id: int, device_id: str
) -> dict[str, Any] | None:
    """按 device_id 查某账号的活跃设备；不存在返回 None"""
    async with db.execute(
        "SELECT device_id, name, platform, app_version, can_host_terminal,"
        " last_seen_at FROM remote_devices"
        " WHERE user_id = ? AND device_id = ? AND deleted_at IS NULL",
        (user_id, device_id),
    ) as cur:
        row = await cur.fetchone()
    if row is None:
        return None
    item = dict(row)
    item["can_host_terminal"] = bool(item.get("can_host_terminal"))
    return item


async def mark_offline(
    db: aiosqlite.Connection, user_id: int, device_id: str
) -> None:
    """把设备标记为离线（清空 last_seen_at；不删除登记行）"""
    now = _now()
    await db.execute(
        "UPDATE remote_devices SET last_seen_at = NULL, updated_at = ?"
        " WHERE user_id = ? AND device_id = ? AND deleted_at IS NULL",
        (now, user_id, device_id),
    )
    await db.commit()


async def create_terminal_session(
    db: aiosqlite.Connection,
    user_id: int,
    controller_device_id: str,
    host_device_id: str,
) -> int:
    """
    新建一条远控终端会话审计记录（只含元数据）。

    :returns: 新行主键
    """
    now = _now()
    async with db.execute(
        "INSERT INTO remote_terminal_sessions"
        " (user_id, controller_device_id, host_device_id, started_at,"
        "  created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, controller_device_id, host_device_id, now, now, now),
    ) as cur:
        await db.commit()
        return int(cur.lastrowid or 0)


async def finish_terminal_session(
    db: aiosqlite.Connection, session_row_id: int, user_id: int
) -> None:
    """结束远控终端会话（写 ended_at）"""
    now = _now()
    await db.execute(
        "UPDATE remote_terminal_sessions SET ended_at = ?, updated_at = ?"
        " WHERE id = ? AND user_id = ?",
        (now, now, session_row_id, user_id),
    )
    await db.commit()
