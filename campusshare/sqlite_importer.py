"""SQLite 数据库导入工具。

将旧 SQLite 数据库迁移到新的 PostgreSQL/SQLAlchemy 数据库。

用法::

    flask import-sqlite <path> [--dry-run] [--apply]

特性:
    - 支持 ``--dry-run``（只读校验）和 ``--apply``（实际导入）两种模式。
    - 正式导入在单事务中完成，失败全部回滚。
    - 幂等设计：可重复运行，已存在的记录会被跳过。
    - 时区转换：SQLite 本地时间字符串按 Asia/Shanghai 解释后转 UTC。

数据转换规则:
    - 保留主键、密码哈希和所有关系。
    - SQLite 本地时间字符串按 Asia/Shanghai 解释后转 UTC。
    - 旧 ``users.is_admin=1`` → ``role='site_admin'``，
      树洞管理员学号段（25100086–25100090）→ ``role='tree_hole_admin'``。
    - 移除 ``users.is_admin`` 字段，移除 ``users.signature``（合并到 ``user_profiles``）。
    - 旧 ``comments.private_to_mentions=1`` → ``visibility='mentioned_only'``。
    - 旧 ``likes`` 多态表拆分：``target_type='post'`` → ``post_likes``，
      ``target_type='comment'`` → ``comment_likes``。
    - 旧 ``posts.tags`` 字符串拆分为 ``tags`` + ``post_tags`` 关联表。
    - 旧 ``reports`` 的 ``target_type + target_id`` 转换为 ``post_id`` 或 ``comment_id``。
    - 旧 ``admin_invite_codes`` 迁移到 ``invite_codes``（只保存 ``code_hash``）。
    - 重置 PostgreSQL sequence（使用 ``SELECT setval(...)``）。
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from campusshare.models import (
    Announcement,
    Comment,
    CommentMention,
    CommentVisibility,
    Follow,
    InviteCode,
    Notification,
    Poll,
    PollOption,
    PollVote,
    Post,
    PostLike,
    PostView,
    CommentLike,
    Report,
    ReportAction,
    ReportStatus,
    Tag,
    TopicPin,
    TreeHoleStatus,
    TreeHoleSubmission,
    User,
    UserProfile,
    UserRole,
    UserStatus,
    post_tags,
)

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# 时区处理：优先使用 zoneinfo（Python 3.9+），回退到 pytz
# --------------------------------------------------------------------------- #
try:
    from zoneinfo import ZoneInfo

    _SHANGHAI = ZoneInfo("Asia/Shanghai")
    _UTC = ZoneInfo("UTC")
except ImportError:  # pragma: no cover
    import pytz

    _SHANGHAI = pytz.timezone("Asia/Shanghai")
    _UTC = pytz.UTC


def _parse_localtime(value: Any) -> Optional[datetime]:
    """将 SQLite localtime 字符串按 Asia/Shanghai 解释后转 UTC datetime。

    SQLite 的 ``datetime('now', 'localtime')`` 返回不带时区的字符串，
    本函数假定其服务器位于 Asia/Shanghai 时区。

    Args:
        value: SQLite 返回的时间值（字符串或 None）。

    Returns:
        带 UTC 时区的 datetime，或 None。
    """
    if not value:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_SHANGHAI)
        return value.astimezone(_UTC)
    # 字符串解析——尝试多种常见格式
    for fmt in (
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(value, fmt)
            dt = dt.replace(tzinfo=_SHANGHAI)
            return dt.astimezone(_UTC)
        except (ValueError, TypeError):
            continue
    logger.warning("无法解析时间字符串: %r，跳过", value)
    return None


def _split_tags(tags_str: str) -> list[str]:
    """将标签字符串拆分为标签列表。

    支持英文逗号和中文逗号分隔，也支持单个标签。
    """
    if not tags_str:
        return []
    parts = tags_str.replace("，", ",").split(",")
    return [p.strip() for p in parts if p.strip()]


# --------------------------------------------------------------------------- #
# 需要重置序列的表列表（有自增 id 的表）
# --------------------------------------------------------------------------- #
_SEQUENCE_TABLES = [
    "users",
    "posts",
    "comments",
    "tags",
    "post_likes",
    "comment_likes",
    "post_views",
    "follows",
    "announcements",
    "polls",
    "poll_options",
    "poll_votes",
    "reports",
    "tree_hole_submissions",
    "invite_codes",
    "notifications",
    "comment_mentions",
    "topic_pins",
    "audit_logs",
]

# 旧库中需要统计的表
_COUNT_TABLES = [
    "users",
    "posts",
    "comments",
    "likes",
    "post_views",
    "follows",
    "user_profiles",
    "announcements",
    "polls",
    "poll_options",
    "poll_votes",
    "reports",
    "tree_hole_submissions",
    "admin_invite_codes",
    "notifications",
    "comment_mentions",
    "topic_pins",
]


class SQLiteImporter:
    """SQLite → PostgreSQL/SQLAlchemy 数据迁移工具。

    用法::

        importer = SQLiteImporter("/path/to/old.db", session_factory)
        summary = importer.dry_run()   # 只读校验
        result = importer.apply()      # 实际导入
    """

    # 树洞管理员学号段：25100086–25100090
    TREE_HOLE_ADMIN_MIN = 25100086
    TREE_HOLE_ADMIN_MAX = 25100090

    def __init__(
        self,
        sqlite_path: str | Path,
        pg_session_factory,
    ) -> None:
        """初始化导入器。

        Args:
            sqlite_path: 旧 SQLite 数据库文件路径。
            pg_session_factory: SQLAlchemy session 工厂
                （``sessionmaker`` 或任何返回 ``Session`` 的可调用对象）。
        """
        self.sqlite_path = str(sqlite_path)
        self.pg_session_factory = pg_session_factory

    # ================================================================ #
    # 公开方法
    # ================================================================ #

    def dry_run(self) -> dict:
        """执行只读校验，返回校验摘要 dict。

        不会写入任何数据，仅读取旧 SQLite 数据库并检查数据完整性。

        Returns:
            包含 ``table_counts``、``orphans``、``duplicate_nicknames``、
            ``illegal_status`` 和 ``summary`` 的 dict。
        """
        conn = sqlite3.connect(self.sqlite_path)
        conn.row_factory = sqlite3.Row
        try:
            counts = self._count_tables(conn)
            orphans = self._find_orphans(conn)
            dup_nicks = self._find_duplicate_nicknames(conn)
            illegal = self._find_illegal_status(conn)
            summary = self._build_dry_run_summary(
                counts, orphans, dup_nicks, illegal
            )
            return {
                "mode": "dry_run",
                "table_counts": counts,
                "orphans": orphans,
                "duplicate_nicknames": dup_nicks,
                "illegal_status": illegal,
                "summary": summary,
            }
        finally:
            conn.close()

    def apply(self) -> dict:
        """执行导入，单事务，失败回滚。

        所有表的导入在同一个数据库事务中完成。如果任何步骤失败，
        整个事务将回滚，不会留下部分导入的数据。

        Returns:
            包含 ``stats``（各表导入/跳过计数）和 ``summary`` 的 dict。

        Raises:
            Exception: 导入过程中发生的任何异常（事务已回滚）。
        """
        sqlite_conn = sqlite3.connect(self.sqlite_path)
        sqlite_conn.row_factory = sqlite3.Row
        session: Session = self.pg_session_factory()
        stats: dict[str, dict[str, int]] = {}

        try:
            # 按外键依赖顺序导入
            self._import_users(session, sqlite_conn, stats)
            self._import_user_profiles(session, sqlite_conn, stats)
            self._import_posts(session, sqlite_conn, stats)
            self._import_tags_and_post_tags(session, sqlite_conn, stats)
            self._import_comments(session, sqlite_conn, stats)
            self._import_comment_mentions(session, sqlite_conn, stats)
            self._import_likes(session, sqlite_conn, stats)
            self._import_post_views(session, sqlite_conn, stats)
            self._import_follows(session, sqlite_conn, stats)
            self._import_announcements(session, sqlite_conn, stats)
            self._import_polls(session, sqlite_conn, stats)
            self._import_reports(session, sqlite_conn, stats)
            self._import_tree_hole_submissions(session, sqlite_conn, stats)
            self._import_invite_codes(session, sqlite_conn, stats)
            self._import_notifications(session, sqlite_conn, stats)
            self._import_topic_pins(session, sqlite_conn, stats)

            # 重置 PostgreSQL 序列
            self._reset_sequences(session)

            session.commit()

            summary = self._build_apply_summary(stats)
            return {
                "mode": "apply",
                "stats": stats,
                "summary": summary,
            }
        except Exception:
            session.rollback()
            logger.exception("导入失败，事务已回滚")
            raise
        finally:
            session.close()
            sqlite_conn.close()

    # ================================================================ #
    # Dry-run 校验方法
    # ================================================================ #

    def _count_tables(self, conn: sqlite3.Connection) -> dict[str, int]:
        """统计旧库各表行数。"""
        counts: dict[str, int] = {}
        for table in _COUNT_TABLES:
            try:
                row = conn.execute(
                    f"SELECT COUNT(*) AS c FROM {table}"
                ).fetchone()
                counts[table] = row["c"]
            except sqlite3.OperationalError:
                counts[table] = 0  # 表不存在
        return counts

    def _find_orphans(self, conn: sqlite3.Connection) -> dict[str, list[int]]:
        """查找孤儿关系（外键指向不存在的记录）。"""
        orphans: dict[str, list[int]] = {}

        def _check(key: str, sql: str) -> None:
            try:
                rows = conn.execute(sql).fetchall()
                if rows:
                    orphans[key] = [r[0] for r in rows]
            except sqlite3.OperationalError:
                pass  # 表不存在

        _check(
            "posts.user_id",
            """
            SELECT p.id FROM posts p
            LEFT JOIN users u ON p.user_id = u.id
            WHERE u.id IS NULL
            """,
        )
        _check(
            "comments.post_id",
            """
            SELECT c.id FROM comments c
            LEFT JOIN posts p ON c.post_id = p.id
            WHERE p.id IS NULL
            """,
        )
        _check(
            "comments.user_id",
            """
            SELECT c.id FROM comments c
            LEFT JOIN users u ON c.user_id = u.id
            WHERE u.id IS NULL
            """,
        )
        _check(
            "comments.parent_id",
            """
            SELECT c.id FROM comments c
            LEFT JOIN comments p ON c.parent_id = p.id
            WHERE c.parent_id IS NOT NULL AND p.id IS NULL
            """,
        )
        _check(
            "likes.user_id",
            """
            SELECT l.id FROM likes l
            LEFT JOIN users u ON l.user_id = u.id
            WHERE u.id IS NULL
            """,
        )
        _check(
            "likes.target_post",
            """
            SELECT l.id FROM likes l
            LEFT JOIN posts p ON l.target_id = p.id
            WHERE l.target_type = 'post' AND p.id IS NULL
            """,
        )
        _check(
            "likes.target_comment",
            """
            SELECT l.id FROM likes l
            LEFT JOIN comments c ON l.target_id = c.id
            WHERE l.target_type = 'comment' AND c.id IS NULL
            """,
        )
        _check(
            "follows.follower_id",
            """
            SELECT f.id FROM follows f
            LEFT JOIN users u ON f.follower_id = u.id
            WHERE u.id IS NULL
            """,
        )
        _check(
            "follows.following_id",
            """
            SELECT f.id FROM follows f
            LEFT JOIN users u ON f.following_id = u.id
            WHERE u.id IS NULL
            """,
        )
        _check(
            "notifications.recipient_id",
            """
            SELECT n.id FROM notifications n
            LEFT JOIN users u ON n.recipient_id = u.id
            WHERE u.id IS NULL
            """,
        )
        _check(
            "reports.reporter_id",
            """
            SELECT r.id FROM reports r
            LEFT JOIN users u ON r.reporter_id = u.id
            WHERE u.id IS NULL
            """,
        )
        _check(
            "tree_hole_submissions.submitter_id",
            """
            SELECT t.id FROM tree_hole_submissions t
            LEFT JOIN users u ON t.submitter_id = u.id
            WHERE u.id IS NULL
            """,
        )
        _check(
            "admin_invite_codes.created_by",
            """
            SELECT a.code FROM admin_invite_codes a
            LEFT JOIN users u ON a.created_by = u.id
            WHERE u.id IS NULL
            """,
        )
        return orphans

    def _find_duplicate_nicknames(
        self, conn: sqlite3.Connection
    ) -> dict[str, list[int]]:
        """查找重复昵称（旧表 username 字段）。"""
        try:
            rows = conn.execute(
                """
                SELECT username, GROUP_CONCAT(id) AS ids, COUNT(*) AS c
                FROM users
                GROUP BY username
                HAVING c > 1
                """
            ).fetchall()
            return {
                row["username"]: [
                    int(x) for x in row["ids"].split(",")
                ]
                for row in rows
            }
        except sqlite3.OperationalError:
            return {}

    def _find_illegal_status(
        self, conn: sqlite3.Connection
    ) -> dict[str, list[str]]:
        """查找非法状态值。"""
        illegal: dict[str, list[str]] = {}

        # reports.status 合法值: pending / reviewing / resolved / dismissed
        try:
            rows = conn.execute(
                """
                SELECT DISTINCT status FROM reports
                WHERE status NOT IN
                    ('pending', 'reviewing', 'resolved', 'dismissed')
                """
            ).fetchall()
            if rows:
                illegal["reports.status"] = [r["status"] for r in rows]
        except sqlite3.OperationalError:
            pass

        # tree_hole_submissions.status 合法值: pending / approved / rejected
        try:
            rows = conn.execute(
                """
                SELECT DISTINCT status FROM tree_hole_submissions
                WHERE status NOT IN ('pending', 'approved', 'rejected')
                """
            ).fetchall()
            if rows:
                illegal["tree_hole_submissions.status"] = [
                    r["status"] for r in rows
                ]
        except sqlite3.OperationalError:
            pass

        return illegal

    def _build_dry_run_summary(
        self,
        counts: dict[str, int],
        orphans: dict[str, list[int]],
        dup_nicks: dict[str, list[int]],
        illegal: dict[str, list[str]],
    ) -> str:
        """构建 dry-run 中文摘要。"""
        lines: list[str] = []
        lines.append("=" * 60)
        lines.append("  SQLite 导入校验报告（Dry Run）")
        lines.append("=" * 60)
        lines.append("")
        lines.append("【表计数】")
        for table, count in counts.items():
            lines.append(f"  {table:<30s} {count:>6d} 行")

        lines.append("")
        lines.append("【孤儿关系】")
        if orphans:
            for key, ids in orphans.items():
                preview = ids[:10]
                suffix = " ..." if len(ids) > 10 else ""
                lines.append(
                    f"  {key:<35s} {len(ids)} 条孤儿"
                    f"（ID: {preview}{suffix}）"
                )
        else:
            lines.append("  无孤儿记录")

        lines.append("")
        lines.append("【重复昵称】")
        if dup_nicks:
            for nick, ids in dup_nicks.items():
                lines.append(f"  '{nick}': 用户 ID {ids}")
        else:
            lines.append("  无重复昵称")

        lines.append("")
        lines.append("【非法状态】")
        if illegal:
            for key, values in illegal.items():
                lines.append(f"  {key}: {values}")
        else:
            lines.append("  无非法状态")

        lines.append("")
        total_orphans = sum(len(v) for v in orphans.values())
        total_issues = (
            total_orphans + len(dup_nicks) + sum(len(v) for v in illegal.values())
        )
        if total_issues == 0:
            lines.append("结论: 数据校验通过，可以安全导入。")
        else:
            lines.append(
                f"结论: 发现 {total_issues} 个问题"
                f"（孤儿 {total_orphans}，重复昵称 {len(dup_nicks)}，"
                f"非法状态 {sum(len(v) for v in illegal.values())}），"
                f"请检查后再导入。"
            )
        lines.append("=" * 60)
        return "\n".join(lines)

    # ================================================================ #
    # Apply 辅助方法
    # ================================================================ #

    def _build_apply_summary(self, stats: dict[str, dict[str, int]]) -> str:
        """构建 apply 中文摘要。"""
        lines: list[str] = []
        lines.append("=" * 60)
        lines.append("  SQLite 导入结果")
        lines.append("=" * 60)
        lines.append("")
        lines.append(f"  {'表名':<30s} {'导入':>8s} {'跳过':>8s}")
        lines.append(f"  {'-' * 30} {'-' * 8} {'-' * 8}")
        total_imported = 0
        total_skipped = 0
        for table, s in stats.items():
            imported = s.get("imported", 0)
            skipped = s.get("skipped", 0)
            orphan = s.get("skipped_orphan", 0)
            total_imported += imported
            total_skipped += skipped + orphan
            orphan_str = f" (孤儿 {orphan})" if orphan else ""
            lines.append(
                f"  {table:<30s} {imported:>8d} {skipped + orphan:>8d}{orphan_str}"
            )
        lines.append("")
        lines.append(
            f"  总计: 导入 {total_imported} 条，跳过 {total_skipped} 条"
        )
        lines.append("=" * 60)
        return "\n".join(lines)

    def _reset_sequences(self, session: Session) -> None:
        """重置 PostgreSQL 序列。

        导入数据时使用了显式主键，需要重置序列以避免后续插入冲突。
        非 PostgreSQL 数据库（如测试中的 SQLite）会跳过此步骤。
        """
        dialect_name = session.bind.dialect.name  # type: ignore[union-attr]
        if dialect_name != "postgresql":
            logger.info("非 PostgreSQL 数据库（%s），跳过序列重置", dialect_name)
            return

        for table in _SEQUENCE_TABLES:
            session.execute(
                text(
                    f"""
                    SELECT setval(
                        pg_get_serial_sequence('{table}', 'id'),
                        COALESCE((SELECT MAX(id) FROM {table}), 0) + 1,
                        false
                    )
                    """
                )
            )
            logger.debug("已重置序列: %s_id_seq", table)

    def _is_tree_hole_admin(self, student_no: str) -> bool:
        """检查学号是否属于树洞管理员段位（25100086–25100090）。"""
        try:
            num = int(student_no)
            return self.TREE_HOLE_ADMIN_MIN <= num <= self.TREE_HOLE_ADMIN_MAX
        except (ValueError, TypeError):
            return False

    @staticmethod
    def _load_existing_ids(session: Session, model) -> set[int]:
        """加载表中已有的所有 ID（用于幂等检查）。"""
        return set(session.scalars(select(model.id)).all())

    # ================================================================ #
    # 导入方法（按依赖顺序）
    # ================================================================ #

    def _import_users(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入用户表。

        转换规则:
            - ``username`` → ``nickname``
            - ``is_admin=1`` → ``role='site_admin'``
            - 树洞管理员学号段 → ``role='tree_hole_admin'``
            - ``signature`` 移到 ``user_profiles``（在 _import_user_profiles 中处理）
            - 移除 ``is_admin`` 字段
        """
        imported = 0
        skipped = 0
        existing_ids = self._load_existing_ids(session, User)

        try:
            rows = conn.execute("SELECT * FROM users ORDER BY id").fetchall()
        except sqlite3.OperationalError:
            stats["users"] = {"imported": 0, "skipped": 0}
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue

            # 角色转换：树洞管理员段优先，其次 is_admin
            if self._is_tree_hole_admin(row["student_no"]):
                role = UserRole.tree_hole_admin
            elif row["is_admin"]:
                role = UserRole.site_admin
            else:
                role = UserRole.user

            user = User(
                id=row["id"],
                student_no=row["student_no"],
                nickname=row["username"],  # username → nickname
                password_hash=row["password_hash"],
                avatar=row["avatar"] or "avatars/default.png",
                background_image=row["background_image"] or "",
                role=role,
                status=UserStatus.active,
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
            )
            session.add(user)
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["users"] = {"imported": imported, "skipped": skipped}
        logger.info("用户表: 导入 %d，跳过 %d", imported, skipped)

    def _import_user_profiles(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入用户资料表（签名）。

        先导入旧 ``user_profiles`` 表的记录，
        再为没有资料记录的用户从 ``users.signature`` 创建资料。
        """
        imported = 0
        skipped = 0

        # 加载已有 user_id 集合
        existing_pks = set(
            session.scalars(select(UserProfile.user_id)).all()
        )

        # 1. 导入旧 user_profiles 表
        try:
            rows = conn.execute(
                "SELECT * FROM user_profiles ORDER BY user_id"
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []

        for row in rows:
            if row["user_id"] in existing_pks:
                skipped += 1
                continue
            profile = UserProfile(
                user_id=row["user_id"],
                signature=row["signature"] or "",
            )
            session.add(profile)
            existing_pks.add(row["user_id"])
            imported += 1

        # 2. 为没有资料记录的用户从 users.signature 创建
        try:
            user_rows = conn.execute(
                "SELECT id, signature FROM users ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            user_rows = []

        for urow in user_rows:
            if urow["id"] in existing_pks:
                continue
            profile = UserProfile(
                user_id=urow["id"],
                signature=urow["signature"] or "",
            )
            session.add(profile)
            existing_pks.add(urow["id"])
            imported += 1

        session.flush()
        stats["user_profiles"] = {"imported": imported, "skipped": skipped}
        logger.info("用户资料表: 导入 %d，跳过 %d", imported, skipped)

    def _import_posts(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入帖子表。

        保留 ``tags`` 字符串字段（过渡期），关联表在
        ``_import_tags_and_post_tags`` 中处理。
        """
        imported = 0
        skipped = 0
        orphan = 0
        existing_ids = self._load_existing_ids(session, Post)
        existing_user_ids = self._load_existing_ids(session, User)

        try:
            rows = conn.execute("SELECT * FROM posts ORDER BY id").fetchall()
        except sqlite3.OperationalError:
            stats["posts"] = {"imported": 0, "skipped": 0, "skipped_orphan": 0}
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue
            if row["user_id"] not in existing_user_ids:
                orphan += 1
                continue

            post = Post(
                id=row["id"],
                user_id=row["user_id"],
                title=row["title"],
                content=row["content"],
                tags=row["tags"] or "校园生活",
                images=row["images"] or "[]",
                attachment_path=row["attachment_path"] or "",
                attachment_filename=row["attachment_filename"] or "",
                attachment_size=row["attachment_size"] or 0,
                attachment_uploaded_at=_parse_localtime(
                    row["attachment_uploaded_at"]
                ),
                attachment_expires_at=_parse_localtime(
                    row["attachment_expires_at"]
                ),
                view_count=row["view_count"] or 0,
                profile_pinned=bool(row["profile_pinned"]),
                profile_pinned_at=_parse_localtime(row["profile_pinned_at"]),
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
                edited_at=_parse_localtime(row["edited_at"]),
            )
            session.add(post)
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["posts"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "帖子表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )

    def _import_tags_and_post_tags(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入标签和帖子-标签关联表。

        将旧 ``posts.tags`` 字符串字段拆分为:
            - ``tags`` 表（规范化标签）
            - ``post_tags`` 关联表（多对多）
        """
        imported_tags = 0
        imported_assocs = 0
        skipped_assocs = 0

        # 标签名称缓存：name → Tag 对象
        tag_cache: dict[str, Tag] = {}

        # 加载已有标签
        for tag in session.scalars(select(Tag)).all():
            tag_cache[tag.name] = tag

        # 加载已有 post_tags 关联
        existing_assocs: set[tuple[int, int]] = set()
        assoc_rows = session.execute(
            select(post_tags.c.post_id, post_tags.c.tag_id)
        ).all()
        for r in assoc_rows:
            existing_assocs.add((r[0], r[1]))

        # 加载所有帖子 ID（用于跳过不存在的帖子）
        existing_post_ids = self._load_existing_ids(session, Post)

        try:
            rows = conn.execute(
                "SELECT id, tags FROM posts ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            stats["tags_and_post_tags"] = {
                "imported": 0,
                "skipped": 0,
            }
            return

        for row in rows:
            post_id = row["id"]
            if post_id not in existing_post_ids:
                continue

            tag_names = _split_tags(row["tags"] or "")
            for tag_name in tag_names:
                # 获取或创建 Tag
                tag = tag_cache.get(tag_name)
                if tag is None:
                    tag = Tag(name=tag_name)
                    session.add(tag)
                    session.flush()  # 获取自增 id
                    tag_cache[tag_name] = tag
                    imported_tags += 1

                # 创建关联
                assoc_key = (post_id, tag.id)
                if assoc_key in existing_assocs:
                    skipped_assocs += 1
                    continue

                session.execute(
                    post_tags.insert().values(
                        post_id=post_id,
                        tag_id=tag.id,
                    )
                )
                existing_assocs.add(assoc_key)
                imported_assocs += 1

        session.flush()
        stats["tags_and_post_tags"] = {
            "imported": imported_tags + imported_assocs,
            "skipped": skipped_assocs,
            "tags": imported_tags,
            "associations": imported_assocs,
        }
        logger.info(
            "标签表: 新建标签 %d，关联 %d，跳过 %d",
            imported_tags,
            imported_assocs,
            skipped_assocs,
        )

    def _import_comments(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入评论表。

        转换规则:
            - ``private_to_mentions=1`` → ``visibility='mentioned_only'``
            - ``private_to_mentions=0`` → ``visibility='public'``
        """
        imported = 0
        skipped = 0
        orphan = 0
        existing_ids = self._load_existing_ids(session, Comment)
        existing_post_ids = self._load_existing_ids(session, Post)
        existing_user_ids = self._load_existing_ids(session, User)

        # 评论 ID 集合（含新导入的），用于 parent_id 校验
        all_comment_ids = set(existing_ids)

        try:
            rows = conn.execute(
                "SELECT * FROM comments ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            stats["comments"] = {"imported": 0, "skipped": 0, "skipped_orphan": 0}
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue
            if row["post_id"] not in existing_post_ids:
                orphan += 1
                continue
            if row["user_id"] not in existing_user_ids:
                orphan += 1
                continue

            # parent_id 校验：父评论不存在则置 NULL
            parent_id = row["parent_id"]
            if parent_id is not None and parent_id not in all_comment_ids:
                parent_id = None

            # 可见性转换
            if row["private_to_mentions"]:
                visibility = CommentVisibility.mentioned_only
            else:
                visibility = CommentVisibility.public

            comment = Comment(
                id=row["id"],
                post_id=row["post_id"],
                user_id=row["user_id"],
                parent_id=parent_id,
                content=row["content"],
                images=row["images"] or "[]",
                visibility=visibility,
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
            )
            session.add(comment)
            all_comment_ids.add(row["id"])
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["comments"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "评论表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )

    def _import_comment_mentions(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入评论 @ 提及索引表。"""
        imported = 0
        skipped = 0
        orphan = 0
        existing_ids = self._load_existing_ids(session, CommentMention)
        existing_comment_ids = self._load_existing_ids(session, Comment)
        existing_user_ids = self._load_existing_ids(session, User)

        try:
            rows = conn.execute(
                "SELECT * FROM comment_mentions ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            stats["comment_mentions"] = {
                "imported": 0, "skipped": 0, "skipped_orphan": 0
            }
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue
            if row["comment_id"] not in existing_comment_ids:
                orphan += 1
                continue
            if row["user_id"] not in existing_user_ids:
                orphan += 1
                continue

            mention = CommentMention(
                id=row["id"],
                comment_id=row["comment_id"],
                user_id=row["user_id"],
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
            )
            session.add(mention)
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["comment_mentions"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "评论提及表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )

    def _import_likes(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入点赞表（多态拆分）。

        转换规则:
            - ``target_type='post'`` → ``post_likes``（带真实外键）
            - ``target_type='comment'`` → ``comment_likes``（带真实外键）
        """
        post_imported = 0
        post_skipped = 0
        post_orphan = 0
        comment_imported = 0
        comment_skipped = 0
        comment_orphan = 0

        existing_post_like_ids = self._load_existing_ids(session, PostLike)
        existing_comment_like_ids = self._load_existing_ids(
            session, CommentLike
        )
        existing_post_ids = self._load_existing_ids(session, Post)
        existing_comment_ids = self._load_existing_ids(session, Comment)
        existing_user_ids = self._load_existing_ids(session, User)

        try:
            rows = conn.execute("SELECT * FROM likes ORDER BY id").fetchall()
        except sqlite3.OperationalError:
            stats["likes"] = {"imported": 0, "skipped": 0, "skipped_orphan": 0}
            return

        for row in rows:
            if row["user_id"] not in existing_user_ids:
                if row["target_type"] == "post":
                    post_orphan += 1
                else:
                    comment_orphan += 1
                continue

            created_at = _parse_localtime(row["created_at"]) or datetime.now(_UTC)

            if row["target_type"] == "post":
                if row["id"] in existing_post_like_ids:
                    post_skipped += 1
                    continue
                if row["target_id"] not in existing_post_ids:
                    post_orphan += 1
                    continue
                like = PostLike(
                    id=row["id"],
                    post_id=row["target_id"],
                    user_id=row["user_id"],
                    created_at=created_at,
                )
                session.add(like)
                existing_post_like_ids.add(row["id"])
                post_imported += 1
            elif row["target_type"] == "comment":
                if row["id"] in existing_comment_like_ids:
                    comment_skipped += 1
                    continue
                if row["target_id"] not in existing_comment_ids:
                    comment_orphan += 1
                    continue
                like = CommentLike(
                    id=row["id"],
                    comment_id=row["target_id"],
                    user_id=row["user_id"],
                    created_at=created_at,
                )
                session.add(like)
                existing_comment_like_ids.add(row["id"])
                comment_imported += 1

        session.flush()
        total_imported = post_imported + comment_imported
        total_skipped = post_skipped + comment_skipped
        total_orphan = post_orphan + comment_orphan
        stats["likes"] = {
            "imported": total_imported,
            "skipped": total_skipped,
            "skipped_orphan": total_orphan,
            "post_likes": post_imported,
            "comment_likes": comment_imported,
        }
        logger.info(
            "点赞表: 帖子赞 %d，评论赞 %d，跳过 %d，孤儿 %d",
            post_imported,
            comment_imported,
            total_skipped,
            total_orphan,
        )

    def _import_post_views(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入帖子浏览记录表。"""
        imported = 0
        skipped = 0
        orphan = 0
        existing_ids = self._load_existing_ids(session, PostView)
        existing_post_ids = self._load_existing_ids(session, Post)
        existing_user_ids = self._load_existing_ids(session, User)

        try:
            rows = conn.execute(
                "SELECT * FROM post_views ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            stats["post_views"] = {
                "imported": 0, "skipped": 0, "skipped_orphan": 0
            }
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue
            if row["post_id"] not in existing_post_ids:
                orphan += 1
                continue

            # user_id 可为 NULL（未登录访客），非空时校验存在性
            user_id = row["user_id"]
            if user_id is not None and user_id not in existing_user_ids:
                user_id = None  # 用户不存在则置 NULL

            view = PostView(
                id=row["id"],
                post_id=row["post_id"],
                user_id=user_id,
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
            )
            session.add(view)
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["post_views"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "浏览记录表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )

    def _import_follows(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入用户关注关系表。"""
        imported = 0
        skipped = 0
        orphan = 0
        existing_ids = self._load_existing_ids(session, Follow)
        existing_user_ids = self._load_existing_ids(session, User)

        try:
            rows = conn.execute("SELECT * FROM follows ORDER BY id").fetchall()
        except sqlite3.OperationalError:
            stats["follows"] = {
                "imported": 0, "skipped": 0, "skipped_orphan": 0
            }
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue
            if (
                row["follower_id"] not in existing_user_ids
                or row["following_id"] not in existing_user_ids
            ):
                orphan += 1
                continue

            follow = Follow(
                id=row["id"],
                follower_id=row["follower_id"],
                following_id=row["following_id"],
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
            )
            session.add(follow)
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["follows"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "关注表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )

    def _import_announcements(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入公告表。"""
        imported = 0
        skipped = 0
        orphan = 0
        existing_ids = self._load_existing_ids(session, Announcement)
        existing_user_ids = self._load_existing_ids(session, User)

        try:
            rows = conn.execute(
                "SELECT * FROM announcements ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            stats["announcements"] = {
                "imported": 0, "skipped": 0, "skipped_orphan": 0
            }
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue
            if row["author_id"] not in existing_user_ids:
                orphan += 1
                continue

            # pinned_by 校验：不存在则置 NULL
            pinned_by = row["pinned_by"]
            if pinned_by is not None and pinned_by not in existing_user_ids:
                pinned_by = None

            created_at = _parse_localtime(row["created_at"]) or datetime.now(_UTC)
            updated_at = _parse_localtime(row["updated_at"]) or created_at

            announcement = Announcement(
                id=row["id"],
                author_id=row["author_id"],
                title=row["title"],
                content=row["content"],
                images=row["images"] or "[]",
                is_pinned=bool(row["is_pinned"]),
                pinned_at=_parse_localtime(row["pinned_at"]),
                pinned_by=pinned_by,
                created_at=created_at,
                updated_at=updated_at,
            )
            session.add(announcement)
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["announcements"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "公告表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )

    def _import_polls(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入投票表（polls + poll_options + poll_votes）。"""
        poll_imported = 0
        poll_skipped = 0
        option_imported = 0
        option_skipped = 0
        vote_imported = 0
        vote_skipped = 0
        vote_orphan = 0

        existing_poll_ids = self._load_existing_ids(session, Poll)
        existing_option_ids = self._load_existing_ids(session, PollOption)
        existing_vote_ids = self._load_existing_ids(session, PollVote)
        existing_post_ids = self._load_existing_ids(session, Post)
        existing_user_ids = self._load_existing_ids(session, User)

        # --- polls ---
        try:
            poll_rows = conn.execute(
                "SELECT * FROM polls ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            poll_rows = []

        for row in poll_rows:
            if row["id"] in existing_poll_ids:
                poll_skipped += 1
                continue
            if row["post_id"] not in existing_post_ids:
                poll_skipped += 1
                continue

            poll = Poll(
                id=row["id"],
                post_id=row["post_id"],
                question=row["question"],
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
            )
            session.add(poll)
            existing_poll_ids.add(row["id"])
            poll_imported += 1

        session.flush()

        # --- poll_options ---
        try:
            option_rows = conn.execute(
                "SELECT * FROM poll_options ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            option_rows = []

        for row in option_rows:
            if row["id"] in existing_option_ids:
                option_skipped += 1
                continue
            if row["poll_id"] not in existing_poll_ids:
                option_skipped += 1
                continue

            option = PollOption(
                id=row["id"],
                poll_id=row["poll_id"],
                option_text=row["option_text"],
                sort_order=row["sort_order"] or 0,
            )
            session.add(option)
            existing_option_ids.add(row["id"])
            option_imported += 1

        session.flush()

        # --- poll_votes ---
        try:
            vote_rows = conn.execute(
                "SELECT * FROM poll_votes ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            vote_rows = []

        for row in vote_rows:
            if row["id"] in existing_vote_ids:
                vote_skipped += 1
                continue
            if row["poll_id"] not in existing_poll_ids:
                vote_orphan += 1
                continue
            if row["option_id"] not in existing_option_ids:
                vote_orphan += 1
                continue
            if row["user_id"] not in existing_user_ids:
                vote_orphan += 1
                continue

            vote = PollVote(
                id=row["id"],
                poll_id=row["poll_id"],
                option_id=row["option_id"],
                user_id=row["user_id"],
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
            )
            session.add(vote)
            existing_vote_ids.add(row["id"])
            vote_imported += 1

        session.flush()
        stats["polls"] = {
            "imported": poll_imported + option_imported + vote_imported,
            "skipped": poll_skipped + option_skipped + vote_skipped,
            "skipped_orphan": vote_orphan,
            "polls": poll_imported,
            "options": option_imported,
            "votes": vote_imported,
        }
        logger.info(
            "投票表: 投票 %d，选项 %d，投票记录 %d，跳过 %d，孤儿 %d",
            poll_imported,
            option_imported,
            vote_imported,
            poll_skipped + option_skipped + vote_skipped,
            vote_orphan,
        )

    def _import_reports(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入举报表。

        转换规则:
            - ``target_type='post'`` + ``target_id`` → ``post_id``
            - ``target_type='comment'`` + ``target_id`` → ``comment_id``
            - CHECK 约束要求 post_id 和 comment_id 二选一，
              目标不存在的举报会被跳过。
        """
        imported = 0
        skipped = 0
        orphan = 0
        existing_ids = self._load_existing_ids(session, Report)
        existing_post_ids = self._load_existing_ids(session, Post)
        existing_comment_ids = self._load_existing_ids(session, Comment)
        existing_user_ids = self._load_existing_ids(session, User)

        try:
            rows = conn.execute("SELECT * FROM reports ORDER BY id").fetchall()
        except sqlite3.OperationalError:
            stats["reports"] = {
                "imported": 0, "skipped": 0, "skipped_orphan": 0
            }
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue
            if row["reporter_id"] not in existing_user_ids:
                orphan += 1
                continue

            # target_type + target_id → post_id / comment_id
            post_id: Optional[int] = None
            comment_id: Optional[int] = None

            if row["target_type"] == "post":
                if row["target_id"] in existing_post_ids:
                    post_id = row["target_id"]
                else:
                    orphan += 1
                    continue
            elif row["target_type"] == "comment":
                if row["target_id"] in existing_comment_ids:
                    comment_id = row["target_id"]
                else:
                    orphan += 1
                    continue
            else:
                orphan += 1
                continue

            # handler_admin_id 校验
            handler_admin_id = row["handler_admin_id"]
            if (
                handler_admin_id is not None
                and handler_admin_id not in existing_user_ids
            ):
                handler_admin_id = None

            # 状态校验：非法值回退为 pending
            status_str = row["status"]
            try:
                status = ReportStatus(status_str)
            except ValueError:
                status = ReportStatus.pending
                logger.warning(
                    "举报 #%d 状态 '%s' 非法，回退为 pending",
                    row["id"],
                    status_str,
                )

            report = Report(
                id=row["id"],
                post_id=post_id,
                comment_id=comment_id,
                reporter_id=row["reporter_id"],
                reason=row["reason"],
                status=status,
                in_review_at=_parse_localtime(row["in_review_at"]),
                handler_admin_id=handler_admin_id,
                handled_at=_parse_localtime(row["handled_at"]),
                resolution=row["resolution"] or "",
                admin_note=row["admin_note"] or "",
                action=ReportAction.none,
                content_snapshot="",
                snapshot_author_no="",
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
            )
            session.add(report)
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["reports"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "举报表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )

    def _import_tree_hole_submissions(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入树洞投稿表。"""
        imported = 0
        skipped = 0
        orphan = 0
        existing_ids = self._load_existing_ids(session, TreeHoleSubmission)
        existing_user_ids = self._load_existing_ids(session, User)
        existing_post_ids = self._load_existing_ids(session, Post)

        try:
            rows = conn.execute(
                "SELECT * FROM tree_hole_submissions ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            stats["tree_hole_submissions"] = {
                "imported": 0, "skipped": 0, "skipped_orphan": 0
            }
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue
            if row["submitter_id"] not in existing_user_ids:
                orphan += 1
                continue

            # reviewer_id 校验
            reviewer_id = row["reviewer_id"]
            if (
                reviewer_id is not None
                and reviewer_id not in existing_user_ids
            ):
                reviewer_id = None

            # post_id 校验
            post_id = row["post_id"]
            if post_id is not None and post_id not in existing_post_ids:
                post_id = None

            # 状态校验
            status_str = row["status"]
            try:
                status = TreeHoleStatus(status_str)
            except ValueError:
                status = TreeHoleStatus.pending
                logger.warning(
                    "树洞投稿 #%d 状态 '%s' 非法，回退为 pending",
                    row["id"],
                    status_str,
                )

            submission = TreeHoleSubmission(
                id=row["id"],
                submitter_id=row["submitter_id"],
                content=row["content"],
                images=row["images"] or "[]",
                is_anonymous=bool(row["is_anonymous"]),
                status=status,
                reviewer_id=reviewer_id,
                reject_reason=row["reject_reason"] or "",
                post_id=post_id,
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
                reviewed_at=_parse_localtime(row["reviewed_at"]),
            )
            session.add(submission)
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["tree_hole_submissions"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "树洞投稿表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )

    def _import_invite_codes(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入邀请码表。

        转换规则:
            - 旧 ``admin_invite_codes`` → 新 ``invite_codes``
            - ``code``（明文）→ ``code_hash``（SHA-256）
            - ``bound_student_no`` 从 ``used_by`` 用户推导，无则空字符串
            - 新增自增 ``id``
        """
        imported = 0
        skipped = 0
        orphan = 0
        existing_hashes = set(
            session.scalars(select(InviteCode.code_hash)).all()
        )
        existing_user_ids = self._load_existing_ids(session, User)

        # 学号缓存
        student_no_cache: dict[int, str] = {}
        for uid in existing_user_ids:
            user = session.get(User, uid)
            if user:
                student_no_cache[uid] = user.student_no

        try:
            rows = conn.execute(
                "SELECT * FROM admin_invite_codes ORDER BY code"
            ).fetchall()
        except sqlite3.OperationalError:
            stats["invite_codes"] = {
                "imported": 0, "skipped": 0, "skipped_orphan": 0
            }
            return

        for row in rows:
            # 明文 code → SHA-256 hash
            code_hash = hashlib.sha256(
                row["code"].encode("utf-8")
            ).hexdigest()

            if code_hash in existing_hashes:
                skipped += 1
                continue

            # created_by 校验
            created_by = row["created_by"]
            if created_by not in existing_user_ids:
                orphan += 1
                continue

            # used_by 校验
            used_by = row["used_by"]
            if used_by is not None and used_by not in existing_user_ids:
                used_by = None

            # bound_student_no: 从 used_by 用户推导
            bound_student_no = ""
            if used_by is not None:
                bound_student_no = student_no_cache.get(used_by, "")

            # role 转换
            try:
                role = UserRole(row["role"])
            except ValueError:
                role = UserRole.site_admin
                logger.warning(
                    "邀请码 '%s' role '%s' 非法，回退为 site_admin",
                    row["code"],
                    row["role"],
                )

            invite = InviteCode(
                code_hash=code_hash,
                bound_student_no=bound_student_no,
                role=role,
                created_by=created_by,
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
                expires_at=_parse_localtime(row["expires_at"])
                or datetime.now(_UTC),
                used_by=used_by,
                used_at=_parse_localtime(row["used_at"]),
            )
            session.add(invite)
            existing_hashes.add(code_hash)
            imported += 1

        session.flush()
        stats["invite_codes"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "邀请码表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )

    def _import_notifications(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入通知表。"""
        imported = 0
        skipped = 0
        orphan = 0
        existing_ids = self._load_existing_ids(session, Notification)
        existing_user_ids = self._load_existing_ids(session, User)
        existing_post_ids = self._load_existing_ids(session, Post)
        existing_comment_ids = self._load_existing_ids(session, Comment)

        try:
            rows = conn.execute(
                "SELECT * FROM notifications ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            stats["notifications"] = {
                "imported": 0, "skipped": 0, "skipped_orphan": 0
            }
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue
            if row["recipient_id"] not in existing_user_ids:
                orphan += 1
                continue

            # actor_id 校验（可为 NULL）
            actor_id = row["actor_id"]
            if actor_id is not None and actor_id not in existing_user_ids:
                actor_id = None

            # post_id 校验（可为 NULL）
            post_id = row["post_id"]
            if post_id is not None and post_id not in existing_post_ids:
                post_id = None

            # comment_id 校验（可为 NULL）
            comment_id = row["comment_id"]
            if (
                comment_id is not None
                and comment_id not in existing_comment_ids
            ):
                comment_id = None

            notification = Notification(
                id=row["id"],
                recipient_id=row["recipient_id"],
                actor_id=actor_id,
                type=row["type"],
                post_id=post_id,
                comment_id=comment_id,
                message=row["message"],
                is_read=bool(row["is_read"]),
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
            )
            session.add(notification)
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["notifications"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "通知表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )

    def _import_topic_pins(
        self,
        session: Session,
        conn: sqlite3.Connection,
        stats: dict,
    ) -> None:
        """导入专题置顶表。"""
        imported = 0
        skipped = 0
        orphan = 0
        existing_ids = self._load_existing_ids(session, TopicPin)
        existing_post_ids = self._load_existing_ids(session, Post)
        existing_user_ids = self._load_existing_ids(session, User)

        try:
            rows = conn.execute(
                "SELECT * FROM topic_pins ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            stats["topic_pins"] = {
                "imported": 0, "skipped": 0, "skipped_orphan": 0
            }
            return

        for row in rows:
            if row["id"] in existing_ids:
                skipped += 1
                continue
            if row["post_id"] not in existing_post_ids:
                orphan += 1
                continue
            if row["pinned_by"] not in existing_user_ids:
                orphan += 1
                continue

            pin = TopicPin(
                id=row["id"],
                tag=row["tag"],
                post_id=row["post_id"],
                pinned_by=row["pinned_by"],
                created_at=_parse_localtime(row["created_at"])
                or datetime.now(_UTC),
            )
            session.add(pin)
            existing_ids.add(row["id"])
            imported += 1

        session.flush()
        stats["topic_pins"] = {
            "imported": imported,
            "skipped": skipped,
            "skipped_orphan": orphan,
        }
        logger.info(
            "专题置顶表: 导入 %d，跳过 %d，孤儿 %d", imported, skipped, orphan
        )
