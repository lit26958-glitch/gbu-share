"""公告服务。

覆盖原 ``database.py`` 中的公告相关函数：
- 公告 CRUD（创建、编辑、删除、查询）
- 公告列表（含置顶排序）
- 首页公告置顶（设置/取消，限制最多 N 条）

使用 SQLAlchemy ORM 操作 ``announcements`` 表，返回 dict 以兼容旧调用链。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from sqlalchemy import desc, func, select, update
from sqlalchemy.orm import joinedload

from campusshare.extensions import db
from campusshare.models.announcement import Announcement
from campusshare.services import model_to_dict
from campusshare.services.user_service import is_admin


# =====================================================
# 内部 helper
# =====================================================

def _json_list(values) -> str:
    """将值列表序列化为 JSON 字符串。

    - ``None`` / 空值 → ``"[]"``
    - 已是 JSON 字符串 → 原样返回
    - 可迭代对象 → 序列化为 JSON 数组
    """
    if not values:
        return "[]"
    if isinstance(values, str):
        return values
    return json.dumps(list(values), ensure_ascii=False)


def _announcement_to_dict(announcement: Announcement) -> Optional[dict]:
    """将 Announcement 模型转为 dict，附加联表字段。

    旧模板使用的额外字段：
    - ``username`` → 作者昵称（``User.nickname``）
    - ``pinned_by_name`` → 置顶操作人昵称
    """
    d = model_to_dict(announcement)
    if d is None:
        return None

    author = announcement.author
    pinner = announcement.pinner

    d["username"] = author.nickname if author is not None else None
    d["pinned_by_name"] = pinner.nickname if pinner is not None else None
    return d


def _base_query():
    """构建带作者和置顶人预加载的公告查询。

    ``author`` 为 INNER JOIN（非空外键），``pinner`` 为 LEFT OUTER JOIN
    （可空外键），与旧 SQL 的 JOIN / LEFT JOIN 行为一致。
    """
    return (
        select(Announcement)
        .options(
            joinedload(Announcement.author),
            joinedload(Announcement.pinner),
        )
    )


# =====================================================
# 公告查询
# =====================================================

def get_all_announcements(limit: Optional[int] = None) -> list[dict]:
    """返回所有公告，按置顶优先、时间倒序排列。

    每条记录附带作者昵称（``username``）和置顶人昵称（``pinned_by_name``）。
    ``limit`` 为 ``None`` 或 0 时不限制条数。
    """
    stmt = _base_query().order_by(
        desc(Announcement.is_pinned),
        desc(Announcement.pinned_at),
        desc(Announcement.created_at),
        desc(Announcement.id),
    )

    if limit:
        stmt = stmt.limit(int(limit))

    rows = db.session.execute(stmt).scalars().all()
    return [_announcement_to_dict(a) for a in rows]


def get_pinned_announcements(limit: int = 3) -> list[dict]:
    """返回置顶公告，按置顶时间倒序排列。"""
    stmt = (
        _base_query()
        .where(Announcement.is_pinned.is_(True))
        .order_by(
            desc(Announcement.pinned_at),
            desc(Announcement.created_at),
            desc(Announcement.id),
        )
        .limit(int(limit))
    )

    rows = db.session.execute(stmt).scalars().all()
    return [_announcement_to_dict(a) for a in rows]


def get_announcement_by_id(announcement_id: int) -> Optional[dict]:
    """按 ID 查询公告详情；不存在返回 None。"""
    stmt = _base_query().where(Announcement.id == announcement_id)
    announcement = db.session.execute(stmt).scalars().first()

    if announcement is None:
        return None
    return _announcement_to_dict(announcement)


# =====================================================
# 公告 CRUD
# =====================================================

def create_announcement(
    author_id: int,
    title: str,
    content: str,
    images: Optional[list] = None,
) -> int:
    """创建公告；返回新公告 ID。

    仅管理员可调用，否则抛出 ``PermissionError``。
    """
    if not is_admin(author_id):
        raise PermissionError("只有管理员才能发布公告")

    title = (title or "").strip()
    content = (content or "").strip()

    if not title or not content:
        raise ValueError("标题和内容不能为空")

    announcement = Announcement(
        author_id=author_id,
        title=title,
        content=content,
        images=_json_list(images),
    )
    db.session.add(announcement)
    db.session.commit()
    return announcement.id


def update_announcement(
    announcement_id: int,
    editor_id: int,
    title: str,
    content: str,
    images: Optional[list] = None,
) -> None:
    """编辑公告。

    仅管理员可调用。``images`` 为 ``None`` 时只更新标题和内容，
    否则同时更新图片列表。``updated_at`` 由数据库 ``onupdate`` 自动刷新。
    """
    if not is_admin(editor_id):
        raise PermissionError("只有管理员才能修改公告")

    title = (title or "").strip()
    content = (content or "").strip()

    if not title or not content:
        raise ValueError("标题和内容不能为空")

    values = {
        "title": title,
        "content": content,
    }
    if images is not None:
        values["images"] = _json_list(images)

    db.session.execute(
        update(Announcement)
        .where(Announcement.id == announcement_id)
        .values(**values)
    )
    db.session.commit()


def delete_announcement(announcement_id: int, operator_id: int) -> None:
    """删除公告。

    仅管理员可调用；公告不存在时静默忽略（与旧实现行为一致）。
    """
    if not is_admin(operator_id):
        raise PermissionError("只有管理员才能删除公告")

    announcement = db.session.get(Announcement, announcement_id)
    if announcement is not None:
        db.session.delete(announcement)
    db.session.commit()


def set_announcement_pinned(
    announcement_id: int,
    operator_id: int,
    pinned: bool,
    max_pins: int = 3,
) -> None:
    """设置或取消公告置顶。

    仅管理员可调用。置顶时若已有 ``max_pins`` 条置顶公告则抛出 ``ValueError``。
    取消置顶时清空 ``pinned_by`` 和 ``pinned_at``。
    """
    if not is_admin(operator_id):
        raise PermissionError("只有管理员才能设置公告置顶")

    announcement = db.session.get(Announcement, announcement_id)
    if announcement is None:
        raise ValueError("公告不存在")

    if pinned:
        pinned_count = db.session.execute(
            select(func.count(Announcement.id)).where(
                Announcement.is_pinned.is_(True),
                Announcement.id != announcement_id,
            )
        ).scalar() or 0

        if pinned_count >= max_pins:
            raise ValueError(f"首页最多置顶 {max_pins} 条公告")

        announcement.is_pinned = True
        announcement.pinned_by = operator_id
        announcement.pinned_at = datetime.utcnow()
    else:
        announcement.is_pinned = False
        announcement.pinned_by = None
        announcement.pinned_at = None

    db.session.commit()
