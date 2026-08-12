"""审核生命周期测试：软删除、恢复、封禁、审计日志、purge。

覆盖 Task 5 要求：
1. 帖子和评论删除均只设置 deleted_at/deleted_by
2. 删除评论时整棵回复子树软删除
3. 管理员恢复操作
4. purge-deleted --dry-run 输出目标 ID、数量和文件
5. 正式 purge 只清理超过 30 天的记录
6. 举报结案保存内容快照
7. 举报结案、内容软删除、审计日志写入同一事务
8. 用户封禁/解封
9. 审计日志记录所有管理操作

运行：
    python tests/test_moderation.py
    pytest tests/test_moderation.py -v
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

os.environ["SECRET_KEY"] = "test-secret-key-for-moderation"
os.environ["DEBUG"] = "0"
os.environ["AI_ENABLED"] = "0"

# 临时数据库
_tmp_db_fd, _tmp_db_path = tempfile.mkstemp(prefix="campus_mod_", suffix=".db")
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
USER_SNO_1 = "25100010"
USER_SNO_2 = "25100020"
USER_SNO_3 = "25100030"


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


def reset_database():
    from campusshare.extensions import db as flask_db
    flask_db.drop_all()
    flask_db.create_all()


def setup_users():
    admin_id = db.create_user(ADMIN_SNO, "管理员", PASSWORD)
    db.set_user_role(admin_id, "admin")
    u1 = db.create_user(USER_SNO_1, "用户A", PASSWORD)
    u2 = db.create_user(USER_SNO_2, "用户B", PASSWORD)
    u3 = db.create_user(USER_SNO_3, "用户C", PASSWORD)
    return {"admin": admin_id, "u1": u1, "u2": u2, "u3": u3}


def create_test_post(user_id, title="测试帖子"):
    return db.create_post(
        user_id=user_id, title=title, content="测试内容", tags="校园生活",
    )


def create_test_comment(post_id, user_id, content="测试评论", parent_id=None):
    return db.create_comment(
        post_id=post_id, user_id=user_id, content=content, parent_id=parent_id,
    )


# =====================================================
# 测试用例：帖子软删除
# =====================================================

def test_post_soft_delete_sets_deleted_at_and_by():
    """帖子软删除设置 deleted_at 和 deleted_by。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        db.delete_post(post_id, deleted_by=users["admin"])

        from campusshare.extensions import db as flask_db
        from campusshare.models.post import Post
        post = flask_db.session.get(Post, post_id)
        assert post is not None, "帖子不应被物理删除"
        assert post.deleted_at is not None, "deleted_at 应被设置"
        assert post.deleted_by == users["admin"], "deleted_by 应为管理员 ID"


def test_post_soft_delete_without_deleted_by():
    """用户自行删除帖子时不传 deleted_by。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        db.delete_post(post_id)

        from campusshare.extensions import db as flask_db
        from campusshare.models.post import Post
        post = flask_db.session.get(Post, post_id)
        assert post is not None, "帖子不应被物理删除"
        assert post.deleted_at is not None, "deleted_at 应被设置"
        assert post.deleted_by is None, "用户自行删除时 deleted_by 为 None"


def test_post_soft_delete_not_visible():
    """软删除的帖子不再对普通用户可见。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        db.delete_post(post_id)

        post = db.get_post_by_id(post_id)
        assert post is None, "软删除的帖子不应被查询到"


# =====================================================
# 测试用例：帖子恢复
# =====================================================

def test_post_restore():
    """管理员可以恢复软删除的帖子。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        db.delete_post(post_id, deleted_by=users["admin"])
        assert db.get_post_by_id(post_id) is None, "删除后帖子不可见"

        ok = db.restore_post(post_id, users["admin"])
        assert ok is True, "恢复应成功"

        post = db.get_post_by_id(post_id)
        assert post is not None, "恢复后帖子应可见"
        assert post["title"] == "测试帖子", "帖子内容应保持不变"


def test_post_restore_not_deleted():
    """恢复未删除的帖子返回 False。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        ok = db.restore_post(post_id, users["admin"])
        assert ok is False, "未删除的帖子恢复应返回 False"


# =====================================================
# 测试用例：评论软删除（整棵子树）
# =====================================================

