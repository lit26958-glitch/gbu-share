"""互动模型。

将原 ``likes`` 表（``target_type`` + ``target_id`` 多态设计）拆分为：
- ``post_likes``：带真实外键到 ``posts``。
- ``comment_likes``：带真实外键到 ``comments``。
以及 ``follows``（用户关注关系）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, DateTime, func, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


class PostLike(db.Model):
    """帖子点赞表。

    拆分自原 ``likes`` 表，使用真实外键关联 ``posts.id``，
    可直接利用 JOIN 而无需多态判断。
    """

    __tablename__ = "post_likes"
    __table_args__ = (
        UniqueConstraint("post_id", "user_id", name="uq_post_likes_post_user"),
        Index("idx_post_likes_post", "post_id"),
        Index("idx_post_likes_user", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    post: Mapped["Post"] = relationship(back_populates="likes")
    user: Mapped["User"] = relationship(back_populates="post_likes")

    def __repr__(self) -> str:
        return f"<PostLike post_id={self.post_id} user_id={self.user_id}>"


class CommentLike(db.Model):
    """评论点赞表。

    拆分自原 ``likes`` 表，使用真实外键关联 ``comments.id``。
    """

    __tablename__ = "comment_likes"
    __table_args__ = (
        UniqueConstraint("comment_id", "user_id", name="uq_comment_likes_comment_user"),
        Index("idx_comment_likes_comment", "comment_id"),
        Index("idx_comment_likes_user", "user_id"),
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
    comment: Mapped["Comment"] = relationship(back_populates="likes")
    user: Mapped["User"] = relationship(back_populates="comment_likes")

    def __repr__(self) -> str:
        return f"<CommentLike comment_id={self.comment_id} user_id={self.user_id}>"


class Follow(db.Model):
    """用户关注关系表。

    ``follower_id`` 关注 ``following_id``，同一对关系唯一。
    """

    __tablename__ = "follows"
    __table_args__ = (
        UniqueConstraint("follower_id", "following_id", name="uq_follows_follower_following"),
        Index("idx_follows_follower", "follower_id"),
        Index("idx_follows_following", "following_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    follower_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    following_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    follower: Mapped["User"] = relationship(
        foreign_keys="[Follow.follower_id]", back_populates="following",
    )
    following: Mapped["User"] = relationship(
        foreign_keys="[Follow.following_id]", back_populates="followers",
    )

    def __repr__(self) -> str:
        return f"<Follow {self.follower_id} -> {self.following_id}>"
