"""AI 检索服务。

覆盖原 ``database.py`` 中的 AI 公开上下文检索功能：
- 中文/英文混合查询分词（bigram 滑窗 + 英文 token）
- FTS5 全文检索（不可用时回退到 LIKE）
- 相关度重排序
- 汇总公开内容（帖子、评论、公告、用户）供 AI 助手使用

使用 ``db.session.execute(db.text(...))`` 执行只读查询，
确保 Flask 应用上下文集成和连接池管理。
"""

from __future__ import annotations

import re
from typing import Any, Optional

from campusshare.extensions import db
from campusshare.services.user_service import (
    TREE_HOLE_SYSTEM_STUDENT_NO,
    BOT_SYSTEM_STUDENT_NO,
)


# =====================================================
# 分词常量
# =====================================================

# 不引入第三方分词库：英文/数字按词切；中文连续汉字段去常见虚词后按 2 字滑窗
# （bigram）。这样"有没有关于课程复习的笔记"能拆出 课程 / 复习 / 笔记 等词，
# 任一命中即返回，避免把整句当成一个 LIKE 子串导致永远搜不到。
_AI_STOP_CHARS = set("的了吗呢吧啊呀嘛哦是有没不我你他她它们这那个些什么怎如何请帮想要能可以并和与或到给做过还就都也很")
_AI_STOP_WORDS = {"什么", "怎么", "如何", "有没有", "可以", "推荐", "查找", "一下",
                  "这个", "那个", "相关", "以及", "还有", "帮我", "告诉", "介绍", "一些"}


# =====================================================
# 分词 & 相关度排序
# =====================================================

def ai_search_terms(query: str, max_terms: int = 24) -> list[str]:
    """把用户查询拆成检索词列表（去重、限量）。"""

    query = str(query or "").lower()
    terms: list[str] = []
    seen: set[str] = set()

    def _add(term: str) -> None:
        if term and term not in seen:
            seen.add(term)
            terms.append(term)

    for token in re.findall(r"[a-z0-9]{2,}", query):
        _add(token)

    for run in re.findall(r"[\u4e00-\u9fff]+", query):
        if len(run) <= 2:
            if run not in _AI_STOP_WORDS:
                _add(run)
            continue
        for i in range(len(run) - 1):
            bigram = run[i:i + 2]
            if bigram[0] in _AI_STOP_CHARS and bigram[1] in _AI_STOP_CHARS:
                continue
            _add(bigram)

    return terms[:max_terms]


def ai_relevance_sort(rows: list, terms: list[str], text_fields: tuple[str, ...], limit: int) -> list:
    """按命中检索词数重排（相关度优先）；同分保持原有时间倒序。"""
    if not terms:
        return rows[:limit]

    def _score(row) -> int:
        data = row if isinstance(row, dict) else dict(row)
        blob = " ".join(str(data.get(f) or "") for f in text_fields).lower()
        return sum(1 for term in terms if term in blob)

    # rows 已按时间倒序；Python 稳定排序 → 同分保持"时间新的在前"
    return sorted(rows, key=_score, reverse=True)[:limit]


# =====================================================
# FTS5 检索（可选，FTS 表不存在时回退到 LIKE）
# =====================================================

def _fts_record_ids(record_type: str, terms: list[str], limit: int) -> list[int]:
    """通过 FTS5 全文索引检索 record_id；FTS 表不可用时返回空列表。"""
    usable = [term for term in terms if len(term) >= 3]
    if not usable:
        return []
    match = " OR ".join('"' + term.replace('"', ' ') + '"' for term in usable)
    try:
        rows = db.session.execute(
            db.text(
                "SELECT record_id FROM ai_public_fts "
                "WHERE record_type = :record_type "
                "AND ai_public_fts MATCH :match "
                "ORDER BY bm25(ai_public_fts) "
                "LIMIT :limit"
            ),
            {"record_type": record_type, "match": match, "limit": limit},
        ).all()
    except Exception:
        # FTS 表不存在或其他错误 → 回退到 LIKE
        return []
    return [int(row[0]) for row in rows]


def _build_or_like(columns: list[str], terms: list[str]) -> tuple[str, dict]:
    """构建 OR LIKE 查询片段；terms 里任一词、任一列命中即算。

    返回 (SQL 片段, 参数字典)。
    """
    clauses: list[str] = []
    params: dict[str, Any] = {}
    for i, term in enumerate(terms):
        like = f"%{term}%"
        col_clauses = []
        for j, col in enumerate(columns):
            param_name = f"t{i}_c{j}"
            col_clauses.append(f"{col} LIKE :{param_name}")
            params[param_name] = like
        clauses.append("(" + " OR ".join(col_clauses) + ")")
    return " OR ".join(clauses), params


