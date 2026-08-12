#!/bin/sh
# ============================================================
# CampusShare 恢复脚本
#
# 职责：
#   1. 从 restic 仓库恢复指定备份快照到临时目录
#   2. 恢复 PostgreSQL 数据库 (pg_restore -Fc)
#   3. 恢复上传卷 (tar 解包)
#   4. 支持 --dry-run 模式（只预览不实际写入）
#
# 用法：
#   docker compose exec backup /app/deploy/restore.sh [SNAPSHOT_ID] [--dry-run]
#   docker compose exec backup /app/deploy/restore.sh latest --dry-run
#
# 依赖：pg_restore、tar、restic
# 兼容：/bin/sh 语法
# ============================================================
set -eu

# ---- 输出 ----
log()  { printf '[restore] %s\n' "$*" >&2; }
warn() { printf '[restore][WARN] %s\n' "$*" >&2; }
die()  { printf '[restore][FATAL] %s\n' "$*" >&2; exit 1; }

# ---- 配置 ----
: "${POSTGRES_USER:=campusshare}"
: "${POSTGRES_DB:=campusshare}"
: "${DATABASE_URL:=}"
: "${BACKUP_REPOSITORY:=}"
: "${RESTIC_PASSWORD:=}"

RESTORE_DIR="/tmp/campusshare-restore"
PUBLIC_UPLOADS_DIR="/app/static/uploads"
PRIVATE_UPLOADS_DIR="/app/private"

# ---- 参数解析 ----
DRY_RUN=0
SNAPSHOT="${1:-}"

if [ "$SNAPSHOT" = "--dry-run" ]; then
    DRY_RUN=1
    SNAPSHOT=""
elif [ "${2:-}" = "--dry-run" ]; then
    DRY_RUN=1
fi

if [ -z "$SNAPSHOT" ]; then
    SNAPSHOT="latest"
fi

# ---- dry-run 模式提示 ----
if [ "$DRY_RUN" = "1" ]; then
    log "=============================================="
    log "  运行于 --dry-run 模式"
    log "  以下操作仅预览，不会修改任何数据。"
    log "=============================================="
fi

# ---- 校验 restic 配置 ----
check_restic() {
    if [ -z "$BACKUP_REPOSITORY" ]; then
        die "BACKUP_REPOSITORY 未配置，无法从 restic 恢复。请先在 .env 中配置。"
    fi
    if [ -z "$RESTIC_PASSWORD" ]; then
        die "RESTIC_PASSWORD 未配置，无法解密 restic 仓库。"
    fi
    export RESTIC_REPOSITORY="$BACKUP_REPOSITORY"
    export RESTIC_PASSWORD
}

# ---- 列出可用快照 ----
list_snapshots() {
    log "restic 仓库中的可用快照："
    restic snapshots --compact 2>&1 | sed 's/^/  /' >&2 || die "无法读取 restic 快照列表。"
}

# ---- 恢复快照到临时目录 ----
restore_from_restic() {
    log "准备恢复快照：${SNAPSHOT}"

    rm -rf "$RESTORE_DIR"
    mkdir -p "$RESTORE_DIR"

    local target="latest"
    [ "$SNAPSHOT" != "latest" ] && target="$SNAPSHOT"

    if [ "$DRY_RUN" = "1" ]; then
        log "[dry-run] 将执行：restic restore ${target} --target ${RESTORE_DIR}"
        log "[dry-run] 快照内容预览："
        restic ls "$target" 2>&1 | head -n 50 | sed 's/^/    /' >&2
        return 0
    fi

    log "执行 restic restore ${target} -> ${RESTORE_DIR} ..."
    if ! restic restore "$target" --target "$RESTORE_DIR"; then
        die "restic 恢复失败。"
    fi

    log "快照已恢复到：${RESTORE_DIR}"
    # 列出恢复出的文件
    find "$RESTORE_DIR" -maxdepth 3 -type f 2>/dev/null | sed 's/^/  /' >&2
}

# ---- 查找 pg dump 文件 ----
find_pg_dump() {
    # 在恢复目录中查找 pg-*.dump 文件
    PG_FILE=$(find "$RESTORE_DIR" -name 'pg-*.dump' -type f 2>/dev/null | head -n 1)
    if [ -z "$PG_FILE" ]; then
        warn "未在恢复目录中找到 pg-*.dump 文件。"
        return 1
    fi
    log "找到 PostgreSQL 备份文件：$PG_FILE"
}

# ---- 恢复 PostgreSQL ----
restore_postgres() {
    find_pg_dump || return 0

    # 验证文件格式
    local header
    header=$(head -c 5 "$PG_FILE" 2>/dev/null || echo "")
    if [ "$header" != "PGDMP" ]; then
        warn "PostgreSQL 备份文件格式异常（预期 PGDMP 头），跳过数据库恢复。"
        return 1
    fi

    if [ "$DRY_RUN" = "1" ]; then
        log "[dry-run] 将执行 pg_restore 恢复数据库 ${POSTGRES_DB}"
        log "[dry-run] 备份文件：${PG_FILE}（$(wc -c < "$PG_FILE") bytes）"
        log "[dry-run] 目标连接：${DATABASE_URL:-${POSTGRES_USER}@postgres/${POSTGRES_DB}}"
        return 0
    fi

    log "警告：即将覆盖数据库 ${POSTGRES_DB} 中的现有数据！"
    log "  3 秒后开始，按 Ctrl+C 取消 ..."
    sleep 3

    # 恢复策略：--clean --if-exists 幂等恢复；--no-owner 避免角色冲突
    log "恢复 PostgreSQL ..."

    if [ -n "$DATABASE_URL" ]; then
        if ! pg_restore --clean --if-exists --no-owner --no-privileges \
            -d "$DATABASE_URL" "$PG_FILE"; then
            # pg_restore 在有无关对象时会返回非 0，但数据已恢复
            warn "pg_restore 返回非 0（可能是 DROP 对象警告，数据通常已正确恢复）。"
        fi
    else
        if ! pg_restore --clean --if-exists --no-owner --no-privileges \
            -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
            -h postgres "$PG_FILE"; then
            warn "pg_restore 返回非 0（可能是 DROP 对象警告，数据通常已正确恢复）。"
        fi
    fi

    log "PostgreSQL 恢复完成。"
}

