"""CampusShare 校园分享平台 —— Flask 应用入口。

本文件是 create_app 风格的薄壳，只做：
1. 启动期初始化（.env 加载、SECRET_KEY 校验、数据库初始化、扩展表）
2. Flask app 实例化 + 配置
3. 上传目录创建
4. 全局 before_request / context_processor / template filter
5. 注册所有 blueprint
6. __main__ 启动

业务路由全部在 ``blueprints/``，跨子系统的工具函数和常量在 ``app_utils/``。
新增功能时不要往这里塞代码 —— 路由进对应 blueprint，工具函数进 app_utils。
"""

import os
import secrets
from contextlib import closing
from pathlib import Path

from flask import Flask, flash, jsonify, redirect, request, session, url_for

import database as db

from app_utils.back_link import BACK_LINK_DEFAULTS, inject_back_link  # noqa: F401  (BACK_LINK_DEFAULTS re-exported for tests / debug)
from app_utils.constants import (
    ANNOUNCEMENT_IMAGE_UPLOAD_DIR,
    COMMENT_IMAGE_UPLOAD_DIR,
    POST_ATTACHMENT_UPLOAD_DIR,
    POST_IMAGE_UPLOAD_DIR,
    POST_TAGS,
    USER_AVATAR_UPLOAD_DIR,
    USER_BACKGROUND_UPLOAD_DIR,
)
from app_utils.csrf import csrf_field, get_csrf_token
from app_utils.avatars import avatar_url
from app_utils.greetings import build_user_greeting
from app_utils.markdown import render_markdown
from app_utils.tags import get_topic_meta, split_post_images, split_post_tags
from app_utils.time_text import relative_time


BASE_DIR = Path(__file__).resolve().parent


# =====================================================
# 启动期：环境变量 / SECRET_KEY / 数据库
# =====================================================

def load_local_env(env_path):
    """从项目根目录的 .env 文件加载配置，但不覆盖已有环境变量。

    这样让本地开发只要丢一份 .env 就够了，生产仍可通过真实环境变量注入。
    """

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


load_local_env(BASE_DIR / ".env")


def env_flag(name, default=False):
    """读取布尔环境变量，支持 1/true/yes/on。"""

    value = os.environ.get(name)

    if value is None:
        return default

    return value.strip().lower() in {"1", "true", "yes", "on"}


APP_DEBUG = env_flag("DEBUG", False)
APP_PORT = int(os.environ.get("PORT", "5000"))
DEFAULT_SECRET_KEY = "campus_share_dev_secret_key"


def get_configured_secret_key():
    """读取并校验 Flask SECRET_KEY，拒绝在生产用默认值。"""

    secret_key = os.environ.get("SECRET_KEY", "").strip()

    if not secret_key:
        if APP_DEBUG:
            return DEFAULT_SECRET_KEY

        raise RuntimeError(
            "缺少 SECRET_KEY。请在项目根目录 .env 中设置随机 SECRET_KEY 后再启动。"
        )

    if secret_key == DEFAULT_SECRET_KEY and not APP_DEBUG:
        raise RuntimeError(
            "SECRET_KEY 不能使用默认开发值。请在 .env 中改成随机字符串。"
        )

    return secret_key


def safe_init_database():
    """初始化数据库；尊重 database.py 提供的 idempotent 入口。"""

    # 情况 1：数据库模块自带补丁式初始化，直接调用
    if hasattr(db, "init_db_if_needed"):
        db.init_db_if_needed()
        return

    # 情况 2：只有破坏性的 init_db()，仅在数据库文件不存在时才用
    database_path = getattr(
        db,
        "DATABASE_PATH",
        BASE_DIR / "campus_notes.db",
    )
    database_path = Path(database_path)

    if not database_path.exists():
        if hasattr(db, "init_db"):
            db.init_db()
            return

        raise RuntimeError("database.py 中没有 init_db()，无法初始化数据库。")


def init_extra_tables():
    """额外的轻量表：签名表、关注表。"""

    with closing(db.get_db_connection()) as conn:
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


safe_init_database()
init_extra_tables()


# =====================================================
# Flask app 实例化 + 上传目录
# =====================================================

