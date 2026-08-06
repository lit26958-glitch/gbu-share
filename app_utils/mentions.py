"""评论 @ 功能的共享工具。

只放纯解析逻辑（不碰 DB）。DB 相关 helper 见 ``database.py``：
- ``get_user_id_by_username(name)``
- ``list_post_participants(post_id)``
- ``get_mentions_for_post(post_id)`` / ``get_comment_mentions(comment_id)``
- ``can_view_private_comment(comment_row, viewer_user_id)``

@ 约束（COLLAB_NOTES §17）：
- 仅普通帖可用，树洞贴一律禁用（路由层拦截）。
- 候选 = 楼主 + 已评论用户；不暴露全站用户列表。
- 命中且本帖参与过才有效；未命中 / 已退出的留作纯文本，不变链接、不发通知。
"""

import re


# 昵称允许字符：中英数 + 下划线 + 中文标点常见区段（与 register.py 的昵称校验保持一致）。
# 末尾以「空白 / 中文标点 / 英文标点 / 字符串结束」为分隔，避免吃掉用户后续输入。
# 「@」前必须是字符串首或非昵称字符，防止匹配 email/URL 等场景。
_MENTION_PATTERN = re.compile(
    r"(?:(?<=^)|(?<=[\s　、-〿＀-￯,.!?;:()\[\]{}<>'\"`~]))"
    r"@([A-Za-z0-9_一-龥]{1,32})",
)


def extract_mention_names(text):
    """从评论原文里抽出 @ 后跟的昵称（不带 @），按出现顺序、去重保留次序。

    返回 list[str]。不查 DB —— 由调用方再去 ``get_user_id_by_username`` 校验。
    """

    text = str(text or "")
    if "@" not in text:
        return []

    seen = set()
    result = []
    for match in _MENTION_PATTERN.finditer(text):
        name = match.group(1)
        if name in seen:
            continue
        seen.add(name)
        result.append(name)
    return result


def resolve_mentions(text, allowed_users):
    """把 ``extract_mention_names`` 的结果按 allowed_users 过滤成 [{id, username}, ...]。

    allowed_users: ``database.list_post_participants(post_id)`` 的返回值。
    昵称必须严格匹配 allowed_users 里的某条 username 才算命中；
    其它的（不存在 / 不在本帖参与过 / 拼错）保留为纯文本，不发通知。
    """

    if not text:
        return []

    by_name = {u["username"]: int(u["id"]) for u in (allowed_users or [])}
    out = []
    seen = set()
    for name in extract_mention_names(text):
        uid = by_name.get(name)
        if uid is None or uid in seen:
            continue
        seen.add(uid)
        out.append({"id": uid, "username": name})
    return out
