"""
Database helpers for the CampusShare Flask app.

This module keeps the schema and the routes in app.py in sync. It also
performs a lightweight startup check so an empty or older database can be
rebuilt or migrated before the first request hits the app.
"""

import json
import os
import re
import hashlib
import hmac
import secrets
import shutil
import sqlite3
from contextlib import closing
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
SCHEMA_PATH = BASE_DIR / "schema.sql"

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


def get_local_timestamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# =====================================================
# 数据层协作约定
# =====================================================
# app.py 不直接拼复杂 SQL；页面需要的数据统一通过本文件函数提供。
# 新增页面能力时，建议按以下顺序协作：
# 1. 先更新 schema.sql，明确表和字段。
# 2. 再在本文件新增/调整函数，保持函数参数和 app.py 调用一致。
# 3. 最后在 app.py 里接入路由和模板渲染。
#
# 管理员规则：
# - 只有 ADMIN_STUDENT_NOS 中的学号是管理员。
# - create_user() 写入 is_admin，migrate_db() 会同步已有用户标记。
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
    # synchronous is per-connection; WAL mode itself is persisted in migrate_db().
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_db():
    """Initialize the database from schema.sql."""

    with closing(get_db_connection()) as conn:
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        conn.executescript(schema)
        conn.commit()


def init_db_if_needed():
    """Create, rebuild, or migrate the database to match app.py.

    重要：所有新建库分支后面都要再跑一次 migrate_db() 作为双保险。
    schema.sql 是主防线、migrate_db 是兜底。
    一旦后续有人加字段只改 migrate_db 没改 schema.sql，
    全新部署的首页就会因为查询缺字段直接 500（曾经发生过）。
    请保留这两处 migrate_db() 调用，不要简化。
    """

    if not DATABASE_PATH.exists():
        init_db()
        migrate_db()
        return

    with closing(get_db_connection()) as conn:
        tables = _table_names(conn)

    if not {"users", "posts", "comments"}.issubset(tables):
        backup_database()
        init_db()
        migrate_db()
        return

    migrate_db()


def backup_database():
    """Keep a timestamped copy before rebuilding an incompatible database."""

    if not DATABASE_PATH.exists():
        return None

    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    backup_path = DATABASE_PATH.with_name(f"{DATABASE_PATH.stem}.{timestamp}.bak")
    shutil.copy2(DATABASE_PATH, backup_path)
    return backup_path


def migrate_db():
    """补齐当前路由需要的表和字段，不清空已有有效数据。"""

    with closing(get_db_connection()) as conn:
        _ensure_sqlite_concurrency(conn)
        _ensure_table(conn, "user_profiles", """
            CREATE TABLE IF NOT EXISTS user_profiles (
                user_id INTEGER PRIMARY KEY,
                signature TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        _ensure_table(conn, "follows", """
            CREATE TABLE IF NOT EXISTS follows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                follower_id INTEGER NOT NULL,
                following_id INTEGER NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY(follower_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(following_id) REFERENCES users(id) ON DELETE CASCADE,
                UNIQUE(follower_id, following_id)
            )
        """)
        _ensure_table(conn, "announcements", """
            CREATE TABLE IF NOT EXISTS announcements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                author_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                updated_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY(author_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        _ensure_table(conn, "likes", """
            CREATE TABLE IF NOT EXISTS likes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_type TEXT NOT NULL CHECK (target_type IN ('post', 'comment')),
                target_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
                UNIQUE(target_type, target_id, user_id)
            )
        """)
        _ensure_table(conn, "post_views", """
            CREATE TABLE IF NOT EXISTS post_views (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER NOT NULL,
                user_id INTEGER,
                created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE CASCADE,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE SET NULL
            )
        """)
        _ensure_table(conn, "reports", """
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_type TEXT NOT NULL CHECK (target_type IN ('post', 'comment')),
                target_id INTEGER NOT NULL,
                reporter_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY(reporter_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        _ensure_table(conn, "admin_invite_codes", """
            CREATE TABLE IF NOT EXISTS admin_invite_codes (
                code TEXT PRIMARY KEY,
                role TEXT NOT NULL CHECK(role IN ('site_admin', 'tree_hole_admin')),
                created_by INTEGER NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                expires_at TIMESTAMP NOT NULL,
                used_by INTEGER,
                used_at TIMESTAMP,
                FOREIGN KEY(created_by) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(used_by) REFERENCES users(id) ON DELETE SET NULL
            )
        """)
        _ensure_table(conn, "notifications", """
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipient_id INTEGER NOT NULL,
                actor_id INTEGER,
                type TEXT NOT NULL,
                post_id INTEGER,
                comment_id INTEGER,
                message TEXT NOT NULL,
                is_read INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY(recipient_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY(actor_id) REFERENCES users(id) ON DELETE SET NULL,
                FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE SET NULL,
                FOREIGN KEY(comment_id) REFERENCES comments(id) ON DELETE SET NULL
            )
        """)

        _add_column_if_missing(conn, "users", "avatar", "TEXT DEFAULT 'avatars/default.png'")
        _add_column_if_missing(conn, "users", "background_image", "TEXT DEFAULT ''")
        _add_column_if_missing(conn, "users", "signature", f"TEXT DEFAULT '{DEFAULT_SIGNATURE}'")
        _add_column_if_missing(conn, "users", "is_admin", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "users", "role", f"TEXT NOT NULL DEFAULT '{ROLE_USER}'")
        _add_column_if_missing(conn, "posts", "tags", f"TEXT NOT NULL DEFAULT '{DEFAULT_POST_TAG}'")
        _add_column_if_missing(conn, "posts", "images", "TEXT NOT NULL DEFAULT '[]'")
        _add_column_if_missing(conn, "posts", "attachment_path", "TEXT NOT NULL DEFAULT ''")
        _add_column_if_missing(conn, "posts", "attachment_filename", "TEXT NOT NULL DEFAULT ''")
        _add_column_if_missing(conn, "posts", "attachment_size", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "posts", "attachment_uploaded_at", "TIMESTAMP")
        _add_column_if_missing(conn, "posts", "attachment_expires_at", "TIMESTAMP")
        _add_column_if_missing(conn, "posts", "view_count", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "posts", "profile_pinned", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "posts", "profile_pinned_at", "TIMESTAMP")
        _add_column_if_missing(conn, "posts", "edited_at", "TIMESTAMP")
        _add_column_if_missing(conn, "comments", "images", "TEXT NOT NULL DEFAULT '[]'")
        # 1 = 以「🌟 投稿人」身份发的评论（仅限树洞贴的真实投稿人）；
        # 0 = 实名评论。详见 COLLAB_NOTES §13。
        _add_column_if_missing(conn, "comments", "posted_as_submitter", "INTEGER NOT NULL DEFAULT 0")
        # 1 = 私聊评论：仅评论作者 + 被 @ 用户 + 站点 admin 可见。
        # 树洞贴评论强制 = 0（路由层拦截）。详见 COLLAB_NOTES §17。
        _add_column_if_missing(conn, "comments", "private_to_mentions", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "announcements", "images", "TEXT NOT NULL DEFAULT '[]'")
        _add_column_if_missing(conn, "announcements", "is_pinned", "INTEGER NOT NULL DEFAULT 0")
        _add_column_if_missing(conn, "announcements", "pinned_at", "TIMESTAMP")
        _add_column_if_missing(conn, "announcements", "pinned_by", "INTEGER")
        _add_column_if_missing(conn, "reports", "handler_admin_id", "INTEGER")
        _add_column_if_missing(conn, "reports", "handled_at", "TIMESTAMP")
        _add_column_if_missing(conn, "reports", "resolution", "TEXT NOT NULL DEFAULT ''")
        _add_column_if_missing(conn, "reports", "admin_note", "TEXT NOT NULL DEFAULT ''")
        _add_column_if_missing(conn, "reports", "in_review_at", "TIMESTAMP")
        _ensure_table(conn, "comment_mentions", """
            CREATE TABLE IF NOT EXISTS comment_mentions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                comment_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY(comment_id) REFERENCES comments(id) ON DELETE CASCADE,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
                UNIQUE(comment_id, user_id)
            )
        """)
        _ensure_table(conn, "topic_pins", """
            CREATE TABLE IF NOT EXISTS topic_pins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tag TEXT NOT NULL,
                post_id INTEGER NOT NULL,
                pinned_by INTEGER NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE CASCADE,
                FOREIGN KEY(pinned_by) REFERENCES users(id) ON DELETE CASCADE,
                UNIQUE(tag, post_id)
            )
        """)
        _ensure_poll_tables(conn)
        _ensure_tree_hole_tables(conn)
        _sync_post_tags(conn)
        _normalize_follows_schema(conn)
        _normalize_likes_schema(conn)
        _migrate_legacy_likes(conn)
        _ensure_ai_public_fts(conn)
        _ensure_indexes(conn)
        _sync_admin_flags(conn)
        _strip_illegitimate_anonymous_tag(conn)

        conn.commit()

    # 系统虚拟账号：树洞君 + 小浪 AI 机器人。
    # 在 conn 关闭后调用是为了避免在事务内嵌套 get_db_connection()。
    # 两者都是幂等：账号已存在则直接返回 id。
    get_or_create_tree_hole_system_user()
    get_or_create_bot_user()


def _table_names(conn):
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {row["name"] for row in rows}


def _ensure_sqlite_concurrency(conn):
    """Persist WAL mode before the app serves concurrent requests."""

    journal_mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
    if str(journal_mode).lower() != "wal":
        raise RuntimeError(f"SQLite WAL mode unavailable: {journal_mode}")


def _column_names(conn, table):
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {row["name"] for row in rows}


def _ensure_table(conn, _name, sql):
    conn.execute(sql)



def _ensure_ai_public_fts(conn):
    """?? AI ??????? FTS5 ???"""
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'ai_public_fts'").fetchone()
    if not exists:
        conn.execute("""
            CREATE VIRTUAL TABLE ai_public_fts USING fts5(
                record_type UNINDEXED, record_id UNINDEXED, content,
                tokenize='trigram'
            )
        """)
        conn.execute("""
            INSERT INTO ai_public_fts(record_type, record_id, content)
            SELECT 'post', id, title || ' ' || content || ' ' || tags FROM posts
        """)
        conn.execute("""
            INSERT INTO ai_public_fts(record_type, record_id, content)
            SELECT 'comment', id, content FROM comments WHERE private_to_mentions = 0
        """)
        conn.execute("""
            INSERT INTO ai_public_fts(record_type, record_id, content)
            SELECT 'announcement', id, title || ' ' || content FROM announcements
        """)

    conn.executescript("""
        CREATE TRIGGER IF NOT EXISTS ai_fts_post_insert AFTER INSERT ON posts BEGIN
          INSERT INTO ai_public_fts(record_type, record_id, content)
          VALUES ('post', new.id, new.title || ' ' || new.content || ' ' || new.tags);
        END;
        CREATE TRIGGER IF NOT EXISTS ai_fts_post_update AFTER UPDATE OF title, content, tags ON posts BEGIN
          DELETE FROM ai_public_fts WHERE record_type = 'post' AND record_id = old.id;
          INSERT INTO ai_public_fts(record_type, record_id, content)
          VALUES ('post', new.id, new.title || ' ' || new.content || ' ' || new.tags);
        END;
        CREATE TRIGGER IF NOT EXISTS ai_fts_post_delete AFTER DELETE ON posts BEGIN
          DELETE FROM ai_public_fts WHERE record_type = 'post' AND record_id = old.id;
        END;
        CREATE TRIGGER IF NOT EXISTS ai_fts_comment_insert AFTER INSERT ON comments WHEN new.private_to_mentions = 0 BEGIN
          INSERT INTO ai_public_fts(record_type, record_id, content) VALUES ('comment', new.id, new.content);
        END;
        CREATE TRIGGER IF NOT EXISTS ai_fts_comment_update AFTER UPDATE OF content, private_to_mentions ON comments BEGIN
          DELETE FROM ai_public_fts WHERE record_type = 'comment' AND record_id = old.id;
          INSERT INTO ai_public_fts(record_type, record_id, content)
          SELECT 'comment', new.id, new.content WHERE new.private_to_mentions = 0;
        END;
        CREATE TRIGGER IF NOT EXISTS ai_fts_comment_delete AFTER DELETE ON comments BEGIN
          DELETE FROM ai_public_fts WHERE record_type = 'comment' AND record_id = old.id;
        END;
        CREATE TRIGGER IF NOT EXISTS ai_fts_announcement_insert AFTER INSERT ON announcements BEGIN
          INSERT INTO ai_public_fts(record_type, record_id, content)
          VALUES ('announcement', new.id, new.title || ' ' || new.content);
        END;
        CREATE TRIGGER IF NOT EXISTS ai_fts_announcement_update AFTER UPDATE OF title, content ON announcements BEGIN
          DELETE FROM ai_public_fts WHERE record_type = 'announcement' AND record_id = old.id;
          INSERT INTO ai_public_fts(record_type, record_id, content)
          VALUES ('announcement', new.id, new.title || ' ' || new.content);
        END;
        CREATE TRIGGER IF NOT EXISTS ai_fts_announcement_delete AFTER DELETE ON announcements BEGIN
          DELETE FROM ai_public_fts WHERE record_type = 'announcement' AND record_id = old.id;
        END;
    """)


def _ai_fts_record_ids(conn, record_type, terms, limit):
    """? FTS5 ????? id??????? LIKE ???"""
    usable = [term for term in terms if len(term) >= 3]
    if not usable:
        return []
    match = " OR ".join('"' + term.replace('"', ' ') + '"' for term in usable)
    try:
        rows = conn.execute(
            "SELECT record_id FROM ai_public_fts WHERE record_type = ? AND ai_public_fts MATCH ? ORDER BY bm25(ai_public_fts) LIMIT ?",
            (record_type, match, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [int(row['record_id']) for row in rows]

def _ensure_indexes(conn):
    """补齐常用列表、详情、点赞查询需要的索引。"""

    index_statements = [
        "CREATE INDEX IF NOT EXISTS idx_posts_created_at ON posts(created_at DESC, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_posts_user_created ON posts(user_id, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_posts_tags ON posts(tags)",
        "CREATE INDEX IF NOT EXISTS idx_comments_post_parent_created ON comments(post_id, parent_id, created_at, id)",
        "CREATE INDEX IF NOT EXISTS idx_comments_parent ON comments(parent_id)",
        "CREATE INDEX IF NOT EXISTS idx_likes_target ON likes(target_type, target_id)",
        "CREATE INDEX IF NOT EXISTS idx_likes_user ON likes(user_id, target_type)",
        "CREATE INDEX IF NOT EXISTS idx_post_views_post_id ON post_views(post_id)",
        "CREATE INDEX IF NOT EXISTS idx_announcements_created ON announcements(created_at DESC, id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_announcements_pinned ON announcements(is_pinned, pinned_at DESC, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_posts_profile_pinned ON posts(user_id, profile_pinned, profile_pinned_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_topic_pins_tag ON topic_pins(tag, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_topic_pins_post ON topic_pins(post_id)",
        "CREATE INDEX IF NOT EXISTS idx_follows_follower ON follows(follower_id)",
        "CREATE INDEX IF NOT EXISTS idx_follows_following ON follows(following_id)",
        "CREATE INDEX IF NOT EXISTS idx_poll_options_poll_id ON poll_options(poll_id)",
        "CREATE INDEX IF NOT EXISTS idx_poll_votes_poll_id ON poll_votes(poll_id)",
        "CREATE INDEX IF NOT EXISTS idx_poll_votes_option_id ON poll_votes(option_id)",
        "CREATE INDEX IF NOT EXISTS idx_reports_status_created ON reports(status, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_reports_target ON reports(target_type, target_id)",
        "CREATE INDEX IF NOT EXISTS idx_reports_handler ON reports(handler_admin_id, status, handled_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_notifications_recipient_read ON notifications(recipient_id, is_read, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_notifications_recipient_type_read ON notifications(recipient_id, type, is_read, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_notifications_post ON notifications(post_id)",
        "CREATE INDEX IF NOT EXISTS idx_invite_codes_unused ON admin_invite_codes(used_at, expires_at)",
        "CREATE INDEX IF NOT EXISTS idx_invite_codes_created ON admin_invite_codes(created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_comment_mentions_comment ON comment_mentions(comment_id)",
        "CREATE INDEX IF NOT EXISTS idx_comment_mentions_user ON comment_mentions(user_id)",
    ]

    for statement in index_statements:
        conn.execute(statement)


def _add_column_if_missing(conn, table, column, definition):
    if column not in _column_names(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _strip_illegitimate_anonymous_tag(conn):
    """迁移：把"非树洞君代发但带匿名标签"的旧帖子降级成普通帖。

    表白墙模式下，匿名树洞标签和「🌳 树洞君」账号是绑定的——任何其他
    账号都不应该有匿名标签的帖子。
    历史上（"匿名 tag 直发"阶段）真实用户发过带这个标签的帖子；为了避免
    它们继续夹生地出现在树洞栏目，迁移阶段统一剥离标签，并保留其它标签。
    迁移结果对帖子作者、内容、评论、点赞都无影响。
    """

    rows = conn.execute(
        """
        SELECT p.id, p.tags
        FROM posts p
        JOIN users u ON p.user_id = u.id
        WHERE p.tags LIKE '%匿名树洞%'
          AND u.student_no != ?
        """,
        (TREE_HOLE_SYSTEM_STUDENT_NO,),
    ).fetchall()

    for row in rows:
        cleaned = "、".join(
            tag for tag in (row["tags"] or "").split("、")
            if tag.strip() and tag.strip() != "匿名树洞"
        )
        if not cleaned:
            cleaned = DEFAULT_POST_TAG
        conn.execute(
            "UPDATE posts SET tags = ? WHERE id = ?",
            (cleaned, row["id"]),
        )


def _ensure_tree_hole_tables(conn):
    """匿名树洞投稿表。

    投稿人提交 → 待审 → 树洞管理员审批 → 通过则代发为帖子。
    status 取值：pending / in_review / approved / rejected。
    """

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS tree_hole_submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            submitter_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            images TEXT NOT NULL DEFAULT '[]',
            is_anonymous INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'pending',
            reviewer_id INTEGER,
            reject_reason TEXT NOT NULL DEFAULT '',
            post_id INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
            reviewed_at TIMESTAMP,
            FOREIGN KEY(submitter_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY(reviewer_id) REFERENCES users(id) ON DELETE SET NULL,
            FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_th_subs_status_created
            ON tree_hole_submissions(status, created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_th_subs_submitter_created
            ON tree_hole_submissions(submitter_id, created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_th_subs_post
            ON tree_hole_submissions(post_id);
        """
    )
    _add_column_if_missing(conn, "tree_hole_submissions", "in_review_at", "TIMESTAMP")


