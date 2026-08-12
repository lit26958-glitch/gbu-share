"""上传持久化与路径配置测试。

验证 Task 4 的关键要求：
1. 评论图片存储在私密目录（private/comments），不在 static 下
2. 评论图片通过 media 路由访问，不通过 static
3. 公开图片（帖子、头像等）仍通过 static 直接服务
4. 数据库存储相对路径，不存储容器绝对路径
5. 软删除后文件仍保留（30 天保留期）
6. 应用启动时创建公开和私密上传目录
7. basename 模板过滤器正确提取文件名

运行：
    python tests/test_upload_persistence.py
    pytest tests/test_upload_persistence.py -v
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

os.environ["SECRET_KEY"] = "test-secret-key-for-upload-persistence"
os.environ["DEBUG"] = "0"
os.environ["AI_ENABLED"] = "0"

# 临时数据库
_tmp_db_fd, _tmp_db_path = tempfile.mkstemp(prefix="campus_up_", suffix=".db")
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


def setup_users():
    admin_id = db.create_user(ADMIN_SNO, "管理员", PASSWORD)
    db.set_user_role(admin_id, "admin")
    u1 = db.create_user(USER_SNO_1, "用户A", PASSWORD)
    u2 = db.create_user(USER_SNO_2, "用户B", PASSWORD)
    return {"admin": admin_id, "u1": u1, "u2": u2}


def create_test_post(user_id):
    return db.create_post(
        user_id=user_id, title="测试帖子", content="测试内容", tags="校园生活",
    )


def login_client(client, student_no, password=PASSWORD):
    resp = client.get("/login")
    import re
    csrf_match = re.search(rb'name="csrf_token"\s+value="([^"]+)"', resp.data)
    csrf_token = csrf_match.group(1).decode() if csrf_match else ""
    client.post("/login", data={
        "student_no": student_no,
        "password": password,
        "csrf_token": csrf_token,
    })


# =====================================================
# 测试用例
# =====================================================

def test_comment_image_dir_is_private():
    """评论图片目录不在 static 下，位于 PRIVATE_UPLOAD_ROOT/comments。"""
    from app_utils.constants import (
        COMMENT_IMAGE_UPLOAD_DIR,
        PRIVATE_UPLOAD_ROOT,
        PUBLIC_UPLOAD_ROOT,
        BASE_DIR,
    )

    # COMMENT_IMAGE_UPLOAD_DIR 应该在 PRIVATE_UPLOAD_ROOT 下
    assert PRIVATE_UPLOAD_ROOT in COMMENT_IMAGE_UPLOAD_DIR.parents, \
        f"评论图片目录应在 PRIVATE_UPLOAD_ROOT 下，实际：{COMMENT_IMAGE_UPLOAD_DIR}"

    # COMMENT_IMAGE_UPLOAD_DIR 不应该在 static 下
    static_uploads = BASE_DIR / "static" / "uploads"
    assert not COMMENT_IMAGE_UPLOAD_DIR.is_relative_to(static_uploads), \
        f"评论图片目录不应在 static/uploads 下，实际：{COMMENT_IMAGE_UPLOAD_DIR}"


def test_attachment_dir_is_private():
    """附件目录不在 static 下，位于 PRIVATE_UPLOAD_ROOT/attachments。"""
    from app_utils.constants import (
        POST_ATTACHMENT_UPLOAD_DIR,
        PRIVATE_UPLOAD_ROOT,
        BASE_DIR,
    )

    assert PRIVATE_UPLOAD_ROOT in POST_ATTACHMENT_UPLOAD_DIR.parents, \
        f"附件目录应在 PRIVATE_UPLOAD_ROOT 下，实际：{POST_ATTACHMENT_UPLOAD_DIR}"

    static_uploads = BASE_DIR / "static" / "uploads"
    assert not POST_ATTACHMENT_UPLOAD_DIR.is_relative_to(static_uploads), \
        f"附件目录不应在 static/uploads 下，实际：{POST_ATTACHMENT_UPLOAD_DIR}"


def test_public_image_dirs_are_in_static():
    """公开图片目录仍在 static/uploads 下，由 Flask static 直接服务。"""
    from app_utils.constants import (
        POST_IMAGE_UPLOAD_DIR,
        ANNOUNCEMENT_IMAGE_UPLOAD_DIR,
        USER_AVATAR_UPLOAD_DIR,
        USER_BACKGROUND_UPLOAD_DIR,
        BASE_DIR,
    )

    static_uploads = BASE_DIR / "static" / "uploads"
    for dir_path, name in [
        (POST_IMAGE_UPLOAD_DIR, "帖子图片"),
        (ANNOUNCEMENT_IMAGE_UPLOAD_DIR, "公告图片"),
        (USER_AVATAR_UPLOAD_DIR, "头像"),
        (USER_BACKGROUND_UPLOAD_DIR, "背景图"),
    ]:
        assert dir_path.is_relative_to(static_uploads), \
            f"{name}目录应在 static/uploads 下，实际：{dir_path}"


def test_comment_image_static_prefix_is_comments():
    """评论图片的 DB 路径前缀是 'comments'，不是 'uploads/comments'。"""
    from app_utils.constants import COMMENT_IMAGE_STATIC_PREFIX

    assert COMMENT_IMAGE_STATIC_PREFIX == "comments", \
        f"评论图片前缀应为 'comments'，实际：{COMMENT_IMAGE_STATIC_PREFIX}"
    assert not COMMENT_IMAGE_STATIC_PREFIX.startswith("uploads/"), \
        "评论图片前缀不应以 'uploads/' 开头（避免与 static 混淆）"


def test_save_comment_images_returns_comments_prefix():
    """save_comment_images 返回的路径以 'comments/' 开头。"""
    from app_utils.uploads import save_comment_images
    from app_utils.constants import COMMENT_IMAGE_UPLOAD_DIR

    # 创建一个假的图片 FileStorage
    from io import BytesIO
    from werkzeug.datastructures import FileStorage

    img_data = BytesIO()
    from PIL import Image
    Image.new("RGB", (10, 10), "red").save(img_data, format="PNG")
    img_data.seek(0)

    fake_file = FileStorage(
        stream=img_data,
        filename="test_save_comment.png",
        content_type="image/png",
    )

    paths = save_comment_images([fake_file])

    assert len(paths) == 1, f"应返回 1 个路径，实际：{paths}"
    assert paths[0].startswith("comments/"), \
        f"评论图片路径应以 'comments/' 开头，实际：{paths[0]}"

    # 清理
    saved_file = COMMENT_IMAGE_UPLOAD_DIR / Path(paths[0]).name
    if saved_file.exists():
        saved_file.unlink()


def test_comment_image_served_via_media_route():
    """评论图片通过 /media/comment-image/ 路由访问，不是 /static/。"""
    from app_utils.constants import COMMENT_IMAGE_UPLOAD_DIR, COMMENT_IMAGE_STATIC_PREFIX

    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        # 创建测试图片
        COMMENT_IMAGE_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        filename = "route_test_comment.png"
        (COMMENT_IMAGE_UPLOAD_DIR / filename).write_bytes(b"fake image")
        image_path = f"{COMMENT_IMAGE_STATIC_PREFIX}/{filename}"

        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="带图评论",
            images=[image_path],
        )

    with app.test_client() as client:
        # 通过 media 路由访问
        resp = client.get(f"/media/comment-image/{filename}")
        assert resp.status_code == 200, \
            f"评论图片应通过 media 路由访问，实际：{resp.status_code}"

    with app.test_client() as client:
        # 通过 static 路由访问应 404（文件不在 static 下）
        resp = client.get(f"/static/{image_path}")
        assert resp.status_code == 404, \
            f"评论图片不应通过 static 访问，实际：{resp.status_code}"

    # 清理
    test_file = COMMENT_IMAGE_UPLOAD_DIR / filename
    if test_file.exists():
        test_file.unlink()


def test_db_stores_relative_paths_not_absolute():
    """数据库存储相对路径，不存储容器绝对路径。"""
    from app_utils.constants import COMMENT_IMAGE_STATIC_PREFIX, COMMENT_IMAGE_UPLOAD_DIR

    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        COMMENT_IMAGE_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        filename = "relpath_test.png"
        (COMMENT_IMAGE_UPLOAD_DIR / filename).write_bytes(b"fake")
        image_path = f"{COMMENT_IMAGE_STATIC_PREFIX}/{filename}"

        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="测试路径",
            images=[image_path],
        )

        # 从数据库读取
        comment = db.get_comment_by_id(comment_id)
        images_str = comment.get("images", "")

        # 不应包含绝对路径
        assert "/app/" not in images_str, \
            f"数据库不应存储容器绝对路径，实际：{images_str}"
        assert "C:\\" not in images_str and "c:\\" not in images_str.lower(), \
            f"数据库不应存储 Windows 绝对路径，实际：{images_str}"
        assert "comments/" in images_str, \
            f"数据库应存储相对路径 'comments/xxx'，实际：{images_str}"

    # 清理
    test_file = COMMENT_IMAGE_UPLOAD_DIR / filename
    if test_file.exists():
        test_file.unlink()


def test_soft_delete_preserves_files():
    """软删除帖子/评论后，对应文件不被删除。"""
    from app_utils.constants import COMMENT_IMAGE_UPLOAD_DIR, COMMENT_IMAGE_STATIC_PREFIX

    with app.app_context():
        reset_database()
        users = setup_users()
        post_id = create_test_post(users["u1"])

        # 创建评论图片
        COMMENT_IMAGE_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        filename = "preserve_test.png"
        file_path = COMMENT_IMAGE_UPLOAD_DIR / filename
        file_path.write_bytes(b"should survive deletion")
        image_path = f"{COMMENT_IMAGE_STATIC_PREFIX}/{filename}"

        comment_id = db.create_comment(
            post_id=post_id,
            user_id=users["u2"],
            content="会被软删除的评论",
            images=[image_path],
        )

        # 软删除评论
        db.delete_comment(comment_id)

        # 文件应该仍然存在
        assert file_path.exists(), \
            "软删除评论后文件不应被删除（30 天保留期）"

    # 清理
    if file_path.exists():
        file_path.unlink()


def test_upload_directories_created_on_startup():
    """应用启动时创建公开和私密上传目录。"""
    from app_utils.constants import (
        POST_IMAGE_UPLOAD_DIR,
        POST_ATTACHMENT_UPLOAD_DIR,
        ANNOUNCEMENT_IMAGE_UPLOAD_DIR,
        COMMENT_IMAGE_UPLOAD_DIR,
        USER_AVATAR_UPLOAD_DIR,
        USER_BACKGROUND_UPLOAD_DIR,
    )

    for dir_path in [
        POST_IMAGE_UPLOAD_DIR,
        POST_ATTACHMENT_UPLOAD_DIR,
        ANNOUNCEMENT_IMAGE_UPLOAD_DIR,
        COMMENT_IMAGE_UPLOAD_DIR,
        USER_AVATAR_UPLOAD_DIR,
        USER_BACKGROUND_UPLOAD_DIR,
    ]:
        assert dir_path.exists(), \
            f"上传目录应在启动时创建：{dir_path}"
        assert dir_path.is_dir(), \
            f"应为目录：{dir_path}"


def test_basename_template_filter():
    """basename 过滤器正确提取文件名。"""
    with app.app_context():
        from app import app as flask_app
        env = flask_app.jinja_env
        basename = env.filters.get("basename")
        assert basename is not None, "应注册 basename 过滤器"

        assert basename("comments/test.png") == "test.png"
        assert basename("uploads/posts/xxx.jpg") == "xxx.jpg"
        assert basename("simple.png") == "simple.png"
        assert basename("") == ""
        assert basename(None) == ""


def test_config_has_split_upload_roots():
    """配置包含 PUBLIC_UPLOAD_ROOT 和 PRIVATE_UPLOAD_ROOT。"""
    with app.app_context():
        assert "PUBLIC_UPLOAD_ROOT" in app.config, \
            "配置应包含 PUBLIC_UPLOAD_ROOT"
        assert "PRIVATE_UPLOAD_ROOT" in app.config, \
            "配置应包含 PRIVATE_UPLOAD_ROOT"
        assert app.config["PUBLIC_UPLOAD_ROOT"], \
            "PUBLIC_UPLOAD_ROOT 不应为空"
        assert app.config["PRIVATE_UPLOAD_ROOT"], \
            "PRIVATE_UPLOAD_ROOT 不应为空"
        # 旧配置不应存在
        assert "UPLOAD_ROOT" not in app.config, \
            "不应再有 UPLOAD_ROOT 配置（已拆分为 PUBLIC/PRIVATE）"


# =====================================================
# 入口
# =====================================================

TEST_FUNCTIONS = [
    ("评论图片目录在私密路径下", test_comment_image_dir_is_private),
    ("附件目录在私密路径下", test_attachment_dir_is_private),
    ("公开图片目录在 static 下", test_public_image_dirs_are_in_static),
    ("评论图片前缀是 comments", test_comment_image_static_prefix_is_comments),
    ("save_comment_images 返回 comments/ 前缀", test_save_comment_images_returns_comments_prefix),
    ("评论图片通过 media 路由访问", test_comment_image_served_via_media_route),
    ("数据库存储相对路径", test_db_stores_relative_paths_not_absolute),
    ("软删除后文件保留", test_soft_delete_preserves_files),
    ("启动时创建上传目录", test_upload_directories_created_on_startup),
    ("basename 模板过滤器", test_basename_template_filter),
    ("配置包含拆分的上传根", test_config_has_split_upload_roots),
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
    for name in ("route_test_comment.png", "relpath_test.png", "preserve_test.png", "test_save_comment.png"):
        try:
            (COMMENT_IMAGE_UPLOAD_DIR / name).unlink()
        except OSError:
            pass

    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
