"""首页热门栏算法：今日热议 / 本周最赞 / 新人发帖。

设计要点：
- 三栏候选窗口不同，避免一篇老爆款帖同时霸占多个位置。
- 算法各自有侧重点，不是把同一个 heat_score 切几刀。
- 列表里不和正在显示的「每日推荐 / 当前页帖子」做强排重，
  因为本来就是「热门切片」，重复出现反而强化了"它确实热"。

build_post_stats 也放这里，因为它是 build_hot_strip 的直接依赖；
其它路由模块需要它时直接 from app_utils.hot_strip import build_post_stats。
"""

from collections import defaultdict
from datetime import datetime, timedelta

import database as db

from .anonymity import is_anonymous_post, mask_post_for_view
from .avatars import normalize_avatar_path
from .constants import DEFAULT_POST_TAG
from .tags import build_topic_badges
from .time_text import parse_time, rows_to_list, safe_int


# 首页热门栏每栏展示多少条；详情页用 HOT_STRIP_DETAIL_LIMIT
HOT_STRIP_LIMIT = 5
HOT_STRIP_DETAIL_LIMIT = 20

# 「新人」的定义：到目前为止总发帖数不超过 N 篇
HOT_STRIP_NEWBIE_POST_THRESHOLD = 3


def build_post_stats(post):
    """
    获取帖子统计数据：
    - 浏览量
    - 评论数
    - 点赞数
    - 热度分
    """

    post_id = post["id"]

    view_count = safe_int(post.get("view_count"))
    if post.get("comment_count") is None:
        comment_count = len(rows_to_list(db.get_comments_by_post_id(post_id)))
    else:
        comment_count = safe_int(post.get("comment_count"))
    # Do not evaluate a database fallback when the list query already supplied this value.
    like_raw = post.get("like_count")
    if like_raw is None:
        like_count = db.get_like_count("post", str(post_id))
    else:
        like_count = safe_int(like_raw)

    heat_score = view_count * 0.2 + comment_count * 0.3 + like_count * 0.5

    return {
        "view_count": view_count,
        "comment_count": comment_count,
        "like_count": like_count,
        "heat_score": heat_score,
    }


def _enrich_post_for_hot_strip(post):
    """补齐排序需要的字段；返回 dict 副本。"""

    item = dict(post)
    item.update(build_post_stats(post))
    item["created_time"] = parse_time(post.get("created_at", ""))
    return item


