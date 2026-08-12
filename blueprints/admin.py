"""admin blueprint: 管理后台 + 举报处理中心。

路由：
- GET  /admin                                        -> admin.dashboard
- GET  /admin/notifications                          -> admin.notifications
- POST /admin/report/<int:report_id>/claim           -> admin.claim_report
- POST /admin/report/<int:report_id>/resolve         -> admin.resolve_report

只有 db.is_admin() 通过的账号才能访问；树洞管理员的审核入口在
blueprints/tree_hole.py。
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
from campusshare.services.admin_service import get_dashboard_stats

from app_utils.ban import ban_content_signature
from app_utils.notifications import notification_actor_name, notify_admins
from app_utils.reports import build_admin_report_view, report_target_label
from app_utils.time_text import row_to_dict, rows_to_list
from app_utils.uploads import (
    cleanup_uploaded_assets,
    collect_comment_asset_paths,
    collect_post_asset_paths,
)


bp = Blueprint("admin", __name__)


@bp.route("/admin")
def dashboard():
    """管理员后台首页：站点统计 + 最近活动 + 公告/置顶概览。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session.get("user_id")):
        flash("只有管理员可以访问管理后台")
        return redirect(url_for("core.index"))

    dashboard_data = get_dashboard_stats()

    stats = {
        "users": dashboard_data["users"],
        "posts": dashboard_data["posts"],
        "comments": dashboard_data["comments"],
        "announcements": dashboard_data["announcements"],
        "likes": dashboard_data["likes"],
        "files": dashboard_data["files"],
        "reports": db.count_pending_reports(),
    }

    recent_posts = dashboard_data["recent_posts"]
    recent_comments = dashboard_data["recent_comments"]

    pinned_announcements = []
    for item in rows_to_list(db.get_pinned_announcements(limit=3)):
        pinned_announcements.append(
            {
                "id": item["id"],
                "title": item.get("title", ""),
                "created_at": item.get("created_at", ""),
                "username": item.get("username", "管理员"),
                "pinned_by_name": item.get("pinned_by_name", ""),
            }
        )

    # 面板只展示最近 3 条；历史记录仍保留在 admin_invite_codes 表里，
    # 需要审计时直接查库。3 条足够 admin 看到「最新生成的码 + 最近一次消费」。
    invite_codes = db.list_admin_invite_codes(limit=3)

    return render_template(
        "admin_dashboard.html",
        stats=stats,
        recent_posts=recent_posts,
        recent_comments=recent_comments,
        recent_reports=rows_to_list(db.get_recent_reports(limit=8)),
        pinned_announcements=pinned_announcements,
        topic_pins=rows_to_list(db.get_all_topic_pins(limit=30)),
        invite_codes=invite_codes,
    )


@bp.route("/admin/invite-codes", methods=["POST"])
def create_invite_code():
    """生成一个新的管理员邀请码（只有 site_admin 可以生成两种 role）。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session.get("user_id")):
        flash("只有站点管理员可以生成邀请码")
        return redirect(url_for("core.index"))

    role = request.form.get("role", "").strip()
    if role not in (db.INVITE_ROLE_SITE_ADMIN, db.INVITE_ROLE_TREE_HOLE_ADMIN):
        flash("请选择要生成的邀请码类型")
        return redirect(url_for("admin.dashboard"))

    bound_student_no = request.form.get("bound_student_no", "").strip()
    if not bound_student_no:
        flash("请填写绑定学号")
        return redirect(url_for("admin.dashboard"))

    try:
        code = db.create_admin_invite_code(session["user_id"], bound_student_no, role)
    except (ValueError, RuntimeError) as error:
        flash(f"邀请码生成失败：{error}")
        return redirect(url_for("admin.dashboard"))

    role_label = "站点管理员" if role == db.INVITE_ROLE_SITE_ADMIN else "树洞管理员"
    flash(f"已生成{role_label}邀请码：{code}（24 小时内有效，一次性使用）")
    return redirect(url_for("admin.dashboard"))


@bp.route("/admin/notifications")
def notifications():
    """管理员专用通知与举报处理中心。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session.get("user_id")):
        flash("只有管理员可以访问管理员通知中心")
        return redirect(url_for("core.index"))

    reports = [
        build_admin_report_view(row_to_dict(report))
        for report in rows_to_list(db.get_reports_for_admin(limit=120))
    ]

    pending_count = sum(1 for report in reports if report["status"] == "pending")
    in_review_count = sum(1 for report in reports if report["status"] == "in_review")

    return render_template(
        "admin_notifications.html",
        reports=reports,
        pending_count=pending_count,
        in_review_count=in_review_count,
        current_user_admin=True,
    )


