"""
同账号设备远程终端 —— 在线设备登记与中继服务（v1.12.0）

架构（用户裁决 · 路线 A）：
  - 控制端 A ⇄ 服务端 ⇄ 被控端 B；两端各自与服务器保持一条加密 WebSocket 连接；
  - 每帧都是加密信封 `{"nonce","ciphertext"}`，使用客户端与服务端的
    ECDH 会话密钥（ChaCha20-Poly1305）；服务端解密后按目标设备重新加密转发；
  - 不引入新的加密算法/KDF，也不引入设备长期密钥。

内存态（进程内，重启即清空）：
  - `_conns[user_id][device_id] = _Conn`：一条已鉴权的设备连接；
  - `_sessions[session_id] = {"controller": (user_id, device_id), "host": (...)}`：
    一次已打开的远程终端会话（服务端只做转发，不缓存终端内容）。

安全：
  - 所有操作按 `user_id` 归属；只能访问同账号下的设备；
  - 终端数据不进日志（只记 device_id / session_id 等元数据）；
  - 审计记录只写 `remote_terminal_sessions` 元数据。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any

from src.utils.logger import get_logger

logger = get_logger(__name__)

#: 心跳超时（秒）：超过该时间没收到任何帧视为离线
HEARTBEAT_TIMEOUT_SECONDS = 60.0

#: user_id → (device_id, role) → _Conn（v1.12.0 审查 S1：role 必须进键）
_conns: dict[int, dict[tuple[str, str], Any]] = {}

#: session_id → {"user_id": int, "controller": device_id, "host": device_id}
_sessions: dict[str, dict[str, Any]] = {}

#: 正在被控制端观察的在线设备（连接断开时需要通知控制端）
_waiters: dict[int, set[asyncio.Queue]] = {}

_lock = asyncio.Lock()

#: 每个 (user_id, device_id, role) 一把连接生命周期锁（v1.12.0 审查 N1/N2 结构修复）：
#: 连接替换（register_conn）、连接收尾（finalize/ unregister）与「打开会话」在同一把锁上
#: 串行 —— 否则任意 await 让出点都会被新连接插入，只能一轮轮追窗口。
_conn_guards: dict[tuple[int, str, str], asyncio.Lock] = {}


def connection_guard(user_id: int, device_id: str, role: str) -> asyncio.Lock:
    """取某连接槽位的串行锁（同一 event loop 内使用）"""
    key = (int(user_id), str(device_id), str(role))
    guard = _conn_guards.get(key)
    if guard is not None:
        return guard
    # 审查 R5-4：guard 表不能无限增长 —— 超过阈值时清掉已无连接/会话的槽位
    if len(_conn_guards) > 512:
        live_keys = {
            (uid, dev, r) for uid, m in _conns.items() for (dev, r) in m.keys()
        }
        for k in list(_conn_guards):
            if k not in live_keys and k != key:
                _conn_guards.pop(k, None)
    guard = asyncio.Lock()
    _conn_guards[key] = guard
    return guard


class _Conn:
    """一条已鉴权的设备 WebSocket 连接。

    v1.12.0 审查 S1/S4：同一台桌面机同时是被控端（host）与控制端（controller），
    两者 device_id 相同 —— 因此注册表键必须是 `(device_id, role)`；连接握手时
    冻结本连接的会话密钥（`session_key`），后续帧用它加解密。
    """

    __slots__ = ("ws", "user_id", "device_id", "role", "name", "platform",
                 "app_version", "can_host_terminal", "last_seen", "session_key",
                 "superseded")

    def __init__(self, ws: Any, user_id: int, device_id: str, role: str,
                 name: str = "", platform: str = "", app_version: str = "",
                 can_host_terminal: bool = True) -> None:
        self.ws = ws
        self.user_id = int(user_id)
        self.device_id = str(device_id)
        self.role = role
        self.name = name
        self.platform = platform
        self.app_version = app_version
        self.can_host_terminal = bool(can_host_terminal)
        self.last_seen = time.monotonic()
        self.session_key: bytes | None = None
        #: 审查 R1：被同 (device_id, role) 的新连接替换后置 True（旧连接必须停用）
        self.superseded = False


def reset_for_tests() -> None:
    """清空内存注册表（仅测试用）"""
    _conns.clear()
    _sessions.clear()
    _waiters.clear()
    _conn_guards.clear()


def _key(device_id: str, role: str) -> tuple[str, str]:
    """注册表键：(device_id, role)"""
    return (str(device_id), str(role))


def online_device_ids(user_id: int) -> list[str]:
    """返回某账号当前在线的被控端设备 ID 列表"""
    with_lock = _conns.get(int(user_id)) or {}
    return [d for (d, role), c in with_lock.items() if c.role == "host"]


def is_online(user_id: int, device_id: str) -> bool:
    """设备是否在线（被控端连接活跃且未超时）"""
    conn = (_conns.get(int(user_id)) or {}).get(_key(device_id, "host"))
    if conn is None:
        return False
    return (time.monotonic() - conn.last_seen) <= HEARTBEAT_TIMEOUT_SECONDS


async def register_conn(conn: _Conn) -> None:
    """
    登记一条已鉴权连接（同 (device_id, role) 重复连接：旧连接被**强制关闭**）。

    审查 R1：旧连接必须 mark superseded 并关闭其 WS —— 它已不在 `_conns` 中，
    `close_user_connections` / 登出吊销不会遍历到它；不关就会成为孤儿连接，
    登出后仍能收发帧。

    审查 N1/N2 结构修复：整段在 `connection_guard` 内完成 —— 同一槽位的
    `_handle_open` / `_finalize_conn` 不能在此期间插入，也不需要逐 await 复查。
    """
    async with connection_guard(conn.user_id, conn.device_id, conn.role):
        await _register_conn_impl(conn)


async def _register_conn_impl(conn: _Conn) -> None:
    k = _key(conn.device_id, conn.role)
    dropped: list[tuple[_Conn, str]] = []
    old: _Conn | None = None
    async with _lock:
        user = _conns.setdefault(conn.user_id, {})
        old = user.get(k)
        if old is not None and old is not conn:
            old.superseded = True
            user.pop(k, None)
            dropped = _take_sessions_for(conn.user_id, conn.device_id, conn.role)
        user[k] = conn
    for peer, sid in dropped:
        await send_conn(peer, {"type": "close", "session_id": sid})
    if old is not None and old is not conn:
        try:
            await old.ws.close(code=4400)
        except Exception:  # noqa: BLE001 - 旧连接已断开
            pass
    await _notify_devices(conn.user_id)


async def unregister_conn(conn: _Conn) -> bool:
    """
    连接断开：移除注册并清理该连接角色参与的所有会话（仅当它仍是当前连接）。

    :returns: 该连接断开时是否仍是注册表中的当前连接（供上层决定是否标记离线）
    """
    async with connection_guard(conn.user_id, conn.device_id, conn.role):
        return await unregister_conn_unlocked(conn)


async def unregister_conn_unlocked(conn: _Conn) -> bool:
    """同 `unregister_conn`，但调用方已持有 connection_guard（避免重入死锁）"""
    k = _key(conn.device_id, conn.role)
    dropped: list[tuple[_Conn, str]] = []
    async with _lock:
        user = _conns.get(conn.user_id) or {}
        still_current = user.get(k) is conn
        if still_current:
            user.pop(k, None)
            dropped = _take_sessions_for(conn.user_id, conn.device_id, conn.role)
        # 审查 R1：被替换的旧连接断开时**不能**清理新连接建立的会话
    for peer, sid in dropped:
        await send_conn(peer, {"type": "close", "session_id": sid})
    if still_current:
        await _notify_devices(conn.user_id)
    return still_current


def is_current_conn(conn: _Conn) -> bool:
    """该连接是否仍是注册表中的当前连接（审查 R1：孤儿连接不得发起会话）"""
    return ((_conns.get(conn.user_id) or {}).get(_key(conn.device_id, conn.role))
            is conn)


def pop_all_sessions_for(user_id: int) -> list[str]:
    """移除某账号全部会话，返回被移除的 session_id（吊销时清理审计用）"""
    removed: list[str] = []
    for sid, info in list(_sessions.items()):
        if info["user_id"] == int(user_id):
            _sessions.pop(sid, None)
            removed.append(sid)
    return removed


def _take_sessions_for(
    user_id: int, device_id: str, role: str
) -> list[tuple[_Conn, str]]:
    """
    移除某设备（按角色）参与的全部会话，返回需要通知的 (对端连接, session_id)。

    - role == "host"：该设备作为被控端 → 通知控制端；
    - role == "controller"：该设备作为控制端 → 通知被控端。
    """
    to_close: list[tuple[_Conn, str]] = []
    user = _conns.get(user_id) or {}
    for sid, info in list(_sessions.items()):
        if info["user_id"] != user_id:
            continue
        if role == "host" and info["host"] == device_id:
            peer = user.get(_key(info["controller"], "controller"))
            if peer is not None:
                to_close.append((peer, sid))
            _sessions.pop(sid, None)
        elif role == "controller" and info["controller"] == device_id:
            peer = user.get(_key(info["host"], "host"))
            if peer is not None:
                to_close.append((peer, sid))
            _sessions.pop(sid, None)
    return to_close


async def send_conn(conn: _Conn, payload: dict) -> None:
    """
    用连接自己的会话密钥加密并发送一帧（失败忽略，由调用方断开处理）。

    审查 R5-3：持连接锁期间不能无限等一个卡死的对端 —— 单帧发送限时 5s。
    """
    key = conn.session_key
    if not key:
        return
    try:
        await asyncio.wait_for(
            conn.ws.send_text(encode_frame(key, payload)), timeout=5.0
        )
    except Exception:  # noqa: BLE001 - 连接已断开 / 超时
        pass


async def _notify_devices(user_id: int) -> None:
    """设备上线/离线时，向该账号下所有控制端连接推送最新设备列表"""
    waiting = _waiters.get(user_id)
    if not waiting:
        return
    payload = {"type": "devices", "devices": device_list(user_id)}
    for q in list(waiting):
        q.put_nowait(payload)


def device_list(user_id: int) -> list[dict[str, Any]]:
    """某账号在线设备列表（含被控能力），供控制端展示"""
    user = _conns.get(int(user_id)) or {}
    result: list[dict[str, Any]] = []
    for (device_id, _role), conn in user.items():
        if conn.role != "host":
            continue
        if (time.monotonic() - conn.last_seen) > HEARTBEAT_TIMEOUT_SECONDS:
            continue
        result.append({
            "device_id": device_id,
            "name": conn.name,
            "platform": conn.platform,
            "app_version": conn.app_version,
            "can_host_terminal": conn.can_host_terminal,
        })
    return result


def add_waiter(user_id: int) -> asyncio.Queue:
    """注册一个控制端连接的设备列表推送队列"""
    q: asyncio.Queue = asyncio.Queue()
    _waiters.setdefault(int(user_id), set()).add(q)
    return q


def remove_waiter(user_id: int, q: asyncio.Queue) -> None:
    """移除控制端连接的推送队列"""
    w = _waiters.get(int(user_id))
    if w is not None:
        w.discard(q)


def create_session(user_id: int, controller: str, host: str) -> str:
    """创建一次远程终端会话映射，返回 session_id"""
    sid = uuid.uuid4().hex
    _sessions[sid] = {
        "user_id": int(user_id),
        "controller": str(controller),
        "host": str(host),
    }
    return sid


def get_session(session_id: str) -> dict[str, Any] | None:
    """取会话映射（不存在返回 None）"""
    return _sessions.get(session_id)


def pop_session(session_id: str) -> dict[str, Any] | None:
    """移除并返回会话映射"""
    return _sessions.pop(session_id, None)


def peer_of(
    session_id: str, user_id: int, device_id: str, role: str
) -> tuple[str, _Conn | None]:
    """
    取会话中某设备（按 user_id + 角色）的对端。

    v1.12.0 审查 S2：必须校验会话归属（user_id 与角色参与者），
    防止跨账号或非参与方注入/关闭他人会话。
    """
    info = _sessions.get(session_id)
    if info is None:
        return "", None
    if int(info["user_id"]) != int(user_id):
        return "", None
    user = _conns.get(info["user_id"]) or {}
    if role == "controller":
        if info["controller"] != device_id:
            return "", None
        return info["host"], user.get(_key(info["host"], "host"))
    if role == "host":
        if info["host"] != device_id:
            return "", None
        return info["controller"], user.get(_key(info["controller"], "controller"))
    return "", None


def stats() -> dict[str, int]:
    """内存注册表统计（测试/诊断用）"""
    return {
        "connections": sum(len(v) for v in _conns.values()),
        "sessions": len(_sessions),
    }


def get_conn(
    user_id: int, device_id: str, role: str = "host"
) -> _Conn | None:
    """取某账号某设备某角色的在线连接（不存在返回 None）"""
    return (_conns.get(int(user_id)) or {}).get(_key(device_id, role))


async def drop_sessions_for(
    user_id: int, device_id: str, role: str = "host"
) -> None:
    """
    公开的会话清理入口（设备断开 / 关闭允许开关时调用），并通知对端 close。

    审查 R5-1：必须取连接槽位锁 —— 否则可在 `_handle_open` 持锁期间插入，
    出现 ctrl 收到 close 后又收到 open_ok 的幽灵会话。
    """
    guard = connection_guard(int(user_id), device_id, role)
    async with guard:
        dropped = _take_sessions_for(int(user_id), str(device_id), str(role))
        for peer, sid in dropped:
            await send_conn(peer, {"type": "close", "session_id": sid})


async def close_user_connections(user_id: int) -> int:
    """
    关闭某账号的全部远控 WS 连接并清理会话（v1.12.0 审查 S3）。

    在登出 / 改密 / TOTP 变更 / 禁用 / 删除用户时调用 —— 认证吊销必须
    覆盖长连接，否则已建立的远控 WS 仍能继续收发帧。
    """
    # 审查 R5-1：先按槽位 key 排序取全部 guard（防死锁），再 pop/关闭；
    # 这样不会在 `_handle_open` 持锁期间插入而留下幽灵会话。
    async with _lock:
        user = _conns.pop(int(user_id), None) or {}
        sessions = [(sid, info) for sid, info in _sessions.items()
                    if info["user_id"] == int(user_id)]
        for sid, _info in sessions:
            _sessions.pop(sid, None)
    conns = list(user.values())
    slot_keys = sorted({(c.device_id, c.role) for c in conns})
    guards = [connection_guard(int(user_id), dev, role) for dev, role in slot_keys]
    for g in guards:
        await g.acquire()
    try:
        for conn in conns:
            try:
                await conn.ws.close(code=4401)
            except Exception:  # noqa: BLE001 - 连接已断开
                pass
    finally:
        for g in reversed(guards):
            g.release()
    return len(conns)


def encode_frame(session_key: bytes, payload: dict[str, Any]) -> str:
    """用会话密钥把一帧加密成 JSON 字符串（供 WebSocket 发送）"""
    from src.utils.crypto import encrypt

    envelope = encrypt(
        session_key, json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )
    return json.dumps(envelope, ensure_ascii=False)


def decode_frame(session_key: bytes, raw: str) -> dict[str, Any] | None:
    """解密一帧；失败返回 None（不抛异常，调用方按协议错误关闭）"""
    from src.utils.crypto import decrypt

    try:
        envelope = json.loads(raw)
        if not isinstance(envelope, dict):
            return None
        plain = decrypt(session_key, envelope.get("nonce", ""),
                        envelope.get("ciphertext", ""))
        data = json.loads(plain.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - 任一环节失败都按无效帧处理
        return None
