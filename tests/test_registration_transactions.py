"""
事务性注册测试：验证 register_user 的原子性和边界条件。

策略：
- 在 import app 之前，把 database.DATABASE_PATH 切到临时文件，
  确保测试在隔离的临时数据库中运行。
- create_app() 不再自动建表；测试通过 flask_migrate.upgrade() 执行
  Alembic 迁移来创建表结构。
- 直接调用 database.register_user() 服务层函数，不走 HTTP 层。
- 每个测试前重置数据库（删表重建），确保完全隔离。

运行：
    python tests/test_registration_transactions.py
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path

# Windows GBK 控制台无法打印 emoji；强制以 UTF-8 输出避免 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, io.UnsupportedOperation):
    pass

# ----------------------------------------------------------------------
# 1) 隔离环境：临时数据库 + 必备环境变量
# ----------------------------------------------------------------------

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

os.environ["SECRET_KEY"] = "test-secret-key-only-for-registration-tx"
os.environ["DEBUG"] = "0"
os.environ["AI_ENABLED"] = "0"

# 临时数据库文件
_tmp_db_fd, _tmp_db_path = tempfile.mkstemp(prefix="campus_regtx_", suffix=".db")
os.close(_tmp_db_fd)
os.unlink(_tmp_db_path)

# 注入临时路径必须在 import app 之前
import database as db   # noqa: E402

db.DATABASE_PATH = Path(_tmp_db_path)

import app as app_module   # noqa: E402

app = app_module.app
app.config["TESTING"] = True

# create_app() 不再自动建表，需显式执行 Alembic 迁移
from flask_migrate import upgrade as _alembic_upgrade  # noqa: E402
with app.app_context():
    _alembic_upgrade()

# 为 SQLAlchemy 连接设置 SQLite busy_timeout，确保并发写不会立即报 "database is locked"
from sqlalchemy import event as _sa_event  # noqa: E402
from campusshare.extensions import db as _flask_db  # noqa: E402


with app.app_context():
    @_sa_event.listens_for(_flask_db.engine, "connect")
    def _set_sqlite_busy_timeout(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA busy_timeout = 5000")
        cursor.close()


# ----------------------------------------------------------------------
# 2) 辅助函数 & 常量
# ----------------------------------------------------------------------

PASSWORD = "Test@1234"

# 学号常量
ADMIN_SNO_1 = "25100081"
ADMIN_SNO_2 = "25100082"
ADMIN_SNO_3 = "25100083"
ADMIN_SNO_4 = "25100084"
ADMIN_SNO_5 = "25100085"
TH_ADMIN_SNO_1 = "25100086"
TH_ADMIN_SNO_2 = "25100087"
TH_ADMIN_SNO_3 = "25100088"
USER_SNO_1 = "25100010"
USER_SNO_2 = "25100020"


def reset_database():
    """删表重建，确保每个测试从干净状态开始。"""
    from campusshare.extensions import db as flask_db
    flask_db.drop_all()
    flask_db.create_all()


def create_first_admin():
    """通过 db.create_user 直接创建首个站点管理员（模拟 CLI create-admin）。"""
    return db.create_user(ADMIN_SNO_1, "首个管理员", PASSWORD)


def make_invite(bound_student_no, role, ttl_hours=24):
    """快捷创建邀请码的包装。"""
    admin_id = db.get_user_by_student_no(ADMIN_SNO_1)["id"]
    return db.create_admin_invite_code(admin_id, bound_student_no, role, ttl_hours)


def expire_invite_code(code):
    """把指定邀请码的 expires_at 改成过去时间。"""
    from campusshare.extensions import db as flask_db
    from campusshare.models.invite import InviteCode
    from campusshare.services.invite_service import _hash_code

    code_hash = _hash_code(code)
    flask_db.session.execute(
        flask_db.update(InviteCode)
        .where(InviteCode.code_hash == code_hash)
        .values(expires_at=datetime.utcnow() - timedelta(hours=1))
    )
    flask_db.session.commit()


def mark_invite_used(code, user_id=None):
    """手动把邀请码标记为已用（绕过 register_user，用于测试「已用码」场景）。"""
    from campusshare.extensions import db as flask_db
    from campusshare.models.invite import InviteCode
    from campusshare.services.invite_service import _hash_code

    code_hash = _hash_code(code)
    values = {"used_at": datetime.utcnow()}
    if user_id is not None:
        values["used_by"] = user_id
    flask_db.session.execute(
        flask_db.update(InviteCode)
        .where(InviteCode.code_hash == code_hash)
        .values(**values)
    )
    flask_db.session.commit()


def get_invite_status(code):
    """查询邀请码当前状态。"""
    from campusshare.services.invite_service import _hash_code
    code_hash = _hash_code(code)
    for c in db.list_admin_invite_codes(limit=100):
        if c["code_hash"] == code_hash:
            return c["status"]
    return None


# ----------------------------------------------------------------------
# 3) 测试用例
# ----------------------------------------------------------------------

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


def step(name, fn):
    try:
        fn()
        PASSED.append(name)
        print(f"  PASS {name}")
    except AssertionError as e:
        FAILED.append((name, str(e)))
        print(f"  FAIL {name}\n     {e}")
    except Exception as e:   # noqa: BLE001
        FAILED.append((name, f"{type(e).__name__}: {e}"))
        print(f"  FAIL {name}\n     {type(e).__name__}: {e}")


# ---- 1. 正确邀请码注册成功 --------------------------------------------------

def test_valid_invite_registration_succeeds():
    """正确邀请码注册成功，且邀请码被标记为已用。"""
    with app.app_context():
        reset_database()
        create_first_admin()
        code = make_invite(ADMIN_SNO_2, db.INVITE_ROLE_SITE_ADMIN)

        user_id = db.register_user(ADMIN_SNO_2, "管理员2", PASSWORD, invite_code=code)

        assert user_id > 0, "应当返回有效的 user_id"
        user = db.get_user_by_student_no(ADMIN_SNO_2)
        assert user is not None, "用户应当存在"
        assert db.is_admin(user["id"]) is True, "应当是站点管理员"
        assert get_invite_status(code) == "used", "邀请码应当被标记为已用"


# ---- 2. 错误 bound_student_no 注册失败 -------------------------------------

def test_wrong_bound_student_no_fails():
    """邀请码绑定的学号与注册学号不一致时，注册失败且邀请码不被消费。"""
    with app.app_context():
        reset_database()
        create_first_admin()
        # 创建绑定到 ADMIN_SNO_2 的码
        code = make_invite(ADMIN_SNO_2, db.INVITE_ROLE_SITE_ADMIN)

        # 用 ADMIN_SNO_3（也是 admin 段）去用这个码 → bound_student_no 不匹配
        try:
            db.register_user(ADMIN_SNO_3, "管理员3", PASSWORD, invite_code=code)
            assert False, "bound_student_no 不匹配时应当抛出 ValueError"
        except ValueError as e:
            assert "学号" in str(e) or "不适用" in str(e), \
                f"错误消息应提示学号不匹配，实际：{e}"

        # 邀请码不应被消费
        assert get_invite_status(code) == "unused", "bound_student_no 不匹配不应消费码"
        # 用户不应被创建
        assert db.get_user_by_student_no(ADMIN_SNO_3) is None, "不应创建用户"


# ---- 3. 过期邀请码注册失败 --------------------------------------------------

def test_expired_invite_fails():
    """过期的邀请码注册失败，且不被消费（状态保持 expired/unused 不变）。"""
    with app.app_context():
        reset_database()
        create_first_admin()
        code = make_invite(ADMIN_SNO_2, db.INVITE_ROLE_SITE_ADMIN, ttl_hours=1)
        expire_invite_code(code)

        try:
            db.register_user(ADMIN_SNO_2, "管理员2", PASSWORD, invite_code=code)
            assert False, "过期邀请码应当抛出 ValueError"
        except ValueError as e:
            assert "过期" in str(e), f"错误消息应提示过期，实际：{e}"

        assert db.get_user_by_student_no(ADMIN_SNO_2) is None, "不应创建用户"


# ---- 4. 已用邀请码注册失败 --------------------------------------------------

def test_used_invite_fails():
    """已使用的邀请码注册失败。"""
    with app.app_context():
        reset_database()
        create_first_admin()
        code = make_invite(ADMIN_SNO_2, db.INVITE_ROLE_SITE_ADMIN)
        # 手动标记为已用
        mark_invite_used(code)

        try:
            db.register_user(ADMIN_SNO_2, "管理员2", PASSWORD, invite_code=code)
            assert False, "已用邀请码应当抛出 ValueError"
        except ValueError as e:
            assert "已被使用" in str(e), f"错误消息应提示已使用，实际：{e}"

        assert db.get_user_by_student_no(ADMIN_SNO_2) is None, "不应创建用户"


# ---- 5. 角色 mismatch 邀请码注册失败 ---------------------------------------

def test_wrong_role_invite_fails():
    """site_admin 邀请码不能用于 tree_hole_admin 学号段，反之亦然。"""
    with app.app_context():
        reset_database()
        create_first_admin()
        # 创建绑定到 TH_ADMIN_SNO_1 的 site_admin 码
        # 注意：create_admin_invite_code 会校验 bound_student_no 与 role 匹配，
        # 所以不能创建 role=site_admin 但 bound=tree_hole 段学号的码。
        # 改为：创建一个 site_admin 码绑定到 ADMIN_SNO_2，然后让 TH_ADMIN_SNO_1 使用它。
        # TH_ADMIN_SNO_1 的 required_role 是 tree_hole_admin，
        # 而码的 role 是 site_admin → role 不匹配
        code = make_invite(ADMIN_SNO_2, db.INVITE_ROLE_SITE_ADMIN)

        try:
            db.register_user(TH_ADMIN_SNO_1, "树洞管理员1", PASSWORD, invite_code=code)
            assert False, "角色不匹配的邀请码应当抛出 ValueError"
        except ValueError as e:
            assert "不适用" in str(e) or "学号段" in str(e), \
                f"错误消息应提示角色不匹配，实际：{e}"

        assert db.get_user_by_student_no(TH_ADMIN_SNO_1) is None, "不应创建用户"
        assert get_invite_status(code) == "unused", "角色不匹配不应消费码"


# ---- 6. 昵称冲突不消费邀请码 ------------------------------------------------

def test_nickname_conflict_does_not_consume_invite():
    """昵称冲突时注册失败，邀请码不被消费。"""
    with app.app_context():
        reset_database()
        create_first_admin()
        # 先创建一个叫 "重名昵称" 的普通用户
        db.create_user(USER_SNO_1, "重名昵称", PASSWORD)

        code = make_invite(ADMIN_SNO_2, db.INVITE_ROLE_SITE_ADMIN)

        try:
            db.register_user(ADMIN_SNO_2, "重名昵称", PASSWORD, invite_code=code)
            assert False, "昵称冲突应当抛出 ValueError"
        except ValueError as e:
            assert "昵称" in str(e), f"错误消息应提示昵称冲突，实际：{e}"

        # 邀请码不应被消费
        assert get_invite_status(code) == "unused", "昵称冲突不应消费邀请码"
        # 用户不应被创建
        assert db.get_user_by_student_no(ADMIN_SNO_2) is None, "不应创建用户"


# ---- 7. 普通用户无需邀请码注册成功 ------------------------------------------

def test_regular_user_registration_without_invite():
    """普通学号段（01-80）不需要邀请码即可注册。"""
    with app.app_context():
        reset_database()
        create_first_admin()

        user_id = db.register_user(USER_SNO_1, "普通用户A", PASSWORD)

        assert user_id > 0
        user = db.get_user_by_student_no(USER_SNO_1)
        assert user is not None
        assert not db.is_admin(user["id"]), "普通用户不应当是管理员"


# ---- 8. 管理员段无邀请码注册失败（无 bootstrap 例外） ------------------------

def test_admin_segment_without_invite_fails():
    """管理员学号段（81-85）不提供邀请码时注册失败，即使库中没有任何管理员。"""
    with app.app_context():
        reset_database()
        # 不创建任何管理员，直接尝试注册 admin 段学号
        # 此时库中没有任何 site_admin，但 register_user 不应有 bootstrap 例外
        try:
            db.register_user(ADMIN_SNO_1, "管理员1", PASSWORD, invite_code="")
            assert False, "管理员段无邀请码应当抛出 ValueError"
        except ValueError as e:
            assert "邀请码" in str(e), f"错误消息应提示需要邀请码，实际：{e}"

        assert db.get_user_by_student_no(ADMIN_SNO_1) is None, "不应创建用户"


# ---- 9. create_admin_invite_code 校验 bound_student_no 与 role 匹配 ----------

def test_create_invite_validates_bound_student_no():
    """create_admin_invite_code 校验 bound_student_no 与 role 匹配。"""
    with app.app_context():
        reset_database()
        create_first_admin()
        admin_id = db.get_user_by_student_no(ADMIN_SNO_1)["id"]

        # site_admin role 绑定到 tree_hole 段学号 → 应失败
        try:
            db.create_admin_invite_code(admin_id, TH_ADMIN_SNO_1, db.INVITE_ROLE_SITE_ADMIN)
            assert False, "site_admin 绑定 tree_hole 段学号应当抛出 ValueError"
        except ValueError as e:
            assert "学号段" in str(e) or "站点管理员" in str(e), \
                f"错误消息应提示学号段不匹配，实际：{e}"

        # tree_hole_admin role 绑定到 admin 段学号 → 应失败
        try:
            db.create_admin_invite_code(admin_id, ADMIN_SNO_2, db.INVITE_ROLE_TREE_HOLE_ADMIN)
            assert False, "tree_hole_admin 绑定 admin 段学号应当抛出 ValueError"
        except ValueError as e:
            assert "学号段" in str(e) or "树洞管理员" in str(e), \
                f"错误消息应提示学号段不匹配，实际：{e}"

        # 正确匹配应当成功
        code = db.create_admin_invite_code(admin_id, ADMIN_SNO_2, db.INVITE_ROLE_SITE_ADMIN)
        assert isinstance(code, str) and len(code) > 0, "应当返回有效的邀请码字符串"


# ---- 10. 并发注册：同一邀请码只有一个成功 -----------------------------------

def test_concurrent_registration_only_one_succeeds():
    """两个线程同时用同一个邀请码注册：恰好一个成功，另一个失败。"""
    with app.app_context():
        reset_database()
        create_first_admin()
        code = make_invite(ADMIN_SNO_2, db.INVITE_ROLE_SITE_ADMIN)

    results = {"success": 0, "failure": 0}
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def attempt(nickname_suffix):
        barrier.wait()  # 确保两个线程同时开始
        try:
            with app.app_context():
                db.register_user(
                    ADMIN_SNO_2,
                    f"并发管理员_{nickname_suffix}",
                    PASSWORD,
                    invite_code=code,
                )
                with lock:
                    results["success"] += 1
        except ValueError:
            with lock:
                results["failure"] += 1
        except Exception:   # noqa: BLE001
            with lock:
                results["failure"] += 1

    t1 = threading.Thread(target=attempt, args=("A",))
    t2 = threading.Thread(target=attempt, args=("B",))
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    assert results["success"] == 1, \
        f"应当恰好 1 个成功，实际 success={results['success']}, failure={results['failure']}"
    assert results["failure"] == 1, \
        f"应当恰好 1 个失败，实际 success={results['success']}, failure={results['failure']}"

    # 邀请码应当已被消费
    with app.app_context():
        assert get_invite_status(code) == "used", "并发后邀请码应当被标记为已用"


# ---- 11. 封闭内测：普通用户必须使用绑定学号的邀请码 --------------------------

def test_invite_only_regular_user_requires_bound_invite():
    """invite_only 模式下，普通用户无邀请码不可注册，正确邀请码可注册。"""
    old_mode = app.config.get("REGISTRATION_MODE")
    app.config["REGISTRATION_MODE"] = "invite_only"
    try:
        with app.app_context():
            reset_database()
            create_first_admin()

            try:
                db.register_user(USER_SNO_1, "封闭内测用户", PASSWORD)
                assert False, "invite_only 模式下普通用户无邀请码应失败"
            except ValueError as e:
                assert "邀请码" in str(e), f"错误消息应提示邀请码，实际：{e}"

            code = make_invite(USER_SNO_1, db.INVITE_ROLE_USER)
            user_id = db.register_user(
                USER_SNO_1,
                "封闭内测用户",
                PASSWORD,
                invite_code=code,
            )
            assert user_id > 0
            assert get_invite_status(code) == "used"
    finally:
        app.config["REGISTRATION_MODE"] = old_mode


def test_invite_only_regular_user_rejects_wrong_student():
    """绑定给另一学号的普通邀请码不可被冒用，失败后邀请码仍可用。"""
    old_mode = app.config.get("REGISTRATION_MODE")
    app.config["REGISTRATION_MODE"] = "invite_only"
    try:
        with app.app_context():
            reset_database()
            create_first_admin()
            code = make_invite(USER_SNO_1, db.INVITE_ROLE_USER)

            try:
                db.register_user(
                    USER_SNO_2,
                    "错误学号用户",
                    PASSWORD,
                    invite_code=code,
                )
                assert False, "绑定给其他学号的邀请码应失败"
            except ValueError as e:
                assert "当前学号" in str(e), f"错误消息应提示学号不匹配，实际：{e}"

            assert get_invite_status(code) == "unused", "失败不应消费邀请码"
    finally:
        app.config["REGISTRATION_MODE"] = old_mode


def test_batch_invites_validate_before_single_transaction():
    """批量邀请先全量校验；任一无效时不得写入部分数据。"""
    from campusshare.models.invite import InviteCode
    from campusshare.services.invite_service import create_invite_codes_batch
    from campusshare.extensions import db as flask_db

    with app.app_context():
        reset_database()
        create_first_admin()
        admin_id = db.get_user_by_student_no(ADMIN_SNO_1)["id"]

        try:
            create_invite_codes_batch(
                [
                    {"student_no": USER_SNO_1, "role": "user"},
                    {"student_no": ADMIN_SNO_2, "role": "user"},
                ],
                admin_id,
            )
            assert False, "角色与学号段不符时批量生成应失败"
        except ValueError:
            pass

        count = flask_db.session.query(InviteCode).count()
        assert count == 0, f"批量校验失败后不应写入邀请码，实际 {count} 条"

        rows = create_invite_codes_batch(
            [
                {"student_no": USER_SNO_1, "role": "user"},
                {"student_no": USER_SNO_2, "role": "user"},
            ],
            admin_id,
        )
        assert len(rows) == 2
        assert flask_db.session.query(InviteCode).count() == 2


# ----------------------------------------------------------------------
# 4) 入口
# ----------------------------------------------------------------------

TEST_FUNCTIONS = [
    ("正确邀请码 → 注册成功", test_valid_invite_registration_succeeds),
    ("bound_student_no 不匹配 → 注册失败且不消费码", test_wrong_bound_student_no_fails),
    ("过期邀请码 → 注册失败", test_expired_invite_fails),
    ("已用邀请码 → 注册失败", test_used_invite_fails),
    ("角色不匹配邀请码 → 注册失败且不消费码", test_wrong_role_invite_fails),
    ("昵称冲突 → 不消费邀请码", test_nickname_conflict_does_not_consume_invite),
    ("普通用户无需邀请码 → 注册成功", test_regular_user_registration_without_invite),
    ("管理员段无邀请码 → 注册失败（无 bootstrap 例外）", test_admin_segment_without_invite_fails),
    ("create_admin_invite_code 校验 bound_student_no 与 role", test_create_invite_validates_bound_student_no),
    ("并发注册同一邀请码 → 恰好一个成功", test_concurrent_registration_only_one_succeeds),
    ("封闭内测普通用户 → 必须使用绑定邀请码", test_invite_only_regular_user_requires_bound_invite),
    ("封闭内测普通用户 → 拒绝冒用其他学号邀请码", test_invite_only_regular_user_rejects_wrong_student),
    ("批量邀请码 → 全量校验后单事务写入", test_batch_invites_validate_before_single_transaction),
]


def main():
    print(f"使用临时数据库：{_tmp_db_path}\n")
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
