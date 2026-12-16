import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
PROJECT_DIR = BASE_DIR.parent

DB_PATH = str(PROJECT_DIR / "jflove-db" / "jflove-dev.db")
LOG_DIR = str(BASE_DIR / "logs")
# v1.9.0：临时文件统一收敛。
#   - 进程级统一临时根 TEMP_ROOT（build/tmp）；
#   - 上传分片在 TEMP_ROOT/upload（旧 build/upload_tmp 仅用于迁移/兼容）；
#   - 磁盘级统一隐藏根 TEMP_DIR_NAME（每虚拟磁盘根一个，下分 offline/repair）。
LEGACY_UPLOAD_TEMP_DIR = str(BASE_DIR / "build" / "upload_tmp")
TEMP_ROOT = str(BASE_DIR / "build" / "tmp")
UPLOAD_TEMP_DIR = str(BASE_DIR / "build" / "tmp" / "upload")
#: 磁盘根下的统一隐藏临时目录名（文件列表不展示、接口路径段拒绝）
TEMP_DIR_NAME = ".jflove-tmp"
#: 统一临时根内的分类子目录
TEMP_OFFLINE_SUBDIR = "offline"
TEMP_REPAIR_SUBDIR = "repair"

JWT_ALGORITHM = "ES256"
# ── 认证体系 v2.0（v1.11.0）───────────────────────────────────────
# 设计依据：`文档记录/设计文档/v1.11.0.md`「认证体系 v2.0」章节。
#
# 令牌职责分离（RFC 6749 语义）：
#   - Access Token：**无状态**、短命、不落库、靠自然过期撤销；
#   - Refresh Token：一次性、落库（只存 SHA256）、可立即吊销、用于无感续约。
JWT_EXPIRE_DEFAULT_SECONDS = 3600
# Access Token 硬上限 = 1 小时。**不可通过任何配置或客户端请求突破** ——
# 客户端传更大的 requested_ttl_seconds 会被 clamp 到此值（原先上限 30 天已废弃）。
JWT_EXPIRE_MAX_SECONDS = 3600
# 硬下限 = 60 秒（防止恶意客户端请求 0 秒导致登录立即失效）
JWT_EXPIRE_MIN_SECONDS = 60
# 兼容老代码引用：JWT_EXPIRE_HOURS 仍可被 import，但内部只读默认秒数派生
JWT_EXPIRE_HOURS = JWT_EXPIRE_DEFAULT_SECONDS // 3600
SESSION_EXPIRE_HOURS = 24
SESSION_KEY_SALT = b"jflove-v1"

# JWT 签名密钥持久化路径。**不再每次启动随机生成** —— 否则服务端一重启
# 所有已签发令牌全部验签失败（表现为「每次更新服务端都要重新登录」）。
# 仅持久化**签名密钥**；session_key 仍只留内存（前向保密，AGENTS.md §9.2 第 6 条）。
JWT_KEY_PATH = os.getenv(
    "JFLOVE_JWT_KEY_PATH",
    str(PROJECT_DIR / "jflove-db" / "jwt-signing-key.pem"),
)

# Refresh Token 有效期（秒）：**服务端统一策略，固定 30 天滚动续期**。
# 每次 /auth/renew 轮换都会重新签发满 30 天的 refresh token，
# 因此同一设备只要在 30 天内使用过就不会掉登录。
# 客户端**不再**选择时长（登录页的"登录有效期"下拉已移除），
# `requested_ttl_seconds` 只影响 Access Token（仍被 clamp 到 1 小时）。
REFRESH_TOKEN_EXPIRE_DEFAULT_SECONDS = 30 * 24 * 3600
# 保留上下限常量供内部校验/测试引用；当前策略恒为 30 天。
REFRESH_TOKEN_EXPIRE_MIN_SECONDS = 24 * 3600
REFRESH_TOKEN_EXPIRE_MAX_SECONDS = 30 * 24 * 3600