def _ensure_poll_tables(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS polls (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER NOT NULL UNIQUE,
            question TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS poll_options (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            poll_id INTEGER NOT NULL,
            option_text TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(poll_id) REFERENCES polls(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS poll_votes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            poll_id INTEGER NOT NULL,
            option_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(poll_id) REFERENCES polls(id) ON DELETE CASCADE,
            FOREIGN KEY(option_id) REFERENCES poll_options(id) ON DELETE CASCADE,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
            UNIQUE(poll_id, user_id)
        );
        """
    )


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
    if not attachment:
        return {
            "path": "",
            "filename": "",
            "size": 0,
            "uploaded_at": None,
            "expires_at": None,
        }

    return {
        "path": str(attachment.get("path") or attachment.get("attachment_path") or "").strip(),
        "filename": str(attachment.get("filename") or attachment.get("attachment_filename") or "").strip(),
        "size": int(attachment.get("size") or attachment.get("attachment_size") or 0),
        "uploaded_at": attachment.get("uploaded_at") or attachment.get("attachment_uploaded_at"),
        "expires_at": attachment.get("expires_at") or attachment.get("attachment_expires_at"),
    }


def _is_admin_student_no(student_no):
    return str(student_no or "").strip() in ADMIN_STUDENT_NOS


def _is_tree_hole_admin_student_no(student_no):
    return str(student_no or "").strip() in TREE_HOLE_ADMIN_STUDENT_NOS


def _sync_post_tags(conn):
    """把旧字段 posts.tag 和队友版字段 posts.tags 双向补齐。"""

    columns = _column_names(conn, "posts")

    if "tag" in columns and "tags" in columns:
        conn.execute(
            """
            UPDATE posts
            SET tags = tag
            WHERE (tags IS NULL OR tags = '' OR tags = '学习讨论' OR tags = '校园生活')
              AND tag IS NOT NULL
              AND tag != ''
            """
        )
        conn.execute(
            """
            UPDATE posts
            SET tag = tags
            WHERE (tag IS NULL OR tag = '')
              AND tags IS NOT NULL
              AND tags != ''
            """
        )


def _migrate_legacy_likes(conn):
    """把旧 post_likes/comment_likes 数据合并到统一 likes 表。"""

    tables = _table_names(conn)

    if "post_likes" in tables:
        columns = _column_names(conn, "post_likes")
        created_at_expr = "created_at" if "created_at" in columns else "datetime('now', 'localtime')"
        conn.execute(
            f"""
            INSERT OR IGNORE INTO likes (target_type, target_id, user_id, created_at)
            SELECT 'post', post_id, user_id, {created_at_expr}
            FROM post_likes
            """
        )

    if "comment_likes" in tables:
        columns = _column_names(conn, "comment_likes")
        created_at_expr = "created_at" if "created_at" in columns else "datetime('now', 'localtime')"
        conn.execute(
            f"""
            INSERT OR IGNORE INTO likes (target_type, target_id, user_id, created_at)
            SELECT 'comment', comment_id, user_id, {created_at_expr}
            FROM comment_likes
            """
        )


def _normalize_follows_schema(conn):
    """兼容队友版 follows.followee_id，补成当前页面使用的 following_id。"""

    columns = _column_names(conn, "follows")

    if "followee_id" in columns and "following_id" not in columns:
        conn.execute("ALTER TABLE follows ADD COLUMN following_id INTEGER")
        conn.execute(
            """
            UPDATE follows
            SET following_id = followee_id
            WHERE following_id IS NULL
            """
        )


def _normalize_likes_schema(conn):
    """兼容旧 likes(post_id,user_id) 结构，升级为统一 target 结构。"""

    tables = _table_names(conn)

    if "likes" not in tables:
        return

    columns = _column_names(conn, "likes")

    if {"target_type", "target_id", "user_id"}.issubset(columns):
        return

    conn.execute("ALTER TABLE likes RENAME TO likes_old")
    conn.execute(
        """
        CREATE TABLE likes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_type TEXT NOT NULL CHECK (target_type IN ('post', 'comment')),
            target_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
            UNIQUE(target_type, target_id, user_id)
        )
        """
    )

    old_columns = _column_names(conn, "likes_old")

    if {"post_id", "user_id"}.issubset(old_columns):
        created_at_expr = "created_at" if "created_at" in old_columns else "datetime('now', 'localtime')"
        conn.execute(
            f"""
            INSERT OR IGNORE INTO likes (target_type, target_id, user_id, created_at)
            SELECT 'post', post_id, user_id, {created_at_expr}
            FROM likes_old
            """
        )

    conn.execute("DROP TABLE likes_old")


def _sync_admin_flags(conn):
    """把数据库中的管理员标记同步为固定学号白名单。"""

    placeholders = ",".join("?" for _ in ADMIN_STUDENT_NOS)
    conn.execute(
        f"""
        UPDATE users
        SET is_admin = CASE
            WHEN student_no IN ({placeholders}) THEN 1
            ELSE 0
        END
        """,
        sorted(ADMIN_STUDENT_NOS),
    )
    conn.execute("UPDATE users SET role = ?", (ROLE_USER,))
    conn.execute(
        f"""
        UPDATE users
        SET role = ?
        WHERE student_no IN ({placeholders})
        """,
        [ROLE_ADMIN, *sorted(ADMIN_STUDENT_NOS)],
    )


def is_valid_student_no(student_no):
    """Return True when the student number is in the allowed range."""

    if not isinstance(student_no, str):
        return False

    if not student_no.isdigit() or len(student_no) != 8:
        return False

    value = int(student_no)
    return STUDENT_NO_MIN <= value <= STUDENT_NO_MAX


def get_user_by_student_no(student_no):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            "SELECT * FROM users WHERE student_no = ?",
            (student_no,),
        ).fetchone()


def get_user_by_id(user_id):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()


def is_student_no_registered(student_no):
    return get_user_by_student_no(student_no) is not None


def create_user(student_no, username, password, avatar=DEFAULT_AVATAR):
    """注册用户；25100081-25100085 自动写入管理员标记。"""

    student_no = student_no.strip()
    username = username.strip()

    if not is_valid_student_no(student_no):
        raise ValueError("学号不在允许注册范围内")

    if not username:
        raise ValueError("昵称不能为空")

    if not password:
        raise ValueError("密码不能为空")

    password_hash = generate_password_hash(password)

    try:
        with closing(get_db_connection()) as conn:
            is_admin_user = 1 if _is_admin_student_no(student_no) else 0
            cursor = conn.execute(
                """
                INSERT INTO users (student_no, username, password_hash, avatar, is_admin, role)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    student_no,
                    username,
                    password_hash,
                    avatar,
                    is_admin_user,
                    ROLE_ADMIN if is_admin_user else ROLE_USER,
                ),
            )
            conn.commit()
            return cursor.lastrowid
    except sqlite3.IntegrityError:
        raise ValueError("该学号已经注册")


def check_user_password(student_no, password):
    user = get_user_by_student_no(student_no)

    if user is None:
        return None

    if not check_password_hash(user["password_hash"], password):
        return None

    return user


def is_admin(user_id):
    """统一管理员判断入口，页面层和公告权限都调用这里。

    仅判断"站点管理员（25100081-25100085）"。
    树洞管理员（25100086-25100090）不是站点 admin，要单独用 is_tree_hole_admin()。
    """

    if not user_id:
        return False

    user = get_user_by_id(user_id)
    return bool(user and _is_admin_student_no(user["student_no"]))


