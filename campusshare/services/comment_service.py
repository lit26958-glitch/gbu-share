"""评论服务。

覆盖原 ``database.py`` 中的评论相关函数：
- 评论 CRUD（创建、查询、删除）
- 评论 @ 提及管理
- 私聊评论可见性判断
- 帖子参与者列表

使用 SQLAlchemy ORM 操作 ``comments`` / ``comment_mentions`` 表，
返回 dict 以兼容旧 ``row_to_dict()`` 调用链。

字段兼容映射：
- 用户表 ``nickname`` → 返回 dict 中同时提供 ``username`` 别名
- 评论表 ``visibility`` (Enum) → 返回 dict 中同时提供 ``private_to_mentions`` (int) 别名
- ``posted_as_submitter`` 在新模型中已移除，返回 dict 中默认为 0
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from sqlalchemy import func, select

from campusshare.extensions import db
from campusshare.models.comment import Comment, CommentMention, CommentVisibility
from campusshare.models.interaction import CommentLike
from campusshare.models.post import Post
from campusshare.models.users import User
from campusshare.services import model_to_dict
from campusshare.services.like_service import get_comment_like_count
from campusshare.services.user_service import (
    BOT_SYSTEM_STUDENT_NO,
    get_user_by_student_no,
    is_admin,
)


# =====================================================
# 内部 helper
# =====================================================

def _json_list(values) -> str:
    """将值列表序列化为 JSON 字符串。

    与旧 ``database.py._json_list`` 行为一致：None → ``[]``，字符串 → 单元素列表，
    去除空白项后 ``json.dumps``。
    """
    if values is None:
        values = []
    elif isinstance(values, str):
        values = [values]

    return json.dumps(
        [str(v).strip() for v in values if str(v).strip()],
        ensure_ascii=False,
    )


def _comment_to_dict(
    comment: Comment, author: Optional[User] = None,
) -> dict:
    """将 Comment 模型转为 dict，附带旧字段别名。

    别名映射：
    - ``visibility`` (Enum) → ``private_to_mentions`` (int: 1/0)
    - ``posted_as_submitter`` 新模型无此列，默认为 0
    - 作者 ``nickname`` → ``username``、``avatar``
    """
    d = model_to_dict(comment)
    d["private_to_mentions"] = (
        1 if comment.visibility == CommentVisibility.mentioned_only else 0
    )
    d["posted_as_submitter"] = 0  # 新模型已移除此列
    if author is not None:
        d["username"] = author.nickname
        d["avatar"] = author.avatar
    else:
        d["username"] = None
        d["avatar"] = None
    return d


def _collect_subtree_ids(comment_id: int) -> list[int]:
    """递归收集评论及其所有子回复的 ID（广度优先）。

    用于 :func:`delete_comment` 级联删除整棵评论子树。
    """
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


# =====================================================
# 公开接口（兼容旧 database.py 签名）
# =====================================================

def create_comment(
    post_id: int,
    user_id: int,
    content: str = "",
    parent_id: Optional[int] = None,
    reply_to: Optional[int] = None,
    images: Optional[list[str]] = None,
    posted_as_submitter: bool = False,
    private_to_mentions: bool = False,
    mention_user_ids: Optional[list[int]] = None,
) -> int:
    """新建评论，返回评论 ID。

    - ``private_to_mentions=True`` 时设置 ``visibility=CommentVisibility.mentioned_only``。
    - ``reply_to`` 不为空时作为 ``parent_id``。
    - 验证帖子存在、父评论存在且属于同一帖子。
    - 私聊评论必须至少 @ 一个人。

    ``posted_as_submitter`` 在新模型中无对应列，参数保留以兼容旧调用签名但不再持久化。
    """
    content = str(content or "").strip()
    images_json = _json_list(images)

    if not content and images_json == "[]":
        raise ValueError("评论内容和图片不能同时为空")

    if reply_to not in (None, ""):
        parent_id = reply_to

    if parent_id == "":
        parent_id = None

    # 私聊评论必须至少 @ 了一个人
    mention_user_ids = [int(uid) for uid in (mention_user_ids or []) if uid]
    if private_to_mentions and not mention_user_ids:
        raise ValueError("私聊评论必须至少 @ 一个用户")

    # 验证帖子存在
    post_exists = db.session.execute(
        select(Post.id).where(Post.id == post_id)
    ).scalar_one_or_none()
    if post_exists is None:
        raise ValueError("帖子不存在")

    # 验证父评论存在且属于同一帖子
    if parent_id is not None:
        parent_post_id = db.session.execute(
            select(Comment.post_id).where(Comment.id == parent_id)
        ).scalar_one_or_none()
        if parent_post_id is None:
            raise ValueError("回复的评论不存在")
        if int(parent_post_id) != int(post_id):
            raise ValueError("不能回复其他帖子的评论")

    visibility = (
        CommentVisibility.mentioned_only
        if private_to_mentions
        else CommentVisibility.public
    )

    comment = Comment(
        post_id=post_id,
        user_id=user_id,
        parent_id=parent_id,
        content=content,
        images=images_json,
        visibility=visibility,
    )
    db.session.add(comment)
    db.session.flush()  # 获取自增 ID

    comment_id = comment.id

    # 创建 @ 提及记录（同评论多次 @ 同一人只算一行，UNIQUE 约束兜底）
    for uid in set(mention_user_ids):
        db.session.add(CommentMention(comment_id=comment_id, user_id=uid))

    db.session.commit()
    return comment_id


def get_comments_by_post(post_id: int) -> list[dict]:
    """获取帖子的所有评论（未软删除），按 created_at ASC, id ASC 排序。

    JOIN users 获取 ``username``(nickname) 和 ``avatar``，
    并计算每条评论的 ``like_count``。
    """
    rows = db.session.execute(
        select(Comment, User)
        .join(User, Comment.user_id == User.id)
        .where(Comment.post_id == post_id, Comment.deleted_at.is_(None))
        .order_by(Comment.created_at.asc(), Comment.id.asc())
    ).all()

    result: list[dict] = []
    for comment, author in rows:
        d = _comment_to_dict(comment, author)
        d["like_count"] = get_comment_like_count(comment.id)
        result.append(d)
    return result


def get_comments_by_post_id(post_id: int) -> list[dict]:
    """:func:`get_comments_by_post` 的别名，兼容旧调用。"""
    return get_comments_by_post(post_id)


def get_comment_by_id(comment_id: int) -> Optional[dict]:
    """按 ID 获取单条评论（未软删除）。

    JOIN users 获取 ``username``(nickname) 和 ``avatar``。
    """
    row = db.session.execute(
        select(Comment, User)
        .join(User, Comment.user_id == User.id)
        .where(Comment.id == comment_id, Comment.deleted_at.is_(None))
    ).first()
    if row is None:
        return None
    comment, author = row
    return _comment_to_dict(comment, author)


def delete_comment(comment_id: int, deleted_by: Optional[int] = None) -> Optional[int]:
    """递归软删除评论及其所有子回复，返回被删评论的 ``post_id``。

    保持现有「整棵回复子树删除」语义，但改成整棵软删除：
    只设置 ``deleted_at`` / ``deleted_by``，不物理删除记录。
    30 天后由 ``purge-deleted`` CLI 命令统一清理。

    ``deleted_by`` 为管理员 ID 时走审计日志流程；
    为 None 时表示用户自行删除（不写审计日志）。
    评论不存在时返回 ``None``。
    """
    if deleted_by is not None:
        from campusshare.services.moderation_service import soft_delete_comment
        return soft_delete_comment(comment_id, deleted_by)

    comment = db.session.execute(
        select(Comment.id, Comment.post_id).where(Comment.id == comment_id)
    ).first()
    if comment is None:
        return None

    post_id = comment.post_id

    # 递归收集整棵子树
    comment_ids = _collect_subtree_ids(comment_id)
    now = datetime.utcnow()

    # 批量软删除：只更新未删除的
    db.session.execute(
        db.update(Comment)
        .where(
            Comment.id.in_(comment_ids),
            Comment.deleted_at.is_(None),
        )
        .values(deleted_at=now, deleted_by=None)
    )

    db.session.commit()
    return post_id


def restore_comment(comment_id: int, restored_by: int) -> Optional[int]:
    """恢复软删除的评论及其整棵子树（管理员操作）。"""
    from campusshare.services.moderation_service import restore_comment as _restore
    return _restore(comment_id, restored_by)


def get_comment_mentions(comment_id: int) -> list[dict]:
    """返回某条评论 @ 了哪些用户：``[{"id": int, "username": str}, ...]``。

    ``username`` 实际取自 ``users.nickname``。
    """
    rows = db.session.execute(
        select(User.id, User.nickname)
        .join(CommentMention, CommentMention.user_id == User.id)
        .where(CommentMention.comment_id == comment_id)
        .order_by(User.id.asc())
    ).all()
    return [{"id": int(uid), "username": nickname} for uid, nickname in rows]


def get_mentions_for_post(post_id: int) -> dict[int, list[dict]]:
    """一次取本帖所有评论的 mention map。

    返回 ``{comment_id: [{"id": int, "username": str}, ...]}``，
    用于详情页渲染时避免逐条 SELECT 形成 N+1。
    """
    rows = db.session.execute(
        select(CommentMention.comment_id, User.id, User.nickname)
        .join(Comment, Comment.id == CommentMention.comment_id)
        .join(User, User.id == CommentMention.user_id)
        .where(Comment.post_id == post_id)
        .order_by(CommentMention.comment_id.asc(), User.id.asc())
    ).all()

    result: dict[int, list[dict]] = {}
    for cid, uid, nickname in rows:
        result.setdefault(int(cid), []).append(
            {"id": int(uid), "username": nickname}
        )
    return result


def can_view_private_comment(comment_row: dict, viewer_user_id: Optional[int]) -> bool:
    """判断 viewer 能否看到这条私聊评论。

    委托到统一策略模块 :mod:`campusshare.policies.comment_visibility`。

    ``comment_row`` 必须包含 ``id``、``user_id``、``private_to_mentions``。
    可见条件（任一即可）：
      1. 非私聊评论 → 所有人都能看（直接 True）
      2. viewer 是评论作者本人
      3. viewer 被 @ 了
      4. viewer 是站点 admin

    未登录用户对私聊评论永远不可见。
    """
    from campusshare.policies.comment_visibility import can_view_comment

    return can_view_comment(comment_row, viewer_user_id)


def is_comment_in_post(comment_id: int, post_id: int) -> bool:
    """判断评论是否属于指定帖子。"""
    row = db.session.execute(
        select(Comment.id).where(
            Comment.id == comment_id,
            Comment.post_id == post_id,
        )
    ).first()
    return row is not None


def list_post_participants(post_id: int) -> list[dict]:
    """返回这条帖子的 @ 候选用户列表。

    候选 = 楼主 + 所有评论过的用户（去重，按最近发言时间倒序）+「小浪」AI 机器人。
    bot 始终排在列表末尾；树洞贴（tags 含「匿名」）永远返回空列表。

    返回 ``[{"id": int, "username": str}, ...]``。
    """
    post_row = db.session.execute(
        select(Post.user_id, Post.tags).where(Post.id == post_id)
    ).first()
    if post_row is None:
        return []

    post_user_id, tags = post_row
    if tags and "匿名" in tags:
        return []

    # 评论过的用户，按最近评论时间倒序
    commenter_rows = db.session.execute(
        select(User.id, User.nickname, func.max(Comment.created_at).label("last_at"))
        .join(Comment, Comment.user_id == User.id)
        .where(Comment.post_id == post_id, Comment.deleted_at.is_(None))
        .group_by(User.id, User.nickname)
        .order_by(func.max(Comment.created_at).desc(), User.id.asc())
    ).all()

    commenter_ids: set[int] = set()
    candidates: list[dict] = []
    for uid, nickname, _ in commenter_rows:
        commenter_ids.add(int(uid))
        candidates.append({"id": int(uid), "username": nickname})

    # 添加楼主（如果不在评论者中）
    if int(post_user_id) not in commenter_ids:
        post_user = db.session.get(User, int(post_user_id))
        if post_user is not None:
            candidates.append({"id": int(post_user.id), "username": post_user.nickname})

    # 末尾追加 bot 账号（如果不在 candidates 里）
    bot_user = get_user_by_student_no(BOT_SYSTEM_STUDENT_NO)
    if bot_user is not None:
        bot_id = int(bot_user["id"])
        if not any(c["id"] == bot_id for c in candidates):
            candidates.append({"id": bot_id, "username": bot_user["username"]})

    return candidates


def get_user_id_by_username(username: str) -> Optional[int]:
    """按昵称大小写不敏感匹配返回 user_id；找不到返回 None。

    仅用于 @ 解析。通过 ``nickname_key`` 列实现大小写不敏感匹配。
    """
    name = (username or "").strip()
    if not name:
        return None

    user_id = db.session.execute(
        select(User.id).where(User.nickname_key == name.casefold()).order_by(User.id.asc()).limit(1)
    ).scalar_one_or_none()
    return int(user_id) if user_id is not None else None


# =====================================================
# Bot 上下文：评论分支与近期讨论
# =====================================================

def get_comment_branch_and_recent(
    post_id: int,
    trigger_comment_id: int,
    max_comments: int = 6,
    max_branch_comments: int = 8,
) -> tuple[list[dict], list[dict]]:
    """读取触发评论所在的公开讨论分支 + 其他近期公开讨论。

    返回 ``(branch, recent)``，均为 ``{"id", "parent_id", "content", "username"}`` dict 列表。
    branch 包含触发评论的祖先链 + 公开子回复；recent 是同帖其他近期公开评论。
    私密评论 (visibility != 'public') 永不进入结果。
    """
    ancestors: list[dict] = []
    seen_ids = {int(trigger_comment_id)}
    cursor_id = int(trigger_comment_id)

    # 1) 向上走祖先链（最多 4 层）
    for _ in range(4):
        row = db.session.execute(
            db.text(
                """
                SELECT c.id, c.parent_id, c.content, u.nickname AS username
                FROM comments c JOIN users u ON u.id = c.user_id
                WHERE c.id = :cursor_id AND c.post_id = :post_id
                  AND c.visibility = 'public'
                """
            ),
            {"cursor_id": cursor_id, "post_id": post_id},
        ).first()
        if row is None:
            break
        row = dict(row._mapping)
        if row["parent_id"] is None:
            break
        cursor_id = int(row["parent_id"])
        if cursor_id in seen_ids:
            break
        seen_ids.add(cursor_id)
        parent = db.session.execute(
            db.text(
                """
                SELECT c.id, c.parent_id, c.content, u.nickname AS username
                FROM comments c JOIN users u ON u.id = c.user_id
                WHERE c.id = :cursor_id AND c.post_id = :post_id
                  AND c.visibility = 'public'
                """
            ),
            {"cursor_id": cursor_id, "post_id": post_id},
        ).first()
        if parent is None:
            break
        ancestors.append(dict(parent._mapping))

    # 2) 递归 CTE 取触发评论的公开子回复（深度 < 3）
    branch_rows = db.session.execute(
        db.text(
            """
            WITH RECURSIVE descendants(id, depth) AS (
                SELECT :trigger_comment_id, 0
                UNION ALL
                SELECT c.id, descendants.depth + 1
                FROM comments c JOIN descendants ON c.parent_id = descendants.id
                WHERE c.post_id = :post_id
                  AND c.visibility = 'public'
                  AND descendants.depth < 3
            )
            SELECT c.id, c.parent_id, c.content, u.nickname AS username
            FROM comments c JOIN users u ON u.id = c.user_id
            JOIN descendants ON descendants.id = c.id
            WHERE c.id != :trigger_comment_id
            ORDER BY c.id ASC
            LIMIT :max_branch_comments
            """
        ),
        {
            "trigger_comment_id": trigger_comment_id,
            "post_id": post_id,
            "max_branch_comments": max_branch_comments,
        },
    ).all()

    branch = list(reversed(ancestors))
    branch_ids = {item["id"] for item in branch}
    for row in branch_rows:
        comment = dict(row._mapping)
        if comment["id"] not in branch_ids:
            branch.append(comment)
            branch_ids.add(comment["id"])

    # 3) 近期公开评论（排除分支内评论和触发评论本身）
    rows = db.session.execute(
        db.text(
            """
            SELECT c.id, c.parent_id, c.content, u.nickname AS username
            FROM comments c JOIN users u ON u.id = c.user_id
            WHERE c.post_id = :post_id
              AND c.visibility = 'public'
            ORDER BY c.id DESC
            LIMIT :limit
            """
        ),
        {
            "post_id": post_id,
            "limit": max_comments + len(branch_ids) + 1,
        },
    ).all()

    recent = [
        dict(row._mapping) for row in reversed(rows)
        if row._mapping["id"] not in branch_ids and row._mapping["id"] != trigger_comment_id
    ][:max_comments]

    return branch, recent


def has_prior_bot_mention(
    post_id: int,
    user_id: int,
    bot_id: int,
    comment_id: int,
) -> bool:
    """检查同一用户在同一帖中是否已有更早的 @bot 评论。

    用于 bot 回复模式判定：首次 @ → playful，再次 @ → serious。
    """
    prior = db.session.execute(
        db.text(
            """
            SELECT 1
            FROM comments c JOIN comment_mentions m ON m.comment_id = c.id
            WHERE c.post_id = :post_id AND c.user_id = :user_id
              AND m.user_id = :bot_id AND c.id < :comment_id
            LIMIT 1
            """
        ),
        {
            "post_id": post_id,
            "user_id": user_id,
            "bot_id": bot_id,
            "comment_id": comment_id,
        },
    ).first()
    return prior is not None


# =====================================================
# 种子脚本辅助
# =====================================================

def get_first_comment_id_by_post_and_user(
    post_id: int, user_id: int,
) -> Optional[int]:
    """获取某用户在某帖的最早一条评论 ID，不存在返回 None。

    供种子脚本做幂等检测和目标定位。
    """
    comment_id = db.session.execute(
        select(Comment.id)
        .where(Comment.post_id == post_id, Comment.user_id == user_id)
        .order_by(Comment.id.asc())
        .limit(1)
    ).scalar_one_or_none()
    return comment_id


def count_all_comments() -> int:
    """统计评论总数（含软删除），供种子脚本汇总报告。"""
    count = db.session.execute(
        select(func.count(Comment.id))
    ).scalar()
    return count or 0
