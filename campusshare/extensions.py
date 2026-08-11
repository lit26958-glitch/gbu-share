"""Flask 扩展实例。

扩展在这里实例化但不绑定到具体 app，由 create_app() 调用 init_app 绑定。
"""

from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

# SQLAlchemy 2 风格
db = SQLAlchemy()

# Alembic 迁移
migrate = Migrate()

# 共享限流
# 默认使用内存存储（开发/测试）；生产通过 RATELIMIT_STORAGE_URI 配置 Redis
limiter = Limiter(
    key_func=get_remote_address,
    default_limits=[],
    storage_uri="memory://",
)
