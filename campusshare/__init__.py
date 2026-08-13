"""CampusShare 应用工厂。

create_app() 工厂模式：
1. 加载配置
2. 初始化扩展（SQLAlchemy、Alembic、limiter）
3. 注册 before_request / context_processor / template filter
4. 注册 blueprint
5. 注册安全头、健康检查、CLI 命令

数据库结构由 Alembic 迁移管理，create_app() 不自动建表或改表。
SQLite PRAGMA 仅在 SQLite 连接上执行。

业务路由全部在 blueprints/，跨子系统的工具函数在 app_utils/。
"""

import os
import secrets
from pathlib import Path

from flask import Flask, flash, jsonify, redirect, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import get_config, BASE_DIR, normalize_sqlalchemy_database_url
from .extensions import db, migrate, limiter

# 延迟导入：以下模块在 create_app 内部导入，避免 import 时副作用
import database as _db_module  # noqa: E402

from app_utils.back_link import inject_back_link  # noqa: E402
from app_utils.constants import (  # noqa: E402
    ANNOUNCEMENT_IMAGE_UPLOAD_DIR,
    COMMENT_IMAGE_UPLOAD_DIR,
    POST_ATTACHMENT_UPLOAD_DIR,
    POST_IMAGE_UPLOAD_DIR,
    POST_TAGS,
    USER_AVATAR_UPLOAD_DIR,
    USER_BACKGROUND_UPLOAD_DIR,
)
from app_utils.csrf import csrf_field, get_csrf_token  # noqa: E402
from app_utils.avatars import avatar_url  # noqa: E402
from app_utils.greetings import build_user_greeting  # noqa: E402
from app_utils.markdown import render_markdown  # noqa: E402
from app_utils.tags import get_topic_meta, split_post_images, split_post_tags  # noqa: E402
from app_utils.time_text import relative_time  # noqa: E402

from .security import init_security_headers, init_trusted_host_check, inject_nonce_to_templates
from .health import register_health_checks
from .cli import register_cli_commands


