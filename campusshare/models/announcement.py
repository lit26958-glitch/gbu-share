"""公告模型。

``announcements`` 表记录站点公告，支持置顶。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import String, Text, Boolean, ForeignKey, DateTime, func, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


class Announcement(db.Model):
    """公告表。

    ``is_pinned`` 控制首页置顶；``pinned_by`` 记录操作管理员。
    ``updated_at`` 在编辑时自动更新。
    """

    __tablename__ = "announcements"
    __table_args__ = (
        Index("idx_announcements_created", "created_at", "id"),
        Index("idx_announcements_pinned", "is_pinned", "pinned_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    author_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    images: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]",
    )

    # 置顶
    is_pinned: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0",
    )
    pinned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    pinned_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
        onupdate=func.now(),
    )

    # ---- 关系 ----
    author: Mapped["User"] = relationship(
        foreign_keys="[Announcement.author_id]", back_populates="announcements",
    )
    pinner: Mapped[Optional["User"]] = relationship(
        foreign_keys="[Announcement.pinned_by]",
    )

    def __repr__(self) -> str:
        return f"<Announcement #{self.id} {self.title!r}>"
