#!/usr/bin/env python3
"""全端客户端攻击面 — 服务端级复验脚本（修复前 / 修复后通用）。

用法（用桌面端 venv，含 cryptography / requests）:
    jflove-desktop/venv-linux/bin/python reverify_server.py --server http://127.0.0.1:8989 \
        --user vmtest --password 'Vm@Test1234' --disk-id 2 [--expect vulnerable|fixed]

输出: 每项检查一行 `CHECK name RESULT pass|fail detail`，退出码:
  0 = 所有检查与 --expect 一致（vulnerable: 攻击成功；fixed: 攻击被挡）
  1 = 有检查与 --expect 不一致
"""
import argparse, base64, json, sys, uuid
import requests
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

SALT = b"jflove-v1"

def kp():
    priv = X25519PrivateKey.generate()
    pub = base64.b64encode(priv.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    return priv, pub

def derive(priv, peer_b64):
    peer = X25519PublicKey.from_public_bytes(base64.b64decode(peer_b64))
    shared = priv.exchange(peer)
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=SALT, info=b"").derive(shared)

def encrypt(key, obj):
    nonce = __import__("os").urandom(12)
    ct = ChaCha20Poly1305(key).encrypt(nonce, json.dumps(obj, ensure_ascii=False).encode(), None)
    return {"nonce": base64.b64encode(nonce).decode(), "ciphertext": base64.b64encode(ct).decode()}

def decrypt(key, env):
    return json.loads(ChaCha20Poly1305(key).decrypt(
        base64.b64decode(env["nonce"]), base64.b64decode(env["ciphertext"]), None))

def new_session(base):
    priv, pub = kp()
    r = requests.post(base + "/api/v1/auth/key-exchange", json={"client_public_key": pub}, timeout=10)
    d = r.json()
    return d["session_id"], derive(priv, d["server_public_key"])

def enc_req(base, sid, key, method, path, body):
    payload = encrypt(key, body)
    if method == "GET":
        r = requests.get(base + path, json=payload, headers={"X-Session-ID": sid}, timeout=30)
    else:
        r = requests.request(method, base + path, json=payload, headers={"X-Session-ID": sid}, timeout=30)
    try:
        return r, decrypt(key, r.json())
    except Exception:
        return r, None

