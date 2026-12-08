"""
用户管理控制器

处理普通用户的创建、密码修改、启用/禁用、删除操作。
所有接口均需要管理员权限，使用 ChaCha20-Poly1305 加密传输。
"""

from fastapi import APIRouter, Depends, HTTPException, Request
import aiosqlite

from src.models.database import get_db
from src.services import user_service, auth_service
from src.utils.middleware import decrypt_request_body, encrypt_response

router = APIRouter(prefix="/api/v1/users", tags=["用户管理"])


async def _require_admin(request: Request, db: aiosqlite.Connection) -> tuple:
    """
    校验请求方是否为管理员，并返回用户信息和已解密的请求体。

    :param request: FastAPI 请求对象
    :param db: 数据库连接
    :returns: (用户信息字典, 解密后的请求体字典)
    :raises HTTPException: 令牌无效返回 401，非管理员返回 403
    """
    body = await decrypt_request_body(request)
    token = body.get("token", "")
    try:
        user = await auth_service.get_current_user(db, token)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可操作")
    return user, body


@router.get(
    "",
    summary="获取用户列表",
    description=(
        "获取系统中所有用户的信息（不含密码哈希）。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：管理员 JWT 令牌\n\n"
        "响应体（加密后）字段：\n"
        "- `users`：用户列表，每项含 `id`、`username`、`role`、`enabled`、`created_at`\n"
        "- `users[].totp_enabled`：是否已启用两步验证（bool）\n"
        "- `users[].totp_required`：是否被强制启用（bool；管理员恒 `true`）\n"
        "- `users[].totp_confirmed_at`：首次配置完成时间（ISO 时间字符串，未配置为 `null`）\n\n"
        "注：TOTP 三字段随列表一次返回（v1.11.2 设计 §2.1），避免管理端逐行查询（N+1）。\n"
        "目标库若还没有 `totp_*` 列（老库未迁移），按「未启用 / 未强制 / `null`」兜底，"
        "接口不会因缺列失败。"
    ),
)
async def list_users(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """列出所有用户（管理员权限）"""
    _, _ = await _require_admin(request, db)
    users = await user_service.list_users(db)
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"users": users})


@router.post(
    "",
    summary="创建普通用户",
    description=(
        "创建一个新的普通用户账号，密码使用 bcrypt 哈希存储。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：管理员 JWT 令牌\n"
        "- `username`：用户名（系统唯一；含已软删除的历史行，见删除接口说明）\n"
        "- `password`：初始密码\n\n"
        "响应体（加密后）字段：\n"
        "- `id`：新用户的主键 ID\n"
        "- `message`：操作结果描述\n\n"
        "注：重名（含同名已删除账号）返回 400 与明确文案，不会暴露数据库原始错误。"
    ),
)
async def create_user(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """创建普通用户（管理员权限）"""
    _, body = await _require_admin(request, db)
    username = body.get("username", "").strip()
    password = body.get("password", "")
    if not username or not password:
        raise HTTPException(status_code=400, detail="用户名和密码不能为空")
    try:
        user_id = await user_service.create_user(db, username, password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"id": user_id, "message": "用户添加成功"})


@router.delete(
    "/{user_id}",
    summary="删除用户",
    description=(
        "软删除指定用户账号（管理员账号不可删除）。\n\n"
        "注：`users.username` 是全局唯一约束且不区分是否删除，因此被软删除的\n"
        "用户名仍被历史行占用，无法再次创建同名账号 —— 这一点在创建接口会返回\n"
        "明确的 400 文案说明（而不是数据库原始错误）。\n\n"
        "路径参数：\n"
        "- `user_id`：目标用户 ID\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：管理员 JWT 令牌"
    ),
)
async def delete_user(
    user_id: int, request: Request, db: aiosqlite.Connection = Depends(get_db)
):
    """软删除用户（管理员权限，不可删除管理员）"""
    _, _ = await _require_admin(request, db)
    try:
        await user_service.delete_user(db, user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "用户已删除"})


