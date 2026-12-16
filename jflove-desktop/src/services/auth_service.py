"""
认证服务模块

封装与后端认证相关的所有操作：
  - X25519 密钥交换（建立会话密钥）
  - 管理员存在性检查
  - 管理员初始化
  - 用户登录 / 令牌刷新
  - 退出登录
  - 会话持久化（JSON 文件）与免登录恢复

v1.1.5 重构：
  - 用 JSON 文件存储（USER_DATA_DIR/storage/session.json）替代 QSettings
  - 用户数据保存在 %APPDATA%/JFLove/ 下，程序退出不丢失
  - 提供从旧 QSettings 的一次性数据迁移
"""

import base64
import hashlib
import hmac
import os
import time

from src.config.settings import LOCAL_STORAGE_DIR
from src.utils import local_crypto
from src.utils.crypto import generate_x25519_keypair, derive_session_key
from src.utils.http_client import ApiError, http_client
from src.utils.session import session_manager
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: 会话变化监听器（桥在导入时注册，用于把新快照推给渲染层）
#: 回调必须无参、必须自行捕获异常 —— 这里逐个包 try，
#: 避免某个监听器抛错把续约流程整个打断。
_session_listeners: list = []


def register_session_listener(listener) -> None:
    """
    注册"会话快照已变化"回调（幂等）。

    :param listener: 无参可调用对象
    """
    if listener not in _session_listeners:
        _session_listeners.append(listener)


def _notify_session_changed() -> None:
    """通知所有监听器会话快照已更新（单个失败不影响其余）。"""
    for listener in list(_session_listeners):
        try:
            listener()
        except Exception as exc:  # noqa: BLE001
            logger.warning("会话变化回调失败: %s", type(exc).__name__)


# ── 会话持久化文件路径 ────────────────────────────────
_SESSION_FILE = os.path.join(LOCAL_STORAGE_DIR, "session.json")

# ── 旧 QSettings 键名（v1.1.5 之前用，仅用于数据迁移） ──
_LEGACY_SESSION_KEYS = {
    "server_url": "session/server_url",
    "token": "session/token",
    "username": "session/username",
    "role": "session/role",
    "user_id": "session/user_id",
    "expires_at": "session/expires_at",
    "local_max_seconds": "session/local_max_seconds",
}

# ── session.json 键名 ─────────────────────────────────
_SKEY_SERVER_URL = "server_url"
_SKEY_TOKEN = "token"
_SKEY_USERNAME = "username"
_SKEY_ROLE = "role"
_SKEY_USER_ID = "user_id"
_SKEY_EXPIRES_AT = "token_expires_at"
# v1.11.0 认证体系 v2.0：一次性刷新令牌（用于无感主动续约）
_SKEY_REFRESH_TOKEN = "refresh_token"

# 迁移标记：确保只执行一次
_MIGRATION_DONE_MARKER = "_migration_completed_v1_1_5"


def _decode_token_exp(token: str) -> float:
    """
    不校验签名地解码 JWT，提取 exp 声明（过期时间）。

    :param token: JWT 字符串
    :returns: Unix 时间戳（秒），解码失败返回 0
    """
    try:
        import base64
        parts = token.split(".")
        if len(parts) != 3:
            return 0
        payload_b64 = parts[1] + "=="
        import json as _json
        payload = _json.loads(base64.urlsafe_b64decode(payload_b64))
        return float(payload.get("exp", 0))
    except Exception:
        return 0


# ── JSON 文件读写 ────────────────────────────────────

def _read_session_file() -> dict:
    """
    从 session.json 读取持久化数据。

    v1.11.2：统一走 `local_crypto.read_json` —— 密文解密；明文旧文件**就地迁移**。
    **不再有明文降级分支**：keyring 不可用时由 `storage/.local-dek`（0600）兜底，
    宁可让用户重新登录，也不把登录凭据明文写盘。

    :returns: 字典，文件不存在或损坏时返回空字典
    """
    try:
        data = local_crypto.read_json(_SESSION_FILE, {})
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001 - 解密失败必须响亮但不阻塞启动
        logger.error(
            "session.json 解密失败（%s）：需要重新登录。若反复出现，"
            "请检查 storage/.local-dek 与系统密钥库是否一致",
            type(exc).__name__,
        )
        return {}


