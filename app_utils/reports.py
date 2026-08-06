"""举报相关的小工具：标签格式化 + 管理员视图组装。

为什么单独一个模块：
- ``report_target_label`` 在两个 blueprint 里都要用 ——
  posts.report 提交举报后要拼通知文案，admin.resolve_report 处理结果时也要拼。
- ``build_admin_report_view`` 只给 admin 用，但跟 label 是配对的逻辑，
  放一起方便阅读。

放在 app_utils 而不是某个 blueprint 内部，是为了避免 posts → admin
（或反向）的跨 blueprint import。
"""


def report_target_label(report):
    """把举报对象拼成「帖子《标题》」/「评论《摘要》」给通知用。"""

    target_name = "帖子" if report.get("target_type") == "post" else "评论"
    title = report.get("target_title") or "原内容可能已删除"
    return f"{target_name}《{title}》"


def build_admin_report_view(report):
    """加工管理员通知中心列表里的一条举报。"""

    status_labels = {
        "pending": "待处理",
        "in_review": "处理中",
        "deleted": "已删除",
        "rejected": "已驳回",
    }
    return {
        **report,
        "status_label": status_labels.get(report.get("status"), report.get("status", "未知")),
        "target_label": "帖子" if report.get("target_type") == "post" else "评论",
        "target_title": report.get("target_title") or "原内容可能已删除",
        "handler_admin_name": report.get("handler_admin_name") or "暂无",
        "can_handle": report.get("status") in ("pending", "in_review"),
    }
