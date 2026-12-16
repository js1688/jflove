"""
请求/响应加密中间件

提供统一的请求体解密和响应体加密能力。
除 /api/v1/auth/key-exchange、/api/v1/auth/admin-exists 和 /health 外，
所有接口均须通过此模块处理。

v1.11.4 安全修复：
  1. 空 body / 无加密信封不再返回 `{}`（旧实现允许只带 X-Session-ID 调 logout
     顶掉会话），受保护接口一律 400；
  2. 密文请求重放防护：信封内可带 `_ts`（毫秒时间戳）与 `_nonce`（16B Base64），
     服务端校验新鲜度并按 (session_id, _nonce) 短期去重；同时无论新旧客户端，
     完全相同的密文信封（同 nonce + 同 ciphertext）在去重窗口内只接受一次。
"""

import base64
import hashlib
import json
import math
import time

from fastapi import Request, HTTPException
from fastapi.responses import JSONResponse
from src.config.settings import (
    REQUEST_REPLAY_WINDOW_SECONDS,
    REQUEST_TS_TOLERANCE_SECONDS,
)
from src.services.auth_service import get_session_key
from src.utils.crypto import decrypt, encrypt
from src.utils.logger import get_logger

logger = get_logger(__name__)

#: 已接受信封的去重表：key -> 过期时间戳（秒）
#: 键为 (session_id, 哈希)，哈希来自「完整信封」或「_nonce」两条记录。
_seen_envelopes: dict[tuple[str, str], float] = {}

#: 旧客户端（无 _ts/_nonce）首次出现时只记录一次警告日志
_warned_legacy = False


def reset_replay_cache_for_tests() -> None:
    """清空重放去重表（仅测试用）。"""
    global _warned_legacy
    _seen_envelopes.clear()
    _warned_legacy = False


#: 去重表容量上限（v1.11.5）：超过后先清过期，仍超则按最早过期顺序淘汰，
#: 防止高频请求/大量 session 下内存无序增长（原实现只清过期，无上限）。
_MAX_SEEN_ENVELOPES = 200_000


def _prune_seen(now: float) -> None:
    """清理过期去重记录，避免内存无限增长；超过容量上限时淘汰最早的记录。"""
    expired = [k for k, exp in _seen_envelopes.items() if exp <= now]
    for key in expired:
        _seen_envelopes.pop(key, None)
    if len(_seen_envelopes) > _MAX_SEEN_ENVELOPES:
        overflow = len(_seen_envelopes) - _MAX_SEEN_ENVELOPES
        oldest = sorted(_seen_envelopes.items(), key=lambda kv: kv[1])[:overflow]
        for key, _exp in oldest:
            _seen_envelopes.pop(key, None)


def _envelope_digest(nonce: str, ciphertext: str) -> str:
    """返回密文信封的 SHA256 摘要（用来识别「原样重放」）。"""
    return hashlib.sha256((nonce + "|" + ciphertext).encode("utf-8")).hexdigest()


