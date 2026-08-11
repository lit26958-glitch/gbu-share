"""帖子模型。

包含 ``posts``（含软删除字段）、``tags`` / ``post_tags``（多对多标签）、
``post_views``（浏览记录）、``topic_pins``（专题置顶）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    String,
    Text,
    Integer,
    Boolean,
    ForeignKey,
    DateTime,
    func,
    Index,
    UniqueConstraint,
    Column,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


# ---------------------------------------------------------------------------
# 多对多关联表：post_tags
# 替代 posts.tags 字符串字段，保留原 tags TEXT 列用于过渡期。
# ---------------------------------------------------------------------------
post_tags = db.Table(
    "post_tags",
    Column(
        "post_id",
        Integer,
        ForeignKey("posts.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "tag_id",
        Integer,
        ForeignKey("tags.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "created_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    ),
)


class Tag(db.Model):
    """标签表。

    替代 ``posts.tags`` 字符串字段，实现规范化的多对多标签关系。
    过渡期 ``posts.tags`` 文本列仍然保留，供旧代码读取。
    """

    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    posts: Mapped[list["Post"]] = relationship(
        secondary=post_tags, back_populates="tags_rel",
    )

    def __repr__(self) -> str:
        return f"<Tag {self.name}>"


class Post(db.Model):
    """帖子表。

    改造要点：
    - 新增软删除字段 ``deleted_at`` / ``deleted_by``。
    - ``tags`` TEXT 列保留用于过渡，新逻辑应通过 ``post_tags`` 关联表操作。
    - 所有时间字段使用 UTC ``DateTime(timezone=True)``。
    """

    __tablename__ = "posts"
    __table_args__ = (
        Index("idx_posts_created_at", "created_at", "id"),
        Index("idx_posts_user_created", "user_id", "created_at"),
        Index("idx_posts_tags", "tags"),
        Index("idx_posts_profile_pinned", "user_id", "profile_pinned", "profile_pinned_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True,
    )

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)

    # 过渡期保留的字符串标签字段（旧逻辑读取，新逻辑用 post_tags 关联表）
    tags: Mapped[str] = mapped_column(
        Text, nullable=False, default="校园生活", server_default="校园生活",
    )

    images: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]",
    )

    # 附件
    attachment_path: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="",
    )
    attachment_filename: Mapped[str] = mapped_column(
        String(256), nullable=False, default="", server_default="",
    )
    attachment_size: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )
    attachment_uploaded_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    attachment_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    view_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
    )

    # 个人主页置顶
    profile_pinned: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0",
    )
    profile_pinned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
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
    # 作者本人编辑后写入；树洞贴永不会有此值（树洞贴禁止编辑）
    edited_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # ---- 关系 ----
    author: Mapped["User"] = relationship(back_populates="posts", foreign_keys="[Post.user_id]")
    deleted_by_user: Mapped[Optional["User"]] = relationship(
        foreign_keys="[Post.deleted_by]",
    )
    tags_rel: Mapped[list["Tag"]] = relationship(
        secondary=post_tags, back_populates="posts",
    )
    comments: Mapped[list["Comment"]] = relationship(
        back_populates="post", cascade="all, delete-orphan",
    )
    views: Mapped[list["PostView"]] = relationship(
        back_populates="post", cascade="all, delete-orphan",
    )
    likes: Mapped[list["PostLike"]] = relationship(
        back_populates="post", cascade="all, delete-orphan",
    )
    topic_pins: Mapped[list["TopicPin"]] = relationship(
        back_populates="post", cascade="all, delete-orphan",
    )
    poll: Mapped[Optional["Poll"]] = relationship(
        back_populates="post", uselist=False, cascade="all, delete-orphan",
    )

    # ---- 便捷属性 ----
    @property
    def is_deleted(self) -> bool:
        """是否已被软删除。"""
        return self.deleted_at is not None

    def __repr__(self) -> str:
        return f"<Post #{self.id} {self.title!r}>"


class PostView(db.Model):
    """帖子浏览记录表。

    每次访问帖子详情页写入一行；``user_id`` 可为空（未登录访客）。
    """

    __tablename__ = "post_views"
    __table_args__ = (
        Index("idx_post_views_post_id", "post_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), nullable=False,
    )
    user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    post: Mapped["Post"] = relationship(back_populates="views")
    user: Mapped[Optional["User"]] = relationship()

    def __repr__(self) -> str:
        return f"<PostView post_id={self.post_id} user_id={self.user_id}>"


class TopicPin(db.Model):
    """专题（标签）置顶表。

    按标签维度置顶帖子，同标签下同帖子唯一。
    """

    __tablename__ = "topic_pins"
    __table_args__ = (
        UniqueConstraint("tag", "post_id", name="uq_topic_pins_tag_post"),
        Index("idx_topic_pins_tag", "tag", "created_at"),
        Index("idx_topic_pins_post", "post_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    tag: Mapped[str] = mapped_column(String(64), nullable=False)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), nullable=False,
    )
    pinned_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    post: Mapped["Post"] = relationship(back_populates="topic_pins")
    pinner: Mapped["User"] = relationship()

    def __repr__(self) -> str:
        return f"<TopicPin tag={self.tag!r} post_id={self.post_id}>"
