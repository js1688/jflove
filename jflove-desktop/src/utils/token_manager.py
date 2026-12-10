"""
令牌主动续约管理器（认证体系 v2.0，v1.11.0）

职责：
  1. **主动续约**：Access Token 到期前（剩余 < 15% TTL，即约 9 分钟）自动用
     refresh token 换新令牌，**不依赖 401 后重试**。
  2. **排他锁 + 单飞**：并发线程同时发现要续约时，只有一个真正执行，
     其余等待 —— 避免多个线程同时消费**一次性** refresh token
     （第二个线程会拿已用过的令牌，服务端判定重放并吊销全部令牌）。
  3. **长任务安全**：上传/下载开始时用 `snapshot_token()` 冻结当前令牌，
     续约只影响后续新请求，不打断已在进行的传输。

为什么必须用真锁（而不是布尔标记）：
  Python 侧是多线程的（QThread 工作线程 + 主线程），与 JS 的单线程模型不同。
  `threading.RLock` 保证同一时刻只有一个线程进入续约临界区，其余阻塞等待，
  拿到的一定是**续约后的新令牌**。

线程安全说明：
  - `_lock` 保护 `_renewing` 标志与续约调用本身；
  - 续约成功后写回 `session_manager` 并持久化，全程在锁内完成，
    避免「令牌已换新但 session.json 还是旧的」这种中间态被其他线程读到。

安全说明：
  - 不在日志输出任何令牌内容（AGENTS.md §9.4）。
  - refresh token 一次性，轮换后的新值必须立刻持久化，否则重启会丢失。
"""

import threading
import time

from src.services import auth_service
from src.utils.logger import get_logger
from src.utils.session import session_manager

logger = get_logger(__name__)

#: 触发续约的剩余秒数（1 小时 TTL 的 15%）
RENEW_THRESHOLD_SECONDS = 3600 * 0.15

#: 续约最小间隔（秒）：防止高频抖动把一次性 refresh token 快速耗尽
MIN_RENEW_INTERVAL_SECONDS = 5.0

#: 排他锁：保证同一时刻只有一个线程在续约
_lock = threading.RLock()

#: 是否正在续约（仅在持锁时读写）
_renewing = False

#: 上次续约尝试时间戳
_last_attempt = 0.0

#: 最后一次续约失败的异常（None = 没有失败或刚成功）
#: 调用方据此区分「服务端明确拒绝（401/403）」与「网络不可达」。
_last_error: Exception | None = None


def should_renew() -> bool:
    """
    判断当前令牌是否临近过期、需要续约。

    :returns: 需要续约返回 True
    """
    if not session_manager.token or not session_manager.refresh_token:
        return False
    expires_at = session_manager.token_expires_at
    if not expires_at:
        return False

    remaining = expires_at - time.time()
    if remaining <= 0:
        return True
    return remaining < RENEW_THRESHOLD_SECONDS


def renew_now(force: bool = False) -> bool:
    """
    执行一次令牌续约（排他锁 + 单飞）。

    并发调用时：第一个进入的线程真正发起请求，其余线程**阻塞等待**
    （RLock 的可重入性保证同线程递归调用不死锁）。

    :param force: True 表示忽略「最小间隔」限制（用于 401 兜底重试）
    :returns: 续约成功返回 True；无 refresh token 或失败返回 False
    """
    global _renewing, _last_attempt

    # 递归保护：续约请求本身也会走 http_client._build_payload → ensure_valid()，
    # 若不加判定会无限递归。RLock 可重入虽不死锁，但会重复消费 refresh token，
    # 服务端会把它当重放并吊销全部令牌 —— 必须显式拦住。
    if _renewing:
        return False

    with _lock:
        # 单飞：若另一线程已在续约，它持锁期间我们已经等在门外；
        # 等它释放后这里再判断一次「是否刚续过」，避免重复消费。
        if _renewing:
            return False
        now = time.time()
        already_expired = session_manager.token_expires_at <= now
        if not force and not already_expired:
            if now - _last_attempt < MIN_RENEW_INTERVAL_SECONDS:
                return False

        if not session_manager.refresh_token:
            return False

        _renewing = True
        _last_attempt = now
        global _last_error
        _last_error = None
        try:
            # 复用 auth_service.refresh_token()：它内部走 http_client，
            # 会正确处理加密信封与 ECDH 类 401 的静默续约。
            auth_service.refresh_token()
            logger.info("令牌主动续约成功")
            return True
        except Exception as e:  # noqa: BLE001
            # 续约失败不在这里登出：可能是网络抖动。
            # 真正的登出由 401 处理链决定，避免用户莫名掉线。
            # 但要把异常留给调用方（恢复流程/心跳要区分「服务端拒绝」与「网络不可达」）。
            _last_error = e
            logger.warning("令牌主动续约失败: %s", type(e).__name__)
            return False
        finally:
            _renewing = False


def ensure_valid() -> bool:
    """
    在发起请求前调用：若临近过期则主动续约。

    :returns: True 表示令牌可用（无需续约或续约成功）
    """
    if not should_renew():
        return True
    return renew_now()


def last_error() -> Exception | None:
    """返回最后一次续约失败的异常（成功或未尝试时为 None）。"""
    return _last_error


def snapshot_token() -> str:
    """
    冻结当前令牌（供长任务使用）。

    长任务开始时调用，拿到当前令牌后即使后台完成续约也不影响该任务 ——
    服务端对「旧令牌 + 未过期」仍放行，传输不会中断。

    :returns: 当前 access token（可能为空串）
    """
    return session_manager.token


def is_renewing() -> bool:
    """是否正在续约（供 UI 显示状态）。"""
    return _renewing


def reset() -> None:
    """重置内部状态（登出时调用）。"""
    global _renewing, _last_attempt
    with _lock:
        _renewing = False
        _last_attempt = 0.0
