"""时间格式化、整型/字典转型、文本清洗等通用工具。

这些函数不依赖 Flask 上下文，也不持有可变状态，可在任何 blueprint 或 utils 模块里安全 import。
"""

import html
from datetime import datetime


def row_to_dict(row):
    """把 sqlite3.Row 转成普通 dict。"""

    if row is None:
        return None

    return dict(row)


def rows_to_list(rows):
    """把 sqlite3.Row 列表转成 dict 列表。"""

    return [dict(row) for row in rows]


def safe_int(value, default=0):
    """安全转换整数。"""

    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def safe_context_int(value):
    """页面上下文里的 id 字段：转不出来就返回 None（让调用方走"无 id"分支）。"""

    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_time(timestamp_str):
    """把数据库时间字符串转为 datetime。"""

    try:
        return datetime.strptime(str(timestamp_str), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def relative_time(timestamp_str):
    """
    模板过滤器：把时间显示成“刚刚 / 5分钟前 / 2小时前”。
    用法：{{ post.created_at | relative_time }}
    """

    if not timestamp_str:
        return ""

    target = parse_time(timestamp_str)

    if target is None:
        return str(timestamp_str)

    delta = datetime.now() - target
    seconds = delta.total_seconds()

    if seconds < 60:
        return "刚刚"

    minutes = seconds // 60

    if minutes < 60:
        return f"{int(minutes)}分钟前"

    hours = minutes // 60

    if hours < 24:
        return f"{int(hours)}小时前"

    days = hours // 24

    if days < 7:
        return f"{int(days)}天前"

    if days < 15:
        return f"{int(days // 7)}周前"

    return target.strftime("%Y年%m月%d日")


def parse_local_timestamp(value):
    """库里 datetime('now', 'localtime') 出来的字符串 -> datetime；解析失败返回 None。"""

    if not value:
        return None

    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def clean_ai_text(value, limit=520):
    """Prepare public text snippets before sending them to the AI model."""

    text = html.unescape(str(value or ""))
    text = " ".join(text.replace("\r", "\n").split())

    if len(text) > limit:
        return text[:limit].rstrip() + "..."

    return text


def keyword_match(text, keyword):
    """简单搜索匹配。"""

    if not keyword:
        return True

    return str(keyword).lower() in str(text or "").lower()
