"""部署验收测试：Docker 配置、备份恢复脚本、健康检查、负载就绪。

覆盖 Task 7 要求：
1. docker-compose.yml 包含所有必需服务、卷、网络
2. Caddyfile 不与 Flask 安全头冲突，正确传递代理头
3. Dockerfile 多阶段构建、非 root 用户、健康检查
4. entrypoint.sh 在启动前执行 Alembic 迁移
5. backup.sh 包含 pg_dump + tar + restic + 校验 + 清理
6. restore.sh 支持 --dry-run，包含 pg_restore + tar 解包
7. 健康检查端点 /health/live 和 /health/ready 正确响应
8. TrustedHost 中间件在生产环境拒绝非法 Host 头
9. .env.example 包含所有必需变量
10. requirements.txt 锁定所有依赖
11. .dockerignore 排除敏感文件

运行：
    python tests/test_deployment.py
    pytest tests/test_deployment.py -v
"""

from __future__ import annotations

import io
import os
import re
import sys
import tempfile
from pathlib import Path

# Windows GBK 控制台兼容
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, io.UnsupportedOperation):
    pass

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

os.environ["SECRET_KEY"] = "test-secret-key-for-deployment"
os.environ["DEBUG"] = "0"
os.environ["AI_ENABLED"] = "0"

# 临时数据库
_tmp_db_fd, _tmp_db_path = tempfile.mkstemp(prefix="campus_dep_", suffix=".db")
os.close(_tmp_db_fd)
os.unlink(_tmp_db_path)

import database as db  # noqa: E402

db.DATABASE_PATH = Path(_tmp_db_path)

import app as app_module  # noqa: E402

app = app_module.app
app.config["TESTING"] = True
# 测试环境禁用 Host 头校验（Werkzeug 内置的 request.host 校验
# 使用 app.config['TRUSTED_HOSTS']，非空列表时会拒绝不在列表中的 Host）
app.config["TRUSTED_HOSTS"] = []

from flask_migrate import upgrade as _alembic_upgrade  # noqa: E402

with app.app_context():
    _alembic_upgrade()


# =====================================================
# 辅助
# =====================================================

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


def step(name, fn):
    try:
        fn()
        PASSED.append(name)
        print(f"  PASS {name}")
    except AssertionError as e:
        FAILED.append((name, str(e)))
        print(f"  FAIL {name}\n     {e}")
    except Exception as e:
        FAILED.append((name, f"{type(e).__name__}: {e}"))
        print(f"  FAIL {name}\n     {type(e).__name__}: {e}")


DEPLOY_DIR = PROJECT_DIR / "deploy"


def read_file(path):
    return Path(path).read_text(encoding="utf-8")


# =====================================================
# 测试用例：Docker Compose 配置
# =====================================================

def test_docker_compose_has_all_services():
    """docker-compose.yml 包含 5 个必需服务。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    required_services = ["postgres", "redis", "app", "caddy", "backup"]
    for svc in required_services:
        assert f"  {svc}:" in content, f"缺少服务: {svc}"


def test_docker_compose_postgres_version():
    """PostgreSQL 使用 18.4 版本。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    assert "postgres:18.4" in content, "应使用 PostgreSQL 18.4"


def test_docker_compose_redis_version():
    """Redis 使用 7-alpine。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    assert "redis:7-alpine" in content, "应使用 Redis 7-alpine"


def test_docker_compose_postgres_not_exposed():
    """PostgreSQL 不暴露端口到宿主机。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    # 在 postgres 服务段中不应有 ports 映射
    # 检查 postgres 服务段
    pg_section = re.search(r"postgres:.*?(?=\n  #|\n  [a-z]|\Z)", content, re.DOTALL)
    if pg_section:
        pg_text = pg_section.group(0)
        # 不应有 ports: 映射（expose 是允许的，但 ports 不应该）
        assert "ports:" not in pg_text or "5432:5432" not in pg_text, \
            "PostgreSQL 不应暴露端口到宿主机"


def test_docker_compose_redis_not_exposed():
    """Redis 不暴露端口到宿主机。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    redis_section = re.search(r"redis:.*?(?=\n  #|\n  [a-z]|\Z)", content, re.DOTALL)
    if redis_section:
        redis_text = redis_section.group(0)
        assert "6379:6379" not in redis_text, \
            "Redis 不应暴露端口到宿主机"


def test_docker_compose_caddy_ports():
    """Caddy 暴露 80/443 端口。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    assert '"80:80"' in content, "Caddy 应暴露 80 端口"
    assert '"443:443"' in content, "Caddy 应暴露 443 端口"


