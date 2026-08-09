"""tree_hole blueprint: 匿名树洞（表白墙模式）。

详见 COLLAB_NOTES.md §13 中的角色定义。

工作流：
- 用户投稿 → 待审 → 树洞管理员审批
- 通过：「🌳 树洞君」系统账号代发为一条匿名帖（tag = ANONYMOUS_TAG）
- 拒绝：写入理由 + 通知投稿人

帖子作者位永远显示「🌳 树洞君」；投稿人身份只对 ta 本人和管理员可见。

路由：
- GET  /tree-hole                                   -> tree_hole.index
- GET/POST /tree-hole/submit                        -> tree_hole.submit
- GET  /tree-hole/my                                -> tree_hole.my
- GET  /admin/tree-hole                             -> tree_hole.admin
- POST /admin/tree-hole/<int:id>/claim              -> tree_hole.claim
- POST /admin/tree-hole/<int:id>/release            -> tree_hole.release
- POST /admin/tree-hole/<int:id>/approve            -> tree_hole.approve
- POST /admin/tree-hole/<int:id>/reject             -> tree_hole.reject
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

from app_utils.constants import ANONYMOUS_TAG
from app_utils.notifications import notify_tree_hole_admins
from app_utils.tags import split_post_images
from app_utils.time_text import rows_to_list, safe_int
from app_utils.uploads import cleanup_uploaded_assets, save_post_images


bp = Blueprint("tree_hole", __name__)


def _tree_hole_lock_message(submission):
    """返回其他管理员操作旧页面时的站内提示。"""

    if submission and submission["status"] == "in_review":
        handler = submission["reviewer_username"] or "其他管理员"
        return f"此内容已在审核中，管理员：{handler}"
    return "投稿不存在或已被处理"


@bp.route("/tree-hole")
def index():
    """匿名树洞栏目首页：解释栏目用途 + 投稿入口 + 显示最近的树洞贴。

    实际帖子列表复用首页 /?tag=匿名树洞 的查询逻辑；
    这里只是一个"门面"页面，告诉用户怎么投稿、点进去看完整列表。
    """

    return render_template(
        "tree_hole_index.html",
        is_tree_hole_admin=db.is_tree_hole_admin(session.get("user_id")),
        pending_count=(
            db.count_pending_tree_hole_submissions()
            if db.is_tree_hole_admin(session.get("user_id"))
            else 0
        ),
    )


@bp.route("/tree-hole/submit", methods=["GET", "POST"])
def submit():
    """投稿表单。普通用户和站点 admin 都能投稿；树洞管理员不能（避免自审自批）。"""

    if not session.get("user_id"):
        flash("登录后才能投稿到树洞")
        return redirect(url_for("auth.login", next="/tree-hole/submit"))

    if db.is_tree_hole_admin(session["user_id"]):
        flash("树洞管理员不能向树洞投稿（避免自审自批）")
        return redirect(url_for("tree_hole.index"))

    if request.method == "GET":
        return render_template("tree_hole_submit.html", draft_content="")

    content = request.form.get("content", "").strip()
    is_anonymous = request.form.get("is_anonymous", "1") == "1"

    images = []
    try:
        images = save_post_images(request.files.getlist("images"))
        submission_id = db.create_tree_hole_submission(
            submitter_id=session["user_id"],
            content=content,
            images=images,
            is_anonymous=is_anonymous,
        )
        notify_tree_hole_admins(
            "tree_hole_pending",
            f"有新的树洞投稿待审核（#{submission_id}）",
            actor_id=session["user_id"],
        )
    except ValueError as error:
        cleanup_uploaded_assets(images, None)
        flash(str(error))
        return render_template("tree_hole_submit.html", draft_content=content)

    flash("投稿已提交，树洞管理员审核通过后会代为发布。")
    return redirect(url_for("tree_hole.my"))


@bp.route("/tree-hole/my")
def my():
    """我的投稿状态页：投稿人能看到自己的投稿是 pending / approved / rejected。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login", next="/tree-hole/my"))

    rows = rows_to_list(db.list_my_tree_hole_submissions(session["user_id"], limit=50))
    submissions = []
    for row in rows:
        submissions.append({
            "id": row["id"],
            "content": row["content"],
            "status": row["status"],
            "created_at": row["created_at"],
            "reviewed_at": row["reviewed_at"],
            "reject_reason": row["reject_reason"],
            "post_id": row["post_id"],
            "is_anonymous": bool(safe_int(row["is_anonymous"])),
        })

    return render_template("tree_hole_my.html", submissions=submissions)


@bp.route("/admin/tree-hole")
def admin():
    """树洞管理员的审核队列。"""

    if not db.is_tree_hole_admin(session.get("user_id")):
        flash("此页面只对树洞管理员开放")
        return redirect(url_for("core.index"))

    current_user_id = session.get("user_id")
    rows = rows_to_list(db.list_tree_hole_review_submissions(limit=100))
    submissions = []
    for row in rows:
        submissions.append({
            "id": row["id"],
            "content": row["content"],
            "submitter_username": row["submitter_username"],
            "submitter_id": row["submitter_id"],
            "is_anonymous": bool(safe_int(row["is_anonymous"])),
            "created_at": row["created_at"],
            "images": split_post_images(row["images"] or ""),
            "status": row["status"],
            "reviewer_id": row["reviewer_id"],
            "reviewer_username": row["reviewer_username"] or "",
            "is_current_reviewer": row["reviewer_id"] == current_user_id,
        })

    return render_template("tree_hole_admin.html", submissions=submissions)


