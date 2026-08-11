"""通知服务。

覆盖原 ``database.py`` 中的通知相关函数：
- 单条 / 批量创建通知
- 未读计数、按用户查询
- 标记已读（全部 / 按 type / 单条）

使用 SQLAlchemy 2.0 风格查询（``db.session.execute(select(...))``），
所有函数返回 dict 或基础类型以兼容旧 ``row_to_dict()`` 调用链。

注意：
- 模型 ``Notification.type`` 列对应旧代码的 ``notification_type`` 参数。
- ``User`` 表的昵称列已由 ``username`` 重命名为 ``nickname``；返回的 dict
  中以 ``actor_name`` 字段提供触发者昵称，与旧查询字段名保持一致。
- 自我通知（``recipient_id == actor_id``）一律跳过。
"""

from __future__ import annotations

from typing import Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from campusshare.extensions import db
from campusshare.models.notification import Notification
from campusshare.models.users import User
from campusshare.models.post import Post
from campusshare.services import model_to_dict


# =====================================================
# 创建
# =====================================================

def create_notification(
    recipient_id: int,
    actor_id: Optional[int],
    notification_type: str,
    message: str,
    post_id: Optional[int] = None,
    comment_id: Optional[int] = None,
) -> Optional[int]:
    """创建一条通知；自我通知被忽略。

    参数 ``notification_type`` 对应模型的 ``type`` 列。
    成功返回新通知 id，否则返回 None（接收者不存在 / 空消息 / 自我通知）。
    """
    if not recipient_id or int(recipient_id) == int(actor_id or 0):
        return None

    message = str(message or "").strip()
    if not message:
        return None

    # 校验接收者存在（与旧实现一致）
    recipient = db.session.get(User, recipient_id)
    if recipient is None:
        return None

    notif = Notification(
        recipient_id=int(recipient_id),
        actor_id=actor_id,
        type=str(notification_type or "system"),
        post_id=post_id,
        comment_id=comment_id,
        message=message[:240],
    )
    db.session.add(notif)
    db.session.commit()
    return notif.id


def create_notifications(notification_items: Iterable[dict]) -> int:
    """批量创建通知，返回实际写入的行数。

    每个 item 是一个 mapping，字段与 :func:`create_notification` 一致：
    ``recipient_id`` / ``actor_id`` / ``notification_type`` / ``message``
    / ``post_id`` / ``comment_id``。

    - 自我通知（``recipient_id == actor_id``）跳过。
    - 空消息跳过。
    - 写入前会批量校验 ``recipient_id`` 是否存在，不存在者跳过。
    """
    prepared: list[dict] = []
    for item in notification_items or []:
        recipient_id = item.get("recipient_id")
        actor_id = item.get("actor_id")
        message = str(item.get("message") or "").strip()
        if not recipient_id or int(recipient_id) == int(actor_id or 0) or not message:
            continue
        prepared.append({
            "recipient_id": int(recipient_id),
            "actor_id": actor_id,
            "type": str(item.get("notification_type") or "system"),
            "post_id": item.get("post_id"),
            "comment_id": item.get("comment_id"),
            "message": message[:240],
        })

    if not prepared:
        return 0

    # 批量校验 recipient_id 存在
    recipient_ids = sorted({row["recipient_id"] for row in prepared})
    valid_ids = set(
        db.session.execute(
            select(User.id).where(User.id.in_(recipient_ids))
        ).scalars().all()
    )
    rows = [row for row in prepared if row["recipient_id"] in valid_ids]
    if not rows:
        return 0

    db.session.execute(db.insert(Notification), rows)
    db.session.commit()
    return len(rows)


# =====================================================
# 查询
# =====================================================

def get_unread_notification_count(user_id: int) -> int:
    """返回当前用户的未读通知数。"""
    if not user_id:
        return 0

    count = db.session.execute(
        select(func.count())
        .select_from(Notification)
        .where(
            Notification.recipient_id == user_id,
            Notification.is_read.is_(False),
        )
    ).scalar()
    return count or 0


def get_notifications_by_user(user_id: int, limit: int = 50) -> list[dict]:
    """查询某用户的通知列表，按创建时间倒序。

    返回的每个 dict 在模型字段之外附带：
    - ``actor_name``：触发者昵称（对应旧 ``actors.username`` 字段）
    - ``post_title``：关联帖子标题（无则为空字符串）
    """
    if not user_id:
        return []

    stmt = (
        select(Notification)
        .options(
            joinedload(Notification.actor),
            joinedload(Notification.post),
        )
        .where(Notification.recipient_id == user_id)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(int(limit))
    )
    notifications = db.session.execute(stmt).scalars().all()

    result: list[dict] = []
    for n in notifications:
        d = model_to_dict(n)
        d["actor_name"] = n.actor.nickname if n.actor is not None else ""
        d["post_title"] = n.post.title if n.post is not None else ""
        result.append(d)
    return result


# =====================================================
# 标记已读
# =====================================================

def mark_notifications_read(
    user_id: int,
    types: Optional[Iterable[str]] = None,
) -> int:
    """把当前用户的通知标记为已读，返回受影响行数。

    - ``types`` 为 None / 空 → 全部已读。
    - ``types`` 非空可迭代 → 仅标记该 type 集合范围内的未读通知。
    """
    if not user_id:
        return 0

    if types:
        type_list = [str(t) for t in types if str(t).strip()]
        if not type_list:
            return 0
        result = db.session.execute(
            db.update(Notification)
            .where(
                Notification.recipient_id == user_id,
                Notification.is_read.is_(False),
                Notification.type.in_(type_list),
            )
            .values(is_read=True)
        )
    else:
        result = db.session.execute(
            db.update(Notification)
            .where(Notification.recipient_id == user_id)
            .values(is_read=True)
        )
    db.session.commit()
    return result.rowcount or 0


def mark_one_notification_read(user_id: int, notif_id: int) -> bool:
    """单条标记已读。

    仅更新 ``recipient_id`` 匹配的那一条，防止越权改他人通知。
    返回 True 表示找到并已置为已读；False 表示该通知不存在或不属于该用户。
    """
    if not user_id or not notif_id:
        return False

    existing = db.session.execute(
        select(Notification.id).where(
            Notification.id == notif_id,
            Notification.recipient_id == user_id,
        )
    ).first()
    if existing is None:
        return False

    db.session.execute(
        db.update(Notification)
        .where(
            Notification.id == notif_id,
            Notification.recipient_id == user_id,
        )
        .values(is_read=True)
    )
    db.session.commit()
    return True
