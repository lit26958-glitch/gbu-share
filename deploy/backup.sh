#!/bin/sh
# ============================================================
# CampusShare 备份脚本
#
# 职责：
#   1. pg_dump -Fc 备份 PostgreSQL（自定义压缩格式）
#   2. tar 备份上传卷
#   3. restic 加密上传到异机存储
#   4. 按 28 小时 / 14 日 / 8 周策略保留
#   5. 检查返回码，失败输出告警
#
# 运行环境：backup 容器内，上传卷只读挂载；数据库仅通过 pg_dump 访问。
# 依赖：pg_dump（来自 postgresql-client）、tar、restic
# 兼容：/bin/sh 语法
# ============================================================
set -eu

# ---- 颜色/前缀输出 ----
log()  { printf '[backup] %s\n' "$*" >&2; }
warn() { printf '[backup][WARN] %s\n' "$*" >&2; }
alert() {
    printf '[backup][ALERT] ============================================\n' >&2
    printf '[backup][ALERT] 备份失败！\n' >&2
    printf '[backup][ALERT] 时间：%s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" >&2
    printf '[backup][ALERT] 原因：%s\n' "$*" >&2
    printf '[backup][ALERT] 请检查 backup 容器日志并尽快修复。\n' >&2
    printf '[backup][ALERT] ============================================\n' >&2
}
die() { alert "$*"; exit 1; }

# ---- 配置 ----
: "${POSTGRES_USER:=campusshare}"
: "${POSTGRES_DB:=campusshare}"
: "${DATABASE_URL:=}"
: "${BACKUP_REPOSITORY:=}"
: "${RESTIC_PASSWORD:=}"
: "${BACKUP_RETENTION_HOURLY:=28}"
: "${BACKUP_RETENTION_DAILY:=14}"
: "${BACKUP_RETENTION_WEEKLY:=8}"

# 备份工作目录（持久化卷，保留本地副本以备 restic 故障时恢复）
WORK_DIR="/backups"
PUBLIC_UPLOADS_DIR="/app/static/uploads"
PRIVATE_UPLOADS_DIR="/app/private"
TS="$(date -u '+%Y%m%dT%H%M%SZ')"
BATCH_DIR="${WORK_DIR}/batch-${TS}"
PG_DUMP_FILE="${BATCH_DIR}/pg-${TS}.dump"
PUBLIC_UPLOADS_TAR="${BATCH_DIR}/public-uploads-${TS}.tar.gz"
PRIVATE_UPLOADS_TAR="${BATCH_DIR}/private-uploads-${TS}.tar.gz"
MANIFEST_FILE="${BATCH_DIR}/manifest.env"

# 收集错误
ERRORS=""

# ---- 0. 准备工作目录 ----
prepare() {
    log "准备备份工作目录：${WORK_DIR}"
    # 仅创建目录，不删除已有内容（cleanup 负责清理旧文件）
    mkdir -p "$BATCH_DIR"
}

# ---- 1. PostgreSQL 逻辑备份 ----
backup_postgres() {
    log "开始 PostgreSQL 备份 (pg_dump -Fc) ..."

    # 优先使用 DATABASE_URL，否则用环境变量拼接
    if [ -n "$DATABASE_URL" ]; then
        # pg_dump 支持 postgresql:// 连接串
        if ! pg_dump -Fc --no-owner --no-privileges \
            -f "$PG_DUMP_FILE" "$DATABASE_URL"; then
            ERRORS="${ERRORS} pg_dump失败;"
            warn "pg_dump 失败（返回码 $?）"
            return 1
        fi
    else
        if ! pg_dump -Fc --no-owner --no-privileges \
            -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
            -h postgres \
            -f "$PG_DUMP_FILE"; then
            ERRORS="${ERRORS} pg_dump失败;"
            warn "pg_dump 失败（返回码 $?）"
            return 1
        fi
    fi

    local size
    size=$(wc -c < "$PG_DUMP_FILE" 2>/dev/null || echo 0)
    log "PostgreSQL 备份完成：${PG_DUMP_FILE}（${size} bytes）"
}

# ---- 2. 上传卷 tar 备份 ----
backup_uploads() {
    log "开始公开上传卷备份 (tar) ..."

    if [ ! -d "$PUBLIC_UPLOADS_DIR" ]; then
        ERRORS="${ERRORS} public_uploads目录缺失;"
        warn "公开上传目录不存在：${PUBLIC_UPLOADS_DIR}。"
    else
        if ! tar -czf "$PUBLIC_UPLOADS_TAR" \
            -C "$(dirname "$PUBLIC_UPLOADS_DIR")" \
            "$(basename "$PUBLIC_UPLOADS_DIR")" 2>/dev/null; then
            ERRORS="${ERRORS} public_tar失败;"
            warn "公开上传卷 tar 打包失败（返回码 $?）"
        else
            local size
            size=$(wc -c < "$PUBLIC_UPLOADS_TAR" 2>/dev/null || echo 0)
            log "公开上传卷备份完成：${PUBLIC_UPLOADS_TAR}（${size} bytes）"
        fi
    fi

    log "开始私密上传卷备份 (tar) ..."

    if [ ! -d "$PRIVATE_UPLOADS_DIR" ]; then
        ERRORS="${ERRORS} private_uploads目录缺失;"
        warn "私密上传目录不存在：${PRIVATE_UPLOADS_DIR}。"
        return 1
    fi

    if ! tar -czf "$PRIVATE_UPLOADS_TAR" \
        -C "$(dirname "$PRIVATE_UPLOADS_DIR")" \
        "$(basename "$PRIVATE_UPLOADS_DIR")" 2>/dev/null; then
        ERRORS="${ERRORS} private_tar失败;"
        warn "私密上传卷 tar 打包失败（返回码 $?）"
        return 1
    fi

    local size
    size=$(wc -c < "$PRIVATE_UPLOADS_TAR" 2>/dev/null || echo 0)
    log "私密上传卷备份完成：${PRIVATE_UPLOADS_TAR}（${size} bytes）"
}