def _load_local_env(env_path):
    """从 .env 文件加载配置，不覆盖已有环境变量。"""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def create_app(config_name=None):
    """应用工厂入口。

    Args:
        config_name: 配置名（development / production / testing），
                     默认从 APP_ENV 环境变量读取。
    """
    # 1. 加载 .env
    _load_local_env(BASE_DIR / ".env")

    # 2. 创建 Flask app
    # 模板和静态文件在项目根目录，不在 campusshare 包目录内
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )

    # 3. 加载配置
    config_class = get_config(config_name)
    app.config.from_object(config_class)

    # 如果 SECRET_KEY 未设置且非生产，用开发默认值
    if not app.config.get("SECRET_KEY"):
        if app.config.get("DEBUG") or app.config.get("TESTING"):
            app.config["SECRET_KEY"] = "campus_share_dev_secret_key"
        else:
            raise RuntimeError(
                "缺少 SECRET_KEY。请在 .env 或环境变量中设置随机 SECRET_KEY。"
            )

    app.config.setdefault("JSON_AS_ASCII", False)

    # 测试/开发环境禁用 Host 头校验
    # Werkzeug 内置的 request.host 校验使用 app.config['TRUSTED_HOSTS']，
    # 非空列表时会拒绝不在列表中的 Host。测试和开发环境需要禁用此行为。
    if app.config.get("TESTING") or app.config.get("DEBUG"):
        app.config["TRUSTED_HOSTS"] = []

    # 4a. 反向代理修复：让 request.remote_addr / url_for 正确反映客户端真实信息
    # Caddy 传递 X-Forwarded-For / X-Forwarded-Proto，ProxyFix 解析这些头。
    # x_for=1 仅信任最后一跳，防止客户端伪造 X-Forwarded-For 链。
    app.wsgi_app = ProxyFix(
        app.wsgi_app,
        x_for=app.config.get("PROXY_FIX_X_FOR", 1),
        x_proto=app.config.get("PROXY_FIX_X_PROTO", 1),
        x_host=app.config.get("PROXY_FIX_X_HOST", 0),
        x_prefix=app.config.get("PROXY_FIX_X_PREFIX", 0),
    )

    # 4. 初始化扩展
    # 始终从环境变量同步 SQLAlchemy URI，确保 create_app() 调用时生效
    # （config 类属性在 import 时求值，后续修改 env 不会自动更新）
    db_url = os.environ.get("DATABASE_URL")
    if db_url:
        app.config["SQLALCHEMY_DATABASE_URI"] = normalize_sqlalchemy_database_url(
            db_url
        )
    else:
        _db_path = getattr(_db_module, "DATABASE_PATH", BASE_DIR / "campus_notes.db")
        app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{_db_path}"

    db.init_app(app)
    migrate.init_app(app, db)

    # 导入模型确保注册到 metadata（Alembic autogenerate 需要）
    with app.app_context():
        from . import models  # noqa: F401

        # SQLite PRAGMA：通过 SQLAlchemy 事件监听器在每个新 DBAPI 连接上执行。
        # 必须用 event.listens_for("connect") 而非一次性 connect()，
        # 因为连接池中的后续连接不会继承第一个连接的 PRAGMA 设置。
        # foreign_keys = ON 确保外键约束在 SQLite 中生效（默认关闭）。
        db_uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
        if db_uri.startswith("sqlite"):
            from sqlalchemy import event

            @event.listens_for(db.engine, "connect")
            def _set_sqlite_pragmas(dbapi_connection, connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA journal_mode = WAL")
                cursor.execute("PRAGMA synchronous = NORMAL")
                cursor.execute("PRAGMA foreign_keys = ON")
                cursor.execute("PRAGMA busy_timeout = 5000")
                cursor.close()

    # 注册 Flask app 引用到 database 模块，使服务层函数在请求外也可调用
    if hasattr(_db_module, "_set_flask_app"):
        _db_module._set_flask_app(app)

    # 限流（始终初始化；通过 RATELIMIT_ENABLED 控制是否生效）
    limiter.init_app(app)

    # 6. 创建上传目录
    for upload_dir in (
        POST_IMAGE_UPLOAD_DIR,
        POST_ATTACHMENT_UPLOAD_DIR,
        ANNOUNCEMENT_IMAGE_UPLOAD_DIR,
        COMMENT_IMAGE_UPLOAD_DIR,
        USER_AVATAR_UPLOAD_DIR,
        USER_BACKGROUND_UPLOAD_DIR,
    ):
        upload_dir.mkdir(parents=True, exist_ok=True)

    # 7. 注册安全头 + TrustedHost 校验
    init_security_headers(app)
    init_trusted_host_check(app)
    inject_nonce_to_templates(app)

    # 8. 注册 before_request 钩子
    _register_before_request_hooks(app)

    # 9. 注册 context processor
    _register_context_processors(app)

    # 10. 注册 template filter
    _register_template_filters(app)

    # 11. 注册 blueprint
    from blueprints import register_all as _register_blueprints
    _register_blueprints(app)

    # 12. 注册健康检查
    register_health_checks(app)

    # 13. 注册 CLI 命令
    register_cli_commands(app)

    return app


def _register_before_request_hooks(app):
    """注册请求前钩子：会话校验 + CSRF 保护。"""

    @app.before_request
    def ensure_session_user_exists():
        """如果 session 里的 user_id 已不存在或已封禁，清空登录态。"""
        if request.endpoint == "static":
            return None

        user_id = session.get("user_id")
        if not user_id:
            return None

        user = _db_module.get_user_by_id(user_id)
        if user is None:
            session.clear()
            flash("登录状态已失效，请重新登录")
            if request.endpoint in {"auth.login", "auth.register", "auth.logout"}:
                return None
            return redirect(url_for("auth.login"))

        # 封禁用户：已登录的下一次请求立即失效
        if _db_module.is_user_banned(user_id):
            session.clear()
            flash("该账号已被封禁，请联系管理员")
            if request.endpoint in {"auth.login", "auth.register", "auth.logout"}:
                return None
            return redirect(url_for("auth.login"))

        return None

    @app.before_request
    def protect_mutating_forms():
        """对所有 POST 请求做 CSRF 校验。

        支持两种令牌提交方式：
        - HTML 表单：表单字段 csrf_token（隐藏 input）
        - JSON API：请求头 X-CSRF-Token（适用于 fetch / XMLHttpRequest）

        令牌来源统一为 session["csrf_token"]，由 app_utils.csrf.get_csrf_token() 生成。
        """
        if request.method != "POST":
            return None

        expected_token = session.get("csrf_token")

        # 优先从表单字段读取，其次从 X-CSRF-Token 请求头读取（JSON API）
        submitted_token = request.form.get("csrf_token", "")
        if not submitted_token:
            submitted_token = request.headers.get("X-CSRF-Token", "")

        if expected_token and secrets.compare_digest(expected_token, submitted_token):
            return None

        if request.accept_mimetypes.best == "application/json" or \
           request.content_type == "application/json":
            return jsonify({"ok": False, "error": "页面安全令牌失效，请刷新后重试"}), 400

        flash("页面安全令牌失效，请刷新后重试")
        return redirect(request.referrer or url_for("core.index"))


def _register_context_processors(app):
    """注册模板上下文处理器。"""

    @app.context_processor
    def inject_sidebar_topics():
        current_user_id = session.get("user_id")
        current_is_admin = _db_module.is_admin(current_user_id)

        return {
            "sidebar_topics": POST_TAGS,
            "sidebar_nav_items": [get_topic_meta(tag) for tag in POST_TAGS],
            "unread_notification_count": _db_module.get_unread_notification_count(current_user_id),
            "current_user_admin_global": current_is_admin,
            "pending_report_count": _db_module.count_pending_reports() if current_is_admin else 0,
            "csrf_token": get_csrf_token(),
            "csrf_field": csrf_field,
            "avatar_url": avatar_url,
            "user_greeting": build_user_greeting(),
        }

    app.context_processor(inject_back_link)


def _register_template_filters(app):
    """注册模板过滤器。"""
    app.add_template_filter(relative_time, "relative_time")
    app.add_template_filter(render_markdown, "render_markdown")
    app.add_template_filter(split_post_tags, "split_post_tags")
    app.add_template_filter(split_post_images, "split_post_images")

    @app.template_filter("basename")
    def _basename(path):
        """提取路径中的文件名部分，用于评论图片 media 路由。"""
        return Path(str(path or "")).name
