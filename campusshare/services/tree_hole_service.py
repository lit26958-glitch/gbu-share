"""树洞投稿服务。

覆盖原 ``database.py`` 中的树洞相关函数（共 11 个）。改造要点：

- 旧表 ``status`` 为字符串（``pending`` / ``in_review`` / ``approved`` /
  ``rejected``），新模型为 :class:`TreeHoleStatus` 枚举。返回 dict 中
  ``status`` 经 :func:`model_to_dict` 转为 ``.value`` 字符串，与旧调用方
  的字符串比较（如 ``submission["status"] == "in_review"``）完全兼容。
- 旧 SQL 用 JOIN ``users`` 取 ``submitter_username`` / ``reviewer_username``；
  新模型通过 :func:`joinedload` 预载 ``submitter`` / ``reviewer`` 关系后取
  ``User.nickname``，返回 dict 字段名保持一致。
- ``images`` 字段为 JSON 字符串文本，统一用 :func:`_json_list` 归一
  （接受列表 / JSON 字符串 / None）。
- 认领 / 释放 / 通过 / 驳回 四个写操作沿用旧 database.py 的原子 UPDATE 模式：
  以 ``status``（+ ``reviewer_id``）作为 WHERE 条件，检查 ``rowcount == 1``
  确认只更新了预期的一行，避免并发下的双重处理。
- ``begin_tree_hole_review`` / ``release_tree_hole_review`` 需树洞管理员权限，
  非管理员抛 :class:`PermissionError`（与旧实现一致）。
"""

from __future__ import annotations

import json
from typing import Optional

from sqlalchemy import case, func, select, update
from sqlalchemy.orm import joinedload

from campusshare.extensions import db
from campusshare.models.tree_hole import TreeHoleSubmission, TreeHoleStatus
from campusshare.models.users import User
from campusshare.services import model_to_dict
from campusshare.services.user_service import is_tree_hole_admin


# =====================================================
# 内部辅助
# =====================================================

def _json_list(values):
    """把图片列表归一为 JSON 字符串。

    - None / 空值 → ``"[]"``
    - 已是字符串（旧调用方可能直接传 JSON 文本）→ 原样返回
    - 其它可迭代 → ``json.dumps(list(values), ensure_ascii=False)``
    """
    if not values:
        return "[]"
    if isinstance(values, str):
        return values
    return json.dumps(list(values), ensure_ascii=False)


def _submission_load_options():
    """树洞投稿查询的统一 joinedload 选项：预载投稿人与审核人。"""
    return (
        joinedload(TreeHoleSubmission.submitter),
        joinedload(TreeHoleSubmission.reviewer),
    )


def _submission_to_dict(submission: Optional[TreeHoleSubmission]) -> Optional[dict]:
    """将 TreeHoleSubmission 模型转为 dict，附带投稿人 / 审核人昵称。

    - 基本字段由 :func:`model_to_dict` 转换（``status`` 枚举转 ``.value`` 字符串，
      ``is_anonymous`` 保持布尔值，blueprints 中用 ``safe_int()`` 兼容）。
    - 额外 ``submitter_username``：投稿人昵称（``User.nickname``）。
    - 额外 ``reviewer_username``：审核人昵称，未认领时为 ``None``。
    """
    if submission is None:
        return None

    d = model_to_dict(submission)
    d["submitter_username"] = (
        submission.submitter.nickname if submission.submitter is not None else None
    )
    d["reviewer_username"] = (
        submission.reviewer.nickname if submission.reviewer is not None else None
    )
    return d


# =====================================================
# 公开接口（兼容旧 database.py 签名）
# =====================================================

def create_tree_hole_submission(
    submitter_id, content, images=None, is_anonymous=True
) -> int:
    """创建一条树洞投稿，返回新投稿 id。

    - 内容非空，最多 4000 字。
    - 需校验投稿人存在（``submitter_id`` 指向真实用户）。
    - ``images`` 接受列表 / JSON 字符串 / None，内部用 :func:`_json_list` 归一。
    """
    content = str(content or "").strip()
    if not content:
        raise ValueError("投稿内容不能为空")
    if len(content) > 4000:
        raise ValueError("投稿内容过长（最多 4000 字）")

    # 校验投稿人存在
    submitter = db.session.execute(
        select(User.id).where(User.id == submitter_id)
    ).first()
    if submitter is None:
        raise ValueError("登录状态已失效，请重新登录")

    submission = TreeHoleSubmission(
        submitter_id=submitter_id,
        content=content,
        images=_json_list(images),
        is_anonymous=bool(is_anonymous),
        status=TreeHoleStatus.pending,
    )
    db.session.add(submission)
    db.session.commit()
    return submission.id


