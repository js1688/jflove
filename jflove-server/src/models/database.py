import re
from datetime import datetime, timezone

import aiosqlite

from src.config.settings import (
    DB_PATH,
    MEDIA_REPAIR_ENABLED_KEY,
    MEDIA_REPAIR_TRANSCODE_KEY,
)
from src.utils.logger import get_logger

logger = get_logger(__name__)

_CREATE_USERS = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    username    TEXT    NOT NULL,
    password_hash TEXT  NOT NULL,
    role        TEXT    NOT NULL DEFAULT 'user',
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    deleted_at  TEXT
)
"""

_CREATE_VIRTUAL_DISKS = """
CREATE TABLE IF NOT EXISTS virtual_disks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    real_path   TEXT    NOT NULL,
    created_by  INTEGER NOT NULL,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    deleted_at  TEXT
)
"""

_CREATE_USER_PERMISSIONS = """
CREATE TABLE IF NOT EXISTS user_permissions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL,
    virtual_disk_id INTEGER NOT NULL,
    can_read        INTEGER NOT NULL DEFAULT 0,
    can_write       INTEGER NOT NULL DEFAULT 0,
    can_delete      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    deleted_at      TEXT
)
"""

_CREATE_SESSIONS = """
CREATE TABLE IF NOT EXISTS sessions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL,
    session_id     TEXT    NOT NULL,
    jwt_token_hash TEXT    NOT NULL,
    expires_at     TEXT    NOT NULL,
    created_at     TEXT    NOT NULL,
    updated_at     TEXT    NOT NULL,
    deleted_at     TEXT
)
"""
# v1.10.26：去掉 `session_id` 的列级 UNIQUE，改由部分唯一索引只约束活跃行。
# 原因：软删除保留历史行，而列级 UNIQUE 不区分是否删除 —— 同一会话二次登录
# 或 `auth/refresh` 续期时，`revoke()` 只置 `deleted_at`（行仍在），紧接着
# `create()` 用同一 session_id 插入就会撞唯一约束 → 500。
# 详见 AGENTS.md §5.2「软删除 + 唯一约束会互相打架」与 lessons L15。
_CREATE_SESSIONS_ACTIVE_UIDX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS sessions_session_active_uidx"
    " ON sessions(session_id) WHERE deleted_at IS NULL"
)

_CREATE_CONFIG = """
CREATE TABLE IF NOT EXISTS config (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    key        TEXT NOT NULL UNIQUE,
    value      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT
)
"""

# v1.7.0：文件变更日志（挂载云盘的增量同步基础）
#   - `id` 同时充当全局单调递增的 `rev`（删除记录也占号，不会回退）
#   - `op` 取 `upsert` / `delete`；`is_dir` 区分目录
#   - 同一路径允许多条历史记录（append-only 日志），因此**不建唯一索引**
_CREATE_FILE_CHANGES = """
CREATE TABLE IF NOT EXISTS file_changes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    disk_id      INTEGER NOT NULL,
    rel_path     TEXT    NOT NULL,
    op           TEXT    NOT NULL,
    is_dir       INTEGER NOT NULL DEFAULT 0,
    size         INTEGER NOT NULL DEFAULT 0,
    mtime        REAL    NOT NULL DEFAULT 0,
    content_hash TEXT    NOT NULL DEFAULT '',
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL,
    deleted_at   TEXT
)
"""

# v1.4.2：手动离线媒体修复任务表（全平台共享，不做账户归属隔离——user_id 仅供展示）
_CREATE_MEDIA_REPAIR_TASKS = """
CREATE TABLE IF NOT EXISTS media_repair_tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    username      TEXT    NOT NULL DEFAULT '',
    disk_id       INTEGER NOT NULL,
    rel_path      TEXT    NOT NULL,
    filename      TEXT    NOT NULL,
    status        TEXT    NOT NULL DEFAULT 'pending',
    progress      INTEGER NOT NULL DEFAULT 0,
    error_message TEXT    NOT NULL DEFAULT '',
    source_size   INTEGER NOT NULL DEFAULT 0,
    output_name   TEXT    NOT NULL DEFAULT '',
    started_at    TEXT,
    finished_at   TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    deleted_at    TEXT
)
"""

# ── v1.8.0：服务端离线下载（网址分析 + 媒体抓取）──────────────
# 设计依据：`文档记录/设计文档/v1.8.0.md` §2.1。
#
# 记录可见性（D10）：任务表带 `user_id`，**列表/详情/操作一律按 `user_id` 过滤**，
# 不因为"修复中心原来共享"就照抄——记录会带出来源 URL / 文件名 / 目标目录，跨账号可见即泄露。
_CREATE_OFFLINE_TASKS = """
CREATE TABLE IF NOT EXISTS offline_download_tasks (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id            INTEGER NOT NULL,
    username           TEXT    NOT NULL DEFAULT '',
    source_url         TEXT    NOT NULL,
    source_domain      TEXT    NOT NULL DEFAULT '',
    page_title         TEXT    NOT NULL DEFAULT '',
    status             TEXT    NOT NULL DEFAULT 'queued',
    analysis_level     TEXT    NOT NULL DEFAULT '',
    analysis_expire_at TEXT,
    image_page_index   INTEGER NOT NULL DEFAULT 1,
    target_disk_id     INTEGER NOT NULL DEFAULT 0,
    target_rel_path    TEXT    NOT NULL DEFAULT '',
    pack_zip           INTEGER NOT NULL DEFAULT 0,
    item_total         INTEGER NOT NULL DEFAULT 0,
    item_done          INTEGER NOT NULL DEFAULT 0,
    bytes_total        INTEGER NOT NULL DEFAULT 0,
    bytes_done         INTEGER NOT NULL DEFAULT 0,
    speed_bps          INTEGER NOT NULL DEFAULT 0,
    error_code         TEXT    NOT NULL DEFAULT '',
    error_message      TEXT    NOT NULL DEFAULT '',
    started_at         TEXT,
    finished_at        TEXT,
    created_at         TEXT    NOT NULL,
    updated_at         TEXT    NOT NULL,
    deleted_at         TEXT
)
"""

_CREATE_OFFLINE_ITEMS = """
CREATE TABLE IF NOT EXISTS offline_download_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id       INTEGER NOT NULL,
    kind          TEXT    NOT NULL,
    display_name  TEXT    NOT NULL,
    ext           TEXT    NOT NULL DEFAULT 'mp4',
    source_url    TEXT    NOT NULL,
    aux_url       TEXT    NOT NULL DEFAULT '',
    protocol      TEXT    NOT NULL DEFAULT 'http',
    variant_id    TEXT    NOT NULL DEFAULT '',
    vcodec        TEXT    NOT NULL DEFAULT '',
    acodec        TEXT    NOT NULL DEFAULT '',
    width         INTEGER NOT NULL DEFAULT 0,
    height        INTEGER NOT NULL DEFAULT 0,
    duration_ms   INTEGER NOT NULL DEFAULT 0,
    est_size      INTEGER NOT NULL DEFAULT 0,
    is_estimated  INTEGER NOT NULL DEFAULT 1,
    is_selected   INTEGER NOT NULL DEFAULT 0,
    status        TEXT    NOT NULL DEFAULT 'pending',
    bytes_done    INTEGER NOT NULL DEFAULT 0,
    output_name   TEXT    NOT NULL DEFAULT '',
    error_code    TEXT    NOT NULL DEFAULT '',
    error_message TEXT    NOT NULL DEFAULT '',
    sort_order    INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    deleted_at    TEXT
)
"""

# 账号级默认目录（D9）：**每个账号一行**，唯一性用部分唯一索引保证
# （列级 UNIQUE 会与软删除冲突：取消配置后该账号再也插不回来）。
_CREATE_OFFLINE_SETTINGS = """
CREATE TABLE IF NOT EXISTS offline_download_settings (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          INTEGER NOT NULL,
    default_disk_id  INTEGER NOT NULL,
    default_rel_path TEXT    NOT NULL DEFAULT '',
    created_at       TEXT    NOT NULL,
    updated_at       TEXT    NOT NULL,
    deleted_at       TEXT
)
"""

# ── v1.10.0：远程 SSH/SFTP 连接配置（服务端只存档，不建任何连接）──
# 设计依据：`文档记录/设计文档/v1.10.0.md` §2.1。
# 凭据（密码 / 私钥 / 口令）按用户裁决**明文列**存储（D37），信任模型=服务端不可攻破。
_CREATE_SSH_GROUPS = """
CREATE TABLE IF NOT EXISTS ssh_groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    name        TEXT    NOT NULL,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    deleted_at  TEXT
)
"""

#: v1.10.2：`mode` 放在列末尾（ssh = 终端+可选 SFTP；sftp = 纯 SFTP）。
#: 老库用 ALTER 追加，列顺序与新库一致；SQL 字符串内**不写注释**，
#: 避免 `sqlite_master.sql` 携带注释干扰结构核对工具。
_CREATE_SSH_CONNECTIONS = """
CREATE TABLE IF NOT EXISTS ssh_connections (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id              INTEGER NOT NULL,
    ssh_group_id         INTEGER NOT NULL DEFAULT 0,
    name                 TEXT    NOT NULL,
    host                 TEXT    NOT NULL,
    port                 INTEGER NOT NULL DEFAULT 22,
    username             TEXT    NOT NULL DEFAULT '',
    auth_type            TEXT    NOT NULL DEFAULT 'password',
    password             TEXT    NOT NULL DEFAULT '',
    private_key          TEXT    NOT NULL DEFAULT '',
    passphrase           TEXT    NOT NULL DEFAULT '',
    jump_connection_id   INTEGER NOT NULL DEFAULT 0,
    terminal_type        TEXT    NOT NULL DEFAULT 'xterm-256color',
    charset              TEXT    NOT NULL DEFAULT 'UTF-8',
    init_command         TEXT    NOT NULL DEFAULT '',
    host_key_fingerprint TEXT    NOT NULL DEFAULT '',
    last_connected_at    TEXT,
    created_at           TEXT    NOT NULL,
    updated_at           TEXT    NOT NULL,
    deleted_at           TEXT,
    mode                 TEXT    NOT NULL DEFAULT 'ssh'
)
"""


# ── 认证体系 v2.0（v1.11.0）：Refresh Token 表 ──────────────────
# 设计要点：
#   - **只存 SHA256 哈希**，不存明文令牌。数据库泄漏 ≠ 令牌泄漏。
#   - 一次性使用：`used_at` 非空即视为已消费；再次出现说明令牌被盗重放，
#     调用方应吊销该用户全部 refresh token（标准 OAuth2 安全特性）。
#   - 软删除遵循 AGENTS.md §5.2；`revoked_at` 是业务语义（主动吊销），
#     与 `deleted_at` 区分 —— 前者表示"安全事件吊销"，后者表示"行删除"。
_CREATE_REFRESH_TOKENS = """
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
)
"""


# ── v1.12.0：同账号设备远程终端（在线设备登记 + 审计）──
_CREATE_REMOTE_DEVICES = """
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
)
"""

_CREATE_REMOTE_TERMINAL_SESSIONS = """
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
)
"""


_INDEXES = [
    # username 用**普通索引**（v1.5.0 反馈修复：原来是 `UNIQUE` 列约束）。
    # 原因：软删除（AGENTS.md §5.2 要求 deleted_at）会让历史行永久占用用户名，
    # 管理员删了账号却无法用同名重建，表现为「账号删不干净」。
    # 改为普通索引后，"活跃账号不重名"由下面的**部分唯一索引**保证
    # （只对 deleted_at IS NULL 的行生效），已删除的用户名即可复用。
    "CREATE INDEX IF NOT EXISTS users_username_idx ON users(username)",
    # 关键约束：**活跃**账号的用户名仍需唯一 ——
    # `find_by_username` 按 (username, deleted_at IS NULL) 查单行，登录才能无歧义。
    "CREATE UNIQUE INDEX IF NOT EXISTS users_username_active_uidx"
    " ON users(username) WHERE deleted_at IS NULL",
    "CREATE INDEX IF NOT EXISTS sessions_session_id_idx ON sessions(session_id)",
    # v1.10.26：**活跃**会话的 session_id 仍需唯一（与 users 同一套口径）。
    # 列级 UNIQUE 已去掉，否则同一会话二次登录 / refresh 续期会撞约束 → 500。
    _CREATE_SESSIONS_ACTIVE_UIDX,
    "CREATE INDEX IF NOT EXISTS user_permissions_user_id_idx ON user_permissions(user_id)",
    "CREATE INDEX IF NOT EXISTS user_permissions_disk_id_idx ON user_permissions(virtual_disk_id)",
    "CREATE INDEX IF NOT EXISTS media_repair_tasks_user_id_idx ON media_repair_tasks(user_id)",
    "CREATE INDEX IF NOT EXISTS media_repair_tasks_disk_id_idx ON media_repair_tasks(disk_id)",
    # v1.7.0：变更日志按磁盘 + 路径查询（rev 查询走主键，无需额外索引）
    "CREATE INDEX IF NOT EXISTS file_changes_disk_id_idx ON file_changes(disk_id)",
    "CREATE INDEX IF NOT EXISTS file_changes_rel_path_idx ON file_changes(rel_path)",
    # v1.8.0：离线下载（列表按账号过滤 → user_id 索引是必需的）
    "CREATE INDEX IF NOT EXISTS offline_download_tasks_user_id_idx"
    " ON offline_download_tasks(user_id)",
    "CREATE INDEX IF NOT EXISTS offline_download_tasks_status_idx"
    " ON offline_download_tasks(status)",
    "CREATE INDEX IF NOT EXISTS offline_download_items_task_id_idx"
    " ON offline_download_items(task_id)",
    # 一个账号只允许一行**活跃**配置（D9）；软删除后可用同名重建
    "CREATE UNIQUE INDEX IF NOT EXISTS offline_download_settings_user_active_uidx"
    " ON offline_download_settings(user_id) WHERE deleted_at IS NULL",
    # v1.10.0：远程连接（列表/分组/跳板解析都按账号过滤，user_id 索引必需）
    "CREATE INDEX IF NOT EXISTS ssh_groups_user_id_idx ON ssh_groups(user_id)",
    "CREATE INDEX IF NOT EXISTS ssh_connections_user_id_idx ON ssh_connections(user_id)",
    "CREATE INDEX IF NOT EXISTS ssh_connections_group_id_idx"
    " ON ssh_connections(ssh_group_id)",
    "CREATE INDEX IF NOT EXISTS ssh_connections_jump_idx"
    " ON ssh_connections(jump_connection_id)",
    # v1.11.0：refresh token 查询/吊销（按账号查活跃令牌、按哈希查单条）
    "CREATE INDEX IF NOT EXISTS refresh_tokens_user_id_idx"
    " ON refresh_tokens(user_id)",
    "CREATE INDEX IF NOT EXISTS refresh_tokens_token_hash_idx"
    " ON refresh_tokens(token_hash)",
    # v1.12.0：远程设备（按账号隔离）+ 审计
    "CREATE INDEX IF NOT EXISTS remote_devices_user_id_idx ON remote_devices(user_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS remote_devices_user_device_active_uidx"
    " ON remote_devices(user_id, device_id) WHERE deleted_at IS NULL",
    "CREATE INDEX IF NOT EXISTS remote_terminal_sessions_user_id_idx"
    " ON remote_terminal_sessions(user_id)",
]


#: **代码已不再创建**的历史遗留表 —— 老库里可能还在，但全新部署不会有。
#:
#: 为什么要显式声明：`scripts/check_db_schema.py` 以 dev 库为基准去对齐 prod，
#: 若不告诉它哪些表是"死表"，它会把这些表**当成 dev 有而 prod 必须有**，
#: 于是把历史垃圾复制进生产库，还报"结构一致 ✓"（v1.5.0 实测发生过）。
#: 声明后：这些表不参与结构比对、不会被复制到 prod。
#:
#: - `notes_permissions`：v1.x 起移除"笔记目录权限"概念，所有登录用户都可用笔记；
#:   每个用户的笔记目录改由 `users.notes_disk_id` / `notes_path` 独立配置。
#:   历史表**保留**（不再读写）—— `init_db()` 不创建也不删除。
#: - `sync_configs`：v1.1.6 起完全移除（同步配置改为客户端本地存储），
#:   `init_db()` 会主动 `DROP TABLE`；列在这里是"脏库兜底"。
LEGACY_TABLES = frozenset({"notes_permissions", "sync_configs"})


#: 代码侧的建表 DDL 清单（表名 → 建表语句）。
#:
#: 为什么要导出：`scripts/check_db_schema.py` 以 **dev 库**为结构基准去对齐 prod，
#: 但如果 **dev 库本身就是旧文件**（从没被当前代码的 `init_db()` 打开过），
#: 工具会"一致地"把 prod 一起带偏 —— 报"结构一致"却两边都不是当前代码的结构。
#: 导出本清单后，发布前可以先校验 `dev 库 == 当前代码 DDL`，把这个盲区补上。
#:
#: ⚠ `_CREATE_USERS` 里**没有** `notes_disk_id` / `notes_path` —— 这两列是
#: `init_db()` 用 `ALTER TABLE ADD COLUMN` 后补的（历史库升级路径）。所以
#: `expected_schema()` 必须把它们补进期望结构，否则会把正常库误报成"陈旧"。
_USERS_ALTERED_COLUMNS = (
    "notes_disk_id INTEGER",
    "notes_path TEXT NOT NULL DEFAULT ''",
    # ── 认证体系 v2.0（v1.11.0）──
    # token_version：无状态 JWT 的吊销手段。改密码 / 踢人 / 禁用时 +1，
    # 旧令牌的 `ver` 声明与之不匹配即视为已吊销（见 jwt_utils）。
    "token_version INTEGER NOT NULL DEFAULT 0",
    # TOTP 双因素认证。`totp_secret` 存的是**AES-256-GCM 包裹后**的密文
    # （见 keyring_crypto.seal_secret），绝不能明文落库。
    "totp_secret TEXT",
    "totp_enabled INTEGER NOT NULL DEFAULT 0",
    "totp_required INTEGER NOT NULL DEFAULT 0",
    "totp_confirmed_at TEXT",
    # 恢复码：存 SHA256 哈希（JSON 数组），明文只在生成时展示一次。
    "totp_recovery_hashes TEXT",
    # 认证体系 v2.0：客户端本地配置加密用的 DEK（**已用主密钥包裹**）。
    # 客户端首次登录时生成 DEK 上传，服务端用 MK 包裹后存这里；
    # 之后每次启动向服务端要回（经 ECDH 加密通道），用于解密本地配置文件。
    # 空值表示该用户尚未初始化 DEK（老账号首次登录时补建）。
    "wrapped_dek TEXT",
)


def expected_schema() -> dict[str, str]:
    """
    返回当前代码期望的表结构（表名 → 建表 SQL）。

    返回的建表 SQL **已包含 `init_db()` 通过 ALTER 追加的列**，可直接与库里
    `sqlite_master.sql` 做列定义级比较。
    """
    users = _CREATE_USERS.rstrip()
    if not users.endswith(")"):
        raise AssertionError("users 建表语句格式变化，请同步 expected_schema()")
    extra = ",\n    " + ",\n    ".join(_USERS_ALTERED_COLUMNS)
    users = users[:-1].rstrip().rstrip(",") + extra + "\n)"
    return {
        "users": users,
        "virtual_disks": _CREATE_VIRTUAL_DISKS,
        "user_permissions": _CREATE_USER_PERMISSIONS,
        "sessions": _CREATE_SESSIONS,
        "config": _CREATE_CONFIG,
        "media_repair_tasks": _CREATE_MEDIA_REPAIR_TASKS,
        "file_changes": _CREATE_FILE_CHANGES,
        "offline_download_tasks": _CREATE_OFFLINE_TASKS,
        "offline_download_items": _CREATE_OFFLINE_ITEMS,
        "offline_download_settings": _CREATE_OFFLINE_SETTINGS,
        "ssh_groups": _CREATE_SSH_GROUPS,
        "ssh_connections": _CREATE_SSH_CONNECTIONS,
        # v1.11.0 认证体系 v2.0
        "refresh_tokens": _CREATE_REFRESH_TOKENS,
        # v1.12.0 同账号远程终端
        "remote_devices": _CREATE_REMOTE_DEVICES,
        "remote_terminal_sessions": _CREATE_REMOTE_TERMINAL_SESSIONS,
    }


def expected_indexes() -> list[str]:
    """返回当前代码期望的索引 DDL 清单"""
    return list(_INDEXES)


async def _migrate_users_drop_username_unique(db: aiosqlite.Connection) -> None:
    """
    去掉 `users.username` 的列级 UNIQUE 约束（v1.5.0 反馈修复）。

    **为什么必须去掉**：软删除（AGENTS.md §5.2 要求 `deleted_at`）保留历史行，
    而列级 UNIQUE 不区分是否删除 ⇒ 被删账号的用户名被永久占用，管理员删了账号
    却无法用同名重建，报的是数据库原始错误 —— 用户反馈的「账号删除后添加相同
    账号会报错」就是这么来的。

    去掉之后，"活跃账号不重名"由部分唯一索引
    `users_username_active_uidx ... WHERE deleted_at IS NULL` 保证，业务语义不变。

    SQLite 不支持 `ALTER TABLE ... DROP CONSTRAINT`，只能**重建表**
    （建新表 → 拷贝数据 → 替换）。

    ⚠ 曾尝试用 `PRAGMA writable_schema` 直接改写 sqlite_master 里的建表语句
    （不碰数据、更快），**实测不可行**：它会留下悬空的自动索引
    （`sqlite_autoindex_users_1`），之后任何访问都报
    `malformed database schema ... orphan index`，而且**当时不抛异常**、
    看上去"成功"了。因此本函数只走重建表路径 —— 这是 SQLite 官方推荐的
    schema 变更方式。
    """
    async with db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ) as cur:
        row = await cur.fetchone()
    if not row or not row[0]:
        return
    create_sql = row[0]
    # 幂等：新结构里 username 已无 UNIQUE，直接返回。
    # ⚠ 必须先剥掉 `--` 注释再判断 —— 建表语句里可能带说明文字
    # （如 `username TEXT NOT NULL, -- 去掉了原来的 UNIQUE`），
    # 直接搜 "UNIQUE" 子串会误判成"还没迁移"，导致重复重建表。
    if not re.search(
        r"username\s+TEXT\s+NOT\s+NULL\s+UNIQUE",
        _strip_sql_comments(create_sql),
        re.IGNORECASE,
    ):
        return
    logger.info("检测到 users.username 仍有 UNIQUE 列约束，开始重建表迁移")
    await _rebuild_users_table(db, columns_sql=_USERS_COLUMNS_SQL)


def _strip_sql_comments(sql: str) -> str:
    """去掉 SQL 里的 `--` 行注释与 `/* */` 块注释（用于结构判断）"""
    no_line = re.sub(r"--[^\n]*", " ", sql)
    return re.sub(r"/\*.*?\*/", " ", no_line, flags=re.DOTALL)


#: 新表列定义（与上方 `_CREATE_USERS` 保持一致，去掉 UNIQUE）。
#: 供 `_rebuild_users_table` 兜底路径使用 —— 必须是普通常量，
#: 早先写成 `async def` 被同步调用，返回了未 await 的协程，兜底路径直接失效。
#: 重建 users 表时的**完整**列定义。
#:
#: ⚠⚠ 必须与 `expected_schema()["users"]` 保持一致（17 列）⚠⚠
#: 历史缺陷：这里曾只写 10 个旧列，而 `_rebuild_users_table` 是「建新表 → 拷这 10 列
#: → 换名」。当 `init_db()` 先 ALTER 补齐 7 个认证列、随后因 `users.username`
#: 仍带 UNIQUE 而触发重建时，重建会把刚加的 `token_version` / `totp_*` /
#: `wrapped_dek` **全部删掉**，导致 `bump_token_version` 报
#: `no such column: token_version`，而「再重启一次又好了」——极难排查。
#: 新增列时**必须同步本常量**，否则重建路径会把新列吃掉。
_USERS_COLUMNS_SQL = (
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "username TEXT NOT NULL, "
    "password_hash TEXT NOT NULL, "
    "role TEXT NOT NULL DEFAULT 'user', "
    "enabled INTEGER NOT NULL DEFAULT 1, "
    "created_at TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, "
    "deleted_at TEXT, "
    "notes_disk_id INTEGER, "
    "notes_path TEXT NOT NULL DEFAULT '', "
    "token_version INTEGER NOT NULL DEFAULT 0, "
    "totp_secret TEXT, "
    "totp_enabled INTEGER NOT NULL DEFAULT 0, "
    "totp_required INTEGER NOT NULL DEFAULT 0, "
    "totp_confirmed_at TEXT, "
    "totp_recovery_hashes TEXT, "
    "wrapped_dek TEXT"
)


async def _rebuild_users_table(db: aiosqlite.Connection, columns_sql: str) -> None:
    """
    重建 users 表（保数据）：建 `users_new` → 拷贝 → 替换 → 重建索引。

    这是 SQLite 官方推荐的 schema 变更方式（不支持 DROP CONSTRAINT）。
    主键 id 原样拷贝 —— 其它表按 `user_id` 整数引用，**绝不能重新分配**。
    任何失败都整体回滚，保证数据不动。
    """
    try:
        await db.execute("BEGIN")
        await db.execute("DROP INDEX IF EXISTS users_username_idx")
        await db.execute(f"CREATE TABLE users_new ({columns_sql})")
        # ── 动态列拷贝（避免旧缺陷）──
        # 老库可能还没有 token_version / totp_* / wrapped_dek；
        # 新库则全部都有。硬编码列表会在「老库」因未知列报错、
        # 在「新库」把认证列丢掉（S-5 缺陷根因）。
        # 改为读两边实际列，只拷交集，缺失的新列由 DEFAULT 填充。：老库可能还没有 token_version / totp_* / wrapped_dek。
        # 硬编码列表会在「老库」上因未知列报错，在「新库」上又把认证列丢掉
        # （后者是 S-5 缺陷的根因）。改为读取当前表实际列，只拷两边都有的列，
        # 缺失的新列由 DDL 的 DEFAULT 填充 —— 既兼容老库，也不丢新数据。
        async with db.execute("PRAGMA table_info(users)") as _cur:
            _old_cols = [r[1] async for r in _cur]
        async with db.execute("PRAGMA table_info(users_new)") as _cur:
            _new_cols = {r[1] async for r in _cur}
        _copy = [c for c in _old_cols if c in _new_cols]
        _cols_sql = ", ".join(_copy)
        await db.execute(
            f"INSERT INTO users_new ({_cols_sql}) SELECT {_cols_sql} FROM users"
        )
        await db.execute("DROP TABLE users")
        await db.execute("ALTER TABLE users_new RENAME TO users")
        await db.commit()
        logger.info("运行时迁移：已重建 users 表并移除 username UNIQUE 约束（v1.5.0）")
    except Exception as e:  # noqa: BLE001
        await db.rollback()
        logger.error("重建 users 表失败（数据未改动）：%s", e)


#: sessions 表的列定义（与上方 `_CREATE_SESSIONS` 保持一致，去掉 UNIQUE）。
#: 供 `_rebuild_sessions_table` 使用。
_SESSIONS_COLUMNS_SQL = (
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "user_id INTEGER NOT NULL, "
    "session_id TEXT NOT NULL, "
    "jwt_token_hash TEXT NOT NULL, "
    "expires_at TEXT NOT NULL, "
    "created_at TEXT NOT NULL, "
    "updated_at TEXT NOT NULL, "
    "deleted_at TEXT"
)


async def _migrate_sessions_drop_session_id_unique(db: aiosqlite.Connection) -> None:
    """
    去掉 `sessions.session_id` 的列级 UNIQUE 约束（v1.10.26 修复）。

    **为什么必须去掉**：`sessions` 是软删除表（AGENTS.md §5.2 要求 `deleted_at`），
    而列级 UNIQUE 不区分是否删除。`auth_service.login()` 与 `refresh_token()` 的
    流程都是「先 `revoke()`（只置 deleted_at，行仍在）→ 再 `create()` 用同一
    session_id 插入」⇒ 必然撞约束，表现为：

      - 同一会话第二次登录 → 500 `UNIQUE constraint failed: sessions.session_id`
      - `POST /api/v1/auth/refresh` 续期 → 恒定 500（token 续期彻底不可用）

    去掉之后，"活跃会话不重 session_id" 由部分唯一索引
    `sessions_session_active_uidx ... WHERE deleted_at IS NULL` 保证，
    业务语义不变（`find_by_session_id` 本来就只查活跃行）。

    与 `_migrate_users_drop_username_unique` 同一套做法：SQLite 不支持
    DROP CONSTRAINT，只能重建表；**不用** `PRAGMA writable_schema`（会留下
    悬空自动索引，见该函数注释中的事故记录）。
    """
    async with db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='sessions'"
    ) as cur:
        row = await cur.fetchone()
    if not row or not row[0]:
        return
    create_sql = row[0]
    # 幂等：新结构里 session_id 已无 UNIQUE，直接返回。
    # 必须先剥注释再判断（建表语句里可能带说明文字）。
    if not re.search(
        r"session_id\s+TEXT\s+NOT\s+NULL\s+UNIQUE",
        _strip_sql_comments(create_sql),
        re.IGNORECASE,
    ):
        return
    logger.info("检测到 sessions.session_id 仍有 UNIQUE 列约束，开始重建表迁移")
    await _rebuild_sessions_table(db)


async def _rebuild_sessions_table(db: aiosqlite.Connection) -> None:
    """
    重建 sessions 表（保数据）：建 `sessions_new` → 拷贝 → 替换。

    主键 id 原样拷贝；任何失败整体回滚，保证会话数据不动。
    """
    try:
        await db.execute("BEGIN")
        await db.execute("DROP INDEX IF EXISTS sessions_session_id_idx")
        await db.execute(f"CREATE TABLE sessions_new ({_SESSIONS_COLUMNS_SQL})")
        await db.execute(
            "INSERT INTO sessions_new (id, user_id, session_id, jwt_token_hash,"
            " expires_at, created_at, updated_at, deleted_at)"
            " SELECT id, user_id, session_id, jwt_token_hash,"
            " expires_at, created_at, updated_at, deleted_at FROM sessions"
        )
        await db.execute("DROP TABLE sessions")
        await db.execute("ALTER TABLE sessions_new RENAME TO sessions")
        await db.commit()
        logger.info(
            "运行时迁移：已重建 sessions 表并移除 session_id UNIQUE 约束（v1.10.26）"
        )
    except Exception as e:  # noqa: BLE001
        await db.rollback()
        logger.error("重建 sessions 表失败（数据未改动）：%s", e)


async def _dedupe_active_usernames(db: aiosqlite.Connection) -> None:
    """
    把"活跃行重名"收敛掉，保证部分唯一索引能建立。

    正常情况下不会出现（旧约束就不允许），但历史脏数据可能导致。策略：
    同名活跃行中保留 `id` 最小的那条，其余标记为软删除（不物理删数据）。
    """
    try:
        async with db.execute(
            "SELECT username FROM users WHERE deleted_at IS NULL"
            " GROUP BY username HAVING COUNT(*) > 1"
        ) as cur:
            dupes = [r[0] async for r in cur]
        if not dupes:
            return
        now = datetime.now(timezone.utc).isoformat()
        for username in dupes:
            async with db.execute(
                "SELECT id FROM users WHERE username = ? AND deleted_at IS NULL"
                " ORDER BY id",
                (username,),
            ) as cur:
                ids = [r[0] async for r in cur]
            for keep_alive_id in ids[1:]:
                await db.execute(
                    "UPDATE users SET deleted_at = ?, updated_at = ? WHERE id = ?",
                    (now, now, keep_alive_id),
                )
            logger.warning(
                "运行时迁移：用户名 %s 存在 %d 条活跃记录，已软删除多余的 %d 条"
                "（保留 id=%s）",
                username, len(ids), len(ids) - 1, ids[0],
            )
        await db.commit()
    except Exception as e:  # noqa: BLE001
        logger.error("活跃用户名去重失败：%s", e)


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(_CREATE_USERS)
        await db.execute(_CREATE_VIRTUAL_DISKS)
        await db.execute(_CREATE_USER_PERMISSIONS)
        # 注：v1.x 移除"笔记目录权限"概念——所有登录用户均可使用笔记功能；
        # 每个用户的笔记目录由 users.notes_disk_id / notes_path 字段独立配置；
        # 历史 notes_permissions 表保留（不再读写），不影响新部署。
        await db.execute(_CREATE_SESSIONS)
        await db.execute(_CREATE_CONFIG)
        await db.execute(_CREATE_MEDIA_REPAIR_TASKS)
        # v1.7.0：文件变更日志（挂载云盘的增量同步基础）
        await db.execute(_CREATE_FILE_CHANGES)
        # v1.8.0：离线下载（任务 / 可下载项 / 账号级默认目录）
        await db.execute(_CREATE_OFFLINE_TASKS)
        await db.execute(_CREATE_OFFLINE_ITEMS)
        await db.execute(_CREATE_OFFLINE_SETTINGS)
        # v1.10.0：远程 SSH/SFTP 连接配置（服务端只存档，不建连接）
        await db.execute(_CREATE_SSH_GROUPS)
        await db.execute(_CREATE_SSH_CONNECTIONS)
        # v1.11.0 认证体系 v2.0：Refresh Token 表
        await db.execute(_CREATE_REFRESH_TOKENS)
        # v1.12.0：同账号远程终端（在线设备 + 审计）
        await db.execute(_CREATE_REMOTE_DEVICES)
        await db.execute(_CREATE_REMOTE_TERMINAL_SESSIONS)

        # ── 运行时迁移：v1.10.2 为 ssh_connections 补 mode 列 ──
        async with db.execute("PRAGMA table_info(ssh_connections)") as cur:
            ssh_columns = [row[1] async for row in cur]
        if ssh_columns and "mode" not in ssh_columns:
            await db.execute(
                "ALTER TABLE ssh_connections ADD COLUMN mode TEXT NOT NULL DEFAULT 'ssh'"
            )

        # ── 运行时迁移：为 users 表添加缺失字段（已存在则跳过）──
        async with db.execute("PRAGMA table_info(users)") as cur:
            columns = [row[1] async for row in cur]
        if "notes_disk_id" not in columns:
            await db.execute("ALTER TABLE users ADD COLUMN notes_disk_id INTEGER")
        if "notes_path" not in columns:
            await db.execute("ALTER TABLE users ADD COLUMN notes_path TEXT NOT NULL DEFAULT ''")
        # v1.11.0 认证体系 v2.0：token 吊销版本号 + TOTP 相关字段
        if "token_version" not in columns:
            await db.execute(
                "ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0"
            )
        if "totp_secret" not in columns:
            await db.execute("ALTER TABLE users ADD COLUMN totp_secret TEXT")
        if "totp_enabled" not in columns:
            await db.execute(
                "ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0"
            )
        if "totp_required" not in columns:
            await db.execute(
                "ALTER TABLE users ADD COLUMN totp_required INTEGER NOT NULL DEFAULT 0"
            )
        if "totp_confirmed_at" not in columns:
            await db.execute("ALTER TABLE users ADD COLUMN totp_confirmed_at TEXT")
        if "totp_recovery_hashes" not in columns:
            await db.execute(
                "ALTER TABLE users ADD COLUMN totp_recovery_hashes TEXT"
            )
        if "wrapped_dek" not in columns:
            await db.execute("ALTER TABLE users ADD COLUMN wrapped_dek TEXT")

        # ── 运行时迁移：去掉 users.username 的 UNIQUE 列约束（v1.5.0）──
        # 必须在建索引之前执行：老库的列约束仍在时，
        # `CREATE UNIQUE INDEX ... WHERE deleted_at IS NULL` 不受影响，
        # 但"同名的已删除行 + 活跃行"会因列级 UNIQUE 而无法共存 —— 那正是
        # 用户反馈的「账号删除后重建同名会报错」。SQLite 不支持 DROP CONSTRAINT，
        # 只能重建表。
        await _migrate_users_drop_username_unique(db)

        # 去重保护：部分唯一索引要求"活跃行"用户名唯一，先把历史脏数据收敛掉
        await _dedupe_active_usernames(db)

        # ── 运行时迁移：去掉 sessions.session_id 的 UNIQUE 列约束（v1.10.26）──
        # 必须建索引之前执行。原因：软删除 + 列级 UNIQUE 互相打架 ——
        # 同一会话二次登录 / refresh 续期都会撞 sessions.session_id 唯一约束。
        await _migrate_sessions_drop_session_id_unique(db)

        for idx in _INDEXES:
            await db.execute(idx)

        # v1.1.6：完全移除 sync_configs 表（同步配置改为客户端本地存储）
        exists = None
        async with db.execute(
            "SELECT name FROM sqlite_master"
            " WHERE type='table' AND name='sync_configs'"
        ) as cur:
            exists = await cur.fetchone()
        if exists:
            await db.execute("DROP TABLE IF EXISTS sync_configs")
            await db.execute("DROP INDEX IF EXISTS sync_configs_user_id_idx")
            logger.info("运行时迁移：已删除 sync_configs 表（v1.1.6）")
        # v1.4.0：幂等初始化媒体修复配置默认键（已存在则跳过，不覆盖管理员设置）
        now = datetime.now(timezone.utc).isoformat()
        default_configs = [
            (MEDIA_REPAIR_ENABLED_KEY, "0"),
            (MEDIA_REPAIR_TRANSCODE_KEY, "0"),
        ]
        for key, value in default_configs:
            async with db.execute(
                "SELECT 1 FROM config WHERE key = ? AND deleted_at IS NULL", (key,)
            ) as cur:
                if await cur.fetchone() is None:
                    await db.execute(
                        "INSERT INTO config (key, value, created_at, updated_at)"
                        " VALUES (?, ?, ?, ?)",
                        (key, value, now, now),
                    )
                    logger.info("运行时迁移：初始化配置键 %s=%s（v1.4.0）", key, value)
        await db.commit()


async def get_db() -> aiosqlite.Connection:
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    try:
        yield db
    finally:
        await db.close()
