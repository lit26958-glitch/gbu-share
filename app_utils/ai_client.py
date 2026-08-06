"""DeepSeek API 调用 + AI 上下文构建 + 限流。

call_deepseek_chat 走 OpenAI 兼容的 chat/completions 接口；
本项目使用学校自部署的 DeepSeek（默认 http://10.10.4.99:2025/v1）。

is_ai_rate_limited 是进程内简单限流，AI_RATE_LIMIT_BUCKETS 在
runtime_state.py 里跨调用共享。多 worker 部署会失效（每 worker 一套），
未来要上 Redis / SQLite 做共享计数。
"""

import json
import logging
import os
import time
import urllib.error
import urllib.request

import database as db

from .anonymity import _scrub_anonymous_from_ai_context
from .runtime_state import AI_RATE_LIMIT_BUCKETS
from .time_text import (
    clean_ai_text,
    row_to_dict,
    rows_to_list,
    safe_context_int,
    safe_int,
)


_logger = logging.getLogger("campus_share.ai")


def _env_flag(name, default=False):
    """读取布尔环境变量，支持 1/true/yes/on。

    这里复制 app.py 的 env_flag，避免 ai_client 反向依赖 app 模块。
    """

    value = os.environ.get(name)

    if value is None:
        return default

    return value.strip().lower() in {"1", "true", "yes", "on"}


# AI assistant configuration.
# Keep the real DeepSeek key in environment variables only; never commit it.
# The school service is OpenAI API compatible, so the backend calls
# {DEEPSEEK_API_BASE}/chat/completions with the configured model name.
AI_ENABLED = _env_flag("AI_ENABLED", True)
DEEPSEEK_API_BASE = os.environ.get("DEEPSEEK_API_BASE", "http://10.10.4.99:2025/v1").rstrip("/")
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "dsflash").strip() or "dsflash"
AI_REQUEST_TIMEOUT = float(os.environ.get("AI_REQUEST_TIMEOUT", "20"))
AI_RATE_LIMIT_SECONDS = int(os.environ.get("AI_RATE_LIMIT_SECONDS", "3"))
AI_RATE_LIMIT_PER_MINUTE = int(os.environ.get("AI_RATE_LIMIT_PER_MINUTE", "12"))
AI_MAX_MESSAGE_LENGTH = int(os.environ.get("AI_MAX_MESSAGE_LENGTH", "800"))
AI_CONTEXT_LIMIT = int(os.environ.get("AI_CONTEXT_LIMIT", "8"))
AI_RATE_LIMIT_WINDOW_SECONDS = 60