def get_tree_hole_submission(submission_id) -> Optional[dict]:
    """按 id 查询单条投稿详情，含投稿人 / 审核人昵称。"""
    stmt = (
        select(TreeHoleSubmission)
        .options(*_submission_load_options())
        .where(TreeHoleSubmission.id == submission_id)
    )
    submission = db.session.execute(stmt).scalar_one_or_none()
    return _submission_to_dict(submission)


def list_tree_hole_review_submissions(limit: int = 50) -> list[dict]:
    """列出待审核 / 审核中的投稿。

    排序：``in_review`` 排前，``pending`` 随后，同档内按 ``created_at`` 正序
    （先投稿的先处理），再按 ``id`` 正序兜底——与旧 SQL 的 ``CASE ... WHEN``
    分支一致。
    """
    stmt = (
        select(TreeHoleSubmission)
        .options(*_submission_load_options())
        .where(
            TreeHoleSubmission.status.in_(
                [TreeHoleStatus.pending, TreeHoleStatus.in_review]
            )
        )
        .order_by(
            case(
                (TreeHoleSubmission.status == TreeHoleStatus.in_review, 0),
                else_=1,
            ),
            TreeHoleSubmission.created_at.asc(),
            TreeHoleSubmission.id.asc(),
        )
        .limit(int(limit))
    )
    submissions = db.session.execute(stmt).scalars().all()
    return [_submission_to_dict(s) for s in submissions]


def count_pending_tree_hole_submissions() -> int:
    """统计待审核（``pending``）投稿数量。"""
    count = db.session.execute(
        select(func.count())
        .select_from(TreeHoleSubmission)
        .where(TreeHoleSubmission.status == TreeHoleStatus.pending)
    ).scalar()
    return count or 0


def list_my_tree_hole_submissions(submitter_id, limit: int = 50) -> list[dict]:
    """列出某用户自己的投稿（时间倒序），含审核人昵称。"""
    stmt = (
        select(TreeHoleSubmission)
        .options(*_submission_load_options())
        .where(TreeHoleSubmission.submitter_id == submitter_id)
        .order_by(
            TreeHoleSubmission.created_at.desc(),
            TreeHoleSubmission.id.desc(),
        )
        .limit(int(limit))
    )
    submissions = db.session.execute(stmt).scalars().all()
    return [_submission_to_dict(s) for s in submissions]


def get_tree_hole_submission_by_post(post_id) -> Optional[dict]:
    """根据帖子 id 反查投稿（"投稿人身份评论"功能需要）。"""
    stmt = (
        select(TreeHoleSubmission)
        .options(*_submission_load_options())
        .where(TreeHoleSubmission.post_id == post_id)
        .limit(1)
    )
    submission = db.session.execute(stmt).scalar_one_or_none()
    return _submission_to_dict(submission)


def is_tree_hole_post_submitter(post_id, user_id) -> bool:
    """判断 ``user_id`` 是否为树洞帖（``post_id``）背后的真实投稿人。"""
    if not post_id or not user_id:
        return False
    submission = get_tree_hole_submission_by_post(post_id)
    if submission is None:
        return False
    return int(submission["submitter_id"]) == int(user_id)


def approve_tree_hole_submission(submission_id, reviewer_id, post_id) -> bool:
    """审批通过一条已被当前审核人认领的投稿。

    原子更新条件：``status = in_review`` 且 ``reviewer_id`` 匹配。
    通过后写入 ``post_id`` 与 ``reviewed_at``。
    """
    result = db.session.execute(
        update(TreeHoleSubmission)
        .where(
            TreeHoleSubmission.id == submission_id,
            TreeHoleSubmission.status == TreeHoleStatus.in_review,
            TreeHoleSubmission.reviewer_id == reviewer_id,
        )
        .values(
            status=TreeHoleStatus.approved,
            reviewer_id=reviewer_id,
            post_id=post_id,
            reviewed_at=func.now(),
        )
    )
    db.session.commit()
    return result.rowcount == 1


