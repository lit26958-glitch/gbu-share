"""管理后台服务。

提供管理后台仪表盘所需的统计数据和最近活动列表。
替代原 ``blueprints/admin.py`` 中的 raw SQL 查询。

使用 ``db.session.execute(db.text(...))`` 执行只读查询，
返回 dict / list[dict] 以兼容模板渲染。
"""

from __future__ import annotations

from campusshare.extensions import db


def get_dashboard_stats() -> dict:
    """获取管理后台仪表盘统计数据。

    返回 dict 包含：
    - users / posts / comments / announcements: 各表行数
    - likes: post_likes + comment_likes 总和（旧 likes 表已拆分）
    - files: 有附件的帖子数
    - recent_posts: 最近 8 条帖子（id, title, created_at, username）
    - recent_comments: 最近 8 条评论（id, post_id, content, created_at, username）
    """
    # 各表行数
    users_count = db.session.execute(
        db.text("SELECT COUNT(*) FROM users")
    ).scalar() or 0

    posts_count = db.session.execute(
        db.text("SELECT COUNT(*) FROM posts")
    ).scalar() or 0

    comments_count = db.session.execute(
        db.text("SELECT COUNT(*) FROM comments")
    ).scalar() or 0

    announcements_count = db.session.execute(
        db.text("SELECT COUNT(*) FROM announcements")
    ).scalar() or 0

    # likes 表已拆分为 post_likes + comment_likes
    post_likes_count = db.session.execute(
        db.text("SELECT COUNT(*) FROM post_likes")
    ).scalar() or 0

    comment_likes_count = db.session.execute(
        db.text("SELECT COUNT(*) FROM comment_likes")
    ).scalar() or 0

    # 有附件的帖子数
    files_count = db.session.execute(
        db.text(
            "SELECT COUNT(*) FROM posts "
            "WHERE attachment_path IS NOT NULL AND attachment_path != ''"
        )
    ).scalar() or 0

    # 最近帖子
    recent_posts_rows = db.session.execute(
        db.text(
            """
            SELECT posts.id, posts.title, posts.created_at,
                   users.nickname AS username
            FROM posts
            JOIN users ON posts.user_id = users.id
            ORDER BY posts.created_at DESC, posts.id DESC
            LIMIT 8
            """
        )
    ).all()
    recent_posts = [dict(row._mapping) for row in recent_posts_rows]

    # 最近评论
    recent_comments_rows = db.session.execute(
        db.text(
            """
            SELECT comments.id, comments.post_id, comments.content,
                   comments.created_at, users.nickname AS username
            FROM comments
            JOIN users ON comments.user_id = users.id
            ORDER BY comments.created_at DESC, comments.id DESC
            LIMIT 8
            """
        )
    ).all()
    recent_comments = [dict(row._mapping) for row in recent_comments_rows]

    return {
        "users": users_count,
        "posts": posts_count,
        "comments": comments_count,
        "announcements": announcements_count,
        "likes": post_likes_count + comment_likes_count,
        "files": files_count,
        "recent_posts": recent_posts,
        "recent_comments": recent_comments,
    }
