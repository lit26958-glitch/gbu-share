"""回归测试：被举报内容经过 30 天物理清理后，举报记录和审计快照仍可查询。

覆盖 P0 问题：
- 举报表 CHECK 约束与物理清理的设计冲突
- PostgreSQL 删除被举报帖子时，ON DELETE SET NULL 会让 post_id 为 NULL，
  旧约束「恰好一个非空」会违反 CHECK 约束导致事务失败。
- 修复后：target_type_snapshot + target_id_snapshot 保留原始引用，
  CHECK 约束允许两个外键均为 NULL。

也覆盖 SQLite 外键约束验证：
- 确认 SQLAlchemy 连接上 PRAGMA foreign_keys = ON 生效。

运行：
    python tests/test_report_purge.py
    pytest tests/test_report_purge.py -v
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

# Windows GBK 控制台兼容
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, io.UnsupportedOperation):
    pass

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

os.environ["SECRET_KEY"] = "test-secret-key-for-report-purge"
os.environ["DEBUG"] = "0"
os.environ["AI_ENABLED"] = "0"

# 临时数据库
_tmp_db_fd, _tmp_db_path = tempfile.mkstemp(prefix="campus_rpg_", suffix=".db")
os.close(_tmp_db_fd)
os.unlink(_tmp_db_path)

import database as db  # noqa: E402

db.DATABASE_PATH = Path(_tmp_db_path)

import app as app_module  # noqa: E402

app = app_module.app
app.config["TESTING"] = True

from flask_migrate import upgrade as _alembic_upgrade  # noqa: E402

with app.app_context():
    _alembic_upgrade()

# =====================================================
# 辅助
# =====================================================

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []
PASSWORD = "Test@1234"

ADMIN_SNO = "25100081"
USER_SNO = "25100010"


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


def _setup_admin():
    """通过 create_user 直接创建管理员（测试用，跳过邀请码流程）。"""
    from campusshare.services.user_service import create_user

    create_user(ADMIN_SNO, "管理员", PASSWORD)


def _setup_user():
    """注册普通用户。"""
    from campusshare.services.user_service import create_user

    create_user(USER_SNO, "用户A", PASSWORD)


# =====================================================
# 测试用例
# =====================================================


def test_sqlite_foreign_keys_on_sqlalchemy_connection():
    """SQLAlchemy 引擎的每个连接都应启用 foreign_keys = ON。"""
    from campusshare.extensions import db as _db

    with app.app_context():
        with _db.engine.connect() as conn:
            fk = conn.execute(
                _db.text("PRAGMA foreign_keys")
            ).scalar()
            assert fk == 1, f"foreign_keys 应为 1，实际为 {fk}"


def test_report_has_snapshot_on_creation():
    """创建举报时，target_type_snapshot 和 target_id_snapshot 应被写入。"""
    from campusshare.extensions import db as _db
    from campusshare.models.report import Report
    from campusshare.services.report_service import create_report

    with app.app_context():
        _setup_admin()
        _setup_user()

        admin_id = _db.session.execute(
            _db.text("SELECT id FROM users WHERE student_no = :sno"),
            {"sno": ADMIN_SNO},
        ).scalar()
        user_id = _db.session.execute(
            _db.text("SELECT id FROM users WHERE student_no = :sno"),
            {"sno": USER_SNO},
        ).scalar()

        # 创建帖子
        from campusshare.services.post_service import create_post
        post_id = create_post(
            user_id=user_id,
            title="被举报的帖子",
            content="这是测试内容",
            tags=["校园生活"],
        )

        # 举报帖子
        report_id = create_report(
            target_type="post",
            target_id=post_id,
            reporter_id=user_id,
            reason="测试举报",
        )

        # 验证快照字段
        report = _db.session.get(Report, report_id)
        assert report.target_type_snapshot == "post", \
            f"target_type_snapshot 应为 'post'，实际为 '{report.target_type_snapshot}'"
        assert report.target_id_snapshot == post_id, \
            f"target_id_snapshot 应为 {post_id}，实际为 {report.target_id_snapshot}"

        # 清理
        _db.session.execute(
            _db.delete(Report).where(Report.id == report_id)
        )
        from campusshare.services.post_service import delete_post
        delete_post(post_id, deleted_by=admin_id)
        _db.session.commit()


def test_purge_reported_post_keeps_report_with_snapshot():
    """被举报帖子经过 30 天清理后，举报记录仍可查询，快照保留原始引用。"""
    from campusshare.extensions import db as _db
    from campusshare.models.report import Report
    from campusshare.services.post_service import create_post, delete_post
    from campusshare.services.report_service import create_report, get_report_by_id
    from campusshare.services.moderation_service import purge_deleted
    from campusshare.models.post import Post

    with app.app_context():
        admin_id = _db.session.execute(
            _db.text("SELECT id FROM users WHERE student_no = :sno"),
            {"sno": ADMIN_SNO},
        ).scalar()
        user_id = _db.session.execute(
            _db.text("SELECT id FROM users WHERE student_no = :sno"),
            {"sno": USER_SNO},
        ).scalar()

        # 1. 创建帖子
        post_id = create_post(
            user_id=user_id,
            title="将被清理的被举报帖子",
            content="这是将被物理删除的内容",
            tags=["校园生活"],
        )

        # 2. 举报帖子
        report_id = create_report(
            target_type="post",
            target_id=post_id,
            reporter_id=user_id,
            reason="违规内容",
        )

        # 3. 软删除帖子
        delete_post(post_id, deleted_by=admin_id)

        # 4. 手动将 deleted_at 设为 31 天前，使其超过 30 天保留期
        old_date = datetime.utcnow() - timedelta(days=31)
        _db.session.execute(
            _db.update(Post)
            .where(Post.id == post_id)
            .values(deleted_at=old_date)
        )
        _db.session.commit()

        # 5. 执行物理清理
        result = purge_deleted(dry_run=False)
        assert result["posts_purged"] == 1, \
            f"应清理 1 个帖子，实际 {result['posts_purged']}"

        # 6. 验证帖子已被物理删除
        post = _db.session.get(Post, post_id)
        assert post is None, "帖子应已被物理删除"

        # 7. 验证举报记录仍然存在
        report = _db.session.get(Report, report_id)
        assert report is not None, "举报记录不应被删除"

        # 8. 验证外键已被 SET NULL
        assert report.post_id is None, \
            f"帖子被删除后 post_id 应为 NULL，实际为 {report.post_id}"

        # 9. 验证快照字段保留了原始引用
        assert report.target_type_snapshot == "post", \
            f"target_type_snapshot 应为 'post'，实际为 '{report.target_type_snapshot}'"
        assert report.target_id_snapshot == post_id, \
            f"target_id_snapshot 应为 {post_id}，实际为 {report.target_id_snapshot}"

        # 10. 验证 get_report_by_id 能正确返回快照信息
        report_dict = get_report_by_id(report_id)
        assert report_dict is not None, "get_report_by_id 不应返回 None"
        assert report_dict["target_type"] == "post", \
            f"target_type 应从快照恢复为 'post'，实际为 '{report_dict['target_type']}'"
        assert report_dict["target_id"] == post_id, \
            f"target_id 应从快照恢复为 {post_id}，实际为 {report_dict['target_id']}"

        # 清理
        _db.session.execute(
            _db.delete(Report).where(Report.id == report_id)
        )
        _db.session.commit()


def test_purge_reported_comment_keeps_report_with_snapshot():
    """被举报评论经过 30 天清理后，举报记录仍可查询，快照保留原始引用。"""
    from campusshare.extensions import db as _db
    from campusshare.models.report import Report
    from campusshare.models.comment import Comment
    from campusshare.services.post_service import create_post
    from campusshare.services.comment_service import create_comment, delete_comment
    from campusshare.services.report_service import create_report, get_report_by_id
    from campusshare.services.moderation_service import purge_deleted

    with app.app_context():
        admin_id = _db.session.execute(
            _db.text("SELECT id FROM users WHERE student_no = :sno"),
            {"sno": ADMIN_SNO},
        ).scalar()
        user_id = _db.session.execute(
            _db.text("SELECT id FROM users WHERE student_no = :sno"),
            {"sno": USER_SNO},
        ).scalar()

        # 1. 创建帖子和评论
        post_id = create_post(
            user_id=user_id,
            title="评论举报测试帖",
            content="正文",
            tags=["校园生活"],
        )
        comment_id = create_comment(
            post_id=post_id,
            user_id=user_id,
            content="将被举报的评论",
        )

        # 2. 举报评论
        report_id = create_report(
            target_type="comment",
            target_id=comment_id,
            reporter_id=user_id,
            reason="评论违规",
        )

        # 3. 软删除评论
        delete_comment(comment_id, deleted_by=admin_id)

        # 4. 手动将 deleted_at 设为 31 天前
        old_date = datetime.utcnow() - timedelta(days=31)
        _db.session.execute(
            _db.update(Comment)
            .where(Comment.id == comment_id)
            .values(deleted_at=old_date)
        )
        _db.session.commit()

        # 5. 执行物理清理
        result = purge_deleted(dry_run=False)
        assert result["comments_purged"] >= 1, \
            f"应清理至少 1 条评论，实际 {result['comments_purged']}"

        # 6. 验证评论已被物理删除
        comment = _db.session.get(Comment, comment_id)
        assert comment is None, "评论应已被物理删除"

        # 7. 验证举报记录仍然存在且快照完好
        report = _db.session.get(Report, report_id)
        assert report is not None, "举报记录不应被删除"
        assert report.comment_id is None, \
            f"评论被删除后 comment_id 应为 NULL，实际为 {report.comment_id}"
        assert report.target_type_snapshot == "comment", \
            f"target_type_snapshot 应为 'comment'，实际为 '{report.target_type_snapshot}'"
        assert report.target_id_snapshot == comment_id, \
            f"target_id_snapshot 应为 {comment_id}，实际为 {report.target_id_snapshot}"

        # 8. 验证 get_report_by_id 能正确返回
        report_dict = get_report_by_id(report_id)
        assert report_dict is not None
        assert report_dict["target_type"] == "comment"
        assert report_dict["target_id"] == comment_id

        # 清理
        _db.session.execute(
            _db.delete(Report).where(Report.id == report_id)
        )
        from campusshare.services.post_service import delete_post
        delete_post(post_id, deleted_by=admin_id)
        _db.session.commit()


def test_check_constraint_allows_both_null():
    """CHECK 约束应允许 post_id 和 comment_id 同时为 NULL（清理后状态）。"""
    from campusshare.extensions import db as _db
    from campusshare.models.report import Report
    from campusshare.services.report_service import create_report, get_report_by_id
    from campusshare.services.post_service import create_post, delete_post
    from campusshare.services.moderation_service import purge_deleted
    from campusshare.models.post import Post

    with app.app_context():
        admin_id = _db.session.execute(
            _db.text("SELECT id FROM users WHERE student_no = :sno"),
            {"sno": ADMIN_SNO},
        ).scalar()
        user_id = _db.session.execute(
            _db.text("SELECT id FROM users WHERE student_no = :sno"),
            {"sno": USER_SNO},
        ).scalar()

        post_id = create_post(
            user_id=user_id,
            title="约束测试帖",
            content="内容",
            tags=["校园生活"],
        )
        report_id = create_report(
            target_type="post",
            target_id=post_id,
            reporter_id=user_id,
            reason="约束测试",
        )

        # 软删除 + 加速过期
        delete_post(post_id, deleted_by=admin_id)
        old_date = datetime.utcnow() - timedelta(days=31)
        _db.session.execute(
            _db.update(Post)
            .where(Post.id == post_id)
            .values(deleted_at=old_date)
        )
        _db.session.commit()

        # 物理清理
        purge_deleted(dry_run=False)

        # 直接用 SQL 检查约束不会阻止 post_id=NULL + comment_id=NULL
        report = _db.session.get(Report, report_id)
        assert report is not None
        assert report.post_id is None
        assert report.comment_id is None
        # 如果 CHECK 约束不允许同时为 NULL，上面的 session.get 会因
        # 事务回滚而返回 None 或抛出异常

        # 清理
        _db.session.execute(
            _db.delete(Report).where(Report.id == report_id)
        )
        _db.session.commit()


# =====================================================
# 主入口
# =====================================================

TEST_FUNCTIONS = [
    ("SQLite 连接启用 foreign_keys = ON", test_sqlite_foreign_keys_on_sqlalchemy_connection),
    ("举报创建时写入快照字段", test_report_has_snapshot_on_creation),
    ("被举报帖子清理后举报记录保留快照", test_purge_reported_post_keeps_report_with_snapshot),
    ("被举报评论清理后举报记录保留快照", test_purge_reported_comment_keeps_report_with_snapshot),
    ("CHECK 约束允许两个外键均为 NULL", test_check_constraint_allows_both_null),
]


def main():
    print("测试数据库约束与举报清理回归\n")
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