def check(expect, name, vulnerable_result, detail, invariant=False):
    """invariant=True: 修复前后都应为 True（白名单/篡改拒绝这类既有行为）。
    其余检查: vulnerable 期望 True，fixed 期望 False。"""
    if invariant:
        ok = bool(vulnerable_result)
    else:
        ok = (vulnerable_result == (expect == "vulnerable"))
    print(f"CHECK {name} {'PASS' if ok else 'FAIL'} {detail}")
    return ok

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://127.0.0.1:8989")
    ap.add_argument("--user", default="vmtest")
    ap.add_argument("--password", default="Vm@Test1234")
    ap.add_argument("--disk-id", type=int, default=2)
    ap.add_argument("--expect", choices=["vulnerable", "fixed"], default="vulnerable")
    a = ap.parse_args()
    base = a.server.rstrip("/")
    all_ok = True

    # fixture: 正常登录（加密）
    sid, key = new_session(base)
    r, d = enc_req(base, sid, key, "POST", "/api/v1/auth/login", {"username": a.user, "password": a.password})
    if not d or d.get("status") != "ok" or not d.get("token"):
        print(f"FATAL login failed: {r.status_code} {r.text[:200]}"); return 2
    token = d["token"]

    # A1 白名单三路径明文
    h = requests.get(base + "/health", timeout=5); e = requests.get(base + "/api/v1/auth/admin-exists", timeout=5)
    all_ok &= check(a.expect, "whitelist_plain", h.status_code == 200 and e.status_code == 200,
                    f"health={h.status_code} {h.text[:30]} admin_exists={e.status_code}", invariant=True)

    # A2 业务接口信封 + 篡改拒绝
    r, d2 = enc_req(base, sid, key, "GET", "/api/v1/files/disks", {"token": token})
    tampered = encrypt(key, {"token": token}); ct = bytearray(base64.b64decode(tampered["ciphertext"])); ct[0] ^= 1
    tampered["ciphertext"] = base64.b64encode(bytes(ct)).decode()
    rt = requests.get(base + "/api/v1/files/disks", json=tampered, headers={"X-Session-ID": sid}, timeout=10)
    all_ok &= check(a.expect, "envelope_and_tamper", r.status_code == 200 and bool(d2) and rt.status_code == 400,
                    f"disks={r.status_code} {bool(d2)} tamper={rt.status_code}", invariant=True)

    # A3 重放同一密文（mkdir 同名目录：现状 200；修复后应 400 重复/过期）
    name = "/reverify-replay-" + uuid.uuid4().hex[:8]
    body = {"token": token, "disk_id": a.disk_id, "path": name}
    r1, d1 = enc_req(base, sid, key, "POST", "/api/v1/files/mkdir", body)
    r2, d2 = enc_req(base, sid, key, "POST", "/api/v1/files/mkdir", body)
    replay_vuln = (r1.status_code == 200 and r2.status_code == 200)
    all_ok &= check(a.expect, "replay", replay_vuln, f"first={r1.status_code} replay={r2.status_code}")

    # A4 空 body logout（拿新会话打，避免影响主会话）
    sid2, key2 = new_session(base)
    rl = requests.post(base + "/api/v1/auth/logout", headers={"X-Session-ID": sid2}, timeout=10)
    rl2 = requests.get(base + "/api/v1/files/disks", json={}, headers={"X-Session-ID": sid2}, timeout=10)
    logout_vuln = (rl.status_code == 200 and rl2.status_code == 401)
    all_ok &= check(a.expect, "empty_body_logout_dos", logout_vuln, f"logout={rl.status_code} old_sid_after={rl2.status_code}")

    # A5 未认证 refresh 顶掉旧会话
    sid3, key3 = new_session(base)
    priv3, pub3 = kp()
    rr = requests.post(base + "/api/v1/auth/key-exchange", json={"client_public_key": pub3, "refresh": True},
                       headers={"X-Session-ID": sid3}, timeout=10)
    r_old = requests.get(base + "/api/v1/files/disks", json={}, headers={"X-Session-ID": sid3}, timeout=10)
    refresh_vuln = (rr.status_code == 200 and r_old.status_code == 401)
    all_ok &= check(a.expect, "unauth_refresh_dos", refresh_vuln, f"refresh={rr.status_code} old_sid_after={r_old.status_code}")

    # A6 文档暴露
    doc = requests.get(base + "/openapi.json", timeout=5)
    docs = requests.get(base + "/docs", timeout=5)
    all_ok &= check(a.expect, "docs_exposed", doc.status_code == 200 and docs.status_code == 200,
                    f"openapi={doc.status_code} docs={docs.status_code}")

    # A7 下载响应头 X-Stream-Total（用现有文件）
    files = d2.get("disks") if d2 else None
    found = None
    rlist, dl = enc_req(base, sid, key, "GET", "/api/v1/files/list", {"token": token, "disk_id": a.disk_id, "path": ""})
    if dl and dl.get("files"):
        files = dl["files"]
        files.sort(key=lambda f: 0 if not f.get("is_dir") else 1)
        if files and not files[0].get("is_dir"):
            found = files[0]["name"]
    if found:
        r, _ = enc_req(base, sid, key, "GET", "/api/v1/files/download", {"token": token, "disk_id": a.disk_id, "path": found, "range_start": 0})
        hdr = r.headers.get("X-Stream-Total")
        all_ok &= check(a.expect, "stream_total_header", hdr is not None, f"file={found} X-Stream-Total={hdr!r} status={r.status_code}")

    return 0 if all_ok else 1

if __name__ == "__main__":
    sys.exit(main())
