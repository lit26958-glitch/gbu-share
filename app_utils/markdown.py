"""Markdown 渲染 —— 如果安装了 markdown-it-py 就用它，否则走转义后的纯段落兜底。

附带 ``render_comment_markdown(text, mentions)``：在 render_markdown 输出基础上
把命中 mentions 的 ``@昵称`` 替换成指向 ``/user/<id>`` 的链接，未命中的留作纯文本。
代码块（``<code>`` / ``<pre>``）和已有的 ``<a>`` 标签内部不会被替换，避免误伤
"代码里出现的 @xxx" 或 "已存在的链接文字"。
"""

import html
import re


try:
    from markdown_it import MarkdownIt

    _markdown_parser = MarkdownIt("commonmark", {"html": False})

    def render_markdown(text):
        """把 Markdown 文本转成 HTML。"""

        if not text:
            return ""

        return _markdown_parser.render(str(text))

except ImportError:

    def render_markdown(text):
        """没有 markdown-it-py 时的兜底渲染。"""

        if not text:
            return ""

        safe_text = html.escape(str(text))
        paragraphs = safe_text.split("\n")

        result = []

        for paragraph in paragraphs:
            paragraph = paragraph.strip()

            if paragraph:
                result.append(f"<p>{paragraph}</p>")

        return "\n".join(result)


# --- mention 链接化 ----------------------------------------------------------

# 跳过哪些区段（不在这些里面做 @ 替换）：现有 <a> 链接、<code>、<pre>。
_SKIP_RE = re.compile(
    r"(<a\b[^>]*>.*?</a>|<code\b[^>]*>.*?</code>|<pre\b[^>]*>.*?</pre>)",
    re.DOTALL | re.IGNORECASE,
)

# @ 匹配同 app_utils/mentions._MENTION_PATTERN 的字符集（中英数下划线 + 中文）
_MENTION_HTML_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s　、-〿＀-￯,.!?;:()\[\]{}<>'\"`~]))"
    r"@([A-Za-z0-9_一-龥]{1,32})",
)


def render_comment_markdown(text, mentions=None):
    """在 render_markdown 输出基础上把命中的 @昵称 转成链接。

    mentions: list[{"id": int, "username": str}]，由路由层传入；
              空列表 / None 时退化为普通 render_markdown，不做替换。
    未命中的 @xxx（拼错、退出、不在 mentions 里）保留原样纯文本。
    """

    rendered = render_markdown(text)
    if not rendered or not mentions:
        return rendered

    lookup = {m["username"]: int(m["id"]) for m in mentions if m.get("username")}
    if not lookup:
        return rendered

    def _replace_mention(match):
        name = match.group(1)
        uid = lookup.get(name)
        if uid is None:
            return match.group(0)  # 未命中：原样返回
        safe_name = html.escape(name)
        return (
            f'<a href="/user/{uid}" class="mention" '
            f'data-mention-id="{uid}">@{safe_name}</a>'
        )

    # 分段：先把要跳过的区段（<a>/<code>/<pre>）切出来，对其它段做替换
    parts = _SKIP_RE.split(rendered)
    for i, part in enumerate(parts):
        if i % 2 == 1:
            # 奇数下标是 _SKIP_RE 捕获的整段，不动
            continue
        parts[i] = _MENTION_HTML_RE.sub(_replace_mention, part)
    return "".join(parts)