def _write_session_file(data: dict) -> None:
    """
    将字典原子写入 session.json（AES-256-GCM 信封，权限 0600）。

    v1.11.2：**删除明文降级 fallback**。加密失败只记录错误日志，不再落明文。

    :param data: 要持久化的数据字典
    """
    try:
        local_crypto.write_json(_SESSION_FILE, data)
    except Exception as exc:  # noqa: BLE001
        # 不写明文：宁可丢失持久化（用户下次需重新登录），也不泄漏 JWT
        logger.error("写入加密版 session.json 失败（%s）：本次会话不会持久化", type(exc).__name__)


# ── 数据迁移（v1.1.5：从旧 QSettings / 旧文件路径迁移到用户目录） ──

def _migrate_legacy_data() -> None:
    """
    一次性迁移旧版本（v1.1.4 及更早）的数据到新用户数据目录。

    迁移源（按优先级）：
      1. QSettings（Windows 注册表）：会话信息（token、server_url 等）
      2. 旧 `jflove-desktop/storage/server_history.json`：服务端地址历史

    迁移目标：
      1. `USER_DATA_DIR/storage/session.json`
      2. `USER_DATA_DIR/storage/server_history.json`

    迁移条件：目标文件尚不存在（不覆盖已有数据）。
    迁移后：在 session.json 中写入 _migration_completed_v1_1_5 = true，
            后续启动不再重复迁移。
    """
    session_data = _read_session_file()
    # 已迁移过 or 目标文件已有数据 → 跳过
    if session_data.get(_MIGRATION_DONE_MARKER):
        return

    migrated = False

    # ── 迁移 1：从 QSettings 读取旧会话数据 ──
    try:
        from PySide6.QtCore import QSettings
        from src.config.settings import APP_NAME, APP_ORG
        s = QSettings(APP_ORG, APP_NAME)

        qsettings_data = {}
        for key, qkey in _LEGACY_SESSION_KEYS.items():
            val = s.value(qkey)
            if val is not None:
                qsettings_data[key] = val

        if qsettings_data:
            # 映射旧键名 → 新键名
            mapping = {
                "server_url": _SKEY_SERVER_URL,
                "token": _SKEY_TOKEN,
                "username": _SKEY_USERNAME,
                "role": _SKEY_ROLE,
                "user_id": _SKEY_USER_ID,
                "expires_at": _SKEY_EXPIRES_AT,
            }
            for old_key, new_key in mapping.items():
                if old_key in qsettings_data and new_key not in session_data:
                    session_data[new_key] = qsettings_data[old_key]

            if not session_data.get(_MIGRATION_DONE_MARKER):
                migrated = True
                logger.info("已从旧 QSettings 迁移会话数据到 %s", _SESSION_FILE)
    except Exception as exc:
        logger.warning("从 QSettings 迁移数据失败（不影响启动）: %s", exc)

    # ── 迁移 2：从旧 storage/server_history.json 迁移地址历史 ──
    try:
        # 旧路径：开发目录下的 storage，或 _MEIPASS 下的 storage
        old_history_paths = []
        # 尝试当前目录（开发模式）
        old_history_paths.append(
            os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                "storage",
                "server_history.json",
            )
        )
        # 尝试 _MEIPASS（旧打包模式）
        if hasattr(__import__("sys"), "_MEIPASS"):
            import sys as _sys
            old_history_paths.append(
                os.path.join(_sys._MEIPASS, "storage", "server_history.json")
            )

        new_history_file = os.path.join(LOCAL_STORAGE_DIR, "server_history.json")
        if not os.path.exists(new_history_file):
            for old_path in old_history_paths:
                if os.path.exists(old_path):
                    import shutil
                    os.makedirs(os.path.dirname(new_history_file), exist_ok=True)
                    shutil.copy2(old_path, new_history_file)
                    logger.info("已从 %s 迁移服务端地址历史到 %s", old_path, new_history_file)
                    migrated = True
                    break
    except Exception as exc:
        logger.warning("迁移地址历史失败（不影响启动）: %s", exc)

    # ── 标记迁移完成 ──
    if migrated:
        session_data[_MIGRATION_DONE_MARKER] = True
        _write_session_file(session_data)
    else:
        # 即使无数据可迁移，也写入标记防止重复扫描
        session_data[_MIGRATION_DONE_MARKER] = True
        _write_session_file(session_data)


