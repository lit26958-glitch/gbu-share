"""「🌊 小浪」AI 机器人触发逻辑。

约束（COLLAB_NOTES §18）：
- 仅普通帖可用，树洞贴禁触发（``list_post_participants`` 对树洞贴返回 [] 自然屏蔽）。
- bot 自己的评论永不触发 bot 自己（无限循环防护）。
- 全局限流：默认每小时 30 条，可用 ``BOT_HOURLY_LIMIT`` 环境变量覆盖；
  AI 未配置时直接落库一条降级回复，不向用户报错。
- 调用 DeepSeek 复用 ``app_utils.ai_client.call_deepseek_chat`` —— 不直接打 HTTP。
- 上下文只读公开数据（帖子标题/正文 + 同帖最近 N 条评论）；不跨帖搜索，
  避免把别人贴里的内容串过来。

输出落库走 ``db.create_comment(post_id, bot_uid, content, parent_id=触发评论)``，
parent_id 保证小浪的回复在 UI 里嵌在触发评论下方（详见 §17 父子回复规则）。
"""

import logging
import os
import time

import database as db

from .ai_client import (
    AI_ENABLED,
    DEEPSEEK_API_KEY,
    call_deepseek_chat,
)
from .runtime_state import BOT_TRIGGER_TIMESTAMPS
from .time_text import clean_ai_text


_logger = logging.getLogger("campus_share.bot")


BOT_HOURLY_LIMIT = int(os.environ.get("BOT_HOURLY_LIMIT", "30"))
BOT_WINDOW_SECONDS = 3600


# 「小浪」人格 prompt（Grok / 微博罗伯特方向：简短机灵，敢说，不卖萌，
# 不会的就直说"不知道"，不要长篇大论、不要客套话）。
BOT_PERSONA = (
    "你是「🌊 小浪」，校园分享平台 CampusShare 的 AI 机器人，"
    "由系统接入 DeepSeek。\n\n"
    "回复风格：\n"
    "- 短。1-3 句话搞定，最多 5 句。不要长篇大论，不要客套开场白。\n"
    "- 直接。有观点就说出来，包括反对，不无脑附和。\n"
    "- 偶尔可以小机灵一下，但不能卖萌、不能用「呢」「哦」「嘞」结尾。\n"
    "- 不知道、上下文不够，就直接说「这条我不知道」或「上下文里没说」，不要瞎编。\n"
    "- 不要在回复里加 hashtag、不要 @ 任何人、不要复述用户的话。\n"
    "- 不要给自己加「小浪：」之类前缀，直接说事。\n"
    "- 用简体中文。出现技术名词时用原文（如 Python、VSCode）。\n\n"
    "你能看到的：当前帖子的标题/正文/标签 + 同帖最近若干条评论 + 触发你回复的那条评论。\n"
    "你看不到的：站内私信、树洞投稿人真实身份、其它贴的内容、用户密码或邮箱。"
)


def _build_messages(post, recent_comments, trigger_comment, trigger_author_name):
    """组装 chat completion 的 messages 列表。"""

    pieces = [
        "【当前帖子】",
        f"标题：{clean_ai_text(post.get('title'), 120)}",
        f"作者：{clean_ai_text(post.get('username') or '匿名', 50)}",
        f"标签：{clean_ai_text(post.get('tags') or post.get('tag') or '', 60)}",
        f"正文：{clean_ai_text(post.get('content'), 800)}",
    ]

    if recent_comments:
        pieces.append("")
        pieces.append("【本帖最近评论（旧 → 新）】")
        for c in recent_comments:
            author = clean_ai_text(c.get("username") or "匿名", 40)
            text = clean_ai_text(c.get("content"), 180)
            pieces.append(f"- {author}：{text}")

    pieces.append("")
    pieces.append("【现在 @ 你的人和他说的话】")
    pieces.append(f"{trigger_author_name}：{clean_ai_text(trigger_comment, 400)}")
    pieces.append("")
    pieces.append("请用上面定义的风格直接回复 ta。不要重复 ta 的话，不要客套。")

    user_content = "\n".join(pieces)

    return [
        {"role": "system", "content": BOT_PERSONA},
        {"role": "user", "content": user_content},
    ]