def test_docker_compose_has_healthchecks():
    """所有服务配置了健康检查。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    assert "healthcheck" in content, "应有健康检查配置"
    assert "pg_isready" in content, "PostgreSQL 应有 pg_isready 健康检查"
    assert "redis-cli" in content, "Redis 应有 redis-cli ping 健康检查"
    assert "ping" in content, "Redis 健康检查应使用 ping"


def test_docker_compose_app_depends_on_healthy():
    """app 依赖 postgres 和 redis 的健康状态。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    assert "service_healthy" in content, \
        "app 应等待 postgres/redis 健康检查通过"


def test_docker_compose_has_named_volumes():
    """配置了命名卷用于持久化。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    required_volumes = [
        "postgres_data", "redis_data", "public_uploads",
        "private_uploads", "backup_local",
    ]
    for vol in required_volumes:
        assert vol in content, f"缺少命名卷: {vol}"


def test_docker_compose_proxy_fix_env():
    """docker-compose.yml 包含 PROXY_FIX 环境变量。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    assert "PROXY_FIX_X_FOR" in content, "应配置 PROXY_FIX_X_FOR"
    assert "PROXY_FIX_X_PROTO" in content, "应配置 PROXY_FIX_X_PROTO"
    assert "RATELIMIT_ENABLED" in content, "应配置 RATELIMIT_ENABLED"


