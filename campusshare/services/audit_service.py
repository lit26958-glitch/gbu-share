"""审计日志服务。

提供管理员操作的审计记录写入和查询功能。
所有敏感操作（封禁/解封、删除/恢复内容、举报结案、邀请码创建、角色变更）
都必须通过本服务写入 AuditLog，确保可追溯。

使用 SQLAlchemy ORM 操作 ``audit_logs`` 表。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select, func, desc

from campusshare.extensions import db
from campusshare.models.audit import AuditLog, AuditAction, AuditTargetType


def create_audit_log(
    admin_id: int,
    action: AuditAction,
    target_type: AuditTargetType,
    target_id: Optional[int] = None,
    details: Optional[dict[str, Any]] = None,
    ip_address: Optional[str] = None,
) -> int:
    """写入一条审计日志；返回新记录 ID。

    Args:
        admin_id: 执行操作的管理员用户 ID
        action: 审计动作类型
        target_type: 目标对象类型
        target_id: 目标对象 ID（可为 None）
        details: 额外详情，会序列化为 JSON 存储
        ip_address: 操作者 IP 地址（可为 None）

    注意：本函数不自动 commit，调用方负责在事务中提交。
    """
    log = AuditLog(
        admin_id=admin_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=json.dumps(details, ensure_ascii=False, default=str) if details else "",
        ip_address=ip_address,
    )
    db.session.add(log)
    db.session.flush()  # 获取 ID，但不 commit
    return log.id


def get_audit_logs(
    limit: int = 50,
    offset: int = 0,
    action: Optional[AuditAction] = None,
    target_type: Optional[AuditTargetType] = None,
    admin_id: Optional[int] = None,
) -> list[dict]:
    """查询审计日志列表。

    返回 dict 列表，按时间倒序排列。
    """
    conditions = []
    if action is not None:
        conditions.append(AuditLog.action == action)
    if target_type is not None:
        conditions.append(AuditLog.target_type == target_type)
    if admin_id is not None:
        conditions.append(AuditLog.admin_id == admin_id)

    stmt = select(AuditLog, AuditLog.admin_id)
    if conditions:
        stmt = stmt.where(*conditions)
    stmt = stmt.order_by(desc(AuditLog.created_at), desc(AuditLog.id)).limit(limit).offset(offset)

    rows = db.session.execute(stmt).all()

    from campusshare.models.users import User
    admin_ids = {row[0].admin_id for row in rows}
    admins = {}
    if admin_ids:
        admin_rows = db.session.execute(
            select(User.id, User.nickname, User.student_no).where(User.id.in_(admin_ids))
        ).all()
        for row in admin_rows:
            admins[row.id] = {"nickname": row.nickname, "student_no": row.student_no}

    result = []
    for log, _ in rows:
        admin_info = admins.get(log.admin_id, {})
        details_raw = log.details or ""
        try:
            details_parsed = json.loads(details_raw) if details_raw else {}
        except (json.JSONDecodeError, TypeError):
            details_parsed = {"raw": details_raw}

        result.append({
            "id": log.id,
            "admin_id": log.admin_id,
            "admin_nickname": admin_info.get("nickname", "未知"),
            "admin_student_no": admin_info.get("student_no", ""),
            "action": log.action.value if log.action else "",
            "target_type": log.target_type.value if log.target_type else "",
            "target_id": log.target_id,
            "details": details_parsed,
            "ip_address": log.ip_address or "",
            "created_at": log.created_at.strftime("%Y-%m-%d %H:%M:%S") if log.created_at else "",
        })

    return result


def count_audit_logs(
    action: Optional[AuditAction] = None,
    target_type: Optional[AuditTargetType] = None,
    admin_id: Optional[int] = None,
) -> int:
    """统计审计日志总数（用于分页）。"""
    conditions = []
    if action is not None:
        conditions.append(AuditLog.action == action)
    if target_type is not None:
        conditions.append(AuditLog.target_type == target_type)
    if admin_id is not None:
        conditions.append(AuditLog.admin_id == admin_id)

    stmt = select(func.count(AuditLog.id))
    if conditions:
        stmt = stmt.where(*conditions)
    return db.session.execute(stmt).scalar() or 0