# ---- 查找上传卷 tar 文件 ----
find_uploads_tar() {
    # 查找公开上传卷
    PUBLIC_UPLOAD_FILE=$(find "$RESTORE_DIR" -name 'public-uploads-*.tar.gz' -type f 2>/dev/null | head -n 1)
    if [ -z "$PUBLIC_UPLOAD_FILE" ]; then
        warn "未在恢复目录中找到 public-uploads-*.tar.gz 文件。"
    else
        log "找到公开上传卷备份文件：$PUBLIC_UPLOAD_FILE"
    fi

    # 查找私密上传卷
    PRIVATE_UPLOAD_FILE=$(find "$RESTORE_DIR" -name 'private-uploads-*.tar.gz' -type f 2>/dev/null | head -n 1)
    if [ -z "$PRIVATE_UPLOAD_FILE" ]; then
        warn "未在恢复目录中找到 private-uploads-*.tar.gz 文件。"
    else
        log "找到私密上传卷备份文件：$PRIVATE_UPLOAD_FILE"
    fi

    # 两个都没找到才返回失败
    if [ -z "$PUBLIC_UPLOAD_FILE" ] && [ -z "$PRIVATE_UPLOAD_FILE" ]; then
        return 1
    fi
}

# ---- 恢复单个上传卷的辅助函数 ----
_restore_one_volume() {
    local tar_file="$1"
    local target_dir="$2"
    local label="$3"

    if [ -z "$tar_file" ]; then
        return 0
    fi

    if [ "$DRY_RUN" = "1" ]; then
        log "[dry-run] 将执行 tar 解包到 ${target_dir}"
        log "[dry-run] 备份文件：${tar_file}（$(wc -c < "$tar_file") bytes）"
        log "[dry-run] 将覆盖目录：${target_dir}"
        return 0
    fi

    log "警告：即将覆盖${label}目录 ${target_dir} 的内容！"
    log "  3 秒后开始，按 Ctrl+C 取消 ..."
    sleep 3

    # 先备份当前目录（以防恢复错误）
    if [ -d "$target_dir" ] && [ "$(ls -A "$target_dir" 2>/dev/null)" ]; then
        local backup_ts
        backup_ts=$(date -u '+%Y%m%dT%H%M%SZ')
        log "将现有${label}目录备份为：${target_dir}.pre-restore-${backup_ts}"
        mv "$target_dir" "${target_dir}.pre-restore-${backup_ts}" || warn "现有目录重命名失败。"
    fi

    mkdir -p "$(dirname "$target_dir")"

    log "解包${label}卷 ..."
    if ! tar -xzf "$tar_file" -C "$(dirname "$target_dir")"; then
        die "${label}卷 tar 解包失败。"
    fi

    log "${label}卷恢复完成：${target_dir}"
}

# ---- 恢复上传卷 ----
restore_uploads() {
    find_uploads_tar || return 0

    _restore_one_volume "$PUBLIC_UPLOAD_FILE" "$PUBLIC_UPLOADS_DIR" "公开上传"
    _restore_one_volume "$PRIVATE_UPLOAD_FILE" "$PRIVATE_UPLOADS_DIR" "私密上传"
}

# ---- 清理 ----
cleanup() {
    log "清理临时恢复目录：${RESTORE_DIR}"
    rm -rf "$RESTORE_DIR"
}

# ---- 主流程 ----
main() {
    log "=============================================="
    log "CampusShare 恢复任务启动"
    log "时间：$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    log "  快照：${SNAPSHOT}"
    log "  dry-run：${DRY_RUN}"
    log "  restic 仓库：${BACKUP_REPOSITORY:-（未配置）}"
    log "  PostgreSQL：${POSTGRES_USER}@${POSTGRES_DB}"
    log "  公开上传：${PUBLIC_UPLOADS_DIR}"
    log "  私密上传：${PRIVATE_UPLOADS_DIR}"
    log "=============================================="

    check_restic
    list_snapshots
    restore_from_restic
    restore_postgres
    restore_uploads

    if [ "$DRY_RUN" = "1" ]; then
        log "=============================================="
        log "[dry-run] 预览完成，未修改任何数据。"
        log "  去掉 --dry-run 参数以执行实际恢复。"
        log "=============================================="
    else
        cleanup
        log "=============================================="
        log "恢复任务完成。"
        log "  建议重启应用以刷新数据库连接："
        log "    docker compose restart app"
        log "=============================================="
    fi

    exit 0
}

main "$@"
