#!/bin/sh
# ============================================================
# CampusShare 恢复脚本（fail-closed 版）
#
# 职责：
#   1. 从 restic 仓库恢复指定备份快照到临时目录
#   2. 恢复 PostgreSQL 数据库 (pg_restore -Fc) —— fail-closed
#   3. 恢复上传卷 (tar 解包)
#   4. 恢复后验证：alembic_version、核心表存在、上传文件清单
#   5. 全部验证通过后才报告成功；任何步骤失败立即非零退出
#
# 用法：
#   docker compose -f deploy/docker-compose.yml --profile restore run --rm restore latest --dry-run
#   docker compose -f deploy/docker-compose.yml stop app
#   docker compose -f deploy/docker-compose.yml --profile restore run --rm restore latest
#
# 依赖：pg_restore、tar、restic、psql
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
: "${POSTGRES_HOST:=postgres}"
: "${DATABASE_URL:=}"
: "${BACKUP_REPOSITORY:=}"
: "${RESTIC_PASSWORD:=}"

RESTORE_DIR="/tmp/campusshare-restore"
PUBLIC_UPLOADS_DIR="/app/static/uploads"
PRIVATE_UPLOADS_DIR="/app/private"

# 恢复验证用的临时数据库名
RESTORE_VERIFY_DB="campusshare_restore_verify"

# 核心表列表（恢复后必须存在的表）
CORE_TABLES="users posts comments likes reports notifications announcements invite_codes audit_logs"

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

# ---- 选择唯一、完整的备份批次 ----
select_backup_batch() {
    if [ "$DRY_RUN" = "1" ]; then
        return 0
    fi

    local manifest_count
    manifest_count=$(find "$RESTORE_DIR" -name manifest.env -type f 2>/dev/null | grep -c '^' || true)
    if [ "$manifest_count" != "1" ]; then
        die "恢复快照必须且只能包含一个备份批次 manifest.env，实际 ${manifest_count} 个。"
    fi

    MANIFEST_FILE=$(find "$RESTORE_DIR" -name manifest.env -type f 2>/dev/null)
    BATCH_DIR=$(dirname "$MANIFEST_FILE")
    BATCH_ID=$(sed -n 's/^batch_id=//p' "$MANIFEST_FILE")
    PG_NAME=$(sed -n 's/^postgres=//p' "$MANIFEST_FILE")
    PUBLIC_NAME=$(sed -n 's/^public_uploads=//p' "$MANIFEST_FILE")
    PRIVATE_NAME=$(sed -n 's/^private_uploads=//p' "$MANIFEST_FILE")

    case "$BATCH_ID" in
        *[!0-9TZ]*|'') die "备份批次 ID 非法。" ;;
    esac
    [ "$PG_NAME" = "pg-${BATCH_ID}.dump" ] || die "manifest 中数据库归档名不匹配。"
    [ "$PUBLIC_NAME" = "public-uploads-${BATCH_ID}.tar.gz" ] || die "manifest 中公开上传归档名不匹配。"
    [ "$PRIVATE_NAME" = "private-uploads-${BATCH_ID}.tar.gz" ] || die "manifest 中私密上传归档名不匹配。"

    PG_FILE="${BATCH_DIR}/${PG_NAME}"
    PUBLIC_UPLOAD_FILE="${BATCH_DIR}/${PUBLIC_NAME}"
    PRIVATE_UPLOAD_FILE="${BATCH_DIR}/${PRIVATE_NAME}"
    [ -f "$PG_FILE" ] || die "manifest 指定的 PostgreSQL 归档缺失。"
    [ -f "$PUBLIC_UPLOAD_FILE" ] || die "manifest 指定的公开上传归档缺失。"
    [ -f "$PRIVATE_UPLOAD_FILE" ] || die "manifest 指定的私密上传归档缺失。"
    log "已选择完整备份批次：${BATCH_ID}"
}