def is_tree_hole_admin(user_id):
    """判断是否为树洞管理员（25100086-25100090）。

    与 is_admin() 互斥：一个 user_id 至多落在一个白名单里。
    """

    if not user_id:
        return False

    user = get_user_by_id(user_id)
    return bool(user and _is_tree_hole_admin_student_no(user["student_no"]))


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

    student_no = str(student_no or "").strip()
    if student_no in ADMIN_STUDENT_NOS:
        return INVITE_ROLE_SITE_ADMIN
    if student_no in TREE_HOLE_ADMIN_STUDENT_NOS:
        return INVITE_ROLE_TREE_HOLE_ADMIN
    return None


def create_admin_invite_code(created_by, role, ttl_hours=INVITE_CODE_DEFAULT_TTL_HOURS):
    """生成一个新邀请码并写库，返回 code 字符串。

    调用方必须先确认 created_by 是 site_admin。本函数只做写入、不校验权限，
    避免在 admin blueprint / 测试场景里耦合 session 状态。
    """

    if role not in (INVITE_ROLE_SITE_ADMIN, INVITE_ROLE_TREE_HOLE_ADMIN):
        raise ValueError("非法的邀请码 role")
    if not isinstance(created_by, int) or created_by <= 0:
        raise ValueError("created_by 必须是已登录的管理员 user_id")
    if not isinstance(ttl_hours, int) or ttl_hours <= 0 or ttl_hours > 24 * 30:
        raise ValueError("ttl_hours 取值范围 1-720 小时")

    # 极小概率 token 撞库时重试 3 次；超过就抛错让上层重试整次请求
    for _ in range(3):
        code = secrets.token_urlsafe(INVITE_CODE_BYTES)
        try:
            with closing(get_db_connection()) as conn:
                conn.execute(
                    """
                    INSERT INTO admin_invite_codes (code, role, created_by, expires_at)
                    VALUES (?, ?, ?, datetime('now', 'localtime', ?))
                    """,
                    (code, role, created_by, f"+{int(ttl_hours)} hours"),
                )
                conn.commit()
            return code
        except sqlite3.IntegrityError:
            continue
    raise RuntimeError("生成邀请码连续撞库，请重试")


def consume_admin_invite_code(code, expected_role):
    """原子消费邀请码（仅标记 used_at，不写 used_by）。

    成功返回 (True, '')，失败返回 (False, 错误原因)。错误原因是面向用户
    的中文提示，注册路由可以直接 flash 给用户。

    设计说明：admin_invite_codes.used_by 是 users(id) 的外键，注册流程
    需要先消费、后建用户（否则学号在段内会先拿到 admin 身份再被发现没码可用）。
    因此本函数只把 used_at 标记为 now（"已用"判据）；用户创建成功后再由
    _patch_invite_code_user() 回填 used_by。
    """

    code = (code or "").strip()
    if not code:
        return False, "请填写邀请码"
    if expected_role not in (INVITE_ROLE_SITE_ADMIN, INVITE_ROLE_TREE_HOLE_ADMIN):
        return False, "学号段不需要邀请码"

    with closing(get_db_connection()) as conn:
        row = conn.execute(
            "SELECT code, role, used_at, expires_at FROM admin_invite_codes WHERE code = ?",
            (code,),
        ).fetchone()

        if row is None:
            return False, "邀请码不存在"
        if row["used_at"] is not None:
            return False, "该邀请码已被使用"

        # SQLite 字符串比较对 'YYYY-MM-DD HH:MM:SS' 是字典序，与时间序一致
        expired_row = conn.execute(
            "SELECT (datetime('now', 'localtime') > ?) AS expired",
            (row["expires_at"],),
        ).fetchone()
        if expired_row["expired"]:
            return False, "该邀请码已过期，请向管理员索取新邀请码"

        if row["role"] != expected_role:
            wanted_label = (
                "站点管理员" if expected_role == INVITE_ROLE_SITE_ADMIN else "树洞管理员"
            )
            return False, f"该邀请码不适用于此学号段（仅{wanted_label}可用）"

        # 原子标记已用：用 used_at IS NULL 防止两个注册请求同时抢同一个码
        cursor = conn.execute(
            """
            UPDATE admin_invite_codes
            SET used_at = datetime('now', 'localtime')
            WHERE code = ? AND used_at IS NULL
            """,
            (code,),
        )
        conn.commit()
        if cursor.rowcount == 0:
            return False, "该邀请码已被使用"

    return True, ""


def _patch_invite_code_user(code, user_id):
    """注册成功后把邀请码的 used_by 补成新用户 id。

    与 consume_admin_invite_code() 配对调用。仅当 used_by 还是 NULL 时才回填，
    避免在异常分支里重复覆盖。
    """

    code = (code or "").strip()
    if not code or not user_id:
        return
    with closing(get_db_connection()) as conn:
        conn.execute(
            """
            UPDATE admin_invite_codes
            SET used_by = ?
            WHERE code = ? AND used_by IS NULL AND used_at IS NOT NULL
            """,
            (user_id, code),
        )
        conn.commit()


def list_admin_invite_codes(limit=20):
    """列出最近 N 个邀请码，给 /admin 面板渲染。

    每行带创建者昵称、使用者昵称、状态：unused / used / expired。
    """

    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            """
            SELECT
                c.code,
                c.role,
                c.created_at,
                c.expires_at,
                c.used_by,
                c.used_at,
                (datetime('now', 'localtime') > c.expires_at) AS expired,
                creator.username AS created_by_name,
                consumer.username AS used_by_name
            FROM admin_invite_codes c
            JOIN users creator ON creator.id = c.created_by
            LEFT JOIN users consumer ON consumer.id = c.used_by
            ORDER BY c.created_at DESC, c.code DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()

    result = []
    for row in rows:
        row_dict = dict(row)
        if row_dict["used_at"]:
            status = "used"
        elif row_dict["expired"]:
            status = "expired"
        else:
            status = "unused"
        role_label = (
            "站点管理员"
            if row_dict["role"] == INVITE_ROLE_SITE_ADMIN
            else "树洞管理员"
        )
        result.append(
            {
                "code": row_dict["code"],
                "role": row_dict["role"],
                "role_label": role_label,
                "created_at": row_dict["created_at"],
                "expires_at": row_dict["expires_at"],
                "created_by_name": row_dict["created_by_name"] or "",
                "used_by_name": row_dict["used_by_name"] or "",
                "used_at": row_dict["used_at"] or "",
                "status": status,
            }
        )
    return result


def has_any_site_admin():
    """bootstrap 例外用：判断库里是否已经存在任何站点管理员账号。"""

    placeholders = ",".join("?" for _ in ADMIN_STUDENT_NOS)
    with closing(get_db_connection()) as conn:
        row = conn.execute(
            f"SELECT 1 FROM users WHERE student_no IN ({placeholders}) LIMIT 1",
            tuple(sorted(ADMIN_STUDENT_NOS)),
        ).fetchone()
    return row is not None


def is_system_tree_hole_user(user_id):
    """判断 user_id 是不是虚拟「树洞君」账号。"""

    if not user_id:
        return False
    user = get_user_by_id(user_id)
    return bool(user and user["student_no"] == TREE_HOLE_SYSTEM_STUDENT_NO)


def get_or_create_tree_hole_system_user():
    """确保「树洞君」虚拟用户存在，返回其 user_id。

    审批通过的投稿用这个 user_id 作为 posts.user_id，
    对外署名都是「🌳 树洞君」。
    """

    user = get_user_by_student_no(TREE_HOLE_SYSTEM_STUDENT_NO)
    if user is not None:
        return user["id"]

    # 直接插入，绕过 create_user 的学号范围校验
    # 密码哈希故意写一个不可登录的标记，谁也不该用这个账号登录
    sentinel_hash = "!disabled:tree_hole_system!"
    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            INSERT INTO users (student_no, username, password_hash, avatar, is_admin, role)
            VALUES (?, ?, ?, ?, 0, ?)
            """,
            (
                TREE_HOLE_SYSTEM_STUDENT_NO,
                TREE_HOLE_SYSTEM_USERNAME,
                sentinel_hash,
                DEFAULT_AVATAR,
                ROLE_USER,
            ),
        )
        conn.commit()
        return cursor.lastrowid


def is_bot_user(user_id):
    """判断 user_id 是不是 AI 机器人「🌊 小浪」。"""

    if not user_id:
        return False
    user = get_user_by_id(user_id)
    return bool(user and user["student_no"] == BOT_SYSTEM_STUDENT_NO)


def get_or_create_bot_user():
    """确保「🌊 小浪」AI 机器人账号存在，返回其 user_id。

    用 ID 不用昵称查询是因为：
    - 防止真实学生用「小浪」昵称冒名
    - 让昵称将来能 rename 也不影响业务代码

    密码哈希同样是哨兵；除了被 @ 触发外，所有写入都从服务端 Python 调用 db.create_*
    直接落库，绕过 HTTP/CSRF。
    """

    user = get_user_by_student_no(BOT_SYSTEM_STUDENT_NO)
    if user is not None:
        return user["id"]

    sentinel_hash = "!disabled:bot_xiaolang!"
    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            INSERT INTO users (student_no, username, password_hash, avatar, is_admin, role, signature)
            VALUES (?, ?, ?, ?, 0, ?, ?)
            """,
            (
                BOT_SYSTEM_STUDENT_NO,
                BOT_SYSTEM_USERNAME,
                sentinel_hash,
                DEFAULT_AVATAR,
                ROLE_USER,
                "AI 机器人。评论里 @ 我可以问我问题，我会基于本帖上下文回答。",
            ),
        )
        conn.commit()
        return cursor.lastrowid


def get_user_role(user_id):
    """返回用户角色；管理员仍以固定学号白名单为准。"""

    if is_admin(user_id):
        return ROLE_ADMIN

    user = get_user_by_id(user_id)

    if user is None:
        return None

    return user["role"] if "role" in user.keys() else ROLE_USER


def set_user_role(user_id, role):
    """兼容队友版接口，但不允许绕过固定管理员学号规则。"""

    if role not in (ROLE_USER, ROLE_ADMIN):
        raise ValueError("Role must be user or admin")

    user = get_user_by_id(user_id)

    if user is None:
        return False

    final_role = ROLE_ADMIN if _is_admin_student_no(user["student_no"]) else ROLE_USER

    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            UPDATE users
            SET role = ?,
                is_admin = ?
            WHERE id = ?
            """,
            (final_role, 1 if final_role == ROLE_ADMIN else 0, user_id),
        )
        conn.commit()
        return cursor.rowcount > 0


def create_post(user_id, title, content, tag=None, tags=None, images=None, attachment=None):
    """创建帖子；支持单/多标签、图片路径列表，以及可选文件分享附件。

    不变量：tags 含「匿名树洞」时，user_id 必须是「树洞君」系统账号。
    这是表白墙模式的核心安全断言——避免任何代码路径绕过审批流程直接
    给真实用户的帖子打上匿名标签。
    """

    if get_user_by_id(user_id) is None:
        raise ValueError("登录状态已失效，请重新登录")

    # 收集所有候选标签做不变量检查
    _candidate_tags = list(tags) if tags else ([tag] if tag else [])
    if any(str(t).strip() == "匿名树洞" for t in _candidate_tags):
        author = get_user_by_id(user_id)
        if author is None or author["student_no"] != TREE_HOLE_SYSTEM_STUDENT_NO:
            raise ValueError("匿名树洞标签只能由树洞君代发的投稿使用")

    title = title.strip()
    content = content.strip()

    if not title:
        raise ValueError("标题不能为空")

    if not content:
        raise ValueError("内容不能为空")

    if tags:
        tag_text = "、".join(str(item).strip() for item in tags if str(item).strip())
    else:
        tag_text = str(tag or DEFAULT_POST_TAG).strip()

    if not tag_text:
        tag_text = DEFAULT_POST_TAG

    attachment_data = normalize_post_attachment(attachment)

    try:
        with closing(get_db_connection()) as conn:
            columns = _column_names(conn, "posts")

            if "tag" in columns:
                cursor = conn.execute(
                    """
                    INSERT INTO posts (
                        user_id, title, content, tag, tags, images,
                        attachment_path, attachment_filename, attachment_size,
                        attachment_uploaded_at, attachment_expires_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id, title, content, tag_text, tag_text, _json_list(images),
                        attachment_data["path"], attachment_data["filename"],
                        attachment_data["size"], attachment_data["uploaded_at"],
                        attachment_data["expires_at"],
                    ),
                )
            else:
                cursor = conn.execute(
                    """
                    INSERT INTO posts (
                        user_id, title, content, tags, images,
                        attachment_path, attachment_filename, attachment_size,
                        attachment_uploaded_at, attachment_expires_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id, title, content, tag_text, _json_list(images),
                        attachment_data["path"], attachment_data["filename"],
                        attachment_data["size"], attachment_data["uploaded_at"],
                        attachment_data["expires_at"],
                    ),
                )

            conn.commit()
            return cursor.lastrowid
    except sqlite3.IntegrityError:
        raise ValueError("登录状态已失效，请重新登录")