def test_comment_soft_delete_subtree():
    """删除评论时整棵回复子树被软删除。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        c1 = create_test_comment(post_id, users["u2"], "评论1")
        c2 = create_test_comment(post_id, users["u3"], "回复1", parent_id=c1)
        c3 = create_test_comment(post_id, users["u1"], "回复2", parent_id=c2)

        post_id_returned = db.delete_comment(c1, deleted_by=users["admin"])
        assert post_id_returned == post_id, "应返回 post_id"

        from campusshare.extensions import db as flask_db
        from campusshare.models.comment import Comment

        for cid in [c1, c2, c3]:
            comment = flask_db.session.get(Comment, cid)
            assert comment is not None, f"评论 {cid} 不应被物理删除"
            assert comment.deleted_at is not None, f"评论 {cid} 的 deleted_at 应被设置"


def test_comment_soft_delete_not_visible():
    """软删除的评论不再出现在评论列表中。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        c1 = create_test_comment(post_id, users["u2"], "评论1")
        c2 = create_test_comment(post_id, users["u3"], "回复1", parent_id=c1)

        db.delete_comment(c1)

        comments = db.get_comments_by_post(post_id)
        assert len(comments) == 0, "软删除后评论列表应为空"


def test_comment_restore():
    """管理员可以恢复软删除的评论子树。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        c1 = create_test_comment(post_id, users["u2"], "评论1")
        c2 = create_test_comment(post_id, users["u3"], "回复1", parent_id=c1)

        db.delete_comment(c1, deleted_by=users["admin"])
        assert len(db.get_comments_by_post(post_id)) == 0

        post_id_returned = db.restore_comment(c1, users["admin"])
        assert post_id_returned == post_id, "应返回 post_id"

        comments = db.get_comments_by_post(post_id)
        assert len(comments) == 2, "恢复后评论和回复都应可见"


# =====================================================
# 测试用例：用户封禁/解封
# =====================================================

def test_ban_user():
    """封禁用户后状态变为 banned。"""
    with app.app_context():
        reset_database()
        users = setup_users()

        ok = db.ban_user(users["u1"], users["admin"], reason="违规发帖")
        assert ok is True, "封禁应成功"

        assert db.is_user_banned(users["u1"]) is True, "用户应处于封禁状态"


def test_ban_user_writes_audit_log():
    """封禁用户写入审计日志。"""
    with app.app_context():
        reset_database()
        users = setup_users()

        db.ban_user(users["u1"], users["admin"], reason="违规发帖")

        from campusshare.services.audit_service import get_audit_logs, AuditAction, AuditTargetType
        logs = get_audit_logs(action=AuditAction.ban_user, target_type=AuditTargetType.user)
        assert len(logs) >= 1, "应有封禁审计日志"
        assert logs[0]["target_id"] == users["u1"], "审计日志目标 ID 应为被封禁用户"


def test_ban_admin_rejected():
    """不能封禁管理员。"""
    with app.app_context():
        reset_database()
        users = setup_users()

        try:
            db.ban_user(users["admin"], users["admin"])
            assert False, "封禁管理员应抛出 ValueError"
        except ValueError:
            pass


def test_unban_user():
    """解封用户后状态恢复为 active。"""
    with app.app_context():
        reset_database()
        users = setup_users()

        db.ban_user(users["u1"], users["admin"], reason="测试封禁")
        assert db.is_user_banned(users["u1"]) is True

        ok = db.unban_user(users["u1"], users["admin"])
        assert ok is True, "解封应成功"
        assert db.is_user_banned(users["u1"]) is False, "用户应不再被封禁"


def test_unban_writes_audit_log():
    """解封用户写入审计日志。"""
    with app.app_context():
        reset_database()
        users = setup_users()

        db.ban_user(users["u1"], users["admin"])
        db.unban_user(users["u1"], users["admin"])

        from campusshare.services.audit_service import get_audit_logs, AuditAction, AuditTargetType
        logs = get_audit_logs(action=AuditAction.unban_user, target_type=AuditTargetType.user)
        assert len(logs) >= 1, "应有解封审计日志"


def test_banned_user_cannot_login():
    """被封禁用户不能登录。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        db.ban_user(users["u1"], users["admin"], reason="测试")

    with app.test_client() as client:
        resp = client.get("/login")
        import re
        csrf_match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', resp.data)
        csrf_token = csrf_match.group(1).decode() if csrf_match else ""

        resp = client.post("/login", data={
            "student_no": USER_SNO_1,
            "password": PASSWORD,
            "csrf_token": csrf_token,
        })
        # 封禁用户不应登录成功（不会设置 session）
        assert b"\xe5\xb0\x81\xe7\xa6\x81" in resp.data or "封禁" in resp.data.decode("utf-8", errors="replace"), \
            "应显示封禁提示"


