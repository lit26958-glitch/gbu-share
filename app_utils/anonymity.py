"""匿名树洞：身份脱敏（mask）工具。

设计要点：
- 真实 user_id / avatar / nickname 永远在数据库里不动；
  只在渲染层把它们替换成稳定假名 + 假头像。
- 同一帖里同一用户永远是同一个假名（每帖独立假名）：
  一个用户在不同匿名贴里假名不同，但同一帖里 1 楼和回复 5 楼能对得上。
- 本人查看自己的匿名贴 / 管理员查看 → 不 mask（带 _show_real_identity
  标记，模板用它来展示「仅自己可见」/「管理员视图」角标）。

包含：
- is_anonymous_post / make_alias / mask_post_for_view / mask_comment_for_view
- _scrub_anonymous_from_ai_context：给 AI 上下文做匿名脱敏
"""

import hashlib
from contextlib import closing

import database as db

from .constants import ANONYMOUS_TAG
from .tags import split_post_tags
from .time_text import row_to_dict


# 假名词典：12 个柔和的形容词 + 4 位 hex 后缀 = 196k+ 种组合，
# 同一帖里两个不同用户撞名概率可忽略。
_ANON_NOUNS = [
    "夜行者", "树洞猫", "无名氏", "深夜居民", "路过的", "小透明",
    "匿名鱼", "纸飞机", "夜风", "便签条", "走廊回声", "未署名",
]


def _row_field(row, *names):
    """从 dict 或 sqlite Row 里取第一个非空字段。两种类型 API 不一样，统一一下。"""

    if row is None:
        return ""

    if isinstance(row, dict):
        for name in names:
            value = row.get(name)
            if value:
                return value
        return ""

    # sqlite.Row：必须用 [] 访问，KeyError 才说明列不存在
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    for name in names:
        if name in keys:
            value = row[name]
            if value:
                return value
    return ""


def is_anonymous_post(post):
    """判断一个 post（dict 或 sqlite Row）是不是匿名树洞贴。"""

    if post is None:
        return False

    raw = _row_field(post, "tag", "tags")
    return ANONYMOUS_TAG in split_post_tags(raw or "")


def make_alias(post_id, user_id):
    """同一帖里同一用户永远是同一个假名。"""

    if post_id is None or user_id is None:
        return "匿名用户"

    digest = hashlib.md5(f"anon:{post_id}:{user_id}".encode("utf-8")).hexdigest()
    noun = _ANON_NOUNS[int(digest[:2], 16) % len(_ANON_NOUNS)]
    suffix = digest[2:6].upper()
    return f"{noun}#{suffix}"


def _can_see_real_identity(author_user_id, viewer_user_id):
    """本人查看自己的匿名贴、管理员查看任何匿名贴 → 看到真实身份。"""

    if author_user_id is None:
        return False
    if viewer_user_id is not None and int(viewer_user_id) == int(author_user_id):
        return True
    if db.is_admin(viewer_user_id):
        return True
    return False


def mask_post_for_view(post_dict, viewer_user_id):
    """对一个帖子卡片 dict 做匿名脱敏。

    输入是上层组装好准备给模板的 dict（含 username/avatar/user_id），
    就地修改并返回。如果本人/管理员查看 → 加 _show_real_identity 标记。
    """

    if not post_dict.get("is_anonymous"):
        return post_dict

    author_id = post_dict.get("user_id")

    # 表白墙模式：树洞贴的真实作者就是「🌳 树洞君」系统账号，本身就是公开身份，
    # 不需要 mask（也不应该 mask —— 否则首页瀑布流上每张树洞卡片都变成"路过的#XXXX"，
    # 反而失去了"统一由树洞君代发"的视觉锚点）。
    if db.is_system_tree_hole_user(author_id):
        return post_dict

    # 兼容路径：以前用户直接用匿名 tag 发的老帖，作者是真实用户。
    # 这种贴现在已经无法新创建（normalize_post_tags 过滤掉了），但库里可能还有。
    if _can_see_real_identity(author_id, viewer_user_id):
        post_dict["_show_real_identity"] = True
        return post_dict

    post_dict["username"] = make_alias(post_dict.get("id"), author_id)
    post_dict["avatar"] = ""
    post_dict["user_id"] = None
    return post_dict


