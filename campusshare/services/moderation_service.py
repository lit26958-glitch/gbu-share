"""审核服务：软删除、恢复、封禁、purge。

所有审核操作（删除/恢复内容、封禁/解封用户）都通过本服务执行，
确保：
1. 操作在同一事务中完成（内容状态变更 + 审计日志写入）。
2. 软删除只设置 ``deleted_at`` / ``deleted_by``，不物理删除记录。
3. purge 只清理超过 30 天的软删除记录及其关联文件。
4. 封禁用户时写入审计日志，解封同理。

使用 SQLAlchemy ORM 操作数据库，返回 dict 以兼容旧调用链。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select, and_

from campusshare.extensions import db
from campusshare.models.audit import AuditAction, AuditTargetType
from campusshare.models.comment import Comment
from campusshare.models.post import Post
from campusshare.models.report import Report, ReportStatus
from campusshare.models.users import User, UserRole, UserStatus
from campusshare.services.audit_service import create_audit_log
from campusshare.services import model_to_dict


# =====================================================
# 常量
# =====================================================

SOFT_DELETE_RETENTION_DAYS = 30


# =====================================================
# 帖子软删除 / 恢复
# =====================================================

def soft_delete_post(
    post_id: int,
    deleted_by: int,
    reason: str = "",
    ip_address: Optional[str] = None,
) -> bool:
    """软删除帖子，同时写入审计日志。

    事务内完成：设置 ``deleted_at`` / ``deleted_by`` + 写 AuditLog。
    返回是否成功（帖子不存在或已软删除时返回 False）。
    """
    post = db.session.get(Post, post_id)
    if post is None or post.deleted_at is not None:
        return False

    post.deleted_at = datetime.utcnow()
    post.deleted_by = deleted_by

    create_audit_log(
        admin_id=deleted_by,
        action=AuditAction.delete_post,
        target_type=AuditTargetType.post,
        target_id=post_id,
        details={"title": post.title, "reason": reason} if reason else {"title": post.title},
        ip_address=ip_address,
    )

    db.session.commit()
    return True


def restore_post(
    post_id: int,
    restored_by: int,
    ip_address: Optional[str] = None,
) -> bool:
    """恢复软删除的帖子，同时写入审计日志。

    事务内完成：清除 ``deleted_at`` / ``deleted_by`` + 写 AuditLog。
    返回是否成功（帖子不存在或未软删除时返回 False）。
    """
    post = db.session.get(Post, post_id)
    if post is None or post.deleted_at is None:
        return False

    post.deleted_at = None
    post.deleted_by = None

    create_audit_log(
        admin_id=restored_by,
        action=AuditAction.restore_post,
        target_type=AuditTargetType.post,
        target_id=post_id,
        details={"title": post.title},
        ip_address=ip_address,
    )

    db.session.commit()
    return True


# =====================================================
# 评论软删除 / 恢复（整棵子树）
# =====================================================

def _collect_subtree_ids(comment_id: int) -> list[int]:
    """递归收集评论及其所有子回复的 ID（广度优先）。"""
    result: list[int] = []
    stack: list[int] = [comment_id]
    while stack:
        current = stack.pop()
        result.append(current)
        child_ids = db.session.execute(
            select(Comment.id).where(Comment.parent_id == current)
        ).scalars().all()
        stack.extend(child_ids)
    return result


def soft_delete_comment(
    comment_id: int,
    deleted_by: int,
    reason: str = "",
    ip_address: Optional[str] = None,
) -> Optional[int]:
    """软删除评论及其整棵回复子树，同时写入审计日志。

    保持现有「整棵回复子树删除」语义，但改成整棵软删除。
    返回被删评论的 ``post_id``（评论不存在时返回 ``None``）。
    """
    comment = db.session.execute(
        select(Comment.id, Comment.post_id, Comment.content).where(Comment.id == comment_id)
    ).first()
    if comment is None:
        return None

    post_id = comment.post_id
    now = datetime.utcnow()

    # 递归收集整棵子树
    comment_ids = _collect_subtree_ids(comment_id)

    # 批量软删除：只更新未删除的
    db.session.execute(
        db.update(Comment)
        .where(
            Comment.id.in_(comment_ids),
            Comment.deleted_at.is_(None),
        )
        .values(deleted_at=now, deleted_by=deleted_by)
    )

    create_audit_log(
        admin_id=deleted_by,
        action=AuditAction.delete_comment,
        target_type=AuditTargetType.comment,
        target_id=comment_id,
        details={
            "post_id": post_id,
            "subtree_count": len(comment_ids),
            "reason": reason,
        } if reason else {
            "post_id": post_id,
            "subtree_count": len(comment_ids),
        },
        ip_address=ip_address,
    )

    db.session.commit()
    return post_id


def restore_comment(
    comment_id: int,
    restored_by: int,
    ip_address: Optional[str] = None,
) -> Optional[int]:
    """恢复软删除的评论及其整棵子树。

    返回被恢复评论的 ``post_id``（评论不存在或未软删除时返回 ``None``）。
    """
    comment = db.session.execute(
        select(Comment.id, Comment.post_id).where(Comment.id == comment_id)
    ).first()
    if comment is None:
        return None

    post_id = comment.post_id

    # 递归收集整棵子树
    comment_ids = _collect_subtree_ids(comment_id)

    # 批量恢复
    db.session.execute(
        db.update(Comment)
        .where(Comment.id.in_(comment_ids))
        .values(deleted_at=None, deleted_by=None)
    )

    create_audit_log(
        admin_id=restored_by,
        action=AuditAction.restore_comment,
        target_type=AuditTargetType.comment,
        target_id=comment_id,
        details={"post_id": post_id, "subtree_count": len(comment_ids)},
        ip_address=ip_address,
    )

    db.session.commit()
    return post_id


# =====================================================
# purge：清理超过 30 天的软删除记录
# =====================================================

def get_purge_candidates(dry_run: bool = True) -> dict:
    """列出超过 30 天的软删除记录，供 dry-run 预览。

    返回结构：
    ::
        {
            "posts": [{"id": int, "title": str, "deleted_at": str, "deleted_by": int}],
            "comments": [{"id": int, "post_id": int, "deleted_at": str, "deleted_by": int}],
            "post_count": int,
            "comment_count": int,
        }
    """
    cutoff = datetime.utcnow() - timedelta(days=SOFT_DELETE_RETENTION_DAYS)

    # 超期的帖子
    post_rows = db.session.execute(
        select(Post.id, Post.title, Post.deleted_at, Post.deleted_by)
        .where(Post.deleted_at.is_not(None), Post.deleted_at < cutoff)
        .order_by(Post.deleted_at.asc())
    ).all()

    # 超期的评论
    comment_rows = db.session.execute(
        select(Comment.id, Comment.post_id, Comment.deleted_at, Comment.deleted_by)
        .where(Comment.deleted_at.is_not(None), Comment.deleted_at < cutoff)
        .order_by(Comment.deleted_at.asc())
    ).all()

    return {
        "posts": [
            {
                "id": row.id,
                "title": row.title,
                "deleted_at": row.deleted_at.strftime("%Y-%m-%d %H:%M:%S") if row.deleted_at else "",
                "deleted_by": row.deleted_by,
            }
            for row in post_rows
        ],
        "comments": [
            {
                "id": row.id,
                "post_id": row.post_id,
                "deleted_at": row.deleted_at.strftime("%Y-%m-%d %H:%M:%S") if row.deleted_at else "",
                "deleted_by": row.deleted_by,
            }
            for row in comment_rows
        ],
        "post_count": len(post_rows),
        "comment_count": len(comment_rows),
    }


def purge_deleted(
    dry_run: bool = False,
    file_collector=None,
) -> dict:
    """清理超过 30 天的软删除记录。

    Args:
        dry_run: True 时只返回预览，不实际删除。
        file_collector: 可选的回调函数，签名为
            ``(post_ids, comment_ids) -> list[str]``，
            返回需要清理的文件路径列表。如果为 None，则不清理文件。

    返回：
        ::
            {
                "posts_purged": int,
                "comments_purged": int,
                "files_collected": list[str],
                "dry_run": bool,
            }
    """
    candidates = get_purge_candidates(dry_run=True)
    post_ids = [p["id"] for p in candidates["posts"]]
    comment_ids = [c["id"] for c in candidates["comments"]]

    # 收集文件路径（即使 dry-run 也收集，供预览）
    files: list[str] = []
    if file_collector and (post_ids or comment_ids):
        files = file_collector(post_ids, comment_ids)

    if dry_run:
        return {
            "posts_purged": len(post_ids),
            "comments_purged": len(comment_ids),
            "files_collected": files,
            "dry_run": True,
            "candidates": candidates,
        }

    # 实际删除
    if post_ids:
        db.session.execute(
            db.delete(Post).where(Post.id.in_(post_ids))
        )

    if comment_ids:
        # 先删除关联的 comment_likes 和 comment_mentions
        from campusshare.models.interaction import CommentLike
        from campusshare.models.comment import CommentMention

        db.session.execute(
            db.delete(CommentLike).where(CommentLike.comment_id.in_(comment_ids))
        )
        db.session.execute(
            db.delete(CommentMention).where(CommentMention.comment_id.in_(comment_ids))
        )
        db.session.execute(
            db.delete(Comment).where(Comment.id.in_(comment_ids))
        )

    db.session.commit()

    return {
        "posts_purged": len(post_ids),
        "comments_purged": len(comment_ids),
        "files_collected": files,
        "dry_run": False,
    }


# =====================================================
# 用户封禁 / 解封
# =====================================================

def ban_user(
    user_id: int,
    admin_id: int,
    reason: str = "",
    ip_address: Optional[str] = None,
) -> bool:
    """封禁用户。

    事务内完成：设置 ``status=banned`` + 封禁字段 + 写 AuditLog。
    不允许封禁管理员或系统虚拟账号。
    返回是否成功。
    """
    user = db.session.get(User, user_id)
    if user is None:
        return False

    # 管理员和系统账号不可封禁
    if user.role in (UserRole.site_admin, UserRole.tree_hole_admin):
        raise ValueError("不能封禁管理员账号")
    if user.student_no in ("25100099", "25100098"):
        raise ValueError("不能封禁系统虚拟账号")
    if user.status == UserStatus.banned:
        return False  # 已封禁，幂等返回

    user.status = UserStatus.banned
    user.banned_at = datetime.utcnow()
    user.banned_reason = (reason or "").strip()[:500]
    user.banned_by = admin_id

    create_audit_log(
        admin_id=admin_id,
        action=AuditAction.ban_user,
        target_type=AuditTargetType.user,
        target_id=user_id,
        details={
            "student_no": user.student_no,
            "nickname": user.nickname,
            "reason": reason or "",
        },
        ip_address=ip_address,
    )

    db.session.commit()
    return True


def unban_user(
    user_id: int,
    admin_id: int,
    ip_address: Optional[str] = None,
) -> bool:
    """解封用户。

    事务内完成：清除封禁状态 + 写 AuditLog。
    返回是否成功。
    """
    user = db.session.get(User, user_id)
    if user is None:
        return False
    if user.status != UserStatus.banned:
        return False  # 未封禁，幂等返回

    user.status = UserStatus.active
    user.banned_at = None
    user.banned_reason = ""
    user.banned_by = None

    create_audit_log(
        admin_id=admin_id,
        action=AuditAction.unban_user,
        target_type=AuditTargetType.user,
        target_id=user_id,
        details={
            "student_no": user.student_no,
            "nickname": user.nickname,
        },
        ip_address=ip_address,
    )

    db.session.commit()
    return True


def is_user_banned(user_id: Optional[int]) -> bool:
    """检查用户是否被封禁。"""
    if not user_id:
        return False
    user = db.session.get(User, user_id)
    if user is None:
        return False
    return user.status == UserStatus.banned


# =====================================================
# 举报结案事务（内容快照 + 软删除 + 审计日志）
# =====================================================

def resolve_report_with_audit(
    report_id: int,
    admin_id: int,
    resolution: str,
    admin_note: str = "",
    ip_address: Optional[str] = None,
) -> tuple[bool, Optional[dict]]:
    """原子完成举报处理：保存内容快照 + 软删除内容 + 写审计日志 + 更新举报状态。

    所有操作在同一事务中完成，任何步骤失败都会回滚。

    Args:
        report_id: 举报 ID
        admin_id: 处理管理员 ID
        resolution: ``"deleted"`` 或 ``"rejected"``
        admin_note: 管理员备注
        ip_address: 操作 IP

    返回 ``(是否成功, 处理后的举报 dict)``。
    """
    from campusshare.services.report_service import (
        _resolution_to_status,
        get_report_by_id,
    )
    from campusshare.services.user_service import is_admin

    if not is_admin(admin_id):
        raise PermissionError("只有管理员才能处理举报")

    if resolution not in ("deleted", "rejected"):
        raise ValueError("处理结果不正确")

    # 获取举报当前状态
    report = db.session.execute(
        select(Report).where(Report.id == report_id)
    ).scalar_one_or_none()

    if report is None:
        return False, None

    if report.status != ReportStatus.reviewing or report.handler_admin_id != admin_id:
        return False, get_report_by_id(report_id)

    # 保存内容快照（即使原内容被最终 purge，举报历史仍有效）
    snapshot_text = ""
    snapshot_author_no = ""
    if resolution == "deleted":
        if report.post_id is not None:
            post = db.session.get(Post, report.post_id)
            if post is not None:
                snapshot_text = f"【帖子】{post.title}\n\n{post.content[:500]}"
                author = db.session.get(User, post.user_id)
                if author:
                    snapshot_author_no = author.student_no
        elif report.comment_id is not None:
            comment = db.session.get(Comment, report.comment_id)
            if comment is not None:
                snapshot_text = f"【评论】{comment.content[:500]}"
                author = db.session.get(User, comment.user_id)
                if author:
                    snapshot_author_no = author.student_no

    # 更新举报状态 + 保存快照
    new_status = _resolution_to_status(resolution)
    report.status = new_status
    report.handler_admin_id = admin_id
    report.handled_at = datetime.utcnow()
    report.resolution = resolution
    report.admin_note = str(admin_note or "").strip()[:300]
    report.content_snapshot = snapshot_text
    report.snapshot_author_no = snapshot_author_no

    # 写审计日志
    audit_action = (
        AuditAction.resolve_report if resolution == "deleted"
        else AuditAction.dismiss_report
    )
    create_audit_log(
        admin_id=admin_id,
        action=audit_action,
        target_type=AuditTargetType.report,
        target_id=report_id,
        details={
            "resolution": resolution,
            "target_type": report.target_type_snapshot or ("post" if report.post_id else "comment"),
            "target_id": report.post_id or report.comment_id or report.target_id_snapshot,
            "admin_note": report.admin_note,
        },
        ip_address=ip_address,
    )

    # 软删除被举报内容（同一事务）
    if resolution == "deleted":
        if report.post_id is not None:
            post = db.session.get(Post, report.post_id)
            if post is not None and post.deleted_at is None:
                post.deleted_at = datetime.utcnow()
                post.deleted_by = admin_id
        elif report.comment_id is not None:
            comment_ids = _collect_subtree_ids(report.comment_id)
            now = datetime.utcnow()
            db.session.execute(
                db.update(Comment)
                .where(
                    Comment.id.in_(comment_ids),
                    Comment.deleted_at.is_(None),
                )
                .values(deleted_at=now, deleted_by=admin_id)
            )

    db.session.commit()
    return True, get_report_by_id(report_id)


# =====================================================
# 查询：列出已软删除内容（供管理员面板）
# =====================================================

def list_deleted_posts(limit: int = 50) -> list[dict]:
    """列出所有已软删除的帖子。"""
    rows = db.session.execute(
        select(Post.id, Post.title, Post.deleted_at, Post.deleted_by, Post.user_id)
        .where(Post.deleted_at.is_not(None))
        .order_by(Post.deleted_at.desc())
        .limit(limit)
    ).all()

    return [
        {
            "id": row.id,
            "title": row.title,
            "deleted_at": row.deleted_at.strftime("%Y-%m-%d %H:%M:%S") if row.deleted_at else "",
            "deleted_by": row.deleted_by,
            "user_id": row.user_id,
        }
        for row in rows
    ]


def list_deleted_comments(limit: int = 50) -> list[dict]:
    """列出所有已软删除的评论。"""
    rows = db.session.execute(
        select(Comment.id, Comment.post_id, Comment.deleted_at, Comment.deleted_by, Comment.user_id)
        .where(Comment.deleted_at.is_not(None))
        .order_by(Comment.deleted_at.desc())
        .limit(limit)
    ).all()

    return [
        {
            "id": row.id,
            "post_id": row.post_id,
            "deleted_at": row.deleted_at.strftime("%Y-%m-%d %H:%M:%S") if row.deleted_at else "",
            "deleted_by": row.deleted_by,
            "user_id": row.user_id,
        }
        for row in rows
    ]
