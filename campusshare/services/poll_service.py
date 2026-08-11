"""投票服务。

覆盖原 ``database.py`` 中的投票相关函数：
- 投票创建与查询
- 投票结果统计（含百分比）
- 原子投票（UNIQUE 约束防重复）
- 投票删除（仅作者可操作）

使用 SQLAlchemy ORM 操作 ``polls`` / ``poll_options`` / ``poll_votes`` 表，
返回 dict 以兼容旧 ``row_to_dict()`` 调用链。
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from campusshare.extensions import db
from campusshare.models.poll import Poll, PollOption, PollVote
from campusshare.models.post import Post
from campusshare.services import model_to_dict


# =====================================================
# 常量
# =====================================================

MAX_POLL_OPTIONS = 10
MIN_POLL_OPTIONS = 2


# =====================================================
# 公开接口（兼容旧 database.py 签名）
# =====================================================

def normalize_poll_options(options) -> list[str]:
    """规范化投票选项列表：去空、去重、限制数量。

    - 去除空白项与空字符串
    - 去重（保留首次出现的顺序）
    - 最多保留 :data:`MAX_POLL_OPTIONS` 个
    """
    seen: set[str] = set()
    result: list[str] = []
    for option in options or []:
        text = str(option).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result[:MAX_POLL_OPTIONS]


def create_poll(post_id: int, question: str, options) -> int:
    """创建投票及其选项，返回投票 ID。

    - 投票题目不能为空
    - 选项数量需在 :data:`MIN_POLL_OPTIONS` ~ :data:`MAX_POLL_OPTIONS` 之间
    - ``post_id`` 必须存在且尚未关联投票（UNIQUE 约束兜底）
    """
    question = str(question or "").strip()
    option_texts = normalize_poll_options(options)

    if not question:
        raise ValueError("投票题目不能为空")
    if len(option_texts) < MIN_POLL_OPTIONS:
        raise ValueError("投票至少需要 2 个选项")
    if len(option_texts) > MAX_POLL_OPTIONS:
        raise ValueError("投票选项最多 10 个")

    poll = Poll(post_id=post_id, question=question)
    db.session.add(poll)
    db.session.flush()  # 获取自增 ID

    for index, option_text in enumerate(option_texts):
        db.session.add(
            PollOption(poll_id=poll.id, option_text=option_text, sort_order=index)
        )

    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise ValueError("帖子不存在，或该帖子已经有投票") from exc

    return poll.id


def get_poll_by_id(poll_id: int) -> Optional[dict]:
    """按 ID 获取投票基本信息（含选项列表）。

    返回的 dict 包含 ``id``、``post_id``、``question``、``created_at``、``options``。
    """
    poll = db.session.get(Poll, poll_id)
    if poll is None:
        return None

    d = model_to_dict(poll)
    options = db.session.execute(
        select(PollOption)
        .where(PollOption.poll_id == poll_id)
        .order_by(PollOption.sort_order.asc(), PollOption.id.asc())
    ).scalars().all()
    d["options"] = [model_to_dict(o) for o in options]
    return d


def get_poll_results(post_id: int, user_id: Optional[int] = None) -> Optional[dict]:
    """获取帖子关联投票的统计结果。

    返回的 dict 包含：
    - ``id`` / ``post_id`` / ``question`` / ``created_at``
    - ``total_votes``：总票数
    - ``user_voted_option_id``：当前用户已投选项 ID（未投票或未登录为 None）
    - ``options``：每个选项的 ``id`` / ``text`` / ``vote_count`` / ``percent``

    帖子无投票时返回 ``None``。
    """
    poll = db.session.execute(
        select(Poll).where(Poll.post_id == post_id)
    ).scalar_one_or_none()
    if poll is None:
        return None

    # 选项 + 票数（LEFT JOIN 使零票选项也出现）
    option_rows = db.session.execute(
        select(PollOption, func.count(PollVote.id).label("vote_count"))
        .outerjoin(PollVote, PollVote.option_id == PollOption.id)
        .where(PollOption.poll_id == poll.id)
        .group_by(PollOption.id)
        .order_by(PollOption.sort_order.asc(), PollOption.id.asc())
    ).all()

    total_votes = sum(int(count) for _, count in option_rows)

    # 当前用户是否已投票
    voted_option_id: Optional[int] = None
    if user_id is not None:
        voted_row = db.session.execute(
            select(PollVote.option_id).where(
                PollVote.poll_id == poll.id,
                PollVote.user_id == user_id,
            )
        ).first()
        if voted_row is not None:
            voted_option_id = voted_row[0]

    option_views: list[dict] = []
    for option, vote_count in option_rows:
        vote_count = int(vote_count)
        percent = round(vote_count * 100 / total_votes, 1) if total_votes else 0
        option_views.append(
            {
                "id": option.id,
                "text": option.option_text,
                "vote_count": vote_count,
                "percent": percent,
            }
        )

    return {
        "id": poll.id,
        "post_id": poll.post_id,
        "question": poll.question,
        "created_at": poll.created_at,
        "total_votes": total_votes,
        "user_voted_option_id": voted_option_id,
        "options": option_views,
    }


def vote_poll(poll_id: int, option_id: int, user_id: int) -> bool:
    """原子投票，成功返回 ``True``。

    - 验证选项存在且属于指定投票
    - ``UNIQUE(poll_id, user_id)`` 约束防重复投票；重复投票抛出 ``ValueError``
    """
    option_poll_id = db.session.execute(
        select(PollOption.poll_id).where(PollOption.id == option_id)
    ).scalar_one_or_none()

    if option_poll_id is None or int(option_poll_id) != int(poll_id):
        raise ValueError("投票选项不存在")

    vote = PollVote(poll_id=poll_id, option_id=option_id, user_id=user_id)
    db.session.add(vote)
    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise ValueError("你已经参与过这个投票") from exc

    return True


def delete_poll_by_post(post_id: int, user_id: int) -> bool:
    """删除帖子关联的投票（含选项和投票记录），仅作者可操作。

    返回 ``True`` 表示成功删除；``False`` 表示帖子不存在、不是该用户的，
    或本来就没投票。
    """
    if not user_id or not post_id:
        return False

    # 鉴权：仅帖子作者可操作
    owner_id = db.session.execute(
        select(Post.user_id).where(Post.id == post_id)
    ).scalar_one_or_none()
    if owner_id is None or int(owner_id) != int(user_id):
        return False

    # polls.post_id 是 UNIQUE，要么 0 个要么 1 个
    poll_id = db.session.execute(
        select(Poll.id).where(Poll.post_id == post_id)
    ).scalar_one_or_none()
    if poll_id is None:
        return False

    # 手动删除子记录（批量 DELETE 不触发 ORM 级联）
    db.session.execute(db.delete(PollVote).where(PollVote.poll_id == poll_id))
    db.session.execute(db.delete(PollOption).where(PollOption.poll_id == poll_id))
    db.session.execute(db.delete(Poll).where(Poll.id == poll_id))
    db.session.commit()
    return True


def get_poll_by_post_id(post_id: int) -> Optional[dict]:
    """按帖子 ID 查关联投票，不存在返回 None。

    供种子脚本做幂等检测：该帖已有投票则跳过。
    """
    poll = db.session.execute(
        select(Poll).where(Poll.post_id == post_id)
    ).scalar_one_or_none()

    if poll is None:
        return None

    d = model_to_dict(poll)
    options = db.session.execute(
        select(PollOption)
        .where(PollOption.poll_id == poll.id)
        .order_by(PollOption.sort_order.asc(), PollOption.id.asc())
    ).scalars().all()
    d["options"] = [model_to_dict(o) for o in options]
    return d
