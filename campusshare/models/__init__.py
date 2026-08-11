"""SQLAlchemy 2 数据模型。

Phase 2 定义模型，Phase 3-4 逐步迁移数据访问层。
模型按领域拆分，对应新数据结构（软删除、visibility、拆分点赞等）。

所有模型继承自 ``campusshare.extensions.db.Model``，
使用 SQLAlchemy 2.0 风格（``Mapped`` / ``mapped_column``）。
时间字段统一使用 UTC ``DateTime(timezone=True)``，默认 ``func.now()``。

导入本包即注册全部模型到 ``db.Model`` 元数据，
``create_all()`` 可据此建表。
"""

# ---- 用户领域 ----
from campusshare.models.users import User, UserRole, UserStatus
from campusshare.models.user_profile import UserProfile

# ---- 帖子领域 ----
from campusshare.models.post import Post, Tag, post_tags, PostView, TopicPin

# ---- 评论领域 ----
from campusshare.models.comment import Comment, CommentVisibility, CommentMention

# ---- 互动领域 ----
from campusshare.models.interaction import PostLike, CommentLike, Follow

# ---- 通知领域 ----
from campusshare.models.notification import Notification

# ---- 举报领域 ----
from campusshare.models.report import Report, ReportStatus, ReportAction

# ---- 树洞领域 ----
from campusshare.models.tree_hole import TreeHoleSubmission, TreeHoleStatus

# ---- 公告领域 ----
from campusshare.models.announcement import Announcement

# ---- 投票领域 ----
from campusshare.models.poll import Poll, PollOption, PollVote

# ---- 邀请码领域 ----
from campusshare.models.invite import InviteCode

# ---- 审计日志领域 ----
from campusshare.models.audit import AuditLog, AuditAction, AuditTargetType

__all__ = [
    # 用户
    "User",
    "UserRole",
    "UserStatus",
    "UserProfile",
    # 帖子
    "Post",
    "Tag",
    "post_tags",
    "PostView",
    "TopicPin",
    # 评论
    "Comment",
    "CommentVisibility",
    "CommentMention",
    # 互动
    "PostLike",
    "CommentLike",
    "Follow",
    # 通知
    "Notification",
    # 举报
    "Report",
    "ReportStatus",
    "ReportAction",
    # 树洞
    "TreeHoleSubmission",
    "TreeHoleStatus",
    # 公告
    "Announcement",
    # 投票
    "Poll",
    "PollOption",
    "PollVote",
    # 邀请码
    "InviteCode",
    # 审计日志
    "AuditLog",
    "AuditAction",
    "AuditTargetType",
]
