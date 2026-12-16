"""
文件管理控制器

处理虚拟磁盘上的文件/目录操作，包括：
  - 目录浏览
  - 分片上传（init → chunk → complete），支持断点续传和取消
  - 文件下载
  - 文件/目录删除
  - 目录创建
  - 文件预览
  - 流式 Range 预览（v1.1.0 新增）

所有接口均使用 ChaCha20-Poly1305 加密传输，须携带 X-Session-ID 请求头。
"""

import json
import os
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
import aiosqlite

from src.config.settings import (
    REPAIR_DIR_NAME,
    TEMP_DIR_NAME,
    TEMP_REPAIR_SUBDIR,
)
from src.models.database import get_db
from src.repositories import repair_task_repository, virtual_disk_repository
from src.services import file_service, auth_service
from src.utils import media_probe
from src.utils.middleware import decrypt_request_body, encrypt_response
from src.utils.crypto import encrypt_stream_chunk, STREAM_PLAINTEXT_CHUNK_SIZE
from src.utils.logger import get_logger

router = APIRouter(prefix="/api/v1/files", tags=["文件管理"])
logger = get_logger(__name__)


def _to_int(value, default: int) -> int:
    """数值容错：非法/缺失输入返回默认值，防止异常输入触发 500（M1 修复）。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value, default: float) -> float:
    """数值容错：非法/缺失输入返回默认值，防止异常输入触发 500（M1 修复）。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


async def _get_user(request: Request, db: aiosqlite.Connection, body: dict) -> dict:
    """
    从加密请求体中提取 JWT 令牌并解析当前用户。

    安全说明：仅从已解密的请求体读取 token，**不再支持** Authorization 请求头
    兜底——避免企业 MITM 代理观察到明文 Bearer token。

    :param request: FastAPI 请求对象（保留用于后续扩展）
    :param db: 数据库连接
    :param body: 已解密的请求体字典
    :returns: 当前用户信息字典
    :raises HTTPException: 令牌无效或过期时返回 401
    """
    token = body.get("token", "")
    if not token:
        raise HTTPException(status_code=401, detail="缺少认证令牌")
    try:
        return await auth_service.get_current_user(db, token)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))


@router.get(
    "/disks",
    summary="获取可访问磁盘列表",
    description=(
        "获取当前用户可访问的虚拟磁盘列表。\n\n"
        "管理员返回全部磁盘；普通用户仅返回拥有读权限的磁盘。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n\n"
        "响应体（加密后）字段：\n"
        "- `disks`：磁盘列表，每项含 `id`、`name`、`can_write`、`can_delete`\n"
        "  （v1.4.2 新增 `can_delete`：修复功能要求写+删权限并存，三端据此\n"
        "  禁用/隐藏「修复损坏媒体」入口）"
    ),
)
async def list_accessible_disks(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """获取当前用户可访问的磁盘列表"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    disks = await file_service.list_accessible_disks(db, user["id"], user["role"])
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"disks": disks})


@router.get(
    "/list",
    summary="浏览目录",
    description=(
        "列出指定虚拟磁盘目录下的文件和子目录（目录在前，文件在后，均按名称排序）。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：虚拟磁盘 ID\n"
        "- `path`：相对路径（默认为根目录 `\"\"`）\n\n"
        "响应体（加密后）字段：\n"
        "- `files`：文件/目录列表，每项含 `name`、`is_dir`、`size`、`modified_at`"
    ),
)
async def list_files(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """列出目录内容"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    disk_id = int(body.get("disk_id", 0))
    rel_path = body.get("path", "")
    try:
        files = await file_service.list_files(db, user["id"], user["role"], disk_id, rel_path)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"files": files})