# ---- 查找 pg dump 文件 ----
find_pg_dump() {
    if [ "$DRY_RUN" = "1" ]; then
        PG_FILE=$(find "$RESTORE_DIR" -name 'pg-*.dump' -type f 2>/dev/null | head -n 1)
    fi
    if [ -z "$PG_FILE" ]; then
        warn "未在恢复目录中找到 pg-*.dump 文件。"
        return 1
    fi
    log "找到 PostgreSQL 备份文件：$PG_FILE"
}

# ---- psql 执行辅助 ----
_psql_exec() {
    if [ -n "$DATABASE_URL" ]; then
        psql "$DATABASE_URL" -tAc "$1"
    else
        psql -U "$POSTGRES_USER" -h "$POSTGRES_HOST" -tAc "$1"
    fi
}

_psql_exec_db() {
    # 在指定数据库上执行 SQL
    local db="$1"
    local sql="$2"
    if [ -n "$DATABASE_URL" ]; then
        # 从 DATABASE_URL 构建目标数据库连接串
        local base_url
        base_url=$(echo "$DATABASE_URL" | sed "s|/[^/]*$|/${db}|")
        psql "$base_url" -tAc "$sql"
    else
        psql -U "$POSTGRES_USER" -h "$POSTGRES_HOST" -d "$db" -tAc "$sql"
    fi
}

# ---- 创建临时验证数据库 ----
create_verify_db() {
    log "创建临时验证数据库：${RESTORE_VERIFY_DB}"

    if [ "$DRY_RUN" = "1" ]; then
        log "[dry-run] 将创建临时数据库 ${RESTORE_VERIFY_DB} 用于恢复验证"
        return 0
    fi

    # 先删除可能残留的临时数据库（幂等）
    _psql_exec "DROP DATABASE IF EXISTS \"${RESTORE_VERIFY_DB}\";" 2>/dev/null || true
    # 创建临时数据库
    _psql_exec "CREATE DATABASE \"${RESTORE_VERIFY_DB}\";" || die "无法创建临时验证数据库。"
    log "临时验证数据库已创建。"
}

# ---- 删除临时验证数据库 ----
drop_verify_db() {
    log "清理临时验证数据库：${RESTORE_VERIFY_DB}"
    _psql_exec "DROP DATABASE IF EXISTS \"${RESTORE_VERIFY_DB}\";" 2>/dev/null || true
}

