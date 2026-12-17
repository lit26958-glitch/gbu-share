"""主体顶部「返回」按钮：BACK_LINK_DEFAULTS + resolve_back_target + inject_back_link。

设计：「双轨返回」
- 侧栏永远有「返回首页」（partial: sidebar_home_link.html）。
- 主体顶部的「返回」按钮优先尊重 referrer，让用户从哪儿来回哪儿去；
  referrer 不可用 / 不可信 / 是自己 / 是某些不该回去的页面时，
  退回到该页面预设的上一级 default_href，并显示「← 返回 {default_label}」。

inject_back_link 注册为 @app.context_processor。详见 COLLAB_NOTES §7.1。
"""

from urllib.parse import parse_qsl, urlsplit

from flask import request, url_for

from .auth_helpers import _safe_next_target, _safe_same_site_url


# 各页面「返回」按钮的默认上一级：endpoint -> (default_href_endpoint, label, extra_ignore_endpoints)
# - default_href_endpoint: referrer 不可用时退到哪个路由（None 表示用首页）。
# - label: 兜底文案里 "返回 XX" 的 XX。
# - extra_ignore_endpoints: 额外把这些 endpoint 的路径也视为「不可作为来源」，
#   防止「返回」回到上一个表单页 / 表单提交后又跳回来这种死循环。
BACK_LINK_DEFAULTS = {
    # posts.detail 屏蔽 posts.edit：编辑保存后 302 到详情页，浏览器 Referer 是编辑页 URL，
    # 不屏蔽的话「返回」会跳回编辑页 → 编辑页的「返回」又跳回详情页 → 死循环。
    "posts.detail":             ("core.index",            "首页",       ("posts.edit",)),
    "posts.new":                ("core.index",            "首页",       ()),
    "posts.edit":               ("posts.detail",          "帖子",       ("posts.edit",)),
    "users.profile":            ("core.index",            "首页",       ()),
    "users.following":          ("users.profile",         "TA 的主页",  ()),
    "users.followers":          ("users.profile",         "TA 的主页",  ()),
    "users.notifications":      ("core.index",            "首页",       ()),
    "announcements.list":       ("core.index",            "首页",       ()),
    # 同上：编辑公告保存后 302 到公告详情，要屏蔽 announcements.edit 防循环。
    "announcements.detail":     ("announcements.list",    "公告中心",   ("announcements.edit",)),
    "announcements.new":        ("announcements.list",    "公告中心",   ("announcements.new",)),
    "announcements.edit":       ("announcements.list",    "公告中心",   ("announcements.edit",)),
    "admin.dashboard":          ("core.index",            "首页",       ()),
    "admin.notifications":      ("admin.dashboard",       "管理后台",   ()),
    "core.hot_section":         ("core.index",            "首页",       ()),
    "tree_hole.index":          ("core.index",            "首页",       ()),
    "tree_hole.submit":         ("tree_hole.index",       "匿名树洞",   ("tree_hole.submit",)),
    "tree_hole.my":             ("tree_hole.index",       "匿名树洞",   ()),
    "tree_hole.admin":          ("tree_hole.index",       "匿名树洞",   ()),
}


def _back_link_default_href(default_endpoint):
    """根据 endpoint 计算默认 href，处理需要 view args 的路由。"""

    if not default_endpoint:
        return url_for("core.index")

    view_args = request.view_args or {}

    # users.following / users.followers 的兜底是 users.profile，
    # 复用同一个 user_id 即可；其他路由都是无参数的列表/首页。
    if default_endpoint == "users.profile" and "user_id" in view_args:
        return url_for("users.profile", user_id=view_args["user_id"])

    # posts.edit 的兜底是 posts.detail，复用同一个 post_id。
    if default_endpoint == "posts.detail" and "post_id" in view_args:
        return url_for("posts.detail", post_id=view_args["post_id"])

    try:
        return url_for(default_endpoint)
    except Exception:
        return url_for("core.index")


def resolve_back_target(default_href, default_label, ignore_paths=None):
    """统一构造主体顶部「返回」按钮的 href + 文案。

    参数：
        default_href:  referrer 不可用时的兜底 URL（必须是同站相对路径）。
        default_label: 兜底文案里 "返回 XX" 的 XX，例如 "公告中心"。
        ignore_paths:  额外不接受作为 referrer 的路径列表
                       （例如详情页自身、表单页自身），避免「返回」跳回当前页面。

    返回：传给模板的 dict，配合 templates/partials/back_link.html 渲染。
    """

    safe_referrer = _safe_same_site_url(request.referrer if request else None)

    # referrer 不能是当前请求路径本身，否则点击「返回」会原地刷新
    if safe_referrer:
        try:
            referrer_path = safe_referrer.split("?", 1)[0].split("#", 1)[0]
        except AttributeError:
            referrer_path = safe_referrer

        forbidden = {request.path}
        if ignore_paths:
            forbidden.update(ignore_paths)

        if referrer_path in forbidden:
            safe_referrer = None

    if safe_referrer:
        return {
            "href": safe_referrer,
            "label": default_label,
            "hit_referrer": True,
        }

    return {
        "href": default_href,
        "label": default_label,
        "hit_referrer": False,
    }


def resolve_search_back_link():
    """搜索结果页顶部「← 返回上一页」的链接与状态。

    首页与搜索/筛选结果共用 "/" 路径，必须比较「路径 + 查询参数」才能
    判断 referrer 是不是当前页自身（resolve_back_target 只比较 path）。
    referrer 必须是同站且不是当前 URL；否则退回首页。
    """
    fallback = {"href": url_for("core.index"), "hit_referrer": False}
    safe_referrer = _safe_same_site_url(request.referrer if request else None)
    if not safe_referrer:
        return fallback

    try:
        ref = urlsplit(safe_referrer)
        current_query = sorted(
            parse_qsl(
                request.query_string.decode("utf-8", "replace"),
                keep_blank_values=True,
            )
        )
        referrer_query = sorted(parse_qsl(ref.query, keep_blank_values=True))
    except ValueError:
        return fallback

    if ref.path == request.path and referrer_query == current_query:
        return fallback

    return {"href": safe_referrer, "hit_referrer": True}


def inject_back_link():
    """@app.context_processor: 根据当前 endpoint 自动为模板注入 back_link。

    任意路由都可以在自己的 render_template 里手动传 back_link 覆盖。
    模板里若 back_link 为空（例如登录页），back_link.html partial 不会渲染任何内容。
    """

    endpoint = request.endpoint if request else None
    config = BACK_LINK_DEFAULTS.get(endpoint)

    if not config:
        return {"back_link": None}

    default_endpoint, label, extra_ignore = config

    ignore_paths = []
    for ignore_endpoint in extra_ignore:
        try:
            ignore_paths.append(url_for(ignore_endpoint, **(request.view_args or {})))
        except Exception:
            continue

    return {
        "back_link": resolve_back_target(
            default_href=_back_link_default_href(default_endpoint),
            default_label=label,
            ignore_paths=ignore_paths or None,
        ),
    }
