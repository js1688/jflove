-- v1.12.0 生产库表结构回滚脚本（同账号设备远程终端）
--
-- 用途：把 v1.12.0 引入的远程终端表回退到 v1.11.x 状态。
--
-- 执行前冲突检查（人工执行，不属于脚本流程）：
--   若任一条返回非空，说明仍有设备在依赖这些结构，直接回滚会中断远控会话，
--   请先确认无活跃会话再回滚。
--
--   检查 1：有在线/登记设备数
--     SELECT COUNT(*) AS devices FROM remote_devices WHERE deleted_at IS NULL;
--   检查 2：未结束的远控会话数（ended_at IS NULL）
--     SELECT COUNT(*) AS active_sessions
--     FROM remote_terminal_sessions WHERE ended_at IS NULL;
--
-- 特性：DROP TABLE/INDEX IF EXISTS，幂等可重复执行；
--       回滚只删这两张新表，**不触碰其它表与业务数据**。
--
-- 执行方式：
--   sqlite3 jflove-prod.db < rollback-1.12.0.sql

BEGIN;

DROP INDEX IF EXISTS remote_terminal_sessions_user_id_idx;
DROP INDEX IF EXISTS remote_devices_user_device_active_uidx;
DROP INDEX IF EXISTS remote_devices_user_id_idx;
DROP TABLE IF EXISTS remote_terminal_sessions;
DROP TABLE IF EXISTS remote_devices;

COMMIT;
