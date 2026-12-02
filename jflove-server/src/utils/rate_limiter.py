"""
登录限流 / 防爆破

现状问题（v1.11.0 之前）：服务端**没有任何限流**。
`POST /api/v1/auth/login` 可以被无限次调用，配合「密码只判非空」的策略，
在线爆破几乎无成本。

设计取舍：
  - **内存计数**，不落库：单实例自托管场景足够；重启清空可接受
    （重启本身就会让内存 session 失效，攻击收益随之归零）。
  - **双维度**：`username` 与 `客户端 IP` 各自计数。
    只按 IP 限 → 攻击者换 IP 绕过；只按 username 限 → 攻击者遍历用户名。
  - **固定窗口 + 锁定**：连续 `LOGIN_MAX_FAILURES` 次失败 → 锁 `LOGIN_LOCKOUT_SECONDS`。
  - 成功登录后**清空该 username 的失败计数**（但不清 IP 计数，
    防止「先爆破一堆账号再登录自己」洗白 IP）。

注意：IP 取 `X-Forwarded-For` 的第一个值（反向代理场景）；
若无该头则用直连地址。**不能只信 XFF**（可伪造），但自托管场景下
它与直连地址联合使用已经足够，且真正的防线是 username 维度。
"""

import time
from dataclasses import dataclass, field

from src.config.settings import (
    KEY_EXCHANGE_MAX_PER_MINUTE,
    LOGIN_FAILURE_WINDOW_SECONDS,
    LOGIN_LOCKOUT_SECONDS,
    LOGIN_MAX_FAILURES,
)
from src.utils.logger import get_logger

logger = get_logger(__name__)


@dataclass
class _FailureRecord:
    """单个 key 的失败计数与锁定状态"""
    count: int = 0
    first_failure_at: float = 0.0
    locked_until: float = 0.0
    #: 滑动窗口内的失败时间戳（用于精确判断窗口内次数）
    timestamps: list[float] = field(default_factory=list)


#: username -> 失败记录
_user_failures: dict[str, _FailureRecord] = {}
#: 客户端 IP -> 失败记录
_ip_failures: dict[str, _FailureRecord] = {}
#: IP -> 密钥交换时间戳列表（每分钟上限）
_key_exchange_hits: dict[str, list[float]] = {}


def get_client_ip(request) -> str:
    """
    从请求中提取客户端 IP。

    优先取 `X-Forwarded-For` 首个地址（反向代理），否则用直连地址。

    :param request: FastAPI Request 或任何带 headers/client 的对象
    :returns: IP 字符串；无法获取时返回 "unknown"
    """
    try:
        # ⚠ 取 XFF 的**最后一个**值，不是第一个。
        #
        # 原因（S-3 缺陷）：nginx 用 `$proxy_add_x_forwarded_for` 追加时，
        # 把**客户端自带**的 XFF 放在最前、真实 IP 追加在最后。若取第一个，
        # 攻击者只要自带 `X-Forwarded-For: <随机值>` 就能让每个请求看起来
        # 来自不同 IP，IP 维度限流形同虚设（实测 40 次尝试 0 次被限）。
        # 取最后一个得到的是「最靠近我们的可信代理追加的那个地址」。
        #
        # 更严格的做法是只信任固定数量的反向代理并取对应位置；
        # 自托管单层 nginx 场景下「取最后一个」已足够且不会误伤。
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            parts = [p.strip() for p in forwarded.split(",") if p.strip()]
            if parts:
                return parts[-1]
        if getattr(request, "client", None) and request.client.host:
            return request.client.host
    except Exception:  # noqa: BLE001
        pass
    return "unknown"


def _prune(record: _FailureRecord, now: float) -> None:
    """
    清理记录中超出滑动窗口的时间戳。

    :param record: 待清理记录
    :param now: 当前时间戳
    """
    cutoff = now - LOGIN_FAILURE_WINDOW_SECONDS
    record.timestamps = [t for t in record.timestamps if t >= cutoff]
    record.count = len(record.timestamps)


def check_login_allowed(username: str, client_ip: str) -> None:
    """
    登录前置检查：判断该 username / IP 是否处于锁定状态。

    :param username: 登录用户名（小写规范化后由调用方传入）
    :param client_ip: 客户端 IP
    :raises ValueError: 已被锁定，消息含剩余秒数
    """
    now = time.time()
    for record, label in (
        (_user_failures.get(username), "该账号"),
        (_ip_failures.get(client_ip), "当前网络"),
    ):
        if record is None:
            continue
        if record.locked_until > now:
            remain = int(record.locked_until - now)
            raise ValueError(f"{label}登录尝试过于频繁，请 {remain} 秒后再试")


