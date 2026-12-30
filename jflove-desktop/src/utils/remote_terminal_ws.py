"""
同账号设备远程终端中继连接（v1.12.0 · 桌面端）

架构（用户裁决 · 路线 A）：
  - 被控端（host）本地常驻一条到服务端 `/api/v1/remote/ws` 的 WebSocket 连接；
    默认开启「允许同账号设备远程打开本机终端」（本机配置 `remote_terminal.json`）。
  - 控制端（controller）通过同一个 WS 端点连接，收到在线设备列表后发起 `open`。
  - 所有帧都是加密信封（`{"nonce","ciphertext"}`），用当前与服务端的 ECDH
    会话密钥（`session_manager.session_key`）+ ChaCha20-Poly1305 加解密；
    服务端解密后按目标设备重新加密转发。

本模块只负责**网络与协议**（WS 客户端、加解密、发送/接收队列）；
本机 shell 的启动复用 `local_terminal_service.LocalSession`，
控制端渲染复用 `TerminalHost`（一个本机 WebSocket 通道，与现有终端一致）。

注意：
  - 独立线程 + 独立 asyncio 事件循环（桌面主线程是 Qt，不跑 asyncio）；
  - 不写终端内容日志（只记 device_id / session_id）。
"""

from __future__ import annotations

import asyncio
import json
import random
import threading
import time
import uuid
from typing import Any, Callable

from src.utils.logger import get_logger

logger = get_logger(__name__)

#: WebSocket 端点路径
WS_PATH = "/api/v1/remote/ws"

#: 重连间隔（秒）
RECONNECT_SECONDS = 5.0

#: 被服务端顶号（close 4400）后的最大退避间隔（秒）
MAX_RECONNECT_SECONDS = 60.0

#: 连接稳定存活超过该秒数后才认为「顶号退避」可以复位（避免 ack 后立刻被顶号又回到 5s）
STABLE_CONNECTION_SECONDS = 30.0

#: 设备 ID 本地配置文件（storage/device_id.json，走 local_crypto）
_DEVICE_ID_FILE = "device_id.json"


def _is_superseded(exc: BaseException) -> bool:
    """异常是否为服务端「同槽位被新连接替换」关闭（close code 4400）"""
    rcvd = getattr(exc, "rcvd", None)
    return getattr(rcvd, "code", None) == 4400


def _next_backoff(current: float, superseded: bool, connected_for: float) -> float:
    """计算下一次重连等待秒数（纯函数便于单测）：

    - 普通断线：回到 5s；
    - 被顶号（4400）：指数退避至 60s；但若本次连接稳定存活 ≥30s 才被顶号，
      从 2× 起步（10s），避免「刚稳定又被顶号」立刻回到 5s 形成风暴。
    """
    if not superseded:
        return RECONNECT_SECONDS
    if connected_for >= STABLE_CONNECTION_SECONDS:
        return min(RECONNECT_SECONDS * 2.0, MAX_RECONNECT_SECONDS)
    return min(max(RECONNECT_SECONDS, current * 2.0), MAX_RECONNECT_SECONDS)


def _ws_url(base_url: str) -> str:
    """把 http(s) 服务端地址转成 ws(s) 地址"""
    base = (base_url or "").rstrip("/")
    if base.startswith("https://"):
        return "wss://" + base[len("https://"):] + WS_PATH
    if base.startswith("http://"):
        return "ws://" + base[len("http://"):] + WS_PATH
    return base + WS_PATH


def get_or_create_device_id() -> str:
    """
    读取本机设备 ID（`storage/device_id.json`），不存在则生成并落盘。

    :returns: 设备 ID（UUID hex）
    """
    import os

    from src.utils import local_crypto

    from src.config import settings

    path = os.path.join(settings.LOCAL_STORAGE_DIR, _DEVICE_ID_FILE)
    try:
        ok, raw = local_crypto.read_json_or_none(path)
        if ok and isinstance(raw, dict):
            dev = str(raw.get("device_id") or "").strip()
            if dev:
                return dev
    except Exception:  # noqa: BLE001 - 读取失败按未生成处理
        pass
    dev = uuid.uuid4().hex
    try:
        local_crypto.write_json_guarded(path, {"device_id": dev})
    except Exception as exc:  # noqa: BLE001 - 落盘失败不阻塞（本次用内存值）
        logger.warning("保存设备 ID 失败: %s", type(exc).__name__)
    return dev


def _encrypt_frame(payload: dict, key: bytes | None = None) -> str:
    """
    用会话密钥加密一帧（会话密钥不存在返回空串）。

    :param payload: 业务帧
    :param key: 指定密钥（缺省取当前 session_manager.session_key）
    """
    from src.utils.crypto import encrypt
    from src.utils.session import session_manager

    use_key = key if key is not None else session_manager.session_key
    if not use_key:
        return ""
    return json.dumps(encrypt(use_key, payload), ensure_ascii=False)


