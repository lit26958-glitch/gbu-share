"""举报模型。

改造要点：
- 使用明确的 ``post_id`` / ``comment_id`` 外键替代原 ``target_type`` + ``target_id`` 多态设计。
- CHECK 约束保证二选一（帖子或评论，不能同时为空或同时有值）。
- 新增 ``content_snapshot`` 保存处理时的内容快照（即使原帖被删除也能追溯）。
- 新增 ``action`` 字段记录审计动作。
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    String,
    Text,
    ForeignKey,
    DateTime,
    func,
    Index,
    CheckConstraint,
    Enum,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


class ReportStatus(enum.Enum):
    """举报处理状态。

    枚举值与旧 schema.sql 保持一致，确保前端模板和测试兼容。
    """

    pending = "pending"        # 待处理
    reviewing = "in_review"    # 审核中（旧值: in_review）
    resolved = "deleted"       # 已处理-删除内容（旧值: deleted）
    dismissed = "rejected"     # 已驳回（旧值: rejected）


class ReportAction(enum.Enum):
    """处理举报时采取的审计动作。"""

    none = "none"                # 未采取动作
    delete_content = "delete_content"  # 删除被举报内容
    warn_user = "warn_user"     # 警告用户
    ban_user = "ban_user"       # 封禁用户
    restore_content = "restore_content"  # 恢复内容（误举报）


class Report(db.Model):
    """举报表。

    ``post_id`` 和 ``comment_id`` 互斥（CHECK 约束保证二选一），
    替代原 ``target_type`` + ``target_id`` 的多态设计。
    ``content_snapshot`` 在处理时保存被举报内容的快照，确保审计可追溯。
    """

    __tablename__ = "reports"
    __table_args__ = (
        # 二选一约束：post_id 和 comment_id 有且仅有一个非空
        CheckConstraint(
            "(post_id IS NOT NULL AND comment_id IS NULL) "
            "OR (post_id IS NULL AND comment_id IS NOT NULL)",
            name="ck_reports_target_exclusive",
        ),
        Index("idx_reports_status_created", "status", "created_at"),
        Index("idx_reports_post", "post_id"),
        Index("idx_reports_comment", "comment_id"),
        Index("idx_reports_handler", "handler_admin_id", "status", "handled_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    # ---- 举报目标（二选一）----
    post_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("posts.id", ondelete="SET NULL"), nullable=True,
    )
    comment_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("comments.id", ondelete="SET NULL"), nullable=True,
    )

    # ---- 举报人 ----
    reporter_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)

    # ---- 处理状态 ----
    status: Mapped[ReportStatus] = mapped_column(
        Enum(ReportStatus), nullable=False,
        default=ReportStatus.pending, server_default="pending",
    )

    # 进入审核的时间
    in_review_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # ---- 处理结果 ----
    handler_admin_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    handled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    resolution: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="",
    )
    admin_note: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="",
    )

    # ---- 审计动作 ----
    action: Mapped[ReportAction] = mapped_column(
        Enum(ReportAction), nullable=False,
        default=ReportAction.none, server_default="none",
    )

    # ---- 处理快照 ----
    # 处理时保存被举报内容的快照（标题/正文摘要），
    # 即使原帖被删除也能追溯举报上下文。
    content_snapshot: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="",
    )
    # 快照中保存的作者学号（便于追溯）
    snapshot_author_no: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    post: Mapped[Optional["Post"]] = relationship()
    comment: Mapped[Optional["Comment"]] = relationship()
    reporter: Mapped["User"] = relationship(
        foreign_keys="[Report.reporter_id]", back_populates="reports_made",
    )
    handler_admin: Mapped[Optional["User"]] = relationship(
        foreign_keys="[Report.handler_admin_id]", back_populates="reports_handled",
    )

    def __repr__(self) -> str:
        target = f"post={self.post_id}" if self.post_id else f"comment={self.comment_id}"
        return f"<Report #{self.id} {target} status={self.status.value}>"