app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = get_configured_secret_key()
app.config["JSON_AS_ASCII"] = False
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024
# The fixed background crop is submitted as Base64 in a multipart text field.
# Flask 3.1 defaults MAX_FORM_MEMORY_SIZE to 500_000 bytes, which can reject
# a 900x320 PNG crop before the route runs. The fixed canvas stays below 2 MiB.
app.config["MAX_FORM_MEMORY_SIZE"] = 2 * 1024 * 1024


for upload_dir in (
    POST_IMAGE_UPLOAD_DIR,
    POST_ATTACHMENT_UPLOAD_DIR,
    ANNOUNCEMENT_IMAGE_UPLOAD_DIR,
    COMMENT_IMAGE_UPLOAD_DIR,
    USER_AVATAR_UPLOAD_DIR,
    USER_BACKGROUND_UPLOAD_DIR,
):
    upload_dir.mkdir(parents=True, exist_ok=True)


# =====================================================
# 全局钩子：会话校验 + CSRF 保护
# =====================================================

@app.before_request
def ensure_session_user_exists():
    """如果 session 里的 user_id 已经在数据库里找不到，清空登录态。

    数据库重建或测试清空用户表后，浏览器 cookie 里可能还保存着旧 user_id；
    不处理就会让发帖/评论等写入操作因外键找不到用户报 500。
    """

    if request.endpoint == "static":
        return None

    user_id = session.get("user_id")

    if not user_id:
        return None

    if db.get_user_by_id(user_id) is not None:
        return None

    session.clear()
    flash("登录状态已失效，请重新登录")

    if request.endpoint in {"auth.login", "auth.register", "auth.logout"}:
        return None

    return redirect(url_for("auth.login"))


@app.before_request
def protect_mutating_forms():
    """对所有 POST 请求做 CSRF 校验；AI 接口走自己的鉴权所以豁免。"""

    if request.method != "POST" or request.endpoint == "ai.chat":
        return None

    expected_token = session.get("csrf_token")
    submitted_token = request.form.get("csrf_token", "")

    if expected_token and secrets.compare_digest(expected_token, submitted_token):
        return None

    if request.accept_mimetypes.best == "application/json":
        return jsonify({"ok": False, "error": "页面安全令牌失效，请刷新后重试"}), 400

    flash("页面安全令牌失效，请刷新后重试")
    return redirect(request.referrer or url_for("core.index"))


# =====================================================
# 模板上下文 + 过滤器
# =====================================================

@app.context_processor
def inject_sidebar_topics():
    """所有模板共享同一份专题列表 + 全局状态（未读数、CSRF、问候语等）。"""

    current_user_id = session.get("user_id")
    current_is_admin = db.is_admin(current_user_id)

    return {
        "sidebar_topics": POST_TAGS,
        "sidebar_nav_items": [get_topic_meta(tag) for tag in POST_TAGS],
        "unread_notification_count": db.get_unread_notification_count(current_user_id),
        "current_user_admin_global": current_is_admin,
        "pending_report_count": db.count_pending_reports() if current_is_admin else 0,
        "csrf_token": get_csrf_token(),
        "csrf_field": csrf_field,
        "avatar_url": avatar_url,
        "user_greeting": build_user_greeting(),
    }


app.context_processor(inject_back_link)


app.add_template_filter(relative_time, "relative_time")
app.add_template_filter(render_markdown, "render_markdown")
app.add_template_filter(split_post_tags, "split_post_tags")
app.add_template_filter(split_post_images, "split_post_images")


# =====================================================
# 注册 blueprint
# =====================================================
# 路由按业务子系统拆到 blueprints/，这里一次性挂到 app 上。
# 必须在 before_request / context_processor 已挂之后再注册，
# 让 blueprint 内部 url_for 能正确解析全局 endpoint。

from blueprints import register_all as _register_blueprints  # noqa: E402

_register_blueprints(app)


# =====================================================
# 启动
# =====================================================

if __name__ == "__main__":
    print("=" * 60)
    print("CampusShare 校园分享平台")
    print("访问地址：http://localhost:5000")
    print("=" * 60)

    app.run(
        host="0.0.0.0",
        port=APP_PORT,
        debug=APP_DEBUG,
        load_dotenv=False,
    )
