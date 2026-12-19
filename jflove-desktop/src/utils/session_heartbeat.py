"""
桌面端会话心跳（v1.12.0）

背景：v1.11.3 的会话续期只依赖渲染层 60s `setInterval` 调 `auth.keepalive`
（只续 JWT，不重建 ECDH）。这有两个问题：
  1. 窗口最小化/隐藏到托盘时，渲染层定时器可能被节流甚至暂停；
  2. 服务端 `session_key` 有 24h TTL（`SESSION_EXPIRE_HOURS`），到期后
     请求会 401，旧链路要到 401 才能发现（且 detail 丢失过）。

本模块把心跳放到 **Python 侧**（`QTimer` 每 60s 触发一次），在一个后台线程里：
  - `token_manager.ensure_valid()`：Access Token 临近过期时续约；
  - 若 `key_exchange_time` 超过 20h（24h TTL 的安全余量），调用
    `auth_service.refresh_key_exchange()`（带旧会话密钥 proof）刷新 ECDH 密钥。

网络请求放后台线程，不阻塞 GUI；并发用 `_running` 标志单飞。
"""

from __future__ import annotations

import threading
import time

from src.utils.logger import get_logger

logger = get_logger(__name__)

#: 心跳间隔（秒）
HEARTBEAT_INTERVAL_SECONDS = 60

#: ECDH 会话密钥刷新阈值（秒）：服务端 TTL 24h，提前到 20h 刷新
KEY_EXCHANGE_REFRESH_AFTER_SECONDS = 20 * 3600


def needs_key_refresh(key_exchange_time: float, now: float | None = None) -> bool:
    """
    判断 ECDH 会话密钥是否需要主动刷新。

    :param key_exchange_time: 上次密钥交换时间（Unix 秒；0 表示未知/未建立）
    :param now: 当前时间（缺省 time.time()，测试可注入）
    :returns: True 表示已超过 20h 阈值
    """
    if not key_exchange_time or key_exchange_time <= 0:
        return False
    current = time.time() if now is None else now
    return (current - key_exchange_time) >= KEY_EXCHANGE_REFRESH_AFTER_SECONDS


def _tick_once() -> None:
    """执行一次心跳（后台线程内调用）"""
    from src.services import auth_service
    from src.utils import token_manager
    from src.utils.session import session_manager

    if not session_manager.is_logged_in():
        return
    # 1) JWT 主动续约
    try:
        token_manager.ensure_valid()
    except Exception as exc:  # noqa: BLE001 - 失败不登出，下轮再试
        logger.warning("会话心跳续约失败: %s", type(exc).__name__)
    # 2) ECDH 会话密钥到期前主动刷新
    if needs_key_refresh(session_manager.key_exchange_time):
        try:
            auth_service.refresh_key_exchange()
            logger.info("会话心跳：已主动刷新 ECDH 会话密钥")
        except Exception as exc:  # noqa: BLE001 - 失败交给 401 恢复链
            logger.warning("会话心跳刷新会话密钥失败: %s", type(exc).__name__)


def _safe_tick() -> None:
    """在后台线程里跑一次心跳，异常不抛出（线程不能打崩）"""
    try:
        _tick_once()
    except Exception as exc:  # noqa: BLE001
        logger.warning("会话心跳异常: %s", type(exc).__name__)


class SessionHeartbeat:
    """Python 侧会话心跳：定时在后台线程挑一次 `_tick_once`（单飞）。"""

    def __init__(self) -> None:
        self._running = False
        self._lock = threading.Lock()

    def tick(self) -> None:
        """由 QTimer 触发：若上一轮还没跑完就跳过本轮"""
        with self._lock:
            if self._running:
                return
            self._running = True

        def _run() -> None:
            try:
                _safe_tick()
            finally:
                with self._lock:
                    self._running = False

        threading.Thread(target=_run, name="jflove-session-heartbeat", daemon=True).start()


def start_heartbeat(app) -> object:
    """
    在桌面端主进程安装会话心跳定时器。

    :param app: QApplication（QTimer 需要事件循环）
    :returns: QTimer 对象（调用方保存引用防被 GC）
    """
    from PySide6.QtCore import QTimer

    heartbeat = SessionHeartbeat()
    timer = QTimer(app)
    timer.setInterval(HEARTBEAT_INTERVAL_SECONDS * 1000)
    timer.timeout.connect(heartbeat.tick)
    timer.start()
    return timer