# =====================================================
# 测试 / 种子数据辅助
# =====================================================

def seed_approved_tree_hole_submission(
    submitter_id, content, post_id, is_anonymous=True,
) -> int:
    """直接创建一条已通过状态的树洞投稿（供测试 / 种子脚本使用）。

    正常流程是 ``create → begin_review → approve`` 三步；
    测试场景需要跳过审核流程，直接绑定 ``post_id`` 并标记为 ``approved``。
    """
    submission = TreeHoleSubmission(
        submitter_id=submitter_id,
        content=str(content or ""),
        images=None,
        is_anonymous=bool(is_anonymous),
        status=TreeHoleStatus.approved,
        post_id=post_id,
        reviewed_at=func.now(),
    )
    db.session.add(submission)
    db.session.commit()
    return submission.id


def reject_tree_hole_submission(submission_id, reviewer_id, reason) -> bool:
    """驳回一条已被当前审核人认领的投稿。

    原子更新条件：``status = in_review`` 且 ``reviewer_id`` 匹配。
    ``reason`` 最多 500 字（超出截断）。
    """
    reason = str(reason or "").strip()[:500]
    result = db.session.execute(
        update(TreeHoleSubmission)
        .where(
            TreeHoleSubmission.id == submission_id,
            TreeHoleSubmission.status == TreeHoleStatus.in_review,
            TreeHoleSubmission.reviewer_id == reviewer_id,
        )
        .values(
            status=TreeHoleStatus.rejected,
            reviewer_id=reviewer_id,
            reject_reason=reason,
            reviewed_at=func.now(),
        )
    )
    db.session.commit()
    return result.rowcount == 1


def begin_tree_hole_review(submission_id, reviewer_id) -> bool:
    """原子认领一条待审投稿。

    需树洞管理员权限；认领条件 ``status = pending``。
    """
    if not is_tree_hole_admin(reviewer_id):
        raise PermissionError("只有树洞管理员可以审核投稿")

    result = db.session.execute(
        update(TreeHoleSubmission)
        .where(
            TreeHoleSubmission.id == submission_id,
            TreeHoleSubmission.status == TreeHoleStatus.pending,
        )
        .values(
            status=TreeHoleStatus.in_review,
            reviewer_id=reviewer_id,
            in_review_at=func.now(),
        )
    )
    db.session.commit()
    return result.rowcount == 1


def get_tree_hole_submission_by_content_prefix(
    submitter_id: int, prefix: str,
) -> Optional[dict]:
    """按投稿人 + 内容前缀查投稿，不存在返回 None。

    供种子脚本做幂等去重：同投稿人 + 同内容前缀已存在则跳过。
    返回 dict 包含 ``id`` / ``post_id`` / ``status``。
    """
    submission = db.session.execute(
        select(TreeHoleSubmission)
        .where(
            TreeHoleSubmission.submitter_id == submitter_id,
            TreeHoleSubmission.content.like(f"{prefix}%"),
        )
        .limit(1)
    ).scalar_one_or_none()

    if submission is None:
        return None

    return {
        "id": submission.id,
        "post_id": submission.post_id,
        "status": submission.status.value,
    }


def release_tree_hole_review(submission_id, reviewer_id) -> bool:
    """审核人主动放弃审核，恢复投稿为待审。

    需树洞管理员权限；释放条件 ``status = in_review`` 且 ``reviewer_id`` 匹配。
    释放时清空 ``reviewer_id`` 与 ``in_review_at``。
    """
    if not is_tree_hole_admin(reviewer_id):
        raise PermissionError("只有树洞管理员可以审核投稿")

    result = db.session.execute(
        update(TreeHoleSubmission)
        .where(
            TreeHoleSubmission.id == submission_id,
            TreeHoleSubmission.status == TreeHoleStatus.in_review,
            TreeHoleSubmission.reviewer_id == reviewer_id,
        )
        .values(
            status=TreeHoleStatus.pending,
            reviewer_id=None,
            in_review_at=None,
        )
    )
    db.session.commit()
    return result.rowcount == 1
