"""审计日志模型。

``audit_logs`` 表记录管理员的敏感操作（封禁用户、删除内容、处理举报、
置顶公告、创建邀请码等），供安全审计与合规追溯。
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Optional

from sqlalchemy import String, Text, Integer, ForeignKey, DateTime, func, Index, Enum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from campusshare.extensions import db


class AuditAction(enum.Enum):
    """审计动作类型。

    覆盖站点管理员与树洞管理员的常见敏感操作。
    """

    # 用户管理
    ban_user = "ban_user"
    unban_user = "unban_user"
    change_role = "change_role"

    # 内容管理
    delete_post = "delete_post"
    restore_post = "restore_post"
    delete_comment = "delete_comment"
    restore_comment = "restore_comment"
    pin_post = "pin_post"
    unpin_post = "unpin_post"

    # 举报处理
    resolve_report = "resolve_report"
    dismiss_report = "dismiss_report"

    # 公告管理
    create_announcement = "create_announcement"
    update_announcement = "update_announcement"
    delete_announcement = "delete_announcement"
    pin_announcement = "pin_announcement"
    unpin_announcement = "unpin_announcement"

    # 树洞审批
    approve_tree_hole = "approve_tree_hole"
    reject_tree_hole = "reject_tree_hole"

    # 邀请码管理
    create_invite_code = "create_invite_code"
    revoke_invite_code = "revoke_invite_code"

    # 其他
    other = "other"


class AuditTargetType(enum.Enum):
    """审计目标类型。"""

    user = "user"
    post = "post"
    comment = "comment"
    report = "report"
    announcement = "announcement"
    tree_hole_submission = "tree_hole_submission"
    invite_code = "invite_code"
    other = "other"


class AuditLog(db.Model):
    """审计日志表。

    每条记录对应一次管理员操作，包含操作人、动作、目标、详情与时间戳。
    ``details`` 以自由文本或 JSON 字符串形式保存补充信息。
    """

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("idx_audit_logs_admin_created", "admin_id", "created_at"),
        Index("idx_audit_logs_action", "action"),
        Index("idx_audit_logs_target", "target_type", "target_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    # 操作管理员
    admin_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
    )

    # 动作
    action: Mapped[AuditAction] = mapped_column(
        Enum(AuditAction), nullable=False,
    )

    # 目标类型与 ID
    target_type: Mapped[AuditTargetType] = mapped_column(
        Enum(AuditTargetType), nullable=False,
    )
    target_id: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True,
    )

    # 补充详情（JSON 字符串或自由文本）
    details: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="",
    )

    # 操作来源 IP（用于安全审计）
    ip_address: Mapped[Optional[str]] = mapped_column(
        String(45), nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=func.now(), server_default=func.now(),
    )

    # ---- 关系 ----
    admin: Mapped["User"] = relationship(
        foreign_keys="[AuditLog.admin_id]", back_populates="audit_logs",
    )

    def __repr__(self) -> str:
        return (
            f"<AuditLog #{self.id} admin={self.admin_id} "
            f"action={self.action.value} target={self.target_type.value}:{self.target_id}>"
        )
