"""
同账号设备远程终端控制器（v1.12.0）

REST（全部加密信封，`token` 在加密 body）：
  - POST /api/v1/remote/devices/report   上报设备在线（设备 ID / 名称 / 平台 / 版本 / 可被控）
  - POST /api/v1/remote/devices/list     列出同账号在线设备（只含当前账号）
  - POST /api/v1/remote/devices/offline  主动标记离线（登出 / 关闭允许开关 / 退出）

WebSocket（单一路径 `/api/v1/remote/ws`）：
  - 握手时 `X-Session-ID` 头定位现有会话密钥；首帧为加密信封（用该会话密钥加密）
    `{"type":"hello","token":..., "device_id":..., "role":"host"|"controller", ...}`；
  - 服务端解密并校验 JWT（`auth_service.get_current_user` 语义），再按 `user_id`
    把该设备登记到内存注册表；此后每一帧都是加密信封（同一会话密钥）；
  - 服务端把 `data/resize/open/close` 等按目标设备重新加密转发（路线 A：
    服务端中转时可解密业务帧，与文件/笔记同一信任边界）。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
import aiosqlite

from src.models.database import get_db
from src.repositories import remote_device_repository as device_repo
from src.services import auth_service, remote_terminal_service as relay
from src.utils.logger import get_logger
from src.utils.middleware import decrypt_request_body, encrypt_response

router = APIRouter(prefix="/api/v1/remote", tags=["远程终端"])
logger = get_logger(__name__)


async def _ctx(request: Request, db: aiosqlite.Connection) -> tuple[dict, dict, str]:
    """解密请求体并解析当前用户（与 ssh_controller 同口径）"""
    body = await decrypt_request_body(request)
    token = body.get("token", "")
    if not token:
        raise HTTPException(status_code=401, detail="缺少认证令牌")
    try:
        user = await auth_service.get_current_user(db, token)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    return user, body, request.headers.get("X-Session-ID", "")


@router.post("/devices/report", summary="上报设备在线（设备发现）")
async def devices_report(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """登记/更新当前设备并标记在线（按账号隔离）"""
    user, body, sid = await _ctx(request, db)
    device_id = str(body.get("device_id") or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="缺少设备 ID")
    await device_repo.upsert_device(
        db,
        user["id"],
        device_id,
        name=str(body.get("name") or "").strip()[:100],
        platform=str(body.get("platform") or "").strip()[:40],
        app_version=str(body.get("app_version") or "").strip()[:40],
        can_host_terminal=bool(body.get("can_host_terminal", True)),
    )
    return encrypt_response(sid, {"ok": True})


@router.post("/devices/list", summary="列出同账号在线设备")
async def devices_list(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """返回当前账号在线设备（注册表 + 最近在线兜底）"""
    user, _body, sid = await _ctx(request, db)
    online = {d["device_id"] for d in relay.device_list(user["id"])}
    rows = await device_repo.list_devices(db, user["id"])
    devices = []
    for row in rows:
        devices.append({
            "device_id": row["device_id"],
            "name": row.get("name") or "",
            "platform": row.get("platform") or "",
            "app_version": row.get("app_version") or "",
            "can_host_terminal": bool(row.get("can_host_terminal")),
            "online": row["device_id"] in online,
            "last_seen_at": row.get("last_seen_at") or "",
        })
    return encrypt_response(sid, {"devices": devices})


@router.post("/devices/offline", summary="标记设备离线")
async def devices_offline(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    """显式下线（登出 / 关闭允许开关 / 退出时调用）"""
    user, body, sid = await _ctx(request, db)
    device_id = str(body.get("device_id") or "").strip()
    if not device_id:
        raise HTTPException(status_code=400, detail="缺少设备 ID")
    await device_repo.mark_offline(db, user["id"], device_id)
    # v1.12.0：关闭「允许远程打开本机终端」时，立即断开该设备参与的全部远控会话
    await relay.drop_sessions_for(user["id"], device_id, "host")
    conn = relay.get_conn(user["id"], device_id, "host")
    if conn is not None:
        try:
            await conn.ws.close(code=1000)
        except Exception:  # noqa: BLE001 - 关闭失败由连接清理兜底
            pass
    return encrypt_response(sid, {"ok": True})


# ── WebSocket 中继 ────────────────────────────────────


async def _ws_send(conn: relay._Conn, payload: dict) -> None:
    """用连接自己的会话密钥加密并发送一帧（失败忽略，由调用方断开处理）"""
    key = conn.session_key
    if key is None:
        return
    try:
        # 审查 R5-3：持锁期间不得无限等卡死的对端
        await asyncio.wait_for(
            conn.ws.send_text(relay.encode_frame(key, payload)), timeout=5.0
        )
    except Exception:  # noqa: BLE001 - 连接已断开 / 超时
        pass


@router.websocket("/ws")
async def remote_ws(ws: WebSocket):
    """
    同账号设备远程终端中继 WebSocket。

    握手：
      - `X-Session-ID` 头必须对应一个未过期的服务端会话密钥（否则关闭）；
      - 首帧为加密信封 `{"type":"hello", "token", "device_id", "role", ...}`；
      - 校验 JWT 后按账号登记连接；device_id 必须非空。
    """
    session_id = ws.headers.get("X-Session-ID", "")
    key = auth_service.get_session_key(session_id) if session_id else None
    if not key:
        # 直接在建连阶段拒绝（不进入 WS）；客户端会按需要重新 key-exchange
        await ws.close(code=4401)
        return

    await ws.accept()
    conn: relay._Conn | None = None
    waiter: asyncio.Queue | None = None
    try:
        raw = await ws.receive_text()
        data = relay.decode_frame(key, raw)
        if not data or data.get("type") != "hello":
            await ws.close(code=4400)
            return
        token = str(data.get("token") or "")
        device_id = str(data.get("device_id") or "").strip()
        role = str(data.get("role") or "host")
        if not token or not device_id or role not in ("host", "controller"):
            await ws.close(code=4400)
            return
        db = await aiosqlite.connect(_DB_PATH_FOR_WS())
        db.row_factory = aiosqlite.Row
        try:
            user = await auth_service.get_current_user(db, token)
        finally:
            await db.close()
        if role == "host":
            await _ws_register_host(user, device_id, data, db=None)
        conn = relay._Conn(
            ws, user["id"], device_id, role,
            name=str(data.get("name") or "")[:100],
            platform=str(data.get("platform") or "")[:40],
            app_version=str(data.get("app_version") or "")[:40],
            can_host_terminal=bool(data.get("can_host_terminal", True)),
        )
        conn.session_key = key
        await relay.register_conn(conn)
        if role == "host":
            await _ws_touch_host(user["id"], device_id, conn)
        else:
            waiter = relay.add_waiter(user["id"])
            await _ws_send(conn, {"type": "devices", "devices": relay.device_list(user["id"])})
        await _ws_send(conn, {"type": "ack", "device_id": device_id, "role": role})
        await _ws_loop(conn, waiter)
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001 - WS 异常不能打崩进程
        logger.warning("远程终端 WS 异常: %s", type(exc).__name__)
    finally:
        if waiter is not None and conn is not None:
            relay.remove_waiter(conn.user_id, waiter)
        if conn is not None:
            await _finalize_conn(conn)
            # 审查 M6：连接断开时把已不存在的会话审计记录收尾（ended_at）
            await _finish_stale_audits()


async def _finalize_conn(conn: relay._Conn) -> None:
    """
    连接退出收尾（审查 R1/N1；N1 残留竞态的结构修复）。

    与 `register_conn` 共用同一槽位的 `connection_guard` 串行 —— 收尾期间不可能
    插入「同槽位新连接注册」，因此 `still_current` 的判定恒为最终状态，
    `_ws_mark_offline` 不会清掉新连接的 `last_seen_at`。
    """
    async with relay.connection_guard(conn.user_id, conn.device_id, conn.role):
        still_current = await relay.unregister_conn_unlocked(conn)
        if conn.role == "host" and still_current:
            if relay.get_conn(conn.user_id, conn.device_id, "host") is None:
                await _ws_mark_offline(conn.user_id, conn.device_id)


async def _finish_stale_audits() -> None:
    """结束所有已不在内存会话表中的审计记录（连接断开 / 吊销后）"""
    stale = [sid for sid in list(_audit_rows) if relay.get_session(sid) is None]
    for sid in stale:
        await _finish_session_audit(sid)


async def _ws_loop(conn: relay._Conn, waiter: asyncio.Queue | None) -> None:
    """连接主循环：同时读取客户端帧与（控制端）设备列表推送队列"""
    key = conn.session_key
    if key is None:
        return

    async def _reader() -> None:
        while True:
            raw = await conn.ws.receive_text()
            data = relay.decode_frame(key, raw)
            if not data:
                continue
            conn.last_seen = time.monotonic()
            await _handle_frame(conn, data)

    async def _pusher() -> None:
        if waiter is None:
            return
        while True:
            payload = await waiter.get()
            await _ws_send(conn, payload)

    tasks = [asyncio.create_task(_reader())]
    if waiter is not None:
        tasks.append(asyncio.create_task(_pusher()))
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        for t in done:
            t.result()
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()


async def _handle_frame(conn: relay._Conn, data: dict) -> None:
    """处理一条解密后的业务帧（v1.12.0：强制会话归属校验）"""
    # 审查 R1：已被同 (device_id, role) 新连接替换的旧连接一律停用
    if not relay.is_current_conn(conn):
        return
    ftype = str(data.get("type") or "")
    if ftype == "ping":
        await _ws_send(conn, {"type": "pong"})
        return
    if ftype == "open":
        await _handle_open(conn, data)
        return
    if ftype in ("data", "resize", "close", "status", "error"):
        session_id = str(data.get("session_id") or "")
        # 审查 S2：会话必须属于本连接 user_id，且本连接是该会话的合法角色参与方
        peer_id, peer = relay.peer_of(
            session_id, conn.user_id, conn.device_id, conn.role
        )
        if not peer_id or peer is None:
            await _ws_send(conn, {"type": "error", "session_id": session_id,
                                  "message": "会话不存在或对端已离线"})
            return
        outgoing = dict(data)
        outgoing["session_id"] = session_id
        if ftype == "close":
            relay.pop_session(session_id)
            await _finish_session_audit(session_id)
        await _ws_send(peer, outgoing)
        return


async def _finish_session_audit(session_id: str) -> None:
    """结束远控会话审计记录（只写 ended_at；不存内容）"""
    row = _audit_rows.pop(session_id, None)
    if not row:
        return
    row_id, user_id = row
    from src.models import database

    db = await aiosqlite.connect(database.DB_PATH)
    db.row_factory = aiosqlite.Row
    try:
        await device_repo.finish_terminal_session(db, row_id, user_id)
    except Exception:  # noqa: BLE001 - 审计失败不影响转发
        logger.debug("结束远控审计记录失败")
    finally:
        await db.close()


#: session_id → (remote_terminal_sessions.id, user_id)（内存映射，用于结束审计）
_audit_rows: dict[str, tuple[int, int]] = {}


def _open_guards(conn: relay._Conn, target: str):
    """取「控制端槽位 + 被控端槽位」两把连接锁（按 key 排序，避免死锁）"""
    pairs = [
        (conn.user_id, conn.device_id, conn.role),
        (conn.user_id, target, "host"),
    ]
    pairs = sorted(set(pairs))
    return [relay.connection_guard(*p) for p in pairs]


async def _handle_open(conn: relay._Conn, data: dict) -> None:
    """
    控制端请求打开某设备的终端。

    审查 N1/N2 结构修复：整个过程（建会话 → 写审计 → 发 open → 发 open_ok）
    持有「控制端 + 被控端」两个槽位的连接锁 —— 期间任何一侧被新连接替换
    都会等待本流程结束，不会出现「新连接插入 → 旧连接已发 open 却无人 close」
    的窗口（无需在每个 await 后再补一次复查）。
    """
    request_id = str(data.get("request_id") or "")
    if conn.role != "controller":
        await _ws_send(conn, {"type": "open_err", "request_id": request_id,
                              "message": "只有控制端可以发起会话"})
        return
    target = str(data.get("device_id") or "").strip()
    guards = _open_guards(conn, target)
    acquired: list[asyncio.Lock] = []
    try:
        for g in guards:
            await g.acquire()
            acquired.append(g)
        await _handle_open_locked(conn, data, request_id, target)
    finally:
        # 审查 R5-2：取消发生在等第 2 把锁时，也要释放已拿到的第 1 把
        for g in reversed(acquired):
            g.release()


async def _handle_open_locked(
    conn: relay._Conn, data: dict, request_id: str, target: str
) -> None:
    if not relay.is_current_conn(conn):
        await _ws_send(conn, {"type": "open_err", "request_id": request_id,
                              "device_id": target, "message": "连接已被替换，请重试"})
        return
    host = relay.get_conn(conn.user_id, target, "host")
    if host is None or host.role != "host":
        await _ws_send(conn, {"type": "open_err", "request_id": request_id,
                              "device_id": target, "message": "设备不在线"})
        return
    # 被控端本机开关关闭 → 拒绝；已有会话建立后开关关闭由客户端立即拆链 + 断开连接
    if not host.can_host_terminal:
        await _ws_send(conn, {"type": "open_err", "request_id": request_id,
                              "device_id": target,
                              "message": "对方已关闭「允许同账号设备远程打开本机终端」"})
        return
    session_id = relay.create_session(conn.user_id, conn.device_id, target)
    # 审查 M6：审计只记元数据（谁、何时、从哪台设备到哪台设备）
    try:
        from src.models import database

        adb = await aiosqlite.connect(database.DB_PATH)
        adb.row_factory = aiosqlite.Row
        try:
            row_id = await device_repo.create_terminal_session(
                adb, conn.user_id, conn.device_id, target,
            )
            _audit_rows[session_id] = (row_id, conn.user_id)
        finally:
            await adb.close()
    except Exception:  # noqa: BLE001 - 审计失败不阻断打开
        logger.debug("写入远控审计记录失败")
    await _ws_send(host, {
        "type": "open", "session_id": session_id, "request_id": request_id,
        "device_id": conn.device_id,
        "name": conn.name, "platform": conn.platform,
        "cols": int(data.get("cols") or 80), "rows": int(data.get("rows") or 24),
    })
    await _ws_send(conn, {"type": "open_ok", "session_id": session_id,
                          "request_id": request_id, "device_id": target})


#: WS 端需要用独立短连接查库；这里延迟取 DB_PATH（测试可打补丁）
def _DB_PATH_FOR_WS() -> str:
    """WebSocket 处理里现取 DB_PATH（与 get_db 同源，测试可 monkeypatch）"""
    from src.models import database

    return database.DB_PATH


async def _ws_register_host(user: dict, device_id: str, data: dict, db: Any) -> None:
    """登记被控端设备（写库）"""
    from src.models import database

    conn = await aiosqlite.connect(database.DB_PATH)
    conn.row_factory = aiosqlite.Row
    try:
        await device_repo.upsert_device(
            conn, user["id"], device_id,
            name=str(data.get("name") or "")[:100],
            platform=str(data.get("platform") or "")[:40],
            app_version=str(data.get("app_version") or "")[:40],
            can_host_terminal=bool(data.get("can_host_terminal", True)),
        )
    finally:
        await conn.close()


async def _ws_touch_host(user_id: int, device_id: str, conn: relay._Conn) -> None:
    """更新被控端最后在线时间"""
    from src.models import database

    db = await aiosqlite.connect(database.DB_PATH)
    db.row_factory = aiosqlite.Row
    try:
        await device_repo.touch_device(
            db, user_id, device_id,
            can_host_terminal=conn.can_host_terminal,
        )
    finally:
        await db.close()


async def _ws_mark_offline(user_id: int, device_id: str) -> None:
    """连接断开后把设备标记离线"""
    from src.models import database

    db = await aiosqlite.connect(database.DB_PATH)
    db.row_factory = aiosqlite.Row
    try:
        await device_repo.mark_offline(db, user_id, device_id)
    finally:
        await db.close()