def test_banned_user_session_invalidated():
    """已登录的封禁用户下一次请求失效。"""
    with app.app_context():
        reset_database()
        users = setup_users()

    with app.test_client() as client:
        # 先登录
        resp = client.get("/login")
        import re
        csrf_match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', resp.data)
        csrf_token = csrf_match.group(1).decode() if csrf_match else ""
        client.post("/login", data={
            "student_no": USER_SNO_1,
            "password": PASSWORD,
            "csrf_token": csrf_token,
        })

        # 封禁用户
        with app.app_context():
            db.ban_user(users["u1"], users["admin"])

        # 下一次请求应被重定向到登录页
        resp = client.get("/")
        assert resp.status_code == 302, f"封禁用户应被重定向，实际 {resp.status_code}"
        assert "/login" in resp.headers.get("Location", ""), "应重定向到登录页"


# =====================================================
# 测试用例：审计日志
# =====================================================

def test_audit_log_post_deletion():
    """管理员删除帖子写入审计日志。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        db.delete_post(post_id, deleted_by=users["admin"])

        from campusshare.services.audit_service import get_audit_logs, AuditAction, AuditTargetType
        logs = get_audit_logs(action=AuditAction.delete_post, target_type=AuditTargetType.post)
        assert len(logs) >= 1, "应有删除帖子审计日志"
        assert logs[0]["target_id"] == post_id


def test_audit_log_comment_deletion():
    """管理员删除评论写入审计日志。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])
        c1 = create_test_comment(post_id, users["u2"])

        db.delete_comment(c1, deleted_by=users["admin"])

        from campusshare.services.audit_service import get_audit_logs, AuditAction, AuditTargetType
        logs = get_audit_logs(action=AuditAction.delete_comment, target_type=AuditTargetType.comment)
        assert len(logs) >= 1, "应有删除评论审计日志"


def test_audit_log_post_restore():
    """恢复帖子写入审计日志。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        db.delete_post(post_id, deleted_by=users["admin"])
        db.restore_post(post_id, users["admin"])

        from campusshare.services.audit_service import get_audit_logs, AuditAction, AuditTargetType
        logs = get_audit_logs(action=AuditAction.restore_post, target_type=AuditTargetType.post)
        assert len(logs) >= 1, "应有恢复帖子审计日志"


# =====================================================
# 测试用例：举报结案事务
# =====================================================

def test_report_resolve_saves_snapshot():
    """举报结案时保存内容快照。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"], "违规标题")

        report_id = db.create_report("post", post_id, users["u2"], "违规内容")
        db.mark_report_in_review(report_id, users["admin"])

        resolved, report_after = db.resolve_report(
            report_id, users["admin"], "deleted", "内容违规"
        )
        assert resolved is True, "举报应处理成功"

        from campusshare.extensions import db as flask_db
        from campusshare.models.report import Report
        report = flask_db.session.get(Report, report_id)
        assert report.content_snapshot != "", "应保存内容快照"
        assert "违规标题" in report.content_snapshot, "快照应包含帖子标题"


