import asyncio
import json
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI, Request, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.models.database import init_db
from src.controllers import (
    ssh_controller,
    auth_controller,
    user_controller,
    virtual_disk_controller,
    permission_controller,
    file_controller,
    note_controller,
    config_controller,
    sync_controller,
    repair_controller,
    offline_download_controller,
    remote_terminal_controller,
)
from src.services import (
    auth_service,
    offline_download_service,
    repair_task_service,
    file_service,
    upload_cleanup_service,
    temp_root_service,
)
from src.config.settings import DOCS_ENABLED
from src.utils.crypto import encrypt
from src.utils.logger import get_logger

# 不需要加密错误响应的明文路径（密钥交换前不可能加密；健康检查不含敏感信息）
_PLAIN_PATHS = (
    "/health",
    "/api/v1/auth/key-exchange",
    "/api/v1/auth/admin-exists",
)

logger = get_logger(__name__)

#: v1.12.0：会话密钥已过期（无法解密 401 detail）时给客户端的布尔信号头。
#: 客户端据此触发静默重新 key-exchange 并重发，而不是按 JWT 401 清会话。
SESSION_EXPIRED_HEADER = "X-JFLove-Session-Expired"


def _is_plain_path(path: str) -> bool:
    """明文白名单判定（精确匹配或 `/` 边界，避免 `/healthxxx` 这类前缀误命中）。"""
    return any(path == p or path.startswith(p + "/") for p in _PLAIN_PATHS)


async def _upload_cleanup_loop() -> None:
    """
    后台定时清理上传/临时文件（v1.7.0，v1.9.0 改为 config 驱动）。

    启动后立即执行一次（与续传保障期同一 TTL，不再「启动 1 小时就清」）；
    之后按 `upload_cleanup_interval_minutes` 周期执行；清理失败只记 warning。
    清理内容：
      1. 过期内存会话（v1.9.1 起不再按客户端类型过滤，全部清理）；
      2. 上传临时根孤儿目录（UUID 目录 + 固定命名文件）；
      3. 旧 `.jflove-download` / 统一根 offline 孤儿任务目录；
      4. 合并临时文件 `.jflove-upload-<uuid>.part`（严格命名）。
    """
    while True:
        interval = 3600
        try:
            async with _repair_db_factory() as db:
                options = await upload_cleanup_service.get_options(db)
                interval = max(300, options.cleanup_interval_seconds)
                file_service.refresh_upload_limits(
                    options.merge_concurrency, options.chunk_concurrency,
                )
                await upload_cleanup_service.run_auto_cleanup(db)
                file_service.prune_merge_progress()
                # v1.11.0：清理过期的内存会话密钥与登录中间态。
                # 旧版 `_session_store` 只增不减，可被 key-exchange 撑爆内存。
                auth_service.prune_expired_sessions()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.warning("临时文件清理失败: %s", type(e).__name__)
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    logger.info("数据库初始化完成")
    # v1.11.4：首次初始化管理员需要一次性引导口令（见 auth_service.get_init_admin_token）
    try:
        async with _repair_db_factory() as db:
            if not await auth_service.check_admin_exists(db):
                token = auth_service.get_init_admin_token()
                # v1.11.5：按**实际**口令文件路径提示（容器部署挂在 /data，不是仓库 jflove-db/），
                # 口令本身仍不写日志（避免日志泄漏接管凭据）
                token_path = auth_service._init_admin_token_path()
                logger.warning(
                    "系统尚未初始化管理员：首次初始化需提供一次性引导口令"
                    "（口令文件：%s，或设置 JFLOVE_INIT_ADMIN_TOKEN）",
                    token_path,
                )
                _ = token
    except Exception:  # noqa: BLE001 - 引导口令获取失败不应阻断启动
        logger.warning("检查管理员初始化状态失败（不影响启动）")
    # v1.9.0：先迁移旧临时目录，再恢复未完成上传会话，最后按配置初始化限流
    async with _repair_db_factory() as db:
        await temp_root_service.migrate_legacy_temp_dirs(db)
        await file_service.restore_upload_sessions(db)
        options = await upload_cleanup_service.get_options(db)
        file_service.refresh_upload_limits(
            options.merge_concurrency, options.chunk_concurrency,
        )
    # v1.4.2：启动离线修复队列 worker（重启恢复：中断任务标记失败 + 清理半成品）
    await repair_task_service.start_workers(_repair_db_factory)
    # v1.8.0：启动离线下载分析/下载队列（独立 worker，与媒体修复互不抢额度）
    await offline_download_service.start_workers(_repair_db_factory)
    # v1.9.0：启动即执行一次清理（同一 TTL），之后按配置周期执行
    cleanup_task = asyncio.create_task(_upload_cleanup_loop())
    try:
        yield
    finally:
        cleanup_task.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup_task
        await offline_download_service.stop_workers()
        await repair_task_service.stop_workers()
        logger.info("服务关闭")