@router.put(
    "/{user_id}/password",
    summary="修改用户密码",
    description=(
        "重置指定用户的密码，新密码使用 bcrypt 重新哈希存储。\n\n"
        "路径参数：\n"
        "- `user_id`：目标用户 ID\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：管理员 JWT 令牌\n"
        "- `password`：新密码"
    ),
)
async def update_password(
    user_id: int, request: Request, db: aiosqlite.Connection = Depends(get_db)
):
    """修改用户密码（管理员权限）"""
    _, body = await _require_admin(request, db)
    new_password = body.get("password", "")
    if not new_password:
        raise HTTPException(status_code=400, detail="密码不能为空")
    try:
        await user_service.update_password(db, user_id, new_password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "密码已更新"})


@router.put(
    "/{user_id}/enabled",
    summary="启用或禁用用户",
    description=(
        "切换指定用户账号的启用状态（管理员账号不可操作）。\n\n"
        "路径参数：\n"
        "- `user_id`：目标用户 ID\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：管理员 JWT 令牌\n"
        "- `enabled`：`true` 启用，`false` 禁用"
    ),
)
async def set_enabled(
    user_id: int, request: Request, db: aiosqlite.Connection = Depends(get_db)
):
    """启用或禁用用户（管理员权限，不可操作管理员）"""
    _, body = await _require_admin(request, db)
    enabled = body.get("enabled", True)
    try:
        await user_service.set_enabled(db, user_id, bool(enabled))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "状态已更新"})


# ── 认证体系 v2.0（v1.11.0）：账号自助管理 ─────────────────────────


async def _get_current_user(request: Request, db: aiosqlite.Connection) -> tuple:
    """
    校验当前登录用户（不要求管理员）。

    :param request: 请求对象
    :param db: 数据库连接
    :returns: (用户信息字典, 解密后的请求体)
    :raises HTTPException: 令牌无效 401
    """
    body = await decrypt_request_body(request)
    token = body.get("token", "")
    try:
        user = await auth_service.get_current_user(db, token)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    return user, body


@router.get(
    "/me/totp",
    summary="查询自己的两步验证状态",
    description=(
        "**管理员与普通用户都可用。**\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：当前用户的 JWT 令牌\n\n"
        "响应体（加密后）字段：\n"
        "- `enabled`：是否已启用\n"
        "- `required`：是否被强制（管理员恒为 true）\n"
        "- `confirmed_at`：配置完成时间"
    ),
)
async def my_totp_status(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """查询自己的 TOTP 状态"""
    user, _ = await _get_current_user(request, db)
    status = await user_service.get_totp_status(db, user["id"])
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, status)


