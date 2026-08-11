"""通知模型。

``notifications`` 表记录站内通知（评论回复、点赞、@ 提及等）。
``post_id`` / ``comment_id`` 为可选外键，指向触发通知的内容。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import String, Text, Boolean, ForeignKey, DateTime, func, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


class Notification(db.Model):
    """通知表。

    ``recipient_id`` 为接收者，``actor_id`` 为触发者（可为空，如系统通知）。
    ``is_read`` 标记是否已读。
    """

    __tablename__ = "notifications"
    __table_args__ = (
        Index("idx_notifications_recipient_read", "recipient_id", "is_read", "created_at"),
        Index("idx_notifications_post", "post_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    recipient_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    actor_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )

    # 通知类型：comment_reply / post_like / comment_like / mention / follow / ...
    type: Mapped[str] = mapped_column(String(64), nullable=False)

    post_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("posts.id", ondelete="SET NULL"), nullable=True,
    )
    comment_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("comments.id", ondelete="SET NULL"), nullable=True,
    )

    message: Mapped[str] = mapped_column(Text, nullable=False)
    is_read: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    recipient: Mapped["User"] = relationship(
        foreign_keys="[Notification.recipient_id]", back_populates="notifications",
    )
    actor: Mapped[Optional["User"]] = relationship(
        foreign_keys="[Notification.actor_id]", back_populates="notifications_as_actor",
    )
    post: Mapped[Optional["Post"]] = relationship()
    comment: Mapped[Optional["Comment"]] = relationship()

    def __repr__(self) -> str:
        return f"<Notification #{self.id} type={self.type!r} recipient={self.recipient_id}>"
