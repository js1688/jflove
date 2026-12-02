#!/bin/sh
# JFLove 服务端启动脚本
# 行为：
#   1. /data：SQLite 业务数据库持久化目录
#      - 已挂载 → 使用 /data/jflove-prod.db（首次会从镜像内空表结构拷贝过去）
#      - 未挂载 → 使用镜像内置 /app/db/jflove-prod.db（容器销毁数据丢失，演示用）
#   2. /storage：物理大容量磁盘挂载点
#      - 已挂载 → 服务端可在添加虚拟磁盘时把 real_path 填 /storage 或其子目录
#      - 未挂载 → 服务端只能选容器内目录，不推荐生产
#   3. 通过 src.config.settings 的 DB_PATH 环境变量化方式注入（main 模块 import 前生效）。

set -e

# ── 数据库挂载策略 ────────────────────────────
if [ -d "/data" ]; then
    EXTERNAL_DB="/data/jflove-prod.db"
    if [ ! -f "$EXTERNAL_DB" ]; then
        echo "[entrypoint] 首次挂载 /data，从镜像内置空表结构初始化数据库..."
        cp /app/db/jflove-prod.db "$EXTERNAL_DB"
    fi
    export JFLOVE_DB_PATH="$EXTERNAL_DB"
    echo "[entrypoint] [DB] 使用挂载数据库: $JFLOVE_DB_PATH"
else
    export JFLOVE_DB_PATH="/app/db/jflove-prod.db"
    echo "[entrypoint] [DB] 使用镜像内置数据库（容器销毁数据丢失，仅演示）: $JFLOVE_DB_PATH"
fi

# ── 密钥持久化路径（v1.11.0 认证体系 v2.0）────────────
#
# ⚠ 必须显式设置，否则密钥会落到 `/jflove-db/`（不在挂载卷内）。
# 原因：`settings.PROJECT_DIR` 在容器内 = `/`（BASE_DIR=/app → 上一级=/），
# 于是 `jwt-signing-key.pem` 与 `master-key.pem` 的默认路径是 `/jflove-db/`。
# 容器重建 = 密钥全丢：
#   - JWT 签名密钥丢失 → 所有令牌失效（本版本正要修的"重启掉线"复活）
#   - 主密钥丢失 → 库里的 TOTP secret 与 DEK 永久无法解密（2FA 全部锁死）
#
# 放在与数据库同一个持久化卷（/data）下，随库一起备份/迁移。
if [ -d "/data" ]; then
    KEY_DIR="/data"
else
    # 未挂载 /data（演示模式）：与内置库同目录，至少容器内一致
    KEY_DIR="/app/db"
fi
export JFLOVE_JWT_KEY_PATH="$KEY_DIR/jwt-signing-key.pem"
export JFLOVE_MASTER_KEY_PATH="$KEY_DIR/master-key.pem"
echo "[entrypoint] [KEY] JWT 签名密钥: $JFLOVE_JWT_KEY_PATH"
echo "[entrypoint] [KEY] 主密钥: $JFLOVE_MASTER_KEY_PATH"
if [ ! -f "$JFLOVE_MASTER_KEY_PATH" ]; then
    echo "[entrypoint] [KEY] 首次启动，将在上述路径生成密钥（请务必备份 /data）"
fi

# ── 物理大容量磁盘挂载状态 ───────────────────
if [ -d "/storage" ]; then
    echo "[entrypoint] [STORAGE] /storage 已存在，添加虚拟磁盘时可使用："
    echo "[entrypoint] [STORAGE]   - real_path = /storage（整盘）"
    # 列出 /storage 下的一级子目录（多盘子挂载场景）
    SUBS=$(find /storage -maxdepth 1 -mindepth 1 -type d 2>/dev/null | head -20)
    if [ -n "$SUBS" ]; then
        echo "[entrypoint] [STORAGE]   - 检测到子目录（可能是多盘挂载）："
        echo "$SUBS" | sed 's/^/[entrypoint] [STORAGE]       /'
    fi
    # 显示 /storage 可用空间，提醒用户磁盘容量
    DF_INFO=$(df -h /storage 2>/dev/null | tail -1 || true)
    if [ -n "$DF_INFO" ]; then
        echo "[entrypoint] [STORAGE]   - df: $DF_INFO"
    fi
else
    echo "[entrypoint] [STORAGE] /storage 未挂载，服务端添加虚拟磁盘时只能选容器内目录"
    echo "[entrypoint] [STORAGE]   推荐重新启动时加：-v /mnt/your-big-disk:/storage"
fi

cd /app
exec python /app/run_server.py
