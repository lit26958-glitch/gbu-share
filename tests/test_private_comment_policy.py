"""私密评论可见性策略测试。

验证统一策略模块 campusshare.policies.comment_visibility 的所有路径：
- 公开评论所有人可见
- 私密评论仅作者 / 被@用户 / admin 可见
- tree_hole_admin 不可见私密评论
- 未登录用户不可见私密评论
- 评论计数只包含公开评论
- 点赞/举报无权评论返回失败
- 子评论不继承父评论私密性

运行：
    python tests/test_private_comment_policy.py
    pytest tests/test_private_comment_policy.py -v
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

os.environ["SECRET_KEY"] = "test-secret-key-for-private-comment-policy"
os.environ["DEBUG"] = "0"
os.environ["AI_ENABLED"] = "0"

# 临时数据库
_tmp_db_fd, _tmp_db_path = tempfile.mkstemp(prefix="campus_pcp_", suffix=".db")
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
TH_ADMIN_SNO = "25100086"


def setup_users():
    """创建测试用户：admin + 3 个普通用户 + tree_hole_admin。"""
    admin_id = db.create_user(ADMIN_SNO, "管理员", PASSWORD)
    db.set_user_role(admin_id, "admin")

    u1 = db.create_user(USER_SNO_1, "用户A", PASSWORD)
    u2 = db.create_user(USER_SNO_2, "用户B", PASSWORD)
    u3 = db.create_user(USER_SNO_3, "用户C", PASSWORD)
    th = db.create_user(TH_ADMIN_SNO, "树洞管理员", PASSWORD)

    return {"admin": admin_id, "u1": u1, "u2": u2, "u3": u3, "th": th}


def create_test_post(user_id):
    """创建一个测试帖子。"""
    post_id = db.create_post(
        user_id=user_id,
        title="测试帖子",
        content="测试内容",
        tags="校园生活",
    )
    return post_id


# =====================================================
# 测试用例
# =====================================================

def test_public_comment_visible_to_all():
    """公开评论所有人可见，包括未登录用户。"""
    with app.app_context():
        from campusshare.policies.comment_visibility import can_view_comment

        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        # u2 发一条公开评论
        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="公开评论",
        )
        comment = db.get_comment_by_id(comment_id)

        assert can_view_comment(comment, users["u1"]) is True, "楼主可见"
        assert can_view_comment(comment, users["u2"]) is True, "作者可见"
        assert can_view_comment(comment, users["u3"]) is True, "无关用户可见"
        assert can_view_comment(comment, None) is True, "匿名用户可见"
        assert can_view_comment(comment, users["th"]) is True, "树洞管理员可见"
        assert can_view_comment(comment, users["admin"]) is True, "admin 可见"


def test_private_comment_visible_to_author_only():
    """私密评论仅作者可见，无关用户和未登录不可见。"""
    with app.app_context():
        from campusshare.policies.comment_visibility import can_view_comment

        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        # u2 发一条私密评论，@ u1
        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="私密评论",
            private_to_mentions=True,
            mention_user_ids=[users["u1"]],
        )
        comment = db.get_comment_by_id(comment_id)

        assert can_view_comment(comment, users["u2"]) is True, "作者可见"
        assert can_view_comment(comment, users["u1"]) is True, "被@用户可见"
        assert can_view_comment(comment, users["admin"]) is True, "admin 可见"
        assert can_view_comment(comment, users["u3"]) is False, "无关用户不可见"
        assert can_view_comment(comment, None) is False, "匿名用户不可见"
        assert can_view_comment(comment, users["th"]) is False, "树洞管理员不可见"


def test_private_comment_post_owner_not_mentioned():
    """楼主未被@时不可见私密评论。"""
    with app.app_context():
        from campusshare.policies.comment_visibility import can_view_comment

        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        # u2 发一条私密评论，@ u3（不@楼主 u1）
        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="私密评论不给楼主看",
            private_to_mentions=True,
            mention_user_ids=[users["u3"]],
        )
        comment = db.get_comment_by_id(comment_id)

        assert can_view_comment(comment, users["u1"]) is False, "未被@的楼主不可见"
        assert can_view_comment(comment, users["u3"]) is True, "被@用户可见"
        assert can_view_comment(comment, users["u2"]) is True, "作者可见"


def test_can_view_comment_by_id():
    """按 ID 判断可见性，不存在的评论返回 False。"""
    with app.app_context():
        from campusshare.policies.comment_visibility import can_view_comment_by_id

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

        assert can_view_comment_by_id(comment_id, users["u2"]) is True, "作者可见"
        assert can_view_comment_by_id(comment_id, users["u1"]) is True, "被@可见"
        assert can_view_comment_by_id(comment_id, users["u3"]) is False, "无关用户不可见"
        assert can_view_comment_by_id(comment_id, None) is False, "匿名不可见"
        assert can_view_comment_by_id(999999, users["u1"]) is False, "不存在的评论返回 False"


def test_public_comment_count_excludes_private():
    """评论计数只包含公开评论。"""
    with app.app_context():
        from campusshare.policies.comment_visibility import get_public_comment_count

        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        # 2 条公开 + 1 条私密
        db.create_comment(post_id=post_id, user_id=users["u1"], content="公开1")
        db.create_comment(post_id=post_id, user_id=users["u2"], content="公开2")
        db.create_comment(
            post_id=post_id, user_id=users["u2"], content="私密",
            private_to_mentions=True, mention_user_ids=[users["u1"]],
        )

        count = get_public_comment_count(post_id)
        assert count == 2, f"公开评论数应为 2，实际 {count}"


def test_post_comment_count_excludes_private():
    """帖子详情中的 comment_count 字段不包含私密评论。"""
    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        db.create_comment(post_id=post_id, user_id=users["u1"], content="公开1")
        db.create_comment(
            post_id=post_id, user_id=users["u2"], content="私密",
            private_to_mentions=True, mention_user_ids=[users["u1"]],
        )

        post = db.get_post_by_id(post_id)
        assert post["comment_count"] == 1, \
            f"帖子 comment_count 应为 1（仅公开），实际 {post['comment_count']}"


def test_can_interact_with_comment():
    """点赞/举报前可见性校验：看不到的评论不允许交互。"""
    with app.app_context():
        from campusshare.policies.comment_visibility import can_interact_with_comment

        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        # u2 发私密评论，@ u1
        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="私密",
            private_to_mentions=True,
            mention_user_ids=[users["u1"]],
        )

        assert can_interact_with_comment(comment_id, users["u2"]) is True, "作者可交互"
        assert can_interact_with_comment(comment_id, users["u1"]) is True, "被@用户可交互"
        assert can_interact_with_comment(comment_id, users["admin"]) is True, "admin 可交互"
        assert can_interact_with_comment(comment_id, users["u3"]) is False, "无关用户不可交互"
        assert can_interact_with_comment(comment_id, None) is False, "匿名不可交互"
        assert can_interact_with_comment(comment_id, users["th"]) is False, "树洞管理员不可交互"


def test_filter_visible_comments():
    """批量过滤评论列表。"""
    with app.app_context():
        from campusshare.policies.comment_visibility import filter_visible_comments

        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        c1 = db.create_comment(post_id=post_id, user_id=users["u1"], content="公开1")
        c2 = db.create_comment(
            post_id=post_id, user_id=users["u2"], content="私密@u1",
            private_to_mentions=True, mention_user_ids=[users["u1"]],
        )
        c3 = db.create_comment(
            post_id=post_id, user_id=users["u2"], content="私密@u3",
            private_to_mentions=True, mention_user_ids=[users["u3"]],
        )
        c4 = db.create_comment(post_id=post_id, user_id=users["u3"], content="公开2")

        all_comments = db.get_comments_by_post(post_id)
        assert len(all_comments) == 4

        # u1 视角：公开2条 + 私密@u1 1条 = 3条
        visible = filter_visible_comments(all_comments, users["u1"])
        assert len(visible) == 3, f"u1 应看到 3 条，实际 {len(visible)}"

        # u3 视角：公开2条 + 私密@u3 1条 = 3条
        visible = filter_visible_comments(all_comments, users["u3"])
        assert len(visible) == 3, f"u3 应看到 3 条，实际 {len(visible)}"

        # u2 视角（作者）：公开2条 + 自己的2条私密 = 4条
        visible = filter_visible_comments(all_comments, users["u2"])
        assert len(visible) == 4, f"u2（作者）应看到 4 条，实际 {len(visible)}"

        # admin 视角：全部 4 条
        visible = filter_visible_comments(all_comments, users["admin"])
        assert len(visible) == 4, f"admin 应看到 4 条，实际 {len(visible)}"

        # 未登录视角：仅公开 2 条
        visible = filter_visible_comments(all_comments, None)
        assert len(visible) == 2, f"匿名应看到 2 条，实际 {len(visible)}"

        # 树洞管理员视角：仅公开 2 条
        visible = filter_visible_comments(all_comments, users["th"])
        assert len(visible) == 2, f"树洞管理员应看到 2 条，实际 {len(visible)}"


def test_child_comment_does_not_inherit_private():
    """子评论默认公开，不继承父评论的私密性。"""
    with app.app_context():
        from campusshare.policies.comment_visibility import can_view_comment

        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        # u2 发私密评论 @ u1
        parent_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="私密父评论",
            private_to_mentions=True,
            mention_user_ids=[users["u1"]],
        )

        # u3 回复这条私密评论（公开回复）
        child_id = db.create_comment(
            post_id=post_id,
            user_id=users["u3"],
            content="公开子回复",
            reply_to=parent_id,
        )
        child = db.get_comment_by_id(child_id)

        # u3 是子评论作者，能看到
        assert can_view_comment(child, users["u3"]) is True, "子评论作者可见"
        # u1 没被@在子评论，但子评论是公开的，应该可见
        assert can_view_comment(child, users["u1"]) is True, "公开子评论对所有人可见"
        # 未登录用户也能看到公开子评论
        assert can_view_comment(child, None) is True, "公开子评论对匿名可见"


# =====================================================
# 入口
# =====================================================

TEST_FUNCTIONS = [
    ("公开评论所有人可见", test_public_comment_visible_to_all),
    ("私密评论仅作者/被@/admin 可见", test_private_comment_visible_to_author_only),
    ("未被@的楼主不可见私密评论", test_private_comment_post_owner_not_mentioned),
    ("按 ID 判断可见性", test_can_view_comment_by_id),
    ("评论计数排除私密评论", test_public_comment_count_excludes_private),
    ("帖子 comment_count 排除私密", test_post_comment_count_excludes_private),
    ("交互权限校验", test_can_interact_with_comment),
    ("批量过滤评论列表", test_filter_visible_comments),
    ("子评论不继承私密性", test_child_comment_does_not_inherit_private),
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
