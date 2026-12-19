"""
同账号远程终端 · 本机配置（v1.12.0）

用户裁决：
  - 桌面端默认**允许**同账号设备远程打开本机终端（无人值守：只要登录会话有效就可用）；
  - 该开关放在「设置」里，可关闭；
  - 开关状态是**本机设置状态（本地配置）**：不存服务端、不跨设备同步；
  - 关闭后：立即断开本机已建立的远控会话 + 拒绝新的打开请求。

存储：`USER_DATA_DIR/storage/remote_terminal.json`（走 `local_crypto` 加密，沿用
`shortcuts.json` 的模式）；文件不存在时返回默认（允许）。
"""

from __future__ import annotations

import os

from src.utils import local_crypto
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: 允许同账号设备远程打开本机终端（默认 True）
KEY_ALLOW_REMOTE_TERMINAL = "allow_remote_terminal"


def config_path() -> str:
    """本机远程终端配置路径（每次读取时取最新 LOCAL_STORAGE_DIR，便于测试注入）"""
    from src.config import settings

    return os.path.join(settings.LOCAL_STORAGE_DIR, "remote_terminal.json")


def load_config() -> dict:
    """
    读取本机远程终端配置。

    文件不存在/损坏/不可解 → 返回默认值（允许），不抛异常（默认安全策略是
    「默认开启、无人值守」）。
    """
    try:
        ok, raw = local_crypto.read_json_or_none(config_path())
        if not ok or not isinstance(raw, dict):
            return {KEY_ALLOW_REMOTE_TERMINAL: True}
        return {
            KEY_ALLOW_REMOTE_TERMINAL: bool(
                raw.get(KEY_ALLOW_REMOTE_TERMINAL, True)
            ),
        }
    except Exception as exc:  # noqa: BLE001 - 配置损坏不应阻断启动
        logger.warning("读取本机远程终端配置失败（按默认允许处理）：%s",
                       type(exc).__name__)
        return {KEY_ALLOW_REMOTE_TERMINAL: True}


def is_remote_terminal_allowed() -> bool:
    """是否允许同账号设备远程打开本机终端（默认允许）"""
    return bool(load_config().get(KEY_ALLOW_REMOTE_TERMINAL, True))


def set_remote_terminal_allowed(value: bool) -> bool:
    """
    设置本机「允许同账号设备远程打开本机终端」开关并落盘。

    :returns: 写入后的开关值
    """
    payload = {KEY_ALLOW_REMOTE_TERMINAL: bool(value)}
    ok = local_crypto.write_json_guarded(config_path(), payload)
    if not ok:
        raise RuntimeError("保存本机远程终端配置失败")
    return bool(value)


def reset_for_tests() -> None:
    """删除本机配置文件（仅测试用）"""
    try:
        path = config_path()
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass
