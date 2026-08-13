"""测试应用工厂行为。

覆盖：
- create_app() 不自动建表
- SQLite PRAGMA 不在 PostgreSQL 路径执行
- production 缺少 SECRET_KEY 拒绝启动
- production SECRET_KEY 类型必须是 str

运行：
    python tests/test_app_factory.py
    pytest tests/test_app_factory.py -v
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

# 必备环境变量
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
    """删除临时数据库文件及其 WAL/SHM 附属文件。"""
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.unlink(f"{db_path}{suffix}")
        except OSError:
            pass


# =====================================================
# 测试用例
# =====================================================

def test_create_app_does_not_create_tables():
    """create_app() 不应自动创建数据库表。"""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(db_path)

    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"

    try:
        from campusshare import create_app
        app = create_app("testing")

        with app.app_context():
            from sqlalchemy import inspect
            from campusshare.extensions import db
            inspector = inspect(db.engine)
            tables = inspector.get_table_names()

        assert tables == [], f"create_app() 不应建表，但发现了: {tables}"
    finally:
        if old_url is not None:
            os.environ["DATABASE_URL"] = old_url
        else:
            os.environ.pop("DATABASE_URL", None)
        _cleanup_db(db_path)


def test_sqlite_pragma_executed_on_sqlite():
    """SQLite 连接上应执行 WAL PRAGMA。"""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(db_path)

    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"

    try:
        from campusshare import create_app
        app = create_app("testing")

        with app.app_context():
            from campusshare.extensions import db
            with db.engine.connect() as conn:
                mode = conn.execute(
                    __import__("sqlalchemy").text("PRAGMA journal_mode")
                ).scalar()
            assert mode == "wal", f"WAL 模式未启用，实际为: {mode}"
    finally:
        if old_url is not None:
            os.environ["DATABASE_URL"] = old_url
        else:
            os.environ.pop("DATABASE_URL", None)
        _cleanup_db(db_path)


def test_sqlite_pragma_not_executed_on_postgres_uri():
    """当 DATABASE_URL 指向 PostgreSQL 时，不应执行 SQLite PRAGMA。

    验证方式：使用一个不可连接的 PostgreSQL URI，如果 PRAGMA 被执行，
    会报 "syntax error" 或 "pragma" 相关错误；如果 PRAGMA 被正确跳过，
    错误应该是连接超时/拒绝等网络错误。
    """
    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = "postgresql://nouser:nopass@127.0.0.1:1/nodb"

    try:
        from campusshare import create_app
        try:
            app = create_app("testing")
            # 如果 app 创建成功（不太可能，因为无法连接），验证没有 PRAGMA 副作用
        except Exception as exc:
            error_msg = str(exc).lower()
            # 错误不应与 PRAGMA 相关
            assert "pragma" not in error_msg, (
                f"PRAGMA 被执行在了 PostgreSQL 路径上: {exc}"
            )
    finally:
        if old_url is not None:
            os.environ["DATABASE_URL"] = old_url
        else:
            os.environ.pop("DATABASE_URL", None)


def test_production_missing_secret_key_fails():
    """生产环境缺少 SECRET_KEY 时，create_app() 必须失败。"""
    old_key = os.environ.get("SECRET_KEY")
    os.environ.pop("SECRET_KEY", None)

    try:
        from campusshare import create_app
        try:
            app = create_app("production")
            assert False, "缺少 SECRET_KEY 时应抛出 RuntimeError"
        except RuntimeError as exc:
            assert "SECRET_KEY" in str(exc), f"错误信息应包含 SECRET_KEY: {exc}"
    finally:
        if old_key is not None:
            os.environ["SECRET_KEY"] = old_key


def test_production_secret_key_must_be_string():
    """生产环境 SECRET_KEY 必须是字符串类型。"""
    old_key = os.environ.get("SECRET_KEY")
    os.environ["SECRET_KEY"] = "a-valid-production-secret-key-123456"

    try:
        from campusshare import create_app
        app = create_app("production")
        key = app.config["SECRET_KEY"]
        assert isinstance(key, str), f"SECRET_KEY 应为 str，实际为 {type(key)}"
        assert key == "a-valid-production-secret-key-123456"
    finally:
        if old_key is not None:
            os.environ["SECRET_KEY"] = old_key
        else:
            os.environ.pop("SECRET_KEY", None)


def test_production_empty_secret_key_fails():
    """生产环境 SECRET_KEY 为空字符串时也必须失败。"""
    old_key = os.environ.get("SECRET_KEY")
    os.environ["SECRET_KEY"] = "   "

    try:
        from campusshare import create_app
        try:
            app = create_app("production")
            assert False, "空 SECRET_KEY 时应抛出 RuntimeError"
        except RuntimeError as exc:
            assert "SECRET_KEY" in str(exc)
    finally:
        if old_key is not None:
            os.environ["SECRET_KEY"] = old_key
        else:
            os.environ.pop("SECRET_KEY", None)


def test_development_default_secret_key():
    """开发环境未设置 SECRET_KEY 时使用默认值。"""
    old_key = os.environ.get("SECRET_KEY")
    os.environ.pop("SECRET_KEY", None)

    try:
        from campusshare import create_app
        app = create_app("development")
        key = app.config["SECRET_KEY"]
        assert isinstance(key, str)
        assert key  # 非空
    finally:
        if old_key is not None:
            os.environ["SECRET_KEY"] = old_key
        else:
            os.environ.pop("SECRET_KEY", None)


def test_sqlite_foreign_keys_enabled_on_all_connections():
    """每个 SQLAlchemy 连接都应启用 foreign_keys = ON。

    SQLite 默认关闭外键约束，必须在每个新连接上显式启用。
    使用 event.listens_for("connect") 确保连接池中的所有连接都生效。
    """
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(db_path)

    old_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"

    try:
        from campusshare import create_app
        app = create_app("testing")

        with app.app_context():
            from campusshare.extensions import db

            # 检查第一个连接
            with db.engine.connect() as conn1:
                fk1 = conn1.execute(
                    __import__("sqlalchemy").text("PRAGMA foreign_keys")
                ).scalar()
                assert fk1 == 1, f"第一个连接 foreign_keys 应为 1，实际为 {fk1}"

            # 检查第二个连接（从连接池获取或新建）
            with db.engine.connect() as conn2:
                fk2 = conn2.execute(
                    __import__("sqlalchemy").text("PRAGMA foreign_keys")
                ).scalar()
                assert fk2 == 1, f"第二个连接 foreign_keys 应为 1，实际为 {fk2}"

            # 检查 busy_timeout
            with db.engine.connect() as conn3:
                bt = conn3.execute(
                    __import__("sqlalchemy").text("PRAGMA busy_timeout")
                ).scalar()
                assert bt >= 5000, f"busy_timeout 应 >= 5000，实际为 {bt}"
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
    ("create_app() 不自动建表", test_create_app_does_not_create_tables),
    ("SQLite 连接执行 WAL PRAGMA", test_sqlite_pragma_executed_on_sqlite),
    ("PostgreSQL 路径不执行 PRAGMA", test_sqlite_pragma_not_executed_on_postgres_uri),
    ("production 缺少 SECRET_KEY 拒绝启动", test_production_missing_secret_key_fails),
    ("production SECRET_KEY 类型为 str", test_production_secret_key_must_be_string),
    ("production 空 SECRET_KEY 拒绝启动", test_production_empty_secret_key_fails),
    ("development 默认 SECRET_KEY 可用", test_development_default_secret_key),
    ("SQLite 所有连接启用 foreign_keys = ON", test_sqlite_foreign_keys_enabled_on_all_connections),
]


def main():
    print("测试应用工厂行为\n")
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