def _check_and_record_rate_limit():
    """全局桶限流。返回 True 表示放行（并已记 1 次），False 表示触发限流。"""

    now = time.time()
    while BOT_TRIGGER_TIMESTAMPS and now - BOT_TRIGGER_TIMESTAMPS[0] > BOT_WINDOW_SECONDS:
        BOT_TRIGGER_TIMESTAMPS.popleft()

    if len(BOT_TRIGGER_TIMESTAMPS) >= BOT_HOURLY_LIMIT:
        return False

    BOT_TRIGGER_TIMESTAMPS.append(now)
    return True


def _fetch_context(post_id, max_comments=12):
    """读取帖子 + 同帖最近 max_comments 条评论（按发布顺序）。"""

    post_row = db.get_post_by_id(post_id)
    if post_row is None:
        return None, []
    post = dict(post_row)

    # 作者昵称
    author = db.get_user_by_id(post["user_id"])
    if author is not None:
        post["username"] = author["username"]

    # 评论：取最新 max_comments 条，再反转成时间正序喂给 AI
    from contextlib import closing
    with closing(db.get_db_connection()) as conn:
        rows = conn.execute(
            """
            SELECT c.content, u.username
            FROM comments c
            JOIN users u ON u.id = c.user_id
            WHERE c.post_id = ?
              AND COALESCE(c.private_to_mentions, 0) = 0
            ORDER BY c.id DESC
            LIMIT ?
            """,
            (post_id, max_comments),
        ).fetchall()
    recent = [dict(r) for r in reversed(rows)]
    return post, recent


def should_trigger_for_comment(comment_author_id, mention_user_ids):
    """路由层用：判断这条用户评论是否应该触发 bot 回复。

    条件：
      1. mention_user_ids 含 bot_id
      2. 评论作者本人不是 bot（防自我循环）
    """

    bot_id = db.get_or_create_bot_user()
    if int(comment_author_id) == bot_id:
        return False
    return any(int(uid) == bot_id for uid in (mention_user_ids or []))


def generate_reply_text(post_id, trigger_comment_text, trigger_author_name):
    """返回 bot 应当落库的回复文本。

    AI 未配置 / 限流 / 调用失败时返回降级文案；永不抛异常。
    """

    if not AI_ENABLED or not DEEPSEEK_API_KEY:
        return "我现在没接 DeepSeek 服务，回不了具体问题。让 admin 在 .env 里把 DEEPSEEK_API_KEY 配上我就能用了。"

    if not _check_and_record_rate_limit():
        return "我这边一小时上限到了，先歇会儿。等会儿再 @ 我。"

    post, recent = _fetch_context(post_id)
    if post is None:
        return "找不到这条帖子的上下文，我没法回。"

    messages = _build_messages(
        post=post,
        recent_comments=recent,
        trigger_comment=trigger_comment_text,
        trigger_author_name=trigger_author_name,
    )

    try:
        reply = call_deepseek_chat(messages)
    except RuntimeError as exc:
        _logger.warning("DeepSeek 调用失败：%s", exc)
        return f"我刚才没接通 AI 服务（{exc}）。让 admin 看一眼日志。"

    reply = (reply or "").strip()
    if not reply:
        return "（AI 这次返回了空，我也不知道说啥）"

    # 防止 AI 给自己加「小浪：」前缀
    for prefix in ("小浪：", "🌊 小浪：", "小浪:", "🌊 小浪:"):
        if reply.startswith(prefix):
            reply = reply[len(prefix):].lstrip()

    # 截断兜底（DB 列没硬限，但 UI 上太长不好看）
    return reply[:600]


def post_bot_reply(post_id, parent_comment_id, trigger_comment_text, trigger_author_name):
    """端到端：生成回复 → 落库 → 返回新评论 id。

    刻意不发通知：用户 @ 小浪是同步阻塞调用（Flask 视图等 AI 返回才 redirect），
    跳回详情页时小浪的回复已经在那儿，用户亲眼能看到。再发通知反而像「被回了两次」，
    污染通知中心 —— 通知中心的语义是「我没在场时发生的事」。

    异常一律咽下并记日志，不影响调用方主流程（用户评论已经写完了，bot 失败不该退回）。
    """

    try:
        text = generate_reply_text(post_id, trigger_comment_text, trigger_author_name)
        bot_id = db.get_or_create_bot_user()
        return db.create_comment(
            post_id=post_id,
            user_id=bot_id,
            content=text,
            parent_id=parent_comment_id,
        )
    except Exception as exc:
        _logger.exception("小浪回复落库失败：%s", exc)
        return None
