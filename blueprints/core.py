"""core blueprint: 首页、标签跳转、热门栏详情、自动头像 SVG。

路由：
- GET /                       -> core.index
- GET /tag/<tag_name>         -> core.tag         （重定向到 / 带 tag 参数）
- GET /hot/<section_key>      -> core.hot_section
- GET /avatar/auto/<token>.svg -> core.auto_avatar

依赖：
- app_utils.constants 各种常量
- app_utils.tags / app_utils.hot_strip / app_utils.anonymity / app_utils.avatars
- app_utils.runtime_state._AVATAR_SEED_CACHE （自动头像 token → seed 缓存）
"""

from flask import Blueprint, Response, flash, redirect, render_template, request, session, url_for

import database as db

from app_utils.anonymity import is_anonymous_post, mask_post_for_view
from app_utils.avatars import (
    get_user_avatar_path,
    normalize_avatar_path,
    render_auto_avatar_svg,
)
from app_utils.back_link import resolve_search_back_link
from app_utils.constants import (
    DEFAULT_POST_TAG,
    POST_SORT_OPTIONS,
    POSTS_PER_PAGE,
    SEARCH_SCOPES,
)
from app_utils.hot_strip import (
    HOT_STRIP_DETAIL_LIMIT,
    build_hot_strip,
    build_post_stats,
    mask_hot_strip_sections,
)
from app_utils.runtime_state import _AVATAR_SEED_CACHE
from app_utils.tags import build_topic_badges, get_topic_meta, split_post_images
from app_utils.time_text import rows_to_list, safe_int
from app_utils.uploads import build_post_attachment_view


bp = Blueprint("core", __name__)