@asynccontextmanager
async def _repair_db_factory():
    """
    修复 worker 专用数据库连接上下文管理器（v1.4.2）。

    worker 生命周期与请求无关，不能用请求级 get_db 依赖；此处提供同构的
    异步上下文管理器（row_factory=Row，用完即关）。
    """
    import aiosqlite

    from src.config.settings import DB_PATH

    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    try:
        yield db
    finally:
        await db.close()


app = FastAPI(
    title="JFLove Server",
    version="1.12.2",
    lifespan=lifespan,
    # v1.11.4：OpenAPI 文档默认关闭（/docs、/redoc、/openapi.json 均 404）；
    # 需要时设置环境变量 JFLOVE_DOCS_ENABLED=1 显式开启。
    docs_url="/docs" if DOCS_ENABLED else None,
    redoc_url="/redoc" if DOCS_ENABLED else None,
    openapi_url="/openapi.json" if DOCS_ENABLED else None,
)

# CORS 中间件：允许浏览器端 Web 应用跨域请求
# 注：JWT 走加密 body 的 token 字段，不依赖 Cookie，因此 allow_credentials=False
# （allow_credentials=True 与 allow_origins=["*"] 在 CORS 规范中互相冲突，浏览器会拒绝）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    # v1.12.0 审查 M10：跨域（Web 端自定义服务端地址）下浏览器才能读到该布尔头
    expose_headers=[SESSION_EXPIRED_HEADER],
)


#: 读接口 POST 兼容头（v1.11.4 P2-9）：Web 端读请求改 POST + 加密 body，
#: 服务端按该头把方法改回 GET 再交给原有路由（旧客户端 GET + URL query 仍可用）。
_READ_METHOD_HEADER = "X-JFLove-Read-Method"


@app.middleware("http")
async def _post_read_compat(request: Request, call_next):
    """
    让「POST + 加密 body」的读请求命中原有 GET 路由。

    v1.11.4 P2-9：Web 端不再把加密信封放进 URL query（浏览器历史/代理日志可见），
    改为 POST body 携带；此中间件把该 POST 的 method 重写为 GET 后交给路由。
    仅接受值为 `GET` 的头，其他值不改变方法。
    """
    if (
        request.method == "POST"
        and request.headers.get(_READ_METHOD_HEADER, "").upper() == "GET"
    ):
        request.scope["method"] = "GET"
    return await call_next(request)

app.include_router(auth_controller.router)
app.include_router(user_controller.router)
app.include_router(virtual_disk_controller.router)
app.include_router(permission_controller.router)
app.include_router(file_controller.router)
app.include_router(note_controller.router)
app.include_router(config_controller.router)
app.include_router(sync_controller.router)
app.include_router(repair_controller.router)
app.include_router(offline_download_controller.router)
app.include_router(ssh_controller.router)
app.include_router(remote_terminal_controller.router)


@app.get("/health")
async def health():
    return {"status": "ok"}


