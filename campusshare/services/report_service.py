"""举报服务。

覆盖原 ``database.py`` 中的举报相关函数。改造要点：
- 旧表用 ``target_type`` + ``target_id`` 多态指向帖子或评论；
  新模型用互斥的 ``post_id`` / ``comment_id`` 外键。
- 对外仍保留 ``target_type`` / ``target_id`` 参数与返回字段以兼容旧调用方
  （blueprints 仍按 ``target_type`` / ``target_id`` 取值）。
- 旧 ``status`` 是字符串（``pending`` / ``in_review`` / ``deleted`` /
  ``rejected``），新模型是 :class:`ReportStatus` 枚举。返回的 dict 中
  ``status`` / ``action`` 转为 ``.value`` 字符串。
- 举报列表需要 JOIN ``users`` 获取举报人昵称（``nickname``，旧字段名为
  ``username``）；返回 dict 中以 ``reporter_name`` / ``handler_admin_name``
  等字段名提供，与旧查询字段保持一致。

注意：
- ``resolve_report`` 返回 ``(bool, dict|None)`` 元组，与旧 database.py 运行时
  契约一致（blueprints 中 ``resolved, report_after = db.resolve_report(...)``）。
- 旧 ``resolution`` 取值 ``"deleted"`` / ``"rejected"`` 在内部映射到新枚举
  ``ReportStatus.resolved`` / ``ReportStatus.dismissed``。
"""

from __future__ import annotations

from typing import Optional, Union

from sqlalchemy import case, func, select
from sqlalchemy.orm import joinedload

from campusshare.extensions import db
from campusshare.models.comment import Comment
from campusshare.models.post import Post
from campusshare.models.report import Report, ReportAction, ReportStatus
from campusshare.models.users import User
from campusshare.services import model_to_dict
from campusshare.services.user_service import is_admin


# =====================================================
# 旧 status 字符串 → 新 ReportStatus 枚举映射
# =====================================================

_STATUS_ALIAS: dict[str, ReportStatus] = {
    # 新名
    "pending": ReportStatus.pending,
    "reviewing": ReportStatus.reviewing,
    "resolved": ReportStatus.resolved,
    "dismissed": ReportStatus.dismissed,
    # 旧名（兼容 blueprints 仍传入的旧字符串）
    "in_review": ReportStatus.reviewing,
    "deleted": ReportStatus.resolved,
    "rejected": ReportStatus.dismissed,
}


def _resolve_status_filter(
    status: Optional[Union[str, ReportStatus, Iterable[Union[str, ReportStatus]]]],
) -> Optional[list[ReportStatus]]:
    """把传入的 status（字符串 / 枚举 / 其可迭代）归一为 ReportStatus 列表。

    同时接受旧名（``in_review`` / ``deleted`` / ``rejected``）与新名
    （``reviewing`` / ``resolved`` / ``dismissed``）。None 表示不过滤。
    """
    if status is None:
        return None

    if isinstance(status, ReportStatus):
        return [status]

    if isinstance(status, str):
        resolved = _STATUS_ALIAS.get(status)
        if resolved is None:
            return []
        return [resolved]

    # 可迭代
    result: list[ReportStatus] = []
    for item in status:
        if isinstance(item, ReportStatus):
            result.append(item)
        else:
            resolved = _STATUS_ALIAS.get(str(item))
            if resolved is not None:
                result.append(resolved)
    return result


def _resolution_to_status(resolution: str) -> ReportStatus:
    """旧 resolution 字符串（``deleted`` / ``rejected``）映射到新枚举。"""
    if resolution == "deleted":
        return ReportStatus.resolved
    if resolution == "rejected":
        return ReportStatus.dismissed
    # 兼容直接传入新枚举值名
    if resolution == "resolved":
        return ReportStatus.resolved
    if resolution == "dismissed":
        return ReportStatus.dismissed
    raise ValueError("处理结果不正确")


def _report_load_options():
    """举报查询的统一 joinedload 选项。"""
    return (
        joinedload(Report.reporter),
        joinedload(Report.handler_admin),
        joinedload(Report.post).joinedload(Post.author),
        joinedload(Report.comment).joinedload(Comment.author),
        joinedload(Report.comment).joinedload(Comment.post),
    )