@router.post(
    "/me/totp/setup",
    summary="开启自己的两步验证（第一步：获取密钥）",
    description=(
        "**管理员与普通用户都可用** —— 这是管理员自身启用 TOTP 的入口。\n\n"
        "返回密钥与 `otpauth://` URI，客户端渲染二维码；用户导入认证器后，\n"
        "再调用 `POST /users/me/totp/confirm` 提交验证码完成配置。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：当前用户 JWT 令牌\n\n"
        "响应体（加密后）字段：\n"
        "- `secret_base32`：Base32 密钥（供手动输入）\n"
        "- `provisioning_uri`：`otpauth://` URI（供二维码/深链）\n"
        "- `challenge_token`：确认步骤需要回传的令牌\n"
        "- `expires_in`：该配置会话有效期（秒）"
    ),
)
async def my_totp_setup(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """开启自己的 TOTP（获取密钥）"""
    user, _ = await _get_current_user(request, db)
    try:
        result = await user_service.begin_totp_setup(db, user["id"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, result)


@router.post(
    "/me/totp/confirm",
    summary="开启自己的两步验证（第二步：提交验证码）",
    description=(
        "验证用户确实已把密钥导入认证器，然后落库。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：当前用户 JWT 令牌\n"
        "- `challenge_token`：`me/totp/setup` 返回的令牌\n"
        "- `code`：认证器显示的 6 位验证码\n\n"
        "响应体（加密后）字段：\n"
        "- `message`：结果提示\n"
        "- `recovery_codes`：恢复码列表（**只返回这一次**，请引导用户妥善保存）"
    ),
)
async def my_totp_confirm(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """开启自己的 TOTP（确认验证码）"""
    user, body = await _get_current_user(request, db)
    challenge_token = body.get("challenge_token", "").strip()
    code = str(body.get("code", "")).strip()
    if not challenge_token or not code:
        raise HTTPException(status_code=400, detail="缺少配置令牌或验证码")
    try:
        recovery_codes = await user_service.confirm_totp_for_logged_in_user(
            db, user["id"], challenge_token, code
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {
        "message": "两步验证已启用",
        "recovery_codes": recovery_codes,
    })


@router.post(
    "/me/totp/reset",
    summary="重置自己的两步验证",
    description=(
        "**管理员与普通用户都可用。** 用于「换手机 / 认证器丢失」自救。\n\n"
        "出于安全考虑，**必须验证当前密码** —— 否则会话被劫持时\n"
        "攻击者可直接重置 TOTP 绕过两步验证。\n\n"
        "重置后本账号全部令牌立即失效，需重新登录。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：当前用户 JWT 令牌\n"
        "- `password`：当前密码（必填）"
    ),
)
async def my_totp_reset(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """重置自己的 TOTP（需验证密码）"""
    user, body = await _get_current_user(request, db)
    password = body.get("password", "")
    if not password:
        raise HTTPException(status_code=400, detail="请输入当前密码以确认身份")
    # 复用自助改密里的密码校验逻辑：先验密码，再重置
    import bcrypt

    from src.repositories import user_repository

    row = await user_repository.find_by_id(db, user["id"])
    if not row or not bcrypt.checkpw(password.encode(), row["password_hash"].encode()):
        raise HTTPException(status_code=401, detail="密码错误")
    try:
        # 自助重置：已经在上方校验了当前密码，允许目标是自己（含管理员）
        await user_service.reset_totp(db, user["id"], allow_admin_target=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "两步验证已重置，请重新登录"})


@router.post(
    "/me/password",
    summary="修改自己的密码",
    description=(
        "**管理员与普通用户都可用** —— 这是管理员自身改密码的入口。\n\n"
        "必须提供原密码（防止会话劫持后改密锁死账号）。\n"
        "改密成功后本账号全部令牌立即失效，需重新登录。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：当前用户 JWT 令牌\n"
        "- `old_password`：原密码\n"
        "- `new_password`：新密码（受强度策略约束）"
    ),
)
async def my_change_password(
    request: Request, db: aiosqlite.Connection = Depends(get_db)
):
    """修改自己的密码"""
    user, body = await _get_current_user(request, db)
    old_password = body.get("old_password", "")
    new_password = body.get("new_password", "")
    if not old_password or not new_password:
        raise HTTPException(status_code=400, detail="原密码和新密码均不能为空")
    try:
        await user_service.change_own_password(
            db, user["id"], old_password, new_password
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {
        "message": "密码已修改，请使用新密码重新登录",
    })


# ── 认证体系 v2.0（v1.11.0）：TOTP 管理 ────────────────────────────


@router.post(
    "/{user_id}/totp/reset",
    summary="重置用户的两步验证",
    description=(
        "清除指定用户的 TOTP 配置（密钥与恢复码一并清除），并强制该用户重新登录。\n\n"
        "使用场景：用户换手机 / 手机丢失 / 认证器数据丢失。\n\n"
        "**注意**：若该用户被管理员强制要求两步验证（`totp_required=1`），\n"
        "重置后其下次登录会重新进入「引导配置」流程，而不是直接放行。\n\n"
        "路径参数：\n"
        "- `user_id`：目标用户 ID\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：管理员 JWT 令牌"
    ),
)
async def reset_user_totp(
    user_id: int, request: Request, db: aiosqlite.Connection = Depends(get_db)
):
    """重置指定用户的 TOTP（管理员权限）"""
    _, _ = await _require_admin(request, db)
    try:
        result = await user_service.reset_totp(db, user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {
        "message": "两步验证已重置",
        "username": result["username"],
        "was_enabled": result["was_enabled"],
        "still_required": result["still_required"],
    })


@router.put(
    "/{user_id}/totp/required",
    summary="设置是否强制用户启用两步验证",
    description=(
        "管理员控制普通用户是否必须启用 TOTP。\n\n"
        "**管理员账号始终强制，不可通过本接口关闭。**\n\n"
        "路径参数：\n"
        "- `user_id`：目标用户 ID\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：管理员 JWT 令牌\n"
        "- `required`：`true` 强制启用，`false` 不强制"
    ),
)
async def set_user_totp_required(
    user_id: int, request: Request, db: aiosqlite.Connection = Depends(get_db)
):
    """设置用户的 TOTP 强制开关（管理员权限）"""
    _, body = await _require_admin(request, db)
    required = bool(body.get("required", True))
    try:
        await user_service.set_totp_required(db, user_id, required)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "两步验证强制设置已更新"})


@router.get(
    "/{user_id}/totp/status",
    summary="查询用户的两步验证状态",
    description=(
        "返回指定用户的 TOTP 启用/强制状态，供管理端展示。\n\n"
        "路径参数：\n"
        "- `user_id`：目标用户 ID\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：管理员 JWT 令牌\n\n"
        "响应体（加密后）字段：\n"
        "- `enabled`：是否已启用\n"
        "- `required`：是否被强制\n"
        "- `confirmed_at`：首次配置完成时间"
    ),
)
async def get_user_totp_status(
    user_id: int, request: Request, db: aiosqlite.Connection = Depends(get_db)
):
    """查询用户的 TOTP 状态（管理员权限）"""
    _, _ = await _require_admin(request, db)
    try:
        status = await user_service.get_totp_status(db, user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, status)


# ── 认证体系 v2.0：客户端本地配置加密（DEK 分发）────────────────────


@router.get(
    "/me/dek",
    summary="获取本地配置加密密钥（DEK 包裹值）",
    description=(
        "客户端用它解密本地加密的配置文件。\n\n"
        "**安全模型（KEK/DEK 信封）**：\n"
        "- DEK 由客户端生成，服务端**从不持有明文 DEK**；\n"
        "- 服务端只存 `主密钥(DEK)` 包裹值，数据库泄漏 ≠ DEK 泄漏；\n"
        "- 客户端把 DEK 存进操作系统密钥库，磁盘上只有配置文件的密文。\n\n"
        "响应体（加密后）字段：\n"
        "- `has_dek`：该用户是否已初始化 DEK\n"
        "- `dek`：**明文 DEK**（Base64，32 字节；`has_dek=false` 时为 null）。\n"
        "  它经 ECDH+ChaCha20 加密通道下发，不会以明文出现在网络上。\n"
        "  客户端收到后应写入操作系统密钥库/IndexedDB，用于解密本地配置。"
    ),
)
async def get_my_dek(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """获取自己的 DEK 包裹值"""
    user, _ = await _get_current_user(request, db)
    result = await auth_service.get_dek_package(db, user["id"])
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, result)


@router.post(
    "/me/dek",
    summary="保存本地配置加密密钥（DEK）",
    description=(
        "客户端首次登录时生成 DEK 并上传，服务端用主密钥包裹后存储。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：当前用户 JWT 令牌\n"
        "- `dek`：客户端生成的 32 字节 DEK（Base64）\n\n"
        "**注意**：DEK 一旦丢失，本地加密的配置文件将无法解密。"
        "客户端应同时把 DEK 存入操作系统密钥库作为冗余。"
    ),
)
async def set_my_dek(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """保存自己的 DEK"""
    user, body = await _get_current_user(request, db)
    dek = body.get("dek", "")
    if not dek:
        raise HTTPException(status_code=400, detail="DEK 不能为空")
    try:
        result = await auth_service.set_dek_package(db, user["id"], dek)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, result)


@router.delete(
    "/me/dek",
    summary="清除本地配置加密密钥（DEK）",
    description=(
        "**破坏性操作**：清除后客户端本地加密的配置文件将无法解密。\n\n"
        "仅在用户明确要求「重置本地加密」时调用。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：当前用户 JWT 令牌"
    ),
)
async def clear_my_dek(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """清除自己的 DEK"""
    user, _ = await _get_current_user(request, db)
    result = await auth_service.clear_dek_package(db, user["id"])
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, result)