@bp.route("/")
def index():
    """首页：帖子列表、搜索、推荐、公告。"""

    keyword = request.args.get("keyword", "").strip()
    search_scope = request.args.get("search_scope", "all").strip()
    if search_scope not in SEARCH_SCOPES:
        search_scope = "all"
    sort_order = request.args.get("sort", "latest").strip()
    if sort_order not in POST_SORT_OPTIONS:
        sort_order = "latest"
    current_tag = request.args.get("tag", "").strip() or "全部帖子"
    page = max(safe_int(request.args.get("page"), 1), 1)
    db_tag = None if current_tag == "全部帖子" else current_tag

    all_posts = rows_to_list(db.get_all_posts())
    hot_strip_sections = mask_hot_strip_sections(
        build_hot_strip(all_posts), session.get("user_id")
    )
    total_posts = db.count_posts(
        tag=db_tag,
        keyword=keyword,
        search_scope=search_scope,
    )
    total_pages = max((total_posts + POSTS_PER_PAGE - 1) // POSTS_PER_PAGE, 1)

    if page > total_pages:
        page = total_pages

    page_posts = rows_to_list(
        db.get_posts_page(
            tag=db_tag,
            keyword=keyword,
            search_scope=search_scope,
            sort_order=sort_order,
            limit=POSTS_PER_PAGE,
            offset=(page - 1) * POSTS_PER_PAGE,
        )
    )

    posts = []

    for post in page_posts:
        stats = build_post_stats(post)
        attachment = build_post_attachment_view(post)
        # 给瀑布流卡片用的内容摘要：去掉换行后取前 80 个字符。
        # 这样纯文字帖不至于太空，有图的帖子也不会因摘要过长把卡片撑得很高。
        raw_content = str(post.get("content", "") or "").strip()
        excerpt = " ".join(raw_content.split())
        if len(excerpt) > 80:
            excerpt = excerpt[:80] + "…"

        post_card = {
            "id": post["id"],
            "title": post.get("title", ""),
            "excerpt": excerpt,
            "username": post.get("username", "未知用户"),
            "user_id": post.get("user_id"),
            "avatar": normalize_avatar_path(post.get("avatar")),
            "tag": post.get("tag", "") or DEFAULT_POST_TAG,
            "images": split_post_images(post.get("images", "")),
            "created_at": post.get("created_at", ""),
            "view_count": stats["view_count"],
            "comment_count": stats["comment_count"],
            "like_count": stats["like_count"],
            "has_attachment": attachment is not None,
            "attachment_filename": attachment["filename"] if attachment else "",
            "has_poll": bool(post.get("has_poll")),
            "tag_badges": build_topic_badges(post.get("tag", "")),
            "is_topic_pinned": False,
            "is_anonymous": is_anonymous_post(post),
        }
        posts.append(mask_post_for_view(post_card, session.get("user_id")))

    topic_pinned_posts = []

    if db_tag and page == 1:
        pinned_ids = set()

        for post in rows_to_list(db.get_pinned_posts_by_tag(db_tag, limit=3)):
            stats = build_post_stats(post)
            pinned_ids.add(post["id"])
            pinned_card = {
                "id": post["id"],
                "title": post.get("title", ""),
                "username": post.get("username", "未知用户"),
                "user_id": post.get("user_id"),
                "avatar": get_user_avatar_path(post.get("user_id")),
                "tag": post.get("tag", "") or DEFAULT_POST_TAG,
                "tag_badges": build_topic_badges(post.get("tag", "")),
                "created_at": post.get("created_at", ""),
                "view_count": stats["view_count"],
                "comment_count": stats["comment_count"],
                "like_count": stats["like_count"],
                "is_topic_pinned": True,
                "is_anonymous": is_anonymous_post(post),
            }
            topic_pinned_posts.append(
                mask_post_for_view(pinned_card, session.get("user_id"))
            )

        posts = [post for post in posts if post["id"] not in pinned_ids]

    search_summary = None
    if keyword or current_tag != "全部帖子":
        search_summary = {
            "keyword": keyword,
            "scope_label": SEARCH_SCOPES[search_scope],
            "tag": current_tag,
            "total_posts": total_posts,
        }

    search_back_link = resolve_search_back_link() if search_summary else None

    pinned_announcements = rows_to_list(db.get_pinned_announcements(limit=3))
    announcement_slots = pinned_announcements + [None] * max(0, 3 - len(pinned_announcements))

    return render_template(
        "index.html",
        posts=posts,
        keyword=keyword,
        search_scope=search_scope,
        search_scope_label=SEARCH_SCOPES[search_scope],
        search_scopes=SEARCH_SCOPES,
        sort_order=sort_order,
        sort_options=POST_SORT_OPTIONS,
        current_tag=current_tag,
        current_topic_meta=get_topic_meta(current_tag) if current_tag != "全部帖子" else None,
        search_summary=search_summary,
        search_back_link=search_back_link,
        pagination={
            "page": page,
            "total_pages": total_pages,
            "has_prev": page > 1,
            "has_next": page < total_pages,
            "prev_page": page - 1,
            "next_page": page + 1,
            "total_posts": total_posts,
        },
        pinned_announcements=pinned_announcements,
        announcement_slots=announcement_slots,
        topic_pinned_posts=topic_pinned_posts,
        current_user_admin=db.is_admin(session.get("user_id")),
        hot_strip_sections=hot_strip_sections,
    )


@bp.route("/tag/<tag_name>")
def tag(tag_name):
    """标签页：跳回首页并带上 tag 参数。"""

    return redirect(url_for("core.index", tag=tag_name))


@bp.route("/hot/<section_key>")
def hot_section(section_key):
    """热门栏「更多 →」详情页：单栏展示完整 Top N。"""

    all_posts = rows_to_list(db.get_all_posts())
    sections = mask_hot_strip_sections(
        build_hot_strip(all_posts, limit=HOT_STRIP_DETAIL_LIMIT),
        session.get("user_id"),
    )

    target = next((s for s in sections if s["key"] == section_key), None)

    if target is None:
        flash("找不到该热门栏目")
        return redirect(url_for("core.index"))

    return render_template(
        "hot_section.html",
        section=target,
    )


@bp.route("/avatar/auto/<token>.svg")
def auto_avatar(token):
    """根据 token 渲染自动头像 SVG。

    seed 在生成 URL 时被注入到 _AVATAR_SEED_CACHE，
    丢失时（例如进程重启后第一次访问）就用 token 自己当 seed，
    颜色仍然稳定，只是首字符会变成 '·'。
    """

    seed = _AVATAR_SEED_CACHE.get(token, token)
    svg = render_auto_avatar_svg(seed)
    response = Response(svg, mimetype="image/svg+xml")
    # 头像内容由 seed 决定，可以放心长缓存
    response.headers["Cache-Control"] = "public, max-age=604800"
    return response