# ---- 恢复 PostgreSQL 到临时数据库并验证 ----
restore_and_verify_postgres() {
    if ! find_pg_dump; then
        if [ "$DRY_RUN" = "1" ]; then
            log "[dry-run] 实际恢复时将要求快照中存在 pg-*.dump 文件。"
            return 0
        fi
        die "恢复快照中缺少 PostgreSQL 备份文件，恢复中止。"
    fi

    # 验证文件格式
    local header
    header=$(head -c 5 "$PG_FILE" 2>/dev/null || echo "")
    if [ "$header" != "PGDMP" ]; then
        die "PostgreSQL 备份文件格式异常（预期 PGDMP 头），恢复中止。"
    fi

    if [ "$DRY_RUN" = "1" ]; then
        log "[dry-run] 将执行 pg_restore 恢复到临时数据库 ${RESTORE_VERIFY_DB}"
        log "[dry-run] 备份文件：${PG_FILE}（$(wc -c < "$PG_FILE") bytes）"
        log "[dry-run] 验证步骤：alembic_version、核心表、行数检查"
        return 0
    fi

    # ---- 步骤 1：恢复到临时数据库 ----
    create_verify_db

    log "恢复 PostgreSQL 到临时数据库 ${RESTORE_VERIFY_DB} ..."

    # pg_restore 到临时数据库 —— fail-closed：非零退出码 = 失败
    local restore_rc=0
    if [ -n "$DATABASE_URL" ]; then
        local verify_url
        verify_url=$(echo "$DATABASE_URL" | sed "s|/[^/]*$|/${RESTORE_VERIFY_DB}|")
        pg_restore --single-transaction --exit-on-error \
            --no-owner --no-privileges \
            -d "$verify_url" "$PG_FILE" || restore_rc=$?
    else
        pg_restore --single-transaction --exit-on-error \
            --no-owner --no-privileges \
            -U "$POSTGRES_USER" -h "$POSTGRES_HOST" \
            -d "$RESTORE_VERIFY_DB" "$PG_FILE" || restore_rc=$?
    fi

    if [ "$restore_rc" != "0" ]; then
        drop_verify_db
        die "pg_restore 恢复临时数据库失败（退出码 ${restore_rc}），恢复中止。"
    fi

    # ---- 步骤 2：验证 alembic_version ----
    log "验证 alembic_version ..."

    local alembic_rev
    alembic_rev=$(_psql_exec_db "$RESTORE_VERIFY_DB" \
        "SELECT version_num FROM alembic_version LIMIT 1;" 2>/dev/null || echo "")

    if [ -z "$alembic_rev" ]; then
        drop_verify_db
        die "恢复验证失败：alembic_version 表不存在或无版本记录。恢复中止，主数据库未被修改。"
    fi

    log "  alembic_version: ${alembic_rev}"

    # ---- 步骤 3：验证核心表存在 ----
    log "验证核心表 ..."

    local missing_tables=""
    for table in $CORE_TABLES; do
        local exists
        exists=$(_psql_exec_db "$RESTORE_VERIFY_DB" \
            "SELECT 1 FROM information_schema.tables WHERE table_name = '${table}' LIMIT 1;" 2>/dev/null || echo "0")

        if [ "$exists" != "1" ]; then
            missing_tables="${missing_tables} ${table}"
        fi
    done

    if [ -n "$missing_tables" ]; then
        drop_verify_db
        die "恢复验证失败：以下核心表缺失：${missing_tables}。恢复中止，主数据库未被修改。"
    fi

    log "  核心表全部存在。"

    # ---- 步骤 4：验证核心表行数（非零检查）----
    log "验证核心表行数 ..."

    local empty_tables=""
    for table in users posts comments; do
        local count
        count=$(_psql_exec_db "$RESTORE_VERIFY_DB" \
            "SELECT COUNT(*) FROM ${table};" 2>/dev/null || echo "-1")

        log "  ${table}: ${count} 行"

        if [ "$count" = "0" ] || [ "$count" = "-1" ]; then
            empty_tables="${empty_tables} ${table}"
        fi
    done

    # users 表为空是不可接受的（至少应有管理员）
    for table in $empty_tables; do
        if [ "$table" = "users" ]; then
            drop_verify_db
            die "恢复验证失败：users 表为空。恢复中止，主数据库未被修改。"
        fi
    done

    if [ -n "$empty_tables" ]; then
        warn "以下表行数为 0（可能是空表，非致命）：${empty_tables}"
    fi

    # ---- 步骤 5：清理临时数据库 ----
    drop_verify_db

    log "临时数据库验证全部通过。"

    # ---- 步骤 6：恢复到主数据库 ----
    log "警告：即将覆盖主数据库 ${POSTGRES_DB} 中的现有数据！"
    log "  3 秒后开始，按 Ctrl+C 取消 ..."
    sleep 3

    log "恢复 PostgreSQL 到主数据库 ..."

    # 恢复策略：--clean --if-exists 幂等恢复；--no-owner 避免角色冲突
    # fail-closed：非零退出码 = 失败
    if [ -n "$DATABASE_URL" ]; then
        pg_restore --single-transaction --exit-on-error \
            --clean --if-exists --no-owner --no-privileges \
            -d "$DATABASE_URL" "$PG_FILE" || {
                die "pg_restore 恢复主数据库失败（退出码 $?）。请检查备份文件完整性。"
            }
    else
        pg_restore --single-transaction --exit-on-error \
            --clean --if-exists --no-owner --no-privileges \
            -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
            -h "$POSTGRES_HOST" "$PG_FILE" || {
                die "pg_restore 恢复主数据库失败（退出码 $?）。请检查备份文件完整性。"
            }
    fi

    # ---- 步骤 7：验证主数据库 ----
    log "验证主数据库恢复结果 ..."

    local main_alembic
    main_alembic=$(_psql_exec \
        "SELECT version_num FROM alembic_version LIMIT 1;" 2>/dev/null || echo "")

    if [ -z "$main_alembic" ]; then
        die "主数据库恢复后验证失败：alembic_version 表不存在或无版本记录。"
    fi

    log "  主数据库 alembic_version: ${main_alembic}"

    local main_user_count
    main_user_count=$(_psql_exec \
        "SELECT COUNT(*) FROM users;" 2>/dev/null || echo "-1")

    if [ "$main_user_count" = "0" ] || [ "$main_user_count" = "-1" ]; then
        die "主数据库恢复后验证失败：users 表为空或无法查询。"
    fi

    log "  主数据库 users 表：${main_user_count} 行"
    log "PostgreSQL 恢复完成且验证通过。"
}

