"""专题（标签）置顶服务。

覆盖原 ``database.py`` 中的专题置顶相关函数：
- 查询帖子的置顶标签列表
- 按标签获取置顶帖子列表（带作者昵称、点赞数、评论数）
- 获取所有专题置顶记录（带帖子标题、作者昵称、置顶人昵称）
- 设置/取消专题置顶（需管理员权限 + 标签有效性校验）

使用 SQLAlchemy 2.0 ORM 操作 ``topic_pins`` 表，返回 dict 以兼容旧调用链。
返回 dict 中用户昵称字段名为 ``username``（兼容旧模板 ``users.nickname AS username``）。
"""

from __future__ import annotations

from sqlalchemy import func, select, desc
from sqlalchemy.orm import aliased

from campusshare.extensions import db
from campusshare.models.post import Post, TopicPin
from campusshare.models.users import User
from campusshare.models.interaction import PostLike
from campusshare.models.comment import Comment
from campusshare.services import model_to_dict
from campusshare.services.user_service import is_admin


# =====================================================
# 查询
# =====================================================

def get_topic_pins_for_post(post_id: int) -> list[str]:
    """获取帖子的专题置顶标签列表。

    返回按置顶时间倒序排列的标签字符串列表。
    """
    rows = db.session.execute(
        select(TopicPin.tag)
        .where(TopicPin.post_id == post_id)
        .order_by(desc(TopicPin.created_at), desc(TopicPin.id))
    ).scalars().all()
    return list(rows)


def get_pinned_posts_by_tag(tag: str, limit: int = 3) -> list[dict]:
    """获取指定标签下的置顶帖子列表。

    每条记录包含帖子基础信息、作者昵称（``username``）、
    点赞数（``like_count``）、评论数（``comment_count``）、
    以及置顶时间（``topic_pinned_at``）。

    字段命名与旧 ``database.py`` 的 raw SQL 别名保持一致：
    - ``tags`` 列同时映射为 ``tag``（旧模板读取 ``post["tag"]``）
    - ``users.nickname`` 映射为 ``username``
    """
    like_count_sub = (
        select(func.count(PostLike.id))
        .where(PostLike.post_id == Post.id)
        .scalar_subquery()
    )
    comment_count_sub = (
        select(func.count(Comment.id))
        .where(Comment.post_id == Post.id)
        .scalar_subquery()
    )

    stmt = (
        select(
            Post,
            User,
            TopicPin.created_at.label("topic_pinned_at"),
            like_count_sub.label("like_count"),
            comment_count_sub.label("comment_count"),
        )
        .join(TopicPin, TopicPin.post_id == Post.id)
        .join(User, Post.user_id == User.id)
        .where(TopicPin.tag == tag, Post.deleted_at.is_(None))
        .order_by(desc(TopicPin.created_at), desc(Post.id))
        .limit(limit)
    )
    rows = db.session.execute(stmt).all()

    result: list[dict] = []
    for post, author, topic_pinned_at, like_count, comment_count in rows:
        d = model_to_dict(post)
        # 旧字段别名：tags -> tag, nickname -> username
        d["tag"] = post.tags
        d["user_id"] = author.id
        d["username"] = author.nickname
        d["avatar"] = author.avatar
        d["topic_pinned_at"] = topic_pinned_at
        d["like_count"] = like_count
        d["comment_count"] = comment_count
        result.append(d)
    return result


def get_all_topic_pins(limit: int = 50) -> list[dict]:
    """获取所有专题置顶记录。

    每条记录包含：
    - ``tag`` / ``post_id`` / ``pinned_at`` — 来自 topic_pins
    - ``title`` / ``user_id`` — 来自 posts
    - ``username`` — 帖子作者昵称（``users.nickname AS username``）
    - ``pinned_by_name`` — 置顶操作人昵称（``admins.nickname AS pinned_by_name``）
    """
    Admin = aliased(User)

    stmt = (
        select(
            TopicPin.tag,
            TopicPin.post_id,
            TopicPin.created_at.label("pinned_at"),
            Post.title,
            Post.user_id,
            User.nickname.label("username"),
            Admin.nickname.label("pinned_by_name"),
        )
        .select_from(TopicPin)
        .join(Post, TopicPin.post_id == Post.id)
        .join(User, Post.user_id == User.id)
        .join(Admin, TopicPin.pinned_by == Admin.id)
        .order_by(desc(TopicPin.created_at), desc(TopicPin.id))
        .limit(limit)
    )
    rows = db.session.execute(stmt).all()
    return [dict(row._mapping) for row in rows]


# =====================================================
# 设置 / 取消置顶
# =====================================================

def set_topic_pin(post_id: int, tag: str, admin_id: int, pinned: bool) -> None:
    """设置或取消专题置顶。

    校验规则：
    1. ``admin_id`` 必须为站点管理员（委托 ``user_service.is_admin``）。
    2. 帖子必须存在。
    3. ``tag`` 必须在帖子的 ``tags`` 字段中（以 ``、`` 分隔）。

    ``pinned=True`` 时执行插入（已存在则忽略），
    ``pinned=False`` 时执行删除。
    """
    if not is_admin(admin_id):
        raise PermissionError("只有管理员才能设置专题置顶")

    tag = str(tag or "").strip()

    post = db.session.get(Post, post_id)
    if post is None:
        raise ValueError("帖子不存在")

    post_tags = [
        item.strip()
        for item in str(post.tags or "").split("、")
        if item.strip()
    ]
    if tag not in post_tags:
        raise ValueError("只能在帖子已有专题中置顶")

    if pinned:
        existing = db.session.execute(
            select(TopicPin.id).where(
                TopicPin.tag == tag,
                TopicPin.post_id == post_id,
            )
        ).first()
        if existing is None:
            db.session.add(
                TopicPin(tag=tag, post_id=post_id, pinned_by=admin_id)
            )
    else:
        db.session.execute(
            db.delete(TopicPin).where(
                TopicPin.tag == tag,
                TopicPin.post_id == post_id,
            )
        )

    db.session.commit()
