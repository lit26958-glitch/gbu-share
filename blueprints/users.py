"""users blueprint: 用户主页、签名、头像/背景上传、关注、通知中心。

路由：
- GET  /user/<int:user_id>              -> users.profile
- GET  /user/<int:user_id>/following    -> users.following
- GET  /user/<int:user_id>/followers    -> users.followers
- POST /follow/<int:user_id>            -> users.follow
- POST /unfollow/<int:user_id>          -> users.unfollow
- POST /user/signature                  -> users.signature
- POST /user/media                      -> users.upload_media
- GET  /notifications                   -> users.notifications
- GET  /notifications/<int:notif_id>    -> users.open_notification  （标已读 + 跳目标）
- POST /notifications/read              -> users.mark_notifications_read  （可选 type=）

签名 / 关注 / 关注列表 这几个 DB helper 是用户子系统专用的，没有跨 blueprint 调用，
直接定义在本模块。
"""

from collections import defaultdict
from contextlib import closing

from flask import (
    Blueprint,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import database as db

from app_utils.anonymity import is_anonymous_post
from app_utils.avatars import (
    get_user_avatar_path,
    get_user_background_path,
)
from app_utils.constants import (
    DEFAULT_POST_TAG,
    USER_AVATAR_STATIC_PREFIX,
    USER_AVATAR_UPLOAD_DIR,
    USER_BACKGROUND_STATIC_PREFIX,
    USER_BACKGROUND_UPLOAD_DIR,
)
from app_utils.hot_strip import build_post_stats
from app_utils.notifications import notification_actor_name
from app_utils.tags import build_topic_badges, get_topic_meta, split_post_images, split_post_tags
from app_utils.time_text import row_to_dict, rows_to_list, safe_int
from app_utils.uploads import (
    build_post_attachment_view,
    save_cropped_avatar_data,
    save_cropped_background_data,
    save_single_image,
)


bp = Blueprint("users", __name__)


# =====================================================
# 本模块私有的 DB helper
# =====================================================
# 这些函数只服务于 users blueprint 的路由，没有跨 blueprint 调用，
# 因此就放在这里而不是 app_utils/。

def get_signature(user_id):
    """获取用户个性签名。"""

    with closing(db.get_db_connection()) as conn:
        row = conn.execute(
            """
            SELECT signature
            FROM user_profiles
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()

    if row is None:
        return ""

    return row["signature"]


def set_signature(user_id, signature):
    """设置用户个性签名。"""

    signature = str(signature or "").strip()

    with closing(db.get_db_connection()) as conn:
        conn.execute(
            """
            INSERT INTO user_profiles (user_id, signature)
            VALUES (?, ?)
            ON CONFLICT(user_id)
            DO UPDATE SET signature = excluded.signature
            """,
            (user_id, signature),
        )
        conn.commit()


def follow_user(follower_id, following_id):
    """关注用户。"""

    if int(follower_id) == int(following_id):
        return False

    try:
        with closing(db.get_db_connection()) as conn:
            conn.execute(
                """
                INSERT INTO follows (follower_id, following_id)
                VALUES (?, ?)
                """,
                (follower_id, following_id),
            )
            conn.commit()
            return True

    except Exception:
        return False


def unfollow_user(follower_id, following_id):
    """取消关注用户。"""

    with closing(db.get_db_connection()) as conn:
        conn.execute(
            """
            DELETE FROM follows
            WHERE follower_id = ?
            AND following_id = ?
            """,
            (follower_id, following_id),
        )
        conn.commit()


def is_following(follower_id, following_id):
    """判断当前用户是否关注了某个用户。"""

    if follower_id is None:
        return False

    with closing(db.get_db_connection()) as conn:
        row = conn.execute(
            """
            SELECT id
            FROM follows
            WHERE follower_id = ?
            AND following_id = ?
            """,
            (follower_id, following_id),
        ).fetchone()

    return row is not None


def get_follow_counts(user_id):
    """获取关注数和粉丝数。"""

    with closing(db.get_db_connection()) as conn:
        following_count = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM follows
            WHERE follower_id = ?
            """,
            (user_id,),
        ).fetchone()["count"]

        fan_count = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM follows
            WHERE following_id = ?
            """,
            (user_id,),
        ).fetchone()["count"]

    return following_count, fan_count


def _follow_list_users(user_id, *, role):
    """共用：拉「关注的人」或「粉丝」列表。role: "following" / "followers"."""

    if role == "following":
        sql = """
            SELECT users.id, users.username, users.avatar
            FROM follows
            JOIN users ON follows.following_id = users.id
            WHERE follows.follower_id = ?
            ORDER BY follows.created_at DESC
        """
    else:
        sql = """
            SELECT users.id, users.username, users.avatar
            FROM follows
            JOIN users ON follows.follower_id = users.id
            WHERE follows.following_id = ?
            ORDER BY follows.created_at DESC
        """

    with closing(db.get_db_connection()) as conn:
        rows = conn.execute(sql, (user_id,)).fetchall()

    users = []

    for row in rows_to_list(rows):
        uid = row["id"]
        users.append(
            {
                "id": uid,
                "username": row.get("username", "未知用户"),
                "avatar": get_user_avatar_path(uid),
                "signature": get_signature(uid) or "这个人很懒，什么都没写~",
            }
        )

    return users


def get_following_users(user_id):
    return _follow_list_users(user_id, role="following")


def get_follower_users(user_id):
    return _follow_list_users(user_id, role="followers")


# =====================================================
# 路由
# =====================================================

@bp.route("/user/<int:user_id>")
def profile(user_id):
    """用户主页。"""

    user = row_to_dict(db.get_user_by_id(user_id))

    if not user:
        return "<h2>用户不存在</h2>", 404

    user_posts = rows_to_list(db.get_posts_by_user(user_id))

    # 匿名树洞贴的可见性：
    # - 别人看 TA 的主页：完全过滤掉 TA 的匿名贴。
    # - 本人看自己的主页：保留匿名贴，模板里会加「仅自己可见」角标。
    viewer_id = session.get("user_id")
    is_self = viewer_id is not None and int(viewer_id) == int(user_id)
    if not is_self:
        user_posts = [post for post in user_posts if not is_anonymous_post(post)]

    following_count, fan_count = get_follow_counts(user_id)

    user_view = {
        "id": user["id"],
        "username": user.get("username", "未知用户"),
        "avatar": get_user_avatar_path(user_id),
        "background_image": get_user_background_path(user_id),
        "signature": get_signature(user_id) or "这个人很懒，什么都没写~",
        "post_count": len(user_posts),
        "total_likes": sum(
            db.get_like_count("post", str(post["id"]))
            for post in user_posts
        ),
        "total_views": sum(
            safe_int(post.get("view_count"))
            for post in user_posts
        ),
        "following_count": following_count,
        "fan_count": fan_count,
    }

    posts = []
    profile_topic_counts = defaultdict(int)

    for post in user_posts:
        stats = build_post_stats(post)
        attachment = build_post_attachment_view(post)
        poll = db.get_poll_results(post["id"], session.get("user_id"))

        for tag in split_post_tags(post.get("tag", "")):
            profile_topic_counts[tag] += 1

        posts.append(
            {
                "id": post["id"],
                "title": post.get("title", ""),
                "tag": post.get("tag", "") or DEFAULT_POST_TAG,
                "images": split_post_images(post.get("images", "")),
                "created_at": post.get("created_at", ""),
                "view_count": stats["view_count"],
                "comment_count": stats["comment_count"],
                "like_count": stats["like_count"],
                "has_attachment": attachment is not None,
                "has_poll": poll is not None,
                "profile_pinned": bool(safe_int(post.get("profile_pinned"))),
                "tag_badges": build_topic_badges(post.get("tag", "")),
                "is_anonymous": is_anonymous_post(post),
            }
        )

    profile_topics = []
    for tag, count in sorted(profile_topic_counts.items(), key=lambda item: item[1], reverse=True)[:3]:
        meta = get_topic_meta(tag)
        profile_topics.append(
            {
                "label": meta["label"],
                "icon": meta["icon"],
                "key": meta["key"],
                "count": count,
            }
        )

    user_view["total_comments"] = sum(post["comment_count"] for post in posts)
    user_view["top_topics"] = profile_topics
    user_view["featured_post"] = next(
        (post for post in posts if post["profile_pinned"]),
        posts[0] if posts else None,
    )

    return render_template(
        "user_profile.html",
        user=user_view,
        posts=posts,
        followed=is_following(session.get("user_id"), user_id),
        current_user_admin=db.is_admin(session.get("user_id")),
    )


# 未读折叠阈值：同 (type, post_id) ≥ 此值才合并成一条折叠卡片
# 低于此值原样平铺（被赞 1-2 次没必要让用户点一下"展开"）
NOTIFICATION_COLLAPSE_THRESHOLD = 3


def _notification_view_url(item):
    """决定单条通知点进去之后跳到哪里。

    举报类通知跳管理员中心；树洞待审跳树洞审核队列；被驳回的投稿回「我的投稿」。
    带 post_id 的跳帖子详情；其它兜底回首页。
    """

    notification_type = str(item.get("type", ""))

    if notification_type.startswith("admin_report"):
        return url_for("admin.notifications")
    if notification_type == "tree_hole_pending":
        return url_for("tree_hole.admin")
    if notification_type == "tree_hole_rejected":
        return url_for("tree_hole.my")
    if item.get("post_id"):
        return url_for("posts.detail", post_id=item["post_id"])
    return "/"


def _build_notification_views(raw_items):
    """把数据库原始行整理成模板需要的 dict 列表，已经带好 url 和 is_read。"""

    views = []
    for item in raw_items:
        views.append(
            {
                "id": item["id"],
                "message": item.get("message", ""),
                "type": item.get("type", ""),
                "url": _notification_view_url(item),
                "is_read": bool(safe_int(item.get("is_read"))),
                "created_at": item.get("created_at", ""),
                "post_title": item.get("post_title") or "",
                "post_id": item.get("post_id"),
            }
        )
    return views


def _group_unread_notifications(unread_views):
    """把未读列表按 (type, post_id) 分组；≥阈值折叠，< 阈值平铺。

    返回一个保持原时间顺序（最新在前）的渲染列表，每个元素是 dict：
      - {"kind": "single", "item": <view>}             # 平铺单条
      - {"kind": "group",  "type": ..., "post_id": ..., # 折叠卡片
         "count": N, "latest": <view>, "items": [...], "group_url": ...}

    决定一个桶折叠/平铺：以"桶里第一次出现的位置"为锚点，避免破坏时间顺序。
    """

    # 先扫一遍统计每个 (type, post_id) 的总数和首次出现位置
    buckets = {}  # key -> {"count": int, "first_idx": int, "items": [view, ...]}
    for idx, view in enumerate(unread_views):
        key = (view["type"], view.get("post_id"))
        bucket = buckets.setdefault(
            key, {"count": 0, "first_idx": idx, "items": []}
        )
        bucket["count"] += 1
        bucket["items"].append(view)

    # 再扫一遍，按原顺序输出；折叠桶只在 first_idx 那个位置渲染一次
    rendered = []
    seen_collapsed_keys = set()
    for idx, view in enumerate(unread_views):
        key = (view["type"], view.get("post_id"))
        bucket = buckets[key]
        if bucket["count"] >= NOTIFICATION_COLLAPSE_THRESHOLD:
            if key in seen_collapsed_keys:
                continue
            seen_collapsed_keys.add(key)
            latest = bucket["items"][0]  # 列表本身就是按时间倒序进来的
            # 折叠卡片整体点击的目标：和「最新一条」相同的 url
            rendered.append(
                {
                    "kind": "group",
                    "type": view["type"],
                    "post_id": view.get("post_id"),
                    "count": bucket["count"],
                    "latest": latest,
                    "items": bucket["items"],
                    "group_url": latest["url"],
                }
            )
        else:
            rendered.append({"kind": "single", "item": view})

    return rendered


@bp.route("/notifications")
def notifications():
    """当前用户的通知中心：未读折叠分组 + 已读线性。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    views = _build_notification_views(
        rows_to_list(db.get_notifications_by_user(session["user_id"], limit=80))
    )

    unread_views = [v for v in views if not v["is_read"]]
    read_views = [v for v in views if v["is_read"]]

    unread_rendered = _group_unread_notifications(unread_views)

    return render_template(
        "notifications.html",
        unread_rendered=unread_rendered,
        unread_count=len(unread_views),
        read_views=read_views,
        current_user_admin=db.is_admin(session.get("user_id")),
    )


@bp.route("/notifications/<int:notif_id>")
def open_notification(notif_id):
    """点开单条通知：先标已读，再 302 跳到通知对应的页面。

    设计：用 GET + 302（不需要 CSRF），等价于「点击带跟踪的链接」。
    越权防护在 db.mark_one_notification_read 内部按 recipient_id 卡。
    """

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    # 拉这条通知本身以拿到 url；先标已读再读 url 没意义，所以拉一次列表用
    # （列表 limit 默认 50，足够定位刚收到的通知；找不到就回中心页）
    rows = rows_to_list(db.get_notifications_by_user(session["user_id"], limit=80))
    item = next((row for row in rows if int(row["id"]) == int(notif_id)), None)
    if item is None:
        flash("通知不存在或已过期")
        return redirect(url_for("users.notifications"))

    db.mark_one_notification_read(session["user_id"], notif_id)
    return redirect(_notification_view_url(item))


@bp.route("/notifications/read", methods=["POST"])
def mark_notifications_read():
    """全部已读，或仅清某一类（types 表单字段可重复）。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    # 表单可重复传 type=like_post&type=like_comment
    requested_types = [t.strip() for t in request.form.getlist("type") if t.strip()]

    if requested_types:
        db.mark_notifications_read(session["user_id"], types=requested_types)
        flash("已将该类通知全部标为已读")
    else:
        db.mark_notifications_read(session["user_id"])
        flash("通知已全部标记为已读")

    return redirect(url_for("users.notifications"))


@bp.route("/user/signature", methods=["POST"])
def signature():
    """修改个性签名。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    new_signature = request.form.get("signature", "").strip()
    set_signature(session["user_id"], new_signature)

    flash("签名已更新")
    return redirect(url_for("users.profile", user_id=session["user_id"]))


@bp.route("/user/media", methods=["POST"])
def upload_media():
    """上传头像或主页背景图。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    try:
        avatar_path = save_cropped_avatar_data(
            request.form.get("cropped_avatar_data", "")
        )

        if not avatar_path:
            avatar_path = save_single_image(
                file=request.files.get("avatar"),
                upload_dir=USER_AVATAR_UPLOAD_DIR,
                static_prefix=USER_AVATAR_STATIC_PREFIX,
            )

        background_path = save_cropped_background_data(
            request.form.get("cropped_background_data", "")
        )

        if not background_path:
            background_path = save_single_image(
                file=request.files.get("background_image"),
                upload_dir=USER_BACKGROUND_UPLOAD_DIR,
                static_prefix=USER_BACKGROUND_STATIC_PREFIX,
            )

    except ValueError as error:
        flash(str(error))
        return redirect(url_for("users.profile", user_id=session["user_id"]))

    if not avatar_path and not background_path:
        flash("请上传头像或主页背景图片")
        return redirect(url_for("users.profile", user_id=session["user_id"]))

    db.update_user_media(
        session["user_id"],
        avatar=avatar_path or None,
        background_image=background_path or None,
    )

    session["avatar"] = get_user_avatar_path(session["user_id"])

    flash("图片上传成功")
    return redirect(url_for("users.profile", user_id=session["user_id"]))


@bp.route("/follow/<int:user_id>", methods=["POST"])
def follow(user_id):
    """关注用户。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    followed = follow_user(
        follower_id=session["user_id"],
        following_id=user_id,
    )
    if followed:
        db.create_notification(
            recipient_id=user_id,
            actor_id=session["user_id"],
            notification_type="follow",
            message=f"{notification_actor_name()} 关注了你",
        )

    return redirect(url_for("users.profile", user_id=user_id))


@bp.route("/unfollow/<int:user_id>", methods=["POST"])
def unfollow(user_id):
    """取消关注用户。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    unfollow_user(
        follower_id=session["user_id"],
        following_id=user_id,
    )

    return redirect(url_for("users.profile", user_id=user_id))


@bp.route("/user/<int:user_id>/following")
def following(user_id):
    """用户关注的人。"""

    user = row_to_dict(db.get_user_by_id(user_id))

    if not user:
        return "<h2>用户不存在</h2>", 404

    return render_template(
        "follow_list.html",
        title=f"{user.get('username', '')} 关注的人",
        users=get_following_users(user_id),
        current_user_admin=db.is_admin(session.get("user_id")),
    )


@bp.route("/user/<int:user_id>/followers")
def followers(user_id):
    """用户粉丝列表。"""

    user = row_to_dict(db.get_user_by_id(user_id))

    if not user:
        return "<h2>用户不存在</h2>", 404

    return render_template(
        "follow_list.html",
        title=f"{user.get('username', '')} 的粉丝",
        users=get_follower_users(user_id),
        current_user_admin=db.is_admin(session.get("user_id")),
    )