# ── 登录限流 / 防爆破 ────────────────────────────────────────────
# 按 (username, 客户端 IP) 双维度计数。登录与密钥交换**两处都限**：
# 攻击者可以自行完成密钥交换后直接爆破 login，只限 login 不够。
LOGIN_MAX_FAILURES = 5                 # 连续失败次数上限
LOGIN_LOCKOUT_SECONDS = 15 * 60        # 触顶后锁定时长（秒）
LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60  # 失败计数滑动窗口（秒）
KEY_EXCHANGE_MAX_PER_MINUTE = 30       # 单 IP 每分钟密钥交换次数上限

# ── 请求信封重放防护（v1.11.4 安全修复）──────────────────────────
#: 请求明文里的 `_ts`（毫秒时间戳）允许的最大偏差（秒）
REQUEST_TS_TOLERANCE_SECONDS = 120
#: 密文信封 / `_nonce` 的短期去重窗口（秒）
REQUEST_REPLAY_WINDOW_SECONDS = 120

# ── OpenAPI 文档（v1.11.4）────────────────────────────────────────
#: 默认关闭 /docs、/redoc、/openapi.json；需要时用环境变量显式开启
DOCS_ENABLED = os.getenv("JFLOVE_DOCS_ENABLED", "").strip().lower() in (
    "1", "true", "yes", "on",
)
#: 初始化管理员的一次性引导口令（环境变量，未设置则启动时随机生成并打印一次）
#: 空串表示未通过环境变量指定，由 auth_service 首次调用时随机生成。
INIT_ADMIN_TOKEN = os.getenv("JFLOVE_INIT_ADMIN_TOKEN", "").strip()

# ── TOTP（RFC 6238）──────────────────────────────────────────────
TOTP_ISSUER = "JFLove"
TOTP_DIGITS = 6                  # 验证码位数
TOTP_INTERVAL = 30               # 时间步长（秒）
TOTP_WINDOW = 1                  # 允许前后偏移的步数（±30 秒容错）
TOTP_CHALLENGE_TTL_SECONDS = 300  # 中间态 challenge_token 有效期（秒）
TOTP_MAX_ATTEMPTS = 3            # 单个 challenge 连续验证失败上限
TOTP_RECOVERY_CODE_COUNT = 8     # 恢复码数量（防管理员锁死）

# ── 本地配置加密（KEK/DEK 信封）────────────────────────────────────
# 服务端主密钥：包裹 TOTP secret 与客户端 DEK。持久化、权限 600。
MASTER_KEY_PATH = os.getenv(
    "JFLOVE_MASTER_KEY_PATH",
    str(PROJECT_DIR / "jflove-db" / "master-key.pem"),
)

HOST = os.getenv("JFLOVE_HOST", "0.0.0.0")
PORT = int(os.getenv("JFLOVE_PORT", "8989"))

# ── 媒体修复（v1.4.0）────────────────────────────────────────────
# config 表配置键（服务端配置，三端共享，管理员可配、立即生效）
MEDIA_REPAIR_ENABLED_KEY = "media_repair_enabled"          # 总开关："0" 关闭（默认）/ "1" 开启
MEDIA_REPAIR_TRANSCODE_KEY = "media_repair_allow_transcode"  # 重编码子开关："0" 关闭（默认）/ "1" 开启
MEDIA_REPAIR_CONCURRENT_KEY = "media_repair_max_concurrent"  # 并发数上限（空 = 自动基线）
# 修复并发数自动基线：按 CPU 核数推导（留一核给系统），最少 1
MEDIA_REPAIR_AUTO_CONCURRENT_BASE = max(1, (os.cpu_count() or 2) - 1)
# 并发数硬上限：防止管理员误配过高拖垮服务端
MEDIA_REPAIR_CONCURRENT_HARD_MAX = 8
# ffmpeg 无输出超时（秒）：超过视为卡死，强制终止（防僵尸/孤儿进程）
MEDIA_REPAIR_NO_OUTPUT_TIMEOUT = 30
# 修复并发等待超时（秒）：并发满时等待超过此值则放弃（防请求长时间挂起，M3）
MEDIA_REPAIR_WAIT_TIMEOUT = 30
# ffmpeg stdout 管道读取块大小（与流式分帧对齐）
MEDIA_REPAIR_PIPE_CHUNK_SIZE = 64 * 1024
# fMP4 init 段补读上限（字节）：首块可能只有 ftyp 无 moov，累加读取直到出现
# moov 或达到该上限，防止无限累加（v1.4.1）
MEDIA_REPAIR_INIT_MAX = 4 * 1024 * 1024

