"""测试 Alembic 迁移。

覆盖：
- 空数据库 upgrade 成功
- 第二次 upgrade 无变化（幂等）
- downgrade/upgrade 至少在测试库完成一次往返
- upgrade 后所有预期表存在
- nickname_key 列存在且有唯一索引

运行：
    python tests/test_migrations.py
    pytest tests/test_migrations.py -v
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
from pathlib import Path

# Windows GBK 控制台兼容
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, io.UnsupportedOperation):
    pass

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

os.environ.setdefault("SECRET_KEY", "test-secret-key-for-migrations")
os.environ.setdefault("AI_ENABLED", "0")


# =====================================================
# 辅助
# =====================================================

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


def step(name, fn):
    try:
        fn()
        PASSED.append(name)
        print(f"  ✅ {name}")
    except Exception as exc:
        FAILED.append((name, str(exc)))
        print(f"  ❌ {name}: {exc}")


def _cleanup_db(db_path: str):
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.unlink(f"{db_path}{suffix}")
        except OSError:
            pass


def _make_app(db_path: str):
    """创建指向指定 SQLite 文件的 app 实例。"""
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    from campusshare import create_app
    app = create_app("testing")
    return app


EXPECTED_TABLES = {
    "users", "user_profiles", "posts", "comments", "tags", "post_tags",
    "post_likes", "comment_likes", "post_views", "notifications",
    "announcements", "reports", "polls", "poll_options", "poll_votes",
    "topic_pins", "follows", "comment_mentions", "tree_hole_submissions",
    "audit_logs", "invite_codes",
}


# =====================================================
# 测试用例
# =====================================================

def test_empty_database_upgrade_succeeds():
    """空数据库执行一次 flask db upgrade 即到 head。"""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(db_path)

    old_url = os.environ.get("DATABASE_URL")
    try:
        app = _make_app(db_path)
        with app.app_context():
            from flask_migrate import upgrade
            upgrade()

            from sqlalchemy import inspect
            from campusshare.extensions import db
            inspector = inspect(db.engine)
            tables = set(inspector.get_table_names())

        missing = EXPECTED_TABLES - tables
        assert not missing, f"缺少表: {missing}"
    finally:
        if old_url is not None:
            os.environ["DATABASE_URL"] = old_url
        else:
            os.environ.pop("DATABASE_URL", None)
        _cleanup_db(db_path)


def test_second_upgrade_no_change():
    """重复执行 upgrade 保持幂等，不报错。"""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(db_path)

    old_url = os.environ.get("DATABASE_URL")
    try:
        app = _make_app(db_path)
        with app.app_context():
            from flask_migrate import upgrade
            upgrade()  # 第一次
            upgrade()  # 第二次，应无变化

            from sqlalchemy import inspect
            from campusshare.extensions import db
            inspector = inspect(db.engine)
            tables_after_first = set(inspector.get_table_names())

        # 第二次 upgrade 不应改变表结构
        with app.app_context():
            from flask_migrate import upgrade
            upgrade()
            from sqlalchemy import inspect
            from campusshare.extensions import db
            inspector = inspect(db.engine)
            tables_after_second = set(inspector.get_table_names())

        assert tables_after_first == tables_after_second, "第二次 upgrade 后表结构不应变化"
    finally:
        if old_url is not None:
            os.environ["DATABASE_URL"] = old_url
        else:
            os.environ.pop("DATABASE_URL", None)
        _cleanup_db(db_path)


def test_downgrade_upgrade_roundtrip():
    """downgrade 到 base 再 upgrade 回 head 应成功。"""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(db_path)

    old_url = os.environ.get("DATABASE_URL")
    try:
        app = _make_app(db_path)
        with app.app_context():
            from flask_migrate import upgrade, downgrade
            from sqlalchemy import inspect
            from campusshare.extensions import db

            # 先 upgrade 到 head
            upgrade()
            inspector = inspect(db.engine)
            tables_upgraded = set(inspector.get_table_names())
            assert tables_upgraded, "upgrade 后应有表"

            # downgrade 到 base（删除所有表）
            downgrade(revision="base")
            inspector = inspect(db.engine)
            tables_downgraded = set(inspector.get_table_names())
            # alembic_version 表在 downgrade 后仍会保留，这是正常行为
            tables_downgraded.discard("alembic_version")
            assert not tables_downgraded, f"downgrade 到 base 后不应有业务表: {tables_downgraded}"

            # 再 upgrade 回 head
            upgrade()
            inspector = inspect(db.engine)
            tables_restored = set(inspector.get_table_names())

        assert tables_restored == tables_upgraded, (
            f"往返后表结构不一致: {tables_restored ^ tables_upgraded}"
        )
    finally:
        if old_url is not None:
            os.environ["DATABASE_URL"] = old_url
        else:
            os.environ.pop("DATABASE_URL", None)
        _cleanup_db(db_path)


def test_nickname_key_column_exists():
    """upgrade 后 users 表应有 nickname_key 列且有唯一索引。"""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(db_path)

    old_url = os.environ.get("DATABASE_URL")
    try:
        app = _make_app(db_path)
        with app.app_context():
            from flask_migrate import upgrade
            upgrade()

            from sqlalchemy import inspect
            from campusshare.extensions import db
            inspector = inspect(db.engine)

            # 检查列存在
            columns = {col["name"] for col in inspector.get_columns("users")}
            assert "nickname_key" in columns, f"users 表缺少 nickname_key 列: {columns}"

            # 检查唯一索引存在
            indexes = inspector.get_indexes("users")
            nickname_key_idx = [
                idx for idx in indexes
                if "nickname_key" in idx.get("column_names", [])
            ]
            assert nickname_key_idx, f"users 表缺少 nickname_key 索引: {indexes}"
            assert any(idx.get("unique") for idx in nickname_key_idx), (
                "nickname_key 索引应为唯一索引"
            )

            # 检查 nickname 列没有 NOCASE 排序规则
            nickname_col = next(
                col for col in inspector.get_columns("users") if col["name"] == "nickname"
            )
            collation = nickname_col.get("collation")
            assert collation is None or collation == "", (
                f"nickname 列不应有 NOCASE 排序规则，实际为: {collation}"
            )
    finally:
        if old_url is not None:
            os.environ["DATABASE_URL"] = old_url
        else:
            os.environ.pop("DATABASE_URL", None)
        _cleanup_db(db_path)


def test_nickname_key_set_on_user_creation():
    """创建用户时 nickname_key 应自动设为 nickname.casefold()。"""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(db_path)

    old_url = os.environ.get("DATABASE_URL")
    try:
        app = _make_app(db_path)
        with app.app_context():
            from flask_migrate import upgrade
            upgrade()

            from campusshare.services.user_service import create_user, get_user_by_student_no
            uid = create_user("25100001", "TestUser", "password123")
            user_dict = get_user_by_student_no("25100001")

            from campusshare.extensions import db
            from campusshare.models.users import User
            from sqlalchemy import select
            user = db.session.execute(
                select(User).where(User.id == uid)
            ).scalar_one()

            assert user.nickname == "TestUser"
            assert user.nickname_key == "testuser", (
                f"nickname_key 应为 'testuser'，实际为 '{user.nickname_key}'"
            )
    finally:
        if old_url is not None:
            os.environ["DATABASE_URL"] = old_url
        else:
            os.environ.pop("DATABASE_URL", None)
        _cleanup_db(db_path)


# =====================================================
# 主入口
# =====================================================

TEST_FUNCTIONS = [
    ("空数据库 upgrade 成功", test_empty_database_upgrade_succeeds),
    ("重复 upgrade 幂等", test_second_upgrade_no_change),
    ("downgrade/upgrade 往返", test_downgrade_upgrade_roundtrip),
    ("nickname_key 列存在且有唯一索引", test_nickname_key_column_exists),
    ("创建用户时 nickname_key 自动设置", test_nickname_key_set_on_user_creation),
]


def main():
    print("测试 Alembic 迁移\n")
    for name, fn in TEST_FUNCTIONS:
        step(name, fn)

    print("\n" + "=" * 60)
    print(f"通过：{len(PASSED)}    失败：{len(FAILED)}")
    if FAILED:
        print("\n失败明细：")
        for name, err in FAILED:
            print(f"  ❌ {name}\n      {err}")
    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