def _report_to_dict(report: Optional[Report]) -> Optional[dict]:
    """将 Report 模型转为 dict，附带旧字段别名与 JOIN 字段。

    ``model_to_dict`` 已将 ``status`` / ``action`` 枚举转为 ``.value`` 字符串，
    并包含 ``post_id`` / ``comment_id`` 原生列。本函数在此基础上补：
    - ``target_type`` / ``target_id``：派生自 post_id / comment_id（旧字段）。
    - ``post_id``：覆盖为「关联帖子 id」——帖子举报取 ``Report.post_id``，
      评论举报取 ``Comment.post_id``（与旧 SQL 的 CASE 一致）。
    - ``reporter_name`` / ``handler_admin_name``：来自 ``User.nickname``。
    - ``target_title`` / ``target_owner_id`` / ``target_owner_name``：
      帖子举报取帖子标题与帖子作者；评论举报取评论所属帖子标题与评论作者
      （与旧 SQL 的 CASE 分支一致）。
    """
    if report is None:
        return None

    d = model_to_dict(report)

    # ---- target_type / target_id（优先用实时外键，清理后回退快照）----
    if report.post_id is not None:
        target_type = "post"
        target_id = report.post_id
    elif report.comment_id is not None:
        target_type = "comment"
        target_id = report.comment_id
    elif report.target_type_snapshot:
        # 实体已被物理清理（purge），外键被 SET NULL，使用创建时写入的快照
        target_type = report.target_type_snapshot
        target_id = report.target_id_snapshot
    else:
        target_type = ""
        target_id = 0
    d["target_type"] = target_type
    d["target_id"] = target_id

    # ---- post_id：关联帖子 id（帖子举报=自身，评论举报=评论所属帖子）----
    if report.post_id is not None:
        d["post_id"] = report.post_id
    elif report.comment is not None and report.comment.post_id is not None:
        d["post_id"] = report.comment.post_id
    else:
        d["post_id"] = None

    # ---- 举报人 / 处理人昵称（旧字段名 reporter_name / handler_admin_name）----
    d["reporter_name"] = report.reporter.nickname if report.reporter is not None else ""
    d["handler_admin_name"] = (
        report.handler_admin.nickname if report.handler_admin is not None else ""
    )

    # ---- target_title / target_owner_id / target_owner_name ----
    if target_type == "post":
        post = report.post
        d["target_title"] = post.title if post is not None else ""
        d["target_owner_id"] = post.user_id if post is not None else None
        d["target_owner_name"] = (
            post.author.nickname if (post is not None and post.author is not None) else ""
        )
    else:
        comment = report.comment
        # 旧逻辑：评论举报的 target_title 取评论所属帖子的标题
        d["target_title"] = (
            comment.post.title
            if (comment is not None and comment.post is not None)
            else ""
        )
        d["target_owner_id"] = comment.user_id if comment is not None else None
        d["target_owner_name"] = (
            comment.author.nickname
            if (comment is not None and comment.author is not None)
            else ""
        )

    return d


# =====================================================
# 公开接口（兼容旧 database.py 签名）
# =====================================================

def create_report(
    target_type: str,
    target_id: int,
    reporter_id: int,
    reason: str,
) -> int:
    """创建一条举报，返回新举报 id。

    ``target_type`` 为 ``"post"`` / ``"comment"``，内部据此设置模型的
    ``post_id`` 或 ``comment_id``（互斥）。
    """
    if target_type not in ("post", "comment"):
        raise ValueError("举报对象类型不正确")

    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("请填写举报原因")
    if len(reason) > 300:
        raise ValueError("举报原因不能超过 300 字")

    # 校验举报对象存在
    if target_type == "post":
        target = db.session.execute(
            select(Post.id).where(Post.id == target_id)
        ).first()
    else:
        target = db.session.execute(
            select(Comment.id).where(Comment.id == target_id)
        ).first()
    if target is None:
        raise ValueError("举报对象不存在")

    # 评论举报的可见性校验（defense-in-depth，蓝图层已先行检查）
    if target_type == "comment":
        from campusshare.policies.comment_visibility import can_view_comment_by_id
        if not can_view_comment_by_id(target_id, reporter_id):
            raise ValueError("举报对象不存在")

    report = Report(
        post_id=target_id if target_type == "post" else None,
        comment_id=target_id if target_type == "comment" else None,
        reporter_id=reporter_id,
        reason=reason,
        status=ReportStatus.pending,
        target_type_snapshot=target_type,
        target_id_snapshot=target_id,
    )
    db.session.add(report)
    db.session.commit()
    return report.id


def count_pending_reports() -> int:
    """返回待处理举报数。"""
    count = db.session.execute(
        select(func.count())
        .select_from(Report)
        .where(Report.status == ReportStatus.pending)
    ).scalar()
    return count or 0


def get_recent_reports(limit: int = 8) -> list[dict]:
    """供 admin 首页「最近举报」分区使用。

    排序：pending(0) → reviewing(1) → 其它已处理(2)，同档内按 created_at DESC。
    """
    stmt = (
        select(Report)
        .options(*_report_load_options())
        .order_by(
            case(
                (Report.status == ReportStatus.pending, 0),
                (Report.status == ReportStatus.reviewing, 1),
                else_=2,
            ),
            Report.created_at.desc(),
            Report.id.desc(),
        )
        .limit(int(limit))
    )
    reports = db.session.execute(stmt).scalars().all()
    return [_report_to_dict(r) for r in reports]  # type: ignore[list-item]


