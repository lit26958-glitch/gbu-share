#!/bin/sh
# CampusShare 容器入口脚本
#
# 职责：
#   1. 等待 PostgreSQL 可用
#   2. 运行 Alembic 迁移 (flask db upgrade)
#   3. 启动 gunicorn（由 CMD 传入，exec 执行）
#
# 使用 /bin/sh 兼容语法，不依赖 bash。
set -eu

# ---- 颜色输出（可选，非交互终端自动降级）----
log() {
    printf '[entrypoint] %s\n' "$*" >&2
}

warn() {
    printf '[entrypoint][WARN] %s\n' "$*" >&2
}

die() {
    printf '[entrypoint][FATAL] %s\n' "$*" >&2
    exit 1
}

# ---- 解析 DATABASE_URL 提取 host/port ----
# 支持 postgresql://user:pass@host:port/db 形式
parse_pg_host() {
    url="${DATABASE_URL:-}"
    # 去掉 scheme
    rest="${url#*://}"
    # 去掉 userinfo@ 之前的部分
    rest="${rest#*@}"
    # 去掉路径
    rest="${rest%%/*}"
    rest="${rest%%\?*}"
    # 剩下 host:port
    pg_host="${rest%%:*}"
    pg_port="${rest##*:}"
    [ "$pg_port" = "$rest" ] && pg_port=5432
    [ -z "$pg_host" ] && pg_host=postgres
    [ -z "$pg_port" ] && pg_port=5432
}

# ---- 等待 PostgreSQL ----
wait_for_postgres() {
    parse_pg_host
    log "等待 PostgreSQL ${pg_host}:${pg_port} 可用 ..."

    max_wait=${PG_WAIT_TIMEOUT:-60}
    waited=0
    while [ "$waited" -lt "$max_wait" ]; do
        # 用 Python 尝试连接（容器内已装 psycopg）
        if python -c "
import sys
try:
    import psycopg
    conn = psycopg.connect('${DATABASE_URL}', connect_timeout=3)
    conn.close()
except Exception as e:
    print(str(e), file=sys.stderr)
    sys.exit(1)
" 2>/dev/null; then
            log "PostgreSQL 已就绪（等待 ${waited}s）。"
            return 0
        fi
        waited=$((waited + 2))
        sleep 2
    done

    die "PostgreSQL 在 ${max_wait}s 内不可用，退出。"
}

# ---- 运行 Alembic 迁移 ----
run_migrations() {
    # 如果 migrations 目录不存在，说明尚未启用 SQLAlchemy 迁移，
    # 跳过以兼容迁移期（Phase 2 之前）。
    if [ ! -d "/app/migrations" ]; then
        warn "未找到 migrations 目录，跳过 flask db upgrade。"
        return 0
    fi

    log "运行数据库迁移 (flask db upgrade) ..."
    if ! flask db upgrade; then
        die "数据库迁移失败，拒绝启动应用。"
    fi
    log "数据库迁移完成。"
}

# ---- 主流程 ----
main() {
    log "CampusShare 容器启动，APP_ENV=${APP_ENV:-unknown}"

    # 生产环境必须等待数据库
    wait_for_postgres

    # 执行迁移
    run_migrations

    # 创建上传根目录（若不存在）
    : "${UPLOAD_ROOT:=/app/uploads}"
    mkdir -p "$UPLOAD_ROOT"
    log "上传目录：$UPLOAD_ROOT"

    # 执行 CMD（gunicorn）
    if [ "$#" -gt 0 ]; then
        log "启动应用：$*"
        exec "$@"
    else
        die "未提供启动命令（CMD 为空）。"
    fi
}

main "$@"
