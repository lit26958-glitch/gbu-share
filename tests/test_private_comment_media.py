"""评论图片受保护访问测试。

验证评论图片经过 media 蓝图路由时：
- 公开评论的图片所有人可访问
- 私密评论的图片仅作者/被@用户/admin 可访问
- 无权用户访问私密评论图片返回 404
- 不存在的图片返回 404

运行：
    python tests/test_private_comment_media.py
    pytest tests/test_private_comment_media.py -v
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

os.environ["SECRET_KEY"] = "test-secret-key-for-private-comment-media"
os.environ["DEBUG"] = "0"
os.environ["AI_ENABLED"] = "0"

# 临时数据库
_tmp_db_fd, _tmp_db_path = tempfile.mkstemp(prefix="campus_pcm_", suffix=".db")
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


ADMIN_SNO = "25100081"
USER_SNO_1 = "25100010"
USER_SNO_2 = "25100020"
USER_SNO_3 = "25100030"


def setup_users():
    admin_id = db.create_user(ADMIN_SNO, "管理员", PASSWORD)
    db.set_user_role(admin_id, "admin")
    u1 = db.create_user(USER_SNO_1, "用户A", PASSWORD)
    u2 = db.create_user(USER_SNO_2, "用户B", PASSWORD)
    u3 = db.create_user(USER_SNO_3, "用户C", PASSWORD)
    return {"admin": admin_id, "u1": u1, "u2": u2, "u3": u3}


def create_test_post(user_id):
    return db.create_post(
        user_id=user_id, title="测试帖子", content="测试内容", tags="校园生活",
    )


def create_fake_comment_image(filename="test_comment_img.png"):
    """在评论图片目录创建一个虚拟图片文件。"""
    from app_utils.constants import COMMENT_IMAGE_UPLOAD_DIR, COMMENT_IMAGE_STATIC_PREFIX
    COMMENT_IMAGE_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    file_path = COMMENT_IMAGE_UPLOAD_DIR / filename
    file_path.write_bytes(b"fake image data for testing")
    return f"{COMMENT_IMAGE_STATIC_PREFIX}/{filename}"


def login_client(client, student_no, password=PASSWORD):
    """登录并返回已认证的 client。"""
    resp = client.get("/login")
    import re
    csrf_match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', resp.data)
    csrf_token = csrf_match.group(1).decode() if csrf_match else ""

    resp = client.post("/login", data={
        "student_no": student_no,
        "password": password,
        "csrf_token": csrf_token,
    })
    return resp


# =====================================================
# 测试用例
# =====================================================

def test_public_comment_image_accessible():
    """公开评论的图片所有人可访问，包括未登录用户。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        image_path = create_fake_comment_image("public_comment.png")

        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="公开评论带图",
            images=[image_path],
        )

    # 未登录用户也能访问
    with app.test_client() as client:
        resp = client.get("/media/comment-image/public_comment.png")
        assert resp.status_code == 200, \
            f"公开评论图片未登录应可访问，实际 {resp.status_code}"