def build_ai_context(message, page_context):
    """Build a compact public-content context for the AI assistant."""

    # page_context comes from the browser, so every id must be treated as
    # optional and revalidated before it is used in SQL helper functions.
    post_id = safe_context_int(page_context.get("post_id"))
    profile_user_id = safe_context_int(page_context.get("profile_user_id"))
    tag = clean_ai_text(page_context.get("tag", ""), 80)
    keyword = clean_ai_text(page_context.get("keyword", ""), 80)
    general_intent_markers = [
        "总结网站",
        "总结一下这个网站",
        "最近的内容",
        "热门讨论",
        "总结当前",
        "当前页面",
        "当前页",
        "推荐我应该询问",
        "推荐问谁",
        "问谁",
    ]
    has_general_intent = any(marker in message for marker in general_intent_markers)

    if tag or keyword:
        query = " ".join(part for part in [tag, keyword, message] if part).strip()
    elif has_general_intent:
        query = ""
    else:
        query = message

    raw_context = db.get_ai_public_context(
        query=query,
        post_id=post_id,
        profile_user_id=profile_user_id,
        limit=AI_CONTEXT_LIMIT,
    )
    raw_context = _scrub_anonymous_from_ai_context(raw_context)
    sections = []
    sources = []
    seen_sources = set()

    def add_source(source_type, item_id, title, url):
        key = (source_type, item_id)
        if item_id is None or key in seen_sources:
            return
        seen_sources.add(key)
        sources.append(
            {
                "type": source_type,
                "id": item_id,
                "title": clean_ai_text(title, 80),
                "url": url,
            }
        )

    current_post = row_to_dict(raw_context.get("current_post"))
    if current_post:
        sections.append(
            "【当前帖子】\n"
            f"标题：{clean_ai_text(current_post.get('title'), 120)}\n"
            f"作者：{clean_ai_text(current_post.get('username'), 60)}\n"
            f"标签：{clean_ai_text(current_post.get('tag'), 80)}\n"
            f"发布时间：{clean_ai_text(current_post.get('created_at'), 40)}\n"
            f"正文：{clean_ai_text(current_post.get('content'), 900)}"
        )
        add_source("post", current_post.get("id"), current_post.get("title"), f"/post/{current_post.get('id')}")

    current_comments = rows_to_list(raw_context.get("current_post_comments", []))
    if current_comments:
        sections.append(
            "【当前帖子评论】\n"
            + "\n".join(
                f"- {clean_ai_text(comment.get('username'), 50)}：{clean_ai_text(comment.get('content'), 220)}"
                for comment in current_comments[:8]
            )
        )

    profile_user = row_to_dict(raw_context.get("profile_user"))
    if profile_user:
        sections.append(
            "【当前用户主页】\n"
            f"用户：{clean_ai_text(profile_user.get('username'), 60)}\n"
            f"签名：{clean_ai_text(profile_user.get('signature'), 160)}"
        )

    profile_posts = rows_to_list(raw_context.get("profile_posts", []))
    if profile_posts:
        lines = []
        for post in profile_posts[:6]:
            lines.append(
                f"- #{post.get('id')} {clean_ai_text(post.get('title'), 90)}"
                f"｜标签：{clean_ai_text(post.get('tag'), 60)}"
            )
            add_source("post", post.get("id"), post.get("title"), f"/post/{post.get('id')}")
        sections.append("【该用户近期帖子】\n" + "\n".join(lines))

    posts = rows_to_list(raw_context.get("posts", []))
    if posts:
        lines = []
        for post in posts[:AI_CONTEXT_LIMIT]:
            lines.append(
                f"- #{post.get('id')} {clean_ai_text(post.get('title'), 100)}"
                f"｜作者：{clean_ai_text(post.get('username'), 50)}"
                f"｜标签：{clean_ai_text(post.get('tag'), 60)}"
                f"｜浏览{safe_int(post.get('view_count'))}/评论{safe_int(post.get('comment_count'))}/赞{safe_int(post.get('like_count'))}"
                f"｜摘要：{clean_ai_text(post.get('content'), 300)}"
            )
            add_source("post", post.get("id"), post.get("title"), f"/post/{post.get('id')}")
        sections.append("【相关公开笔记】\n" + "\n".join(lines))

    comments = rows_to_list(raw_context.get("comments", []))
    if comments:
        lines = []
        for comment in comments[:6]:
            lines.append(
                f"- 来自《{clean_ai_text(comment.get('post_title'), 80)}》"
                f"{clean_ai_text(comment.get('username'), 50)}：{clean_ai_text(comment.get('content'), 220)}"
            )
            add_source("post", comment.get("post_id"), comment.get("post_title"), f"/post/{comment.get('post_id')}")
        sections.append("【相关公开评论】\n" + "\n".join(lines))

    announcements = rows_to_list(raw_context.get("announcements", []))
    if announcements:
        lines = []
        for announcement in announcements[:4]:
            lines.append(
                f"- #{announcement.get('id')} {clean_ai_text(announcement.get('title'), 90)}："
                f"{clean_ai_text(announcement.get('content'), 240)}"
            )
            add_source("announcement", announcement.get("id"), announcement.get("title"), f"/announcement/{announcement.get('id')}")
        sections.append("【公开公告】\n" + "\n".join(lines))

    users = rows_to_list(raw_context.get("users", []))
    if users:
        lines = []
        for user in users[:6]:
            lines.append(
                f"- 用户#{user.get('id')} {clean_ai_text(user.get('username'), 60)}"
                f"｜签名：{clean_ai_text(user.get('signature'), 120)}"
                f"｜发帖数：{safe_int(user.get('post_count'))}"
            )
            add_source("user", user.get("id"), user.get("username"), f"/user/{user.get('id')}")
        sections.append("【可询问的公开用户】\n" + "\n".join(lines))

    return "\n\n".join(sections), sources[:8]


def call_deepseek_chat(messages):
    endpoint = f"{DEEPSEEK_API_BASE}/chat/completions"
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": messages,
        "temperature": 0.25,
        "max_tokens": 900,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request_obj = urllib.request.Request(
        endpoint,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )

    try:
        with urllib.request.urlopen(request_obj, timeout=AI_REQUEST_TIMEOUT) as response:
            response_data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="ignore")[:240]
        _logger.warning("DeepSeek HTTP %s: %s", error.code, detail)
        raise RuntimeError("AI 服务暂时不可用，请稍后再试") from error
    except urllib.error.URLError as error:
        raise RuntimeError("AI 服务连接失败，请确认校园网和 DeepSeek 服务地址") from error
    except TimeoutError as error:
        raise RuntimeError("AI 服务响应超时，请稍后再试") from error
    except json.JSONDecodeError as error:
        raise RuntimeError("AI 服务响应不是有效 JSON") from error

    try:
        return response_data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError) as error:
        raise RuntimeError("AI 服务响应格式异常") from error


def is_ai_rate_limited(user_id, remote_addr):
    """Limit AI traffic per user and IP in the current Flask process."""

    now = time.time()
    key = (int(user_id), str(remote_addr or "unknown"))
    bucket = AI_RATE_LIMIT_BUCKETS[key]

    while bucket and now - bucket[0] > AI_RATE_LIMIT_WINDOW_SECONDS:
        bucket.popleft()

    if len(bucket) >= AI_RATE_LIMIT_PER_MINUTE:
        return True

    bucket.append(now)
    return False