def record_login_failure(username: str, client_ip: str) -> None:
    """
    记录一次登录失败；达到阈值则锁定。

    :param username: 登录用户名
    :param client_ip: 客户端 IP
    """
    now = time.time()
    for store, key in ((_user_failures, username), (_ip_failures, client_ip)):
        record = store.setdefault(key, _FailureRecord())
        # 已被锁定则不重复累计（避免无限延长锁定）
        if record.locked_until > now:
            continue
        record.timestamps.append(now)
        _prune(record, now)
        if record.count >= LOGIN_MAX_FAILURES:
            record.locked_until = now + LOGIN_LOCKOUT_SECONDS
            logger.warning(
                "登录失败达到阈值，已锁定 %s 秒（key=%s）",
                LOGIN_LOCKOUT_SECONDS, key,
            )


def record_login_success(username: str) -> None:
    """
    登录成功后清空该用户的失败计数。

    只清 username 维度，**不清 IP 维度** —— 否则攻击者可以
    「爆破若干账号 → 登录自己账号」把 IP 计数洗白。

    :param username: 登录用户名
    """
    _user_failures.pop(username, None)


def check_key_exchange_allowed(client_ip: str) -> None:
    """
    密钥交换限流：单 IP 每分钟最多 `KEY_EXCHANGE_MAX_PER_MINUTE` 次。

    目的：防止无限刷 key-exchange 把服务端内存 `_session_store` 打爆
    （该字典只增不减，每个入口约 32 字节密钥 + UUID 开销）。

    :param client_ip: 客户端 IP
    :raises ValueError: 超过速率上限
    """
    now = time.time()
    window_start = now - 60
    hits = [t for t in _key_exchange_hits.get(client_ip, []) if t >= window_start]
    if len(hits) >= KEY_EXCHANGE_MAX_PER_MINUTE:
        raise ValueError("密钥交换请求过于频繁，请稍后重试")
    hits.append(now)
    _key_exchange_hits[client_ip] = hits


def reset_for_tests() -> None:
    """
    清空所有限流状态（仅测试用）。

    ⚠ 生产代码不得调用。
    """
    _user_failures.clear()
    _ip_failures.clear()
    _key_exchange_hits.clear()


# ── TOTP 专用计数（与密码登录**隔离**）──────────────────────────────
#
# 为什么必须隔离（S-4 残留缺陷）：
#   早先 TOTP 验证失败直接计入 `_user_failures[username]`，但密码登录成功时
#   会 `record_login_success(username)` 把该 key 清零。而攻击者**每轮都要先
#   改用密码登录一次**（才能拿到新 challenge），于是每轮的 TOTP 失败计数
#   都被自己的登录成功清掉 —— username 维度形同不存在。
#   实测：换 IP 后 45 次错误验证码，两个维度 0 拦截。
#
# 现在 TOTP 用独立前缀 `totp:{username}` 计数，密码登录的
# `record_login_success` 只清裸 username，不会误清 TOTP 计数。

#: TOTP 失败计数的独立存储
_totp_failures: dict[str, _FailureRecord] = {}


def _totp_key(username: str) -> str:
    """把用户名映射为 TOTP 维度的独立 key（避免与密码登录共用）。"""
    return f"totp:{username}"


def check_totp_allowed(username: str, client_ip: str) -> None:
    """
    TOTP 验证前置检查：判断该账号是否因连续验证码错误被锁。

    :param username: 用户名（已小写归一化）
    :param client_ip: 客户端 IP
    :raises ValueError: 已锁定，消息含剩余秒数
    """
    now = time.time()
    record = _totp_failures.get(_totp_key(username))
    if record and record.locked_until > now:
        remain = int(record.locked_until - now)
        raise ValueError(f"验证码尝试过于频繁，请 {remain} 秒后再试")


def record_totp_failure(username: str) -> None:
    """
    记录一次 TOTP 验证失败；达到阈值则锁定该账号的 TOTP 维度。

    :param username: 用户名（已小写归一化）
    """
    now = time.time()
    key = _totp_key(username)
    record = _totp_failures.setdefault(key, _FailureRecord())
    if record.locked_until > now:
        return
    record.timestamps.append(now)
    _prune(record, now)
    if record.count >= LOGIN_MAX_FAILURES:
        record.locked_until = now + LOGIN_LOCKOUT_SECONDS
        logger.warning("TOTP 验证失败达到阈值，已锁定 %s 秒（key=%s）",
                       LOGIN_LOCKOUT_SECONDS, key)


def record_totp_success(username: str) -> None:
    """
    TOTP 验证成功后清空该账号的 TOTP 失败计数。

    注意：只清 TOTP 维度，**不影响**密码登录维度。

    :param username: 用户名（已小写归一化）
    """
    _totp_failures.pop(_totp_key(username), None)