@router.post(
    "/upload/init",
    summary="初始化分片上传",
    description=(
        "创建分片上传会话，返回 `upload_id` 供后续分片上传使用。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：目标虚拟磁盘 ID\n"
        "- `path`：目标目录相对路径\n"
        "- `filename`：文件名\n"
        "- `file_size`：文件总大小（字节）\n"
        "- `total_chunks`：总分片数\n"
        "- `file_hash`：文件 SHA256 哈希值（用于完整性校验）\n"
        "- `mtime`：可选，源文件的修改时间（Unix 时间戳，浮点秒）。"
        "若提供，服务端会在合并完成后还原文件 mtime，避免目录同步时反复"
        "重传同一文件\n\n"
        "响应体（加密后）字段：\n"
        "- `upload_id`：上传会话 ID（UUID）"
    ),
)
async def init_upload(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """初始化分片上传（v1.9.0：指纹幂等 + 返回已收分片）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    disk_id = int(body.get("disk_id", 0))
    rel_path = body.get("path", "")
    filename = body.get("filename", "").strip()
    file_size = int(body.get("file_size", 0))
    total_chunks = int(body.get("total_chunks", 1))
    file_hash = body.get("file_hash", "")
    client_type = str(body.get("client_type") or "").strip().lower()
    mtime_raw = body.get("mtime")
    mtime = float(mtime_raw) if mtime_raw not in (None, "", 0) else None
    if not filename or not file_hash:
        raise HTTPException(status_code=400, detail="filename 和 file_hash 不能为空")
    # v1.9.0（D27/F54）：强制新协议，旧客户端明确提示升级，不静默接受
    if client_type not in ("app", "desktop", "web"):
        raise HTTPException(
            status_code=409,
            detail="服务端已升级，请升级客户端后重试",
        )
    try:
        result = await file_service.init_upload_ex(
            db, user["id"], user["role"], disk_id, rel_path,
            filename, file_size, total_chunks, file_hash, mtime,
            client_type=client_type,
        )
    except (PermissionError, ValueError) as e:
        status = 403 if isinstance(e, PermissionError) else 400
        raise HTTPException(status_code=status, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, result)


@router.post(
    "/upload/status",
    summary="查询上传会话状态（v1.9.0）",
    description=(
        "返回会话是否存在、已收/缺失分片、过期时间；客户端据此只补缺失分片。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `upload_id`：上传会话 ID"
    ),
)
async def upload_status(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """查询上传会话状态（归属校验；不存在/他人会话统一返回 exists=false）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    upload_id = str(body.get("upload_id") or "")
    info = file_service.upload_status(upload_id, user["id"])
    session_id = request.headers.get("X-Session-ID", "")
    if info is None:
        return encrypt_response(session_id, {
            "exists": False, "state": "expired", "upload_id": upload_id,
            "received_chunks": [], "missing_chunks": [], "total_chunks": 0,
            "file_size": 0, "expires_at": 0.0, "expired": True,
            "client_type": "unknown",
        })
    return encrypt_response(session_id, info)


@router.post(
    "/upload/chunk",
    summary="上传单个分片",
    description=(
        "上传文件的某一个分片数据，可乱序上传，支持断点续传（已上传分片重传会覆盖）。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `upload_id`：上传会话 ID\n"
        "- `chunk_index`：分片索引（从 0 开始）\n"
        "- `chunk_data`：分片数据（Base64 编码）"
    ),
)
async def upload_chunk(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """上传单个文件分片（验证 upload_id 归属当前用户）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    upload_id = body.get("upload_id", "")
    chunk_index = int(body.get("chunk_index", 0))
    import base64
    chunk_data = base64.b64decode(body.get("chunk_data", ""))
    # 防权限绕过：upload_id 必须由当前用户创建（非法者即便拿到 upload_id 也不能写入）
    if not file_service.is_upload_owned_by(upload_id, user["id"]):
        raise HTTPException(status_code=403, detail="无权操作该上传会话")
    try:
        await file_service.upload_chunk(upload_id, chunk_index, chunk_data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": f"分片 {chunk_index} 已接收"})


@router.post(
    "/upload/complete",
    summary="完成分片上传",
    description=(
        "合并所有已上传分片，校验 SHA256 哈希，写入目标路径，清理临时文件。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `upload_id`：上传会话 ID\n\n"
        "响应体（加密后）字段：\n"
        "- `message`：操作结果描述\n"
        "- `path`：服务端最终文件绝对路径"
    ),
)
async def complete_upload(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """异步受理合并（v1.9.0；客户端轮询 upload/progress 获取 done/failed）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    upload_id = str(body.get("upload_id") or "")
    session_id = request.headers.get("X-Session-ID", "")
    if body.get("async_mode") is True:
        # v1.9.0（D27）：新客户端异步受理 + 轮询 progress
        owned = (
            file_service.is_upload_owned_by(upload_id, user["id"])
            or file_service.is_progress_owned_by(upload_id, user["id"])
        )
        if not owned:
            raise HTTPException(status_code=403, detail="无权操作该上传会话")
        result = await file_service.submit_merge(upload_id, db)
        if result is None:
            raise HTTPException(status_code=400, detail="上传会话不存在或已过期")
        return encrypt_response(session_id, result)

    # 过渡兼容（v1.9.0 仅保留一个版本）：已通过 init 新协议校验、但 complete 未传
    # async_mode 的客户端仍走同步合并；新客户端必须传 async_mode=true。
    # 旧客户端在 init 阶段即被 409 拒绝，不会走到这里。
    if not file_service.is_upload_owned_by(upload_id, user["id"]):
        raise HTTPException(status_code=403, detail="无权操作该上传会话")
    try:
        dest = await file_service.complete_upload(upload_id, db)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return encrypt_response(session_id, {"message": "上传完成", "path": dest})


@router.post(
    "/upload/progress",
    summary="查询分片合并进度",
    description=(
        "大文件合并（`upload/complete`）可能持续数分钟，客户端用本接口轮询显示进度，"
        "避免用户误以为卡死。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `upload_id`：上传会话 ID\n\n"
        "响应体（加密后）字段：\n"
        "- `state`：`queued` / `merging` / `done` / `failed` / `unknown`\n"
        "- `processed` / `total`：已处理分片数 / 总分片数\n"
        "- `percent`：0-100（按字节算）\n"
        "- `elapsed_seconds`：当前阶段已耗时\n"
        "- `file_size`：文件总字节数"
    ),
)
async def upload_progress(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """查询某次上传的合并进度（v1.9.0：会话删除后仍可按进度记录查询 done/failed）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    upload_id = str(body.get("upload_id") or "")
    owned = (
        file_service.is_upload_owned_by(upload_id, user["id"])
        or file_service.is_progress_owned_by(upload_id, user["id"])
    )
    if not owned:
        # 不存在/他人 session：统一按「未知」返回，避免枚举
        session_id = request.headers.get("X-Session-ID", "")
        info = file_service.merge_progress(upload_id)
        if info is not None:
            raise HTTPException(status_code=403, detail="无权查询该上传会话")
        return encrypt_response(session_id, {
            "state": "unknown", "upload_id": upload_id, "processed": 0,
            "total": 0, "percent": 0, "elapsed_seconds": 0.0,
            "queue_position": 0, "path": "", "error": "",
            "missing_chunks": [],
        })

    info = file_service.merge_progress(upload_id)
    session_id = request.headers.get("X-Session-ID", "")
    if info is None:
        return encrypt_response(session_id, {
            "state": "unknown", "upload_id": upload_id, "processed": 0,
            "total": 0, "percent": 0, "elapsed_seconds": 0.0,
            "queue_position": 0, "path": "", "error": "",
            "missing_chunks": [],
        })
    total = int(info.get("total") or 0)
    processed = int(info.get("processed") or 0)
    size = int(info.get("file_size") or 0)
    percent = int(processed * 100 / size) if size else (
        int(processed * 100 / total) if total else 0
    )
    return encrypt_response(session_id, {
        "state": info.get("state", "unknown"),
        "upload_id": upload_id,
        "processed": processed,
        "total": total,
        "percent": max(0, min(100, percent)),
        "elapsed_seconds": info.get("elapsed_seconds") or round(
            max(0.0, time.time() - float(info.get("started_at") or time.time())), 1),
        "file_size": size,
        "queue_position": int(info.get("queue_position") or 0),
        "path": str(info.get("path") or ""),
        "error": str(info.get("error") or ""),
        "missing_chunks": list(info.get("missing_chunks") or []),
    })


@router.delete(
    "/upload/{upload_id}",
    summary="取消上传",
    description=(
        "取消指定上传会话，清理服务端临时分片文件。\n\n"
        "路径参数：\n"
        "- `upload_id`：上传会话 ID\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌"
    ),
)
async def cancel_upload(
    upload_id: str, request: Request, db: aiosqlite.Connection = Depends(get_db)
):
    """取消分片上传（验证 upload_id 归属当前用户后才允许清理）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    # 路径中的 upload_id 必须属于当前用户，防止换 ID 取消别人的上传
    if not file_service.is_upload_owned_by(upload_id, user["id"]):
        raise HTTPException(status_code=403, detail="无权操作该上传会话")
    await file_service.cancel_upload(upload_id)
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "上传已取消"})


def _build_encrypted_file_stream(file_path: str, session_key: bytes):
    """
    生成器：分块读取文件 → 每块独立 ChaCha20-Poly1305 加密 → 输出帧字节。

    供 download / preview 共用。明文按 STREAM_PLAINTEXT_CHUNK_SIZE 切片，
    每片用 encrypt_stream_chunk 加密为 [4B len][12B nonce][密文+16B tag] 帧。
    """
    def _gen():
        with open(file_path, "rb") as f:
            while True:
                chunk = f.read(STREAM_PLAINTEXT_CHUNK_SIZE)
                if not chunk:
                    break
                yield encrypt_stream_chunk(session_key, chunk)
    return _gen()


def _build_encrypted_range_stream(
    file_path: str,
    session_key: bytes,
    start: int,
    file_size: int,
    meta: dict | None = None,
):
    """
    字节 Range 下载的加密帧流。

    v1.9.0：纯数据帧 + 字节 Range（客户端逐帧解密后追加写 part）。
    v1.11.4：请求带 `meta_frame=true` 时，首帧改为加密的 JSON 元数据帧
    （`file_size` / `version` / `range_start`），**响应头不再返回精确文件大小与
    版本标识**（避免 MITM 仅看响应头得知文件大小）；旧客户端不带该参数时
    仍收到纯数据帧（只是拿不到 total/version，续传会保守从头下载）。

    :param start: 起始字节偏移（调用方已校验 0 <= start <= file_size）
    :param file_size: 文件总大小
    :param meta: 可选的元数据（含 version），传入时首帧输出加密 meta 帧
    """
    def _gen():
        if meta is not None:
            yield encrypt_stream_chunk(
                session_key,
                json.dumps(meta, ensure_ascii=False).encode("utf-8"),
            )
        with open(file_path, "rb") as f:
            f.seek(start)
            remaining = max(0, file_size - start)
            while remaining > 0:
                chunk = f.read(min(STREAM_PLAINTEXT_CHUNK_SIZE, remaining))
                if not chunk:
                    break
                yield encrypt_stream_chunk(session_key, chunk)
                remaining -= len(chunk)
    return _gen()


@router.get(
    "/download",
    summary="下载文件（端到端加密流，v1.9.0 支持断点续传）",
    description=(
        "校验读取权限后，把文件按 64KB 明文切片，每片独立 ChaCha20-Poly1305 加密\n"
        "后以 [4B 长度][12B nonce][密文+认证标签] 帧格式流式返回。\n\n"
        "v1.9.0：支持 `range_start` 从指定字节偏移开始（断点续传）；响应头返回\n"
        "`X-Stream-Offset`，不保存服务端下载临时文件。\n"
        "v1.11.4：精确的 `file_size` / `version` 放在加密 meta 帧里（请求体带\n"
        "`meta_frame=true`），响应头不再返回 `X-Stream-Total` / `X-File-Version`。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：虚拟磁盘 ID\n"
        "- `path`：文件相对路径\n"
        "- `range_start`：起始字节偏移（默认 0；越界返回 416）\n"
        "- `meta_frame`（可选）：true 时首帧返回加密元数据帧"
    ),
)
async def download_file(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """下载指定文件，响应为加密文件流（支持 Range 续传）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    disk_id = int(body.get("disk_id", 0))
    rel_path = body.get("path", "")
    range_start = _to_int(body.get("range_start", 0), 0)
    try:
        file_path, start, file_size, version = await file_service.get_download_range(
            db, user["id"], user["role"], disk_id, rel_path, range_start,
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except file_service.RangeNotSatisfiableError as e:
        raise HTTPException(status_code=416, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    session_id = request.headers.get("X-Session-ID", "")
    session_key = auth_service.get_session_key(session_id)
    if not session_key:
        raise HTTPException(status_code=401, detail="会话已失效")

    # v1.11.4：精确文件大小与版本标识改放进加密 meta 帧（请求带 meta_frame=true）。
    # 响应头仍只保留偏移（客户端自己请求过的值）与协议标记，不泄漏文件名/路径/大小。
    want_meta = bool(body.get("meta_frame"))
    meta = (
        {"type": "meta", "file_size": file_size, "range_start": start, "version": version}
        if want_meta else None
    )
    return StreamingResponse(
        _build_encrypted_range_stream(file_path, session_key, start, file_size, meta),
        media_type="application/octet-stream",
        headers={
            "X-Encrypted-Stream": "v1",
            "X-Stream-Offset": str(start),
        },
    )


@router.post(
    "/rename",
    summary="重命名文件或目录（v1.1.3）",
    description=(
        "在当前目录内对文件或目录进行重命名，不改变其所在目录位置。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：虚拟磁盘 ID\n"
        "- `path`：目标文件/目录当前相对路径（含名称，例如 `\"docs/old.txt\"`）\n"
        "- `new_name`：新名称（纯名称，不含路径分隔符）\n\n"
        "响应体（加密后）字段：\n"
        "- `message`：操作结果描述\n\n"
        "安全说明：服务端对 new_name 做合法性校验（非空、不含路径分隔符、"
        "不为 `.` 或 `..`），并检查目标名称是否已存在（409）。"
    ),
)
async def rename_file(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """重命名文件或目录，同目录内同名时返回 409"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    disk_id = int(body.get("disk_id", 0))
    path = body.get("path", "")
    new_name = body.get("new_name", "")
    try:
        await file_service.rename_file(db, user["id"], user["role"], disk_id, path, new_name)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "已重命名"})