def mask_comment_for_view(comment_dict, post, post_author_id, viewer_user_id):
    """评论作者的脱敏（表白墙模式）。

    规则（参考 COLLAB_NOTES §13）：
    - 普通评论一律实名展示，不做任何 mask。
    - 仅当 comment.posted_as_submitter == 1（即原投稿人勾选了「以投稿人身份评论」）
      且当前查看者既不是投稿人本人、也不是站点管理员时，才把作者位换成「🌟 投稿人」。
    """

    posted_as_submitter = bool(comment_dict.get("posted_as_submitter"))
    if not posted_as_submitter:
        # 普通评论，永远实名
        return comment_dict

    author_id = comment_dict.get("user_id")

    # 投稿人本人 / 站点管理员：看到真实身份 + 加「投稿人」标记，但保留头像可点
    if _can_see_real_identity(author_id, viewer_user_id):
        comment_dict["_show_real_identity"] = True
        comment_dict["_is_op"] = True
        return comment_dict

    # 其他人看到：「🌟 投稿人」，头像不可点，没有任何能反查身份的线索
    comment_dict["username"] = "🌟 投稿人"
    comment_dict["_is_op"] = True
    comment_dict["avatar"] = ""
    comment_dict["user_id"] = None
    return comment_dict


# 为了让 AI 上下文里也不泄露匿名贴作者，先建一份「匿名贴 id 集合」，
# 然后把命中的帖子/评论的 username 替换成"匿名用户"。
# 注意：评论关联的 post_id 需要查找一下，否则我们没法知道这条评论是不是发在匿名贴里。

def _scrub_anonymous_from_ai_context(raw_context):
    """AI 看到的内容也要走匿名规则。

    AI 是给所有登录用户用的，绝对不能让它意外泄露匿名贴作者。
    """

    if not raw_context:
        return raw_context

    # 收集本次上下文里出现的所有 post id，一次性查它们是不是匿名贴
    candidate_ids = set()
    for key in ("posts", "profile_posts"):
        for post in raw_context.get(key) or []:
            pid = post["id"] if "id" in post.keys() else None
            if pid is not None:
                candidate_ids.add(pid)
    for comment in raw_context.get("comments") or []:
        pid = comment["post_id"] if "post_id" in comment.keys() else None
        if pid is not None:
            candidate_ids.add(pid)
    for comment in raw_context.get("current_post_comments") or []:
        pid = comment["post_id"] if "post_id" in comment.keys() else None
        if pid is not None:
            candidate_ids.add(pid)
    current_post = raw_context.get("current_post")
    if current_post is not None:
        cid = current_post["id"] if "id" in current_post.keys() else None
        if cid is not None:
            candidate_ids.add(cid)

    if not candidate_ids:
        return raw_context

    anon_post_ids = set()
    with closing(db.get_db_connection()) as conn:
        placeholders = ",".join("?" * len(candidate_ids))
        rows = conn.execute(
            f"SELECT id, tags FROM posts WHERE id IN ({placeholders})",
            list(candidate_ids),
        ).fetchall()
        for row in rows:
            if ANONYMOUS_TAG in split_post_tags(row["tags"] or ""):
                anon_post_ids.add(row["id"])

    if not anon_post_ids:
        return raw_context

    # sqlite Row 是不可变的，要包一层 dict 才能改字段
    def _scrub_row(row, *, post_id_key, hide_user=True):
        d = row_to_dict(row)
        if d.get(post_id_key) in anon_post_ids:
            if hide_user:
                d["username"] = "匿名用户"
        return d

    if raw_context.get("posts"):
        raw_context["posts"] = [_scrub_row(p, post_id_key="id") for p in raw_context["posts"]]
    if raw_context.get("profile_posts"):
        raw_context["profile_posts"] = [_scrub_row(p, post_id_key="id") for p in raw_context["profile_posts"]]
    if raw_context.get("comments"):
        raw_context["comments"] = [_scrub_row(c, post_id_key="post_id") for c in raw_context["comments"]]
    if raw_context.get("current_post_comments"):
        raw_context["current_post_comments"] = [
            _scrub_row(c, post_id_key="post_id") for c in raw_context["current_post_comments"]
        ]
    if raw_context.get("current_post"):
        raw_context["current_post"] = _scrub_row(raw_context["current_post"], post_id_key="id")

    return raw_context
