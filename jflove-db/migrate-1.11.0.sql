-- v1.11.0 生产库表结构同步升级脚本（认证体系 v2.0）
--
-- 用途：为「认证体系 v2.0」补齐必需的表结构：
--   1. `users` 新增 7 列：token_version / totp_secret / totp_enabled /
--      totp_required / totp_confirmed_at / totp_recovery_hashes / wrapped_dek
--   2. 新增 `refresh_tokens` 表（Refresh Token 落库，只存 SHA256 哈希）
--   3. 新增 2 个索引
--
-- 为什么需要这些结构（对应设计文档 v1.11.0「令牌职责分离」）：
--   · token_version：无状态 JWT 的**吊销**手段。改密码 / 踢人 / 禁用时 +1，
--     旧令牌的 `ver` 声明与之不符即视为已吊销。没有它，「改密码后旧 token
--     仍然有效到自然过期」的问题无法解决。
--   · refresh_tokens：Access Token 硬上限降到 1 小时，长期登录靠一次性
--     refresh token 无感续约。**只存哈希**，数据库泄漏 ≠ 令牌泄漏。
--   · totp_*：RFC 6238 两步验证。`totp_secret` 存的是 AES-256-GCM 包裹后的
--     密文（主密钥见 `jflove-db/master-key.pem`），**绝不明文落库**。
--
-- ⚠ 本脚本**不触碰业务数据**：只加列 / 加表 / 加索引。
--   新增列均带 DEFAULT，已有行自动获得安全默认值
--   （token_version=0、totp_enabled=0、totp_required=0、totp_secret=NULL）。
--
-- ⚠ 幂等性说明（重要，v1.11.0 修正后可放心重跑）：
--   本脚本**不重建任何表**，只做两类天然幂等的操作：
--     · `CREATE TABLE IF NOT EXISTS`（新建 refresh_tokens）
--     · `CREATE INDEX IF NOT EXISTS`（新建索引）
--   **users 表的列升级不在这里做** —— 交给 `init_db()`（它有 PRAGMA 判断，
--   才是真正幂等的实现）。原因见下方「users 表」小节。
--
--   历史教训：早先版本用「无条件重建 users 表」模拟幂等，但重建只拷旧列，
--   于是**第二次执行会把 token_version / totp_* / wrapped_dek 清零**，
--   导致已吊销令牌复活、TOTP 配置丢失、本地配置永久不可解。
--   那个方案已彻底移除，不要改回。
--
-- 执行方式：
--   sqlite3 jflove-prod.db < migrate-1.11.0.sql
--
-- 校验（执行后应满足）：
--   PRAGMA table_info(users);
--     -- 期望包含上面 6 个新列
--   SELECT name FROM sqlite_master WHERE type='table' AND name='refresh_tokens';
--     -- 期望：refresh_tokens
--   SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='refresh_tokens';
--     -- 期望：refresh_tokens_user_id_idx、refresh_tokens_token_hash_idx
--
-- 发布前判据（AGENTS.md §5.1.1）：
--   jflove-server/venv-linux/bin/python scripts/check_db_schema.py
--   退出码必须为 0
--
-- ⚠ 推荐做法：优先让 `init_db()` 的运行时迁移完成升级（它自带幂等判断），
--   本脚本用于**手工/无 Python 环境**的场景。

BEGIN;

-- ── 1. users 表：认证列升级（由 init_db 负责，本脚本不重建表）────────
--
-- ⚠⚠ 重要变更说明（v1.11.0 修复）⚠⚠
--
-- 本脚本**不再重建 users 表**。原因：SQLite 没有 `ADD COLUMN IF NOT EXISTS`，
-- 纯 SQL 无法写出「缺列则补、已有则跳过、且重跑不丢数据」的幂等逻辑。
-- 早先版本尝试用「无条件重建表」模拟幂等，但重建时若只拷贝旧列，
-- **第二次执行会把 token_version / totp_* / wrapped_dek 全部清零**
-- （实测：`(7,5,'SEALED-TOTP',1,'WRAPPED-DEK')` → `(7,0,None,0,None)`），
-- 后果是已吊销令牌复活、TOTP 配置丢失、本地配置永久不可解。**不要改回重建方案。**
--
-- 正确做法：users 表的列升级由 Python 侧
-- `src/models/database.py::init_db()` 完成 —— 它先用 `PRAGMA table_info(users)`
-- 判断列是否存在，再决定是否 `ALTER`，**这才是真正幂等的实现**，
-- 且已在 `scripts/check_db_schema.py` 的关卡①（代码 → dev）中被强制校验。
--
-- 因此本脚本只负责「新增表 + 新增索引」这类天然幂等的操作。
-- 执行顺序建议（生产）：
--   1) 停服
--   2) 启动一次新版本服务（init_db 自动补 users 列，幂等安全）
--   3) 如无 Python 环境，再手工执行本脚本补 refresh_tokens 表
--
-- 手动补 users 列（可选，仅当无法启动服务时；**每条只执行一次**）：
--   ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0;
--   ALTER TABLE users ADD COLUMN totp_secret TEXT;
--   ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0;
--   ALTER TABLE users ADD COLUMN totp_required INTEGER NOT NULL DEFAULT 0;
--   ALTER TABLE users ADD COLUMN totp_confirmed_at TEXT;
--   ALTER TABLE users ADD COLUMN totp_recovery_hashes TEXT;
--   ALTER TABLE users ADD COLUMN wrapped_dek TEXT;