@router.post(
    "/move",
    summary="移动文件或目录（v1.1.3）",
    description=(
        "将文件或目录移动到同一磁盘内的另一个目录。服务端原地执行 OS rename，\n"
        "不产生文件内容重复读写，大文件也可即时完成。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：虚拟磁盘 ID\n"
        "- `src_path`：被移动的文件/目录相对路径（例如 `\"docs/file.txt\"`）\n"
        "- `dst_dir_path`：目标目录的相对路径（空字符串 `\"\"` 表示磁盘根目录）\n\n"
        "响应体（加密后）字段：\n"
        "- `message`：操作结果描述\n\n"
        "安全说明：服务端防止路径穿越（_safe_join）、防循环嵌套（目标不能是源目录的子目录）、"
        "检查目标位置同名冲突（409）。"
    ),
)
async def move_file(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """移动文件或目录，目标位置同名时返回 409，循环嵌套时返回 400"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    disk_id = int(body.get("disk_id", 0))
    src_path = body.get("src_path", "")
    dst_dir_path = body.get("dst_dir_path", "")
    try:
        await file_service.move_file(
            db, user["id"], user["role"], disk_id, src_path, dst_dir_path
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "已移动"})


@router.delete(
    "",
    summary="删除文件或目录",
    description=(
        "删除指定路径的文件或目录（目录递归删除）。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：虚拟磁盘 ID\n"
        "- `path`：文件或目录相对路径"
    ),
)
async def delete_file(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """删除文件或目录"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    disk_id = int(body.get("disk_id", 0))
    rel_path = body.get("path", "")
    try:
        await file_service.delete_file(db, user["id"], user["role"], disk_id, rel_path)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "已删除"})


