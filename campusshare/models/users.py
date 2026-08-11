"""用户模型。

权威角色来源为 ``role`` 字段，不再使用 ``is_admin``。
``signature`` 已迁移到 ``user_profiles`` 表。
所有时间字段使用 UTC ``DateTime(timezone=True)``。
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Optional

from sqlalchemy import String, Text, ForeignKey, DateTime, func, Enum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


class UserRole(enum.Enum):
    """用户角色：决定可访问的管理面板与权限。"""

    user = "user"
    site_admin = "site_admin"
    tree_hole_admin = "tree_hole_admin"


class UserStatus(enum.Enum):
    """用户状态：``active`` 正常 / ``banned`` 已封禁。"""

    active = "active"
    banned = "banned"


class User(db.Model):
    """用户表。

    改造要点：
    - ``nickname`` 存储显示昵称（原样），``nickname_key`` 存储
      ``nickname.casefold()`` 用于大小写不敏感的唯一约束。
      此设计兼容 PostgreSQL（NOCASE 是 SQLite 专有排序规则）。
    - ``role`` 为权威角色字段，替代旧的 ``is_admin``。
    - ``status`` + 封禁三元组（``banned_at`` / ``banned_reason`` / ``banned_by``）。
    - ``signature`` 已移至 :class:`~campusshare.models.user_profile.UserProfile`。
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)

    # 学号——注册时确定，不可更改
    student_no: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, index=True,
    )

    # 昵称——显示用，原样存储
    nickname: Mapped[str] = mapped_column(
        String(64), nullable=False, index=True,
    )

    # 昵称归一化键——casefold() 后的值，用于大小写不敏感唯一约束
    nickname_key: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True,
    )

    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    avatar: Mapped[str] = mapped_column(
        String(256), nullable=False,
        default="avatars/default.png", server_default="avatars/default.png",
    )
    background_image: Mapped[str] = mapped_column(
        String(256), nullable=False, default="", server_default="",
    )

    # ---- 权威角色 & 状态 ----
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole), nullable=False,
        default=UserRole.user, server_default="user",
    )
    status: Mapped[UserStatus] = mapped_column(
        Enum(UserStatus), nullable=False,
        default=UserStatus.active, server_default="active",
    )

    # ---- 封禁字段 ----
    banned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    banned_reason: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="",
    )
    banned_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    profile: Mapped["UserProfile"] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan",
    )
    posts: Mapped[list["Post"]] = relationship(
        back_populates="author", foreign_keys="[Post.user_id]",
        cascade="all, delete-orphan",
    )
    comments: Mapped[list["Comment"]] = relationship(
        back_populates="author", foreign_keys="[Comment.user_id]",
        cascade="all, delete-orphan",
    )
    post_likes: Mapped[list["PostLike"]] = relationship(
        back_populates="user", cascade="all, delete-orphan",
    )
    comment_likes: Mapped[list["CommentLike"]] = relationship(
        back_populates="user", cascade="all, delete-orphan",
    )
    following: Mapped[list["Follow"]] = relationship(
        foreign_keys="[Follow.follower_id]", back_populates="follower",
        cascade="all, delete-orphan",
    )
    followers: Mapped[list["Follow"]] = relationship(
        foreign_keys="[Follow.following_id]", back_populates="following",
        cascade="all, delete-orphan",
    )
    notifications: Mapped[list["Notification"]] = relationship(
        foreign_keys="[Notification.recipient_id]", back_populates="recipient",
        cascade="all, delete-orphan",
    )
    notifications_as_actor: Mapped[list["Notification"]] = relationship(
        foreign_keys="[Notification.actor_id]", back_populates="actor",
    )
    reports_made: Mapped[list["Report"]] = relationship(
        foreign_keys="[Report.reporter_id]", back_populates="reporter",
        cascade="all, delete-orphan",
    )
    reports_handled: Mapped[list["Report"]] = relationship(
        foreign_keys="[Report.handler_admin_id]", back_populates="handler_admin",
    )
    tree_hole_submissions: Mapped[list["TreeHoleSubmission"]] = relationship(
        foreign_keys="[TreeHoleSubmission.submitter_id]", back_populates="submitter",
        cascade="all, delete-orphan",
    )
    tree_hole_reviews: Mapped[list["TreeHoleSubmission"]] = relationship(
        foreign_keys="[TreeHoleSubmission.reviewer_id]", back_populates="reviewer",
    )
    announcements: Mapped[list["Announcement"]] = relationship(
        foreign_keys="[Announcement.author_id]", back_populates="author",
        cascade="all, delete-orphan",
    )
    invite_codes_created: Mapped[list["InviteCode"]] = relationship(
        foreign_keys="[InviteCode.created_by]", back_populates="creator",
        cascade="all, delete-orphan",
    )
    audit_logs: Mapped[list["AuditLog"]] = relationship(
        foreign_keys="[AuditLog.admin_id]", back_populates="admin",
    )

    # ---- 便捷属性 ----
    @property
    def is_site_admin(self) -> bool:
        """是否为站点管理员。"""
        return self.role == UserRole.site_admin

    @property
    def is_tree_hole_admin(self) -> bool:
        """是否为树洞管理员。"""
        return self.role == UserRole.tree_hole_admin

    @property
    def is_banned(self) -> bool:
        """是否被封禁。"""
        return self.status == UserStatus.banned

    def __repr__(self) -> str:
        return f"<User {self.student_no} ({self.nickname})>"
