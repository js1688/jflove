"""
pytest 共享 fixture。

关键职责：
  1. 把 DB_PATH 和 UPLOAD_TEMP_DIR 重定向到临时目录，避免污染开发库
  2. 提供 admin / alice / bob 三个已登录会话给所有测试用例
  3. 提供「执行加密请求 → 解密响应」的辅助函数
"""

from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# 把 jflove-server 根目录加入 sys.path（pytest 默认从 tests/ 跑时不自动加）
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# ── 提前重定向 DB_PATH / UPLOAD_TEMP_DIR ────────────────
# 必须在任何 src.models / src.services 模块被 import 之前完成，
# 因为它们 from-import 这两个常量后会绑定到模块命名空间副本。
import src.config.settings as _settings  # noqa: E402

_TEST_TMP = Path(tempfile.mkdtemp(prefix="jflove_test_"))
_settings.DB_PATH = str(_TEST_TMP / "test.db")
_settings.UPLOAD_TEMP_DIR = str(_TEST_TMP / "upload_tmp")
Path(_settings.UPLOAD_TEMP_DIR).mkdir(parents=True, exist_ok=True)
# v1.11.4：测试环境固定引导口令，避免在仓库 jflove-db/ 下生成 init-admin-token.txt
_settings.INIT_ADMIN_TOKEN = "test-init-admin-token"

# 此后再 import 业务模块（它们都会拿到上面修改过的常量）
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from src.main import app  # noqa: E402
from src.utils.crypto import (  # noqa: E402
    encrypt as srv_encrypt,
    decrypt as srv_decrypt,
    generate_x25519_keypair,
    derive_session_key,
)


@dataclass
class Session:
    """单个客户端会话状态（密钥交换 + 登录后的所有上下文）"""
    session_id: str
    session_key: bytes
    username: str | None = None
    token: str | None = None
    role: str | None = None
    user_id: int | None = None
    #: v1.11.0：refresh token（用于续约相关用例）
    refresh_token: str | None = None
    #: v1.11.0：该用户的 TOTP 密钥（登录辅助函数自动记录）
    totp_secret: str | None = None
    #: v1.11.0：TOTP 首次配置时下发的恢复码
    recovery_codes: list | None = None


# ── 业务级辅助函数 ────────────────────────────