# =====================================================
# AI 公开上下文检索
# =====================================================

def get_ai_public_context(
    query: str = "",
    post_id: Optional[int] = None,
    profile_user_id: Optional[int] = None,
    limit: int = 8,
) -> dict:
    """Collect public site content for the AI assistant.

    Only public community data is returned. Sensitive records such as password
    hashes, API keys, reports, and admin-only moderation data are intentionally
    excluded.
    """
    query = str(query or "").strip()
    limit = max(1, min(int(limit), 12))
    terms = ai_search_terms(query) if query else []

    # ── 帖子 ──
    post_params: dict[str, Any] = {}
    post_filter = ""
    if terms:
        post_ids = _fts_record_ids("post", terms, limit * 5)
        if post_ids:
            # 使用 IN 子句
            placeholders = ", ".join(f":pid{i}" for i in range(len(post_ids)))
            post_filter = f" AND posts.id IN ({placeholders})"
            for i, pid in enumerate(post_ids):
                post_params[f"pid{i}"] = pid
        else:
            frag, like_params = _build_or_like(
                ["posts.title", "posts.content", "posts.tags", "users.nickname"], terms
            )
            post_filter = f" AND ({frag})"
            post_params.update(like_params)

    post_params["limit"] = limit * 5 if terms else limit
    posts = db.session.execute(
        db.text(
            f"""
            SELECT
                posts.id,
                posts.title,
                posts.content,
                posts.tags AS tag,
                posts.created_at,
                posts.view_count,
                users.id AS user_id,
                users.nickname AS username,
                (
                    SELECT COUNT(*)
                    FROM comments
                    WHERE comments.post_id = posts.id
                      AND comments.visibility = 'public'
                      AND comments.deleted_at IS NULL
                ) AS comment_count,
                (
                    SELECT COUNT(*)
                    FROM post_likes
                    WHERE post_likes.post_id = posts.id
                ) AS like_count
            FROM posts
            JOIN users ON posts.user_id = users.id
            WHERE 1 = 1
            {post_filter}
            ORDER BY posts.created_at DESC, posts.id DESC
            LIMIT :limit
            """
        ),
        post_params,
    ).all()
    posts = [dict(row._mapping) for row in posts]
    posts = ai_relevance_sort(posts, terms, ("title", "content", "tag", "username"), limit)

    # ── 评论 ──
    comment_params: dict[str, Any] = {}
    comment_filter = ""
    if terms:
        comment_ids = _fts_record_ids("comment", terms, limit * 5)
        if comment_ids:
            placeholders = ", ".join(f":cid{i}" for i in range(len(comment_ids)))
            comment_filter = f" AND comments.id IN ({placeholders})"
            for i, cid in enumerate(comment_ids):
                comment_params[f"cid{i}"] = cid
        else:
            frag, like_params = _build_or_like(
                ["comments.content", "posts.title", "users.nickname"], terms
            )
            comment_filter = f" AND ({frag})"
            comment_params.update(like_params)

    comment_params["limit"] = limit * 5 if terms else limit
    comments = db.session.execute(
        db.text(
            f"""
            SELECT
                comments.id,
                comments.post_id,
                comments.content,
                comments.created_at,
                posts.title AS post_title,
                users.nickname AS username
            FROM comments
            JOIN posts ON comments.post_id = posts.id
            JOIN users ON comments.user_id = users.id
            WHERE 1 = 1
              AND comments.visibility = 'public'
            {comment_filter}
            ORDER BY comments.created_at DESC, comments.id DESC
            LIMIT :limit
            """
        ),
        comment_params,
    ).all()
    comments = [dict(row._mapping) for row in comments]
    comments = ai_relevance_sort(comments, terms, ("content", "post_title", "username"), limit)

    # ── 公告 ──
    announcement_params: dict[str, Any] = {}
    announcement_filter = ""
    if terms:
        announcement_ids = _fts_record_ids("announcement", terms, max(3, limit // 2) * 5)
        if announcement_ids:
            placeholders = ", ".join(f":aid{i}" for i in range(len(announcement_ids)))
            announcement_filter = f"WHERE id IN ({placeholders})"
            for i, aid in enumerate(announcement_ids):
                announcement_params[f"aid{i}"] = aid
        else:
            frag, like_params = _build_or_like(["title", "content"], terms)
            announcement_filter = f"WHERE {frag}"
            announcement_params.update(like_params)

    announcement_params["limit"] = max(3, limit // 2)
    announcements = db.session.execute(
        db.text(
            f"""
            SELECT id, title, content, created_at
            FROM announcements
            {announcement_filter}
            ORDER BY created_at DESC, id DESC
            LIMIT :limit
            """
        ),
        announcement_params,
    ).all()
    announcements = [dict(row._mapping) for row in announcements]

    # ── 用户（排除不可登录的系统账号和 AI 机器人）──
    user_where = "users.student_no NOT IN (:excluded_no1, :excluded_no2)"
    user_params: dict[str, Any] = {
        "excluded_no1": TREE_HOLE_SYSTEM_STUDENT_NO,
        "excluded_no2": BOT_SYSTEM_STUDENT_NO,
    }
    if terms:
        frag, like_params = _build_or_like(
            ["users.nickname", "user_profiles.signature", "posts.title", "posts.content", "posts.tags"],
            terms,
        )
        user_where += f" AND ({frag})"
        user_params.update(like_params)

    user_params["limit"] = limit
    users = db.session.execute(
        db.text(
            f"""
            SELECT
                users.id,
                users.nickname AS username,
                user_profiles.signature AS signature,
                COUNT(posts.id) AS post_count,
                COALESCE(SUM(posts.view_count), 0) AS total_views
            FROM users
            LEFT JOIN posts ON posts.user_id = users.id
            LEFT JOIN user_profiles ON users.id = user_profiles.user_id
            WHERE {user_where}
            GROUP BY users.id
            ORDER BY post_count DESC, total_views DESC, users.id DESC
            LIMIT :limit
            """
        ),
        user_params,
    ).all()
    users = [dict(row._mapping) for row in users]

    # ── 当前帖子 ──
    current_post = None
    current_post_comments: list[dict] = []
    if post_id:
        current_post = db.session.execute(
            db.text(
                """
                SELECT
                    posts.id,
                    posts.title,
                    posts.content,
                    posts.tags AS tag,
                    posts.created_at,
                    posts.view_count,
                    users.id AS user_id,
                    users.nickname AS username,
                    (
                        SELECT COUNT(*)
                        FROM comments
                        WHERE comments.post_id = posts.id
                          AND comments.visibility = 'public'
                          AND comments.deleted_at IS NULL
                    ) AS comment_count
                FROM posts
                JOIN users ON posts.user_id = users.id
                WHERE posts.id = :post_id
                """
            ),
            {"post_id": post_id},
        ).first()
        current_post = dict(current_post._mapping) if current_post else None

        cp_comments = db.session.execute(
            db.text(
                """
                SELECT comments.id, comments.post_id, comments.content,
                       comments.created_at, users.nickname AS username
                FROM comments
                JOIN users ON comments.user_id = users.id
                WHERE comments.post_id = :post_id
                  AND comments.visibility = 'public'
                ORDER BY comments.created_at ASC, comments.id ASC
                LIMIT 12
                """
            ),
            {"post_id": post_id},
        ).all()
        current_post_comments = [dict(row._mapping) for row in cp_comments]

    # ── 用户主页 ──
    profile_user = None
    profile_posts: list[dict] = []
    if profile_user_id:
        profile_user = db.session.execute(
            db.text(
                """
                SELECT id, nickname AS username, user_profiles.signature AS signature
                FROM users
                LEFT JOIN user_profiles ON users.id = user_profiles.user_id
                WHERE id = :profile_user_id
                """
            ),
            {"profile_user_id": profile_user_id},
        ).first()
        profile_user = dict(profile_user._mapping) if profile_user else None

        pp_rows = db.session.execute(
            db.text(
                """
                SELECT id, title, content, tags AS tag, created_at, view_count
                FROM posts
                WHERE user_id = :profile_user_id
                ORDER BY created_at DESC, id DESC
                LIMIT 8
                """
            ),
            {"profile_user_id": profile_user_id},
        ).all()
        profile_posts = [dict(row._mapping) for row in pp_rows]

    return {
        "posts": posts,
        "comments": comments,
        "announcements": announcements,
        "users": users,
        "current_post": current_post,
        "current_post_comments": current_post_comments,
        "profile_user": profile_user,
        "profile_posts": profile_posts,
    }