def test_report_resolve_soft_deletes_content():
    """举报结案删除内容时使用软删除。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        report_id = db.create_report("post", post_id, users["u2"], "违规")
        db.mark_report_in_review(report_id, users["admin"])

        db.resolve_report(report_id, users["admin"], "deleted")

        from campusshare.extensions import db as flask_db
        from campusshare.models.post import Post
        post = flask_db.session.get(Post, post_id)
        assert post is not None, "帖子不应被物理删除"
        assert post.deleted_at is not None, "帖子应被软删除"
        assert post.deleted_by == users["admin"], "deleted_by 应为管理员"


def test_report_resolve_writes_audit_log():
    """举报结案写入审计日志。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        report_id = db.create_report("post", post_id, users["u2"], "违规")
        db.mark_report_in_review(report_id, users["admin"])

        db.resolve_report(report_id, users["admin"], "deleted")

        from campusshare.services.audit_service import get_audit_logs, AuditAction, AuditTargetType
        logs = get_audit_logs(action=AuditAction.resolve_report, target_type=AuditTargetType.report)
        assert len(logs) >= 1, "应有举报结案审计日志"


def test_report_dismiss_writes_audit_log():
    """举报驳回写入审计日志。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        report_id = db.create_report("post", post_id, users["u2"], "误报")
        db.mark_report_in_review(report_id, users["admin"])

        db.resolve_report(report_id, users["admin"], "rejected")

        from campusshare.services.audit_service import get_audit_logs, AuditAction, AuditTargetType
        logs = get_audit_logs(action=AuditAction.dismiss_report, target_type=AuditTargetType.report)
        assert len(logs) >= 1, "应有举报驳回审计日志"


def test_report_resolve_comment_soft_deletes_subtree():
    """举报评论结案时软删除整棵子树。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        c1 = create_test_comment(post_id, users["u2"], "违规评论")
        c2 = create_test_comment(post_id, users["u3"], "回复", parent_id=c1)

        report_id = db.create_report("comment", c1, users["u1"], "违规评论")
        db.mark_report_in_review(report_id, users["admin"])

        db.resolve_report(report_id, users["admin"], "deleted")

        from campusshare.extensions import db as flask_db
        from campusshare.models.comment import Comment
        for cid in [c1, c2]:
            comment = flask_db.session.get(Comment, cid)
            assert comment is not None, f"评论 {cid} 不应被物理删除"
            assert comment.deleted_at is not None, f"评论 {cid} 应被软删除"


# =====================================================
# 测试用例：purge-deleted
# =====================================================

def test_purge_dry_run():
    """purge --dry-run 输出目标 ID 和数量。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"], "将被 purge 的帖子")

        db.delete_post(post_id, deleted_by=users["admin"])

        # 手动将 deleted_at 设为 31 天前
        from campusshare.extensions import db as flask_db
        from campusshare.models.post import Post
        post = flask_db.session.get(Post, post_id)
        post.deleted_at = datetime.utcnow() - timedelta(days=31)
        flask_db.session.commit()

        from campusshare.services.moderation_service import purge_deleted
        result = purge_deleted(dry_run=True)
        assert result["dry_run"] is True
        assert result["posts_purged"] >= 1, "应列出至少 1 个待清理帖子"
        candidates = result.get("candidates", {})
        assert len(candidates["posts"]) >= 1, "应包含帖子详情"


def test_purge_only_old_records():
    """purge 只清理超过 30 天的记录。"""
    with app.app_context():
        reset_database()
        users = setup_users()

        # 创建并软删除一个帖子（刚刚删除，不到 30 天）
        post_id_new = create_test_post(users["u1"], "新删除的帖子")
        db.delete_post(post_id_new, deleted_by=users["admin"])

        # 创建并软删除一个帖子，手动设为 31 天前
        post_id_old = create_test_post(users["u2"], "旧删除的帖子")
        db.delete_post(post_id_old, deleted_by=users["admin"])

        from campusshare.extensions import db as flask_db
        from campusshare.models.post import Post
        old_post = flask_db.session.get(Post, post_id_old)
        old_post.deleted_at = datetime.utcnow() - timedelta(days=31)
        flask_db.session.commit()

        from campusshare.services.moderation_service import purge_deleted
        result = purge_deleted(dry_run=False)
        assert result["posts_purged"] == 1, "只应清理 1 个超过 30 天的帖子"

        # 新删除的帖子仍存在
        new_post = flask_db.session.get(Post, post_id_new)
        assert new_post is not None, "新删除的帖子不应被 purge"
        assert new_post.deleted_at is not None, "新删除的帖子仍处于软删除状态"

        # 旧帖子已被物理删除
        old_post = flask_db.session.get(Post, post_id_old)
        assert old_post is None, "旧帖子应被物理删除"


# =====================================================
# 测试用例：管理员恢复端点
# =====================================================

def test_admin_restore_post_endpoint():
    """管理员可通过 POST 恢复帖子。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])
        db.delete_post(post_id, deleted_by=users["admin"])

    with app.test_client() as client:
        # 登录管理员
        resp = client.get("/login")
        import re
        csrf_match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', resp.data)
        csrf_token = csrf_match.group(1).decode() if csrf_match else ""
        client.post("/login", data={
            "student_no": ADMIN_SNO,
            "password": PASSWORD,
            "csrf_token": csrf_token,
        })

        # 登录后 CSRF 令牌已轮换，需从页面重新获取
        resp = client.get("/")
        csrf_match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', resp.data)
        csrf_token = csrf_match.group(1).decode() if csrf_match else ""

        # 恢复帖子（需要 CSRF token）
        resp = client.post(f"/admin/post/{post_id}/restore", data={
            "csrf_token": csrf_token,
        })
        assert resp.status_code == 302, "应重定向"

    with app.app_context():
        post = db.get_post_by_id(post_id)
        assert post is not None, "帖子应已恢复"