def get_report_by_id(report_id: int) -> Optional[dict]:
    """按 id 查询单条举报（含举报人 / 处理人 / 目标信息）。"""
    stmt = (
        select(Report)
        .options(*_report_load_options())
        .where(Report.id == report_id)
    )
    report = db.session.execute(stmt).scalar_one_or_none()
    return _report_to_dict(report)


def get_reports_for_admin(
    status: Optional[Union[str, ReportStatus, list, tuple, set]] = None,
    limit: int = 80,
) -> list[dict]:
    """供 admin 举报列表页使用。

    ``status`` 可为：None（全部）/ 单个字符串或枚举 / 可迭代集合。
    同时接受旧名（``in_review`` / ``deleted`` / ``rejected``）与新名。
    """
    stmt = select(Report).options(*_report_load_options())

    statuses = _resolve_status_filter(status)
    if statuses is not None:
        if not statuses:
            return []
        stmt = stmt.where(Report.status.in_(statuses))

    stmt = stmt.order_by(
        case(
            (Report.status == ReportStatus.pending, 0),
            (Report.status == ReportStatus.reviewing, 1),
            else_=2,
        ),
        Report.created_at.desc(),
        Report.id.desc(),
    ).limit(int(limit))

    reports = db.session.execute(stmt).scalars().all()
    return [_report_to_dict(r) for r in reports]  # type: ignore[list-item]


def mark_report_in_review(report_id: int, admin_id: int) -> bool:
    """原子认领一条待处理举报。"""
    if not is_admin(admin_id):
        raise PermissionError("只有管理员才能处理举报")

    result = db.session.execute(
        db.update(Report)
        .where(
            Report.id == report_id,
            Report.status == ReportStatus.pending,
        )
        .values(
            status=ReportStatus.reviewing,
            handler_admin_id=admin_id,
            in_review_at=func.now(),
        )
    )
    db.session.commit()
    return result.rowcount == 1


def release_report_review(report_id: int, admin_id: int) -> bool:
    """审核人主动放弃举报处理，恢复为待处理。"""
    if not is_admin(admin_id):
        raise PermissionError("只有管理员才能处理举报")

    result = db.session.execute(
        db.update(Report)
        .where(
            Report.id == report_id,
            Report.status == ReportStatus.reviewing,
            Report.handler_admin_id == admin_id,
        )
        .values(
            status=ReportStatus.pending,
            handler_admin_id=None,
            in_review_at=None,
        )
    )
    db.session.commit()
    return result.rowcount == 1


def resolve_report(
    report_id: int,
    admin_id: int,
    resolution: str,
    admin_note: str = "",
    ip_address: Optional[str] = None,
) -> tuple[bool, Optional[dict]]:
    """原子完成已被当前管理员认领的举报。

    使用 :func:`moderation_service.resolve_report_with_audit` 完成事务，
    确保：内容快照保存 + 软删除内容 + 审计日志写入在同一事务中。

    旧 ``resolution`` 取值 ``"deleted"`` / ``"rejected"`` 在内部映射到
    ``ReportStatus.resolved`` / ``ReportStatus.dismissed``。

    返回 ``(是否成功, 处理后的举报 dict)`` 元组，与旧 database.py 运行时
    契约一致（blueprints 中 ``resolved, report_after = db.resolve_report(...)``）。
    """
    from campusshare.services.moderation_service import resolve_report_with_audit

    return resolve_report_with_audit(
        report_id=report_id,
        admin_id=admin_id,
        resolution=resolution,
        admin_note=admin_note,
        ip_address=ip_address,
    )


def get_report_by_comment_and_reporter(
    comment_id: int, reporter_id: int,
) -> Optional[dict]:
    """按评论 ID + 举报人查举报，不存在返回 None。

    供种子脚本做幂等检测：同一评论已被同一人举报则跳过。
    """
    report = db.session.execute(
        select(Report)
        .where(
            Report.comment_id == comment_id,
            Report.reporter_id == reporter_id,
        )
        .limit(1)
    ).scalar_one_or_none()

    if report is None:
        return None

    return {"id": report.id, "status": report.status.value}


def reopen_report_review(report_id: int, admin_id: int, resolution: str) -> bool:
    """删除被举报内容失败时，把本次处理恢复为审核中。

    ``resolution`` 为旧取值（``"deleted"`` / ``"rejected"``），内部映射到
    刚被 :func:`resolve_report` 设置的 ``ReportStatus``，用于 WHERE 匹配。
    """
    if not is_admin(admin_id):
        raise PermissionError("只有管理员才能处理举报")

    target_status = _resolution_to_status(resolution)
    result = db.session.execute(
        db.update(Report)
        .where(
            Report.id == report_id,
            Report.status == target_status,
            Report.handler_admin_id == admin_id,
        )
        .values(
            status=ReportStatus.reviewing,
            handled_at=None,
            resolution="",
            admin_note="",
        )
    )
    db.session.commit()
    return result.rowcount == 1
