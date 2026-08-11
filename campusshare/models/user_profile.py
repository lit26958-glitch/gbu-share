"""用户资料模型。

从 ``users`` 表拆出的个人资料字段（签名等），
与 :class:`~campusshare.models.users.User` 一对一关联。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import String, Text, ForeignKey, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


class UserProfile(db.Model):
    """用户资料表（一对一，主键即 ``user_id``）。

    将 ``signature`` 等非核心字段从 ``users`` 表拆出，
    减少用户列表查询时的列宽。
    """

    __tablename__ = "user_profiles"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True,
    )

    signature: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="",
    )

    # 预留扩展字段：后续可加 bio、website、location 等
    bio: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
        onupdate=func.now(),
    )

    # ---- 关系 ----
    user: Mapped["User"] = relationship(back_populates="profile")

    def __repr__(self) -> str:
        return f"<UserProfile user_id={self.user_id}>"
