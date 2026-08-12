"""点赞服务。

将原多态 ``likes`` 表（``target_type`` + ``target_id``）拆分为：
- ``post_likes``：帖子点赞，带真实外键到 ``posts.id``。
- ``comment_likes``：评论点赞，带真实外键到 ``comments.id``。

对外保留 ``target_type`` 参数以兼容旧调用方（blueprints 中
``db.toggle_like(user_id, "post", post_id)`` 等调用不变），
内部根据 ``target_type`` 路由到对应表。
"""

from __future__ import annotations

from typing import Optional, Set

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from campusshare.extensions import db
from campusshare.models.interaction import PostLike, CommentLike


# =====================================================
# 内部路由 helper
# =====================================================

def _resolve_target(target_type: str, target_id: int):
    """根据 target_type 返回对应的 Model 类和 FK 列名。

    返回 (Model, fk_column) 或 None（target_type 非法时）。
    """
    if target_type == "post":
        return PostLike, "post_id"
    if target_type == "comment":
        return CommentLike, "comment_id"
    return None, None


# =====================================================
# 公开接口（兼容旧 database.py 签名）
# =====================================================

def toggle_like(user_id: int, target_type: str, target_id: int) -> str:
    """切换点赞状态；返回 ``"liked"`` 或 ``"unliked"``。

    ``target_type`` 仅支持 ``"post"`` / ``"comment"``。

    评论点赞前会检查可见性：看不到的评论不允许点赞（defense-in-depth，
    蓝图层已先行检查）。
    """
    model_cls, fk_col = _resolve_target(target_type, target_id)
    if model_cls is None:
        raise ValueError("target_type 仅支持 post 或 comment")

    # 评论可见性校验（defense-in-depth）
    if target_type == "comment":
        from campusshare.policies.comment_visibility import can_interact_with_comment
        if not can_interact_with_comment(target_id, user_id):
            raise ValueError("评论不存在")

    existing = db.session.execute(
        db.select(model_cls).where(
            getattr(model_cls, fk_col) == target_id,
            model_cls.user_id == user_id,
        )
    ).scalar_one_or_none()

    if existing:
        db.session.delete(existing)
        db.session.commit()
        return "unliked"

    new_like = model_cls(**{fk_col: target_id, "user_id": user_id})
    db.session.add(new_like)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        # 并发情况下可能已被插入，视为已点赞
        return "liked"
    return "liked"


def get_like_count(target_type: str, target_id: int) -> int:
    """获取点赞数。"""
    model_cls, fk_col = _resolve_target(target_type, target_id)
    if model_cls is None:
        return 0

    from sqlalchemy import func

    count = db.session.execute(
        db.select(func.count()).select_from(model_cls).where(
            getattr(model_cls, fk_col) == target_id,
        )
    ).scalar()
    return count or 0


def is_liked(user_id: Optional[int], target_type: str, target_id: int) -> bool:
    """判断当前用户是否已点赞。"""
    if not user_id:
        return False

    model_cls, fk_col = _resolve_target(target_type, target_id)
    if model_cls is None:
        return False

    existing = db.session.execute(
        db.select(model_cls.id).where(
            getattr(model_cls, fk_col) == target_id,
            model_cls.user_id == user_id,
        )
    ).first()
    return existing is not None


def get_liked_comment_ids(user_id: Optional[int], comment_ids: list) -> Set[int]:
    """返回当前用户已点赞的评论 ID 集合。"""
    if not user_id or not comment_ids:
        return set()

    rows = db.session.execute(
        db.select(CommentLike.comment_id).where(
            CommentLike.user_id == user_id,
            CommentLike.comment_id.in_(comment_ids),
        )
    ).scalars().all()

    return set(rows)


def like_post(post_id: int, user_id: int) -> bool:
    """点赞帖子；已点赞返回 False。"""
    existing = db.session.execute(
        db.select(PostLike.id).where(
            PostLike.post_id == post_id,
            PostLike.user_id == user_id,
        )
    ).first()
    if existing:
        return False

    db.session.add(PostLike(post_id=post_id, user_id=user_id))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return False
    return True


def like_comment(comment_id: int, user_id: int) -> bool:
    """点赞评论；已点赞返回 False。"""
    existing = db.session.execute(
        db.select(CommentLike.id).where(
            CommentLike.comment_id == comment_id,
            CommentLike.user_id == user_id,
        )
    ).first()
    if existing:
        return False

    db.session.add(CommentLike(comment_id=comment_id, user_id=user_id))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return False
    return True


# =====================================================
# 扩展接口（供 post_service / user_service 使用）
# =====================================================

def get_post_like_count(post_id: int) -> int:
    """获取帖子点赞数。"""
    from sqlalchemy import func

    count = db.session.execute(
        db.select(func.count()).select_from(PostLike).where(
            PostLike.post_id == post_id,
        )
    ).scalar()
    return count or 0


def get_comment_like_count(comment_id: int) -> int:
    """获取评论点赞数。"""
    from sqlalchemy import func

    count = db.session.execute(
        db.select(func.count()).select_from(CommentLike).where(
            CommentLike.comment_id == comment_id,
        )
    ).scalar()
    return count or 0


def get_user_total_likes(user_id: int) -> int:
    """获取用户所有帖子收到的点赞总数。"""
    from sqlalchemy import func
    from campusshare.models.post import Post

    count = db.session.execute(
        db.select(func.count())
        .select_from(PostLike)
        .join(Post, PostLike.post_id == Post.id)
        .where(Post.user_id == user_id)
    ).scalar()
    return count or 0


def delete_post_likes(post_id: int) -> int:
    """删除帖子的所有点赞（帖子删除时调用）。返回删除行数。"""
    result = db.session.execute(
        db.delete(PostLike).where(PostLike.post_id == post_id)
    )
    return result.rowcount or 0


def delete_comment_likes(comment_id: int) -> int:
    """删除评论的所有点赞（评论删除时调用）。返回删除行数。"""
    result = db.session.execute(
        db.delete(CommentLike).where(CommentLike.comment_id == comment_id)
    )
    return result.rowcount or 0


def count_all_likes() -> int:
    """统计所有点赞总数（帖子点赞 + 评论点赞），供种子脚本汇总报告。"""
    post_count = db.session.execute(
        select(func.count(PostLike.id))
    ).scalar() or 0
    comment_count = db.session.execute(
        select(func.count(CommentLike.id))
    ).scalar() or 0
    return post_count + comment_count
