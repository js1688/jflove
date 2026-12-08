#!/usr/bin/env python3
"""JFLove 本地存储加密校验脚本（v1.11.2）

用途：
  离线检查桌面端 `USER_DATA_DIR/storage/` 下的 JSON 配置是否已全部加密，
  并可作为发布门禁 / 用户自助核验命令。

用法：
  python scripts/verify/check_local_encryption.py
  python scripts/verify/check_local_encryption.py --storage-dir <目录> --json
  python scripts/verify/check_local_encryption.py --self-test

判据：
  退出码 0 = 全部目标文件为加密信封，且未发现明文凭据特征
  退出码 1 = 发现明文文件 / 明文凭据特征
  退出码 2 = 环境或参数错误

加密信封格式（与 jflove-desktop/src/utils/local_crypto.py 一致）：
  {"v": 1, "nonce": "<Base64 12B>", "ciphertext": "<Base64>"}
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

#: 明文 JWT 特征（三段式，头部通常以 eyJ 开头）
JWT_PATTERN = re.compile(rb"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.")

#: 文本形态的敏感键（非 JSON 旧临时文件用）：`password=xxx` / `token: xxx`
TEXT_SENSITIVE_PATTERN = re.compile(
    r"\b(token|refresh_token|access_token|password|password_hash|totp_secret"
    r"|wrapped_dek|dek|session_key)\b\s*[:=]\s*\S",
    re.IGNORECASE,
)

#: 出现这些键且值非空，说明文件仍保存着敏感明文
SENSITIVE_KEYS = {
    "token",
    "refresh_token",
    "access_token",
    "password",
    "password_hash",
    "totp_secret",
    "wrapped_dek",
    "dek",
    "session_key",
}

#: 不参与本版本加密的目标（与设计文档 §3.3 一致）
EXCLUDED_DIR_NAMES = {"scratch"}
EXCLUDED_SUFFIXES = (".migrated",)


def default_storage_dir() -> Path:
    """按桌面端 `USER_DATA_DIR` 规则推导默认 storage 目录。"""
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / "JFLove" / "storage"
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "JFLove" / "storage"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "JFLove" / "storage"
    return Path.home() / ".local" / "share" / "JFLove" / "storage"


def is_envelope(obj: Any) -> bool:
    """判断是否为合法加密信封（结构 + nonce 长度 + 可解码）。"""
    if not isinstance(obj, dict):
        return False
    if obj.get("v") != 1:
        return False
    nonce = obj.get("nonce")
    ciphertext = obj.get("ciphertext")
    if not isinstance(nonce, str) or not isinstance(ciphertext, str):
        return False
    try:
        nonce_raw = base64.b64decode(nonce, validate=True)
        cipher_raw = base64.b64decode(ciphertext, validate=True)
    except Exception:  # noqa: BLE001
        return False
    return len(nonce_raw) == 12 and len(cipher_raw) >= 16


def find_sensitive_plaintext(obj: Any, path: str = "$") -> list[str]:
    """递归查找敏感键的明文出现位置。"""
    hits: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in SENSITIVE_KEYS and value not in (None, "", [], {}):
                hits.append(f"{path}.{key}")
            hits.extend(find_sensitive_plaintext(value, f"{path}.{key}"))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            hits.extend(find_sensitive_plaintext(item, f"{path}[{i}]"))
    return hits


def scan_file(path: Path) -> dict:
    """扫描单个 JSON 文件，返回结构化结果。"""
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        return {"path": str(path), "status": "error", "error": type(exc).__name__}

    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        # 非 JSON 文件不在本脚本目标内（例如损坏文件）；宁可报错也不静默放行
        return {"path": str(path), "status": "unreadable", "error": "非 UTF-8 JSON"}

    encrypted = is_envelope(parsed)
    sensitive_hits = [] if encrypted else find_sensitive_plaintext(parsed)
    jwt_hit = bool(JWT_PATTERN.search(raw_bytes)) if not encrypted else False

    if encrypted and not sensitive_hits and not jwt_hit:
        status = "encrypted"
    else:
        status = "plaintext"

    return {
        "path": str(path),
        "status": status,
        "bytes": len(raw_bytes),
        "encrypted": encrypted,
        "jwt_plaintext": jwt_hit,
        "sensitive_keys": sensitive_hits,
    }


#: 旧版本写过的固定名临时/备份后缀（含完整明文 JSON，必须一并检查）
LEGACY_TEMP_SUFFIXES = (".tmp", ".bak", ".old", ".json.tmp", ".json.bak")


def collect_targets(root: Path) -> tuple[list[Path], list[str]]:
    """
    收集需要检查的文件。

    **v1.11.2 审查 M-11 修复**：早期只收 `*.json`，于是旧版本留下的
    `<name>.json.tmp` / `.bak` 里的明文凭据被静默跳过并判 PASS
    （"静默跳过 = 假通过"）。现在：

    - `*.json` → 正常参与「信封/明文」判定；
    - `*.tmp` / `*.bak` / `*.old` → **也参与**，但只按「是否含明文凭据特征」判定；
    - `scratch/`（草稿，需求明确明文）与 `*.migrated`（空标记）仍排除，且
      **在报告里显式列出被排除项**，不静默。

    :returns: `(目标文件列表, 被排除的相对名列表)`
    """
    targets: list[Path] = []
    excluded: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in EXCLUDED_DIR_NAMES for part in rel.parts):
            continue
        if path.name.endswith(EXCLUDED_SUFFIXES):
            excluded.append(str(rel))
            continue
        if path.name.lower().endswith(".json") or path.name.endswith(LEGACY_TEMP_SUFFIXES):
            targets.append(path)
        else:
            excluded.append(str(rel))
    return targets, excluded


def scan_file_by_signature(path: Path) -> dict:
    """
    对非 JSON 目标（旧临时文件）只做**明文凭据特征**扫描。

    这些文件本就是旧版本的可丢弃临时产物；只要含明文 JWT / 敏感键就判失败，
    不含则视为无害残留（不要求它是信封）。
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return {"path": str(path), "status": "error", "error": type(exc).__name__}

    jwt_hit = bool(JWT_PATTERN.search(raw))
    # N-7：非 JWT 形态的明文凭据（password / refresh_token / dek …）同样算明文，
    # 不能只打印 [FAIL] 而退出码仍为 0（"打印了但放行"）
    sensitive_hits: list[str] = []
    try:
        parsed = json.loads(raw.decode("utf-8"))
        sensitive_hits = find_sensitive_plaintext(parsed)
    except (UnicodeDecodeError, json.JSONDecodeError):
        # G-6 修复：旧临时文件不一定是合法 JSON（可能是 k=v 行 / 截断的半个 JSON）。
        # 此时退化为**文本正则**扫描敏感键名，否则 `password=...` 会被打印 FAIL
        # 却不计入 plaintext、退出码仍 0（"打印了但放行"）。
        text_hits = TEXT_SENSITIVE_PATTERN.findall(raw.decode("utf-8", "replace"))
        sensitive_hits = [f"text:{h}" for h in sorted(set(text_hits))]

    # F-5：无法解析的旧临时文件无法证明"没凭据"，按可疑处理（不能静默放行）
    unparseable = False
    try:
        json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        unparseable = not jwt_hit

    is_plain = jwt_hit or bool(sensitive_hits) or unparseable
    return {
        "path": str(path),
        "status": "plaintext" if is_plain else "residual",
        "bytes": len(raw),
        "encrypted": False,
        "jwt_plaintext": jwt_hit,
        "sensitive_keys": sensitive_hits or (["<无法解析的旧临时文件>"] if unparseable else []),
        "legacy_temp": True,
    }