# ── 会话持久化（替代 QSettings） ──────────────────────

def _save_session() -> None:
    """将当前会话信息持久化到 session.json。"""
    data = session_manager.to_dict()
    _write_session_file(data)


def _clear_saved_session() -> None:
    """清除 session.json 中的会话信息（保留迁移标记）。"""
    # v1.11.2 复核 G-5：必须用 read_json_or_none —— 它才会在解密失败时**落标记**。
    # 早先只查 is_undecryptable()，而 _read_session_file 走 read_json 不落标记
    # ⇒ 守卫恒为假，登出仍会把不可解的旧凭据覆盖成一份"只剩偏好"的新密文。
    readable, _existing = local_crypto.read_json_or_none(_SESSION_FILE)
    if not readable:
        logger.warning("session.json 无法解密，跳过清理写入以免覆盖旧数据")
        return
    data = _read_session_file()
    # 只保留迁移标记（登录有效期下拉已移除，不再有需保留的用户偏好）
    keep_keys = {_MIGRATION_DONE_MARKER}
    cleaned = {k: v for k, v in data.items() if k in keep_keys}
    _write_session_file(cleaned)


def _is_session_accepted_by_server() -> bool:
    """
    向服务端确认当前 token 是否**仍被接受**。

    为什么必须有这一步：`try_restore_session()` 原来只检查**本地**过期时间，
    但服务端可能已经吊销该会话（用户登出、改了密码、管理员禁用、换库重建），
    这时应用会"假装已登录"进入主界面 —— 随后**每个接口都失败**，
    用户看到的是莫名其妙的报错（此前实测到连锁的 401 与"响应体解密失败"）。

    用一次轻量鉴权调用（列可访问磁盘）来判定，失败即视为会话已失效。

    :returns: True 表示服务端仍接受该会话
    """
    try:
        # 惰性导入：避免与服务层形成循环依赖
        from src.services import file_service

        file_service.list_accessible_disks()
        return True
    except Exception as exc:  # noqa: BLE001 - 任何失败都按"会话不可用"处理
        logger.info("服务端已不接受该会话：%s", exc)
        return False


