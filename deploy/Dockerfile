# syntax=docker/dockerfile:1.7
# ============================================================
# CampusShare 应用镜像 + 备份镜像（多阶段）
#
# 阶段：
#   base  —— 公共依赖层（Python venv + 系统库）
#   app   —— 最终应用镜像（默认阶段，gunicorn 启动）
#   backup —— 备份镜像（pg_dump + restic + 备份脚本）
# ============================================================

# ============================================================
# 阶段 1：base —— 公共基础层
# ============================================================
FROM python:3.11-slim AS base

# 防止 Python 写入 .pyc 缓存、缓冲 stdout 导致日志丢失
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    APP_ENV=production \
    PORT=8000

# 安装运行时所需系统依赖（tini 作为 PID 1，curl 用于健康检查）
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        tini=0.19.* \
        curl=7.88.* \
        libpq5 \
    && rm -rf /var/lib/apt/lists/*

# 创建非 root 用户和组（固定 UID/GID 以保证卷权限一致）
RUN groupadd --system --gid 10001 campusshare \
    && useradd --system --uid 10001 --gid campusshare \
        --home-dir /app --shell /sbin/nologin campusshare

WORKDIR /app

# ---------- 依赖层（利用 Docker 层缓存） ----------
COPY requirements.txt /tmp/requirements.txt
RUN python -m venv /app/venv \
    && /app/venv/bin/pip install --upgrade pip \
    && /app/venv/bin/pip install -r /tmp/requirements.txt \
    && rm -rf /root/.cache /tmp/*

ENV PATH="/app/venv/bin:${PATH}" \
    VIRTUAL_ENV="/app/venv"

# ---------- 应用代码层 ----------
COPY --chown=campusshare:campusshare . /app

# 创建上传目录并归属非 root 用户
RUN mkdir -p /app/static/uploads/posts \
             /app/static/uploads/announcements \
             /app/static/uploads/avatars \
             /app/static/uploads/backgrounds \
             /app/private/comments \
             /app/private/attachments \
    && chown -R campusshare:campusshare /app

# 确保启动脚本可执行（Windows 构建源不保留 +x）
RUN chmod +x /app/deploy/entrypoint.sh /app/deploy/backup.sh /app/deploy/restore.sh

# ============================================================
# 阶段 2：app —— 最终应用镜像（默认阶段）
# ============================================================
FROM base AS app

# 切换到非 root 用户
USER campusshare

EXPOSE 8000

# 健康检查：就绪端点
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/health/live" || exit 1

# 使用 entrypoint.sh 完成迁移后再启动 gunicorn
ENTRYPOINT ["/usr/bin/tini", "--", "/app/deploy/entrypoint.sh"]

# gunicorn 生产参数：4 worker、gthread、120s 超时、绑定 8000
CMD ["gunicorn", \
     "--bind", "0.0.0.0:8000", \
     "--workers", "4", \
     "--worker-class", "gthread", \
     "--threads", "2", \
     "--timeout", "120", \
     "--graceful-timeout", "30", \
     "--keep-alive", "5", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "wsgi:app"]

# ============================================================
# 阶段 3：backup —— 备份镜像（pg_dump + restic）
# ============================================================
FROM postgres:18.4-bookworm AS backup

# PostgreSQL 客户端与服务端保持同版本；额外安装 restic、tar、tini。
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install --no-install-recommends -y \
        restic \
        tar \
        tini \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --chmod=755 deploy/backup.sh deploy/restore.sh /app/deploy/

# 备份容器以镜像默认用户运行，以读取只读上传卷并写本地备份卷。
# 不启动应用，仅执行备份脚本
ENTRYPOINT ["/usr/bin/tini", "--"]
# 每 6 小时（21600s）执行一次备份，循环运行
CMD ["sh", "-c", "while true; do /app/deploy/backup.sh; echo '[backup] 下次备份将在 6 小时后执行'; sleep 21600; done"]