@bp.route("/admin/report/<int:report_id>/claim", methods=["POST"])
def claim_report(report_id):
    """管理员开始处理某条举报。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session.get("user_id")):
        flash("只有管理员可以处理举报")
        return redirect(url_for("core.index"))

    ok = db.mark_report_in_review(report_id, session["user_id"])
    if ok:
        flash("已标记为由你处理中")
    else:
        report = row_to_dict(db.get_report_by_id(report_id))
        if report.get("status") == "in_review":
            handler = report.get("handler_admin_name") or "其他管理员"
            flash(f"此内容已在审核中，管理员：{handler}")
        else:
            flash("举报不存在或已被处理")

    return redirect(url_for("admin.notifications"))


@bp.route("/admin/report/<int:report_id>/release", methods=["POST"])
def release_report(report_id):
    """审核人主动放弃举报处理，让其他管理员可以继续审核。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session.get("user_id")):
        flash("只有管理员可以处理举报")
        return redirect(url_for("core.index"))

    if db.release_report_review(report_id, session["user_id"]):
        flash("已放弃审核，该举报恢复为待处理")
    else:
        flash("该举报已不在你的审核中")

    return redirect(url_for("admin.notifications"))


@bp.route("/admin/report/<int:report_id>/resolve", methods=["POST"])
def resolve_report(report_id):
    """管理员删除被举报内容或驳回举报。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session.get("user_id")):
        flash("只有管理员可以处理举报")
        return redirect(url_for("core.index"))

    action = request.form.get("action", "").strip()
    admin_note = request.form.get("admin_note", "").strip()
    resolution = "deleted" if action == "delete" else "rejected"
    report_before = row_to_dict(db.get_report_by_id(report_id))

    if not report_before:
        flash("举报不存在")
        return redirect(url_for("admin.notifications"))

    if (
        report_before.get("status") != "in_review"
        or report_before.get("handler_admin_id") != session["user_id"]
    ):
        handler = report_before.get("handler_admin_name") or "其他管理员"
        if report_before.get("status") == "in_review":
            flash(f"此内容已在审核中，管理员：{handler}")
        else:
            flash("请先开始审核，再提交处理结果")
        return redirect(url_for("admin.notifications"))

    try:
        resolved, report_after = db.resolve_report(
            report_id,
            session["user_id"],
            resolution,
            admin_note,
            ip_address=request.remote_addr,
        )
        if not resolved:
            handler = row_to_dict(report_after).get("handler_admin_name") or "其他管理员"
            flash(f"此内容已在审核中，管理员：{handler}")
            return redirect(url_for("admin.notifications"))

        # resolve_report_with_audit 已在同一事务中完成内容软删除，
        # 此处只需清理上传文件（文件操作不在数据库事务中）。
        if resolution == "deleted":
            if report_before.get("target_type") == "post":
                image_paths, attachment_path = collect_post_asset_paths(report_before.get("target_id"))
                post = row_to_dict(db.get_post_by_id(report_before.get("target_id")))
                if post:
                    ban_content_signature(post.get("title", ""), post.get("content", ""))
                cleanup_uploaded_assets(image_paths, attachment_path)
            else:
                image_paths = collect_comment_asset_paths(report_before.get("target_id"))
                cleanup_uploaded_assets(image_paths)
    except Exception:  # noqa: BLE001 - 数据删除失败时必须把审核状态交还给处理人
        if 'resolved' in locals() and resolved:
            db.reopen_report_review(report_id, session["user_id"], resolution)
        flash("处理失败，该举报仍处于你的审核中")
        return redirect(url_for("admin.notifications"))

    admin_name = notification_actor_name()
    target_label = report_target_label(report_before)
    result_text = "已删除相关内容" if resolution == "deleted" else "已驳回举报"
    note_suffix = f"：{admin_note}" if admin_note else ""

    db.create_notification(
        recipient_id=report_before.get("reporter_id"),
        actor_id=session["user_id"],
        notification_type="report_result",
        message=f"你提交的举报已处理，结果：{result_text}{note_suffix}",
        post_id=report_before.get("post_id") if resolution != "deleted" else None,
        comment_id=report_before.get("target_id") if report_before.get("target_type") == "comment" and resolution != "deleted" else None,
    )

    if report_before.get("target_owner_id"):
        owner_target_label = "帖子" if report_before.get("target_type") == "post" else "评论"
        db.create_notification(
            recipient_id=report_before.get("target_owner_id"),
            actor_id=session["user_id"],
            notification_type="report_target_result",
            message=f"你的{owner_target_label}收到举报，管理员处理结果：{result_text}{note_suffix}",
            post_id=report_before.get("post_id") if resolution != "deleted" else None,
            comment_id=report_before.get("target_id") if report_before.get("target_type") == "comment" and resolution != "deleted" else None,
        )

    notify_admins(
        "admin_report_resolved",
        f"{target_label} 的举报已由 {admin_name} 处理：{result_text}",
        actor_id=session["user_id"],
        exclude_user_ids=[session["user_id"]],
        post_id=report_before.get("post_id") if resolution != "deleted" else None,
    )

    flash(f"举报已处理：{result_text}")
    return redirect(url_for("admin.notifications"))


@bp.route("/admin/user/<int:user_id>/ban", methods=["POST"])
def ban_user(user_id):
    """封禁用户。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session.get("user_id")):
        flash("只有管理员可以封禁用户")
        return redirect(url_for("core.index"))

    reason = request.form.get("reason", "").strip()

    try:
        ok = db.ban_user(user_id, session["user_id"], reason)
        if ok:
            flash("用户已被封禁")
        else:
            flash("用户不存在或已被封禁")
    except ValueError as e:
        flash(f"封禁失败：{e}")

    return redirect(request.referrer or url_for("admin.dashboard"))