def try_restore_session() -> bool:
    """
    尝试从 session.json 恢复上次的会话，并重新执行密钥交换。

    v1.11.3 修复（会话提前失效的两条断链）：
      1. **恢复 refresh_token**：此前只回填 access token，内存中的
         `refresh_token` 恒为空 ⇒ `token_manager.should_renew()` 恒 False，
         重启后 1 小时内必掉登录；
      2. **Access Token 过期不再直接清库**：先用持久化的 refresh token
         静默续约（服务端 30 天滚动），续约成功直接进主界面；
         只有续约失败（refresh 已过期/被吊销）才清会话回登录页。

    :returns: True 表示恢复成功，可以直接进入主界面；False 表示需要重新登录
    """
    data = _read_session_file()
    token = data.get(_SKEY_TOKEN, "")
    refresh = data.get(_SKEY_REFRESH_TOKEN, "")
    server_url = data.get(_SKEY_SERVER_URL, "")
    username = data.get(_SKEY_USERNAME, "")
    role = data.get(_SKEY_ROLE, "")
    user_id = data.get(_SKEY_USER_ID)
    expires_at_raw = data.get(_SKEY_EXPIRES_AT, 0)
    try:
        expires_at = float(expires_at_raw or 0)
    except (TypeError, ValueError):
        expires_at = 0.0

    if not token or not server_url:
        session_manager.clear()
        return False

    # Access Token 距离过期不足 60 秒视为已过期；此时若有 refresh token，仍可续约
    token_expired = bool(expires_at) and time.time() >= expires_at - 60
    if token_expired and not refresh:
        _clear_saved_session()
        session_manager.clear()
        return False

    try:
        # 重新执行密钥交换建立加密通道
        do_key_exchange(server_url)
        # 恢复会话信息（**必须包含 refresh_token**，否则无法自动续约）
        session_manager.token = token
        session_manager.refresh_token = refresh
        session_manager.username = username
        session_manager.role = role
        session_manager.user_id = int(user_id) if user_id is not None else None
        session_manager.token_expires_at = expires_at

        if token_expired:
            logger.info("免登录恢复：Access Token 已过期，尝试用 refresh token 续约")
            if _renew_with_saved_refresh():
                logger.info("免登录恢复会话成功: %s (role=%s)", username, role)
                return True
            logger.info("免登录恢复：续约未成功，转回登录页")
            # 失败关闭：**内存必须清空**，否则桥会按 is_logged_in() 返回"已登录"，
            # 界面直接进主界面、随后每个请求 401（死会话）。
            session_manager.clear()
            if _renew_rejected_by_server():
                _clear_saved_session()
            else:
                # 网络不可达 / 5xx：保留 30 天滚动凭据，下次联网还能恢复
                logger.info("保留本地凭据（续约失败可能只是网络不可达）")
            return False

        # 关键一步：向服务端确认 token 仍有效（见 `_is_session_accepted_by_server`）
        if not _is_session_accepted_by_server():
            logger.info("免登录恢复：服务端已不接受该会话，尝试续约")
            if _renew_with_saved_refresh():
                logger.info("免登录恢复续约成功: %s (role=%s)", username, role)
                return True
            logger.info("免登录恢复：服务端已不接受该会话，转回登录页")
            session_manager.clear()
            if _renew_rejected_by_server():
                _clear_saved_session()
            else:
                logger.info("保留本地凭据（续约失败可能只是网络不可达）")
            return False

        logger.info("免登录恢复会话成功: %s (role=%s)", username, role)
        return True
    except Exception as e:
        logger.warning("免登录恢复失败，需要重新登录: %s", e)
        # 失败关闭：内存清空；磁盘凭据只有"服务端明确拒绝"才删（见 _renew_rejected_by_server）
        session_manager.clear()
        if isinstance(e, ApiError) and int(getattr(e, "status_code", 0) or 0) in (
            400, 401, 403,
        ):
            _clear_saved_session()
        return False


def expire_session() -> None:
    """
    确认会话已失效：清空磁盘凭据 + 内存会话，并通知渲染层（v1.11.3 心跳用）。

    与 `logout()` 的区别：不调用服务端登出接口（令牌已被服务端拒绝，再调也无意义）。
    """
    _clear_saved_session()
    session_manager.clear()
    _notify_session_changed()


def was_last_renew_rejected() -> bool:
    """公开判据：上次续约是否被服务端明确拒绝（供桥的心跳使用）。"""
    return _renew_rejected_by_server()


def _renew_rejected_by_server() -> bool:
    """上次续约失败是否来自服务端的明确拒绝（401/403/400），而非网络/5xx。"""
    from src.utils import token_manager

    err = token_manager.last_error()
    return isinstance(err, ApiError) and int(getattr(err, "status_code", 0) or 0) in (
        400, 401, 403,
    )