# ── 媒体修复 v1.4.2（手动离线修复）──────────────────────────────
# 修复产物隐藏目录名（位于原文件同目录，文件列表不展示，路径段访问一律拒绝）
REPAIR_DIR_NAME = ".jflove-repair"
# 修复执行中的临时产物后缀（完成前写临时名，成功后 rename 为正式产物）
REPAIR_TEMP_SUFFIX = ".repairing.mp4"
# 修复产物统一扩展名（fMP4）
REPAIR_OUTPUT_EXT = ".mp4"
# 修复中心轮询建议间隔（秒，文档约定，服务端不强约束）
REPAIR_POLL_INTERVAL = 2.5
# 损坏文件播放拒绝错误码前缀（/stream 415 detail 以此开头，三端据此弹修复引导）
MEDIA_NEEDS_REPAIR_CODE = "[MEDIA_NEEDS_REPAIR]"
# 修复进度 DB 节流间隔（秒）：执行中按产物大小估算进度，低于该间隔不写库
REPAIR_PROGRESS_THROTTLE = 1.0

# ── 离线下载 v1.8.0（网址分析 + 媒体抓取）─────────────────────────
# 设计依据：`文档记录/设计文档/v1.8.0.md` §2.6.2「固定常量」段。
#
# 默认值/硬边界在此定义；**超时三项已改为管理员可配**（v1.8.2，键见 OFFLINE_*_TIMEOUT_KEY），
# 其余仍为不可由管理员配置的实现常量；可配项走 config 表（键见 OFFLINE_*_KEY）。
# 目标目录内的隐藏临时目录名（文件列表不展示、路径段访问一律拒绝）
OFFLINE_DIR_NAME = ".jflove-download"
# 单次分析总预算默认值（秒，含无头浏览器启动与页面等待）；管理员可配（30~180）
OFFLINE_ANALYZE_TOTAL_TIMEOUT = 90.0
# ready 清单有效期（秒）：媒体地址普遍带签名，久放必失效
OFFLINE_ANALYSIS_TTL = 600.0
# 同址分析结果复用窗口（秒）：窗口内直接复用 items（AC-208）
OFFLINE_ANALYSIS_REUSE_TTL = 600.0
# 分析队列排队上限（超出直接拒绝创建，避免任务无限堆积）
OFFLINE_QUEUE_MAX = 20
# 图片分页追加最大页数
OFFLINE_MAX_IMAGE_PAGES = 20
# 单任务分片并发（不把带宽/磁盘吃满）
OFFLINE_SEGMENT_CONCURRENCY = 4
# 出站重定向最大跳数（每跳都必须重新做 SSRF 校验）
OFFLINE_MAX_REDIRECTS = 5
# 出站各类响应体上限（字节）
OFFLINE_HTML_MAX_BYTES = 5 * 1024 * 1024
OFFLINE_IMAGE_MAX_BYTES = 20 * 1024 * 1024
OFFLINE_SEGMENT_MAX_BYTES = 8 * 1024 * 1024
OFFLINE_PLAYLIST_MAX_BYTES = 2 * 1024 * 1024
# 出站超时默认值（秒）：建立连接 / 读取；管理员可配（5~30 / 15~120）
OFFLINE_CONNECT_TIMEOUT = 15.0
OFFLINE_READ_TIMEOUT = 60.0
# 进度落库节流（秒）
OFFLINE_PROGRESS_THROTTLE = 1.0
# 无头浏览器闲置回收（秒）
OFFLINE_BROWSER_IDLE_SECONDS = 60.0
# 图片过小阈值（像素）：宽高都小于该值的图视为统计像素/图标，不进入清单
OFFLINE_MIN_IMAGE_SIDE = 50
# 磁盘预检余量系数（要求剩余空间 ≥ 预估 × 该系数）
OFFLINE_DISK_SAFETY_FACTOR = 1.2
# 出站统一 UA（不伪装成浏览器 UA）
OFFLINE_USER_AGENT = "JFLove-OfflineDownload/1.8 (+self-hosted)"