# ---- 查找上传卷 tar 文件 ----
find_uploads_tar() {
    if [ "$DRY_RUN" = "1" ]; then
        PUBLIC_UPLOAD_FILE=$(find "$RESTORE_DIR" -name 'public-uploads-*.tar.gz' -type f 2>/dev/null | head -n 1)
        PRIVATE_UPLOAD_FILE=$(find "$RESTORE_DIR" -name 'private-uploads-*.tar.gz' -type f 2>/dev/null | head -n 1)
    fi
    # 查找公开上传卷
    if [ -z "$PUBLIC_UPLOAD_FILE" ]; then
        warn "未在恢复目录中找到 public-uploads-*.tar.gz 文件。"
    else
        log "找到公开上传卷备份文件：$PUBLIC_UPLOAD_FILE"
    fi

    # 查找私密上传卷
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

# ---- 覆盖任何在线数据前，先校验三份归档均可读 ----
validate_backup_archives() {
    if [ "$DRY_RUN" = "1" ]; then
        return 0
    fi
    [ "$(head -c 5 "$PG_FILE" 2>/dev/null || echo '')" = "PGDMP" ] || \
        die "PostgreSQL 备份文件格式异常，恢复中止。"
    tar -tzf "$PUBLIC_UPLOAD_FILE" >/dev/null 2>&1 || \
        die "公开上传卷归档损坏，恢复中止。"
    tar -tzf "$PRIVATE_UPLOAD_FILE" >/dev/null 2>&1 || \
        die "私密上传卷归档损坏，恢复中止。"
    log "数据库与上传卷归档预校验通过。"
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

    # 验证 tar 文件完整性
    log "验证${label}卷 tar 文件完整性 ..."
    if ! tar -tzf "$tar_file" >/dev/null 2>&1; then
        die "${label}卷 tar 文件损坏或格式异常，恢复中止。"
    fi

    # 记录备份中的文件数
    local backup_file_count
    backup_file_count=$(tar -tzf "$tar_file" 2>/dev/null | grep -c '^' || echo "0")
    log "  备份中包含 ${backup_file_count} 个条目"

    log "警告：即将覆盖${label}目录 ${target_dir} 的内容！"
    log "  3 秒后开始，按 Ctrl+C 取消 ..."
    sleep 3

    # 先备份当前目录（以防恢复错误）
    if [ -d "$target_dir" ] && [ "$(ls -A "$target_dir" 2>/dev/null)" ]; then
        local backup_ts
        backup_ts=$(date -u '+%Y%m%dT%H%M%SZ')
        log "将现有${label}目录备份为：${target_dir}.pre-restore-${backup_ts}"
        mv "$target_dir" "${target_dir}.pre-restore-${backup_ts}" || die "现有目录重命名失败。"
    fi

    mkdir -p "$(dirname "$target_dir")"

    log "解包${label}卷 ..."
    if ! tar -xzf "$tar_file" -C "$(dirname "$target_dir")"; then
        die "${label}卷 tar 解包失败。"
    fi

    # 验证恢复后的文件数
    local restored_file_count
    restored_file_count=$(find "$target_dir" -type f 2>/dev/null | grep -c '^' || echo "0")
    log "  恢复后 ${target_dir} 包含 ${restored_file_count} 个文件"

    # 文件数差异超过 50% 则告警（tar 包含目录条目，恢复后纯文件数可能略少）
    if [ "$backup_file_count" -gt 0 ] && [ "$restored_file_count" -lt "$((backup_file_count / 2))" ]; then
        die "${label}卷恢复验证失败：恢复文件数 (${restored_file_count}) 远少于备份条目数 (${backup_file_count})。"
    fi

    log "${label}卷恢复完成：${target_dir}"
}

# ---- 恢复上传卷 ----
restore_uploads() {
    if ! find_uploads_tar; then
        if [ "$DRY_RUN" = "1" ]; then
            log "[dry-run] 实际恢复时将要求快照中存在公开和私密上传卷备份。"
            return 0
        fi
        die "恢复快照中缺少上传卷备份，恢复中止。"
    fi

    if [ "$DRY_RUN" != "1" ] && {
        [ -z "$PUBLIC_UPLOAD_FILE" ] || [ -z "$PRIVATE_UPLOAD_FILE" ];
    }; then
        die "恢复快照必须同时包含公开和私密上传卷备份，恢复中止。"
    fi

    _restore_one_volume "$PUBLIC_UPLOAD_FILE" "$PUBLIC_UPLOADS_DIR" "公开上传"
    _restore_one_volume "$PRIVATE_UPLOAD_FILE" "$PRIVATE_UPLOADS_DIR" "私密上传"
}

# ---- 清理 ----
cleanup() {
    log "清理临时恢复目录：${RESTORE_DIR}"
    rm -rf "$RESTORE_DIR"
    # dry-run 不得修改数据库；实际恢复时确保临时验证数据库被清理。
    if [ "$DRY_RUN" != "1" ]; then
        drop_verify_db 2>/dev/null || true
    fi
}

# ---- 主流程 ----
main() {
    log "=============================================="
    log "CampusShare 恢复任务启动（fail-closed 模式）"
    log "时间：$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    log "  快照：${SNAPSHOT}"
    log "  dry-run：${DRY_RUN}"
    log "  restic 仓库：${BACKUP_REPOSITORY:-（未配置）}"
    log "  PostgreSQL：${POSTGRES_USER}@${POSTGRES_HOST}/${POSTGRES_DB}"
    log "  公开上传：${PUBLIC_UPLOADS_DIR}"
    log "  私密上传：${PRIVATE_UPLOADS_DIR}"
    log "  验证数据库：${RESTORE_VERIFY_DB}"
    log "=============================================="

    # 确保 cleanup 在退出时执行
    trap cleanup EXIT

    check_restic
    list_snapshots
    restore_from_restic
    select_backup_batch
    validate_backup_archives
    restore_and_verify_postgres
    restore_uploads

    if [ "$DRY_RUN" = "1" ]; then
        log "=============================================="
        log "[dry-run] 预览完成，未修改任何数据。"
        log "  去掉 --dry-run 参数以执行实际恢复。"
        log "=============================================="
    else
        log "=============================================="
        log "恢复任务完成，所有验证通过。"
        log "  验证项："
        log "    - alembic_version 版本记录存在"
        log "    - 核心表全部存在"
        log "    - users 表有数据"
        log "    - 上传卷文件数验证"
        log "  建议重启应用以刷新数据库连接："
        log "    docker compose restart app"
        log "=============================================="
    fi

    exit 0
}

main "$@"