@bp.route("/admin/user/<int:user_id>/unban", methods=["POST"])
def unban_user(user_id):
    """解封用户。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session.get("user_id")):
        flash("只有管理员可以解封用户")
        return redirect(url_for("core.index"))

    ok = db.unban_user(user_id, session["user_id"])
    if ok:
        flash("用户已被解封")
    else:
        flash("用户不存在或未被封禁")

    return redirect(request.referrer or url_for("admin.dashboard"))


@bp.route("/admin/post/<int:post_id>/restore", methods=["POST"])
def restore_post(post_id):
    """恢复软删除的帖子。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session.get("user_id")):
        flash("只有管理员可以恢复内容")
        return redirect(url_for("core.index"))

    ok = db.restore_post(post_id, session["user_id"])
    if ok:
        flash("帖子已恢复")
    else:
        flash("帖子不存在或未被删除")

    return redirect(request.referrer or url_for("admin.dashboard"))


@bp.route("/admin/comment/<int:comment_id>/restore", methods=["POST"])
def restore_comment(comment_id):
    """恢复软删除的评论。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if not db.is_admin(session.get("user_id")):
        flash("只有管理员可以恢复内容")
        return redirect(url_for("core.index"))

    ok = db.restore_comment(comment_id, session["user_id"])
    if ok:
        flash("评论已恢复")
    else:
        flash("评论不存在或未被删除")

    return redirect(request.referrer or url_for("admin.dashboard"))