def update_post(post_id, user_id, title, content, tags, images):
    """作者编辑自己的帖子：标题/正文/标签/图片。

    强制 WHERE id=? AND user_id=? 鉴权 —— 任何非作者调用（包括管理员、
    匿名树洞贴的真实投稿人）都会 rowcount=0、返回 False。

    匿名树洞不变量同 create_post：tags 含「匿名树洞」时 user_id 必须是
    树洞君账号。因此真实用户编辑时拿不到匿名 tag，而树洞君账号本身就不允许
    走编辑路由（路由层拦截），双保险。

    成功时把 edited_at 写为本地 now，详情页据此渲染"最后编辑 X 前"。
    """

    if not user_id or not post_id:
        return False

    title = (title or "").strip()
    content = (content or "").strip()

    if not title:
        raise ValueError("标题不能为空")
    if not content:
        raise ValueError("内容不能为空")

    # 标签：编辑时绝不允许带匿名 tag（这是表白墙模式的核心安全断言）
    cleaned_tags = [
        str(t).strip() for t in (tags or []) if str(t).strip()
    ]
    if any(t == "匿名树洞" for t in cleaned_tags):
        raise ValueError("匿名树洞标签只能由树洞君代发的投稿使用")

    if not cleaned_tags:
        cleaned_tags = [DEFAULT_POST_TAG]

    tag_text = "、".join(cleaned_tags)

    with closing(get_db_connection()) as conn:
        columns = _column_names(conn, "posts")

        # 保持和 create_post 一致：老库还可能有冗余的 tag 列
        if "tag" in columns:
            cursor = conn.execute(
                """
                UPDATE posts
                SET title = ?,
                    content = ?,
                    tag = ?,
                    tags = ?,
                    images = ?,
                    edited_at = datetime('now', 'localtime')
                WHERE id = ? AND user_id = ?
                """,
                (title, content, tag_text, tag_text, _json_list(images),
                 post_id, user_id),
            )
        else:
            cursor = conn.execute(
                """
                UPDATE posts
                SET title = ?,
                    content = ?,
                    tags = ?,
                    images = ?,
                    edited_at = datetime('now', 'localtime')
                WHERE id = ? AND user_id = ?
                """,
                (title, content, tag_text, _json_list(images),
                 post_id, user_id),
            )
        conn.commit()
        return cursor.rowcount > 0


def delete_poll_by_post(post_id, user_id):
    """作者删除自己帖子上的投票（含选项和投票记录）。

    鉴权方式：先 SELECT posts 验证 user_id 匹配，再删 polls；任何非作者调用
    （包括管理员）都会被拒，与 update_post 风格一致。

    返回 True 表示成功删除一个投票；False 表示该帖不存在、不是该用户的，
    或本来就没投票。
    """

    if not user_id or not post_id:
        return False

    with closing(get_db_connection()) as conn:
        owner = conn.execute(
            "SELECT user_id FROM posts WHERE id = ?",
            (post_id,),
        ).fetchone()
        if owner is None or int(owner["user_id"]) != int(user_id):
            return False

        # polls.post_id 是 UNIQUE，要么 0 个要么 1 个
        poll = conn.execute(
            "SELECT id FROM polls WHERE post_id = ?",
            (post_id,),
        ).fetchone()
        if poll is None:
            return False

        poll_id = poll["id"]
        conn.execute("DELETE FROM poll_votes WHERE poll_id = ?", (poll_id,))
        conn.execute("DELETE FROM poll_options WHERE poll_id = ?", (poll_id,))
        conn.execute("DELETE FROM polls WHERE id = ?", (poll_id,))
        conn.commit()
        return True


def _posts_order_clause(sort_order="latest"):
    if sort_order == "hot":
        return """
            ORDER BY
                (posts.view_count * 0.2
                 + comment_count * 0.3
                 + like_count * 0.5) DESC,
                posts.created_at DESC,
                posts.id DESC
        """

    return "ORDER BY posts.created_at DESC, posts.id DESC"


def get_all_posts(tag=None, keyword=None, search_scope="all", sort_order="latest"):
    with closing(get_db_connection()) as conn:
        sql, params = _build_posts_query(tag=tag, keyword=keyword, search_scope=search_scope)
        sql += " " + _posts_order_clause(sort_order)
        return conn.execute(sql, params).fetchall()


def get_posts_page(tag=None, keyword=None, limit=20, offset=0, search_scope="all", sort_order="latest"):
    """按数据库分页获取帖子，避免首页一次读出所有帖子。"""

    limit = max(int(limit), 1)
    offset = max(int(offset), 0)

    with closing(get_db_connection()) as conn:
        sql, params = _build_posts_query(tag=tag, keyword=keyword, search_scope=search_scope)
        sql += " " + _posts_order_clause(sort_order)
        sql += " LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        return conn.execute(sql, params).fetchall()


def count_posts(tag=None, keyword=None, search_scope="all"):
    with closing(get_db_connection()) as conn:
        sql = """
            SELECT COUNT(*) AS count
            FROM posts
            JOIN users ON posts.user_id = users.id
            WHERE 1 = 1
        """
        params = []

        if tag:
            sql += " AND posts.tags LIKE ?"
            params.append(f"%{tag}%")
        else:
            sql += " AND posts.tags NOT LIKE '%匿名树洞%'"

        if keyword:
            condition, values = _build_keyword_filter(keyword, search_scope)
            sql += f" AND {condition}"
            params.extend(values)

        return conn.execute(sql, params).fetchone()["count"]


def _build_keyword_filter(keyword, search_scope="all"):
    pattern = f"%{keyword}%"

    if search_scope == "title":
        return "posts.title LIKE ?", [pattern]

    if search_scope == "content":
        return "posts.content LIKE ?", [pattern]

    if search_scope == "author":
        return "users.username LIKE ?", [pattern]

    return "(posts.title LIKE ? OR posts.content LIKE ? OR users.username LIKE ?)", [
        pattern,
        pattern,
        pattern,
    ]


def _build_posts_query(tag=None, keyword=None, search_scope="all"):
    sql = """
            SELECT
                posts.id,
                posts.title,
                posts.content,
                posts.images,
                posts.attachment_path,
                posts.attachment_filename,
                posts.attachment_size,
                posts.attachment_uploaded_at,
                posts.attachment_expires_at,
                posts.view_count,
                posts.profile_pinned,
                posts.profile_pinned_at,
                posts.created_at,
                posts.tags AS tag,
                users.id AS user_id,
                users.username,
                users.avatar,
                (
                    SELECT COUNT(*)
                    FROM likes
                    WHERE likes.target_type = 'post'
                      AND likes.target_id = posts.id
                ) AS like_count,
                (
                    SELECT COUNT(*)
                    FROM comments
                    WHERE comments.post_id = posts.id
                ) AS comment_count,
                EXISTS(
                    SELECT 1
                    FROM polls
                    WHERE polls.post_id = posts.id
                ) AS has_poll
            FROM posts
            JOIN users ON posts.user_id = users.id
            WHERE 1 = 1
        """

    params = []

    if tag:
        sql += " AND posts.tags LIKE ?"
        params.append(f"%{tag}%")
    else:
        # 树洞贴只在 /tree-hole（或显式指定 tag=匿名树洞）时可见，
        # 不污染首页瀑布流和其他普通标签筛选。
        sql += " AND posts.tags NOT LIKE '%匿名树洞%'"

    if keyword:
        condition, values = _build_keyword_filter(keyword, search_scope)
        sql += f" AND {condition}"
        params.extend(values)

    return sql, params


# --- AI 检索分词 ---------------------------------------------------------
# 不引入第三方分词库：英文/数字按词切；中文连续汉字段去常见虚词后按 2 字滑窗
# （bigram）。这样"有没有关于课程复习的笔记"能拆出 课程 / 复习 / 笔记 等词，
# 任一命中即返回，避免把整句当成一个 LIKE 子串导致永远搜不到。
_AI_STOP_CHARS = set("的了吗呢吧啊呀嘛哦是有没不我你他她它们这那个些什么怎如何请帮想要能可以并和与或到给做过还就都也很")
_AI_STOP_WORDS = {"什么", "怎么", "如何", "有没有", "可以", "推荐", "查找", "一下",
                  "这个", "那个", "相关", "以及", "还有", "帮我", "告诉", "介绍", "一些"}


def _ai_search_terms(query, max_terms=24):
    """把用户查询拆成检索词列表（去重、限量）。"""

    query = str(query or "").lower()
    terms = []
    seen = set()

    def _add(term):
        if term and term not in seen:
            seen.add(term)
            terms.append(term)

    for token in re.findall(r"[a-z0-9]{2,}", query):
        _add(token)

    for run in re.findall(r"[\u4e00-\u9fff]+", query):
        if len(run) <= 2:
            if run not in _AI_STOP_WORDS:
                _add(run)
            continue
        for i in range(len(run) - 1):
            bigram = run[i:i + 2]
            if bigram[0] in _AI_STOP_CHARS and bigram[1] in _AI_STOP_CHARS:
                continue
            _add(bigram)

    return terms[:max_terms]


def _ai_relevance_sort(rows, terms, text_fields, limit):
    """按命中检索词数重排（相关度优先）；同分保持原有时间倒序。"""
    if not terms:
        return rows[:limit]

    def _score(row):
        data = row if isinstance(row, dict) else dict(row)
        blob = " ".join(str(data.get(f) or "") for f in text_fields).lower()
        return sum(1 for term in terms if term in blob)

    # rows 已按时间倒序；Python 稳定排序 → 同分保持"时间新的在前"
    return sorted(rows, key=_score, reverse=True)[:limit]