# config 表配置键（服务端全局策略，仅管理员可改；**不含账号级目录**）
OFFLINE_ENABLED_KEY = "offline_download_enabled"             # 总开关："1" 开（默认）/ "0" 关（管理员应急熔断）
OFFLINE_DEEP_ANALYZE_KEY = "offline_download_deep_analyze"   # 深度分析（无头浏览器）开关
OFFLINE_MAX_CONCURRENT_KEY = "offline_download_max_concurrent"    # 下载并发（1~4）
OFFLINE_MAX_FILE_SIZE_KEY = "offline_download_max_file_size_mb"   # 单文件体积上限（MB）
OFFLINE_MAX_ITEMS_KEY = "offline_download_max_items"              # 单次清单项数上限
OFFLINE_MAX_IMAGES_KEY = "offline_download_max_images"            # 单页图片张数上限
OFFLINE_ANALYZE_TIMEOUT_KEY = "offline_download_analyze_timeout_s"  # v1.8.2 解析总预算（秒，30~180）
OFFLINE_CONNECT_TIMEOUT_KEY = "offline_download_connect_timeout_s"  # v1.8.2 出站连接超时（秒，5~30）
OFFLINE_READ_TIMEOUT_KEY = "offline_download_read_timeout_s"        # v1.8.2 出站读取超时（秒，15~120）
# 配置项默认值与硬边界（服务端校验，不信任客户端）
OFFLINE_DEFAULT_MAX_CONCURRENT = 2
OFFLINE_HARD_MAX_CONCURRENT = 4
OFFLINE_DEFAULT_MAX_FILE_SIZE_MB = 4096
OFFLINE_HARD_MAX_FILE_SIZE_MB = 102400
# v1.8.2 超时配置的默认值与硬边界（秒）
OFFLINE_DEFAULT_ANALYZE_TIMEOUT_S = 90
OFFLINE_MIN_ANALYZE_TIMEOUT_S = 30
OFFLINE_MAX_ANALYZE_TIMEOUT_S = 180
OFFLINE_DEFAULT_CONNECT_TIMEOUT_S = 15
OFFLINE_MIN_CONNECT_TIMEOUT_S = 5
OFFLINE_MAX_CONNECT_TIMEOUT_S = 30
OFFLINE_DEFAULT_READ_TIMEOUT_S = 60
OFFLINE_MIN_READ_TIMEOUT_S = 15
OFFLINE_MAX_READ_TIMEOUT_S = 120
OFFLINE_DEFAULT_MAX_ITEMS = 50
OFFLINE_HARD_MAX_ITEMS = 200
OFFLINE_DEFAULT_MAX_IMAGES = 200
OFFLINE_HARD_MAX_IMAGES = 1000

# ── 大文件断点续传 / 临时文件清理（v1.9.0；v1.9.1 精简为 3 个可配置键）──
# config 表键（仅管理员可改；TTL 是**唯一来源**：会话过期、清理保护、客户端过期提示共用）
UPLOAD_RESUME_TTL_KEY = "upload_resume_ttl_hours"            # 临时文件期限（小时，1~168）：续传有效期 + 清理保护期
UPLOAD_CLEANUP_ENABLED_KEY = "upload_cleanup_enabled"        # 自动清理总开关："1"/"0"（只管自动；手动清理不受限）
UPLOAD_CLEANUP_INTERVAL_KEY = "upload_cleanup_interval_minutes"  # 自动清理周期（分钟，5~1440）