def _renew_with_saved_refresh() -> bool:
    """
    恢复流程内的一次续约尝试；失败只记日志，不抛出。

    **必须走 `token_manager.renew_now()` 而不是直接调 `refresh_token()`**：
    直接调会经过 `http_client._build_payload()` → `token_manager.ensure_valid()`，
    在 Access 已过期时又触发一次嵌套续约；外层随后拿**旧 refresh token** 再发一次，
    服务端会判定重放并吊销该用户全部令牌（一次性令牌只能消费一次）。
    `renew_now()` 的 `_renewing` 单飞标志会拦住这次嵌套。
    """
    if not session_manager.refresh_token:
        return False
    # 延迟导入：token_manager 模块级 import auth_service，避免循环依赖
    from src.utils import token_manager

    try:
        return bool(token_manager.renew_now(force=True))
    except Exception as e:  # noqa: BLE001 - 失败由调用方决定是否清会话
        logger.info("恢复会话续约失败: %s", type(e).__name__)
        return False


def do_key_exchange(server_url: str) -> None:
    """
    与服务端执行 X25519 密钥交换，建立会话密钥。

    会话密钥仅存于内存，服务重启后需重新交换。

    :param server_url: 服务端根地址，如 http://localhost:8989
    :raises ApiError: 连接失败或交换失败
    """
    session_manager.server_url = server_url
    private_key, client_pub = generate_x25519_keypair()

    resp = http_client.post_plain("/api/v1/auth/key-exchange", {
        "client_public_key": client_pub,
        "refresh": False,
    })

    server_pub = resp["server_public_key"]
    session_id = resp["session_id"]
    session_key = derive_session_key(private_key, server_pub)

    session_manager.session_id = session_id
    session_manager.session_key = session_key
    session_manager.key_exchange_time = time.time()
    logger.info("密钥交换完成，session_id=%s", session_id)


def resync_session() -> None:
    """
    静默重新执行 X25519 密钥交换（v1.1.1 新增）。

    用途：当 http_client 收到"会话不存在或已过期"类 401 时，
    在后台透明地重建加密通道，对用户不可见。

    成功后：
      - session_manager.session_id / session_key 被替换为新值（旧的不再可用）
      - JWT (token) / username / role 等保持不变（不刷新 JWT，遵守 §9.2 PFS）
      - 不调用 _save_session：session_id 本就不持久化，且静默续约可能高频发生

    :raises ApiError: 续约失败（网络不通 / 服务端无响应等），由调用方决定后续
    """
    private_key, client_pub = generate_x25519_keypair()
    resp = http_client.post_plain("/api/v1/auth/key-exchange", {
        "client_public_key": client_pub,
        "refresh": False,
    })
    server_pub = resp["server_public_key"]
    new_session_id = resp["session_id"]
    new_session_key = derive_session_key(private_key, server_pub)

    session_manager.session_id = new_session_id
    session_manager.session_key = new_session_key
    session_manager.key_exchange_time = time.time()
    logger.info("ECDH 静默续约完成（用户无感知）")


