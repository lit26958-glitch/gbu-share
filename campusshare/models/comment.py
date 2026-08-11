"""评论模型。

包含 ``comments``（含 ``visibility`` 可见性字段与软删除）和 ``comment_mentions``（@ 提及索引）。
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    String,
    Text,
    Integer,
    ForeignKey,
    DateTime,
    func,
    Index,
    UniqueConstraint,
    Enum,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


class CommentVisibility(enum.Enum):
    """评论可见性。

    - ``public``：所有人可见（默认）。
    - ``mentioned_only``：仅评论作者 + 被 @ 用户 + 站点 admin 可见。
      树洞贴的评论永远为 ``public``（树洞贴禁用 @ 与私聊评论）。
      子评论不继承，必须单独设置。
    """

    public = "public"
    mentioned_only = "mentioned_only"


class Comment(db.Model):
    """评论表。

    改造要点：
    - ``private_to_mentions`` 布尔值替换为 ``visibility`` 枚举字段。
    - 新增软删除字段 ``deleted_at`` / ``deleted_by``。
    - 所有时间字段使用 UTC ``DateTime(timezone=True)``。
    """

    __tablename__ = "comments"
    __table_args__ = (
        Index("idx_comments_post_parent_created", "post_id", "parent_id", "created_at", "id"),
        Index("idx_comments_parent", "parent_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    # 父评论 ID，NULL 表示一级评论
    parent_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("comments.id", ondelete="CASCADE"), nullable=True,
    )

    content: Mapped[str] = mapped_column(Text, nullable=False)
    images: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]",
    )

    # 可见性（替代 private_to_mentions）
    visibility: Mapped[CommentVisibility] = mapped_column(
        Enum(CommentVisibility), nullable=False,
        default=CommentVisibility.public, server_default="public",
    )

    # ---- 软删除字段 ----
    deleted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    deleted_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    post: Mapped["Post"] = relationship(back_populates="comments")
    author: Mapped["User"] = relationship(
        foreign_keys="[Comment.user_id]", back_populates="comments",
    )
    parent: Mapped[Optional["Comment"]] = relationship(
        remote_side="[Comment.id]", back_populates="replies",
    )
    replies: Mapped[list["Comment"]] = relationship(
        back_populates="parent", cascade="all, delete-orphan",
    )
    deleted_by_user: Mapped[Optional["User"]] = relationship(
        foreign_keys="[Comment.deleted_by]",
    )
    mentions: Mapped[list["CommentMention"]] = relationship(
        back_populates="comment", cascade="all, delete-orphan",
    )
    likes: Mapped[list["CommentLike"]] = relationship(
        back_populates="comment", cascade="all, delete-orphan",
    )

    # ---- 便捷属性 ----
    @property
    def is_deleted(self) -> bool:
        """是否已被软删除。"""
        return self.deleted_at is not None

    @property
    def is_mentioned_only(self) -> bool:
        """是否仅对被 @ 用户可见。"""
        return self.visibility == CommentVisibility.mentioned_only

    def __repr__(self) -> str:
        return f"<Comment #{self.id} post_id={self.post_id}>"


class CommentMention(db.Model):
    """评论 @ 提及索引表。

    一条评论 @ 一个用户的一条索引行；同评论多次 @ 同一人只算一行（UNIQUE）。
    删除评论或用户都会级联清除。
    树洞贴的评论永远不写本表（应用层强约束 + posts.py 入口拦截）。
    """

    __tablename__ = "comment_mentions"
    __table_args__ = (
        UniqueConstraint("comment_id", "user_id", name="uq_comment_mentions_comment_user"),
        Index("idx_comment_mentions_comment", "comment_id"),
        Index("idx_comment_mentions_user", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    comment_id: Mapped[int] = mapped_column(
        ForeignKey("comments.id", ondelete="CASCADE"), nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    comment: Mapped["Comment"] = relationship(back_populates="mentions")
    user: Mapped["User"] = relationship()

    def __repr__(self) -> str:
        return f"<CommentMention comment_id={self.comment_id} user_id={self.user_id}>"
