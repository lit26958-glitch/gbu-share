"""blueprints 子包：把路由按业务子系统拆成独立模块。

每个模块在文件顶部定义一个 Blueprint 实例（bp = Blueprint("auth", __name__)），
路由用 @bp.route 装饰；endpoint 完整名为 "<bp_name>.<function_name>"。

注册都集中在 register_all(app) 里，方便 app.py 一次性把它们挂到 Flask 应用上。

注册顺序原则：先注册依赖少的（auth/core），后注册依赖多的（posts/admin/ai），
方便万一某个 bp 注册失败时排查顺序问题。
"""

from .admin import bp as admin_bp
from .ai import bp as ai_bp
from .announcements import bp as announcements_bp
from .auth import bp as auth_bp
from .core import bp as core_bp
from .media import bp as media_bp
from .posts import bp as posts_bp
from .tree_hole import bp as tree_hole_bp
from .users import bp as users_bp


def register_all(app):
    """把所有 blueprint 注册到 Flask 应用。

    新增 blueprint 时在这里 import + register 一次即可。
    """

    app.register_blueprint(auth_bp)
    app.register_blueprint(core_bp)
    app.register_blueprint(users_bp)
    app.register_blueprint(announcements_bp)
    app.register_blueprint(posts_bp)
    app.register_blueprint(tree_hole_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(ai_bp)
    app.register_blueprint(media_bp)