def test_admin_ban_user_endpoint():
    """管理员可通过 POST 封禁用户。"""
    with app.app_context():
        reset_database()
        users = setup_users()

    with app.test_client() as client:
        resp = client.get("/login")
        import re
        csrf_match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', resp.data)
        csrf_token = csrf_match.group(1).decode() if csrf_match else ""
        client.post("/login", data={
            "student_no": ADMIN_SNO,
            "password": PASSWORD,
            "csrf_token": csrf_token,
        })

        # 登录后 CSRF 令牌已轮换，需从页面重新获取
        resp = client.get("/")
        csrf_match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', resp.data)
        csrf_token = csrf_match.group(1).decode() if csrf_match else ""

        resp = client.post(f"/admin/user/{users['u1']}/ban", data={
            "reason": "测试封禁",
            "csrf_token": csrf_token,
        })
        assert resp.status_code == 302, "应重定向"

    with app.app_context():
        assert db.is_user_banned(users["u1"]) is True, "用户应已被封禁"


# =====================================================
# 入口
# =====================================================

TEST_FUNCTIONS = [
    ("帖子软删除设置 deleted_at/deleted_by", test_post_soft_delete_sets_deleted_at_and_by),
    ("用户自行删除帖子", test_post_soft_delete_without_deleted_by),
    ("软删除帖子不可见", test_post_soft_delete_not_visible),
    ("管理员恢复帖子", test_post_restore),
    ("恢复未删除帖子返回 False", test_post_restore_not_deleted),
    ("评论软删除整棵子树", test_comment_soft_delete_subtree),
    ("软删除评论不可见", test_comment_soft_delete_not_visible),
    ("管理员恢复评论子树", test_comment_restore),
    ("封禁用户", test_ban_user),
    ("封禁用户写审计日志", test_ban_user_writes_audit_log),
    ("不能封禁管理员", test_ban_admin_rejected),
    ("解封用户", test_unban_user),
    ("解封写审计日志", test_unban_writes_audit_log),
    ("封禁用户不能登录", test_banned_user_cannot_login),
    ("封禁用户 session 失效", test_banned_user_session_invalidated),
    ("删除帖子写审计日志", test_audit_log_post_deletion),
    ("删除评论写审计日志", test_audit_log_comment_deletion),
    ("恢复帖子写审计日志", test_audit_log_post_restore),
    ("举报结案保存内容快照", test_report_resolve_saves_snapshot),
    ("举报结案软删除内容", test_report_resolve_soft_deletes_content),
    ("举报结案写审计日志", test_report_resolve_writes_audit_log),
    ("举报驳回写审计日志", test_report_dismiss_writes_audit_log),
    ("举报评论结案软删除子树", test_report_resolve_comment_soft_deletes_subtree),
    ("purge dry-run 输出预览", test_purge_dry_run),
    ("purge 只清理超过 30 天的记录", test_purge_only_old_records),
    ("管理员恢复帖子端点", test_admin_restore_post_endpoint),
    ("管理员封禁用户端点", test_admin_ban_user_endpoint),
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
