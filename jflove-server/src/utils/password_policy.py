"""
密码强度策略

现状问题（v1.11.0 之前）：服务端**只判断非空**，`"1234"` 也能通过，
而 `bcrypt` 只能防「哈希被拖库后离线爆破」，防不了「弱密码被猜中」。

策略取舍：
  - **不强制**大小写数字符号四选三 —— 强制复杂度会诱导用户写 `Password1!`
    这类「符合规则但极易猜」的密码，反而降低实际强度。
  - 采用 NIST SP 800-63B 的现代口径：**长度优先 + 弱口令黑名单**。
  - 上限 128 字符：bcrypt 只取前 72 字节（历史实现），过长会被静默截断
    —— 那会让「密码长度看起来够、实际强度不增加」，属静默失败，必须显式拦。

本模块只做**服务端**校验。前端可以做提示，但**不得**成为唯一防线。
"""

import re

#: 最小长度（NIST SP 800-63B 建议用户自选密码至少 8 位，推荐 12+）
MIN_LENGTH = 8
#: 最大长度：bcrypt 处理前 72 字节，超长部分会被忽略 → 必须显式拒绝
MAX_LENGTH = 72

#: 弱口令黑名单（常见弱密码 + 本项目相关词）
#: 只取小写比较；不追求大全，覆盖最常见的即可（完整字典式防护应由限流承担）
_WEAK_PASSWORDS = {
    "12345678", "123456789", "1234567890", "password", "password1", "password123",
    "qwertyui", "qwerty123", "abc12345", "11111111", "00000000", "88888888",
    "iloveyou", "admin123", "administrator", "root1234", "letmein1", "welcome1",
    "passw0rd", "p@ssw0rd", "1qaz2wsx", "zaq12wsx", "asdfghjk", "qazwsxedc",
    "jflove", "jflove123", "jflove2024", "jflove2025", "jflove2026",
}

#: 纯重复字符（如 aaaaaaaa / 11111111）
_REPEAT_RE = re.compile(r"^(.)\1+$")
#: 纯连续序列（如 12345678 / abcdefgh），升序或降序
_SEQUENCE_LEN = 8


def _is_sequential(text: str) -> bool:
    """
    判断字符串是否为连续递增/递减序列（如 12345678、abcdefgh）。

    :param text: 待判断字符串（小写化后）
    :returns: 是连续序列返回 True
    """
    if len(text) < _SEQUENCE_LEN:
        return False
    diffs = {ord(b) - ord(a) for a, b in zip(text, text[1:])}
    return len(diffs) == 1 and diffs.pop() in (1, -1)


def validate_password(password: str, username: str = "") -> None:
    """
    校验密码强度，不合规抛 `ValueError`（消息可直接展示给用户）。

    检查顺序按「用户最容易理解的优先」：
      1. 非空
      2. 长度区间
      3. 不得与用户名相同/高度相似
      4. 不得是常见弱口令
      5. 不得是纯重复 / 连续序列

    :param password: 明文密码
    :param username: 关联用户名（用于「密码不能等于用户名」检查）
    :raises ValueError: 不合规，消息为面向用户的中文提示
    """
    if not password:
        raise ValueError("密码不能为空")
    if len(password) < MIN_LENGTH:
        raise ValueError(f"密码至少需要 {MIN_LENGTH} 位")
    # 按 UTF-8 字节数检查上限（bcrypt 的 72 字节是字节级限制，不是字符数）
    if len(password.encode("utf-8")) > MAX_LENGTH:
        raise ValueError(f"密码过长（最多 {MAX_LENGTH} 字节）")

    lowered = password.lower()
    if username and lowered == username.lower():
        raise ValueError("密码不能与用户名相同")
    if username and len(username) >= 4 and lowered.startswith(username.lower()):
        raise ValueError("密码不能以用户名开头")

    if lowered in _WEAK_PASSWORDS:
        raise ValueError("密码过于常见，请更换更复杂的密码")
    # 用 lowered 而非原始 password：否则 `AaAaAaAa` 能绕过重复校验（L-3）
    if _REPEAT_RE.match(lowered):
        raise ValueError("密码不能是重复的单个字符")
    if _is_sequential(lowered):
        raise ValueError("密码不能是连续递增或递减的字符序列")