def get_ai_public_context(query="", post_id=None, profile_user_id=None, limit=8):
    """Collect public site content for the AI assistant.

    Only public community data is returned. Sensitive records such as password
    hashes, API keys, reports, and admin-only moderation data are intentionally
    excluded.
    """

    # Keep this function read-only and public-data-only. It is the boundary that
    # prevents the AI assistant from seeing passwords, reports, or admin data.
    query = str(query or "").strip()
    limit = max(1, min(int(limit), 12))
    # 把整句拆成检索词，避免"整句当一个 LIKE 子串"导致搜不到任何内容。
    terms = _ai_search_terms(query) if query else []

    def _or_like(columns):
        """terms 里任一词、任一列命中即算；返回 (SQL 片段, 参数列表)。"""
        clauses = []
        like_params = []
        for term in terms:
            like = f"%{term}%"
            clauses.append("(" + " OR ".join(f"{c} LIKE ?" for c in columns) + ")")
            like_params.extend([like] * len(columns))
        return " OR ".join(clauses), like_params

    with closing(get_db_connection()) as conn:
        params = []
        post_filter = ""
        if terms:
            post_ids = _ai_fts_record_ids(conn, "post", terms, limit * 5)
            if post_ids:
                placeholders = ",".join("?" * len(post_ids))
                post_filter = f" AND posts.id IN ({placeholders})"
                params = post_ids
            else:
                frag, params = _or_like(["posts.title", "posts.content", "posts.tags", "users.username"])
                post_filter = f" AND ({frag})"

        posts = conn.execute(
            f"""
            SELECT
                posts.id,
                posts.title,
                posts.content,
                posts.tags AS tag,
                posts.created_at,
                posts.view_count,
                users.id AS user_id,
                users.username,
                (
                    SELECT COUNT(*)
                    FROM comments
                    WHERE comments.post_id = posts.id
                ) AS comment_count,
                (
                    SELECT COUNT(*)
                    FROM likes
                    WHERE likes.target_type = 'post'
                      AND likes.target_id = posts.id
                ) AS like_count
            FROM posts
            JOIN users ON posts.user_id = users.id
            WHERE 1 = 1
            {post_filter}
            ORDER BY posts.created_at DESC, posts.id DESC
            LIMIT ?
            """,
            [*params, limit * 5 if terms else limit],
        ).fetchall()
        posts = _ai_relevance_sort(posts, terms, ("title", "content", "tag", "username"), limit)

        comment_filter = ""
        comment_params = []
        if terms:
            comment_ids = _ai_fts_record_ids(conn, "comment", terms, limit * 5)
            if comment_ids:
                placeholders = ",".join("?" * len(comment_ids))
                comment_filter = f" AND comments.id IN ({placeholders})"
                comment_params = comment_ids
            else:
                frag, comment_params = _or_like(["comments.content", "posts.title", "users.username"])
                comment_filter = f" AND ({frag})"

        comments = conn.execute(
            f"""
            SELECT
                comments.id,
                comments.post_id,
                comments.content,
                comments.created_at,
                posts.title AS post_title,
                users.username
            FROM comments
            JOIN posts ON comments.post_id = posts.id
            JOIN users ON comments.user_id = users.id
            WHERE 1 = 1
              AND comments.private_to_mentions = 0
            {comment_filter}
            ORDER BY comments.created_at DESC, comments.id DESC
            LIMIT ?
            """,
            [*comment_params, limit * 5 if terms else limit],
        ).fetchall()
        comments = _ai_relevance_sort(comments, terms, ("content", "post_title", "username"), limit)

        announcement_filter = ""
        announcement_params = []
        if terms:
            announcement_ids = _ai_fts_record_ids(conn, "announcement", terms, max(3, limit // 2) * 5)
            if announcement_ids:
                placeholders = ",".join("?" * len(announcement_ids))
                announcement_filter = f"WHERE id IN ({placeholders})"
                announcement_params = announcement_ids
            else:
                frag, announcement_params = _or_like(["title", "content"])
                announcement_filter = f"WHERE {frag}"

        announcements = conn.execute(
            f"""
            SELECT id, title, content, created_at
            FROM announcements
            {announcement_filter}
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            [*announcement_params, max(3, limit // 2)],
        ).fetchall()

        # 排除不可登录的系统账号（🌳 树洞君）和 AI 机器人（小浪）：
        # 它们不该被当成"可询问的用户"推荐；树洞君的帖子还是匿名代发帖。
        user_where = "users.student_no NOT IN (?, ?)"
        user_params = [TREE_HOLE_SYSTEM_STUDENT_NO, BOT_SYSTEM_STUDENT_NO]
        if terms:
            frag, frag_params = _or_like(
                ["users.username", "users.signature", "posts.title", "posts.content", "posts.tags"]
            )
            user_where += f" AND ({frag})"
            user_params.extend(frag_params)

        users = conn.execute(
            f"""
            SELECT
                users.id,
                users.username,
                users.signature,
                COUNT(posts.id) AS post_count,
                COALESCE(SUM(posts.view_count), 0) AS total_views
            FROM users
            LEFT JOIN posts ON posts.user_id = users.id
            WHERE {user_where}
            GROUP BY users.id
            ORDER BY post_count DESC, total_views DESC, users.id DESC
            LIMIT ?
            """,
            [*user_params, limit],
        ).fetchall()

        current_post = None
        current_post_comments = []
        if post_id:
            current_post = conn.execute(
                """
                SELECT
                    posts.id,
                    posts.title,
                    posts.content,
                    posts.tags AS tag,
                    posts.created_at,
                    posts.view_count,
                    users.id AS user_id,
                    users.username,
                    (
                        SELECT COUNT(*)
                        FROM comments
                        WHERE comments.post_id = posts.id
                    ) AS comment_count
                FROM posts
                JOIN users ON posts.user_id = users.id
                WHERE posts.id = ?
                """,
                (post_id,),
            ).fetchone()
            current_post_comments = conn.execute(
                """
                SELECT comments.id, comments.post_id, comments.content, comments.created_at, users.username
                FROM comments
                JOIN users ON comments.user_id = users.id
                WHERE comments.post_id = ?
                  AND comments.private_to_mentions = 0
                ORDER BY comments.created_at ASC, comments.id ASC
                LIMIT 12
                """,
                (post_id,),
            ).fetchall()

        profile_user = None
        profile_posts = []
        if profile_user_id:
            profile_user = conn.execute(
                """
                SELECT id, username, signature
                FROM users
                WHERE id = ?
                """,
                (profile_user_id,),
            ).fetchone()
            profile_posts = conn.execute(
                """
                SELECT id, title, content, tags AS tag, created_at, view_count
                FROM posts
                WHERE user_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT 8
                """,
                (profile_user_id,),
            ).fetchall()

    return {
        "posts": posts,
        "comments": comments,
        "announcements": announcements,
        "users": users,
        "current_post": current_post,
        "current_post_comments": current_post_comments,
        "profile_user": profile_user,
        "profile_posts": profile_posts,
    }


def get_post_by_id(post_id):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                posts.id,
                posts.title,
                posts.content,
                posts.images,
                posts.attachment_path,
                posts.attachment_filename,
                posts.attachment_size,
                posts.attachment_uploaded_at,
                posts.attachment_expires_at,
                posts.view_count,
                posts.profile_pinned,
                posts.profile_pinned_at,
                posts.created_at,
                posts.edited_at,
                posts.tags AS tag,
                users.id AS user_id,
                users.username,
                users.student_no,
                users.avatar,
                users.signature,
                (
                    SELECT COUNT(*)
                    FROM likes
                    WHERE likes.target_type = 'post'
                      AND likes.target_id = posts.id
                ) AS like_count,
                (
                    SELECT COUNT(*)
                    FROM comments
                    WHERE comments.post_id = posts.id
                ) AS comment_count
            FROM posts
            JOIN users ON posts.user_id = users.id
            WHERE posts.id = ?
            """,
            (post_id,),
        ).fetchone()


def increment_post_view_count(post_id):
    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            "UPDATE posts SET view_count = view_count + 1 WHERE id = ?",
            (post_id,),
        )
        if cursor.rowcount:
            conn.execute(
                """
                INSERT INTO post_views (post_id, user_id)
                VALUES (?, NULL)
                """,
                (post_id,),
            )
        conn.commit()


def delete_post(post_id):
    with closing(get_db_connection()) as conn:
        tables = _table_names(conn)
        conn.execute(
            """
            DELETE FROM likes
            WHERE target_type = 'comment'
              AND target_id IN (SELECT id FROM comments WHERE post_id = ?)
            """,
            (post_id,),
        )
        conn.execute(
            """
            DELETE FROM likes
            WHERE target_type = 'post'
              AND target_id = ?
            """,
            (post_id,),
        )
        conn.execute("DELETE FROM post_views WHERE post_id = ?", (post_id,))
        if "poll_votes" in tables:
            conn.execute(
                """
                DELETE FROM poll_votes
                WHERE poll_id IN (SELECT id FROM polls WHERE post_id = ?)
                """,
                (post_id,),
            )
        if "poll_options" in tables:
            conn.execute(
                """
                DELETE FROM poll_options
                WHERE poll_id IN (SELECT id FROM polls WHERE post_id = ?)
                """,
                (post_id,),
            )
        if "polls" in tables:
            conn.execute("DELETE FROM polls WHERE post_id = ?", (post_id,))
        if "comment_likes" in tables:
            conn.execute("DELETE FROM comment_likes WHERE comment_id IN (SELECT id FROM comments WHERE post_id = ?)", (post_id,))
        conn.execute("DELETE FROM comments WHERE post_id = ?", (post_id,))
        if "post_likes" in tables:
            conn.execute("DELETE FROM post_likes WHERE post_id = ?", (post_id,))
        conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
        conn.commit()


def normalize_poll_options(options):
    return [
        str(option).strip()
        for option in (options or [])
        if str(option).strip()
    ]


def create_poll(post_id, question, options):
    question = str(question or "").strip()
    option_texts = normalize_poll_options(options)

    if not question:
        raise ValueError("投票题目不能为空")

    if len(option_texts) < 2:
        raise ValueError("投票至少需要 2 个选项")

    if len(option_texts) > 10:
        raise ValueError("投票选项最多 10 个")

    try:
        with closing(get_db_connection()) as conn:
            cursor = conn.execute(
                """
                INSERT INTO polls (post_id, question, created_at)
                VALUES (?, ?, ?)
                """,
                (post_id, question, get_local_timestamp()),
            )
            poll_id = cursor.lastrowid

            for index, option_text in enumerate(option_texts):
                conn.execute(
                    """
                    INSERT INTO poll_options (poll_id, option_text, sort_order)
                    VALUES (?, ?, ?)
                    """,
                    (poll_id, option_text, index),
                )

            conn.commit()
            return poll_id
    except sqlite3.IntegrityError as exc:
        raise ValueError("帖子不存在，或该帖子已经有投票") from exc


def get_poll_by_id(poll_id):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT id, post_id, question, created_at
            FROM polls
            WHERE id = ?
            """,
            (poll_id,),
        ).fetchone()


def get_poll_results(post_id, user_id=None):
    with closing(get_db_connection()) as conn:
        poll = conn.execute(
            """
            SELECT id, post_id, question, created_at
            FROM polls
            WHERE post_id = ?
            """,
            (post_id,),
        ).fetchone()

        if poll is None:
            return None

        options = conn.execute(
            """
            SELECT
                poll_options.id,
                poll_options.option_text,
                poll_options.sort_order,
                COUNT(poll_votes.id) AS vote_count
            FROM poll_options
            LEFT JOIN poll_votes ON poll_votes.option_id = poll_options.id
            WHERE poll_options.poll_id = ?
            GROUP BY poll_options.id
            ORDER BY poll_options.sort_order ASC, poll_options.id ASC
            """,
            (poll["id"],),
        ).fetchall()
        total_votes = sum(int(row["vote_count"]) for row in options)
        voted_option_id = None

        if user_id is not None:
            voted_row = conn.execute(
                """
                SELECT option_id
                FROM poll_votes
                WHERE poll_id = ? AND user_id = ?
                """,
                (poll["id"], user_id),
            ).fetchone()

            if voted_row is not None:
                voted_option_id = voted_row["option_id"]

        option_views = []

        for row in options:
            vote_count = int(row["vote_count"])
            percent = round(vote_count * 100 / total_votes, 1) if total_votes else 0
            option_views.append(
                {
                    "id": row["id"],
                    "text": row["option_text"],
                    "vote_count": vote_count,
                    "percent": percent,
                }
            )

        return {
            "id": poll["id"],
            "post_id": poll["post_id"],
            "question": poll["question"],
            "created_at": poll["created_at"],
            "total_votes": total_votes,
            "user_voted_option_id": voted_option_id,
            "options": option_views,
        }


def vote_poll(poll_id, option_id, user_id):
    with closing(get_db_connection()) as conn:
        option = conn.execute(
            """
            SELECT poll_id
            FROM poll_options
            WHERE id = ?
            """,
            (option_id,),
        ).fetchone()

        if option is None or int(option["poll_id"]) != int(poll_id):
            raise ValueError("投票选项不存在")

        try:
            conn.execute(
                """
                INSERT INTO poll_votes (poll_id, option_id, user_id, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (poll_id, option_id, user_id, get_local_timestamp()),
            )
            conn.commit()
            return True
        except sqlite3.IntegrityError as exc:
            raise ValueError("你已经参与过这个投票") from exc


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

    content = str(content or "").strip()
    images_json = _json_list(images)

    if not content and images_json == "[]":
        raise ValueError("评论内容和图片不能同时为空")

    if reply_to not in (None, ""):
        parent_id = reply_to

    if parent_id == "":
        parent_id = None

    # 私聊评论必须至少 @ 了一个人；前端也防御，但后端必须兜底，否则
    # 私聊评论"没人能看"形同删除——除非 admin 进去看。
    mention_user_ids = [int(uid) for uid in (mention_user_ids or []) if uid]
    if private_to_mentions and not mention_user_ids:
        raise ValueError("私聊评论必须至少 @ 一个用户")

    with closing(get_db_connection()) as conn:
        if conn.execute("SELECT id FROM posts WHERE id = ?", (post_id,)).fetchone() is None:
            raise ValueError("帖子不存在")

        if parent_id is not None:
            parent = conn.execute(
                "SELECT post_id FROM comments WHERE id = ?",
                (parent_id,),
            ).fetchone()

            if parent is None:
                raise ValueError("回复的评论不存在")

            if int(parent["post_id"]) != int(post_id):
                raise ValueError("不能回复其他帖子的评论")

        cursor = conn.execute(
            """
            INSERT INTO comments (post_id, user_id, parent_id, content, images,
                                  posted_as_submitter, private_to_mentions)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (post_id, user_id, parent_id, content, images_json,
             1 if posted_as_submitter else 0,
             1 if private_to_mentions else 0),
        )
        comment_id = cursor.lastrowid

        # 同评论多次 @ 同一人只算一行（UNIQUE 约束兜底）
        for uid in set(mention_user_ids):
            conn.execute(
                "INSERT OR IGNORE INTO comment_mentions (comment_id, user_id) VALUES (?, ?)",
                (comment_id, uid),
            )

        conn.commit()
        return comment_id


def get_user_id_by_username(username):
    """按昵称精确匹配返回 user_id；找不到返回 None。

    仅用于 @ 解析：昵称在 schema 里没强制唯一，但站内规则只允许唯一昵称
    （注册时校验）；这里如果命中多条，返回最早注册的那个，记录一条日志。
    """

    name = (username or "").strip()
    if not name:
        return None

    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            "SELECT id FROM users WHERE username = ? ORDER BY id ASC LIMIT 2",
            (name,),
        ).fetchall()

    if not rows:
        return None
    return int(rows[0]["id"])


def list_post_participants(post_id):
    """返回这条帖子的 @ 候选用户列表。

    候选 = 楼主 + 所有评论过的用户（去重，按最近发言时间倒序）+「🌊 小浪」AI 机器人。
    bot 始终排在列表末尾，方便用户区分人和 AI；不重复（如果有真人凑巧叫这个名字也不会冲突，
    bot 是按 user_id 加入的）。
    树洞贴永远返回空列表（强约束：树洞贴禁用 @ 和 bot 触发）。
    返回 [{"id": int, "username": str}, ...]。
    """

    with closing(get_db_connection()) as conn:
        post_row = conn.execute(
            "SELECT user_id, tags FROM posts WHERE id = ?",
            (post_id,),
        ).fetchone()
        if post_row is None:
            return []

        tags = (post_row["tags"] or "")
        if "匿名" in tags:
            return []

        rows = conn.execute(
            """
            SELECT users.id AS id, users.username AS username,
                   MAX(activity_time) AS last_at
            FROM (
                SELECT user_id, created_at AS activity_time
                FROM comments
                WHERE post_id = ?
                UNION ALL
                SELECT ? AS user_id, NULL AS activity_time
            ) AS activity
            JOIN users ON users.id = activity.user_id
            GROUP BY users.id, users.username
            ORDER BY CASE WHEN last_at IS NULL THEN 1 ELSE 0 END,
                     last_at DESC,
                     users.id ASC
            """,
            (post_id, post_row["user_id"]),
        ).fetchall()

    candidates = [{"id": int(r["id"]), "username": r["username"]} for r in rows]

    # 末尾追加 bot 账号（如果它不在 candidates 里）。
    # bot 极少自己评论触发自己，所以正常情况下它不会因为"评论过本帖"进列表，
    # 但万一未来支持 bot 主动发起评论，这里去重避免重复出现。
    bot_user = get_user_by_student_no(BOT_SYSTEM_STUDENT_NO)
    if bot_user is not None:
        bot_id = int(bot_user["id"])
        if not any(c["id"] == bot_id for c in candidates):
            candidates.append({"id": bot_id, "username": bot_user["username"]})

    return candidates


def get_comment_mentions(comment_id):
    """返回某条评论 @ 了哪些用户：[{"id": int, "username": str}, ...]。"""

    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            """
            SELECT users.id AS id, users.username AS username
            FROM comment_mentions
            JOIN users ON users.id = comment_mentions.user_id
            WHERE comment_mentions.comment_id = ?
            ORDER BY users.id ASC
            """,
            (comment_id,),
        ).fetchall()
    return [{"id": int(r["id"]), "username": r["username"]} for r in rows]


def get_mentions_for_post(post_id):
    """一次取本帖所有评论的 mention map: {comment_id: [{id, username}, ...]}。

    用在详情页渲染时，避免逐条 SELECT 形成 N+1。
    """

    result = {}
    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            """
            SELECT comment_mentions.comment_id AS cid,
                   users.id AS uid, users.username AS uname
            FROM comment_mentions
            JOIN comments ON comments.id = comment_mentions.comment_id
            JOIN users ON users.id = comment_mentions.user_id
            WHERE comments.post_id = ?
            ORDER BY comment_mentions.comment_id ASC, users.id ASC
            """,
            (post_id,),
        ).fetchall()
    for row in rows:
        result.setdefault(int(row["cid"]), []).append(
            {"id": int(row["uid"]), "username": row["uname"]}
        )
    return result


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

    if not int(comment_row.get("private_to_mentions") or 0):
        return True
    if not viewer_user_id:
        return False
    viewer_user_id = int(viewer_user_id)
    if int(comment_row["user_id"]) == viewer_user_id:
        return True
    if is_admin(viewer_user_id):
        return True

    with closing(get_db_connection()) as conn:
        hit = conn.execute(
            """
            SELECT 1 FROM comment_mentions
            WHERE comment_id = ? AND user_id = ?
            """,
            (comment_row["id"], viewer_user_id),
        ).fetchone()
    return hit is not None


def get_comments_by_post(post_id):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                comments.id,
                comments.post_id,
                comments.user_id,
                comments.parent_id,
                comments.content,
                comments.images,
                comments.created_at,
                comments.posted_as_submitter,
                comments.private_to_mentions,
                users.username,
                users.avatar,
                (
                    SELECT COUNT(*)
                    FROM likes
                    WHERE likes.target_type = 'comment'
                      AND likes.target_id = comments.id
                ) AS like_count
            FROM comments
            JOIN users ON comments.user_id = users.id
            WHERE comments.post_id = ?
            ORDER BY comments.created_at ASC, comments.id ASC
            """,
            (post_id,),
        ).fetchall()


def get_comments_by_post_id(post_id):
    return get_comments_by_post(post_id)


def get_comment_by_id(comment_id):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                comments.id,
                comments.post_id,
                comments.user_id,
                comments.parent_id,
                comments.content,
                comments.images,
                comments.created_at,
                comments.private_to_mentions,
                users.username,
                users.avatar
            FROM comments
            JOIN users ON comments.user_id = users.id
            WHERE comments.id = ?
            """,
            (comment_id,),
        ).fetchone()


def delete_comment(comment_id):
    """Delete one comment and all nested replies, then return its post id.

    The comments UI supports replies of replies, so deleting only the parent
    would either leave broken children or depend on whichever foreign-key rule
    the local database happened to be created with. A recursive CTE keeps this
    behavior consistent across old and new database files.
    """

    with closing(get_db_connection()) as conn:
        comment = conn.execute(
            "SELECT id, post_id FROM comments WHERE id = ?",
            (comment_id,),
        ).fetchone()

        if comment is None:
            return None

        subtree_rows = conn.execute(
            """
            WITH RECURSIVE comment_tree(id) AS (
                SELECT id
                FROM comments
                WHERE id = ?

                UNION ALL

                SELECT comments.id
                FROM comments
                JOIN comment_tree ON comments.parent_id = comment_tree.id
            )
            SELECT id
            FROM comment_tree
            """,
            (comment_id,),
        ).fetchall()

        comment_ids = [row["id"] for row in subtree_rows]

        if comment_ids:
            placeholders = ",".join("?" for _ in comment_ids)
            conn.execute(
                f"""
                DELETE FROM likes
                WHERE target_type = 'comment'
                  AND target_id IN ({placeholders})
                """,
                [str(item) for item in comment_ids],
            )
            conn.execute(
                f"DELETE FROM comments WHERE id IN ({placeholders})",
                comment_ids,
            )

        conn.commit()
        return comment["post_id"]


def create_report(target_type, target_id, reporter_id, reason):
    """Create a moderation report for a post or comment."""

    if target_type not in ("post", "comment"):
        raise ValueError("举报对象类型不正确")

    reason = str(reason or "").strip()

    if not reason:
        raise ValueError("请填写举报原因")

    if len(reason) > 300:
        raise ValueError("举报原因不能超过 300 字")

    with closing(get_db_connection()) as conn:
        if target_type == "post":
            target = conn.execute(
                "SELECT id FROM posts WHERE id = ?",
                (target_id,),
            ).fetchone()
        else:
            target = conn.execute(
                "SELECT id FROM comments WHERE id = ?",
                (target_id,),
            ).fetchone()

        if target is None:
            raise ValueError("举报对象不存在")

        cursor = conn.execute(
            """
            INSERT INTO reports (
                target_type, target_id, reporter_id, reason, status, created_at
            )
            VALUES (?, ?, ?, ?, 'pending', ?)
            """,
            (target_type, target_id, reporter_id, reason, get_local_timestamp()),
        )
        conn.commit()
        return cursor.lastrowid


def count_pending_reports():
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM reports
            WHERE status = 'pending'
            """
        ).fetchone()["count"]