@bp.route("/admin/tree-hole/<int:submission_id>/claim", methods=["POST"])
def claim(submission_id):
    """树洞管理员原子认领一条待审投稿。"""

    user_id = session.get("user_id")
    if not db.is_tree_hole_admin(user_id):
        flash("此操作只对树洞管理员开放")
        return redirect(url_for("core.index"))

    if db.begin_tree_hole_review(submission_id, user_id):
        flash("已开始审核")
    else:
        flash(_tree_hole_lock_message(db.get_tree_hole_submission(submission_id)))

    return redirect(url_for("tree_hole.admin"))


@bp.route("/admin/tree-hole/<int:submission_id>/release", methods=["POST"])
def release(submission_id):
    """审核人主动放弃树洞投稿审核。"""

    user_id = session.get("user_id")
    if not db.is_tree_hole_admin(user_id):
        flash("此操作只对树洞管理员开放")
        return redirect(url_for("core.index"))

    if db.release_tree_hole_review(submission_id, user_id):
        flash("已放弃审核，投稿恢复待审")
    else:
        flash("该投稿已不在你的审核中")

    return redirect(url_for("tree_hole.admin"))


@bp.route("/admin/tree-hole/<int:submission_id>/approve", methods=["POST"])
def approve(submission_id):
    """审批通过：用「树洞君」代发为帖子，记录 post_id。"""

    if not db.is_tree_hole_admin(session.get("user_id")):
        flash("此操作只对树洞管理员开放")
        return redirect(url_for("core.index"))

    submission = db.get_tree_hole_submission(submission_id)
    if (
        submission is None
        or submission["status"] != "in_review"
        or submission["reviewer_id"] != session["user_id"]
    ):
        flash(_tree_hole_lock_message(submission))
        return redirect(url_for("tree_hole.admin"))

    sys_uid = db.get_or_create_tree_hole_system_user()
    is_anonymous = bool(safe_int(submission["is_anonymous"]))
    submitter_username = submission["submitter_username"]

    # 标题：取投稿内容前 30 字作为标题（树洞通常没有独立标题）
    raw = (submission["content"] or "").strip()
    title = raw.replace("\n", " ").strip()[:30] or "（无标题）"
    if len(raw) > 30:
        title = title + "…"

    # 正文：署名投稿在末尾追加投稿人信息
    content = raw
    if not is_anonymous and submitter_username:
        content = content + f"\n\n— 投稿人：{submitter_username}"

    images = split_post_images(submission["images"] or "")

    try:
        post_id = db.create_post(
            user_id=sys_uid,
            title=title,
            content=content,
            tags=[ANONYMOUS_TAG],
            images=images,
        )
    except ValueError as error:
        flash(f"代发失败：{error}")
        return redirect(url_for("tree_hole.admin"))

    if not db.approve_tree_hole_submission(submission_id, session["user_id"], post_id):
        db.delete_post(post_id)
        flash(_tree_hole_lock_message(db.get_tree_hole_submission(submission_id)))
        return redirect(url_for("tree_hole.admin"))

    db.create_notification(
        recipient_id=submission["submitter_id"],
        actor_id=session["user_id"],
        notification_type="tree_hole_approved",
        message=f"你的树洞投稿已通过审核并发布：{title}",
        post_id=post_id,
    )
    flash("已通过审核并发布。")
    return redirect(url_for("tree_hole.admin"))


@bp.route("/admin/tree-hole/<int:submission_id>/reject", methods=["POST"])
def reject(submission_id):
    """审批拒绝：写入理由，通知投稿人。"""

    if not db.is_tree_hole_admin(session.get("user_id")):
        flash("此操作只对树洞管理员开放")
        return redirect(url_for("core.index"))

    submission = db.get_tree_hole_submission(submission_id)
    if (
        submission is None
        or submission["status"] != "in_review"
        or submission["reviewer_id"] != session["user_id"]
    ):
        flash(_tree_hole_lock_message(submission))
        return redirect(url_for("tree_hole.admin"))

    reason = request.form.get("reject_reason", "").strip() or "（未填写理由）"
    if not db.reject_tree_hole_submission(submission_id, session["user_id"], reason):
        flash(_tree_hole_lock_message(db.get_tree_hole_submission(submission_id)))
        return redirect(url_for("tree_hole.admin"))

    db.create_notification(
        recipient_id=submission["submitter_id"],
        actor_id=session["user_id"],
        notification_type="tree_hole_rejected",
        message=f"你的树洞投稿未通过审核，理由：{reason}",
    )
    flash("已拒绝该投稿。")
    return redirect(url_for("tree_hole.admin"))