def do_key_exchange(client: TestClient) -> Session:
    """完成一次密钥交换，返回新会话"""
    priv, pub = generate_x25519_keypair()
    resp = client.post(
        "/api/v1/auth/key-exchange",
        json={"client_public_key": pub, "refresh": False},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    sk = derive_session_key(priv, body["server_public_key"])
    return Session(session_id=body["session_id"], session_key=sk)


def encrypted_request(
    client: TestClient,
    session: Session,
    method: str,
    path: str,
    body: dict | None = None,
    extra_headers: dict | None = None,
):
    """发起加密请求（自动注入 token + 加密 body）"""
    payload = dict(body or {})
    if session.token and "token" not in payload:
        payload["token"] = session.token
    # v1.11.4：新协议请求必须带 _ts（毫秒）与 _nonce（16B Base64），服务端据此防重放
    if "_ts" not in payload:
        import time as _time

        payload["_ts"] = int(_time.time() * 1000)
    if "_nonce" not in payload:
        import base64 as _b64
        import os as _os

        payload["_nonce"] = _b64.b64encode(_os.urandom(16)).decode()
    envelope = srv_encrypt(
        session.session_key, json.dumps(payload, ensure_ascii=False).encode()
    )
    headers = {"X-Session-ID": session.session_id}
    if extra_headers:
        headers.update(extra_headers)
    return client.request(method, path, json=envelope, headers=headers)


def decrypt_response(session: Session, resp) -> dict | list:
    """对响应做"如果是加密信封就解密"处理"""
    try:
        body = resp.json()
    except Exception:
        return {}
    if isinstance(body, dict) and "nonce" in body and "ciphertext" in body:
        plaintext = srv_decrypt(
            session.session_key, body["nonce"], body["ciphertext"]
        )
        return json.loads(plaintext)
    return body


def login(client: TestClient, session: Session, username: str, password: str) -> None:
    """
    加密登录 + 把 token 写回 session。

    v1.11.0 起登录是**两步状态机**：管理员恒强制 TOTP，普通用户可能被管理员强制。
    本辅助函数会自动走完 TOTP 流程，让既有用例无需逐个改造：
      1. `status=ok`            → 直接拿 token
      2. `status=totp_required` → 用测试密钥生成验证码后提交
      3. `status=totp_setup_required` → 自动完成配置（并记录恢复码）

    TOTP 密钥会被记录到 `session.totp_secret`，供需要主动验证的用例复用。
    """
    from src.utils import totp as _totp

    resp = encrypted_request(
        client, session, "POST", "/api/v1/auth/login",
        {"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    data = decrypt_response(session, resp)

    status = data.get("status", "ok")

    if status == "totp_required":
        # 需要已有密钥 —— 测试环境里由首次 setup 阶段记录
        secret = getattr(session, "totp_secret", None)
        assert secret, f"用户 {username} 要求 TOTP，但测试未记录密钥"
        code = _totp.generate_code(secret)
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/totp/verify",
            {"challenge_token": data["challenge_token"], "code": code},
        )
        assert resp.status_code == 200, resp.text
        data = decrypt_response(session, resp)

    elif status == "totp_setup_required":
        secret = data["secret_base32"]
        session.totp_secret = secret
        code = _totp.generate_code(secret)
        resp = encrypted_request(
            client, session, "POST", "/api/v1/auth/totp/setup",
            {"challenge_token": data["challenge_token"], "code": code},
        )
        assert resp.status_code == 200, resp.text
        data = decrypt_response(session, resp)
        session.recovery_codes = data.get("recovery_codes", [])

    assert data.get("status", "ok") == "ok", f"登录未完成: {data}"
    session.token = data["token"]
    session.refresh_token = data.get("refresh_token")
    session.username = data.get("username", username)
    session.role = data.get("role")
    session.user_id = data.get("user_id")


#: 「对磁盘没有任何权限」的测试用户凭据。
#: `env` fixture **不会**给它授予任何磁盘权限，因此它对任何磁盘的操作都应得到 403。
NO_PERM_USERNAME = "stream_noperm"
NO_PERM_PASSWORD = "NoPer@mPass1"


# ── 测试隔离：限流状态按用例重置 ──────────────────

@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    """
    每个测试函数开始前清空限流计数。

    原因：`key-exchange` 与 `login` 都有单 IP 限流（防爆破 / 防内存耗尽），
    而全部用例共用同一个 `TestClient`（IP 恒为 `testclient`），
    累计失败次数与交换次数会跨用例累积，导致与限流无关的用例莫名 429。

    **只在测试进程内生效**，不影响生产限流逻辑；
    限流本身的正确性由 `test_auth_v2_security.py` 专门验证。
    """
    from src.utils import rate_limiter as _rl
    _rl.reset_for_tests()
    yield
    _rl.reset_for_tests()


# ── module 级 fixture ────────────────────────────

@pytest.fixture(scope="session")
def client() -> TestClient:
    """全局 FastAPI TestClient（用 with 块触发 lifespan，从而调用 init_db）"""
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def disk_root(tmp_path_factory) -> Path:
    """虚拟磁盘的真实物理路径（一个临时目录）"""
    return tmp_path_factory.mktemp("jflove_disk_")


@pytest.fixture(scope="session")
def env(client: TestClient, disk_root: Path) -> dict[str, Any]:
    """
    建立完整测试环境：admin / alice / bob 三个登录会话，一个虚拟磁盘，两个笔记子目录。

    返回字典字段：
      admin / alice / bob: Session 对象
      alice_id / bob_id: 普通用户 ID
      disk_id: 虚拟磁盘 ID
      disk_root: 物理目录 Path
    """
    # 1. 管理员密钥交换
    admin = do_key_exchange(client)

    # 2. 系统首次启动：初始化 admin
    resp = client.get("/api/v1/auth/admin-exists")
    if not resp.json().get("exists", False):
        # v1.11.4：初始化管理员需要一次性引导口令（测试环境直接取服务端生成的）
        from src.services import auth_service as _auth_service

        resp = encrypted_request(
            client, admin, "POST", "/api/v1/auth/init-admin",
            {
                "username": "test_admin",
                "password": "Str0ngAdmin@1",
                "bootstrap_token": _auth_service.get_init_admin_token(),
            },
        )
        assert resp.status_code == 200, resp.text

    # 3. admin 登录拿 token
    login(client, admin, "test_admin", "Str0ngAdmin@1")

    # 4. 创建虚拟磁盘
    resp = encrypted_request(
        client, admin, "POST", "/api/v1/virtual-disks",
        {"name": "test_vdisk", "real_path": str(disk_root)},
    )
    assert resp.status_code == 200, resp.text
    disk_id = decrypt_response(admin, resp)["id"]

    # 5. 创建普通用户 alice / bob
    resp = encrypted_request(
        client, admin, "POST", "/api/v1/users",
        {"username": "alice", "password": "Str0ngAlice@1"},
    )
    assert resp.status_code == 200, resp.text
    alice_id = decrypt_response(admin, resp)["id"]

    resp = encrypted_request(
        client, admin, "POST", "/api/v1/users",
        {"username": "bob", "password": "Str0ngBob@1"},
    )
    assert resp.status_code == 200, resp.text
    bob_id = decrypt_response(admin, resp)["id"]

    # 6. admin 配 alice / bob 对该磁盘的读+写+删权限
    for uid in (alice_id, bob_id):
        resp = encrypted_request(
            client, admin, "POST",
            f"/api/v1/permissions/users/{uid}/disks/{disk_id}",
            {"can_read": True, "can_write": True, "can_delete": True},
        )
        assert resp.status_code == 200, resp.text

    # 7. alice / bob 各自登录
    alice = do_key_exchange(client)
    login(client, alice, "alice", "Str0ngAlice@1")
    bob = do_key_exchange(client)
    login(client, bob, "bob", "Str0ngBob@1")

    # 8. 给 alice / bob 在磁盘内各建一个独立笔记子目录并配置
    (disk_root / "alice_notes").mkdir(exist_ok=True)
    (disk_root / "bob_notes").mkdir(exist_ok=True)
    resp = encrypted_request(
        client, alice, "PUT", "/api/v1/notes/disk-config",
        {"disk_id": disk_id, "path": "alice_notes"},
    )
    assert resp.status_code == 200, resp.text
    resp = encrypted_request(
        client, bob, "PUT", "/api/v1/notes/disk-config",
        {"disk_id": disk_id, "path": "bob_notes"},
    )
    assert resp.status_code == 200, resp.text

    return {
        "admin": admin,
        "alice": alice,
        "bob": bob,
        "alice_id": alice_id,
        "bob_id": bob_id,
        "disk_id": disk_id,
        "disk_root": disk_root,
    }


@pytest.fixture(scope="session")
def no_perm_session(client: TestClient, env: dict[str, Any]) -> Session:
    """
    一个"已登录、但对虚拟磁盘**没有任何权限**"的普通用户会话。

    为什么必须抽成 fixture（v1.5.1 Phase 6 修复测试资产缺陷 D1）：
    此前这个用户是在 `test_stream_v1_1_0.py::Test错误处理::test_无磁盘读权限_返回403加密响应`
    里**顺手创建**的副作用，而同文件另一个类 `Test安全宪法流式预览` 直接复用它 ⇒
    **只运行那个类时会因该用户不存在而 401 假失败**（违反 `testing/SKILL.md` 行为规范
    "测试必须可独立、可重复运行"；该问题在 `v1.5.0` tag 上同样可复现，非 v1.5.1 引入）。

    抽成 fixture 后，任何测试类都能**独立**取得该前置；创建动作保持**幂等**
    （201/200 表示新建成功，409 表示已存在，两者都可接受，与改动前的口径一致）。

    :returns: 已登录、且对 `env["disk_id"]` 无任何权限的 Session
    """
    no_perm = do_key_exchange(client)
    resp = encrypted_request(
        client, env["admin"], "POST", "/api/v1/users",
        {"username": NO_PERM_USERNAME, "password": NO_PERM_PASSWORD},
    )
    # 用户可能已存在（幂等）
    if resp.status_code not in (200, 409):
        pytest.fail(f"创建无权限测试用户失败: {resp.status_code} {resp.text}")
    login(client, no_perm, NO_PERM_USERNAME, NO_PERM_PASSWORD)
    return no_perm
