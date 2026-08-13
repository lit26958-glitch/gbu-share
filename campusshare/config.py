"""CampusShare 配置对象。

按环境分离配置，敏感值从环境变量注入，不进入仓库。
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _env_bool(name, default=False):
    """读取布尔环境变量。"""
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def normalize_sqlalchemy_database_url(url: str) -> str:
    """Convert a standard PostgreSQL DSN to SQLAlchemy's psycopg driver URL."""
    value = str(url or "").strip()
    if value.startswith("postgresql://"):
        return "postgresql+psycopg://" + value[len("postgresql://"):]
    if value.startswith("postgres://"):
        return "postgresql+psycopg://" + value[len("postgres://"):]
    return value


class Config:
    """基础配置，被各环境继承。"""

    # --- 应用 ---
    APP_ENV = os.environ.get("APP_ENV", "development")
    SECRET_KEY = os.environ.get("SECRET_KEY", "")
    DEBUG = _env_bool("DEBUG", False)
    TESTING = False

    # --- 数据库 ---
    # 默认 SQLite（开发/测试），生产通过 DATABASE_URL 注入 PostgreSQL 连接串
    DATABASE_URL = os.environ.get(
        "DATABASE_URL",
        f"sqlite:///{BASE_DIR / 'campus_notes.db'}",
    )
    SQLALCHEMY_DATABASE_URI = normalize_sqlalchemy_database_url(DATABASE_URL)
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 300,
    }

    # --- Redis（共享限流与缓存） ---
    REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

    # --- 上传 ---
    # 公开上传根目录：帖子图片、公告图片、头像、背景图
    # 开发默认在 static/uploads/ 下，由 Flask static 直接服务
    PUBLIC_UPLOAD_ROOT = os.environ.get(
        "PUBLIC_UPLOAD_ROOT",
        str(BASE_DIR / "static" / "uploads"),
    )
    # 私密上传根目录：评论图片、附件
    # 不在 static 下，必须经过鉴权路由才能访问
    PRIVATE_UPLOAD_ROOT = os.environ.get(
        "PRIVATE_UPLOAD_ROOT",
        str(BASE_DIR / "private"),
    )
    MAX_CONTENT_LENGTH = 32 * 1024 * 1024  # 32 MB
    MAX_FORM_MEMORY_SIZE = 2 * 1024 * 1024  # 2 MB（背景裁剪 Base64）

    # --- 安全 ---
    PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "http://localhost:5000")
    TRUSTED_HOSTS = [
        h.strip()
        for h in os.environ.get("TRUSTED_HOSTS", "localhost,127.0.0.1").split(",")
        if h.strip()
    ]
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SECURE = False  # 生产覆盖为 True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = 86400 * 7  # 7 天
    WTF_CSRF_TIME_LIMIT = None  # CSRF token 不过期（session 生命周期内有效）

    # --- AI（首发默认关闭） ---
    AI_ENABLED = _env_bool("AI_ENABLED", False)
    DEEPSEEK_API_BASE = os.environ.get("DEEPSEEK_API_BASE", "")
    DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
    DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "dsflash")
    AI_REQUEST_TIMEOUT = int(os.environ.get("AI_REQUEST_TIMEOUT", "20"))
    AI_RATE_LIMIT_SECONDS = int(os.environ.get("AI_RATE_LIMIT_SECONDS", "3"))
    AI_RATE_LIMIT_PER_MINUTE = int(os.environ.get("AI_RATE_LIMIT_PER_MINUTE", "12"))
    AI_MAX_MESSAGE_LENGTH = int(os.environ.get("AI_MAX_MESSAGE_LENGTH", "800"))

    # --- 限流 ---
    # 默认内存存储；生产通过 RATELIMIT_STORAGE_URI 配置 Redis
    RATELIMIT_STORAGE_URI = "memory://"
    RATELIMIT_HEADERS_ENABLED = True
    RATELIMIT_ENABLED = _env_bool("RATELIMIT_ENABLED", True)

    # --- 注册策略 ---
    # development/testing 默认保持开放，生产环境由 ProductionConfig 默认收紧。
    REGISTRATION_MODE = os.environ.get("REGISTRATION_MODE", "open").strip().lower()

    # --- 反向代理 ---
    # Caddy 传递 X-Forwarded-For / X-Forwarded-Proto / X-Real-IP；
    # ProxyFix x_for=1 表示信任最后一跳（Caddy），忽略客户端伪造的追加值。
    PROXY_FIX_X_FOR = int(os.environ.get("PROXY_FIX_X_FOR", "1"))
    PROXY_FIX_X_PROTO = int(os.environ.get("PROXY_FIX_X_PROTO", "1"))
    PROXY_FIX_X_HOST = int(os.environ.get("PROXY_FIX_X_HOST", "0"))
    PROXY_FIX_X_PREFIX = int(os.environ.get("PROXY_FIX_X_PREFIX", "0"))

    # --- 备份 ---
    BACKUP_PG_HOST = os.environ.get("BACKUP_PG_HOST", "postgres")
    BACKUP_PG_USER = os.environ.get("BACKUP_PG_USER", "campusshare")
    BACKUP_PG_DB = os.environ.get("BACKUP_PG_DB", "campusshare")
    BACKUP_REPOSITORY = os.environ.get("BACKUP_REPOSITORY", "")
    BACKUP_RETENTION_HOURLY = 28
    BACKUP_RETENTION_DAILY = 14
    BACKUP_RETENTION_WEEKLY = 8

    # --- 图片安全 ---
    IMAGE_MAX_PIXELS = 50_000_000  # 50 MP 上限
    IMAGE_MAX_DIMENSION = 8000  # 单边最大像素


