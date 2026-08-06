"""announcements blueprint: 公告列表 / 详情 / 发布 / 编辑 / 删除 / 置顶。

路由：
- GET  /announcements                              -> announcements.list
- GET  /announcement/<int:announcement_id>         -> announcements.detail
- GET/POST /announcement/new                       -> announcements.new
- GET/POST /announcement/<int:id>/edit             -> announcements.edit
- POST /announcement/<int:id>/delete               -> announcements.delete
- POST /announcement/<int:id>/pin                  -> announcements.pin

只有管理员可以发布 / 编辑 / 删除 / 置顶；列表和详情对所有人开放。
"""

from flask import (
    Blueprint,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import database as db

from app_utils.constants import MAX_ANNOUNCEMENT_IMAGES
from app_utils.markdown import render_markdown
from app_utils.tags import split_post_images
from app_utils.time_text import row_to_dict, rows_to_list, safe_int
from app_utils.uploads import save_announcement_images


bp = Blueprint("announcements", __name__)


@bp.route("/announcements", endpoint="list")
def announcement_list():
    """公告列表页。

    注意：endpoint="list" 显式指定，避免函数名遮蔽 Python 内建 list。
    """

    raw_announcements = rows_to_list(db.get_all_announcements())

    announcements = []

    for item in raw_announcements:
        announcements.append(
            {
                "id": item["id"],
                "title": item["title"],
                "is_pinned": bool(safe_int(item.get("is_pinned"))),
                "created_at": item.get("created_at", ""),
                "username": item.get("username", "管理员"),
            }
        )

    return render_template(
        "announcement_list.html",
        announcements=announcements,
        current_user_admin=db.is_admin(session.get("user_id")),
    )


@bp.route("/announcement/<int:announcement_id>")
def detail(announcement_id):
    """公告详情页。"""

    announcement = row_to_dict(db.get_announcement_by_id(announcement_id))

    if not announcement:
        return "<h2>公告不存在</h2>", 404

    announcement_view = {
        "id": announcement["id"],
        "title": announcement["title"],
        "content": render_markdown(announcement.get("content", "")),
        "images": split_post_images(announcement.get("images", "")),
        "is_pinned": bool(safe_int(announcement.get("is_pinned"))),
        "created_at": announcement.get("created_at", ""),
        "updated_at": announcement.get("updated_at", ""),
        "author_id": announcement.get("author_id"),
        "username": announcement.get("username", "管理员"),
    }

    return render_template(
        "announcement_detail.html",
        announcement=announcement_view,
        current_user_admin=db.is_admin(session.get("user_id")),
    )


@bp.route("/announcement/new", methods=["GET", "POST"])
def new():
    """发布公告：仅管理员。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session["user_id"]):
        flash("只有管理员才能发布公告")
        return redirect(url_for("announcements.list"))

    if request.method == "GET":
        return render_template(
            "announcement_form.html",
            editing=False,
            announcement={},
            max_announcement_images=MAX_ANNOUNCEMENT_IMAGES,
        )

    title = request.form.get("title", "").strip()
    content = request.form.get("content", "").strip()

    if not title or not content:
        flash("标题和内容不能为空")
        return render_template(
            "announcement_form.html",
            editing=False,
            announcement={"title": title, "content": content},
            max_announcement_images=MAX_ANNOUNCEMENT_IMAGES,
        )

    try:
        announcement_images = save_announcement_images(
            request.files.getlist("images")
        )

        db.create_announcement(
            author_id=session["user_id"],
            title=title,
            content=content,
            images=announcement_images,
        )
    except (ValueError, PermissionError) as error:
        flash(str(error))
        return render_template(
            "announcement_form.html",
            editing=False,
            announcement={"title": title, "content": content},
            max_announcement_images=MAX_ANNOUNCEMENT_IMAGES,
        )

    flash("公告发布成功")
    return redirect(url_for("announcements.list"))


@bp.route("/announcement/<int:announcement_id>/edit", methods=["GET", "POST"])
def edit(announcement_id):
    """编辑公告：仅管理员。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session["user_id"]):
        flash("只有管理员才能修改公告")
        return redirect(
            url_for("announcements.detail", announcement_id=announcement_id)
        )

    announcement = row_to_dict(db.get_announcement_by_id(announcement_id))

    if not announcement:
        return "<h2>公告不存在</h2>", 404

    if request.method == "GET":
        return render_template(
            "announcement_form.html",
            editing=True,
            announcement={
                "id": announcement["id"],
                "title": announcement["title"],
                "content": announcement["content"],
                "images": split_post_images(announcement.get("images", "")),
            },
            max_announcement_images=MAX_ANNOUNCEMENT_IMAGES,
        )

    title = request.form.get("title", "").strip()
    content = request.form.get("content", "").strip()

    if not title or not content:
        flash("标题和内容不能为空")
        return render_template(
            "announcement_form.html",
            editing=True,
            announcement={
                "id": announcement["id"],
                "title": title,
                "content": content,
                "images": split_post_images(announcement.get("images", "")),
            },
            max_announcement_images=MAX_ANNOUNCEMENT_IMAGES,
        )

    try:
        existing_images = split_post_images(announcement.get("images", ""))
        new_images = save_announcement_images(request.files.getlist("images"))
        announcement_images = existing_images + new_images

        if len(announcement_images) > MAX_ANNOUNCEMENT_IMAGES:
            raise ValueError(f"公告图片最多保留 {MAX_ANNOUNCEMENT_IMAGES} 张")

        db.update_announcement(
            announcement_id=announcement_id,
            editor_id=session["user_id"],
            title=title,
            content=content,
            images=announcement_images,
        )
    except (ValueError, PermissionError) as error:
        flash(str(error))
        return render_template(
            "announcement_form.html",
            editing=True,
            announcement={
                "id": announcement["id"],
                "title": title,
                "content": content,
                "images": split_post_images(announcement.get("images", "")),
            },
            max_announcement_images=MAX_ANNOUNCEMENT_IMAGES,
        )

    flash("公告修改成功")
    return redirect(
        url_for("announcements.detail", announcement_id=announcement_id)
    )


@bp.route("/announcement/<int:announcement_id>/delete", methods=["POST"])
def delete(announcement_id):
    """删除公告：仅管理员。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session["user_id"]):
        flash("只有管理员才能删除公告")
        return redirect(
            url_for("announcements.detail", announcement_id=announcement_id)
        )

    db.delete_announcement(
        announcement_id=announcement_id,
        operator_id=session["user_id"],
    )

    flash("公告已删除")
    return redirect(url_for("announcements.list"))


@bp.route("/announcement/<int:announcement_id>/pin", methods=["POST"])
def pin(announcement_id):
    """管理员设置首页公告置顶。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    pinned = request.form.get("pinned") == "1"

    try:
        db.set_announcement_pinned(announcement_id, session["user_id"], pinned)
        flash("公告已置顶到首页" if pinned else "公告已取消置顶")
    except (ValueError, PermissionError) as error:
        flash(str(error))

    return redirect(url_for("announcements.detail", announcement_id=announcement_id))