def get_recent_reports(limit=8):
    """供 /admin 首页「最近举报」分区使用。

    排序：pending(0) → in_review(1) → 其它已处理(2)，同档内按 created_at DESC。
    这样即便有 8 条历史已处理 + 1 条新 pending，新 pending 也会顶在第一行——
    admin 一眼能扫到「现在还有谁等着处理」。
    需要查全部历史时仍走 /admin/notifications（limit=120，不分状态排序）。
    """

    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                reports.id,
                reports.target_type,
                reports.target_id,
                CASE
                    WHEN reports.target_type = 'post' THEN reports.target_id
                    ELSE comments.post_id
                END AS post_id,
                reports.reason,
                reports.status,
                reports.created_at,
                users.username AS reporter_name
            FROM reports
            JOIN users ON reports.reporter_id = users.id
            LEFT JOIN comments
                ON reports.target_type = 'comment'
               AND reports.target_id = comments.id
            ORDER BY
                CASE reports.status
                    WHEN 'pending'   THEN 0
                    WHEN 'in_review' THEN 1
                    ELSE 2
                END,
                reports.created_at DESC,
                reports.id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()


def get_admin_user_ids():
    """返回固定管理员白名单中已经注册的用户 id。"""

    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            """
            SELECT id
            FROM users
            WHERE student_no IN ({})
            ORDER BY student_no ASC
            """.format(",".join("?" for _ in ADMIN_STUDENT_NOS)),
            tuple(ADMIN_STUDENT_NOS),
        ).fetchall()
        return [row["id"] for row in rows]


def get_tree_hole_admin_user_ids():
    """返回树洞管理员白名单中已经注册的用户 id。"""

    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            """
            SELECT id
            FROM users
            WHERE student_no IN ({})
            ORDER BY student_no ASC
            """.format(",".join("?" for _ in TREE_HOLE_ADMIN_STUDENT_NOS)),
            tuple(TREE_HOLE_ADMIN_STUDENT_NOS),
        ).fetchall()
        return [row["id"] for row in rows]


def get_report_by_id(report_id):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                reports.id,
                reports.target_type,
                reports.target_id,
                reports.reporter_id,
                reports.reason,
                reports.status,
                reports.handler_admin_id,
                reports.handled_at,
                reports.resolution,
                reports.admin_note,
                reports.in_review_at,
                reports.created_at,
                reporters.username AS reporter_name,
                handlers.username AS handler_admin_name,
                CASE
                    WHEN reports.target_type = 'post' THEN reports.target_id
                    ELSE comments.post_id
                END AS post_id,
                CASE
                    WHEN reports.target_type = 'post' THEN posts.title
                    ELSE comment_posts.title
                END AS target_title,
                CASE
                    WHEN reports.target_type = 'post' THEN posts.user_id
                    ELSE comments.user_id
                END AS target_owner_id,
                CASE
                    WHEN reports.target_type = 'post' THEN post_authors.username
                    ELSE comment_authors.username
                END AS target_owner_name
            FROM reports
            JOIN users AS reporters ON reports.reporter_id = reporters.id
            LEFT JOIN users AS handlers ON reports.handler_admin_id = handlers.id
            LEFT JOIN posts ON reports.target_type = 'post'
                AND reports.target_id = posts.id
            LEFT JOIN users AS post_authors ON posts.user_id = post_authors.id
            LEFT JOIN comments ON reports.target_type = 'comment'
                AND reports.target_id = comments.id
            LEFT JOIN posts AS comment_posts ON comments.post_id = comment_posts.id
            LEFT JOIN users AS comment_authors ON comments.user_id = comment_authors.id
            WHERE reports.id = ?
            """,
            (report_id,),
        ).fetchone()


def get_reports_for_admin(status=None, limit=80):
    where = ""
    params = []

    if status:
        if isinstance(status, (list, tuple, set)):
            normalized = [str(item) for item in status]
            where = "WHERE reports.status IN ({})".format(",".join("?" for _ in normalized))
            params.extend(normalized)
        else:
            where = "WHERE reports.status = ?"
            params.append(str(status))

    params.append(int(limit))

    with closing(get_db_connection()) as conn:
        return conn.execute(
            f"""
            SELECT
                reports.id,
                reports.target_type,
                reports.target_id,
                reports.reporter_id,
                reports.reason,
                reports.status,
                reports.handler_admin_id,
                reports.handled_at,
                reports.resolution,
                reports.admin_note,
                reports.in_review_at,
                reports.created_at,
                reporters.username AS reporter_name,
                handlers.username AS handler_admin_name,
                CASE
                    WHEN reports.target_type = 'post' THEN reports.target_id
                    ELSE comments.post_id
                END AS post_id,
                CASE
                    WHEN reports.target_type = 'post' THEN posts.title
                    ELSE comment_posts.title
                END AS target_title,
                CASE
                    WHEN reports.target_type = 'post' THEN posts.user_id
                    ELSE comments.user_id
                END AS target_owner_id,
                CASE
                    WHEN reports.target_type = 'post' THEN post_authors.username
                    ELSE comment_authors.username
                END AS target_owner_name
            FROM reports
            JOIN users AS reporters ON reports.reporter_id = reporters.id
            LEFT JOIN users AS handlers ON reports.handler_admin_id = handlers.id
            LEFT JOIN posts ON reports.target_type = 'post'
                AND reports.target_id = posts.id
            LEFT JOIN users AS post_authors ON posts.user_id = post_authors.id
            LEFT JOIN comments ON reports.target_type = 'comment'
                AND reports.target_id = comments.id
            LEFT JOIN posts AS comment_posts ON comments.post_id = comment_posts.id
            LEFT JOIN users AS comment_authors ON comments.user_id = comment_authors.id
            {where}
            ORDER BY
                CASE reports.status
                    WHEN 'pending' THEN 0
                    WHEN 'in_review' THEN 1
                    ELSE 2
                END,
                reports.created_at DESC,
                reports.id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()


def mark_report_in_review(report_id, admin_id):
    """原子认领一条待处理举报。"""

    if not is_admin(admin_id):
        raise PermissionError("只有管理员才能处理举报")

    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            UPDATE reports
            SET status = 'in_review',
                handler_admin_id = ?,
                in_review_at = datetime('now', 'localtime')
            WHERE id = ? AND status = 'pending'
            """,
            (admin_id, report_id),
        )
        conn.commit()
        return cursor.rowcount == 1


def release_report_review(report_id, admin_id):
    """审核人主动放弃举报处理，恢复为待处理。"""

    if not is_admin(admin_id):
        raise PermissionError("只有管理员才能处理举报")

    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            UPDATE reports
            SET status = 'pending',
                handler_admin_id = NULL,
                in_review_at = NULL
            WHERE id = ?
              AND status = 'in_review'
              AND handler_admin_id = ?
            """,
            (report_id, admin_id),
        )
        conn.commit()
        return cursor.rowcount == 1


