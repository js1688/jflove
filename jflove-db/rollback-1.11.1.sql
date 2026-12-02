-- v1.11.0 生产库表结构回滚脚本（认证体系 v2.0）
--
-- 用途：把 v1.11.0 引入的认证结构**回退到 v1.10.x 状态**。
--
-- ⚠⚠ 执行前必读 ⚠⚠
--
-- 1) **回滚会丢失认证数据**，且这些数据无法从代码重建：
--      · `refresh_tokens` 全表（所有设备的续约令牌）
--      · `users.totp_secret` / `totp_recovery_hashes`（两步验证配置）
--    ⇒ 回滚后**所有用户的两步验证需要重新配置**；
--      所有已登录设备需要重新登录。
--
-- 2) **回滚前必须先停服**。运行中的 v1.11.0 进程会持续写入
--    `refresh_tokens`，一边写一边删表会产生不可预期状态。
--
-- 3) 回滚前请**备份数据库**：
--      cp jflove-prod.db jflove-prod.db.bak-rollback-v1.11.0-$(date +%Y%m%d-%H%M%S)
--
-- 4) 幂等性说明：`ALTER TABLE ... DROP COLUMN` 同样**不支持 IF EXISTS**
--    （重复执行会报 `no such column`）。因此本脚本与迁移脚本对称，
--    采用**重建表**方案：把数据拷到 `users_old_v1110`，重建为 v1.10.x 结构，
--    再回填。重复执行结果不变（第二次时 `users_old_v1110` 会被清理重建）。
--
-- 执行方式：
--   sqlite3 jflove-prod.db < rollback-1.11.0.sql
--
-- 校验（执行后应满足）：
--   PRAGMA table_info(users);
--     -- 期望**不包含** token_version / totp_* 六列
--   SELECT name FROM sqlite_master WHERE type='table' AND name='refresh_tokens';
--     -- 期望：无输出

-- ── 回滚前的冲突检查（人工执行，不属于脚本流程）────────────────────
-- 若任一条返回非空，说明**仍有用户在依赖这些结构**，
-- 直接回滚会导致其两步验证失效、会话中断。请先告知用户再决定。
--
-- 检查 1：已启用两步验证的用户数（回滚后他们必须重新配置）
--   SELECT COUNT(*) AS totp_enabled_users FROM users WHERE totp_enabled = 1;
--
-- 检查 2：活跃 refresh token 数（回滚后全部失效，所有设备需重新登录）
--   SELECT COUNT(*) AS active_refresh_tokens
--   FROM refresh_tokens WHERE revoked_at IS NULL AND used_at IS NULL;
--
-- 检查 3：被强制要求 TOTP 的用户数（回滚后强制策略消失）
--   SELECT COUNT(*) AS forced_totp_users FROM users WHERE totp_required = 1;

BEGIN;

-- ── 1. 删除 refresh_tokens 表及其索引（幂等）────────────────────
DROP INDEX IF EXISTS refresh_tokens_user_id_idx;
DROP INDEX IF EXISTS refresh_tokens_token_hash_idx;
DROP TABLE IF EXISTS refresh_tokens;

-- ── 2. 把 users 回退为 v1.10.x 结构（幂等重建）──────────────────
--
-- 问题：DROP COLUMN 无 IF EXISTS，且老库（已回滚）再跑会报 no such column。
-- 方案：无条件重建为 v1.10.x 的 10 列结构；只拷贝这 10 列，
--      六列认证新字段随之丢弃（这正是回滚的语义）。
--      `id` 原样保留，业务数据不丢。

DROP TABLE IF EXISTS users_old_v1110;
CREATE TABLE users_old_v1110 (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    NOT NULL,
    password_hash TEXT    NOT NULL,
    role          TEXT    NOT NULL DEFAULT 'user',
    enabled       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    deleted_at    TEXT,
    notes_disk_id INTEGER,
    notes_path    TEXT    NOT NULL DEFAULT ''
);

INSERT INTO users_old_v1110 (
    id, username, password_hash, role, enabled,
    created_at, updated_at, deleted_at, notes_disk_id, notes_path
)
SELECT
    id, username, password_hash, role, enabled,
    created_at, updated_at, deleted_at, notes_disk_id, notes_path
FROM users;

DROP INDEX IF EXISTS users_username_idx;
DROP INDEX IF EXISTS users_username_active_uidx;

DROP TABLE users;
ALTER TABLE users_old_v1110 RENAME TO users;

-- ── 3. 重建索引（与 v1.10.x 一致，幂等）──────────────────────────
CREATE INDEX IF NOT EXISTS users_username_idx ON users(username);
CREATE UNIQUE INDEX IF NOT EXISTS users_username_active_uidx
    ON users(username) WHERE deleted_at IS NULL;

COMMIT;