def load_dek(path: str | None) -> bytes | None:
    """
    读取一把 DEK 用于「能否解密」校验（N-9：与桌面端判据对齐）。

    支持两种来源：
      - `--dek-file`：Base64 文本文件（与桌面 `.local-dek` 同格式）；
      - 不传则由调用方后续通过环境变量 `JFLOVE_LOCAL_DEK` 提供。

    :param path: DEK 文件路径
    :returns: 32 字节 DEK，或 None（未提供 ⇒ 跳过解密校验，报告里显式标注）
    """
    raw_b64 = None
    if path:
        try:
            raw_b64 = Path(path).read_text(encoding="ascii").strip()
        except OSError:
            return None
    else:
        raw_b64 = os.environ.get("JFLOVE_LOCAL_DEK", "").strip() or None
    if not raw_b64:
        return None
    try:
        dek = base64.b64decode(raw_b64, validate=True)
    except Exception:  # noqa: BLE001
        return None
    return dek if len(dek) == 32 else None


def try_decrypt(path: Path, dek: bytes) -> bool:
    """
    尝试用给定 DEK 解开文件（引入 cryptography 时才可用）。

    :param path: 信封文件
    :param dek: 32 字节 DEK
    :returns: True 表示可解密
    """
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        return False
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if not is_envelope(parsed):
            return False
        nonce = base64.b64decode(parsed["nonce"], validate=True)
        ct = base64.b64decode(parsed["ciphertext"], validate=True)
        AESGCM(dek).decrypt(nonce, ct, None)
        return True
    except Exception:  # noqa: BLE001
        return False


