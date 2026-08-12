"""media blueprint: 受保护的评论图片访问路由。

评论图片不再通过 static 直接暴露，而是经过本路由做权限校验：
- 查找图片所属评论
- 检查当前用户是否能查看该评论（统一可见性策略）
- 无权访问返回 404（不确认私密评论是否存在）

帖子图片、公告图片、头像等公开内容仍通过 static 直接访问。
"""

from pathlib import Path

from flask import (
    Blueprint,
    abort,
    send_from_directory,
    session,
)

from app_utils.constants import (
    COMMENT_IMAGE_STATIC_PREFIX,
    COMMENT_IMAGE_UPLOAD_DIR,
)
from campusshare.extensions import db as flask_db
from campusshare.models.comment import Comment
from campusshare.policies.comment_visibility import can_view_comment_by_id
from sqlalchemy import select


bp = Blueprint("media", __name__)


@bp.route("/media/comment-image/<path:filename>")
def comment_image(filename):
    """返回评论图片，经过可见性策略校验。

    评论图片在创建时保存为 ``comments/<filename>``，
    数据库 ``comments.images`` 列以 JSON 数组存储相对路径。

    本路由通过 filename 反查关联的评论，再校验当前用户可见性。
    找不到关联评论或无权查看时返回 404。
    """
    # 安全：防止路径穿越
    safe_name = Path(filename).name
    if safe_name != filename:
        abort(404)

    # 查找包含该图片路径的评论
    # images 列存储 JSON 数组，如 ["comments/xxx.png"]
    target_path = f"{COMMENT_IMAGE_STATIC_PREFIX}/{safe_name}"

    comment = flask_db.session.execute(
        select(Comment).where(
            Comment.images.contains(target_path),
            Comment.deleted_at.is_(None),
        ).limit(1)
    ).scalar_one_or_none()

    if comment is None:
        abort(404)

    # 可见性校验
    viewer_id = session.get("user_id")
    if not can_view_comment_by_id(comment.id, viewer_id):
        abort(404)

    return send_from_directory(
        str(COMMENT_IMAGE_UPLOAD_DIR),
        safe_name,
    )