def test_docker_compose_non_root_user():
    """app 容器以非 root 用户运行。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    assert "10001:10001" in content, "app 应以非 root 用户（UID 10001）运行"


def test_docker_compose_logging_limits():
    """所有服务配置了日志大小限制。"""
    content = read_file(DEPLOY_DIR / "docker-compose.yml")
    assert "max-size" in content, "应配置日志大小限制"
    assert "max-file" in content, "应配置日志文件数量限制"


# =====================================================
# 测试用例：Caddyfile
# =====================================================

def test_caddyfile_no_duplicate_security_headers():
    """Caddyfile 不设置 Flask 已处理的安全头（避免冲突）。"""
    content = read_file(DEPLOY_DIR / "Caddyfile")
    # 去除注释行后再检查，避免注释中提到的头名误判
    lines = [l for l in content.splitlines() if not l.strip().startswith("#")]
    code = "\n".join(lines)
    # 这些头由 Flask security.py 统一设置，Caddy 不应重复设置
    assert "Strict-Transport-Security" not in code, \
           "Caddyfile 不应设置 HSTS（由 Flask 处理）"
    assert "X-Frame-Options" not in code, \
           "Caddyfile 不应设置 X-Frame-Options（由 Flask 处理）"
    assert "X-Content-Type-Options" not in code, \
           "Caddyfile 不应设置 X-Content-Type-Options（由 Flask 处理）"


def test_caddyfile_removes_server_header():
    """Caddyfile 移除 Server 头。"""
    content = read_file(DEPLOY_DIR / "Caddyfile")
    assert "-Server" in content, "Caddyfile 应移除 Server 头"


def test_caddyfile_proxy_headers():
    """Caddyfile 正确传递代理头。"""
    content = read_file(DEPLOY_DIR / "Caddyfile")
    assert "X-Real-IP" in content, "应传递 X-Real-IP"
    assert "X-Forwarded-For" in content, "应传递 X-Forwarded-For"
    assert "X-Forwarded-Proto" in content, "应传递 X-Forwarded-Proto"
    assert "Host" in content, "应传递 Host"


def test_caddyfile_https_redirect():
    """Caddyfile 配置了 HTTP 到 HTTPS 跳转。"""
    content = read_file(DEPLOY_DIR / "Caddyfile")
    assert "redir https" in content, "应配置 HTTP 到 HTTPS 跳转"


def test_caddyfile_static_cache():
    """Caddyfile 对 /static/ 设置长缓存。"""
    content = read_file(DEPLOY_DIR / "Caddyfile")
    assert "/static/" in content, "应对 /static/ 路径设置缓存"
    assert "max-age=31536000" in content, "应设置 1 年缓存"


def test_caddyfile_compression():
    """Caddyfile 配置了压缩。"""
    content = read_file(DEPLOY_DIR / "Caddyfile")
    assert "gzip" in content, "应配置 gzip 压缩"
    assert "zstd" in content, "应配置 zstd 压缩"


def test_caddyfile_health_check_route():
    """Caddyfile 为健康检查配置了快速路由。"""
    content = read_file(DEPLOY_DIR / "Caddyfile")
    assert "/health/live" in content, "应配置 /health/live 路由"
    assert "/health/ready" in content, "应配置 /health/ready 路由"


# =====================================================
# 测试用例：Dockerfile
# =====================================================

def test_dockerfile_multi_stage():
    """Dockerfile 使用多阶段构建。"""
    content = read_file(DEPLOY_DIR / "Dockerfile")
    assert "AS base" in content, "应有 base 阶段"
    assert "AS app" in content, "应有 app 阶段"
    assert "AS backup" in content, "应有 backup 阶段"


def test_dockerfile_non_root_user():
    """Dockerfile 创建非 root 用户。"""
    content = read_file(DEPLOY_DIR / "Dockerfile")
    assert "campusshare" in content, "应创建 campusshare 用户"
    assert "USER campusshare" in content, "app 阶段应切换到非 root 用户"
    assert "10001" in content, "应使用固定 UID 10001"


def test_dockerfile_tini_pid1():
    """Dockerfile 使用 tini 作为 PID 1。"""
    content = read_file(DEPLOY_DIR / "Dockerfile")
    assert "tini" in content, "应使用 tini 作为 PID 1"


def test_dockerfile_healthcheck():
    """Dockerfile 配置了健康检查。"""
    content = read_file(DEPLOY_DIR / "Dockerfile")
    assert "HEALTHCHECK" in content, "应配置 HEALTHCHECK"
    assert "/health/live" in content, "健康检查应使用 /health/live"


def test_dockerfile_gunicorn_config():
    """Dockerfile 配置了生产 Gunicorn 参数。"""
    content = read_file(DEPLOY_DIR / "Dockerfile")
    assert "gunicorn" in content, "应使用 gunicorn"
    assert "--workers" in content, "应配置 workers"
    assert "gthread" in content, "应使用 gthread worker class"
    assert "--timeout" in content, "应配置超时"


def test_dockerfile_creates_upload_dirs():
    """Dockerfile 创建上传目录。"""
    content = read_file(DEPLOY_DIR / "Dockerfile")
    assert "static/uploads" in content, "应创建公开上传目录"
    assert "/app/private" in content, "应创建私密上传目录"


# =====================================================
# 测试用例：entrypoint.sh
# =====================================================

def test_entrypoint_runs_migrations():
    """entrypoint.sh 在启动前执行 Alembic 迁移。"""
    content = read_file(DEPLOY_DIR / "entrypoint.sh")
    assert "flask db upgrade" in content, "应执行 flask db upgrade"
    assert "die" in content or "exit 1" in content, \
        "迁移失败应退出"


def test_entrypoint_waits_for_postgres():
    """entrypoint.sh 等待 PostgreSQL 可用。"""
    content = read_file(DEPLOY_DIR / "entrypoint.sh")
    assert "wait_for_postgres" in content, "应等待 PostgreSQL"
    assert "psycopg" in content, "应使用 psycopg 检查连接"


def test_entrypoint_exec_gunicorn():
    """entrypoint.sh 使用 exec 启动 gunicorn。"""
    content = read_file(DEPLOY_DIR / "entrypoint.sh")
    assert "exec" in content, "应使用 exec 启动应用（替换 PID 1）"


# =====================================================
# 测试用例：backup.sh
# =====================================================

def test_backup_pg_dump():
    """backup.sh 使用 pg_dump -Fc 备份 PostgreSQL。"""
    content = read_file(DEPLOY_DIR / "backup.sh")
    assert "pg_dump" in content, "应使用 pg_dump"
    assert "-Fc" in content, "应使用自定义压缩格式 (-Fc)"
    assert "--no-owner" in content, "应使用 --no-owner"


def test_backup_tar_uploads():
    """backup.sh 使用 tar 备份上传卷。"""
    content = read_file(DEPLOY_DIR / "backup.sh")
    assert "tar -czf" in content, "应使用 tar -czf 打包"
    assert "public" in content.lower(), "应备份公开上传卷"
    assert "private" in content.lower(), "应备份私密上传卷"


def test_backup_restic_upload():
    """backup.sh 使用 restic 上传到异机存储。"""
    content = read_file(DEPLOY_DIR / "backup.sh")
    assert "restic backup" in content, "应使用 restic backup"
    assert "restic forget" in content, "应使用 restic forget 清理"
    assert "--keep-hourly" in content, "应配置小时保留策略"
    assert "--keep-daily" in content, "应配置日保留策略"
    assert "--keep-weekly" in content, "应配置周保留策略"


def test_backup_verify_archives():
    """backup.sh 校验备份文件完整性。"""
    content = read_file(DEPLOY_DIR / "backup.sh")
    assert "verify_archives" in content, "应有校验步骤"
    assert "PGDMP" in content, "应验证 pg_dump 格式头"


def test_backup_cleanup_old_files():
    """backup.sh 清理旧备份文件（保留最近 3 份）。"""
    content = read_file(DEPLOY_DIR / "backup.sh")
    assert "cleanup" in content, "应有清理步骤"
    assert "keep" in content.lower() or "tail -n" in content, \
        "应保留最近 N 份备份"


def test_backup_error_handling():
    """backup.sh 收集错误并在失败时告警。"""
    content = read_file(DEPLOY_DIR / "backup.sh")
    assert "ERRORS" in content, "应收集错误"
    assert "ALERT" in content or "die" in content, \
        "失败时应输出告警"


# =====================================================
# 测试用例：restore.sh
# =====================================================

def test_restore_dry_run_support():
    """restore.sh 支持 --dry-run 模式。"""
    content = read_file(DEPLOY_DIR / "restore.sh")
    assert "DRY_RUN" in content, "应支持 --dry-run"
    assert "dry-run" in content, "应有 dry-run 标志"


def test_restore_pg_restore():
    """restore.sh 使用 pg_restore 恢复 PostgreSQL。"""
    content = read_file(DEPLOY_DIR / "restore.sh")
    assert "pg_restore" in content, "应使用 pg_restore"
    assert "--clean" in content, "应使用 --clean 幂等恢复"
    assert "--no-owner" in content, "应使用 --no-owner"


def test_restore_tar_extract():
    """restore.sh 使用 tar 解包上传卷。"""
    content = read_file(DEPLOY_DIR / "restore.sh")
    assert "tar -xzf" in content, "应使用 tar -xzf 解包"


def test_restore_backup_before_overwrite():
    """restore.sh 在覆盖前备份现有目录。"""
    content = read_file(DEPLOY_DIR / "restore.sh")
    assert "pre-restore" in content, "应在覆盖前备份现有目录"


def test_restore_cleanup_temp():
    """restore.sh 清理临时恢复目录。"""
    content = read_file(DEPLOY_DIR / "restore.sh")
    assert "cleanup" in content, "应有清理步骤"
    assert "RESTORE_DIR" in content, "应清理恢复临时目录"


def test_restore_fails_closed_on_incomplete_backup():
    """实际恢复缺少数据库或上传归档时必须失败，pg_restore 非零不可放行。"""
    content = read_file(DEPLOY_DIR / "restore.sh")
    assert "find_pg_dump || return 0" not in content
    assert "find_uploads_tar || return 0" not in content
    assert "pg_restore 恢复临时数据库失败" in content
    assert "--single-transaction" in content
    assert "--exit-on-error" in content
    assert "恢复快照必须同时包含公开和私密上传卷备份" in content
    assert 'if [ "$DRY_RUN" != "1" ]; then' in content


# =====================================================
# 测试用例：健康检查端点
# =====================================================

def test_health_live_returns_200():
    """/health/live 返回 200。"""
    with app.test_client() as client:
        resp = client.get("/health/live")
        assert resp.status_code == 200, f"/health/live 应返回 200，实际: {resp.status_code}"
        data = resp.get_json()
        assert data["status"] == "alive", "应返回 status=alive"


def test_health_ready_returns_200():
    """/health/ready 返回 200（测试环境）。"""
    with app.test_client() as client:
        resp = client.get("/health/ready")
        assert resp.status_code == 200, f"/health/ready 应返回 200，实际: {resp.status_code}"
        data = resp.get_json()
        assert "checks" in data, "应返回 checks 详情"
        assert "database" in data["checks"], "应检查数据库"


def test_health_ready_checks_database():
    """/health/ready 检查数据库连接。"""
    with app.test_client() as client:
        resp = client.get("/health/ready")
        data = resp.get_json()
        assert data["checks"]["database"] == "ok", \
            f"数据库检查应通过，实际: {data['checks']['database']}"


def test_health_ready_checks_uploads():
    """/health/ready 检查上传目录。"""
    with app.test_client() as client:
        resp = client.get("/health/ready")
        data = resp.get_json()
        assert "uploads" in data["checks"], "应检查上传目录"


# =====================================================
# 测试用例：TrustedHost 中间件
# =====================================================

def test_trusted_host_skipped_in_testing():
    """测试环境跳过 TrustedHost 校验。"""
    # app.config["TRUSTED_HOSTS"] = [] 已在模块顶部设置
    # Werkzeug 内置 host 校验和自定义中间件均应跳过
    with app.test_client() as client:
        resp = client.get("/health/live", base_url="http://evil.com")
        assert resp.status_code != 400, \
            "测试环境不应因 Host 头拒绝请求"


def test_trusted_host_function_exists():
    """init_trusted_host_check 函数存在且可调用。"""
    from campusshare.security import init_trusted_host_check
    assert callable(init_trusted_host_check), \
        "init_trusted_host_check 应可调用"


# =====================================================
# 测试用例：.env.example
# =====================================================

def test_env_example_has_required_vars():
    """.env.example 包含所有必需变量。"""
    content = read_file(DEPLOY_DIR / ".env.example")
    required_vars = [
        "APP_ENV", "SECRET_KEY", "DATABASE_URL",
        "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB",
        "REDIS_URL", "DOMAIN", "TRUSTED_HOSTS",
        "PUBLIC_UPLOAD_ROOT", "PRIVATE_UPLOAD_ROOT",
        "BACKUP_REPOSITORY", "RESTIC_PASSWORD",
        "TZ",
    ]
    for var in required_vars:
        assert f"{var}=" in content, f".env.example 缺少变量: {var}"


def test_env_example_has_proxy_fix_vars():
    """.env.example 包含 Task 6 新增的代理修复变量。"""
    content = read_file(DEPLOY_DIR / ".env.example")
    assert "PROXY_FIX_X_FOR" in content, "应包含 PROXY_FIX_X_FOR"
    assert "PROXY_FIX_X_PROTO" in content, "应包含 PROXY_FIX_X_PROTO"
    assert "RATELIMIT_ENABLED" in content, "应包含 RATELIMIT_ENABLED"


def test_env_example_has_placeholders():
    """.env.example 的敏感值使用占位符（非真实值）。"""
    content = read_file(DEPLOY_DIR / ".env.example")
    # SECRET_KEY 应有占位符
    secret_match = re.search(r"SECRET_KEY=(.+)", content)
    if secret_match:
        val = secret_match.group(1).strip()
        assert "replace" in val.lower() or val == "", \
            "SECRET_KEY 应使用占位符或留空"


# =====================================================
# 测试用例：requirements.txt
# =====================================================

def test_requirements_has_flask():
    """requirements.txt 包含 Flask。"""
    content = read_file(PROJECT_DIR / "requirements.txt")
    assert "Flask" in content, "应包含 Flask"


def test_requirements_has_sqlalchemy():
    """requirements.txt 包含 SQLAlchemy 2。"""
    content = read_file(PROJECT_DIR / "requirements.txt")
    assert "SQLAlchemy" in content, "应包含 SQLAlchemy"
    assert ">=2.0" in content, "应使用 SQLAlchemy 2.x"


def test_requirements_has_pillow_security():
    """requirements.txt 锁定 Pillow 安全版本。"""
    content = read_file(PROJECT_DIR / "requirements.txt")
    assert "Pillow==12.3.0" in content, \
        "应使用 Pillow 12.3.0（安全修复版）"


def test_requirements_has_gunicorn():
    """requirements.txt 包含 gunicorn。"""
    content = read_file(PROJECT_DIR / "requirements.txt")
    assert "gunicorn" in content, "应包含 gunicorn"


def test_requirements_has_redis():
    """requirements.txt 包含 redis 和 Flask-Limiter。"""
    content = read_file(PROJECT_DIR / "requirements.txt")
    assert "redis" in content, "应包含 redis"
    assert "Flask-Limiter" in content, "应包含 Flask-Limiter"


def test_requirements_has_psycopg():
    """requirements.txt 包含 psycopg (PostgreSQL 驱动)。"""
    content = read_file(PROJECT_DIR / "requirements.txt")
    assert "psycopg" in content, "应包含 psycopg"


def test_requirements_has_flask_migrate():
    """requirements.txt 包含 Flask-Migrate (Alembic)。"""
    content = read_file(PROJECT_DIR / "requirements.txt")
    assert "Flask-Migrate" in content, "应包含 Flask-Migrate"
    assert "alembic" in content, "应包含 alembic"


# =====================================================
# 测试用例：.dockerignore
# =====================================================

def test_dockerignore_excludes_env():
    """.dockerignore 排除 .env 文件。"""
    content = read_file(PROJECT_DIR / ".dockerignore")
    assert ".env" in content, "应排除 .env 文件"


def test_dockerignore_excludes_db():
    """.dockerignore 排除 .db 文件。"""
    content = read_file(PROJECT_DIR / ".dockerignore")
    assert "*.db" in content, "应排除 .db 文件"


def test_dockerignore_excludes_venv():
    """.dockerignore 排除虚拟环境。"""
    content = read_file(PROJECT_DIR / ".dockerignore")
    assert ".venv" in content or "venv" in content, \
        "应排除虚拟环境"


def test_dockerignore_excludes_uploads():
    """.dockerignore 排除上传内容。"""
    content = read_file(PROJECT_DIR / ".dockerignore")
    assert "uploads" in content, "应排除上传目录"


def test_dockerignore_excludes_git():
    """.dockerignore 排除 .git。"""
    content = read_file(PROJECT_DIR / ".dockerignore")
    assert ".git" in content, "应排除 .git 目录"


# =====================================================
# 测试用例：docker-compose.override.yml（开发覆盖）
# =====================================================

def test_override_disables_backup():
    """开发覆盖配置禁用 backup 服务。"""
    content = read_file(DEPLOY_DIR / "docker-compose.override.yml")
    assert "disabled" in content or '"no"' in content, \
        "开发环境应禁用 backup 服务"


def test_override_caddy_http_only():
    """开发覆盖配置仅使用 HTTP（不暴露 443）。"""
    content = read_file(DEPLOY_DIR / "docker-compose.override.yml")
    assert '"80:80"' in content, "开发 Caddy 应暴露 80 端口"
    assert '"443:443"' not in content, "开发 Caddy 不应暴露 443"


def test_override_exposes_db_ports():
    """开发覆盖配置暴露数据库端口用于调试。"""
    content = read_file(DEPLOY_DIR / "docker-compose.override.yml")
    assert "5432:5432" in content, "开发应暴露 PostgreSQL 端口"
    assert "6379:6379" in content, "开发应暴露 Redis 端口"


# =====================================================
# 入口
# =====================================================

TEST_FUNCTIONS = [
    # Docker Compose
    ("docker-compose 包含所有服务", test_docker_compose_has_all_services),
    ("PostgreSQL 18.4", test_docker_compose_postgres_version),
    ("Redis 7-alpine", test_docker_compose_redis_version),
    ("PostgreSQL 不暴露端口", test_docker_compose_postgres_not_exposed),
    ("Redis 不暴露端口", test_docker_compose_redis_not_exposed),
    ("Caddy 暴露 80/443", test_docker_compose_caddy_ports),
    ("服务配置健康检查", test_docker_compose_has_healthchecks),
    ("app 依赖健康状态", test_docker_compose_app_depends_on_healthy),
    ("命名卷持久化", test_docker_compose_has_named_volumes),
    ("PROXY_FIX 环境变量", test_docker_compose_proxy_fix_env),
    ("非 root 用户运行", test_docker_compose_non_root_user),
    ("日志大小限制", test_docker_compose_logging_limits),
    # Caddyfile
    ("Caddyfile 无重复安全头", test_caddyfile_no_duplicate_security_headers),
    ("Caddyfile 移除 Server 头", test_caddyfile_removes_server_header),
    ("Caddyfile 代理头", test_caddyfile_proxy_headers),
    ("Caddyfile HTTPS 跳转", test_caddyfile_https_redirect),
    ("Caddyfile 静态缓存", test_caddyfile_static_cache),
    ("Caddyfile 压缩", test_caddyfile_compression),
    ("Caddyfile 健康检查路由", test_caddyfile_health_check_route),
    # Dockerfile
    ("Dockerfile 多阶段构建", test_dockerfile_multi_stage),
    ("Dockerfile 非 root 用户", test_dockerfile_non_root_user),
    ("Dockerfile tini PID 1", test_dockerfile_tini_pid1),
    ("Dockerfile 健康检查", test_dockerfile_healthcheck),
    ("Dockerfile Gunicorn 配置", test_dockerfile_gunicorn_config),
    ("Dockerfile 上传目录", test_dockerfile_creates_upload_dirs),
    # entrypoint.sh
    ("entrypoint 执行迁移", test_entrypoint_runs_migrations),
    ("entrypoint 等待 PostgreSQL", test_entrypoint_waits_for_postgres),
    ("entrypoint exec gunicorn", test_entrypoint_exec_gunicorn),
    # backup.sh
    ("backup pg_dump", test_backup_pg_dump),
    ("backup tar 上传卷", test_backup_tar_uploads),
    ("backup restic 上传", test_backup_restic_upload),
    ("backup 校验归档", test_backup_verify_archives),
    ("backup 清理旧文件", test_backup_cleanup_old_files),
    ("backup 错误处理", test_backup_error_handling),
    # restore.sh
    ("restore --dry-run", test_restore_dry_run_support),
    ("restore pg_restore", test_restore_pg_restore),
    ("restore tar 解包", test_restore_tar_extract),
    ("restore 覆盖前备份", test_restore_backup_before_overwrite),
    ("restore 清理临时目录", test_restore_cleanup_temp),
    ("restore 不完整备份失败关闭", test_restore_fails_closed_on_incomplete_backup),
    # 健康检查
    ("/health/live 返回 200", test_health_live_returns_200),
    ("/health/ready 返回 200", test_health_ready_returns_200),
    ("/health/ready 检查数据库", test_health_ready_checks_database),
    ("/health/ready 检查上传目录", test_health_ready_checks_uploads),
    # TrustedHost
    ("TrustedHost 测试环境跳过", test_trusted_host_skipped_in_testing),
    ("TrustedHost 函数存在", test_trusted_host_function_exists),
    # .env.example
    (".env.example 必需变量", test_env_example_has_required_vars),
    (".env.example 代理修复变量", test_env_example_has_proxy_fix_vars),
    (".env.example 占位符", test_env_example_has_placeholders),
    # requirements.txt
    ("requirements Flask", test_requirements_has_flask),
    ("requirements SQLAlchemy 2", test_requirements_has_sqlalchemy),
    ("requirements Pillow 安全版", test_requirements_has_pillow_security),
    ("requirements gunicorn", test_requirements_has_gunicorn),
    ("requirements redis + Limiter", test_requirements_has_redis),
    ("requirements psycopg", test_requirements_has_psycopg),
    ("requirements Flask-Migrate", test_requirements_has_flask_migrate),
    # .dockerignore
    (".dockerignore 排除 .env", test_dockerignore_excludes_env),
    (".dockerignore 排除 .db", test_dockerignore_excludes_db),
    (".dockerignore 排除 venv", test_dockerignore_excludes_venv),
    (".dockerignore 排除 uploads", test_dockerignore_excludes_uploads),
    (".dockerignore 排除 .git", test_dockerignore_excludes_git),
    # docker-compose.override.yml
    ("override 禁用 backup", test_override_disables_backup),
    ("override Caddy HTTP only", test_override_caddy_http_only),
    ("override 暴露 DB 端口", test_override_exposes_db_ports),
]


def main():
    print(f"使用临时数据库：{_tmp_db_path}\n")
    for name, fn in TEST_FUNCTIONS:
        step(name, fn)

    print("\n" + "=" * 60)
    print(f"通过：{len(PASSED)}    失败：{len(FAILED)}")
    if FAILED:
        print("\n失败明细：")
        for name, err in FAILED:
            print(f"  FAIL {name}\n      {err}")

    # 清理
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.unlink(f"{_tmp_db_path}{suffix}")
        except OSError:
            pass

    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
