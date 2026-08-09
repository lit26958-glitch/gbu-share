"""admin blueprint: 管理后台 + 举报处理中心。

路由：
- GET  /admin                                        -> admin.dashboard
- GET  /admin/notifications                          -> admin.notifications
- POST /admin/report/<int:report_id>/claim           -> admin.claim_report
- POST /admin/report/<int:report_id>/resolve         -> admin.resolve_report

只有 db.is_admin() 通过的账号才能访问；树洞管理员的审核入口在
blueprints/tree_hole.py。
"""

from contextlib import closing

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

    with closing(db.get_db_connection()) as conn:
        post_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(posts)")
        }
        file_count_sql = "SELECT 0 AS count"

        if "attachment_path" in post_columns:
            file_count_sql = """
                SELECT COUNT(*) AS count
                FROM posts
                WHERE attachment_path IS NOT NULL
                  AND attachment_path != ''
            """

        stats = {
            "users": conn.execute("SELECT COUNT(*) AS count FROM users").fetchone()["count"],
            "posts": conn.execute("SELECT COUNT(*) AS count FROM posts").fetchone()["count"],
            "comments": conn.execute("SELECT COUNT(*) AS count FROM comments").fetchone()["count"],
            "announcements": conn.execute("SELECT COUNT(*) AS count FROM announcements").fetchone()["count"],
            "likes": conn.execute("SELECT COUNT(*) AS count FROM likes").fetchone()["count"],
            "files": conn.execute(file_count_sql).fetchone()["count"],
            "reports": db.count_pending_reports(),
        }

        recent_posts = conn.execute(
            """
            SELECT posts.id, posts.title, posts.created_at, users.username
            FROM posts
            JOIN users ON posts.user_id = users.id
            ORDER BY posts.created_at DESC, posts.id DESC
            LIMIT 8
            """
        ).fetchall()

        recent_comments = conn.execute(
            """
            SELECT
                comments.id,
                comments.post_id,
                comments.content,
                comments.created_at,
                users.username
            FROM comments
            JOIN users ON comments.user_id = users.id
            ORDER BY comments.created_at DESC, comments.id DESC
            LIMIT 8
            """
        ).fetchall()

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
        recent_posts=rows_to_list(recent_posts),
        recent_comments=rows_to_list(recent_comments),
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

    try:
        code = db.create_admin_invite_code(session["user_id"], role)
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
        )
        if not resolved:
            handler = row_to_dict(report_after).get("handler_admin_name") or "其他管理员"
            flash(f"此内容已在审核中，管理员：{handler}")
            return redirect(url_for("admin.notifications"))

        if resolution == "deleted":
            if report_before.get("target_type") == "post":
                image_paths, attachment_path = collect_post_asset_paths(report_before.get("target_id"))
                post = row_to_dict(db.get_post_by_id(report_before.get("target_id")))
                if post:
                    ban_content_signature(post.get("title", ""), post.get("content", ""))
                db.delete_post(report_before.get("target_id"))
                cleanup_uploaded_assets(image_paths, attachment_path)
            else:
                image_paths = collect_comment_asset_paths(report_before.get("target_id"))
                db.delete_comment(report_before.get("target_id"))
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