-- ── 2. 新增 refresh_tokens 表（幂等）────────────────────────────
--
-- 只存 SHA256 哈希，不存明文令牌；`used_at` 非空表示已一次性消费
-- （重放检测依据）；`revoked_at` 是业务吊销（安全事件），与软删除区分。
CREATE TABLE IF NOT EXISTS refresh_tokens (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    token_hash  TEXT    NOT NULL,
    session_id  TEXT    NOT NULL DEFAULT '',
    expires_at  TEXT    NOT NULL,
    used_at     TEXT,
    revoked_at  TEXT,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    deleted_at  TEXT
);

-- ── 2b. users 表列补齐（由 init_db 负责；本脚本仅在表存在时兜底建索引）──
--
-- ⚠ 为什么这里**不做**列升级：
--   SQLite 纯 SQL 无法表达「缺列则补、已有则跳过」。唯一能表达的方式是
--   「无条件重建表」，但重建必须在 INSERT 里 SELECT 新列 —— 而在**老库**
--   （尚无新列）上执行时，`SELECT token_version` 会直接报
--   `no such column: token_version`，整个脚本失败。
--   反之若只 SELECT 旧列，则在**新库**重跑时把认证列清零（S-1 严重缺陷）。
--   两者不可兼得 —— 这是 SQLite 的固有限制，不是实现不够努力。
--
-- ✅ 正确做法：users 的列升级由 `src/models/database.py::init_db()` 完成
--   （它用 `PRAGMA table_info(users)` 判断，是真正幂等的实现）。
--   本脚本只保证「新增表 / 新增索引」幂等，并可安全重复执行。
--
-- 📋 生产升级顺序：
--   1) 停服
--   2) 启动新版本服务一次 → init_db() 自动补齐 users 的 7 个认证列
--   3) 校验：`jflove-server/venv-linux/bin/python scripts/check_db_schema.py`
--      退出码必须为 0（它会拦住"列没补上"的情况）
--
-- 若确实无法启动 Python（极端场景），手工逐条执行（**每条只执行一次**）：
--   ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0;
--   ALTER TABLE users ADD COLUMN totp_secret TEXT;
--   ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0;
--   ALTER TABLE users ADD COLUMN totp_required INTEGER NOT NULL DEFAULT 0;
--   ALTER TABLE users ADD COLUMN totp_confirmed_at TEXT;
--   ALTER TABLE users ADD COLUMN totp_recovery_hashes TEXT;
--   ALTER TABLE users ADD COLUMN wrapped_dek TEXT;

-- ── 3. 索引（幂等）─────────────────────────────────────────────
--
-- 空库兜底：若 `users` 表尚不存在（在全新空库上手工跑本脚本），
-- 直接 `CREATE INDEX ... ON users(...)` 会报 `no such table`。
-- 这里先建一张**最小结构的占位表**（IF NOT EXISTS，不会覆盖真实表），
-- 让索引语句始终有对象可挂；真实结构由 init_db() 负责。
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    NOT NULL,
    password_hash TEXT    NOT NULL,
    role          TEXT    NOT NULL DEFAULT 'user',
    enabled       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    deleted_at    TEXT
);

CREATE INDEX IF NOT EXISTS users_username_idx ON users(username);
CREATE UNIQUE INDEX IF NOT EXISTS users_username_active_uidx
    ON users(username) WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS refresh_tokens_user_id_idx
    ON refresh_tokens(user_id);
CREATE INDEX IF NOT EXISTS refresh_tokens_token_hash_idx
    ON refresh_tokens(token_hash);

COMMIT;
