"""通知发送工具。

依赖 session（取 actor_id / 昵称），所以必须在 Flask 请求上下文里调用。
"""

from flask import session

import database as db

from .time_text import row_to_dict


def notification_actor_name():
    return session.get("nickname") or "有人"


def notify_post_owner(post_id, notification_type, message, actor_id=None, comment_id=None):
    post = row_to_dict(db.get_post_by_id(post_id))

    if not post:
        return

    db.create_notification(
        recipient_id=post.get("user_id"),
        actor_id=actor_id or session.get("user_id"),
        notification_type=notification_type,
        message=message,
        post_id=post_id,
        comment_id=comment_id,
    )


def notify_comment_owner(target_comment_id, notification_type, message, actor_id=None, related_comment_id=None):
    """通知某条评论的作者。

    target_comment_id 用来找到被通知的人；related_comment_id 用来记录本次新产生的评论。
    例如“回复评论”时，目标评论是被回复的父评论，关联评论是刚刚发布的新回复。
    """

    comment = row_to_dict(db.get_comment_by_id(target_comment_id))

    if not comment:
        return

    db.create_notification(
        recipient_id=comment.get("user_id"),
        actor_id=actor_id or session.get("user_id"),
        notification_type=notification_type,
        message=message,
        post_id=comment.get("post_id"),
        comment_id=related_comment_id or target_comment_id,
    )


def notify_admins(notification_type, message, actor_id=None, exclude_user_ids=None, post_id=None, comment_id=None):
    """给所有管理员发送站内通知，用于举报待处理和并发处理提醒。"""

    excluded = {int(user_id) for user_id in (exclude_user_ids or []) if user_id}
    actor = actor_id or session.get("user_id")

    db.create_notifications([
        {
            "recipient_id": admin_id,
            "actor_id": actor,
            "notification_type": notification_type,
            "message": message,
            "post_id": post_id,
            "comment_id": comment_id,
        }
        for admin_id in db.get_admin_user_ids()
        if int(admin_id) not in excluded
    ])


def notify_tree_hole_admins(notification_type, message, actor_id=None, exclude_user_ids=None):
    """给所有树洞管理员发送待审核通知。"""

    excluded = {int(user_id) for user_id in (exclude_user_ids or []) if user_id}
    actor = actor_id or session.get("user_id")

    db.create_notifications([
        {
            "recipient_id": admin_id,
            "actor_id": actor,
            "notification_type": notification_type,
            "message": message,
        }
        for admin_id in db.get_tree_hole_admin_user_ids()
        if int(admin_id) not in excluded
    ])
