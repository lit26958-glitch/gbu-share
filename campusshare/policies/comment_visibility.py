"""评论可见性统一策略。

所有读取评论的路径（帖子详情、评论计数、点赞、举报、通知跳转、搜索、
AI 上下文、评论图片下载）都必须经过本模块的函数，不得在各 service /
blueprint 中自行判断 ``private_to_mentions`` / ``visibility``。

规则（ADR-004）：
- 公开评论：所有人可见（含匿名用户）
- 私密评论（visibility=mentioned_only）：
  - 评论作者本人可见
  - 被 @ 的用户可见
  - 站点 admin 可见（带 banner 提示）
  - 楼主只有被 @ 才可见；未被 @ 的楼主不可见
  - 树洞管理员不可见
  - 匿名用户不可见
- 子评论默认公开，不继承父评论的私密性
- 匿名树洞贴禁止 @ 和私密评论（在创建时拦截，本模块不做创建校验）

未授权访问统一返回 404（不确认私密评论是否存在）。
"""

from __future__ import annotations

from typing import Optional, Sequence, Union

from sqlalchemy import func, select

from campusshare.extensions import db
from campusshare.models.comment import Comment, CommentMention, CommentVisibility
from campusshare.services.user_service import is_admin


# =====================================================
# 核心判断函数
# =====================================================

def is_private(comment: Union[Comment, dict]) -> bool:
    """判断评论是否为私密评论。

    兼容 ORM 模型和 dict（service 层返回的 ``private_to_mentions`` 字段）。
    """
    if isinstance(comment, Comment):
        return comment.visibility == CommentVisibility.mentioned_only
    # dict 路径
    return bool(int(comment.get("private_to_mentions") or 0))


def can_view_comment(
    comment: Union[Comment, dict],
    viewer_id: Optional[int],
) -> bool:
    """判断 viewer 能否看到这条评论。

    公开评论 → True。
    私密评论 → 作者 / 被 @ 用户 / 站点 admin 可见；其余 False。

    未登录用户（viewer_id=None / 0）对私密评论永远不可见。
    """
    if not is_private(comment):
        return True

    if not viewer_id:
        return False

    viewer_id = int(viewer_id)

    # 作者本人
    author_id = comment.user_id if isinstance(comment, Comment) else comment.get("user_id")
    if author_id is not None and int(author_id) == viewer_id:
        return True

    # 站点 admin
    if is_admin(viewer_id):
        return True

    # 被 @ 的用户
    comment_id = comment.id if isinstance(comment, Comment) else comment.get("id")
    if comment_id is not None:
        hit = db.session.execute(
            select(CommentMention.id).where(
                CommentMention.comment_id == int(comment_id),
                CommentMention.user_id == viewer_id,
            )
        ).first()
        return hit is not None

    return False


def can_view_comment_by_id(
    comment_id: int,
    viewer_id: Optional[int],
) -> bool:
    """按评论 ID 判断 viewer 可见性。

    先查评论是否存在且未软删除，再判断可见性。
    评论不存在或已删除时返回 False（与不可见一致，避免泄露存在性）。
    """
    comment = db.session.execute(
        select(Comment).where(
            Comment.id == comment_id,
            Comment.deleted_at.is_(None),
        )
    ).scalar_one_or_none()

    if comment is None:
        return False

    return can_view_comment(comment, viewer_id)


# =====================================================
# 批量过滤
# =====================================================

def filter_visible_comments(
    comments: Sequence[Union[Comment, dict]],
    viewer_id: Optional[int],
) -> list:
    """过滤评论列表，仅保留 viewer 可见的评论。"""
    return [c for c in comments if can_view_comment(c, viewer_id)]


def get_viewer_mentioned_comment_ids(
    post_id: int,
    viewer_id: Optional[int],
) -> set[int]:
    """返回 viewer 在指定帖子中被 @ 的评论 ID 集合。

    用于批量可见性判定时避免逐条查 DB。
    """
    if not viewer_id:
        return set()

    rows = db.session.execute(
        select(CommentMention.comment_id)
        .join(Comment, Comment.id == CommentMention.comment_id)
        .where(
            Comment.post_id == post_id,
            CommentMention.user_id == int(viewer_id),
        )
    ).scalars().all()

    return set(rows)


# =====================================================
# 计数
# =====================================================

def get_public_comment_count(post_id: int) -> int:
    """统计帖子下公开且未软删除的评论数。

    用于帖子列表/详情页的 comment_count 字段。
    私密评论不计入，避免向无权用户泄露存在性。
    """
    count = db.session.execute(
        select(func.count(Comment.id)).where(
            Comment.post_id == post_id,
            Comment.deleted_at.is_(None),
            Comment.visibility == CommentVisibility.public,
        )
    ).scalar()
    return count or 0


# =====================================================
# 交互权限（点赞、举报等）
# =====================================================

def can_interact_with_comment(
    comment_id: int,
    viewer_id: Optional[int],
) -> bool:
    """判断 viewer 能否对评论执行交互操作（点赞、举报等）。

    必须能看到评论才能交互。评论不存在、已删除、或私密且无权查看时
    返回 False。
    """
    return can_view_comment_by_id(comment_id, viewer_id)