class DevelopmentConfig(Config):
    """本地开发配置。"""

    DEBUG = _env_bool("DEBUG", True)
    SECRET_KEY = os.environ.get("SECRET_KEY", "campus_share_dev_secret_key")
    SESSION_COOKIE_SECURE = False
    RATELIMIT_ENABLED = _env_bool("RATELIMIT_ENABLED", False)  # 开发默认禁用


class ProductionConfig(Config):
    """生产配置。"""

    DEBUG = False
    TESTING = False
    SESSION_COOKIE_SECURE = True  # HTTPS 下必须
    RATELIMIT_ENABLED = True
    RATELIMIT_STORAGE_URI = os.environ.get("REDIS_URL", "redis://redis:6379/0")
    REGISTRATION_MODE = os.environ.get(
        "REGISTRATION_MODE", "invite_only"
    ).strip().lower()

    # 生产必须显式设置 SECRET_KEY，且必须是非空字符串
    @property
    def SECRET_KEY(self):  # noqa: N802
        key = os.environ.get("SECRET_KEY", "").strip()
        if not key:
            raise RuntimeError(
                "生产环境缺少 SECRET_KEY。请通过环境变量注入随机密钥。"
            )
        if not isinstance(key, str):
            raise RuntimeError(
                "生产环境 SECRET_KEY 必须是字符串类型。"
            )
        return key


class TestingConfig(Config):
    """测试配置。"""

    TESTING = True
    DEBUG = False
    SECRET_KEY = "test-secret-key-only-for-testing"
    # 如果未通过环境变量指定，使用内存数据库
    DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite://")
    SQLALCHEMY_DATABASE_URI = normalize_sqlalchemy_database_url(DATABASE_URL)
    AI_ENABLED = False
    WTF_CSRF_ENABLED = False
    RATELIMIT_ENABLED = False
    REGISTRATION_MODE = os.environ.get("REGISTRATION_MODE", "open").strip().lower()


_CONFIG_MAP = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}


def get_config(env=None):
    """根据 APP_ENV 返回对应配置实例。"""
    if env is None:
        env = os.environ.get("APP_ENV", "development")
    config_class = _CONFIG_MAP.get(env, DevelopmentConfig)
    return config_class()
