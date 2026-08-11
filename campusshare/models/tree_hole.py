"""树洞模型。

匿名树洞投稿表：投稿人提交 → 待审 → 树洞管理员审批 →
通过则由「树洞君」系统账号代发为帖子。
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Optional

from sqlalchemy import String, Text, Boolean, ForeignKey, DateTime, func, Index, Enum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


class TreeHoleStatus(enum.Enum):
    """树洞投稿状态。

    - ``pending``：待审核。
    - ``in_review``：审核中（已认领，尚未给出结论）。
    - ``approved``：已通过，``post_id`` 指向新建的帖子。
    - ``rejected``：已驳回，``reject_reason`` 记录原因。
    """

    pending = "pending"
    in_review = "in_review"
    approved = "approved"
    rejected = "rejected"


class TreeHoleSubmission(db.Model):
    """树洞投稿表。

    通过审批后 ``post_id`` 指向新建的帖子；驳回时写入 ``reject_reason``。
    ``is_anonymous`` 默认为 ``True``（树洞贴默认匿名）。
    """

    __tablename__ = "tree_hole_submissions"
    __table_args__ = (
        Index("idx_th_subs_status_created", "status", "created_at"),
        Index("idx_th_subs_submitter_created", "submitter_id", "created_at"),
        Index("idx_th_subs_post", "post_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    submitter_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    images: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]",
    )
    is_anonymous: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1",
    )

    status: Mapped[TreeHoleStatus] = mapped_column(
        Enum(TreeHoleStatus), nullable=False,
        default=TreeHoleStatus.pending, server_default="pending",
    )

    # 审核人（树洞管理员）
    reviewer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    reject_reason: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="",
    )

    # 通过审批后指向新建的帖子
    post_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("posts.id", ondelete="SET NULL"), nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    # 认领审核的时间（status=in_review 时写入，释放时清空）
    in_review_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # ---- 关系 ----
    submitter: Mapped["User"] = relationship(
        foreign_keys="[TreeHoleSubmission.submitter_id]",
        back_populates="tree_hole_submissions",
    )
    reviewer: Mapped[Optional["User"]] = relationship(
        foreign_keys="[TreeHoleSubmission.reviewer_id]",
        back_populates="tree_hole_reviews",
    )
    post: Mapped[Optional["Post"]] = relationship()

    def __repr__(self) -> str:
        return f"<TreeHoleSubmission #{self.id} status={self.status.value}>"
