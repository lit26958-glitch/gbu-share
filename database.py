"""
Database helpers for the CampusShare Flask app.

This module provides backward-compatible delegation to the service layer
(campusshare/services/). All business logic has been migrated to domain
services; this module re-exports them with app-context management.

``get_db_connection()`` is retained solely for test fixtures that
insert raw rows directly. All application code (blueprints, app_utils,
CLI, seed scripts) now goes through the service layer via the
delegation functions below.
Database schema is managed by SQLAlchemy ORM models and Alembic migrations.
"""

import json
import os
import hashlib
import hmac
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

try:
    from werkzeug.security import check_password_hash as _werkzeug_check_password_hash
    from werkzeug.security import generate_password_hash as _werkzeug_generate_password_hash
except ModuleNotFoundError:
    _werkzeug_check_password_hash = None
    _werkzeug_generate_password_hash = None


BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "campus_notes.db"

STUDENT_NO_MIN = 25100001
STUDENT_NO_MAX = 25100090
# 25100081–25100085：站点管理员（admin）
# 25100086–25100090：树洞管理员（对外统一署名「🌳 树洞君」，内部仍有自己昵称）
# 详见 COLLAB_NOTES.md §13
ADMIN_STUDENT_NOS = {str(no) for no in range(25100081, 25100086)}
TREE_HOLE_ADMIN_STUDENT_NOS = {str(no) for no in range(25100086, 25100091)}
ROLE_USER = "user"
ROLE_ADMIN = "admin"
ROLE_TREE_HOLE_ADMIN = "tree_hole_admin"

# 邀请码用的 role 字段值（admin_invite_codes.role）。
# 注意：这两个字符串只用在 admin_invite_codes 表里，跟 users.role 没关系。
INVITE_ROLE_SITE_ADMIN = "site_admin"
INVITE_ROLE_TREE_HOLE_ADMIN = "tree_hole_admin"
INVITE_ROLE_USER = "user"
# 邀请码默认有效期：24 小时（COLLAB_NOTES.md §13 约定）。
INVITE_CODE_DEFAULT_TTL_HOURS = 24
# 邀请码长度：secrets.token_urlsafe(12) 长度约 16，演示时复制粘贴稳。
INVITE_CODE_BYTES = 12

# 「树洞君」对外署名：所有树洞投稿审批通过后由这个虚拟系统用户代发。
# 取一个不可能跟真实学生冲突的学号；99 已经超出 STUDENT_NO_MAX，不会被注册流程接受。
TREE_HOLE_SYSTEM_STUDENT_NO = "25100099"
TREE_HOLE_SYSTEM_USERNAME = "🌳 树洞君"

# 「小浪」AI 机器人账号：评论里 @ 它会触发 DeepSeek 调用并由它落库回复。
# 学号同样超出 STUDENT_NO_MAX 防止真实学生冲突；密码哈希是哨兵，不可登录。
# 详见 COLLAB_NOTES.md §18。
#
# 昵称里**不要带 emoji** —— mention 正则 (_MENTION_PATTERN in app_utils/mentions.py)
# 只接受 [A-Za-z0-9_一-龥]，emoji 在 BMP 之外会让 @ 解析失败。
# 视觉上的「🌊」前缀由前端 / 头像 SVG 处理，DB 里 username 保持纯文本。
BOT_SYSTEM_STUDENT_NO = "25100098"
BOT_SYSTEM_USERNAME = "小浪"

DEFAULT_SIGNATURE = "这个人很懒，还没有写签名。"
DEFAULT_AVATAR = "avatars/default.png"
DEFAULT_POST_TAG = "校园生活"

# SQLite has one writer at a time. WAL lets readers proceed while a committed
# writer is active; busy_timeout waits through short lock contention.
SQLITE_BUSY_TIMEOUT_MS = int(os.environ.get("SQLITE_BUSY_TIMEOUT_MS", "5000"))

# ── Flask 应用上下文桥接 ──
# 服务层使用 SQLAlchemy ORM（db.session），需要 Flask 应用上下文。
# 旧的 database.py 函数使用 raw sqlite3，不需要上下文。
# 为了保持向后兼容，当 database.py 函数在请求外被直接调用时（如测试、脚本），
# 自动推送一个应用上下文。
_flask_app = None


def _set_flask_app(app):
    """由 create_app() 调用，注册 Flask app 引用。"""
    global _flask_app
    _flask_app = app


@contextmanager
def _ensure_app_context():
    """如果当前没有应用上下文，推送一个；否则直接返回。

    用法::

    with _ensure_app_context():
            result = _svc(...)
    """
    from flask import current_app

    try:
        current_app._get_current_object()
        # 已在应用上下文中
        yield
        return
    except RuntimeError:
        pass

    if _flask_app is None:
        raise RuntimeError(
            "Flask app 尚未初始化，无法调用服务层函数。"
            "请先调用 create_app()。"
        )
    with _flask_app.app_context():
        yield


def get_local_timestamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# =====================================================
# 数据层协作约定
# =====================================================
# app.py 不直接拼复杂 SQL；页面需要的数据统一通过本文件函数提供。
# 新增页面能力时，建议按以下顺序协作：
# 1. 先更新 campusshare/models/ 下的 ORM 模型。
# 2. 用 flask db migrate 生成 Alembic 迁移脚本。
# 3. 在本文件新增/调整委托函数，保持签名兼容。
#
# 管理员规则：
# - 只有 ADMIN_STUDENT_NOS 中的学号是管理员。
# - create_user() 通过 service 层写入 role 字段。
# - 权限判断请统一调用 is_admin(user_id)，不要在页面层重复写规则。


