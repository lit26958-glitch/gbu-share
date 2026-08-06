"""登录态护栏、JSON 检测、安全跳转目标解析。

require_login_or_json 是几乎所有 POST 路由的开头：登录就放行，未登录就根据
是否 AJAX 决定返回 JSON 401 还是 flash + redirect 到登录页。

_safe_next_target / _safe_same_site_url 防开放重定向漏洞。
"""

from urllib.parse import urlparse

from flask import flash, jsonify, redirect, request, session, url_for


# 模态文案：action → 标题 / 正文。前端会 fallback 到默认文案，但放在后端便于统一改。
LOGIN_PROMPT_TEXTS = {
    "like_post": ("继续点赞需要登录", "登录后你的点赞会被保留，作者也能收到通知。"),
    "like_comment": ("继续点赞需要登录", "登录后你的点赞会被保留，评论者也能收到通知。"),
    "comment": ("发表评论需要登录", "登录后即可发布评论，并接收他人的回复通知。"),
    "report": ("提交举报需要登录", "登录后才能提交举报，方便管理员与你确认情况。"),
    "vote_poll": ("参与投票需要登录", "登录后即可投票，每人每题只能投一次。"),
    "follow": ("关注用户需要登录", "登录后可以关注 TA，第一时间看到新动态。"),
}


def wants_json_response():
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.accept_mimetypes.best == "application/json"
    )


def require_login_or_json(action):
    """页面层统一的"未登录"分支处理。

    用法：在路由开头写
        guard = require_login_or_json("like_post")
        if guard is not None:
            return guard

    - 异步请求（fetch / XHR）返回 401 + JSON，前端能识别 need_login 弹模态；
    - 普通表单提交 / 直接访问继续走 flash + 重定向到 /login，并带 next 参数。

    端点 "page_login" 当前在 app.py 注册；迁移到 auth blueprint 后会改成 "auth.login"。
    """

    if session.get("user_id"):
        return None

    title, message = LOGIN_PROMPT_TEXTS.get(
        action, ("继续操作需要登录", "登录后即可继续刚才的操作。")
    )

    # 优先把当前页面（Referer）作为登录后回跳目标；JSON 请求里 Referer 比 request.path 更可靠
    next_url = request.referrer or request.path
    login_url = url_for("auth.login", next=next_url)

    if wants_json_response():
        return (
            jsonify(
                {
                    "ok": False,
                    "need_login": True,
                    "action": action,
                    "title": title,
                    "message": message,
                    "login_url": login_url,
                    "error": message,
                }
            ),
            401,
        )

    flash(message)
    return redirect(login_url)


def _safe_next_target(raw_next):
    """只接受同站相对路径，避免开放重定向漏洞。

    允许： /post/12  /post/12#c-3  /announcements?page=2
    拒绝： http://evil.com/  //evil.com/  javascript:alert(1)
    """

    if not raw_next:
        return None

    candidate = str(raw_next).strip()

    # 必须以 / 开头，且不能以 //（协议相对）或 /\ 开头
    if not candidate.startswith("/") or candidate.startswith("//") or candidate.startswith("/\\"):
        return None

    parsed = urlparse(candidate)
    if parsed.scheme or parsed.netloc:
        return None

    # /login 自己不当作 next，避免登录后又跳回登录页
    if parsed.path == url_for("auth.login"):
        return None

    return candidate


def _safe_same_site_url(raw_url):
    """把 request.referrer 这样的完整 URL 转成同站相对路径。

    request.referrer 一般形如 'http://127.0.0.1:5000/announcements?page=2'。
    我们要做两件事：
    1. 校验它的 host 和当前请求相同（避免外站 referrer）。
    2. 抽出 path + query + fragment，复用 _safe_next_target 再校验一次。
    """

    if not raw_url:
        return None

    try:
        parsed = urlparse(str(raw_url).strip())
    except ValueError:
        return None

    # 跨站 referrer 直接丢弃
    if parsed.netloc and request.host and parsed.netloc != request.host:
        return None

    # 拼成 _safe_next_target 能接受的相对路径
    candidate = parsed.path or "/"
    if parsed.query:
        candidate = f"{candidate}?{parsed.query}"
    if parsed.fragment:
        candidate = f"{candidate}#{parsed.fragment}"

    return _safe_next_target(candidate)
