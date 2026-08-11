"""关注服务。

覆盖原 ``database.py`` 和 ``blueprints/users.py`` 中的关注相关函数：
- 关注用户（不能关注自己，已关注返回 False）
- 取消关注
- 判断是否已关注
- 关注/粉丝计数
- 关注/粉丝列表（含用户基本信息）

使用 ``db.text()`` 执行原生 SQL 操作 ``follows`` 表，
返回基础类型（bool / None / list[dict]）以兼容旧调用链。

``follows`` 表结构：id, follower_id, following_id, created_at,
UNIQUE(follower_id, following_id)。
"""

from __future__ import annotations

from sqlalchemy.exc import IntegrityError

from campusshare.extensions import db


def follow_user(follower_id: int, following_id: int) -> bool:
    """关注用户。

    - 不能关注自己，返回 ``False``。
    - 已关注（触发 UNIQUE 约束），返回 ``False``。
    - 关注成功，返回 ``True``。
    """
    if follower_id == following_id:
        return False

    try:
        db.session.execute(
            db.text(
                "INSERT INTO follows (follower_id, following_id) "
                "VALUES (:follower_id, :following_id)"
            ),
            {"follower_id": follower_id, "following_id": following_id},
        )
        db.session.commit()
        return True
    except IntegrityError:
        db.session.rollback()
        return False


def unfollow_user(follower_id: int, following_id: int) -> None:
    """取消关注。不存在的关系静默忽略。"""
    db.session.execute(
        db.text(
            "DELETE FROM follows "
            "WHERE follower_id = :follower_id "
            "AND following_id = :following_id"
        ),
        {"follower_id": follower_id, "following_id": following_id},
    )
    db.session.commit()


def is_following(follower_id: int, following_id: int) -> bool:
    """判断 ``follower_id`` 是否已关注 ``following_id``。"""
    result = db.session.execute(
        db.text(
            "SELECT id FROM follows "
            "WHERE follower_id = :follower_id "
            "AND following_id = :following_id"
        ),
        {"follower_id": follower_id, "following_id": following_id},
    ).first()
    return result is not None


def get_follow_counts(user_id: int) -> tuple[int, int]:
    """获取用户的关注数和粉丝数。返回 (following_count, follower_count)。"""
    following_count = db.session.execute(
        db.text("SELECT COUNT(*) AS count FROM follows WHERE follower_id = :uid"),
        {"uid": user_id},
    ).scalar() or 0

    follower_count = db.session.execute(
        db.text("SELECT COUNT(*) AS count FROM follows WHERE following_id = :uid"),
        {"uid": user_id},
    ).scalar() or 0

    return following_count, follower_count


def get_following_users(user_id: int) -> list[dict]:
    """获取用户关注的人列表（含签名）。"""
    rows = db.session.execute(
        db.text(
            """
            SELECT users.id, users.nickname AS username, users.avatar,
                   COALESCE(user_profiles.signature, '') AS signature
            FROM follows
            JOIN users ON follows.following_id = users.id
            LEFT JOIN user_profiles ON users.id = user_profiles.user_id
            WHERE follows.follower_id = :uid
            ORDER BY follows.created_at DESC
            """
        ),
        {"uid": user_id},
    ).all()
    return [dict(row._mapping) for row in rows]


def get_follower_users(user_id: int) -> list[dict]:
    """获取用户的粉丝列表（含签名）。"""
    rows = db.session.execute(
        db.text(
            """
            SELECT users.id, users.nickname AS username, users.avatar,
                   COALESCE(user_profiles.signature, '') AS signature
            FROM follows
            JOIN users ON follows.follower_id = users.id
            LEFT JOIN user_profiles ON users.id = user_profiles.user_id
            WHERE follows.following_id = :uid
            ORDER BY follows.created_at DESC
            """
        ),
        {"uid": user_id},
    ).all()
    return [dict(row._mapping) for row in rows]