def _decrypt_frame(raw: str, key: bytes | None = None) -> dict | None:
    """用会话密钥解密一帧；失败返回 None（key 缺省取当前 session_manager.session_key）"""
    from src.utils.crypto import decrypt
    from src.utils.session import session_manager

    use_key = key if key is not None else session_manager.session_key
    if not use_key:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        plain = decrypt(use_key, data.get("nonce", ""), data.get("ciphertext", ""))
        return plain if isinstance(plain, dict) else None
    except Exception:  # noqa: BLE001 - 无效帧按丢弃处理
        return None


class RemoteTerminalConnection:
    """
    一条远程终端 WS 连接（可以是 host，也可以是 controller）。

    :param role: "host" | "controller"
    :param on_frame: 收到已解密业务帧的回调
    :param on_connected: 连接建立并完成 hello 后的回调（可选）
    """

    def __init__(
        self,
        role: str,
        *,
        on_frame: Callable[[dict], None] | None = None,
        on_connected: Callable[[], None] | None = None,
        on_disconnected: Callable[[], None] | None = None,
    ) -> None:
        self.role = role
        self.device_id = get_or_create_device_id()
        self.on_frame = on_frame
        self.on_connected = on_connected
        self.on_disconnected = on_disconnected
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ws: Any = None
        self._outbox: asyncio.Queue | None = None
        self._stop = threading.Event()
        self._connected = threading.Event()
        #: 本条 WS 连接握手时冻结的会话密钥（v1.12.0：ECDH 刷新/轮换后
        #: 不改变已建立的连接；重连时才使用新的 session_key）
        self._frame_key: bytes | None = None
        #: 当前重连等待（秒）：被顶号后指数退避；普通断线复位 5s，稳定连接后顶号从 10s 起步
        self._backoff = RECONNECT_SECONDS
        #: 本次连接收到 ack 的 monotonic 时间（用于判断是否稳定存活）
        self._connected_at: float = 0.0

    # ── 生命周期 ────────────────────────────────────

    def start(self) -> None:
        """启动后台线程（事件循环 + 连接维持）"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name=f"remote-term-{self.role}", daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """停止连接（关闭 WS 并等待后台线程退出）"""
        self._stop.set()
        self._connected.clear()
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._cancel_tasks)
            except Exception:  # noqa: BLE001 - 循环已结束
                pass
        ws = self._ws
        if ws is not None:
            try:
                loop = self._loop
                if loop is not None:
                    asyncio.run_coroutine_threadsafe(ws.close(), loop)
            except Exception:  # noqa: BLE001
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3.0)

    def is_connected(self) -> bool:
        """是否已连接并完成 hello"""
        return self._connected.is_set() and not self._stop.is_set()

    def is_alive(self) -> bool:
        """后台线程是否仍在运行（含重连等待期；服务层据此复用同一连接对象）"""
        if self._stop.is_set():
            return False
        # 已创建但尚未 start()（持生命周期锁期间）也视为存活，避免并发调用重复创建
        if self._thread is None:
            return True
        return self._thread.is_alive()

    def send(self, payload: dict) -> bool:
        """
        发送一帧（从任意线程调用；投递到事件循环的 outbox）。

        :returns: True 已入队；False 未连接/入队失败
        """
        loop = self._loop
        box = self._outbox
        if loop is None or box is None or not self._connected.is_set():
            return False
        try:
            loop.call_soon_threadsafe(box.put_nowait, payload)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _cancel_tasks(self) -> None:
        """取消当前连接的任务（由 stop 经事件循环调用）"""
        task = getattr(self, "_main_task", None)
        if task is not None and not task.done():
            task.cancel()

    # ── 后台线程 ────────────────────────────────────

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._supervise())
        except asyncio.CancelledError:
            # stop() 主动取消：正常退出，不打异常堆栈
            pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("远程终端连接线程退出: %s", type(exc).__name__)
        finally:
            try:
                loop.close()
            except Exception:  # noqa: BLE001
                pass

    async def _supervise(self) -> None:
        """连接维持循环：断开后按间隔重连，直到 stop"""
        import websockets

        # stop() 取消的是整个 supervise 任务（连接中 / 重连等待中都能立即退出）
        self._main_task = asyncio.current_task()
        while not self._stop.is_set():
            superseded = False
            connected_for = 0.0
            try:
                from src.utils.session import session_manager

                if not session_manager.is_logged_in():
                    await asyncio.sleep(1.0)
                    continue
                base = session_manager.server_url
                session_id = session_manager.session_id
                if not base or not session_id:
                    await asyncio.sleep(1.0)
                    continue
                url = _ws_url(base)
                headers = {"X-Session-ID": session_id}
                # websockets >= 14 的 asyncio 客户端参数是 additional_headers
                # （旧版是 extra_headers）；按函数签名选择，避免运行时 TypeError。
                import inspect as _inspect

                hdr_kw = (
                    "additional_headers"
                    if "additional_headers" in _inspect.signature(websockets.connect).parameters
                    else "extra_headers"
                )
                # 冻结本连接的会话密钥（与握手 X-Session-ID 对应）
                self._frame_key = session_manager.session_key
                async with websockets.connect(
                    url, **{hdr_kw: headers},
                    max_size=8 * 1024 * 1024,
                    ping_interval=None, open_timeout=10,
                    # 帧内容已是加密信封（高熵），permessage-deflate 只会白烧 CPU；
                    # 不协商压缩扩展，降低每帧延迟
                    compression=None,
                ) as ws:
                    self._ws = ws
                    self._outbox = asyncio.Queue()
                    hello = self._hello_payload()
                    await ws.send(_encrypt_frame(hello, self._frame_key))
                    reader = asyncio.create_task(self._reader(ws))
                    writer = asyncio.create_task(self._writer(ws, self._outbox))
                    pinger = asyncio.create_task(self._pinger())
                    tasks = [reader, writer, pinger]
                    try:
                        done, pending = await asyncio.wait(
                            tasks, return_when=asyncio.FIRST_COMPLETED,
                        )
                        for t in pending:
                            t.cancel()
                        # 消费已完成任务的异常，避免 "Task exception was never retrieved"
                        for t in done:
                            if t.cancelled():
                                continue
                            exc = t.exception()
                            if exc is None:
                                continue
                            if _is_superseded(exc):
                                superseded = True
                            elif not isinstance(exc, websockets.exceptions.ConnectionClosed):
                                logger.debug("远程终端连接任务异常: %s",
                                             type(exc).__name__)
                    finally:
                        if self._connected.is_set() and self._connected_at:
                            connected_for = time.monotonic() - self._connected_at
                        for t in tasks:
                            if not t.done():
                                t.cancel()
                        try:
                            await asyncio.gather(*tasks, return_exceptions=True)
                        except asyncio.CancelledError:
                            pass
                        self._connected.clear()
                        self._connected_at = 0.0
                        self._ws = None
                        self._outbox = None
                    if not self._stop.is_set():
                        self._notify_disconnected()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 断线重连
                if _is_superseded(exc):
                    superseded = True
                logger.info("远程终端连接断开/失败: %s", type(exc).__name__)
                self._connected.clear()
                self._connected_at = 0.0
                self._ws = None
                self._outbox = None
                if not self._stop.is_set():
                    self._notify_disconnected()
            # 同槽位被其它连接顶号：指数退避 + 抖动，避免两边互踢风暴
            self._backoff = _next_backoff(self._backoff, superseded, connected_for)
            if not self._stop.is_set():
                await asyncio.sleep(self._backoff + random.uniform(0.0, 1.0))

    def _notify_disconnected(self) -> None:
        """连接断开时回调（v1.12.0 审查：被控端须清理 shell，不留孤儿进程）"""
        cb = self.on_disconnected
        if cb is None:
            return
        try:
            cb()
        except Exception as exc:  # noqa: BLE001 - 回调失败不影响重连
            logger.debug("远程终端断开回调失败: %s", type(exc).__name__)

    def _hello_payload(self) -> dict:
        """握手首帧内容"""
        import platform

        from src.config.settings import APP_VERSION
        from src.utils.session import session_manager
        from src.utils.remote_terminal_config import is_remote_terminal_allowed

        payload: dict[str, Any] = {
            "type": "hello",
            "token": session_manager.token,
            "device_id": self.device_id,
            "role": self.role,
            "name": platform.node() or self.device_id[:8],
            "platform": platform.system().lower(),
            "app_version": APP_VERSION,
            "can_host_terminal": (
                is_remote_terminal_allowed() if self.role == "host" else False
            ),
        }
        return payload

    async def _reader(self, ws: Any) -> None:
        """读帧并回调业务逻辑"""
        async for raw in ws:
            data = _decrypt_frame(str(raw), self._frame_key)
            if data is None:
                continue
            ftype = str(data.get("type") or "")
            if ftype == "ack":
                self._connected_at = time.monotonic()
                self._connected.set()
                if self.on_connected is not None:
                    try:
                        self.on_connected()
                    except Exception:  # noqa: BLE001
                        pass
                continue
            if self.on_frame is not None:
                try:
                    self.on_frame(data)
                except Exception as exc:  # noqa: BLE001 - 单帧失败不断链
                    logger.debug("处理远程终端帧失败: %s", type(exc).__name__)

    async def _pinger(self) -> None:
        """周期性发送加密 ping（审查 S6：服务端 60s 心跳过滤需要客户端保活）"""
        while True:
            await asyncio.sleep(20)
            key = self._frame_key
            if key is None or not self._connected.is_set():
                continue
            raw = _encrypt_frame({"type": "ping"}, key)
            if not raw:
                continue
            try:
                await self._ws.send(raw)
            except Exception:  # noqa: BLE001 - 断线由 reader/writer 发现
                return

    async def _writer(self, ws: Any, box: asyncio.Queue) -> None:
        """从 outbox 取帧加密发送"""
        while True:
            payload = await box.get()
            raw = _encrypt_frame(payload, self._frame_key)
            if not raw:
                continue
            await ws.send(raw)