def test_private_comment_image_blocked_for_unauthorized():
    """私密评论的图片无权用户返回 404。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        image_path = create_fake_comment_image("private_comment.png")

        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="私密评论带图",
            images=[image_path],
            private_to_mentions=True,
            mention_user_ids=[users["u1"]],
        )

    # 未登录用户 → 404
    with app.test_client() as client:
        resp = client.get("/media/comment-image/private_comment.png")
        assert resp.status_code == 404, \
            f"未登录访问私密评论图片应 404，实际 {resp.status_code}"

    # 无关用户 → 404
    with app.test_client() as client:
        login_client(client, USER_SNO_3, PASSWORD)
        resp = client.get("/media/comment-image/private_comment.png")
        assert resp.status_code == 404, \
            f"无关用户访问私密评论图片应 404，实际 {resp.status_code}"


def test_private_comment_image_accessible_for_authorized():
    """私密评论的图片作者/被@用户/admin 可访问。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        image_path = create_fake_comment_image("authorized_comment.png")

        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="私密评论带图",
            images=[image_path],
            private_to_mentions=True,
            mention_user_ids=[users["u1"]],
        )

    # 作者 u2 → 200
    with app.test_client() as client:
        login_client(client, USER_SNO_2, PASSWORD)
        resp = client.get("/media/comment-image/authorized_comment.png")
        assert resp.status_code == 200, \
            f"作者访问私密评论图片应 200，实际 {resp.status_code}"

    # 被@用户 u1 → 200
    with app.test_client() as client:
        login_client(client, USER_SNO_1, PASSWORD)
        resp = client.get("/media/comment-image/authorized_comment.png")
        assert resp.status_code == 200, \
            f"被@用户访问私密评论图片应 200，实际 {resp.status_code}"

    # admin → 200
    with app.test_client() as client:
        login_client(client, ADMIN_SNO, PASSWORD)
        resp = client.get("/media/comment-image/authorized_comment.png")
        assert resp.status_code == 200, \
            f"admin 访问私密评论图片应 200，实际 {resp.status_code}"


def test_nonexistent_image_returns_404():
    """不存在的图片返回 404。"""
    with app.test_client() as client:
        resp = client.get("/media/comment-image/nonexistent_image.png")
        assert resp.status_code == 404, \
            f"不存在的图片应 404，实际 {resp.status_code}"


def test_path_traversal_blocked():
    """路径穿越攻击被阻止。"""
    with app.test_client() as client:
        resp = client.get("/media/comment-image/../../../etc/passwd")
        assert resp.status_code == 404, \
            f"路径穿越应被阻止，实际 {resp.status_code}"


def test_like_private_comment_blocked():
    """无权用户点赞私密评论被拒绝。"""
    with app.app_context():
        from campusshare.policies.comment_visibility import can_interact_with_comment

        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="私密评论",
            private_to_mentions=True,
            mention_user_ids=[users["u1"]],
        )

    # u3 (无关用户) 尝试点赞 → 被拒绝
    with app.app_context():
        result = can_interact_with_comment(comment_id, users["u3"])
        assert result is False, "无关用户不应能点赞私密评论"

    # u1 (被@用户) 可以点赞
    with app.app_context():
        result = can_interact_with_comment(comment_id, users["u1"])
        assert result is True, "被@用户应能点赞私密评论"


def test_report_private_comment_blocked():
    """无权用户举报私密评论被拒绝（service 层 defense-in-depth）。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="私密评论",
            private_to_mentions=True,
            mention_user_ids=[users["u1"]],
        )

    # u3 尝试举报 → 失败
    with app.app_context():
        try:
            db.create_report(
                target_type="comment",
                target_id=comment_id,
                reporter_id=users["u3"],
                reason="测试举报",
            )
            assert False, "无关用户不应能举报私密评论"
        except ValueError as e:
            assert "不存在" in str(e), f"应提示不存在，实际：{e}"


# =====================================================
# 入口
# =====================================================

TEST_FUNCTIONS = [
    ("公开评论图片所有人可访问", test_public_comment_image_accessible),
    ("私密评论图片无权用户 404", test_private_comment_image_blocked_for_unauthorized),
    ("私密评论图片有权用户可访问", test_private_comment_image_accessible_for_authorized),
    ("不存在的图片 404", test_nonexistent_image_returns_404),
    ("路径穿越被阻止", test_path_traversal_blocked),
    ("无权用户点赞私密评论被拒绝", test_like_private_comment_blocked),
    ("无权用户举报私密评论被拒绝", test_report_private_comment_blocked),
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

    # 清理测试图片
    from app_utils.constants import COMMENT_IMAGE_UPLOAD_DIR
    for f in COMMENT_IMAGE_UPLOAD_DIR.glob("test_comment_img.png"):
        try:
            f.unlink()
        except OSError:
            pass
    for name in ("public_comment.png", "private_comment.png", "authorized_comment.png"):
        try:
            (COMMENT_IMAGE_UPLOAD_DIR / name).unlink()
        except OSError:
            pass

    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