def run_scan(root: Path, dek: bytes | None = None) -> tuple[int, dict]:
    """执行扫描并返回 (退出码, 报告)。"""
    if not root.exists():
        return 2, {
            "ok": False,
            "error": f"存储目录不存在：{root}",
            "storage_dir": str(root),
        }

    targets, excluded = collect_targets(root)
    files = [
        scan_file(p) if p.name.lower().endswith(".json") else scan_file_by_signature(p)
        for p in targets
    ]
    # N-9：提供 DEK 时额外做「能否解密」校验，与桌面端口径一致
    undecryptable: list[str] = []
    if dek is not None:
        for f in files:
            if f["status"] != "encrypted":
                continue
            if not try_decrypt(Path(f["path"]), dek):
                f["status"] = "undecryptable"
                undecryptable.append(f["path"])

    # F-5：`residual` 若已命中敏感键/明文 JWT，必须升级为 plaintext，
    # 否则会出现「打印 [FAIL] 但退出码 0」的假通过
    for f in files:
        if f["status"] == "residual" and (f.get("jwt_plaintext") or f.get("sensitive_keys")):
            f["status"] = "plaintext"

    plaintext = [f for f in files if f["status"] == "plaintext"]
    undecryptable_files = [f for f in files if f["status"] == "undecryptable"]
    errors = [f for f in files if f["status"] in {"error", "unreadable"}]
    report = {
        "ok": not plaintext and not errors and not undecryptable_files,
        "decrypt_checked": dek is not None,
        "undecryptable": undecryptable,
        "storage_dir": str(root),
        "total": len(files),
        "encrypted": sum(1 for f in files if f["status"] == "encrypted"),
        "plaintext": len(plaintext),
        "errors": len(errors),
        "files": files,
        "excluded": {
            "dirs": sorted(EXCLUDED_DIR_NAMES),
            "suffixes": list(EXCLUDED_SUFFIXES),
            "files": excluded,
        },
    }
    return (0 if report["ok"] else 1), report


def self_test() -> int:
    """反向验证：明文必须失败，密文必须通过。"""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        print("[FAIL] 自检需要 cryptography（请用 jflove-desktop/venv-linux/bin/python 运行）")
        return 2

    with tempfile.TemporaryDirectory(prefix="jf-local-enc-") as tmp:
        root = Path(tmp)
        # ① 明文样本：必须被判定为 plaintext
        (root / "session.json").write_text(
            json.dumps({"token": "eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiIxIn0.sig", "username": "t"}),
            encoding="utf-8",
        )
        code1, report1 = run_scan(root)
        if code1 != 1 or report1["plaintext"] != 1:
            print(f"[FAIL] 明文样本未被拦住：exit={code1} report={report1}")
            return 1

        # ② 密文样本：必须通过
        dek = os.urandom(32)
        nonce = os.urandom(12)
        ciphertext = AESGCM(dek).encrypt(
            nonce, json.dumps({"token": "secret", "username": "t"}).encode(), None
        )
        (root / "session.json").write_text(
            json.dumps({
                "v": 1,
                "nonce": base64.b64encode(nonce).decode(),
                "ciphertext": base64.b64encode(ciphertext).decode(),
            }),
            encoding="utf-8",
        )
        code2, report2 = run_scan(root)
        if code2 != 0 or report2["plaintext"] != 0:
            print(f"[FAIL] 密文样本被误判：exit={code2} report={report2}")
            return 1

    print("[PASS] 自检通过：明文被拦住（exit=1），密文放行（exit=0）")
    return 0


def print_human(report: dict) -> None:
    """人类可读输出。"""
    print("JFLove 本地存储加密检查")
    print(f"  目录：{report.get('storage_dir')}")
    if "error" in report:
        print(f"  [ERROR] {report['error']}")
        return
    print(
        f"  文件：{report['total']} 个（加密 {report['encrypted']} / 明文 {report['plaintext']} / 异常 {report['errors']}）"
    )
    for item in report["files"]:
        if item["status"] != "encrypted":
            detail = ""
            if item.get("jwt_plaintext"):
                detail += " 含明文 JWT;"
            if item.get("sensitive_keys"):
                detail += " 敏感键=" + ", ".join(item["sensitive_keys"])
            if item.get("error"):
                detail += f" 错误={item['error']}"
            print(f"  [FAIL] {item['path']}{detail}")
    print(f"  排除：目录 {report['excluded']['dirs']} / 后缀 {report['excluded']['suffixes']}")
    excluded_files = report["excluded"].get("files") or []
    if excluded_files:
        # 技能纪律第 7 条：静默跳过 = 假通过 ⇒ 被跳过的必须列出来
        print(f"  跳过的非目标文件（{len(excluded_files)} 个）：{', '.join(excluded_files[:10])}")
    if report.get("decrypt_checked"):
        print("  解密校验：已启用（与桌面端一致：信封存在但解不开同样判失败）")
    else:
        print("  解密校验：未启用（未提供 DEK；传入 --dek-file 可做真解密校验）")
    if report.get("undecryptable"):
        print(f"  [FAIL] 信封形态但无法解密：{report['undecryptable']}")
    if report["ok"]:
        verdict = "PASS（全部为密文且可解密）" if report.get("decrypt_checked") else \
            "PASS（全部为密文；未提供 DEK，未做解密校验）"
    else:
        verdict = "FAIL（存在明文/异常/不可解）"
    print(f"  结论：{verdict}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="JFLove 本地存储加密校验")
    parser.add_argument("--storage-dir", type=Path, default=None, help="storage 目录（默认按平台推导）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--self-test", action="store_true", help="反向验证脚本自身")
    parser.add_argument(
        "--dek-file", default=None,
        help="DEK 的 Base64 文件（如 storage/.local-dek），用于真解密校验",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    root = args.storage_dir or default_storage_dir()
    code, report = run_scan(root, load_dek(args.dek_file))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_human(report)
    return code


if __name__ == "__main__":
    sys.exit(main())