def generate_password_hash(password):
    """生成密码哈希；Werkzeug 不可用时使用标准库 PBKDF2 作为兜底。"""

    if _werkzeug_generate_password_hash is not None:
        return _werkzeug_generate_password_hash(password)

    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        260000,
    ).hex()
    return f"pbkdf2_sha256${salt}${digest}"


def check_password_hash(password_hash, password):
    """校验密码；兼容 Werkzeug 哈希和本项目 PBKDF2 兜底哈希。"""

    if str(password_hash).startswith("pbkdf2_sha256$"):
        try:
            _algorithm, salt, expected = str(password_hash).split("$", 2)
        except ValueError:
            return False

        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt.encode("utf-8"),
            260000,
        ).hex()
        return hmac.compare_digest(expected, digest)

    if _werkzeug_check_password_hash is not None:
        return _werkzeug_check_password_hash(password_hash, password)

    return False


def get_db_connection():
    """Create a SQLite connection with row access by column name."""

    conn = sqlite3.connect(
        str(DATABASE_PATH),
        timeout=SQLITE_BUSY_TIMEOUT_MS / 1000,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
    # synchronous is per-connection; WAL mode is set in create_app().
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _json_list(values):
    if values is None:
        values = []
    elif isinstance(values, str):
        values = [values]

    return json.dumps(
        [str(value).strip() for value in values if str(value).strip()],
        ensure_ascii=False,
    )


def normalize_post_attachment(attachment):
    from campusshare.services.post_service import normalize_post_attachment as _svc
    with _ensure_app_context():
        return _svc(attachment)

def _is_admin_student_no(student_no):
    return str(student_no or "").strip() in ADMIN_STUDENT_NOS


def _is_tree_hole_admin_student_no(student_no):
    return str(student_no or "").strip() in TREE_HOLE_ADMIN_STUDENT_NOS


def is_valid_student_no(student_no):
    """Return True when the student number is in the allowed range."""
    from campusshare.services.user_service import is_valid_student_no as _svc
    with _ensure_app_context():
        return _svc(student_no)

def get_user_by_student_no(student_no):
    from campusshare.services.user_service import get_user_by_student_no as _svc
    with _ensure_app_context():
        return _svc(student_no)

def get_user_by_id(user_id):
    from campusshare.services.user_service import get_user_by_id as _svc
    with _ensure_app_context():
        return _svc(user_id)

def is_student_no_registered(student_no):
    from campusshare.services.user_service import is_student_no_registered as _svc
    with _ensure_app_context():
        return _svc(student_no)

def create_user(student_no, username, password, avatar=DEFAULT_AVATAR):
    """注册用户；25100081-25100085 自动写入管理员标记。"""
    from campusshare.services.user_service import create_user as _svc
    with _ensure_app_context():
        return _svc(student_no, username, password, avatar)

def check_user_password(student_no, password):
    from campusshare.services.user_service import check_user_password as _svc
    with _ensure_app_context():
        return _svc(student_no, password)

def is_admin(user_id):
    """统一管理员判断入口，页面层和公告权限都调用这里。

    仅判断"站点管理员（25100081-25100085）"。
    树洞管理员（25100086-25100090）不是站点 admin，要单独用 is_tree_hole_admin()。
    """
    from campusshare.services.user_service import is_admin as _svc
    with _ensure_app_context():
        return _svc(user_id)

def is_tree_hole_admin(user_id):
    """判断是否为树洞管理员（25100086-25100090）。

    与 is_admin() 互斥：一个 user_id 至多落在一个白名单里。
    """
    from campusshare.services.user_service import is_tree_hole_admin as _svc
    with _ensure_app_context():
        return _svc(user_id)

# =====================================================
# 管理员邀请码（admin_invite_codes）
# =====================================================
# 81–85 段学号注册站点管理员、86–90 段注册树洞管理员时强制要求邀请码。
# 邀请码由现任站点管理员在 /admin 面板生成，一次性、24 小时过期、严格按 role
# 匹配学号段。详见 COLLAB_NOTES.md §13。


def _role_for_student_no(student_no):
    """根据学号段返回邀请码 role；普通段或非法学号返回 None。

    返回 INVITE_ROLE_SITE_ADMIN / INVITE_ROLE_TREE_HOLE_ADMIN / None。
    """
    from campusshare.services.user_service import _role_for_student_no as _svc
    with _ensure_app_context():
        return _svc(student_no)

def create_admin_invite_code(created_by, bound_student_no, role, ttl_hours=INVITE_CODE_DEFAULT_TTL_HOURS):
    """生成一个新邀请码并写库，返回 code 字符串。

    调用方必须先确认 created_by 是 site_admin。本函数只做写入、不校验权限，
    避免在 admin blueprint / 测试场景里耦合 session 状态。

    bound_student_no 是必填参数，指定该邀请码绑定到哪个学号。注册时仅该
    学号可使用此邀请码。
    """
    from campusshare.services.invite_service import create_admin_invite_code as _svc
    with _ensure_app_context():
        return _svc(created_by, bound_student_no, role, ttl_hours)

def register_user(student_no, nickname, password, invite_code=None):
    """原子注册用户；返回新用户 ID。

    管理员段位学号（81-85 / 86-90）必须提供匹配的邀请码；普通段位不需要
    邀请码。整个流程在单个事务中完成：消费邀请码 + 建用户 + 建档案 +
    回填 used_by，任何步骤失败都会回滚全部操作。

    首个站点管理员只能通过 CLI ``flask create-admin`` 创建。
    """
    from campusshare.services.user_service import register_user as _svc
    with _ensure_app_context():
        return _svc(student_no, nickname, password, invite_code)

def consume_admin_invite_code(code, expected_role):
    """原子消费邀请码（仅标记 used_at，不写 used_by）。

    成功返回 (True, '')，失败返回 (False, 错误原因)。错误原因是面向用户
    的中文提示，注册路由可以直接 flash 给用户。

    设计说明：admin_invite_codes.used_by 是 users(id) 的外键，注册流程
    需要先消费、后建用户（否则学号在段内会先拿到 admin 身份再被发现没码可用）。
    因此本函数只把 used_at 标记为 now（"已用"判据）；用户创建成功后再由
    _patch_invite_code_user() 回填 used_by。
    """
    from campusshare.services.invite_service import consume_admin_invite_code as _svc
    with _ensure_app_context():
        return _svc(code, expected_role)

def _patch_invite_code_user(code, user_id):
    """注册成功后把邀请码的 used_by 补成新用户 id。

    与 consume_admin_invite_code() 配对调用。仅当 used_by 还是 NULL 时才回填，
    避免在异常分支里重复覆盖。
    """
    from campusshare.services.invite_service import _patch_invite_code_user as _svc
    with _ensure_app_context():
        return _svc(code, user_id)

def list_admin_invite_codes(limit=20):
    """列出最近 N 个邀请码，给 /admin 面板渲染。

    每行带创建者昵称、使用者昵称、状态：unused / used / expired。
    """
    from campusshare.services.invite_service import list_invite_codes as _svc
    with _ensure_app_context():
        return _svc(limit)

def hash_invite_code(code):
    """计算邀请码明文的 SHA-256 哈希，用于测试中对比 list 返回的 code_hash。"""
    from campusshare.services.invite_service import hash_invite_code as _svc
    return _svc(code)


def has_any_site_admin():
    """bootstrap 例外用：判断库里是否已经存在任何站点管理员账号。"""
    from campusshare.services.user_service import has_any_site_admin as _svc
    with _ensure_app_context():
        return _svc()

def is_system_tree_hole_user(user_id):
    """判断 user_id 是不是虚拟「树洞君」账号。"""
    from campusshare.services.user_service import is_system_tree_hole_user as _svc
    with _ensure_app_context():
        return _svc(user_id)

def get_or_create_tree_hole_system_user():
    """确保「树洞君」虚拟用户存在，返回其 user_id。

    审批通过的投稿用这个 user_id 作为 posts.user_id，
    对外署名都是「🌳 树洞君」。
    """
    from campusshare.services.user_service import get_or_create_tree_hole_system_user as _svc
    with _ensure_app_context():
        return _svc()

def is_bot_user(user_id):
    """判断 user_id 是不是 AI 机器人「🌊 小浪」。"""
    from campusshare.services.user_service import is_bot_user as _svc
    with _ensure_app_context():
        return _svc(user_id)

def get_or_create_bot_user():
    """确保「🌊 小浪」AI 机器人账号存在，返回其 user_id。

    用 ID 不用昵称查询是因为：
    - 防止真实学生用「小浪」昵称冒名
    - 让昵称将来能 rename 也不影响业务代码

    密码哈希同样是哨兵；除了被 @ 触发外，所有写入都从服务端 Python 调用 db.create_*
    直接落库，绕过 HTTP/CSRF。
    """
    from campusshare.services.user_service import get_or_create_bot_user as _svc
    with _ensure_app_context():
        return _svc()

def get_user_role(user_id):
    """返回用户角色；管理员仍以固定学号白名单为准。"""
    from campusshare.services.user_service import get_user_role as _svc
    with _ensure_app_context():
        return _svc(user_id)

def set_user_role(user_id, role):
    """兼容队友版接口，但不允许绕过固定管理员学号规则。"""
    from campusshare.services.user_service import set_user_role as _svc
    with _ensure_app_context():
        return _svc(user_id, role)

def ban_user(user_id, admin_id, reason=""):
    """封禁用户（事务内完成状态变更 + 审计日志）。"""
    from campusshare.services.user_service import ban_user as _svc
    with _ensure_app_context():
        return _svc(user_id, admin_id, reason)

def unban_user(user_id, admin_id):
    """解封用户（事务内完成状态变更 + 审计日志）。"""
    from campusshare.services.user_service import unban_user as _svc
    with _ensure_app_context():
        return _svc(user_id, admin_id)

def is_user_banned(user_id):
    """检查用户是否被封禁。"""
    from campusshare.services.user_service import is_user_banned as _svc
    with _ensure_app_context():
        return _svc(user_id)

def create_post(user_id, title, content, tag=None, tags=None, images=None, attachment=None):
    """创建帖子；支持单/多标签、图片路径列表，以及可选文件分享附件。

    不变量：tags 含「匿名树洞」时，user_id 必须是「树洞君」系统账号。
    这是表白墙模式的核心安全断言——避免任何代码路径绕过审批流程直接
    给真实用户的帖子打上匿名标签。
    """
    from campusshare.services.post_service import create_post as _svc
    with _ensure_app_context():
        return _svc(user_id, title, content, tag, tags, images, attachment)

def update_post(post_id, user_id, title, content, tags, images):
    """作者编辑自己的帖子：标题/正文/标签/图片。

    强制 WHERE id=? AND user_id=? 鉴权 —— 任何非作者调用（包括管理员、
    匿名树洞贴的真实投稿人）都会 rowcount=0、返回 False。

    匿名树洞不变量同 create_post：tags 含「匿名树洞」时 user_id 必须是
    树洞君账号。因此真实用户编辑时拿不到匿名 tag，而树洞君账号本身就不允许
    走编辑路由（路由层拦截），双保险。

    成功时把 edited_at 写为本地 now，详情页据此渲染"最后编辑 X 前"。
    """
    from campusshare.services.post_service import update_post as _svc
    with _ensure_app_context():
        return _svc(post_id, user_id, title, content, tags, images)

def delete_poll_by_post(post_id, user_id):
    """作者删除自己帖子上的投票（含选项和投票记录）。

    鉴权方式：先 SELECT posts 验证 user_id 匹配，再删 polls；任何非作者调用
    （包括管理员）都会被拒，与 update_post 风格一致。

    返回 True 表示成功删除一个投票；False 表示该帖不存在、不是该用户的，
    或本来就没投票。
    """
    from campusshare.services.poll_service import delete_poll_by_post as _svc
    with _ensure_app_context():
        return _svc(post_id, user_id)

def get_all_posts(tag=None, keyword=None, search_scope="all", sort_order="latest"):
    from campusshare.services.post_service import get_all_posts as _svc
    with _ensure_app_context():
        return _svc(tag, keyword, search_scope, sort_order)

def get_posts_page(tag=None, keyword=None, limit=20, offset=0, search_scope="all", sort_order="latest"):
    """按数据库分页获取帖子，避免首页一次读出所有帖子。"""
    from campusshare.services.post_service import get_posts_page as _svc
    with _ensure_app_context():
        return _svc(tag, keyword, limit, offset, search_scope, sort_order)

def count_posts(tag=None, keyword=None, search_scope="all"):
    from campusshare.services.post_service import count_posts as _svc
    with _ensure_app_context():
        return _svc(tag, keyword, search_scope)


# --- AI 检索（委托到 search_service）-------------------------------------

def _ai_search_terms(query, max_terms=24):
    """向后兼容别名：委托到 search_service.ai_search_terms。"""
    from campusshare.services.search_service import ai_search_terms as _svc
    return _svc(query, max_terms)


def get_ai_public_context(query="", post_id=None, profile_user_id=None, limit=8):
    """Collect public site content for the AI assistant.

    Delegates to search_service; kept here for backward-compatible imports.
    """
    from campusshare.services.search_service import get_ai_public_context as _svc
    with _ensure_app_context():
        return _svc(query, post_id, profile_user_id, limit)


def get_anonymous_post_ids(post_ids):
    """批量查询匿名树洞帖 ID（供 AI 上下文脱敏使用）。"""
    from campusshare.services.post_service import get_anonymous_post_ids as _svc
    with _ensure_app_context():
        return _svc(post_ids)


def get_post_by_id(post_id):
    from campusshare.services.post_service import get_post_by_id as _svc
    with _ensure_app_context():
        return _svc(post_id)

def increment_post_view_count(post_id):
    from campusshare.services.post_service import increment_post_view_count as _svc
    with _ensure_app_context():
        return _svc(post_id)

def delete_post(post_id, deleted_by=None):
    from campusshare.services.post_service import delete_post as _svc
    with _ensure_app_context():
        return _svc(post_id, deleted_by=deleted_by)

def restore_post(post_id, restored_by):
    """恢复软删除的帖子（管理员操作）。"""
    from campusshare.services.post_service import restore_post as _svc
    with _ensure_app_context():
        return _svc(post_id, restored_by)

def normalize_poll_options(options):
    from campusshare.services.poll_service import normalize_poll_options as _svc
    with _ensure_app_context():
        return _svc(options)

def create_poll(post_id, question, options):
    from campusshare.services.poll_service import create_poll as _svc
    with _ensure_app_context():
        return _svc(post_id, question, options)

def get_poll_by_id(poll_id):
    from campusshare.services.poll_service import get_poll_by_id as _svc
    with _ensure_app_context():
        return _svc(poll_id)

def get_poll_results(post_id, user_id=None):
    from campusshare.services.poll_service import get_poll_results as _svc
    with _ensure_app_context():
        return _svc(post_id, user_id)

def vote_poll(poll_id, option_id, user_id):
    from campusshare.services.poll_service import vote_poll as _svc
    with _ensure_app_context():
        return _svc(poll_id, option_id, user_id)

def create_comment(post_id, user_id, content="", parent_id=None, reply_to=None,
                   images=None, posted_as_submitter=False,
                   private_to_mentions=False, mention_user_ids=None):
    """新建评论。

    posted_as_submitter=True 时，渲染层会把作者位显示为「🌟 投稿人」（仅匿名树洞贴可用）。
    调用方（app.py）需要先验证 user_id 确实是这条投稿的作者。

    private_to_mentions=True 时，本条评论仅评论作者 + 被 @ 用户 + 站点 admin 可见。
    mention_user_ids 是被 @ 用户 id 列表（已经过路由层校验，必须是本帖参与者或楼主）。
    详见 COLLAB_NOTES §17。
    """
    from campusshare.services.comment_service import create_comment as _svc
    with _ensure_app_context():
        return _svc(post_id, user_id, content, parent_id, reply_to, images, posted_as_submitter, private_to_mentions, mention_user_ids)

def get_user_id_by_username(username):
    """按昵称精确匹配返回 user_id；找不到返回 None。

    仅用于 @ 解析：昵称在 schema 里没强制唯一，但站内规则只允许唯一昵称
    （注册时校验）；这里如果命中多条，返回最早注册的那个，记录一条日志。
    """
    from campusshare.services.user_service import get_user_id_by_username as _svc
    with _ensure_app_context():
        return _svc(username)

def list_post_participants(post_id):
    """返回这条帖子的 @ 候选用户列表。

    候选 = 楼主 + 所有评论过的用户（去重，按最近发言时间倒序）+「🌊 小浪」AI 机器人。
    bot 始终排在列表末尾，方便用户区分人和 AI；不重复（如果有真人凑巧叫这个名字也不会冲突，
    bot 是按 user_id 加入的）。
    树洞贴永远返回空列表（强约束：树洞贴禁用 @ 和 bot 触发）。
    返回 [{"id": int, "username": str}, ...]。
    """
    from campusshare.services.comment_service import list_post_participants as _svc
    with _ensure_app_context():
        return _svc(post_id)


def get_comment_branch_and_recent(post_id, trigger_comment_id, max_comments=6, max_branch_comments=8):
    """获取触发评论的公开讨论分支 + 其他近期公开讨论（供 bot 上下文使用）。"""
    from campusshare.services.comment_service import get_comment_branch_and_recent as _svc
    with _ensure_app_context():
        return _svc(post_id, trigger_comment_id, max_comments, max_branch_comments)


def has_prior_bot_mention(post_id, user_id, bot_id, comment_id):
    """检查同一用户在同一帖中是否已有更早的 @bot 评论。"""
    from campusshare.services.comment_service import has_prior_bot_mention as _svc
    with _ensure_app_context():
        return _svc(post_id, user_id, bot_id, comment_id)

def get_comment_mentions(comment_id):
    """返回某条评论 @ 了哪些用户：[{"id": int, "username": str}, ...]。"""
    from campusshare.services.comment_service import get_comment_mentions as _svc
    with _ensure_app_context():
        return _svc(comment_id)

def get_mentions_for_post(post_id):
    """一次取本帖所有评论的 mention map: {comment_id: [{id, username}, ...]}。

    用在详情页渲染时，避免逐条 SELECT 形成 N+1。
    """
    from campusshare.services.comment_service import get_mentions_for_post as _svc
    with _ensure_app_context():
        return _svc(post_id)

def can_view_private_comment(comment_row, viewer_user_id):
    """判断 viewer 能否看到这条私聊评论。

    comment_row 必须包含 id、user_id、private_to_mentions。
    可见条件（任一即可）：
      1. 非私聊评论 → 所有人都能看（直接 True）
      2. viewer 是评论作者本人
      3. viewer 被 @ 了
      4. viewer 是站点 admin（带 banner 提示）

    未登录用户对私聊评论永远不可见。
    """
    from campusshare.services.comment_service import can_view_private_comment as _svc
    with _ensure_app_context():
        return _svc(comment_row, viewer_user_id)

def get_comments_by_post(post_id):
    from campusshare.services.comment_service import get_comments_by_post as _svc
    with _ensure_app_context():
        return _svc(post_id)

def get_comments_by_post_id(post_id):
    from campusshare.services.comment_service import get_comments_by_post_id as _svc
    with _ensure_app_context():
        return _svc(post_id)

def get_comment_by_id(comment_id):
    from campusshare.services.comment_service import get_comment_by_id as _svc
    with _ensure_app_context():
        return _svc(comment_id)

def delete_comment(comment_id, deleted_by=None):
    """Soft-delete one comment and all nested replies, then return its post id.

    The comments UI supports replies of replies, so deleting only the parent
    would either leave broken children or depend on whichever foreign-key rule
    the local database happened to be created with. A recursive CTE keeps this
    behavior consistent across old and new database files.

    When ``deleted_by`` is provided, the deletion is logged as an admin action
    with an audit trail.
    """
    from campusshare.services.comment_service import delete_comment as _svc
    with _ensure_app_context():
        return _svc(comment_id, deleted_by=deleted_by)

def restore_comment(comment_id, restored_by):
    """恢复软删除的评论及其整棵子树（管理员操作）。"""
    from campusshare.services.comment_service import restore_comment as _svc
    with _ensure_app_context():
        return _svc(comment_id, restored_by)

def create_report(target_type, target_id, reporter_id, reason):
    """Create a moderation report for a post or comment."""
    from campusshare.services.report_service import create_report as _svc
    with _ensure_app_context():
        return _svc(target_type, target_id, reporter_id, reason)

def count_pending_reports():
    from campusshare.services.report_service import count_pending_reports as _svc
    with _ensure_app_context():
        return _svc()

def get_recent_reports(limit=8):
    """供 /admin 首页「最近举报」分区使用。

    排序：pending(0) → in_review(1) → 其它已处理(2)，同档内按 created_at DESC。
    这样即便有 8 条历史已处理 + 1 条新 pending，新 pending 也会顶在第一行——
    admin 一眼能扫到「现在还有谁等着处理」。
    需要查全部历史时仍走 /admin/notifications（limit=120，不分状态排序）。
    """
    from campusshare.services.report_service import get_recent_reports as _svc
    with _ensure_app_context():
        return _svc(limit)

def get_admin_user_ids():
    """返回固定管理员白名单中已经注册的用户 id。"""
    from campusshare.services.user_service import get_admin_user_ids as _svc
    with _ensure_app_context():
        return _svc()

def get_tree_hole_admin_user_ids():
    """返回树洞管理员白名单中已经注册的用户 id。"""
    from campusshare.services.user_service import get_tree_hole_admin_user_ids as _svc
    with _ensure_app_context():
        return _svc()

def get_report_by_id(report_id):
    from campusshare.services.report_service import get_report_by_id as _svc
    with _ensure_app_context():
        return _svc(report_id)

def get_reports_for_admin(status=None, limit=80):
    from campusshare.services.report_service import get_reports_for_admin as _svc
    with _ensure_app_context():
        return _svc(status, limit)

def mark_report_in_review(report_id, admin_id):
    """原子认领一条待处理举报。"""
    from campusshare.services.report_service import mark_report_in_review as _svc
    with _ensure_app_context():
        return _svc(report_id, admin_id)

def release_report_review(report_id, admin_id):
    """审核人主动放弃举报处理，恢复为待处理。"""
    from campusshare.services.report_service import release_report_review as _svc
    with _ensure_app_context():
        return _svc(report_id, admin_id)

def resolve_report(report_id, admin_id, resolution, admin_note="", ip_address=None):
    """原子完成已被当前管理员认领的举报（含内容快照 + 软删除 + 审计日志）。"""
    from campusshare.services.report_service import resolve_report as _svc
    with _ensure_app_context():
        return _svc(report_id, admin_id, resolution, admin_note, ip_address=ip_address)

def reopen_report_review(report_id, admin_id, resolution):
    """删除被举报内容失败时，把本次处理恢复为审核中。"""
    from campusshare.services.report_service import reopen_report_review as _svc
    with _ensure_app_context():
        return _svc(report_id, admin_id, resolution)

def create_notifications(notification_items):
    """Insert several validated notifications in one SQLite transaction.

    Each item is a mapping with the same fields accepted by create_notification.
    Returning a count keeps fan-out callers independent from SQLite row ids.
    """
    from campusshare.services.notification_service import create_notifications as _svc
    with _ensure_app_context():
        return _svc(notification_items)

def create_notification(recipient_id, actor_id, notification_type, message, post_id=None, comment_id=None):
    """Create a user notification; self-notifications are ignored."""
    from campusshare.services.notification_service import create_notification as _svc
    with _ensure_app_context():
        return _svc(recipient_id, actor_id, notification_type, message, post_id, comment_id)

def get_unread_notification_count(user_id):
    from campusshare.services.notification_service import get_unread_notification_count as _svc
    with _ensure_app_context():
        return _svc(user_id)

def get_notifications_by_user(user_id, limit=50):
    from campusshare.services.notification_service import get_notifications_by_user as _svc
    with _ensure_app_context():
        return _svc(user_id, limit)

def mark_notifications_read(user_id, types=None):
    """把当前用户的通知标记为已读。

    types: None / 空 → 全部已读；非空 iterable → 仅该 type 集合范围。
    types 用集合方式过滤是为了让前端「这类全部已读」一次清掉同 type，
    不需要每个通知 id 都单点。
    """
    from campusshare.services.notification_service import mark_notifications_read as _svc
    with _ensure_app_context():
        return _svc(user_id, types)

def mark_one_notification_read(user_id, notif_id):
    """单条标已读。只更新 recipient_id 匹配的那一条，防止越权改别人的通知。

    返回 True/False：True 表示找到且已确保它处于已读状态；False 表示该通知不
    存在或不属于该用户（路由可以据此返回 404）。
    """
    from campusshare.services.notification_service import mark_one_notification_read as _svc
    with _ensure_app_context():
        return _svc(user_id, notif_id)

def is_comment_in_post(comment_id, post_id):
    from campusshare.services.comment_service import is_comment_in_post as _svc
    with _ensure_app_context():
        return _svc(comment_id, post_id)

def get_liked_comment_ids(user_id, comment_ids):
    """已迁移到 like_service；此处委托并兼容旧 SQLite schema。"""
    from campusshare.services.like_service import get_liked_comment_ids as _svc
    with _ensure_app_context():
        return _svc(user_id, comment_ids)

def toggle_like(user_id, target_type, target_id):
    """切换点赞状态；target_type 仅支持 post/comment。

    已迁移到 like_service；此处委托并兼容旧 SQLite schema。
    """
    from campusshare.services.like_service import toggle_like as _svc
    with _ensure_app_context():
        return _svc(user_id, target_type, target_id)

def get_like_count(target_type, target_id):
    """已迁移到 like_service；此处委托并兼容旧 SQLite schema。"""
    from campusshare.services.like_service import get_like_count as _svc
    with _ensure_app_context():
        return _svc(target_type, target_id)

def is_liked(user_id, target_type, target_id):
    """已迁移到 like_service；此处委托并兼容旧 SQLite schema。"""
    from campusshare.services.like_service import is_liked as _svc
    with _ensure_app_context():
        return _svc(user_id, target_type, target_id)

def like_post(post_id, user_id):
    """已迁移到 like_service；此处委托并兼容旧 SQLite schema。"""
    from campusshare.services.like_service import like_post as _svc
    with _ensure_app_context():
        return _svc(post_id, user_id)

def like_comment(comment_id, user_id):
    """已迁移到 like_service；此处委托并兼容旧 SQLite schema。"""
    from campusshare.services.like_service import like_comment as _svc
    with _ensure_app_context():
        return _svc(comment_id, user_id)

def get_user_profile(user_id):
    from campusshare.services.post_service import get_user_profile as _svc
    with _ensure_app_context():
        return _svc(user_id)

def get_posts_by_user(user_id):
    from campusshare.services.post_service import get_posts_by_user as _svc
    with _ensure_app_context():
        return _svc(user_id)

def set_profile_pin(post_id, user_id, pinned, max_pins=3):
    """Allow an author to pin or unpin their own post on their profile."""
    from campusshare.services.post_service import set_profile_pin as _svc
    with _ensure_app_context():
        return _svc(post_id, user_id, pinned, max_pins)

def get_topic_pins_for_post(post_id):
    from campusshare.services.topic_pin_service import get_topic_pins_for_post as _svc
    with _ensure_app_context():
        return _svc(post_id)


def get_pinned_posts_by_tag(tag, limit=3):
    from campusshare.services.topic_pin_service import get_pinned_posts_by_tag as _svc
    with _ensure_app_context():
        return _svc(tag, limit)


def get_all_topic_pins(limit=50):
    from campusshare.services.topic_pin_service import get_all_topic_pins as _svc
    with _ensure_app_context():
        return _svc(limit)


def set_topic_pin(post_id, tag, admin_id, pinned):
    from campusshare.services.topic_pin_service import set_topic_pin as _svc
    with _ensure_app_context():
        return _svc(post_id, tag, admin_id, pinned)


def get_all_posts_with_stats():
    from campusshare.services.post_service import get_all_posts_with_stats as _svc
    with _ensure_app_context():
        return _svc()


def update_signature(user_id, signature):
    from campusshare.services.user_service import update_signature as _svc
    with _ensure_app_context():
        return _svc(user_id, signature)


def update_user_media(user_id, avatar=None, background_image=None):
    from campusshare.services.user_service import update_user_media as _svc
    with _ensure_app_context():
        return _svc(user_id, avatar, background_image)


def follow_user(follower_id, following_id):
    from campusshare.services.follow_service import follow_user as _svc
    with _ensure_app_context():
        return _svc(follower_id, following_id)


def unfollow_user(follower_id, following_id):
    from campusshare.services.follow_service import unfollow_user as _svc
    with _ensure_app_context():
        return _svc(follower_id, following_id)


def is_following(follower_id, following_id):
    from campusshare.services.follow_service import is_following as _svc
    with _ensure_app_context():
        return _svc(follower_id, following_id)


def get_all_announcements(limit=None):
    from campusshare.services.announcement_service import get_all_announcements as _svc
    with _ensure_app_context():
        return _svc(limit)


def get_pinned_announcements(limit=3):
    from campusshare.services.announcement_service import get_pinned_announcements as _svc
    with _ensure_app_context():
        return _svc(limit)


def get_announcement_by_id(announcement_id):
    from campusshare.services.announcement_service import get_announcement_by_id as _svc
    with _ensure_app_context():
        return _svc(announcement_id)


def create_announcement(author_id, title, content, images=None):
    from campusshare.services.announcement_service import create_announcement as _svc
    with _ensure_app_context():
        return _svc(author_id, title, content, images)


def update_announcement(announcement_id, editor_id, title, content, images=None):
    from campusshare.services.announcement_service import update_announcement as _svc
    with _ensure_app_context():
        return _svc(announcement_id, editor_id, title, content, images)


def delete_announcement(announcement_id, operator_id):
    from campusshare.services.announcement_service import delete_announcement as _svc
    with _ensure_app_context():
        return _svc(announcement_id, operator_id)


def set_announcement_pinned(announcement_id, operator_id, pinned, max_pins=3):
    from campusshare.services.announcement_service import set_announcement_pinned as _svc
    with _ensure_app_context():
        return _svc(announcement_id, operator_id, pinned, max_pins)


# =====================================================
# 匿名树洞投稿（表白墙模式）
# =====================================================
# 流程：用户投稿 → pending → 树洞管理员审批 → approved 或 rejected
# 通过 → 「树洞君」代发为帖子（posts.user_id = 树洞君 id）。
# 投稿表里始终保留真实 submitter_id，便于"我的投稿"页和"投稿人身份评论"反查。

def create_tree_hole_submission(submitter_id, content, images=None, is_anonymous=True):
    from campusshare.services.tree_hole_service import create_tree_hole_submission as _svc
    with _ensure_app_context():
        return _svc(submitter_id, content, images, is_anonymous)


def get_tree_hole_submission(submission_id):
    from campusshare.services.tree_hole_service import get_tree_hole_submission as _svc
    with _ensure_app_context():
        return _svc(submission_id)


def list_tree_hole_review_submissions(limit=50):
    from campusshare.services.tree_hole_service import list_tree_hole_review_submissions as _svc
    with _ensure_app_context():
        return _svc(limit)


def count_pending_tree_hole_submissions():
    from campusshare.services.tree_hole_service import count_pending_tree_hole_submissions as _svc
    with _ensure_app_context():
        return _svc()


def list_my_tree_hole_submissions(submitter_id, limit=50):
    from campusshare.services.tree_hole_service import list_my_tree_hole_submissions as _svc
    with _ensure_app_context():
        return _svc(submitter_id, limit)


def get_tree_hole_submission_by_post(post_id):
    from campusshare.services.tree_hole_service import get_tree_hole_submission_by_post as _svc
    with _ensure_app_context():
        return _svc(post_id)


def is_tree_hole_post_submitter(post_id, user_id):
    from campusshare.services.tree_hole_service import is_tree_hole_post_submitter as _svc
    with _ensure_app_context():
        return _svc(post_id, user_id)


def approve_tree_hole_submission(submission_id, reviewer_id, post_id):
    from campusshare.services.tree_hole_service import approve_tree_hole_submission as _svc
    with _ensure_app_context():
        return _svc(submission_id, reviewer_id, post_id)


def reject_tree_hole_submission(submission_id, reviewer_id, reason):
    from campusshare.services.tree_hole_service import reject_tree_hole_submission as _svc
    with _ensure_app_context():
        return _svc(submission_id, reviewer_id, reason)


def begin_tree_hole_review(submission_id, reviewer_id):
    from campusshare.services.tree_hole_service import begin_tree_hole_review as _svc
    with _ensure_app_context():
        return _svc(submission_id, reviewer_id)


def release_tree_hole_review(submission_id, reviewer_id):
    from campusshare.services.tree_hole_service import release_tree_hole_review as _svc
    with _ensure_app_context():
        return _svc(submission_id, reviewer_id)


def seed_approved_tree_hole_submission(submitter_id, content, post_id, is_anonymous=True):
    """直接创建一条已通过的树洞投稿（供测试 / 种子脚本使用）。"""
    from campusshare.services.tree_hole_service import seed_approved_tree_hole_submission as _svc
    with _ensure_app_context():
        return _svc(submitter_id, content, post_id, is_anonymous)


# =====================================================
# 种子脚本 / 统计辅助（供 seed_demo_activity.py 使用）
# =====================================================

def get_post_id_by_title(title):
    """按精确标题查帖子 ID，不存在返回 None。"""
    from campusshare.services.post_service import get_post_id_by_title as _svc
    with _ensure_app_context():
        return _svc(title)

def set_view_count_by_title_prefix(prefix, view_count):
    """按标题前缀批量设置浏览量，返回受影响行数。"""
    from campusshare.services.post_service import set_view_count_by_title_prefix as _svc
    with _ensure_app_context():
        return _svc(prefix, view_count)

def get_post_tag_distribution():
    """返回帖子标签分布（按 tags 字段分组计数）。"""
    from campusshare.services.post_service import get_post_tag_distribution as _svc
    with _ensure_app_context():
        return _svc()

def count_all_posts():
    """统计帖子总数（含软删除）。"""
    from campusshare.services.post_service import count_all_posts as _svc
    with _ensure_app_context():
        return _svc()

def get_distinct_post_tags():
    """返回所有不同的 tags 字段值列表。"""
    from campusshare.services.post_service import get_distinct_post_tags as _svc
    with _ensure_app_context():
        return _svc()

def get_first_comment_id_by_post_and_user(post_id, user_id):
    """获取某用户在某帖的最早一条评论 ID，不存在返回 None。"""
    from campusshare.services.comment_service import get_first_comment_id_by_post_and_user as _svc
    with _ensure_app_context():
        return _svc(post_id, user_id)

def count_all_comments():
    """统计评论总数（含软删除）。"""
    from campusshare.services.comment_service import count_all_comments as _svc
    with _ensure_app_context():
        return _svc()

def get_tree_hole_submission_by_content_prefix(submitter_id, prefix):
    """按投稿人 + 内容前缀查投稿，不存在返回 None。"""
    from campusshare.services.tree_hole_service import get_tree_hole_submission_by_content_prefix as _svc
    with _ensure_app_context():
        return _svc(submitter_id, prefix)

def get_report_by_comment_and_reporter(comment_id, reporter_id):
    """按评论 ID + 举报人查举报，不存在返回 None。"""
    from campusshare.services.report_service import get_report_by_comment_and_reporter as _svc
    with _ensure_app_context():
        return _svc(comment_id, reporter_id)

def get_poll_by_post_id(post_id):
    """按帖子 ID 查关联投票，不存在返回 None。"""
    from campusshare.services.poll_service import get_poll_by_post_id as _svc
    with _ensure_app_context():
        return _svc(post_id)

def count_all_likes():
    """统计所有点赞总数（帖子点赞 + 评论点赞）。"""
    from campusshare.services.like_service import count_all_likes as _svc
    with _ensure_app_context():
        return _svc()