def resolve_report(report_id, admin_id, resolution, admin_note=""):
    """原子完成已被当前管理员认领的举报。"""

    if not is_admin(admin_id):
        raise PermissionError("只有管理员才能处理举报")

    if resolution not in ("deleted", "rejected"):
        raise ValueError("处理结果不正确")

    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            UPDATE reports
            SET status = ?,
                handler_admin_id = ?,
                handled_at = datetime('now', 'localtime'),
                resolution = ?,
                admin_note = ?
            WHERE id = ?
              AND status = 'in_review'
              AND handler_admin_id = ?
            """,
            (
                resolution,
                admin_id,
                resolution,
                str(admin_note or "").strip()[:300],
                report_id,
                admin_id,
            ),
        )
        conn.commit()

    return cursor.rowcount == 1, get_report_by_id(report_id)


def reopen_report_review(report_id, admin_id, resolution):
    """删除被举报内容失败时，把本次处理恢复为审核中。"""

    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            UPDATE reports
            SET status = 'in_review',
                handled_at = NULL,
                resolution = '',
                admin_note = ''
            WHERE id = ?
              AND status = ?
              AND handler_admin_id = ?
            """,
            (report_id, resolution, admin_id),
        )
        conn.commit()
        return cursor.rowcount == 1


def create_notifications(notification_items):
    """Insert several validated notifications in one SQLite transaction.

    Each item is a mapping with the same fields accepted by create_notification.
    Returning a count keeps fan-out callers independent from SQLite row ids.
    """

    prepared = []
    for item in notification_items or []:
        recipient_id = item.get("recipient_id")
        actor_id = item.get("actor_id")
        message = str(item.get("message") or "").strip()
        if not recipient_id or int(recipient_id) == int(actor_id or 0) or not message:
            continue
        prepared.append((
            int(recipient_id),
            actor_id,
            str(item.get("notification_type") or "system"),
            item.get("post_id"),
            item.get("comment_id"),
            message[:240],
        ))

    if not prepared:
        return 0

    recipient_ids = sorted({row[0] for row in prepared})
    placeholders = ",".join("?" for _ in recipient_ids)
    with closing(get_db_connection()) as conn:
        valid_ids = {
            row["id"] for row in conn.execute(
                f"SELECT id FROM users WHERE id IN ({placeholders})",
                recipient_ids,
            ).fetchall()
        }
        rows = [row for row in prepared if row[0] in valid_ids]
        if not rows:
            return 0
        conn.executemany(
            """
            INSERT INTO notifications (
                recipient_id, actor_id, type, post_id, comment_id, message
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()
        return len(rows)


def create_notification(recipient_id, actor_id, notification_type, message, post_id=None, comment_id=None):
    """Create a user notification; self-notifications are ignored."""

    if not recipient_id or int(recipient_id) == int(actor_id or 0):
        return None

    message = str(message or "").strip()

    if not message:
        return None

    with closing(get_db_connection()) as conn:
        recipient = conn.execute(
            "SELECT id FROM users WHERE id = ?",
            (recipient_id,),
        ).fetchone()

        if recipient is None:
            return None

        cursor = conn.execute(
            """
            INSERT INTO notifications (
                recipient_id, actor_id, type, post_id, comment_id, message
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                recipient_id,
                actor_id,
                str(notification_type or "system"),
                post_id,
                comment_id,
                message[:240],
            ),
        )
        conn.commit()
        return cursor.lastrowid


def get_unread_notification_count(user_id):
    if not user_id:
        return 0

    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM notifications
            WHERE recipient_id = ? AND is_read = 0
            """,
            (user_id,),
        ).fetchone()["count"]


def get_notifications_by_user(user_id, limit=50):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                notifications.id,
                notifications.type,
                notifications.post_id,
                notifications.comment_id,
                notifications.message,
                notifications.is_read,
                notifications.created_at,
                actors.username AS actor_name,
                posts.title AS post_title
            FROM notifications
            LEFT JOIN users AS actors ON notifications.actor_id = actors.id
            LEFT JOIN posts ON notifications.post_id = posts.id
            WHERE notifications.recipient_id = ?
            ORDER BY notifications.created_at DESC, notifications.id DESC
            LIMIT ?
            """,
            (user_id, int(limit)),
        ).fetchall()


def mark_notifications_read(user_id, types=None):
    """把当前用户的通知标记为已读。

    types: None / 空 → 全部已读；非空 iterable → 仅该 type 集合范围。
    types 用集合方式过滤是为了让前端「这类全部已读」一次清掉同 type，
    不需要每个通知 id 都单点。
    """

    if not user_id:
        return

    with closing(get_db_connection()) as conn:
        if types:
            type_list = [str(t) for t in types if str(t).strip()]
            if not type_list:
                return
            placeholders = ",".join("?" for _ in type_list)
            conn.execute(
                f"""
                UPDATE notifications
                SET is_read = 1
                WHERE recipient_id = ?
                  AND is_read = 0
                  AND type IN ({placeholders})
                """,
                (user_id, *type_list),
            )
        else:
            conn.execute(
                """
                UPDATE notifications
                SET is_read = 1
                WHERE recipient_id = ?
                """,
                (user_id,),
            )
        conn.commit()


def mark_one_notification_read(user_id, notif_id):
    """单条标已读。只更新 recipient_id 匹配的那一条，防止越权改别人的通知。

    返回 True/False：True 表示找到且已确保它处于已读状态；False 表示该通知不
    存在或不属于该用户（路由可以据此返回 404）。
    """

    if not user_id or not notif_id:
        return False

    with closing(get_db_connection()) as conn:
        row = conn.execute(
            "SELECT id FROM notifications WHERE id = ? AND recipient_id = ?",
            (notif_id, user_id),
        ).fetchone()
        if row is None:
            return False

        conn.execute(
            """
            UPDATE notifications
            SET is_read = 1
            WHERE id = ? AND recipient_id = ?
            """,
            (notif_id, user_id),
        )
        conn.commit()
        return True


def is_comment_in_post(comment_id, post_id):
    with closing(get_db_connection()) as conn:
        row = conn.execute(
            "SELECT id FROM comments WHERE id = ? AND post_id = ?",
            (comment_id, post_id),
        ).fetchone()
        return row is not None


def get_liked_comment_ids(user_id, comment_ids):
    if not user_id or not comment_ids:
        return set()

    placeholders = ",".join("?" for _ in comment_ids)

    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            f"""
            SELECT target_id AS comment_id
            FROM likes
            WHERE user_id = ?
            AND target_type = 'comment'
            AND target_id IN ({placeholders})
            """,
            [user_id, *comment_ids],
        ).fetchall()

    return {row["comment_id"] for row in rows}


def toggle_like(user_id, target_type, target_id):
    """切换点赞状态；target_type 仅支持 post/comment。"""

    if target_type not in ("post", "comment"):
        raise ValueError("target_type 仅支持 post 或 comment")

    with closing(get_db_connection()) as conn:
        existing = conn.execute(
            """
            SELECT id
            FROM likes
            WHERE target_type = ?
              AND target_id = ?
              AND user_id = ?
            """,
            (target_type, target_id, user_id),
        ).fetchone()

        if existing:
            conn.execute(
                "DELETE FROM likes WHERE id = ?",
                (existing["id"],),
            )
            action = "unliked"
        else:
            conn.execute(
                """
                INSERT INTO likes (target_type, target_id, user_id)
                VALUES (?, ?, ?)
                """,
                (target_type, target_id, user_id),
            )
            action = "liked"

        conn.commit()
        return action


def get_like_count(target_type, target_id):
    if target_type not in ("post", "comment"):
        return 0

    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM likes
            WHERE target_type = ?
              AND target_id = ?
            """,
            (target_type, target_id),
        ).fetchone()["count"]


def is_liked(user_id, target_type, target_id):
    if not user_id or target_type not in ("post", "comment"):
        return False

    with closing(get_db_connection()) as conn:
        row = conn.execute(
            """
            SELECT id
            FROM likes
            WHERE target_type = ?
              AND target_id = ?
              AND user_id = ?
            """,
            (target_type, target_id, user_id),
        ).fetchone()
        return row is not None


def like_post(post_id, user_id):
    try:
        with closing(get_db_connection()) as conn:
            conn.execute(
                """
                INSERT INTO likes (target_type, target_id, user_id)
                VALUES ('post', ?, ?)
                """,
                (post_id, user_id),
            )
            conn.commit()
            return True
    except sqlite3.IntegrityError:
        return False


def like_comment(comment_id, user_id):
    try:
        with closing(get_db_connection()) as conn:
            conn.execute(
                """
                INSERT INTO likes (target_type, target_id, user_id)
                VALUES ('comment', ?, ?)
                """,
                (comment_id, user_id),
            )
            conn.commit()
            return True
    except sqlite3.IntegrityError:
        return False


def get_user_profile(user_id):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                users.id,
                users.student_no,
                users.username,
                users.avatar,
                users.background_image,
                users.signature,
                users.created_at,
                (
                    SELECT COUNT(*)
                    FROM posts
                    WHERE posts.user_id = users.id
                ) AS post_count,
                (
                    SELECT COUNT(*)
                    FROM follows
                    WHERE follows.following_id = users.id
                ) AS fan_count,
                (
                    SELECT COUNT(*)
                    FROM follows
                    WHERE follows.follower_id = users.id
                ) AS following_count,
                (
                    SELECT COUNT(*)
                    FROM likes
                    JOIN posts ON likes.target_id = posts.id
                    WHERE posts.user_id = users.id
                      AND likes.target_type = 'post'
                ) AS total_likes
            FROM users
            WHERE users.id = ?
            """,
            (user_id,),
        ).fetchone()


def get_posts_by_user(user_id):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                posts.id,
                posts.title,
                posts.tags AS tag,
                posts.images,
                posts.view_count,
                posts.profile_pinned,
                posts.profile_pinned_at,
                posts.created_at,
                (
                    SELECT COUNT(*)
                    FROM likes
                    WHERE likes.target_type = 'post'
                      AND likes.target_id = posts.id
                ) AS like_count,
                (
                    SELECT COUNT(*)
                    FROM comments
                    WHERE comments.post_id = posts.id
                ) AS comment_count
            FROM posts
            WHERE posts.user_id = ?
            ORDER BY posts.profile_pinned DESC,
                     posts.profile_pinned_at DESC,
                     posts.created_at DESC,
                     posts.id DESC
            """,
            (user_id,),
        ).fetchall()


def set_profile_pin(post_id, user_id, pinned, max_pins=3):
    """Allow an author to pin or unpin their own post on their profile."""

    with closing(get_db_connection()) as conn:
        post = conn.execute(
            "SELECT id, user_id FROM posts WHERE id = ?",
            (post_id,),
        ).fetchone()

        if post is None:
            raise ValueError("帖子不存在")

        if int(post["user_id"]) != int(user_id):
            raise PermissionError("只能置顶自己发布的帖子")

        if pinned:
            pinned_count = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM posts
                WHERE user_id = ? AND profile_pinned = 1 AND id != ?
                """,
                (user_id, post_id),
            ).fetchone()["count"]

            if pinned_count >= max_pins:
                raise ValueError(f"个人主页最多置顶 {max_pins} 篇帖子")

            conn.execute(
                """
                UPDATE posts
                SET profile_pinned = 1,
                    profile_pinned_at = datetime('now', 'localtime')
                WHERE id = ?
                """,
                (post_id,),
            )
        else:
            conn.execute(
                """
                UPDATE posts
                SET profile_pinned = 0,
                    profile_pinned_at = NULL
                WHERE id = ?
                """,
                (post_id,),
            )

        conn.commit()


def get_topic_pins_for_post(post_id):
    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            """
            SELECT tag
            FROM topic_pins
            WHERE post_id = ?
            ORDER BY created_at DESC, id DESC
            """,
            (post_id,),
        ).fetchall()

    return [row["tag"] for row in rows]