def build_hot_strip(posts, limit=HOT_STRIP_LIMIT):
    """生成首页热门栏三组数据。

    返回结构：
        [
            {"key": "today", "label": "🔥 今日热议", ...,
             "items": [post_card_dict, ...]},
            {"key": "weekly_likes", ...},
            {"key": "newbie", ...},
        ]

    posts 是已经从 db.get_all_posts() 拿到的全部帖子，函数自己再补齐统计字段。
    """

    now = datetime.now()
    day_ago = now - timedelta(days=1)
    week_ago = now - timedelta(days=7)
    fortnight_ago = now - timedelta(days=14)

    # 先一次性补齐每条帖子的统计与时间，避免每个栏目重新算一遍
    enriched = []
    for post in posts:
        item = _enrich_post_for_hot_strip(post)
        if item["created_time"] is None:
            continue
        enriched.append(item)

    # ---------- 1) 今日热议：过去 24h 内、评论最热 ----------
    # 公式：comment * 2 + like * 1 + view * 0.05
    # 评论权重最高，因为「热议」本质是有人在回帖、在吵；
    # view 给一个很轻的权重，避免 0 评论 0 赞但被刷了流量的帖混进来。
    def today_score(item):
        return (
            item["comment_count"] * 2
            + item["like_count"] * 1
            + item["view_count"] * 0.05
        )

    today_pool = [item for item in enriched if item["created_time"] >= day_ago]
    today_pool.sort(
        key=lambda it: (today_score(it), it["created_time"], it["id"]),
        reverse=True,
    )
    today_items = today_pool[:limit]
    for item in today_items:
        item["hot_metric"] = f"💬 {item['comment_count']} · 👍 {item['like_count']}"

    # ---------- 2) 本周最赞：过去 7 天内、按点赞数 ----------
    # 这一栏专门给「质量被认可」的内容露出；
    # 只看 like_count，平手再看时间，让讨论激烈但低赞的帖留给「今日热议」。
    weekly_pool = [item for item in enriched if item["created_time"] >= week_ago]
    weekly_pool.sort(
        key=lambda it: (it["like_count"], it["created_time"], it["id"]),
        reverse=True,
    )
    # 0 赞的帖子塞进「本周最赞」毫无意义，过滤掉
    weekly_items = [it for it in weekly_pool if it["like_count"] > 0][:limit]
    for item in weekly_items:
        item["hot_metric"] = f"👍 {item['like_count']} 赞"

    # ---------- 3) 新人发帖：作者总发帖 ≤ 阈值，按时间倒序 ----------
    # 这一栏不和老用户拼热度——拼也拼不过——而是用「最近 + 新人」给曝光。
    # 老用户的爆款会占据其它栏目，这里专门给冷启动用户一个露脸位置。
    post_count_by_user = defaultdict(int)
    for post in posts:
        uid = post.get("user_id")
        if uid is not None:
            post_count_by_user[uid] += 1

    newbie_pool = [
        item
        for item in enriched
        if item["created_time"] >= fortnight_ago
        and post_count_by_user.get(item.get("user_id"), 0) <= HOT_STRIP_NEWBIE_POST_THRESHOLD
    ]
    newbie_pool.sort(
        key=lambda it: (it["created_time"], it["id"]),
        reverse=True,
    )
    newbie_items = newbie_pool[:limit]
    # 每位新人最多出现一次，避免一个新人连发 3 帖把整栏占满
    seen_users = set()
    deduped_newbie = []
    for item in newbie_items:
        uid = item.get("user_id")
        if uid in seen_users:
            continue
        seen_users.add(uid)
        deduped_newbie.append(item)
    newbie_items = deduped_newbie
    for item in newbie_items:
        item["hot_metric"] = (
            f"🆕 第 {post_count_by_user.get(item.get('user_id'), 1)} 帖"
        )

    sections = [
        {
            "key": "today",
            "label": "今日热议",
            "icon": "🔥",
            "hint": "24 小时内评论最热",
            "cards": today_items,
        },
        {
            "key": "weekly_likes",
            "label": "本周最赞",
            "icon": "👍",
            "hint": "7 天内最被认可",
            "cards": weekly_items,
        },
        {
            "key": "newbie",
            "label": "新人发帖",
            "icon": "🌱",
            "hint": "扶持新作者露脸",
            "cards": newbie_items,
        },
    ]

    # 把卡片字段精简成模板要的样子，避免把全部 db 字段灌进 jinja。
    # 注意：键名用 "cards" 而不是 "items"，因为 Jinja 在 dict 上访问 .items
    # 会优先匹配到 dict.items() 方法。
    # 注意：这里只组装卡片字段、打上 is_anonymous 标记，
    # 真正的 mask（替换 username/avatar/user_id）在调用处做，
    # 因为 mask 需要知道 viewer_user_id（session），
    # 而 build_hot_strip 是纯函数、不依赖请求上下文。
    for section in sections:
        rendered = []
        for item in section["cards"]:
            rendered.append(
                {
                    "id": item["id"],
                    "title": item.get("title", ""),
                    "username": item.get("username", "未知用户"),
                    "user_id": item.get("user_id"),
                    "avatar": normalize_avatar_path(item.get("avatar")),
                    "tag": item.get("tag", "") or DEFAULT_POST_TAG,
                    "tag_badges": build_topic_badges(item.get("tag", "")),
                    "created_at": item.get("created_at", ""),
                    "view_count": item["view_count"],
                    "comment_count": item["comment_count"],
                    "like_count": item["like_count"],
                    "hot_metric": item["hot_metric"],
                    "is_anonymous": is_anonymous_post(item),
                }
            )
        section["cards"] = rendered

    return sections


def mask_hot_strip_sections(sections, viewer_user_id):
    """对 build_hot_strip 返回的 sections 做匿名脱敏。

    单独函数：详情页 /hot/<key> 和首页都要用。
    """

    for section in sections:
        section["cards"] = [
            mask_post_for_view(card, viewer_user_id)
            for card in section["cards"]
        ]
    return sections