def _refresh_proof(session_key: bytes, session_id: str, client_public_key: str) -> str:
    """
    计算刷新会话所需的旧会话密钥证明（与服务端 auth_service._refresh_proof 对齐）。

    `HMAC-SHA256(session_key, session_id + "|" + client_public_key)` 的
    URL-safe Base64（去掉 `=`）。v1.11.4：没有证明就无法顶掉别人会话。
    """
    message = (session_id + "|" + client_public_key).encode("utf-8")
    digest = hmac.new(session_key, message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def refresh_key_exchange() -> None:
    """
    使用旧会话密钥重新执行密钥交换（密钥刷新）。

    v1.11.4：必须带上旧 `X-Session-ID` 与由旧会话密钥计算的 `proof`，
    否则服务端拒绝（防只凭 X-Session-ID 顶掉受害者会话）。

    :raises ApiError: 刷新失败
    """
    old_session_id = session_manager.session_id
    old_session_key = session_manager.session_key
    private_key, client_pub = generate_x25519_keypair()

    proof = (
        _refresh_proof(old_session_key, old_session_id, client_pub)
        if old_session_key and old_session_id else ""
    )
    resp = http_client.post_plain("/api/v1/auth/key-exchange", {
        "client_public_key": client_pub,
        "refresh": True,
        "proof": proof,
    }, headers={"X-Session-ID": old_session_id} if old_session_id else None)

    server_pub = resp["server_public_key"]
    new_session_id = resp["session_id"]
    new_session_key = derive_session_key(private_key, server_pub)

    session_manager.session_id = new_session_id
    session_manager.session_key = new_session_key
    session_manager.key_exchange_time = time.time()
    logger.info("密钥刷新完成，新 session_id=%s", new_session_id)


def check_admin_exists() -> bool:
    """
    检查服务端是否已存在管理员账号。

    :returns: True 表示管理员已存在
    :raises ApiError: 请求失败
    """
    resp = http_client.get_plain("/api/v1/auth/admin-exists")
    return resp.get("exists", False)


def init_admin(username: str, password: str, bootstrap_token: str = "") -> None:
    """
    初始化系统管理员账号（仅限系统首次使用时调用）。

    v1.11.4：必须提供服务端一次性引导口令（启动日志 / `jflove-db/init-admin-token.txt`
    或环境变量 `JFLOVE_INIT_ADMIN_TOKEN`），否则服务端 403。

    :param username: 管理员用户名（3-20 个字符）
    :param password: 管理员密码（至少 8 个字符）
    :param bootstrap_token: 一次性引导口令
    :raises ApiError: 创建失败
    """
    http_client.post("/api/v1/auth/init-admin", {
        "username": username,
        "password": password,
        "bootstrap_token": bootstrap_token,
    })
    logger.info("管理员账号初始化成功: %s", username)


def login(username: str, password: str) -> dict | None:
    """
    使用用户名和密码登录，成功后写入 session_manager 并持久化到 session.json。

    v1.11.3：登录有效期下拉已移除，客户端不再上传 `requested_ttl_seconds`；
    Access Token 固定 1 小时，长期登录由服务端 refresh token（30 天滚动）承担。

    :param username: 用户名
    :param password: 密码
    :raises ApiError: 登录失败
    """
    resp = http_client.post("/api/v1/auth/login", {
        "username": username,
        "password": password,
    })

    # v1.11.0 认证体系 v2.0：登录是**两步状态机**，本函数只处理可直接登录的情况。
    # 需要 TOTP 时返回中间态字典，由调用方（UI/桥）引导用户完成第二步。
    status = resp.get("status", "ok")
    if status in ("totp_required", "totp_setup_required"):
        logger.info("登录需两步验证: %s（status=%s）", username, status)
        return {
            "status": status,
            "challenge_token": resp.get("challenge_token", ""),
            "secret_base32": resp.get("secret_base32", ""),
            "provisioning_uri": resp.get("provisioning_uri", ""),
            "expires_in": resp.get("expires_in", 0),
            "message": resp.get("message", ""),
        }

    _apply_login_result(resp, username)
    logger.info("用户登录成功: %s (role=%s)", username, session_manager.role)
    return None


def _apply_login_result(resp: dict, username: str) -> None:
    """
    把一次成功的登录/验证响应写入会话状态并持久化。

    :param resp: 服务端返回的登录结果（含 token / refresh_token / 用户信息）
    :param username: 用户名（服务端未返回时兜底）
    """
    token = resp["token"]
    session_manager.token = token
    session_manager.refresh_token = resp.get("refresh_token", "")
    session_manager.username = resp.get("username", username)
    session_manager.role = resp.get("role", "user")
    session_manager.user_id = resp.get("user_id")
    session_manager.token_expires_at = _decode_token_exp(token)
    if resp.get("expires_in"):
        # 以服务端返回的 expires_in 为准（它已 clamp 到 ≤1 小时）
        import time as _t

        session_manager.token_expires_at = _t.time() + int(resp["expires_in"])
    _save_session()
    # v1.11.0：登录成功后把本地 DEK 同步到服务端（供换设备恢复）。
    #
    # ⚠ 必须**异步**执行：该同步含「先查后写」两次网络往返，
    # 若放在登录主路径上同步等待，服务端响应慢时会把登录界面卡住几秒。
    # 后台线程执行 + 失败只记日志（本机仍可用 keyring 副本解密）。
    import threading

    threading.Thread(
        target=_sync_dek_with_server, daemon=True, name="jf-dek-sync",
    ).start()


def _sync_dek_with_server() -> None:
    """
    把本地 DEK 同步到服务端（若服务端还没有）。

    设计意图：DEK 平时只存本机密钥库；同步一份（服务端用主密钥包裹）
    是为了「换电脑后仍能解密旧配置备份」。

    **失败一律不抛出**：同步失败只影响换机恢复能力，
    本机登入与本地解密必须照常工作。

    安全说明：走 `http_client.post`（加密信封 + ECDH 通道），DEK 不以明文上网。
    """
    try:
        from src.utils import local_crypto

        # 先问服务端状态，三种情况分别处理：
        #   ① 有可用 DEK   → 取回覆盖本地（换机恢复：新机器 keyring 是空的）
        #   ② 有但解不开   → 明确告警，**不覆盖**（否则会永久丢失旧 DEK）
        #   ③ 还没有       → 上传本地 DEK
        existing = http_client.get("/api/v1/users/me/dek", {})

        if existing.get("decrypt_failed"):
            # M-1：服务端有包裹值但主密钥解不开 —— 必须让用户知道，
            # 不能静默当成"没有 DEK"然后覆盖（那会让旧配置永久不可解）。
            logger.error(
                "服务端 DEK 无法解包（主密钥可能已更换）：本地加密配置将无法解密。"
                "如需重置，请由用户在「设置」中确认后操作。"
            )
            return

        if existing.get("has_dek") and existing.get("dek"):
            # **v1.11.2 第五轮复核 C 方案：本版本不执行「从服务端接管 DEK」。**
            #
            # 为什么暂时关闭：`save_dek_from_server` 会重加密 storage 下所有配置，
            # 属于**不可逆写路径**。该路径在四轮独立复核里反复暴露原子性/回滚缺陷
            # （S-1/S-2 → G-1/G-2 → D-5 → R-2 → F-1/F-2），根因是「换钥 + 全量重写」
            # 这一设计本身对断电/部分失败极其敏感。
            #
            # 因此本版本：**只上传本机 DEK（保留换机恢复所需的备份），不自动接管服务端 DEK**。
            # 真正的换机恢复留到下个版本，用「显式用户操作 + 可回滚事务」重做。
            # 这样即便服务端已有一把 DEK，也不会在本机静默换钥 —— 数据始终用本机现有钥可解。
            logger.info(
                "服务端已有 DEK；本版本不自动接管（避免不可逆换钥），"
                "本地继续使用当前密钥"
            )
            return

        if existing.get("has_dek"):
            # 有包裹值但服务端没给明文（异常态）→ 不动本地
            return

        dek = local_crypto.get_or_create_dek()
        http_client.post(
            "/api/v1/users/me/dek",
            {"dek": local_crypto.dek_to_b64(dek)},
        )
        logger.info("本地 DEK 已同步到服务端（用于换设备恢复）")
    except Exception as e:  # noqa: BLE001
        # 不阻断登录；但**必须保留完整原因**——`save_dek_from_server` 会区分
        # 「已回滚（数据仍可解）」与「回滚未完全成功（可能不可解）」，
        # 只打 type(e).__name__ 会把后者吞成 "RuntimeError"（复核 G-4）。
        logger.error(
            "本地 DEK 同步失败（本次登录可继续，但本地配置可能受影响）: %s", e,
        )


def verify_totp(challenge_token: str, code: str) -> None:
    """
    登录第二步：提交 TOTP 验证码完成登录。

    :param challenge_token: 第一步返回的中间态令牌
    :param code: 6 位验证码或恢复码
    :raises ApiError: 验证码错误 / 中间态失效
    """
    resp = http_client.post("/api/v1/auth/totp/verify", {
        "challenge_token": challenge_token,
        "code": code,
    })
    _apply_login_result(resp, resp.get("username", ""))
    logger.info("两步验证通过，登录成功: %s", session_manager.username)


def confirm_totp_setup(challenge_token: str, code: str) -> list[str]:
    """
    登录第二步（另一分支）：完成 TOTP 首次配置。

    :param challenge_token: 第一步返回的中间态令牌
    :param code: 认证器显示的 6 位验证码
    :returns: 一次性恢复码列表（**只返回这一次**，必须提示用户保存）
    :raises ApiError: 验证码错误 / 中间态失效
    """
    resp = http_client.post("/api/v1/auth/totp/setup", {
        "challenge_token": challenge_token,
        "code": code,
    })
    _apply_login_result(resp, resp.get("username", ""))
    logger.info("TOTP 配置完成: %s", session_manager.username)
    return resp.get("recovery_codes", [])


def refresh_token() -> None:
    """
    刷新 JWT 令牌，延长登录有效期。

    :raises ApiError: 刷新失败（令牌已过期或无效）
    """
    resp = http_client.post("/api/v1/auth/renew", {
        "refresh_token": session_manager.refresh_token,
    })
    token = resp["token"]
    session_manager.token = token
    # refresh token 是**一次性**的：服务端每次续约都会轮换，必须同步更新
    session_manager.refresh_token = resp.get("refresh_token", "")
    session_manager.token_expires_at = _decode_token_exp(token)
    if resp.get("expires_in"):
        import time as _t

        session_manager.token_expires_at = _t.time() + int(resp["expires_in"])
    _save_session()
    # 会话快照已变化（token exp 更新）→ 通知桥把新快照推给渲染层，
    # 否则界面里的"过期时间"会停留在登录时的 1 小时快照。
    _notify_session_changed()
    logger.info("令牌刷新成功")


def logout() -> None:
    """
    退出登录：**通知服务端吊销令牌** + 解除挂载 + 清除本地状态。

    v1.11.0 修复（S-2 残留）：原实现**只清本地**，一个网络请求都不发。
    后果：用户在桌面端点「退出登录」后，服务端的 access / refresh token
    仍然完全有效 —— 只要令牌曾泄漏，登出等于没登出。
    Web 端与移动端都会调 `/auth/logout`，只有桌面端漏了（三端不一致）。

    v1.7.0 保留：同时解除云盘挂载与自动同步 —— 否则退出登录后目录仍被接管，
    且后台线程会拿着已失效的会话反复请求。

    网络失败不阻断本地退出（用户意图是「我要退出」，不能因网络问题卡住）。
    """
    # ① 先尽力通知服务端吊销（用当前仍有效的令牌）
    if session_manager.token:
        try:
            http_client.post("/api/v1/auth/logout", {"token": session_manager.token})
            logger.info("已通知服务端吊销登录令牌")
        except Exception as e:  # noqa: BLE001
            # 不阻断：服务端不可达时仍要能本地退出
            logger.warning("登出请求发送失败（本地仍会退出）：%s", type(e).__name__)

    # ② 解除挂载与同步
    try:
        from src.services import mount_sync_service

        mount_sync_service.disable_all_vfs()
    except Exception as e:  # noqa: BLE001 - 退出登录不应因挂载清理失败而中断
        logger.warning("退出登录时解除挂载失败：%s", type(e).__name__)

    # ③ 清本地
    _clear_saved_session()
    session_manager.clear()
    logger.info("用户已退出登录")
