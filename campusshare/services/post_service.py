"""帖子服务。

覆盖原 ``database.py`` 中的帖子相关函数：
- 帖子 CRUD（创建、编辑、查询、软删除）
- 帖子列表与分页（含标签筛选、关键词搜索、热度排序）
- 浏览计数
- 个人主页置顶
- 专题（标签）置顶

使用 SQLAlchemy ORM 操作 ``posts`` 表，返回 dict 以兼容旧调用链。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import func, select, and_, or_, desc, asc, literal_column

from campusshare.extensions import db
from campusshare.models.post import Post, PostView, TopicPin
from campusshare.models.comment import Comment, CommentVisibility
from campusshare.models.users import User
from campusshare.models.poll import Poll
from campusshare.services import model_to_dict
from campusshare.services.like_service import get_post_like_count


# =====================================================
# 常量
# =====================================================

DEFAULT_POST_TAG = "校园生活"
ANONYMOUS_TAG = "匿名树洞"


# =====================================================
# 内部 helper
# =====================================================

def _json_list(values) -> str:
    """将值列表序列化为 JSON 字符串。"""
    if values is None:
        values = []
    elif isinstance(values, str):
        values = [values]
    return json.dumps(
        [str(v).strip() for v in values if str(v).strip()],
        ensure_ascii=False,
    )


def normalize_post_attachment(attachment) -> dict:
    """规范化附件数据。"""
    if not attachment:
        return {
            "path": "",
            "filename": "",
            "size": 0,
            "uploaded_at": None,
            "expires_at": None,
        }
    return {
        "path": str(attachment.get("path") or attachment.get("attachment_path") or "").strip(),
        "filename": str(attachment.get("filename") or attachment.get("attachment_filename") or "").strip(),
        "size": int(attachment.get("size") or attachment.get("attachment_size") or 0),
        "uploaded_at": attachment.get("uploaded_at") or attachment.get("attachment_uploaded_at"),
        "expires_at": attachment.get("expires_at") or attachment.get("attachment_expires_at"),
    }


def _post_to_dict(
    post: Post,
    author: Optional[User] = None,
    like_count: int = 0,
    comment_count: int = 0,
    has_poll: bool = False,
) -> dict:
    """将 Post 模型转为 dict，附加联表字段和旧字段别名。

    旧 blueprints 使用的字段名：
    - ``tag`` → 来自 ``tags`` 列（旧代码用 ``posts.tags AS tag``）
    - ``username`` → 来自 ``users.nickname``（旧列名 username）
    - ``user_id`` / ``avatar`` / ``student_no`` → 来自 JOIN users
    - ``like_count`` / ``comment_count`` / ``has_poll`` → 子查询计算
    """
    d = model_to_dict(post)
    if d is None:
        return None

    # 旧字段别名
    d["tag"] = post.tags

    if author:
        d["user_id"] = author.id
        d["username"] = author.nickname
        d["student_no"] = author.student_no
        d["avatar"] = author.avatar

    d["like_count"] = like_count
    d["comment_count"] = comment_count
    d["has_poll"] = has_poll

    return d


def _build_post_query(
    tag: Optional[str] = None,
    keyword: Optional[str] = None,
    search_scope: str = "all",
):
    """构建帖子查询的 WHERE 条件。

    返回 SQLAlchemy ``whereclause`` 列表。
    """
    conditions = [Post.deleted_at.is_(None)]

    if tag:
        conditions.append(Post.tags.like(f"%{tag}%"))
    else:
        # 树洞贴只在显式指定 tag=匿名树洞 时可见
        conditions.append(~Post.tags.like(f"%{ANONYMOUS_TAG}%"))

    if keyword:
        pattern = f"%{keyword}%"
        if search_scope == "title":
            conditions.append(Post.title.like(pattern))
        elif search_scope == "content":
            conditions.append(Post.content.like(pattern))
        elif search_scope == "author":
            conditions.append(User.nickname.like(pattern))
        else:
            conditions.append(
                or_(
                    Post.title.like(pattern),
                    Post.content.like(pattern),
                    User.nickname.like(pattern),
                )
            )

    return conditions


def _get_like_count_subquery():
    """帖子点赞数子查询。"""
    from campusshare.models.interaction import PostLike
    return (
        select(func.count(PostLike.id))
        .where(PostLike.post_id == Post.id)
        .scalar_subquery()
    )


def _get_comment_count_subquery():
    """评论数子查询（仅统计公开且未软删除的评论）。

    私密评论不计入，避免向无权用户泄露存在性。
    """
    from campusshare.models.comment import CommentVisibility

    return (
        select(func.count(Comment.id))
        .where(
            Comment.post_id == Post.id,
            Comment.deleted_at.is_(None),
            Comment.visibility == CommentVisibility.public,
        )
        .scalar_subquery()
    )


def _get_has_poll_subquery():
    """是否有投票子查询。"""
    return (
        select(func.count(Poll.id))
        .where(Poll.post_id == Post.id)
        .scalar_subquery()
    )


# =====================================================
# 帖子 CRUD
# =====================================================

def create_post(
    user_id: int,
    title: str,
    content: str,
    tag: Optional[str] = None,
    tags: Optional[list] = None,
    images: Optional[list] = None,
    attachment: Optional[dict] = None,
) -> int:
    """创建帖子；返回新帖子 ID。

    不变量：tags 含「匿名树洞」时，user_id 必须是树洞君系统账号。
    """
    from campusshare.services.user_service import (
        get_user_by_id,
        TREE_HOLE_SYSTEM_STUDENT_NO,
    )

    author = get_user_by_id(user_id)
    if author is None:
        raise ValueError("登录状态已失效，请重新登录")

    # 匿名树洞不变量检查
    _candidate_tags = list(tags) if tags else ([tag] if tag else [])
    if any(str(t).strip() == ANONYMOUS_TAG for t in _candidate_tags):
        if author.get("student_no") != TREE_HOLE_SYSTEM_STUDENT_NO:
            raise ValueError("匿名树洞标签只能由树洞君代发的投稿使用")

    title = title.strip()
    content = content.strip()

    if not title:
        raise ValueError("标题不能为空")
    if not content:
        raise ValueError("内容不能为空")

    if tags:
        tag_text = "、".join(str(t).strip() for t in tags if str(t).strip())
    else:
        tag_text = str(tag or DEFAULT_POST_TAG).strip()

    if not tag_text:
        tag_text = DEFAULT_POST_TAG

    attachment_data = normalize_post_attachment(attachment)

    post = Post(
        user_id=user_id,
        title=title,
        content=content,
        tags=tag_text,
        images=_json_list(images),
        attachment_path=attachment_data["path"],
        attachment_filename=attachment_data["filename"],
        attachment_size=attachment_data["size"],
        attachment_uploaded_at=attachment_data["uploaded_at"],
        attachment_expires_at=attachment_data["expires_at"],
    )
    db.session.add(post)
    db.session.commit()
    return post.id


def update_post(
    post_id: int,
    user_id: int,
    title: str,
    content: str,
    tags: Optional[list],
    images: Optional[list],
) -> bool:
    """作者编辑自己的帖子。强制 WHERE id=? AND user_id=? 鉴权。"""

    if not user_id or not post_id:
        return False

    title = (title or "").strip()
    content = (content or "").strip()

    if not title:
        raise ValueError("标题不能为空")
    if not content:
        raise ValueError("内容不能为空")

    cleaned_tags = [str(t).strip() for t in (tags or []) if str(t).strip()]
    if any(t == ANONYMOUS_TAG for t in cleaned_tags):
        raise ValueError("匿名树洞标签只能由树洞君代发的投稿使用")
    if not cleaned_tags:
        cleaned_tags = [DEFAULT_POST_TAG]

    tag_text = "、".join(cleaned_tags)

    result = db.session.execute(
        db.update(Post)
        .where(Post.id == post_id, Post.user_id == user_id)
        .values(
            title=title,
            content=content,
            tags=tag_text,
            images=_json_list(images),
            edited_at=datetime.utcnow(),
        )
    )
    db.session.commit()
    return result.rowcount > 0


def get_post_by_id(post_id: int) -> Optional[dict]:
    """获取帖子详情（含作者信息、点赞数、评论数）。"""
    stmt = (
        select(Post, User)
        .join(User, Post.user_id == User.id)
        .where(Post.id == post_id, Post.deleted_at.is_(None))
    )
    row = db.session.execute(stmt).first()
    if row is None:
        return None

    post, author = row

    like_count = get_post_like_count(post_id)
    comment_count = db.session.execute(
        select(func.count(Comment.id)).where(
            Comment.post_id == post_id,
            Comment.deleted_at.is_(None),
            Comment.visibility == CommentVisibility.public,
        )
    ).scalar() or 0

    has_poll = db.session.execute(
        select(func.count(Poll.id)).where(Poll.post_id == post_id)
    ).scalar() or 0

    d = _post_to_dict(post, author, like_count, comment_count, bool(has_poll))
    # 旧代码还返回 signature（已迁移到 user_profiles）
    d["signature"] = ""
    return d


def increment_post_view_count(post_id: int) -> None:
    """浏览数 +1，并记录浏览日志。"""
    result = db.session.execute(
        db.update(Post)
        .where(Post.id == post_id)
        .values(view_count=Post.view_count + 1)
    )
    if result.rowcount:
        view = PostView(post_id=post_id, user_id=None)
        db.session.add(view)
    db.session.commit()


def delete_post(post_id: int, deleted_by: Optional[int] = None) -> None:
    """软删除帖子及其关联数据。

    新模型支持软删除（deleted_at / deleted_by），
    关联数据（评论、点赞等）通过外键 CASCADE 自动处理。

    ``deleted_by`` 为管理员 ID 时走审计日志流程；
    为 None 时表示用户自行删除（不写审计日志）。
    """
    if deleted_by is not None:
        from campusshare.services.moderation_service import soft_delete_post
        soft_delete_post(post_id, deleted_by)
        return

    post = db.session.get(Post, post_id)
    if post is None:
        return

    post.deleted_at = datetime.utcnow()
    db.session.commit()


def restore_post(post_id: int, restored_by: int) -> bool:
    """恢复软删除的帖子（管理员操作）。"""
    from campusshare.services.moderation_service import restore_post as _restore
    return _restore(post_id, restored_by)


# =====================================================
# 帖子列表 & 分页
# =====================================================

def get_posts_page(
    tag: Optional[str] = None,
    keyword: Optional[str] = None,
    limit: int = 20,
    offset: int = 0,
    search_scope: str = "all",
    sort_order: str = "latest",
) -> list[dict]:
    """按数据库分页获取帖子。"""
    limit = max(int(limit), 1)
    offset = max(int(offset), 0)

    conditions = _build_post_query(tag, keyword, search_scope)

    like_count_sub = _get_like_count_subquery()
    comment_count_sub = _get_comment_count_subquery()
    has_poll_sub = _get_has_poll_subquery()

    stmt = (
        select(Post, User, like_count_sub.label("like_count"),
               comment_count_sub.label("comment_count"),
               has_poll_sub.label("has_poll"))
        .join(User, Post.user_id == User.id)
        .where(*conditions)
    )

    if sort_order == "hot":
        # 热度排序：view_count*0.2 + comment_count*0.3 + like_count*0.5
        hot_score = (
            Post.view_count * 0.2
            + comment_count_sub * 0.3
            + like_count_sub * 0.5
        )
        stmt = stmt.order_by(desc(hot_score), desc(Post.created_at), desc(Post.id))
    else:
        stmt = stmt.order_by(desc(Post.created_at), desc(Post.id))

    stmt = stmt.limit(limit).offset(offset)
    rows = db.session.execute(stmt).all()

    return [
        _post_to_dict(post, author, like_count, comment_count, bool(has_poll))
        for post, author, like_count, comment_count, has_poll in rows
    ]


def get_all_posts(
    tag: Optional[str] = None,
    keyword: Optional[str] = None,
    search_scope: str = "all",
    sort_order: str = "latest",
) -> list[dict]:
    """获取所有匹配帖子（不分页）。"""
    return get_posts_page(
        tag=tag, keyword=keyword, limit=100000, offset=0,
        search_scope=search_scope, sort_order=sort_order,
    )


def get_all_posts_with_stats() -> list[dict]:
    """兼容队友版接口：返回带统计数据的帖子列表。"""
    return get_all_posts()


def count_posts(
    tag: Optional[str] = None,
    keyword: Optional[str] = None,
    search_scope: str = "all",
) -> int:
    """统计匹配帖子总数。"""
    conditions = _build_post_query(tag, keyword, search_scope)
    count = db.session.execute(
        select(func.count(Post.id))
        .join(User, Post.user_id == User.id)
        .where(*conditions)
    ).scalar()
    return count or 0


# =====================================================
# 用户帖子 & 个人主页置顶
# =====================================================

def get_posts_by_user(user_id: int) -> list[dict]:
    """获取用户发布的帖子列表（含点赞数、评论数）。"""
    like_count_sub = _get_like_count_subquery()
    comment_count_sub = _get_comment_count_subquery()

    stmt = (
        select(Post, like_count_sub.label("like_count"),
               comment_count_sub.label("comment_count"))
        .where(Post.user_id == user_id, Post.deleted_at.is_(None))
        .order_by(
            desc(Post.profile_pinned),
            desc(Post.profile_pinned_at),
            desc(Post.created_at),
            desc(Post.id),
        )
    )
    rows = db.session.execute(stmt).all()

    return [
        _post_to_dict(post, None, like_count, comment_count)
        for post, like_count, comment_count in rows
    ]


def set_profile_pin(
    post_id: int,
    user_id: int,
    pinned: bool,
    max_pins: int = 3,
) -> None:
    """设置/取消个人主页置顶。"""
    post = db.session.get(Post, post_id)
    if post is None:
        raise ValueError("帖子不存在")

    if post.user_id != user_id:
        raise PermissionError("只能置顶自己发布的帖子")

    if pinned:
        pinned_count = db.session.execute(
            select(func.count(Post.id)).where(
                Post.user_id == user_id,
                Post.profile_pinned == True,  # noqa: E712
                Post.id != post_id,
            )
        ).scalar() or 0

        if pinned_count >= max_pins:
            raise ValueError(f"个人主页最多置顶 {max_pins} 篇帖子")

        post.profile_pinned = True
        post.profile_pinned_at = datetime.utcnow()
    else:
        post.profile_pinned = False
        post.profile_pinned_at = None

    db.session.commit()


# =====================================================
# 专题（标签）置顶
# =====================================================

def get_topic_pins_for_post(post_id: int) -> list[str]:
    """获取帖子的专题置顶标签列表。"""
    rows = db.session.execute(
        select(TopicPin.tag)
        .where(TopicPin.post_id == post_id)
        .order_by(desc(TopicPin.created_at), desc(TopicPin.id))
    ).scalars().all()
    return list(rows)


def get_pinned_posts_by_tag(tag: str, limit: int = 3) -> list[dict]:
    """获取指定标签下的置顶帖子。"""
    like_count_sub = _get_like_count_subquery()
    comment_count_sub = _get_comment_count_subquery()

    stmt = (
        select(Post, User, TopicPin.created_at.label("topic_pinned_at"),
               like_count_sub.label("like_count"),
               comment_count_sub.label("comment_count"))
        .join(TopicPin, TopicPin.post_id == Post.id)
        .join(User, Post.user_id == User.id)
        .where(TopicPin.tag == tag, Post.deleted_at.is_(None))
        .order_by(desc(TopicPin.created_at), desc(Post.id))
        .limit(limit)
    )
    rows = db.session.execute(stmt).all()

    result = []
    for post, author, topic_pinned_at, like_count, comment_count in rows:
        d = _post_to_dict(post, author, like_count, comment_count)
        d["topic_pinned_at"] = topic_pinned_at
        result.append(d)
    return result


def get_all_topic_pins(limit: int = 50) -> list[dict]:
    """获取所有专题置顶记录。"""
    stmt = (
        select(TopicPin.tag, TopicPin.post_id, Post.title,
               TopicPin.created_at.label("pinned_at"))
        .join(Post, TopicPin.post_id == Post.id)
        .order_by(desc(TopicPin.created_at))
        .limit(limit)
    )
    rows = db.session.execute(stmt).all()

    return [
        {
            "tag": row.tag,
            "post_id": row.post_id,
            "title": row.title,
            "pinned_at": row.pinned_at,
        }
        for row in rows
    ]


# =====================================================
# 用户资料
# =====================================================

def get_user_profile(user_id: int) -> Optional[dict]:
    """获取用户资料（含帖子数、粉丝数、关注数、总点赞数）。"""
    from campusshare.services.like_service import get_user_total_likes
    from campusshare.models.interaction import Follow
    from campusshare.models.user_profile import UserProfile

    user = db.session.get(User, user_id)
    if user is None:
        return None

    post_count = db.session.execute(
        select(func.count(Post.id)).where(
            Post.user_id == user_id, Post.deleted_at.is_(None),
        )
    ).scalar() or 0

    fan_count = db.session.execute(
        select(func.count(Follow.id)).where(Follow.following_id == user_id)
    ).scalar() or 0

    following_count = db.session.execute(
        select(func.count(Follow.id)).where(Follow.follower_id == user_id)
    ).scalar() or 0

    total_likes = get_user_total_likes(user_id)

    profile = db.session.execute(
        select(UserProfile).where(UserProfile.user_id == user_id)
    ).scalar_one_or_none()

    d = model_to_dict(user)
    d["username"] = user.nickname
    d["signature"] = profile.signature if profile else ""
    d["post_count"] = post_count
    d["fan_count"] = fan_count
    d["following_count"] = following_count
    d["total_likes"] = total_likes
    return d


def get_anonymous_post_ids(post_ids: list[int]) -> set[int]:
    """从给定帖子 ID 列表中筛出匿名树洞帖的 ID 集合。

    供 AI 上下文脱敏使用：批量查询帖子标签，返回含 ``匿名树洞`` 标签的帖子 ID。
    """
    if not post_ids:
        return set()

    rows = db.session.execute(
        select(Post.id, Post.tags).where(
            Post.id.in_(post_ids), Post.deleted_at.is_(None),
        )
    ).all()

    from app_utils.tags import split_post_tags

    result: set[int] = set()
    for row in rows:
        r = dict(row._mapping)
        if ANONYMOUS_TAG in split_post_tags(r["tags"] or ""):
            result.add(r["id"])
    return result


# =====================================================
# 种子脚本 / 统计辅助
# =====================================================

def get_post_id_by_title(title: str) -> Optional[int]:
    """按精确标题查帖子 ID，不存在返回 None。

    供种子脚本做幂等去重：同标题已存在则跳过。
    不排除软删除的帖子——种子脚本需要检测所有历史标题。
    """
    post_id = db.session.execute(
        select(Post.id).where(Post.title == title).limit(1)
    ).scalar_one_or_none()
    return post_id


def set_view_count_by_title_prefix(prefix: str, view_count: int) -> int:
    """按标题前缀批量设置浏览量，返回受影响行数。

    供种子脚本人为加浏览量，让首页热门栏差异化。
    """
    result = db.session.execute(
        db.update(Post)
        .where(Post.title.like(f"{prefix}%"))
        .values(view_count=int(view_count))
    )
    db.session.commit()
    return result.rowcount


def get_post_tag_distribution() -> list[dict]:
    """返回帖子标签分布（按 tags 字段分组计数）。

    供种子脚本统计各专题帖子数。
    """
    rows = db.session.execute(
        select(Post.tags, func.count(Post.id).label("count"))
        .group_by(Post.tags)
        .order_by(Post.tags)
    ).all()
    return [{"tags": row.tags, "count": row.count} for row in rows]


def count_all_posts() -> int:
    """统计帖子总数（含软删除），供种子脚本汇总报告。"""
    count = db.session.execute(
        select(func.count(Post.id))
    ).scalar()
    return count or 0


def get_distinct_post_tags() -> list[str]:
    """返回所有不同的 tags 字段值列表。"""
    rows = db.session.execute(
        select(Post.tags).distinct()
    ).scalars().all()
    return list(rows)
