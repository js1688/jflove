#!/usr/bin/env bash
# ============================================================================
# 每端验证环境一键拉起（v1.10.26+）
#
# 目的：**每个端都有确定的验证环境**，且验证对象是 **CI 产物**，不是本机源码。
#   服务端 / Web 端 → Docker（CI 推送到 GHCR 的镜像，即生产部署形态）
#   桌面 Linux     → 本机 Fedora + CI rpm 产物
#   桌面 Windows   → KVM Win10 + CI setup.exe
#   移动 Android   → AVD + CI app-release.apk
#
# 用法：
#   bash scripts/verify/ci_ends.sh up        # 拉起能自动化的（server/web）
#   bash scripts/verify/ci_ends.sh status    # 各端环境 + 产物就绪情况
#   bash scripts/verify/ci_ends.sh down      # 清理容器
#
# 设计约束：
#   - **不用本机源码跑服务**（那是开发自测，不是产物验证）
#   - Web 必须与 server 在**同一 docker network**：nginx 把 `/api/` 反代到
#     主机名 `jflove-server:8989`，分开起会连不上（这是生产部署形态）
#   - 端口可覆盖：JF_CI_SERVER_PORT / JF_CI_WEB_PORT
# ============================================================================
set -uo pipefail

VERSION="${VERSION:-$(python3 -c "import json;print(json.load(open('version.json'))['version'])" 2>/dev/null || echo '1.10.26')}"
NET="${JF_CI_NET:-jf-ci-net}"
SERVER_CT="${JF_CI_SERVER_CT:-jflove-server}"     # 名字必须与 nginx 反代主机名一致
WEB_CT="${JF_CI_WEB_CT:-jf-ci-web}"
SERVER_PORT="${JF_CI_SERVER_PORT:-18989}"
WEB_PORT="${JF_CI_WEB_PORT:-18081}"
DATA_DIR="${JF_CI_DATA:-/tmp/jf-ci-${VERSION}}"
SERVER_IMG="ghcr.io/js1688/jflove-server:${VERSION}"
WEB_IMG="ghcr.io/js1688/jflove-web:${VERSION}"

pass() { printf '[ci-ends] ✅ %s\n' "$*"; }
fail() { printf '[ci-ends] ❌ %s\n' "$*" >&2; }
info() { printf '[ci-ends] %s\n' "$*"; }

ensure_docker() {
    command -v docker >/dev/null 2>&1 || { fail "没有 docker"; return 1; }
    docker info >/dev/null 2>&1 || { fail "docker 守护不可用"; return 1; }
    return 0
}

up() {
    ensure_docker || return 1
    mkdir -p "$DATA_DIR"
    docker network create "$NET" >/dev/null 2>&1 || true

    info "拉取 CI 镜像 v${VERSION}（服务端 + Web）"
    docker pull "$SERVER_IMG" 2>&1 | tail -2
    docker pull "$WEB_IMG" 2>&1 | tail -2

    docker rm -f "$SERVER_CT" "$WEB_CT" >/dev/null 2>&1 || true

    info "启动 CI 服务端容器（生产镜像，非本机源码）"
    # 注意：镜像内的库固定在 /app/db/jflove-prod.db，不去覆盖它
    docker run -d --name "$SERVER_CT" --network "$NET" --network-alias jflove-server \
        -p "${SERVER_PORT}:8989" "$SERVER_IMG" >/dev/null || { fail "服务端容器启动失败"; return 1; }

    info "等待服务端 healthy …"
    for _ in $(seq 1 40); do
        st=$(docker inspect -f '{{.State.Health.Status}}' "$SERVER_CT" 2>/dev/null || echo none)
        [ "$st" = "healthy" ] && break
        sleep 2
    done
    [ "$st" = "healthy" ] && pass "服务端 healthy" || fail "服务端未 healthy（$st）"

    info "启动 CI Web 容器（nginx，与 server 同网络）"
    docker run -d --name "$WEB_CT" --network "$NET" -p "${WEB_PORT}:80" "$WEB_IMG" >/dev/null \
        || { fail "Web 容器启动失败"; return 1; }

    sleep 5
    info "探活：Web 首页 / 反代 /health"
    code=$(curl -sS -m 10 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${WEB_PORT}/" || echo 000)
    health=$(curl -sS -m 10 "http://127.0.0.1:${WEB_PORT}/health" 2>/dev/null || echo '')
    [ "$code" = "200" ] && pass "Web 首页 200" || fail "Web 首页 $code"
    echo "$health" | grep -q '"status":"ok"' && pass "Web→Server 反代 /health ok" || fail "反代 /health: $health"

    echo
    pass "环境就绪："
    echo "  服务端（直连）  http://127.0.0.1:${SERVER_PORT}"
    echo "  Web 端（含反代）http://127.0.0.1:${WEB_PORT}"
    echo "  容器：$SERVER_CT / $WEB_CT   网络：$NET"
}

status() {
    echo "── 每端验证环境 ──"
    printf '%-14s %-10s %s\n' "端" "环境" "产物/状态"

    # 服务端
    if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$SERVER_CT"; then
        h=$(curl -sS -m 5 "http://127.0.0.1:${SERVER_PORT}/health" 2>/dev/null || echo '')
        if echo "$h" | grep -q '"status":"ok"'; then
            printf '%-14s %-10s %s\n' "服务端" "docker" "healthy（CI 镜像 ${VERSION}）"
        else
            printf '%-14s %-10s %s\n' "服务端" "docker" "容器在但 /health 异常"
        fi
    else
        printf '%-14s %-10s %s\n' "服务端" "docker" "未启动（bash $0 up）"
    fi

    # Web
    if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "$WEB_CT"; then
        c=$(curl -sS -m 5 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${WEB_PORT}/" 2>/dev/null || echo 000)
        printf '%-14s %-10s %s\n' "Web 端" "docker" "HTTP ${c}（CI 镜像 ${VERSION}）"
    else
        printf '%-14s %-10s %s\n' "Web 端" "docker" "未启动（bash $0 up）"
    fi

    # 桌面 Linux
    if rpm -q jflove-desktop >/dev/null 2>&1; then
        printf '%-14s %-10s %s\n' "桌面(Linux)" "本机 rpm" "$(rpm -q jflove-desktop)"
    else
        printf '%-14s %-10s %s\n' "桌面(Linux)" "本机 rpm" "未安装；可用 rpm2cpio 用户态解包运行 CI 产物"
    fi

    # 桌面 Windows / Android
    bash "$(dirname "$0")/probe.sh" 2>/dev/null > /tmp/jf-ci-probe.json
    python3 - "$(dirname "$0")" <<'PYEOF'
import json, sys
try:
    d = json.load(open('/tmp/jf-ci-probe.json'))
except Exception:
    print("  (probe 读取失败)")
    raise SystemExit
print("%-14s %-10s windows_vm_ready=%s" % ("桌面(Win)", "KVM VM", d.get("windows_vm_ready")))
print("%-14s %-10s android=%s avd=%s" % ("移动(Android)", "AVD", d.get("android"), d.get("android_avd")))
PYEOF
}

down() {
    docker rm -f "$SERVER_CT" "$WEB_CT" >/dev/null 2>&1 || true
    docker network rm "$NET" >/dev/null 2>&1 || true
    pass "已清理容器与网络"
}

case "${1:-status}" in
    up) up ;;
    status) status ;;
    down) down ;;
    *) fail "用法：$0 [up|status|down]"; exit 2 ;;
esac