# v1.9.0 遗留键（v1.9.1 起不再读取、也不再下发默认值；仅保留常量与校验，
# 让仍在运行旧版客户端的请求不报错）。行为固定为：清理全部客户端类型、
# 每用户会话上限 8、合并并发 1、分片并发 2；孤儿保留期并入 UPLOAD_RESUME_TTL_KEY。
UPLOAD_CLEANUP_CLIENT_TYPES_KEY = "upload_cleanup_client_types"
UPLOAD_ORPHAN_TTL_KEY = "upload_orphan_ttl_hours"
UPLOAD_MAX_SESSIONS_PER_USER_KEY = "upload_max_sessions_per_user"
UPLOAD_MERGE_CONCURRENCY_KEY = "upload_merge_concurrency"
UPLOAD_CHUNK_CONCURRENCY_KEY = "upload_chunk_concurrency"
#: 遗留键集合：只做格式校验，不参与运行时行为
UPLOAD_LEGACY_KEYS = (
    UPLOAD_CLEANUP_CLIENT_TYPES_KEY,
    UPLOAD_ORPHAN_TTL_KEY,
    UPLOAD_MAX_SESSIONS_PER_USER_KEY,
    UPLOAD_MERGE_CONCURRENCY_KEY,
    UPLOAD_CHUNK_CONCURRENCY_KEY,
)

# 默认值与硬边界（服务端校验，不信任客户端）
UPLOAD_DEFAULT_RESUME_TTL_HOURS = 24
UPLOAD_MIN_RESUME_TTL_HOURS = 1
UPLOAD_MAX_RESUME_TTL_HOURS = 168
UPLOAD_DEFAULT_CLEANUP_INTERVAL_MINUTES = 60
UPLOAD_MIN_CLEANUP_INTERVAL_MINUTES = 5
UPLOAD_MAX_CLEANUP_INTERVAL_MINUTES = 1440
UPLOAD_DEFAULT_ORPHAN_TTL_HOURS = 24
UPLOAD_MIN_ORPHAN_TTL_HOURS = 1
UPLOAD_MAX_ORPHAN_TTL_HOURS = 168
UPLOAD_DEFAULT_MAX_SESSIONS_PER_USER = 8
UPLOAD_MIN_MAX_SESSIONS_PER_USER = 1
UPLOAD_MAX_MAX_SESSIONS_PER_USER = 64
UPLOAD_DEFAULT_MERGE_CONCURRENCY = 1
UPLOAD_MAX_MERGE_CONCURRENCY = 4
UPLOAD_DEFAULT_CHUNK_CONCURRENCY = 2
UPLOAD_MAX_CHUNK_CONCURRENCY = 8
#: 合法客户端类型
UPLOAD_CLIENT_TYPES = ("app", "desktop", "web", "unknown")
#: 单分片硬上限（字节）：防弱服务端被超大分片放大内存
UPLOAD_MAX_CHUNK_SIZE = 1024 * 1024
#: 客户端默认分片大小（文档口径；实际由客户端常量决定）
UPLOAD_DEFAULT_CHUNK_SIZE_KB = 512
#: 进度记录保留时长（秒）：与会话 TTL 同源，供客户端迟到查询 done/failed
UPLOAD_PROGRESS_TTL_SECONDS = UPLOAD_DEFAULT_RESUME_TTL_HOURS * 3600

#: 各配置键默认值（config GET 缺省注入、清理读取）
#: v1.9.1：只保留 3 个真正可配的键；遗留键不再下发，避免管理端出现"隐形配置"
UPLOAD_CONFIG_DEFAULTS = {
    UPLOAD_RESUME_TTL_KEY: str(UPLOAD_DEFAULT_RESUME_TTL_HOURS),
    UPLOAD_CLEANUP_ENABLED_KEY: "1",
    UPLOAD_CLEANUP_INTERVAL_KEY: str(UPLOAD_DEFAULT_CLEANUP_INTERVAL_MINUTES),
}

Path(LOG_DIR).mkdir(parents=True, exist_ok=True)
Path(TEMP_ROOT).mkdir(parents=True, exist_ok=True)
Path(UPLOAD_TEMP_DIR).mkdir(parents=True, exist_ok=True)
