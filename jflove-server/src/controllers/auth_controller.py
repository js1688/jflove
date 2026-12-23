"""
认证控制器（认证体系 v2.0）

接口清单：
  - POST /api/v1/auth/key-exchange      密钥交换（明文白名单）
  - GET  /api/v1/auth/admin-exists      管理员存在性检查（明文白名单）
  - POST /api/v1/auth/init-admin        初始化管理员
  - POST /api/v1/auth/login             登录第一步（密码）
  - POST /api/v1/auth/totp/verify       登录第二步（验证码）
  - POST /api/v1/auth/totp/setup        登录时引导完成 TOTP 配置
  - POST /api/v1/auth/renew             令牌续约（refresh token 轮换）
  - POST /api/v1/auth/logout            登出
  - POST /api/v1/auth/refresh           兼容旧接口（保留，语义同 renew 的旧版）

变化要点：
  - `login` 不再是「一次给令牌」，可能返回中间态（`totp_required` / `totp_setup_required`）。
  - 新增 `renew`：客户端**主动续约**，不再依赖 401 后重试。
  - 新增 `logout`：真正清理服务端会话（旧版没有）。
  - 登录与密钥交换均接入限流。
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
import aiosqlite

from src.models.database import get_db
from src.services import auth_service
from src.utils import rate_limiter
from src.utils.middleware import decrypt_request_body, encrypt_response
from src.utils.logger import get_logger

router = APIRouter(prefix="/api/v1/auth", tags=["认证"])
logger = get_logger(__name__)


class KeyExchangeRequest(BaseModel):
    """密钥交换请求体"""
    client_public_key: str   # 客户端 X25519 公钥（Base64 编码）
    refresh: bool = False    # 是否为密钥刷新（传 true 时须携带旧 X-Session-ID）
    proof: str = ""          # 密钥刷新时必填：旧会话密钥对 (session_id|client_public_key) 的 HMAC


@router.post(
    "/key-exchange",
    summary="密钥交换",
    description=(
        "客户端与服务端进行 X25519 ECDH 密钥交换，派生 ChaCha20-Poly1305 会话密钥。\n\n"
        "- 首次交换：不携带 `X-Session-ID`，`refresh` 传 `false`。\n"
        "- 密钥刷新：携带旧 `X-Session-ID`，`refresh` 传 `true`。\n"
        "- **此接口为唯一明文接口，请求/响应均不加密。**\n"
        "- 单 IP 每分钟最多 30 次（防内存耗尽）。"
    ),
)
async def key_exchange(body: KeyExchangeRequest, request: Request):
    """密钥交换（唯一不加密的接口）"""
    client_ip = rate_limiter.get_client_ip(request)
    old_session_id = request.headers.get("X-Session-ID")
    try:
        if body.refresh and old_session_id:
            result = await auth_service.refresh_key_exchange(
                old_session_id, body.client_public_key, client_ip, body.proof
            )
        else:
            result = await auth_service.key_exchange(body.client_public_key, client_ip)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return JSONResponse(content=result)


@router.post(
    "/init-admin",
    summary="初始化管理员账号",
    description=(
        "系统首次使用时创建管理员账号。若管理员已存在则返回 400。\n\n"
        "请求体（加密后）字段：\n"
        "- `username`：管理员用户名\n"
        "- `password`：管理员密码（受强度策略约束，至少 8 位）\n"
        "- `bootstrap_token`：一次性引导口令（服务端启动日志打印的口令文件：\n"
        "  本地部署 `jflove-db/init-admin-token.txt`，Docker 部署 `/data/init-admin-token.txt`；\n"
        "  或部署时设置的环境变量 `JFLOVE_INIT_ADMIN_TOKEN`）"
    ),
)
async def init_admin(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """初始化管理员账号，系统中仅允许创建一次"""
    body = await decrypt_request_body(request)
    username = body.get("username", "").strip()
    password = body.get("password", "")
    bootstrap_token = str(
        body.get("bootstrap_token") or body.get("init_admin_token") or ""
    ).strip()
    if not username or not password:
        raise HTTPException(status_code=400, detail="用户名和密码不能为空")
    try:
        await auth_service.init_admin(db, username, password, bootstrap_token)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "管理员账号创建成功"})


@router.get(
    "/admin-exists",
    summary="检查管理员是否已存在",
    description=(
        "客户端启动时调用，判断是否需要引导用户完成初始化流程。\n\n"
        "**此接口为明文接口，不含敏感信息。**"
    ),
)
async def admin_exists(db: aiosqlite.Connection = Depends(get_db)):
    """客户端启动时检查是否存在管理员（明文，不含敏感信息）"""
    exists = await auth_service.check_admin_exists(db)
    return JSONResponse(content={"exists": exists})


@router.post(
    "/login",
    summary="用户登录（第一步：密码）",
    description=(
        "使用用户名和密码登录。\n\n"
        "**注意：本接口不保证直接返回令牌。** 响应 `status` 字段有三种取值：\n"
        "- `ok`：直接返回 `token` / `refresh_token`（未启用两步验证）\n"
        "- `totp_required`：需再调用 `POST /auth/totp/verify` 提交验证码\n"
        "- `totp_setup_required`：需先调用 `POST /auth/totp/setup` 完成配置\n\n"
        "请求体（加密后）字段：\n"
        "- `username`：用户名\n"
        "- `password`：密码\n"
        "- `requested_ttl_seconds`（可选）：请求的 Access Token 有效期。\n"
        "  **服务端硬上限 1 小时**，超过会被 clamp。Refresh Token 由服务端统一\n"
        "  按 30 天滚动签发，不受该值影响。\n\n"
        "响应体（加密后）字段（`status=ok` 时）：\n"
        "- `token`：Access Token（≤1 小时）\n"
        "- `refresh_token`：刷新令牌（一次性，用于无感续约）\n"
        "- `expires_in`：Access Token 实际有效期（秒）\n"
        "- `role` / `username` / `user_id`：账号信息"
    ),
)
async def login(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """登录第一步：校验用户名密码，决定是否进入 TOTP 流程"""
    body = await decrypt_request_body(request)
    username = body.get("username", "").strip()
    password = body.get("password", "")
    session_id = request.headers.get("X-Session-ID", "")
    client_ip = rate_limiter.get_client_ip(request)
    if not username or not password:
        raise HTTPException(status_code=400, detail="用户名和密码不能为空")

    # 可选的 TTL（秒）。非法/缺失一律视为 None，由 service 层走默认值。
    raw_ttl = body.get("requested_ttl_seconds")
    requested_ttl: int | None = None
    if raw_ttl is not None:
        try:
            requested_ttl = int(raw_ttl)
        except (TypeError, ValueError):
            requested_ttl = None

    try:
        result = await auth_service.login(
            db, username, password, session_id, requested_ttl, client_ip,
        )
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    return encrypt_response(session_id, result)


@router.post(
    "/totp/verify",
    summary="登录第二步：提交两步验证码",
    description=(
        "在 `POST /auth/login` 返回 `status=totp_required` 后调用。\n\n"
        "请求体（加密后）字段：\n"
        "- `challenge_token`：登录第一步返回的中间态令牌\n"
        "- `code`：6 位验证码，或恢复码（格式 `XXXX-XXXX`）\n"
        "- `requested_ttl_seconds`（可选）：Access Token 有效期\n\n"
        "响应体同 `POST /auth/login` 的 `status=ok` 分支。\n"
        "连续 3 次验证失败后中间态销毁，需重新登录。"
    ),
)
async def totp_verify(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """登录第二步：校验 TOTP 验证码并签发正式令牌"""
    body = await decrypt_request_body(request)
    session_id = request.headers.get("X-Session-ID", "")
    client_ip = rate_limiter.get_client_ip(request)
    challenge_token = body.get("challenge_token", "").strip()
    code = str(body.get("code", "")).strip()
    if not challenge_token:
        raise HTTPException(status_code=400, detail="缺少登录会话令牌")
    if not code:
        raise HTTPException(status_code=400, detail="验证码不能为空")

    raw_ttl = body.get("requested_ttl_seconds")
    requested_ttl: int | None = None
    if raw_ttl is not None:
        try:
            requested_ttl = int(raw_ttl)
        except (TypeError, ValueError):
            requested_ttl = None

    try:
        result = await auth_service.verify_totp_login(
            db, challenge_token, code, session_id, requested_ttl, client_ip,
        )
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    return encrypt_response(session_id, result)


@router.post(
    "/totp/setup",
    summary="登录时完成两步验证初始配置",
    description=(
        "在 `POST /auth/login` 返回 `status=totp_setup_required` 后调用。\n\n"
        "用户需把 `secret_base32` 或 `provisioning_uri` 导入认证器 App，\n"
        "然后提交一次验证码以确认配置成功。\n\n"
        "请求体（加密后）字段：\n"
        "- `challenge_token`：登录时返回的中间态令牌\n"
        "- `code`：认证器当前显示的 6 位验证码\n\n"
        "响应体：登录成功字段 + `recovery_codes`（**恢复码只返回这一次**，请引导用户保存）。"
    ),
)
async def totp_setup(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """登录时引导完成 TOTP 配置"""
    body = await decrypt_request_body(request)
    session_id = request.headers.get("X-Session-ID", "")
    client_ip = rate_limiter.get_client_ip(request)
    challenge_token = body.get("challenge_token", "").strip()
    code = str(body.get("code", "")).strip()
    if not challenge_token or not code:
        raise HTTPException(status_code=400, detail="缺少登录会话令牌或验证码")

    raw_ttl = body.get("requested_ttl_seconds")
    requested_ttl: int | None = None
    if raw_ttl is not None:
        try:
            requested_ttl = int(raw_ttl)
        except (TypeError, ValueError):
            requested_ttl = None

    try:
        result = await auth_service.confirm_totp_setup(
            db, challenge_token, code, session_id, requested_ttl, client_ip,
        )
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    return encrypt_response(session_id, result)


@router.post(
    "/renew",
    summary="令牌续约（主动续约，refresh token 轮换）",
    description=(
        "用 refresh token 换一组新令牌。**客户端应在 Access Token 到期前主动调用**，\n"
        "而不是等接口返回 401 后重试 —— 后者会打断上传/下载等长任务。\n\n"
        "安全特性：refresh token 一次性使用。若检测到重放（已用过的令牌再次出现），\n"
        "服务端会吊销该用户全部 refresh token 并要求重新登录。\n\n"
        "请求体（加密后）字段：\n"
        "- `refresh_token`：登录时获得的刷新令牌\n\n"
        "响应体（加密后）字段：\n"
        "- `token`：新 Access Token\n"
        "- `refresh_token`：**新** refresh token（旧的同时作废）\n"
        "- `expires_in`：新 Access Token 有效期（秒）"
    ),
)
async def renew(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """令牌续约"""
    body = await decrypt_request_body(request)
    session_id = request.headers.get("X-Session-ID", "")
    client_ip = rate_limiter.get_client_ip(request)
    refresh_token = body.get("refresh_token", "")
    if not refresh_token:
        raise HTTPException(status_code=400, detail="缺少刷新令牌")
    try:
        result = await auth_service.renew_tokens(
            db, refresh_token, session_id, client_ip
        )
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    return encrypt_response(session_id, result)


@router.post(
    "/logout",
    summary="登出",
    description=(
        "清理服务端会话密钥并吊销当前会话记录。\n\n"
        "客户端同时应清除本地持久化的令牌与密钥。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`（可选）：当前 Access Token\n"
        "- `refresh_token`（可选）：用于彻底吊销刷新令牌"
    ),
)
async def logout(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """登出：清理服务端会话"""
    body = await decrypt_request_body(request)
    session_id = request.headers.get("X-Session-ID", "")
    token = body.get("token", "")
    try:
        await auth_service.logout(db, session_id, token)
    except Exception as e:  # noqa: BLE001
        # 登出失败不应阻塞客户端清理本地状态
        logger.warning("登出清理异常: %s", type(e).__name__)
    # 先用会话密钥加密响应，**再**清理密钥（顺序颠倒会导致响应 401）
    response = encrypt_response(session_id, {"message": "已登出"})
    auth_service.remove_session_key(session_id)
    return response


@router.post(
    "/refresh",
    summary="（兼容）刷新 JWT 令牌",
    description=(
        "**已废弃**，请改用 `POST /auth/renew`。\n\n"
        "保留此接口仅为兼容旧客户端：内部按 renew 语义处理 ——\n"
        "请求体传 `refresh_token` 或旧的 `token`（旧 token 会按 refresh 语义查找，\n"
        "找不到则返回 401，强制客户端升级）。"
    ),
)
async def refresh_token_legacy(
    request: Request, db: aiosqlite.Connection = Depends(get_db)
):
    """兼容旧客户端的刷新接口"""
    body = await decrypt_request_body(request)
    session_id = request.headers.get("X-Session-ID", "")
    client_ip = rate_limiter.get_client_ip(request)
    refresh_token = body.get("refresh_token") or body.get("token") or ""
    if not refresh_token:
        raise HTTPException(status_code=400, detail="缺少令牌")
    try:
        result = await auth_service.renew_tokens(
            db, refresh_token, session_id, client_ip
        )
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    return encrypt_response(session_id, result)