def get_pinned_posts_by_tag(tag, limit=3):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                posts.id,
                posts.title,
                posts.content,
                posts.tags AS tag,
                posts.images,
                posts.view_count,
                posts.created_at,
                users.id AS user_id,
                users.username,
                users.avatar,
                topic_pins.created_at AS topic_pinned_at,
                (
                    SELECT COUNT(*)
                    FROM likes
                    WHERE likes.target_type = 'post'
                      AND likes.target_id = posts.id
                ) AS like_count,
                (
                    SELECT COUNT(*)
                    FROM comments
                    WHERE comments.post_id = posts.id
                ) AS comment_count
            FROM topic_pins
            JOIN posts ON topic_pins.post_id = posts.id
            JOIN users ON posts.user_id = users.id
            WHERE topic_pins.tag = ?
            ORDER BY topic_pins.created_at DESC, posts.id DESC
            LIMIT ?
            """,
            (tag, int(limit)),
        ).fetchall()


def get_all_topic_pins(limit=50):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                topic_pins.tag,
                topic_pins.post_id,
                topic_pins.created_at AS pinned_at,
                posts.title,
                posts.user_id,
                users.username,
                admins.username AS pinned_by_name
            FROM topic_pins
            JOIN posts ON topic_pins.post_id = posts.id
            JOIN users ON posts.user_id = users.id
            JOIN users AS admins ON topic_pins.pinned_by = admins.id
            ORDER BY topic_pins.created_at DESC, topic_pins.id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()


def set_topic_pin(post_id, tag, admin_id, pinned):
    """Allow admins to pin or unpin a post inside one of its own topics."""

    if not is_admin(admin_id):
        raise PermissionError("只有管理员才能设置专题置顶")

    tag = str(tag or "").strip()

    with closing(get_db_connection()) as conn:
        post = conn.execute(
            "SELECT id, tags FROM posts WHERE id = ?",
            (post_id,),
        ).fetchone()

        if post is None:
            raise ValueError("帖子不存在")

        post_tags = [item.strip() for item in str(post["tags"] or "").split("、") if item.strip()]

        if tag not in post_tags:
            raise ValueError("只能在帖子已有专题中置顶")

        if pinned:
            conn.execute(
                """
                INSERT OR IGNORE INTO topic_pins (tag, post_id, pinned_by)
                VALUES (?, ?, ?)
                """,
                (tag, post_id, admin_id),
            )
        else:
            conn.execute(
                """
                DELETE FROM topic_pins
                WHERE tag = ? AND post_id = ?
                """,
                (tag, post_id),
            )

        conn.commit()


def get_all_posts_with_stats():
    """兼容队友版接口：返回带统计数据的帖子列表。"""

    return get_all_posts()


def update_signature(user_id, signature):
    signature = signature.strip() or DEFAULT_SIGNATURE

    with closing(get_db_connection()) as conn:
        conn.execute(
            """
            UPDATE users
            SET signature = ?
            WHERE id = ?
            """,
            (signature, user_id),
        )
        conn.commit()


def update_user_media(user_id, avatar=None, background_image=None):
    updates = []
    params = []

    if avatar is not None:
        updates.append("avatar = ?")
        params.append(avatar)

    if background_image is not None:
        updates.append("background_image = ?")
        params.append(background_image)

    if not updates:
        return

    params.append(user_id)

    with closing(get_db_connection()) as conn:
        conn.execute(
            f"UPDATE users SET {', '.join(updates)} WHERE id = ?",
            params,
        )
        conn.commit()


def follow_user(follower_id, following_id):
    if follower_id == following_id:
        return False

    try:
        with closing(get_db_connection()) as conn:
            conn.execute(
                "INSERT INTO follows (follower_id, following_id) VALUES (?, ?)",
                (follower_id, following_id),
            )
            conn.commit()
            return True
    except sqlite3.IntegrityError:
        return False


def unfollow_user(follower_id, following_id):
    with closing(get_db_connection()) as conn:
        conn.execute(
            """
            DELETE FROM follows
            WHERE follower_id = ?
            AND following_id = ?
            """,
            (follower_id, following_id),
        )
        conn.commit()


def is_following(follower_id, following_id):
    with closing(get_db_connection()) as conn:
        result = conn.execute(
            """
            SELECT id
            FROM follows
            WHERE follower_id = ?
            AND following_id = ?
            """,
            (follower_id, following_id),
        ).fetchone()

        return result is not None


def get_all_announcements(limit=None):
    with closing(get_db_connection()) as conn:
        sql = """
            SELECT
                announcements.id,
                announcements.author_id,
                announcements.title,
                announcements.content,
                announcements.images,
                announcements.is_pinned,
                announcements.pinned_at,
                announcements.pinned_by,
                announcements.created_at,
                announcements.updated_at,
                users.username,
                pinned_admins.username AS pinned_by_name
            FROM announcements
            JOIN users ON announcements.author_id = users.id
            LEFT JOIN users AS pinned_admins ON announcements.pinned_by = pinned_admins.id
            ORDER BY announcements.is_pinned DESC,
                     announcements.pinned_at DESC,
                     announcements.created_at DESC,
                     announcements.id DESC
        """
        params = []

        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))

        return conn.execute(sql, params).fetchall()


def get_pinned_announcements(limit=3):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                announcements.id,
                announcements.author_id,
                announcements.title,
                announcements.content,
                announcements.images,
                announcements.is_pinned,
                announcements.pinned_at,
                announcements.pinned_by,
                announcements.created_at,
                announcements.updated_at,
                users.username,
                pinned_admins.username AS pinned_by_name
            FROM announcements
            JOIN users ON announcements.author_id = users.id
            LEFT JOIN users AS pinned_admins ON announcements.pinned_by = pinned_admins.id
            WHERE announcements.is_pinned = 1
            ORDER BY announcements.pinned_at DESC,
                     announcements.created_at DESC,
                     announcements.id DESC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()


def get_announcement_by_id(announcement_id):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                announcements.id,
                announcements.author_id,
                announcements.title,
                announcements.content,
                announcements.images,
                announcements.is_pinned,
                announcements.pinned_at,
                announcements.pinned_by,
                announcements.created_at,
                announcements.updated_at,
                users.username,
                pinned_admins.username AS pinned_by_name
            FROM announcements
            JOIN users ON announcements.author_id = users.id
            LEFT JOIN users AS pinned_admins ON announcements.pinned_by = pinned_admins.id
            WHERE announcements.id = ?
            """,
            (announcement_id,),
        ).fetchone()


def create_announcement(author_id, title, content, images=None):
    """创建公告；只有管理员学号对应的用户可以调用成功。"""

    if not is_admin(author_id):
        raise PermissionError("只有管理员才能发布公告")

    title = title.strip()
    content = content.strip()

    if not title or not content:
        raise ValueError("标题和内容不能为空")

    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
                INSERT INTO announcements (author_id, title, content, images)
                VALUES (?, ?, ?, ?)
                """,
            (author_id, title, content, _json_list(images)),
        )
        conn.commit()
        return cursor.lastrowid


def update_announcement(announcement_id, editor_id, title, content, images=None):
    """编辑公告；只有管理员学号对应的用户可以调用成功。"""

    if not is_admin(editor_id):
        raise PermissionError("只有管理员才能修改公告")

    title = title.strip()
    content = content.strip()

    if not title or not content:
        raise ValueError("标题和内容不能为空")

    with closing(get_db_connection()) as conn:
        if images is None:
            conn.execute(
                """
                UPDATE announcements
                SET title = ?,
                    content = ?,
                    updated_at = datetime('now', 'localtime')
                WHERE id = ?
                """,
                (title, content, announcement_id),
            )
        else:
            conn.execute(
                """
                UPDATE announcements
                SET title = ?,
                    content = ?,
                    images = ?,
                    updated_at = datetime('now', 'localtime')
                WHERE id = ?
                """,
                (title, content, _json_list(images), announcement_id),
            )
        conn.commit()


def delete_announcement(announcement_id, operator_id):
    """删除公告；只有管理员学号对应的用户可以调用成功。"""

    if not is_admin(operator_id):
        raise PermissionError("只有管理员才能删除公告")

    with closing(get_db_connection()) as conn:
        conn.execute(
            "DELETE FROM announcements WHERE id = ?",
            (announcement_id,),
        )
        conn.commit()


def set_announcement_pinned(announcement_id, operator_id, pinned, max_pins=3):
    if not is_admin(operator_id):
        raise PermissionError("只有管理员才能设置公告置顶")

    with closing(get_db_connection()) as conn:
        announcement = conn.execute(
            "SELECT id FROM announcements WHERE id = ?",
            (announcement_id,),
        ).fetchone()

        if announcement is None:
            raise ValueError("公告不存在")

        if pinned:
            pinned_count = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM announcements
                WHERE is_pinned = 1 AND id != ?
                """,
                (announcement_id,),
            ).fetchone()["count"]

            if pinned_count >= max_pins:
                raise ValueError(f"首页最多置顶 {max_pins} 条公告")

            conn.execute(
                """
                UPDATE announcements
                SET is_pinned = 1,
                    pinned_by = ?,
                    pinned_at = datetime('now', 'localtime'),
                    updated_at = datetime('now', 'localtime')
                WHERE id = ?
                """,
                (operator_id, announcement_id),
            )
        else:
            conn.execute(
                """
                UPDATE announcements
                SET is_pinned = 0,
                    pinned_by = NULL,
                    pinned_at = NULL,
                    updated_at = datetime('now', 'localtime')
                WHERE id = ?
                """,
                (announcement_id,),
            )

        conn.commit()


# =====================================================
# 匿名树洞投稿（表白墙模式）
# =====================================================
# 流程：用户投稿 → pending → 树洞管理员审批 → approved 或 rejected
# 通过 → 「树洞君」代发为帖子（posts.user_id = 树洞君 id）。
# 投稿表里始终保留真实 submitter_id，便于"我的投稿"页和"投稿人身份评论"反查。

def create_tree_hole_submission(submitter_id, content, images=None, is_anonymous=True):
    content = str(content or "").strip()
    if not content:
        raise ValueError("投稿内容不能为空")
    if len(content) > 4000:
        raise ValueError("投稿内容过长（最多 4000 字）")
    if get_user_by_id(submitter_id) is None:
        raise ValueError("登录状态已失效，请重新登录")

    images_json = _json_list(images)

    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            INSERT INTO tree_hole_submissions
                (submitter_id, content, images, is_anonymous, status)
            VALUES (?, ?, ?, ?, 'pending')
            """,
            (submitter_id, content, images_json, 1 if is_anonymous else 0),
        )
        conn.commit()
        return cursor.lastrowid


def get_tree_hole_submission(submission_id):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                s.*,
                u.username AS submitter_username,
                reviewers.username AS reviewer_username
            FROM tree_hole_submissions s
            JOIN users u ON s.submitter_id = u.id
            LEFT JOIN users AS reviewers ON s.reviewer_id = reviewers.id
            WHERE s.id = ?
            """,
            (submission_id,),
        ).fetchone()


def list_tree_hole_review_submissions(limit=50):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT
                s.*,
                u.username AS submitter_username,
                reviewers.username AS reviewer_username
            FROM tree_hole_submissions s
            JOIN users u ON s.submitter_id = u.id
            LEFT JOIN users AS reviewers ON s.reviewer_id = reviewers.id
            WHERE s.status IN ('pending', 'in_review')
            ORDER BY
                CASE s.status WHEN 'in_review' THEN 0 ELSE 1 END,
                s.created_at ASC,
                s.id ASC
            LIMIT ?
            """,
            (int(limit),),
        ).fetchall()


def count_pending_tree_hole_submissions():
    with closing(get_db_connection()) as conn:
        return conn.execute(
            "SELECT COUNT(*) AS c FROM tree_hole_submissions WHERE status = 'pending'"
        ).fetchone()["c"]


def list_my_tree_hole_submissions(submitter_id, limit=50):
    with closing(get_db_connection()) as conn:
        return conn.execute(
            """
            SELECT s.*, u.username AS reviewer_username
            FROM tree_hole_submissions s
            LEFT JOIN users u ON s.reviewer_id = u.id
            WHERE s.submitter_id = ?
            ORDER BY s.created_at DESC, s.id DESC
            LIMIT ?
            """,
            (submitter_id, int(limit)),
        ).fetchall()


def get_tree_hole_submission_by_post(post_id):
    """根据帖子 id 反查投稿（"投稿人身份评论"功能需要）。"""

    with closing(get_db_connection()) as conn:
        return conn.execute(
            "SELECT * FROM tree_hole_submissions WHERE post_id = ? LIMIT 1",
            (post_id,),
        ).fetchone()


def is_tree_hole_post_submitter(post_id, user_id):
    """user_id 是不是某条树洞帖（post_id）背后的真实投稿人。"""

    if not post_id or not user_id:
        return False
    submission = get_tree_hole_submission_by_post(post_id)
    if submission is None:
        return False
    return int(submission["submitter_id"]) == int(user_id)


def approve_tree_hole_submission(submission_id, reviewer_id, post_id):
    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            UPDATE tree_hole_submissions
            SET status = 'approved',
                reviewer_id = ?,
                post_id = ?,
                reviewed_at = datetime('now', 'localtime')
            WHERE id = ?
              AND status = 'in_review'
              AND reviewer_id = ?
            """,
            (reviewer_id, post_id, submission_id, reviewer_id),
        )
        conn.commit()
        return cursor.rowcount == 1


def reject_tree_hole_submission(submission_id, reviewer_id, reason):
    reason = str(reason or "").strip()[:500]
    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            UPDATE tree_hole_submissions
            SET status = 'rejected',
                reviewer_id = ?,
                reject_reason = ?,
                reviewed_at = datetime('now', 'localtime')
            WHERE id = ?
              AND status = 'in_review'
              AND reviewer_id = ?
            """,
            (reviewer_id, reason, submission_id, reviewer_id),
        )
        conn.commit()
        return cursor.rowcount == 1


def begin_tree_hole_review(submission_id, reviewer_id):
    """原子认领一条待审树洞投稿。"""

    if not is_tree_hole_admin(reviewer_id):
        raise PermissionError("只有树洞管理员可以审核投稿")

    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            UPDATE tree_hole_submissions
            SET status = 'in_review',
                reviewer_id = ?,
                in_review_at = datetime('now', 'localtime')
            WHERE id = ? AND status = 'pending'
            """,
            (reviewer_id, submission_id),
        )
        conn.commit()
        return cursor.rowcount == 1


def release_tree_hole_review(submission_id, reviewer_id):
    """审核人主动放弃树洞投稿审核，恢复为待审。"""

    if not is_tree_hole_admin(reviewer_id):
        raise PermissionError("只有树洞管理员可以审核投稿")

    with closing(get_db_connection()) as conn:
        cursor = conn.execute(
            """
            UPDATE tree_hole_submissions
            SET status = 'pending',
                reviewer_id = NULL,
                in_review_at = NULL
            WHERE id = ?
              AND status = 'in_review'
              AND reviewer_id = ?
            """,
            (submission_id, reviewer_id),
        )
        conn.commit()
        return cursor.rowcount == 1