# ---- 3. restic 异机加密上传 ----
backup_to_restic() {
    # 未配置仓库时，仅保留本地快照
    if [ -z "$BACKUP_REPOSITORY" ]; then
        warn "BACKUP_REPOSITORY 未配置，跳过异机上传（仅保留本地副本）。"
        warn "生产环境强烈建议配置异机备份以防止单机故障丢失数据。"
        return 0
    fi

    if [ -z "$RESTIC_PASSWORD" ]; then
        ERRORS="${ERRORS} RESTIC_PASSWORD缺失;"
        warn "RESTIC_PASSWORD 未配置，无法加密上传。"
        return 1
    fi

    export RESTIC_REPOSITORY="$BACKUP_REPOSITORY"
    export RESTIC_PASSWORD

    log "初始化/校验 restic 仓库：${BACKUP_REPOSITORY}"
    # restic init 幂等：已存在时返回非 0 但可忽略
    restic init 2>/dev/null || log "restic 仓库已存在，跳过 init。"

    log "上传备份快照到 restic ..."
    if ! restic backup \
        --tag campusshare \
        "$BATCH_DIR"; then
        ERRORS="${ERRORS} restic-backup失败;"
        warn "restic backup 失败（返回码 $?）"
        return 1
    fi

    log "应用保留策略 ..."
    # 保留最近 N 份小时 / 日 / 周备份
    restic forget \
        --keep-hourly "$BACKUP_RETENTION_HOURLY" \
        --keep-daily "$BACKUP_RETENTION_DAILY" \
        --keep-weekly "$BACKUP_RETENTION_WEEKLY" \
        --prune \
        --group-by tags || warn "restic forget 失败（非致命，保留策略未应用）。"

    log "restic 上传与清理完成。"
}

# ---- 4. 校验归档清单 ----
verify_archives() {
    log "校验归档清单 ..."

    local missing=""

    if [ ! -f "$PG_DUMP_FILE" ]; then
        missing="${missing} pg_dump文件缺失;"
    else
        # 验证 pg_dump 自定义格式头（前 5 字节应为 PGDMP）
        local header
        header=$(head -c 5 "$PG_DUMP_FILE" 2>/dev/null || echo "")
        if [ "$header" != "PGDMP" ]; then
            missing="${missing} pg_dump格式异常;"
        fi
    fi

    if [ -d "$PUBLIC_UPLOADS_DIR" ] && [ ! -f "$PUBLIC_UPLOADS_TAR" ]; then
        missing="${missing} public_uploads_tar缺失;"
    fi

    if [ -d "$PRIVATE_UPLOADS_DIR" ] && [ ! -f "$PRIVATE_UPLOADS_TAR" ]; then
        missing="${missing} private_uploads_tar缺失;"
    fi

    if [ -n "$missing" ]; then
        ERRORS="${ERRORS} ${missing}"
        warn "归档校验失败：${missing}"
        return 1
    fi

    cat > "$MANIFEST_FILE" <<EOF
batch_id=${TS}
postgres=pg-${TS}.dump
public_uploads=public-uploads-${TS}.tar.gz
private_uploads=private-uploads-${TS}.tar.gz
EOF

    log "归档清单校验通过。"
    log "  - PostgreSQL:      $(basename "$PG_DUMP_FILE")"
    if [ -f "$PUBLIC_UPLOADS_TAR" ]; then
        log "  - Public Uploads:  $(basename "$PUBLIC_UPLOADS_TAR")"
    fi
    if [ -f "$PRIVATE_UPLOADS_TAR" ]; then
        log "  - Private Uploads: $(basename "$PRIVATE_UPLOADS_TAR")"
    fi
}

# ---- 5. 清理本地临时文件 ----
cleanup() {
    log "清理本地临时备份文件 ..."
    # 保留最近 3 份本地副本以防 restic 故障时仍有本地恢复能力
    local keep=3
    # 批次目录整体保留/删除，确保数据库和两个上传归档永不跨批次混用。
    ls -1dt "${WORK_DIR}"/batch-* 2>/dev/null | tail -n +$((keep + 1)) | while read -r f; do
        rm -rf "$f" && log "已清理旧备份批次：$f"
    done
}

# ---- 主流程 ----
main() {
    log "=============================================="
    log "CampusShare 备份任务启动"
    log "时间：$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    log "  PostgreSQL: ${POSTGRES_USER}@${POSTGRES_DB}"
    log "  公开上传：${PUBLIC_UPLOADS_DIR}"
    log "  私密上传：${PRIVATE_UPLOADS_DIR}"
    log "  restic 仓库：${BACKUP_REPOSITORY:-（未配置）}"
    log "  保留策略：${BACKUP_RETENTION_HOURLY}h / ${BACKUP_RETENTION_DAILY}d / ${BACKUP_RETENTION_WEEKLY}w"
    log "=============================================="

    prepare

    # 各步骤独立执行，不因单步失败中断后续
    backup_postgres   || true
    backup_uploads    || true
    verify_archives   || true
    # 只有完整清单通过后才允许异机上传。
    if [ -z "$ERRORS" ]; then
        backup_to_restic || true
    fi
    cleanup           || true

    # ---- 汇总结果 ----
    if [ -n "$ERRORS" ]; then
        die "备份任务存在错误：${ERRORS}"
    fi

    log "=============================================="
    log "备份任务全部成功完成。"
    log "时间：$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    log "=============================================="
    exit 0
}

main "$@"
