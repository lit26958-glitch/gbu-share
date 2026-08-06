"""ai blueprint: AI 问答接口（DeepSeek 后端）。

路由：
- POST /api/ai/chat   -> ai.chat

DeepSeek 客户端、限流、context 构建都在 app_utils/ai_client.py。
本模块只负责：登录校验、限流检查、构造 prompt、调用后端、返回 JSON。
"""

import json
import time

from flask import Blueprint, jsonify, request, session

from app_utils.ai_client import (
    AI_ENABLED,
    AI_MAX_MESSAGE_LENGTH,
    AI_RATE_LIMIT_SECONDS,
    DEEPSEEK_API_KEY,
    build_ai_context,
    call_deepseek_chat,
    is_ai_rate_limited,
)
from app_utils.time_text import clean_ai_text


bp = Blueprint("ai", __name__)


@bp.route("/api/ai/chat", methods=["POST"])
def chat():
    """基于站内公开内容回答用户问题。"""

    # 必须登录：AI 端点能搜索全站公开内容，否则匿名流量太容易滥用。
    if not session.get("user_id"):
        return jsonify({"ok": False, "error": "请先登录后再使用 AI 问答"}), 401

    if not AI_ENABLED:
        return jsonify({"ok": False, "error": "AI 服务暂未开启"}), 503

    if not DEEPSEEK_API_KEY:
        return jsonify({"ok": False, "error": "AI 服务暂未配置，请设置 DEEPSEEK_API_KEY"}), 503

    now = time.time()
    last_request_at = float(session.get("last_ai_request_at", 0) or 0)
    if now - last_request_at < AI_RATE_LIMIT_SECONDS:
        return jsonify({"ok": False, "error": "提问太快啦，请稍等几秒再试"}), 429

    if is_ai_rate_limited(session["user_id"], request.remote_addr):
        return jsonify({"ok": False, "error": "AI 使用过于频繁，请稍后再试"}), 429

    session["last_ai_request_at"] = now

    payload = request.get_json(silent=True) or {}
    message = clean_ai_text(payload.get("message", ""), AI_MAX_MESSAGE_LENGTH).strip()
    page_context = payload.get("page_context") if isinstance(payload.get("page_context"), dict) else {}

    # 多轮对话：前端把最近几轮 {role, content} 一并发来，拼进 messages 保持上下文连贯。
    raw_history = payload.get("history")
    history_messages = []
    if isinstance(raw_history, list):
        for item in raw_history[-6:]:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            content = clean_ai_text(item.get("content", ""), 500).strip()
            if role in ("user", "assistant") and content:
                history_messages.append({"role": role, "content": content})

    if not message:
        return jsonify({"ok": False, "error": "请输入要问 AI 的问题"}), 400

    site_context, sources = build_ai_context(message, page_context)
    if not site_context:
        site_context = "站内暂无相关公开笔记、评论、公告或用户资料。"

    system_prompt = (
        "你是 GBU 校园笔记网站的 AI 问答助手。"
        "你只能基于提供的站内公开内容回答，不要编造不存在的帖子、公告或用户。"
        "如果资料不足，请明确说站内暂无相关资料，并给出可以继续搜索的关键词。"
        "回答要简洁、友好，适合学生阅读。"
        "当用户要求推荐发帖人时，根据公开用户资料和帖子内容说明推荐理由。"
        "回答末尾可以用“参考来源”简短列出相关帖子或公告编号。"
    )
    user_prompt = (
        f"用户问题：{message}\n\n"
        f"页面上下文：{json.dumps(page_context, ensure_ascii=False)}\n\n"
        f"站内公开内容：\n{site_context}"
    )

    try:
        answer = call_deepseek_chat(
            [
                {"role": "system", "content": system_prompt},
                *history_messages,
                {"role": "user", "content": user_prompt},
            ]
        )
    except RuntimeError as error:
        return jsonify({"ok": False, "error": str(error)}), 502

    return jsonify({"ok": True, "answer": answer, "sources": sources})