def _maybe_encrypt_error(request: Request, status_code: int, detail: str) -> JSONResponse:
    """
    若请求路径属于受保护接口（非明文白名单）且会话密钥可用，把错误体加密返回。

    用途：避免错误 detail（可能含用户输入或业务细节）被企业 MITM 代理直接看见。
    无可用 session key 时退回通用 detail，避免泄露细节。

    v1.12.0：非明文白名单 + 带 X-Session-ID 但取不到会话密钥（已过期）时，
    附加 `X-JFLove-Session-Expired: 1` 响应头（仅布尔标记，不含业务数据），
    让客户端仍能识别「加密会话已过期」并静默重建 ECDH 会话。

    :param request: FastAPI Request 对象
    :param status_code: HTTP 状态码
    :param detail: 错误详情
    :returns: 加密后的 JSONResponse；明文白名单路径时返回原 detail
    """
    path = request.url.path
    if _is_plain_path(path):
        return JSONResponse(status_code=status_code, content={"detail": detail})

    session_id = request.headers.get("X-Session-ID")
    if session_id:
        session_key = auth_service.get_session_key(session_id)
        if session_key:
            ciphertext = encrypt(
                session_key,
                json.dumps({"detail": detail}, ensure_ascii=False).encode(),
            )
            return JSONResponse(status_code=status_code, content=ciphertext)
        # 有会话 ID 但密钥已过期/不存在：401 时给可识别的布尔头（不含业务内容）
        return JSONResponse(
            status_code=status_code,
            content={"detail": "请求失败"},
            headers={SESSION_EXPIRED_HEADER: "1"} if status_code == 401 else None,
        )

    # 没有可用会话密钥（首次连接 / 会话已失效）→ 通用 detail
    return JSONResponse(status_code=status_code, content={"detail": "请求失败"})


@app.exception_handler(HTTPException)
async def encrypted_http_exception_handler(request: Request, exc: HTTPException):
    """业务代码 raise 的 fastapi.HTTPException 自动加密 detail"""
    return _maybe_encrypt_error(request, exc.status_code, str(exc.detail))


@app.exception_handler(StarletteHTTPException)
async def encrypted_starlette_http_exception_handler(
    request: Request, exc: StarletteHTTPException
):
    """
    Starlette 自身抛出的 HTTPException（404 路径不匹配 / 405 方法不允许 / 等等）
    也走加密通道，避免明文 `{"detail": "Not Found"}` 暴露在响应体里。

    fastapi.HTTPException 是 starlette.HTTPException 的子类，但 FastAPI 注册
    HTTPException handler 时只匹配 fastapi.HTTPException，不会捕获 starlette
    原生抛出的实例 —— 必须额外注册此处理器。
    """
    return _maybe_encrypt_error(request, exc.status_code, str(exc.detail))


@app.exception_handler(RequestValidationError)
async def encrypted_validation_exception_handler(
    request: Request, exc: RequestValidationError
):
    """
    Pydantic 请求体/路径参数校验失败（422）也走加密通道。

    detail 默认是结构化错误数组（含字段名），虽然字段名不是用户输入数据本身，
    但企业 MITM 仍可由此推断接口结构。统一加密更稳妥。
    """
    # exc.errors() 是 list[dict]，需要可 JSON 化
    errors = exc.errors()
    detail = "请求参数校验失败"
    # 加密通道下把详细错误数组也带上，仅明文路径回退到 detail 字符串
    path = request.url.path
    if _is_plain_path(path):
        return JSONResponse(status_code=422, content={"detail": errors})
    session_id = request.headers.get("X-Session-ID")
    if session_id:
        session_key = auth_service.get_session_key(session_id)
        if session_key:
            ciphertext = encrypt(
                session_key,
                json.dumps({"detail": detail, "errors": errors},
                           ensure_ascii=False, default=str).encode(),
            )
            return JSONResponse(status_code=422, content=ciphertext)
    return JSONResponse(status_code=422, content={"detail": "请求参数校验失败"})


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """所有未捕获异常 → 加密的通用 500 响应（不泄露内部异常信息）"""
    logger.error("未处理的异常: %s %s -> %s", request.method, request.url, exc, exc_info=True)
    return _maybe_encrypt_error(request, 500, "服务器内部错误")
