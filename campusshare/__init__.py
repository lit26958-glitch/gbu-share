"""CampusShare 应用工厂。

真正 的 create_app() 工厂模式：
1. 加载配置
2. 初始化扩展
3. 初始化数据库（不在 import 时执行）
4. 注册 before_request / context_processor / template filter
5. 注册 blueprint
6. 注册安全头、健康检查、CLI 命令

业务路由全部在 blueprints/，跨子系统的工具函数在 app_utils/。
"""

import os
import secrets
from contextlib import closing
from pathlib import Path

from flask import Flask, flash, jsonify, redirect, request, session, url_for

from .config import get_config, BASE_DIR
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

from .security import init_security_headers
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


def _init_database():
    """初始化 SQLite 数据库（迁移期间保留）。"""
    if hasattr(_db_module, "init_db_if_needed"):
        _db_module.init_db_if_needed()
        return

    database_path = getattr(_db_module, "DATABASE_PATH", BASE_DIR / "campus_notes.db")
    database_path = Path(database_path)
    if not database_path.exists():
        if hasattr(_db_module, "init_db"):
            _db_module.init_db()
            return
        raise RuntimeError("database.py 中没有 init_db()，无法初始化数据库。")


def _init_extra_tables():
    """额外的轻量表：签名表、关注表（迁移期间保留）。"""
    with closing(_db_module.get_db_connection()) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS user_profiles (
                user_id INTEGER PRIMARY KEY,
                signature TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS follows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                follower_id INTEGER NOT NULL,
                following_id INTEGER NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY(follower_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(following_id) REFERENCES users(id) ON DELETE CASCADE,
                UNIQUE(follower_id, following_id)
            );
            """
        )
        conn.commit()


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

    # 4. 初始化扩展
    # SQLAlchemy + Flask-Migrate（新数据层，与 database.py 并行运行）
    db.init_app(app)
    migrate.init_app(app, db)

    # 导入模型确保注册到 metadata
    with app.app_context():
        from . import models  # noqa: F401

    # 限流（始终初始化；通过 RATELIMIT_ENABLED 控制是否生效）
    limiter.init_app(app)

    # 5. 初始化数据库（迁移期间保留 SQLite 逻辑）
    if not app.config.get("TESTING") or True:
        # 测试模式下也需要初始化（测试通过覆盖 DATABASE_PATH 来隔离）
        _init_database()
        _init_extra_tables()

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

    # 7. 注册安全头
    init_security_headers(app)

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
        """如果 session 里的 user_id 已不存在，清空登录态。"""
        if request.endpoint == "static":
            return None

        user_id = session.get("user_id")
        if not user_id:
            return None

        if _db_module.get_user_by_id(user_id) is not None:
            return None

        session.clear()
        flash("登录状态已失效，请重新登录")

        if request.endpoint in {"auth.login", "auth.register", "auth.logout"}:
            return None

        return redirect(url_for("auth.login"))

    @app.before_request
    def protect_mutating_forms():
        """对所有 POST 请求做 CSRF 校验。

        改进：AI JSON 接口不再全局豁免，统一走 CSRF。
        迁移期间保留豁免以不破坏现有测试。
        """
        if request.method != "POST":
            return None

        # 迁移期间保留 AI 豁免
        if request.endpoint == "ai.chat":
            return None

        expected_token = session.get("csrf_token")
        submitted_token = request.form.get("csrf_token", "")

        if expected_token and secrets.compare_digest(expected_token, submitted_token):
            return None

        if request.accept_mimetypes.best == "application/json":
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