@router.post(
    "/mkdir",
    summary="创建目录",
    description=(
        "在指定虚拟磁盘下创建目录，支持多级创建（等同于 `mkdir -p`）。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：虚拟磁盘 ID\n"
        "- `path`：要创建的目录相对路径"
    ),
)
async def make_dir(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """创建目录（支持多级路径）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    disk_id = int(body.get("disk_id", 0))
    rel_path = body.get("path", "")
    try:
        await file_service.make_dir(db, user["id"], user["role"], disk_id, rel_path)
    except (PermissionError, ValueError) as e:
        status = 403 if isinstance(e, PermissionError) else 400
        raise HTTPException(status_code=status, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, {"message": "目录已创建"})


@router.get(
    "/preview",
    summary="预览文件（端到端加密流）",
    description=(
        "校验读取权限后，把文件以与 /download 完全相同的加密流格式返回。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：虚拟磁盘 ID\n"
        "- `path`：文件相对路径"
    ),
)
async def preview_file(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """预览文件，响应为加密文件流（与下载共用同一加密格式）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    disk_id = int(body.get("disk_id", 0))
    rel_path = body.get("path", "")
    try:
        file_path = await file_service.get_preview(
            db, user["id"], user["role"], disk_id, rel_path
        )
    except (PermissionError, ValueError) as e:
        status = 403 if isinstance(e, PermissionError) else 404
        raise HTTPException(status_code=status, detail=str(e))

    session_id = request.headers.get("X-Session-ID", "")
    session_key = auth_service.get_session_key(session_id)
    if not session_key:
        raise HTTPException(status_code=401, detail="会话已失效")

    return StreamingResponse(
        _build_encrypted_file_stream(file_path, session_key),
        media_type="application/octet-stream",
        headers={"X-Encrypted-Stream": "v1"},
    )


def _build_range_stream_generator(
    file_path: str,
    session_key: bytes,
    file_size: int,
    eff_start: int,
    eff_end: int,
    content_type: str,
):
    """
    v2 流式分帧生成器（供 stream_file 路由使用）。

    帧格式与 v1 相同（[4B len][12B nonce][密文+tag]），在此基础上：
      - 帧 0：元数据帧，明文为 JSON（type/file_size/range_start/range_end/content_type）
      - 帧 1..N：数据帧，每帧最大 64KB 原始文件字节
    若文件在传输途中被删除，发送错误帧后结束生成器。
    """
    # 帧 0：元数据
    # v1.4.2：stream_mode 恒为 "byte"（实时修复流已移除；字段保留供三端统一判断）
    meta = json.dumps(
        {
            "type": "meta",
            "stream_mode": "byte",
            "file_size": file_size,
            "range_start": eff_start,
            "range_end": eff_end,
            "content_type": content_type,
        },
        ensure_ascii=False,
    ).encode()
    yield encrypt_stream_chunk(session_key, meta)

    # 帧 1..N：文件数据
    remaining = eff_end - eff_start
    try:
        with open(file_path, "rb") as f:
            f.seek(eff_start)
            while remaining > 0:
                chunk_size = min(STREAM_PLAINTEXT_CHUNK_SIZE, remaining)
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                yield encrypt_stream_chunk(session_key, chunk)
                remaining -= len(chunk)
    except FileNotFoundError:
        # 文件在传输途中被删除，发送错误帧通知客户端
        err = json.dumps(
            {
                "type": "error",
                "code": "FILE_NOT_FOUND",
                "message": "文件不存在或已被删除",
            },
            ensure_ascii=False,
        ).encode()
        yield encrypt_stream_chunk(session_key, err)


@router.get(
    "/stream",
    summary="流式 Range 预览（v1.1.0，端到端加密；v1.4.2 移除实时修复）",
    description=(
        "校验读取权限后，按请求的字节范围（range_start / range_end）流式返回\n"
        "加密帧序列，供客户端边下边播，**不写入本地磁盘**。\n\n"
        "响应协议版本 `X-Encrypted-Stream: v2`，帧格式与 v1 相同，\n"
        "但增加了第 0 帧（元数据帧，含 file_size / content_type 等）。\n\n"
        "v1.4.2 行为：\n"
        "- 健康文件：原文件字节 range 直读（meta 帧 stream_mode=byte）\n"
        "- 携带 `repair_task_id`：流式返回该修复任务产物（验证播放，仅 success 任务）\n"
        "- 播放门禁（按客户端能力区分）：\n"
        "  - `mse_only=1`（Web 端）：仅可流式格式放行（fMP4/WebM/简单音频），\n"
        "    其余 415，detail 以 `[MEDIA_NEEDS_REPAIR]` 开头，客户端应弹「立即修复」\n"
        "  - 未声明（桌面/移动端）：仅真损坏文件 415 + `[MEDIA_NEEDS_REPAIR]`\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：虚拟磁盘 ID\n"
        "- `path`：文件所在目录（磁盘内相对路径）\n"
        "- `filename`：文件名\n"
        "- `range_start`：字节起点（0=开头；负数=从末尾倒数）\n"
        "- `range_end`：字节终点，不含（-1=文件结尾）\n"
        "- `repair_task_id`：（v1.4.2，可选）修复任务 ID，验证播放产物用\n"
        "- `mse_only`：（v1.4.2 hotfix，可选）1=仅返回 Web MSE 可流式格式"
    ),
)
async def stream_file(
    request: Request, db: aiosqlite.Connection = Depends(get_db)
):
    """
    流式 Range 预览，响应为 v2 加密帧序列（v1.4.2：仅 byte 模式）。

    v1.4.2 架构变更：移除 time 实时修复流（播放路径零 ffmpeg）。
      - 健康文件：原文件字节 range 直读 + 加密帧输出（不变）
      - 损坏/非流式文件：415 + [MEDIA_NEEDS_REPAIR] 错误码，客户端弹窗引导修复
      - 修复产物验证播放：repair_task_id 指向 success 任务的产物，
        产物为 faststart MP4（健康），走同一加密帧管线
    """
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    disk_id = int(body.get("disk_id", 0))
    path = body.get("path", "")
    filename = body.get("filename", "").strip()
    range_start = _to_int(body.get("range_start", 0), 0)
    range_end = _to_int(body.get("range_end", -1), -1)
    # v1.4.2：修复产物验证播放（repair_center「验证播放」按钮）。
    # 携带 repair_task_id 时流式返回该任务产物（隐藏目录内，绕过健康判定）。
    repair_task_id = _to_int(body.get("repair_task_id", 0), 0)
    # v1.4.2 hotfix：mse_only=1 表示 Web 端（只接受 MSE 可流式格式）。
    # 桌面/移动端不传，维持原生可播格式放行。
    mse_only = _to_int(body.get("mse_only", 0), 0)

    if not filename:
        raise HTTPException(status_code=400, detail="filename 不能为空")

    session_id = request.headers.get("X-Session-ID", "")
    session_key = auth_service.get_session_key(session_id)
    if not session_key:
        raise HTTPException(status_code=401, detail="会话已失效")

    # ── v1.4.2：修复产物验证播放分支 ──
    if repair_task_id:
        artifact_path = await _resolve_repair_artifact(
            db, user, repair_task_id,
        )
        return _stream_artifact(
            artifact_path, session_key, range_start, range_end,
        )

    try:
        file_path, eff_start, eff_end, file_size, content_type = (
            await file_service.get_stream_range(
                db, user["id"], user["role"], disk_id,
                path, filename, range_start, range_end,
            )
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    # ── v1.4.2 hotfix：播放门禁——区分客户端能力 ──
    # 探测结果 60s TTL 缓存，健康文件零重复探测。
    #  - mse_only=1（Web 端）：只接受可流式格式（fMP4/WebM/简单音频），
    #    其余（TS/MKV/AVI/普通 MP4/faststart/损坏）一律 415 引导修复。
    #  - 未声明（桌面/移动端）：仅拒「真损坏」（探测致命错/无媒体流），
    #    MKV/AVI/moov 尾部等原生可播格式放行。
    # 415 detail 携带 [MEDIA_NEEDS_REPAIR] 错误码前缀，客户端据此弹修复引导。
    probe = await media_probe.probe_media(file_path)
    if mse_only:
        if not media_probe.is_web_streamable(filename, probe, file_path):
            logger.info("流式预览拒绝(Web不可流式): disk_id=%s", disk_id)
            raise HTTPException(
                status_code=415,
                detail="[MEDIA_NEEDS_REPAIR] 该文件无法在线边下边播，请先修复",
            )
    elif media_probe.is_broken_media(filename, probe, file_path):
        logger.info("流式预览拒绝(需修复): disk_id=%s", disk_id)
        raise HTTPException(
            status_code=415,
            detail="[MEDIA_NEEDS_REPAIR] 该文件已损坏，无法在线播放，请先修复",
        )

    # 日志仅记录 ID / 大小，不记录路径和文件名，防 MITM 日志泄露
    logger.info(
        "流式预览: disk_id=%s size=%s range=[%s,%s]",
        disk_id, file_size, eff_start, eff_end,
    )

    return StreamingResponse(
        _build_range_stream_generator(
            file_path, session_key, file_size,
            eff_start, eff_end, content_type,
        ),
        media_type="application/octet-stream",
        headers={"X-Encrypted-Stream": "v2"},
    )


async def _resolve_repair_artifact(
    db: aiosqlite.Connection, user: dict, task_id: int
) -> str:
    """
    解析修复任务产物绝对路径（v1.4.2 验证播放用）。

    任务必须处于 success 状态且产物存在；路径由服务端任务记录推导
    （磁盘根 + rel_path + 隐藏目录 + output_name），不接受客户端传路径。
    校验当前用户对任务所属磁盘的读权限（S-1 修复：任务列表全平台共享，
    但产物内容仍受磁盘读权限约束，防止换 task_id 越权拉取内容）。

    :raises HTTPException: 任务无效（400）/ 产物不存在（404）/ 无读权限（403）
    """
    task = await repair_task_repository.find_by_id(db, task_id)
    if not task or task["status"] != "success" or not task["output_name"]:
        raise HTTPException(status_code=400, detail="任务不存在或不可播放")
    if user["role"] != "admin":
        from src.services.permission_service import check_disk_permission

        if not await check_disk_permission(db, user["id"], task["disk_id"], "read"):
            raise HTTPException(status_code=403, detail="无读取权限")
    disk = await virtual_disk_repository.find_by_id(db, task["disk_id"])
    if not disk:
        raise HTTPException(status_code=404, detail="虚拟磁盘不存在")
    from src.services.file_service import _safe_join

    # v1.9.0：产物优先读统一临时根，旧 `.jflove-repair` 路径作为迁移兼容回退
    unified = os.path.join(
        disk["real_path"], TEMP_DIR_NAME, TEMP_REPAIR_SUBDIR,
        str(task_id), task["output_name"],
    )
    legacy = os.path.join(
        _safe_join(disk["real_path"], task["rel_path"]), REPAIR_DIR_NAME,
        task["output_name"],
    )
    artifact = unified if os.path.isfile(unified) else legacy
    if not os.path.isfile(artifact):
        raise HTTPException(status_code=404, detail="修复产物不存在")
    return artifact


def _stream_artifact(
    artifact_path: str, session_key: bytes, range_start: int, range_end: int
) -> StreamingResponse:
    """修复产物加密帧流（与正常文件同一 v2 帧管线，支持字节 range）。"""
    file_size = os.path.getsize(artifact_path)
    eff_start = max(0, min(range_start, file_size))
    eff_end = range_end if range_end >= 0 else file_size
    eff_end = max(eff_start, min(eff_end, file_size))
    logger.info("修复产物验证播放: size=%s range=[%s,%s]", file_size, eff_start, eff_end)
    return StreamingResponse(
        _build_range_stream_generator(
            artifact_path, session_key, file_size,
            eff_start, eff_end, "video/mp4",
        ),
        media_type="application/octet-stream",
        headers={"X-Encrypted-Stream": "v2"},
    )


# ── v1.7.0：挂载云盘增量与对账接口 ─────────────────


@router.post(
    "/journal",
    summary="拉取文件变更增量（v1.7.0）",
    description=(
        "按磁盘 + 子目录前缀 + since_rev 返回变更列表，供挂载云盘做增量同步。\n"
        "只返回 `prefix` 范围内的变更，绝不回传其它子目录内容。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：虚拟磁盘 ID\n"
        "- `prefix`：子目录前缀（空 = 磁盘根）\n"
        "- `since_rev`：上次拿到的最大 rev（首次传 0）\n"
        "- `limit`：单次最多返回条数（默认 500，最大 2000）\n\n"
        "响应体（加密后）字段：\n"
        "- `changes`：变更列表（`rev` / `path` / `op` / `is_dir` / `size` / `mtime` / `hash`）\n"
        "- `latest_rev`：本次最大 rev\n"
        "- `has_more`：是否还有更多（用 `latest_rev` 继续拉）\n"
        "- `reset_required`：为真时客户端应回退到全量对账"
    ),
)
async def list_journal(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """拉取文件变更增量（挂载云盘增量同步）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    try:
        result = await file_service.list_changes(
            db,
            user["id"],
            user["role"],
            _to_int(body.get("disk_id"), 0),
            body.get("prefix", "") or "",
            _to_int(body.get("since_rev"), 0),
            _to_int(body.get("limit"), 500),
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, result)


@router.post(
    "/scan",
    summary="全量对账扫描（v1.7.0）",
    description=(
        "只 stat 不读内容，分页返回子目录下的文件清单，用于发现"
        "绕过 API 直接写入磁盘目录的\"API 外变更\"。\n\n"
        "请求体（加密后）字段：\n"
        "- `token`：JWT 令牌\n"
        "- `disk_id`：虚拟磁盘 ID\n"
        "- `prefix`：子目录前缀（空 = 磁盘根）\n"
        "- `cursor`：上一页最后一个 path（空 = 首页）\n"
        "- `limit`：每页条数（默认 2000，最大 5000）\n\n"
        "响应体（加密后）字段：\n"
        "- `entries`：文件清单（`path` / `is_dir` / `size` / `mtime`）\n"
        "- `next_cursor`：下一页游标\n"
        "- `has_more`：是否还有更多\n"
        "- `latest_rev`：当前最大 rev，供客户端对齐游标"
    ),
)
async def scan_files(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """全量对账扫描（挂载云盘对账兜底）"""
    body = await decrypt_request_body(request)
    user = await _get_user(request, db, body)
    try:
        result = await file_service.scan_tree(
            db,
            user["id"],
            user["role"],
            _to_int(body.get("disk_id"), 0),
            body.get("prefix", "") or "",
            body.get("cursor", "") or "",
            _to_int(body.get("limit"), 2000),
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session_id = request.headers.get("X-Session-ID", "")
    return encrypt_response(session_id, result)
