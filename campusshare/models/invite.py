"""邀请码模型。

替代原 ``admin_invite_codes`` 表。改造要点：
- 不再明文存储邀请码，仅保存 ``code_hash``（SHA-256）。
- ``bound_student_no`` 绑定具体学号，仅该学号注册时可使用。
- ``role`` 指定注册后授予的角色。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import String, DateTime, ForeignKey, func, Index, Enum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db
from campusshare.models.users import UserRole


class InviteCode(db.Model):
    """邀请码表。

    一次性邀请码：``site_admin`` 与 ``tree_hole_admin`` 段位学号注册时
    必须填一个匹配 ``role`` 的未用未过期邀请码。

    安全设计：
    - ``code_hash`` 存储 SHA-256 哈希，不存明文。
    - ``bound_student_no`` 绑定具体学号，防止邀请码被他人盗用。

    bootstrap 例外：表为空且数据库里还没有任何站点管理员时，
    首次注册可免邀请码（应用层逻辑判断）。
    """

    __tablename__ = "invite_codes"
    __table_args__ = (
        Index("idx_invite_codes_unused", "used_at", "expires_at"),
        Index("idx_invite_codes_created", "created_at"),
        Index("idx_invite_codes_bound_student_no", "bound_student_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    # 邀请码哈希（SHA-256），不存明文
    code_hash: Mapped[str] = mapped_column(
        String(128), unique=True, nullable=False, index=True,
    )

    # 绑定的学号：仅该学号注册时可使用此邀请码
    # 索引由 __table_args__ 中的 idx_invite_codes_bound_student_no 提供
    bound_student_no: Mapped[str] = mapped_column(
        String(32), nullable=False,
    )

    # 注册后授予的角色
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole), nullable=False,
    )

    # 创建者（必须是 site_admin）
    created_by: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )

    # 使用记录
    used_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # ---- 关系 ----
    creator: Mapped["User"] = relationship(
        foreign_keys="[InviteCode.created_by]", back_populates="invite_codes_created",
    )
    used_by_user: Mapped[Optional["User"]] = relationship(
        foreign_keys="[InviteCode.used_by]",
    )

    # ---- 便捷属性 ----
    @property
    def is_used(self) -> bool:
        """是否已被使用。"""
        return self.used_at is not None

    @property
    def is_expired(self) -> bool:
        """是否已过期。"""
        # PostgreSQL returns timezone-aware values for DateTime(timezone=True),
        # while SQLite returns naive values. Compare using the same awareness.
        if self.expires_at.tzinfo is not None:
            now = datetime.now(self.expires_at.tzinfo)
        else:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
        return now > self.expires_at

    def __repr__(self) -> str:
        return f"<InviteCode #{self.id} role={self.role.value} bound={self.bound_student_no}>"
