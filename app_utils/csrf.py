"""CSRF 令牌生成、隐藏字段渲染。

钩子函数 protect_mutating_forms 留在 app.py，因为它要在 blueprint 注册之后挂上去，
并且要按当前端点名（"ai.chat"）做 CSRF 豁免判断。
"""

import html
import secrets

from flask import session
from markupsafe import Markup


def get_csrf_token():
    """Return the current session CSRF token, creating one when needed."""

    token = session.get("csrf_token")

    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token

    return token


def csrf_field():
    """Render the hidden CSRF field used by mutating HTML forms."""

    return Markup(
        '<input type="hidden" name="csrf_token" value="%s">'
        % html.escape(get_csrf_token(), quote=True)
    )