def _validate_and_record(
    session_id: str, envelope: dict, payload: dict, now: float
) -> None:
    """
    校验请求新鲜度并登记去重记录。

    判据（任一不满足 → 400）：
      1. 同一 session 内，完全相同的 (nonce, ciphertext) 信封只能出现一次；
      2. 明文载荷里的 `_nonce`（若提供）必须是 16 字节随机数的 Base64，且同会话内不重复；
      3. 明文载荷里的 `_ts`（若提供）必须是毫秒时间戳，与服务器时间偏差不超过
         REQUEST_TS_TOLERANCE_SECONDS；
      4. 旧客户端（未带 `_ts`/`_nonce`）过渡期内仍可使用，但同一信封仍不可重放。

    :raises HTTPException 400: 重放、时间戳过期或字段非法
    """
    global _warned_legacy
    _prune_seen(now)
    window = float(REQUEST_REPLAY_WINDOW_SECONDS)

    nonce = envelope.get("nonce")
    ciphertext = envelope.get("ciphertext")
    if not isinstance(nonce, str) or not isinstance(ciphertext, str):
        raise HTTPException(status_code=400, detail="请求解密失败")

    env_key = (session_id, "env:" + _envelope_digest(nonce, ciphertext))
    if env_key in _seen_envelopes:
        raise HTTPException(status_code=400, detail="请求重复或已过期")

    ts = payload.get("_ts") if isinstance(payload, dict) else None
    req_nonce = payload.get("_nonce") if isinstance(payload, dict) else None
    if ts is not None or req_nonce is not None:
        # 新协议：两个字段必须同时提供
        if ts is None or req_nonce is None:
            raise HTTPException(status_code=400, detail="请求缺少时间戳或随机数")
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            raise HTTPException(status_code=400, detail="请求时间戳非法")
        # v1.11.5：json.loads 默认接受 NaN/Infinity，`abs(now - nan) > tol` 为 False
        # 会让过期判据被绕过 —— 显式拒绝非有限值
        if not math.isfinite(float(ts)):
            raise HTTPException(status_code=400, detail="请求时间戳非法")
        # 毫秒时间戳：也接受秒级（兼容未来客户端误传）？不——协议固定毫秒，严格校验
        ts_seconds = float(ts) / 1000.0
        if abs(now - ts_seconds) > float(REQUEST_TS_TOLERANCE_SECONDS):
            raise HTTPException(status_code=400, detail="请求已过期，请重试")
        try:
            raw_nonce = base64.b64decode(str(req_nonce), validate=True)
        except Exception:
            raise HTTPException(status_code=400, detail="请求随机数非法")
        if len(raw_nonce) != 16:
            raise HTTPException(status_code=400, detail="请求随机数非法")
        nonce_key = (session_id, "nonce:" + str(req_nonce))
        if nonce_key in _seen_envelopes:
            raise HTTPException(status_code=400, detail="请求重复或已过期")
        _seen_envelopes[nonce_key] = now + window
    elif not _warned_legacy:
        _warned_legacy = True
        logger.warning(
            "收到未携带 _ts/_nonce 的旧客户端请求：仅按完整信封去重，过渡期后强制"
        )

    _seen_envelopes[env_key] = now + window


async def decrypt_request_body(request: Request) -> dict:
    """
    从加密请求体中解密出原始 JSON 字典。

    请求头须携带 X-Session-ID，Body 格式为：
    {"nonce": "<Base64>", "ciphertext": "<Base64>"}

    v1.11.4：请求体为空时仅从 URL query 读取信封（Web 端浏览器 GET 无法携带 body）；
    既没有 body 也没有 query 信封的受保护请求一律 400，不再返回空字典。

    :param request: FastAPI Request 对象
    :returns: 解密后的原始请求字典
    :raises HTTPException 401: 缺少 Session ID 或会话已失效
    :raises HTTPException 400: 缺少信封 / 解密失败 / 请求已过期或重复
    """
    session_id = request.headers.get("X-Session-ID")
    if not session_id:
        raise HTTPException(status_code=401, detail="缺少 X-Session-ID 请求头")
    session_key = get_session_key(session_id)
    if not session_key:
        raise HTTPException(status_code=401, detail="会话不存在或已过期，请重新交换密钥")

    envelope = None
    raw = await request.body()
    if raw:
        try:
            envelope = json.loads(raw)
        except Exception:
            raise HTTPException(status_code=400, detail="请求解密失败")
    else:
        nonce = request.query_params.get("nonce")
        ciphertext = request.query_params.get("ciphertext")
        if nonce and ciphertext:
            envelope = {"nonce": nonce, "ciphertext": ciphertext}

    if not envelope or not isinstance(envelope, dict):
        raise HTTPException(status_code=400, detail="缺少加密请求体")
    if "nonce" not in envelope or "ciphertext" not in envelope:
        raise HTTPException(status_code=400, detail="请求解密失败")

    try:
        plaintext = decrypt(session_key, envelope["nonce"], envelope["ciphertext"])
        payload = json.loads(plaintext)
    except Exception:
        raise HTTPException(status_code=400, detail="请求解密失败")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求解密失败")

    _validate_and_record(session_id, envelope, payload, time.time())
    return payload


def encrypt_response(session_id: str, data: dict) -> JSONResponse:
    """
    将响应数据加密后返回给客户端。

    响应格式：{"nonce": "<Base64>", "ciphertext": "<Base64>"}

    :param session_id: 当前会话 ID，用于获取会话密钥
    :param data: 待加密的原始响应字典
    :returns: 加密后的 JSONResponse
    :raises HTTPException 401: 会话已失效
    """
    session_key = get_session_key(session_id)
    if not session_key:
        raise HTTPException(status_code=401, detail="会话已失效")
    plaintext = json.dumps(data, ensure_ascii=False).encode()
    return JSONResponse(content=encrypt(session_key, plaintext))
