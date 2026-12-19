-- v1.12.0 生产库表结构同步升级脚本（同账号设备远程终端）
--
-- 用途：为「同账号设备远程终端」补齐必需的表结构：
--   1. 新增 `remote_devices` 表（设备登记 / 最后在线 / 可被控标记）
--   2. 新增 `remote_terminal_sessions` 表（远控会话审计，只记元数据）
--   3. 新增 3 个索引（含活跃行部分唯一索引）
--
-- 特性：
--   · 幂等、可重复执行（全部是 CREATE TABLE/INDEX IF NOT EXISTS）
--   · **不触碰任何业务数据**（只建表建索引）
--
-- 为什么需要这些结构（对应设计文档 v1.12.0 §2.3）：
--   · remote_devices：同账号设备发现（设备 A 看到设备 B 在线）需要服务端记录
--     设备登记与最后在线时间；按 user_id 隔离，他人设备不可见。
--   · remote_terminal_sessions：远控会话审计（谁、何时、从哪台设备到哪台设备）；
--     **不存终端输入/输出内容**。
--
-- 执行方式：
--   sqlite3 jflove-prod.db < migrate-1.12.0.sql
--   （推荐先启动一次新版本服务，由 init_db() 自动建表；本脚本用于手工兜底）
--
-- 校验（执行后应满足）：
--   SELECT name FROM sqlite_master WHERE type='table' AND name='remote_devices';
--   SELECT name FROM sqlite_master WHERE type='table'
--     AND name='remote_terminal_sessions';
--   SELECT name FROM sqlite_master WHERE type='index'
--     AND tbl_name IN ('remote_devices', 'remote_terminal_sessions');
--
-- 发布前判据（AGENTS.md §5.1.1）：
--   jflove-server/venv-linux/bin/python scripts/check_db_schema.py
--   退出码必须为 0

BEGIN;

CREATE TABLE IF NOT EXISTS remote_devices (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL,
    device_id           TEXT    NOT NULL,
    name                TEXT    NOT NULL DEFAULT '',
    platform            TEXT    NOT NULL DEFAULT '',
    app_version         TEXT    NOT NULL DEFAULT '',
    can_host_terminal   INTEGER NOT NULL DEFAULT 1,
    last_seen_at        TEXT,
    created_at          TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL,
    deleted_at          TEXT
);

CREATE TABLE IF NOT EXISTS remote_terminal_sessions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL,
    controller_device_id TEXT   NOT NULL DEFAULT '',
    host_device_id      TEXT    NOT NULL DEFAULT '',
    started_at          TEXT,
    ended_at            TEXT,
    created_at          TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL,
    deleted_at          TEXT
);

CREATE INDEX IF NOT EXISTS remote_devices_user_id_idx
    ON remote_devices(user_id);
CREATE UNIQUE INDEX IF NOT EXISTS remote_devices_user_device_active_uidx
    ON remote_devices(user_id, device_id) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS remote_terminal_sessions_user_id_idx
    ON remote_terminal_sessions(user_id);

COMMIT;
