"""邀请码服务。

覆盖原 ``database.py`` 中的管理员邀请码相关函数。改造要点：
- 旧表 ``admin_invite_codes`` 明文存储 ``code``（主键）；
  新表 ``invite_codes`` 仅保存 ``code_hash``（SHA-256，唯一索引）。
  因此本模块生成的明文 code 只在创建时返回一次，之后无法从库中还原。
- 旧 ``role`` 是字符串，新列 ``role`` 是 :class:`UserRole` 枚举。
- 新增 ``bound_student_no`` 列（NOT NULL），绑定具体学号。
  ``bound_student_no`` 是必填参数，创建时必须显式传入，并校验其与 ``role``
  匹配的学号段一致（site_admin: 25100081-25100085，
  tree_hole_admin: 25100086-25100090）。

对外函数签名与旧 database.py 保持一致，返回 dict / 基础类型以兼容旧调用链。
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from campusshare.extensions import db
from campusshare.models.invite import InviteCode
from campusshare.models.users import User, UserRole
from campusshare.services import model_to_dict
from campusshare.services.user_service import (
    INVITE_CODE_BYTES,
    INVITE_CODE_DEFAULT_TTL_HOURS,
    INVITE_ROLE_USER,
    INVITE_ROLE_SITE_ADMIN,
    INVITE_ROLE_TREE_HOLE_ADMIN,
    _is_admin_student_no,
    _is_tree_hole_admin_student_no,
    is_valid_student_no,
)


# =====================================================
# 内部 helper
# =====================================================

def _hash_code(code: str) -> str:
    """计算邀请码明文的 SHA-256 哈希（十六进制小写）。"""
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def hash_invite_code(code: str) -> str:
    """公开接口：计算邀请码明文的哈希（用于测试和外部对比）。"""
    return _hash_code(code)


def _role_to_enum(role: str) -> UserRole:
    """把字符串 role 映射为 UserRole 枚举。"""
    if role == INVITE_ROLE_USER:
        return UserRole.user
    if role == INVITE_ROLE_SITE_ADMIN:
        return UserRole.site_admin
    if role == INVITE_ROLE_TREE_HOLE_ADMIN:
        return UserRole.tree_hole_admin
    raise ValueError("非法的邀请码 role")


def _role_label(role_value: str) -> str:
    """role 字符串 → 中文标签。"""
    if role_value == INVITE_ROLE_USER:
        return "普通用户"
    if role_value == INVITE_ROLE_SITE_ADMIN:
        return "站点管理员"
    return "树洞管理员"


def _validate_invite_request(
    created_by: int,
    bound_student_no: str,
    role: str,
    ttl_hours: int,
) -> tuple[str, UserRole]:
    allowed_roles = {
        INVITE_ROLE_USER,
        INVITE_ROLE_SITE_ADMIN,
        INVITE_ROLE_TREE_HOLE_ADMIN,
    }
    if role not in allowed_roles:
        raise ValueError("非法的邀请码 role")
    if not isinstance(created_by, int) or created_by <= 0:
        raise ValueError("created_by 必须是已登录的管理员 user_id")
    if not isinstance(ttl_hours, int) or ttl_hours <= 0 or ttl_hours > 24 * 30:
        raise ValueError("ttl_hours 取值范围 1-720 小时")

    student_no = str(bound_student_no or "").strip()
    if not is_valid_student_no(student_no):
        raise ValueError("bound_student_no 不在允许注册范围内")
    if role == INVITE_ROLE_USER and (
        _is_admin_student_no(student_no)
        or _is_tree_hole_admin_student_no(student_no)
    ):
        raise ValueError("普通用户邀请码只能绑定 25100001-25100080")
    if role == INVITE_ROLE_SITE_ADMIN and not _is_admin_student_no(student_no):
        raise ValueError(
            "bound_student_no 不在站点管理员学号段（25100081-25100085）内"
        )
    if (
        role == INVITE_ROLE_TREE_HOLE_ADMIN
        and not _is_tree_hole_admin_student_no(student_no)
    ):
        raise ValueError(
            "bound_student_no 不在树洞管理员学号段（25100086-25100090）内"
        )
    return student_no, _role_to_enum(role)


# =====================================================
# 公开接口（兼容旧 database.py 签名）
# =====================================================

def create_admin_invite_code(
    created_by: int,
    bound_student_no: str,
    role: str,
    ttl_hours: int = INVITE_CODE_DEFAULT_TTL_HOURS,
) -> str:
    """生成一个新邀请码并写库，返回明文 code 字符串。

    调用方必须先确认 ``created_by`` 是 site_admin。本函数只做写入、不校验权限，
    避免在 admin blueprint / 测试场景里耦合 session 状态。

    ``bound_student_no`` 是必填参数，指定该邀请码绑定到哪个学号。注册时
    仅该学号可使用此邀请码。同时校验 ``bound_student_no`` 与 ``role`` 匹配：
    - site_admin → 25100081-25100085
    - tree_hole_admin → 25100086-25100090

    安全设计：仅向 ``code_hash`` 列写入 SHA-256 哈希，明文只在本次返回。
    """
    bound_student_no, role_enum = _validate_invite_request(
        created_by, bound_student_no, role, ttl_hours
    )

    expires_at = datetime.utcnow() + timedelta(hours=ttl_hours)

    # 极小概率 token 撞库时重试 3 次；超过就抛错让上层重试整次请求
    for _ in range(3):
        code = secrets.token_urlsafe(INVITE_CODE_BYTES)
        code_hash = _hash_code(code)
        invite = InviteCode(
            code_hash=code_hash,
            bound_student_no=bound_student_no,
            role=role_enum,
            created_by=created_by,
            expires_at=expires_at,
        )
        db.session.add(invite)
        try:
            db.session.commit()
        except IntegrityError:
            # code_hash 唯一索引冲突，重试
            db.session.rollback()
            continue
        return code
    raise RuntimeError("生成邀请码连续撞库，请重试")


def create_invite_codes_batch(
    entries: list[dict],
    created_by: int,
    ttl_hours: int = INVITE_CODE_DEFAULT_TTL_HOURS,
) -> list[dict]:
    """Validate all entries, then create all codes in one transaction."""
    if not isinstance(entries, list) or not entries:
        raise ValueError("邀请列表不能为空")

    validated: list[tuple[str, str, UserRole]] = []
    seen_students: set[str] = set()
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"第 {index} 项必须是对象")
        role = str(entry.get("role", INVITE_ROLE_USER)).strip()
        student_no, role_enum = _validate_invite_request(
            created_by,
            entry.get("student_no", ""),
            role,
            ttl_hours,
        )
        if student_no in seen_students:
            raise ValueError(f"学号 {student_no} 在导入文件中重复")
        seen_students.add(student_no)
        validated.append((student_no, role, role_enum))

    expires_at = datetime.utcnow() + timedelta(hours=ttl_hours)
    results: list[dict] = []
    generated_hashes: set[str] = set()
    try:
        for student_no, role, role_enum in validated:
            for _ in range(3):
                code = secrets.token_urlsafe(INVITE_CODE_BYTES)
                code_hash = _hash_code(code)
                if code_hash in generated_hashes:
                    continue
                existing = db.session.execute(
                    select(InviteCode.id).where(InviteCode.code_hash == code_hash)
                ).scalar_one_or_none()
                if existing is not None:
                    continue
                generated_hashes.add(code_hash)
                db.session.add(InviteCode(
                    code_hash=code_hash,
                    bound_student_no=student_no,
                    role=role_enum,
                    created_by=created_by,
                    expires_at=expires_at,
                ))
                results.append({
                    "student_no": student_no,
                    "role": role,
                    "code": code,
                    "expires_at": expires_at,
                })
                break
            else:
                raise RuntimeError("生成邀请码连续撞库，请重试")
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return results


def consume_admin_invite_code(
    code: str,
    expected_role: str,
) -> tuple[bool, str]:
    """原子消费邀请码（仅标记 ``used_at``，不写 ``used_by``）。

    成功返回 ``(True, "")``，失败返回 ``(False, 错误原因)``。错误原因是面向
    用户的中文提示，注册路由可直接 flash。

    设计说明：注册流程需要先消费、后建用户（否则学号段会先拿到 admin 身份
    再被发现没码可用）。因此本函数只把 ``used_at`` 标记为 now（"已用"判据）；
    用户创建成功后再由 :func:`_patch_invite_code_user` 回填 ``used_by``。

    旧代码按明文 code 查询，新模型按 ``code_hash`` 查询，因此先对传入 code
    计算 SHA-256 再查。
    """
    code = (code or "").strip()
    if not code:
        return False, "请填写邀请码"
    if expected_role not in (INVITE_ROLE_SITE_ADMIN, INVITE_ROLE_TREE_HOLE_ADMIN):
        return False, "学号段不需要邀请码"

    code_hash = _hash_code(code)
    invite = db.session.execute(
        select(InviteCode).where(InviteCode.code_hash == code_hash)
    ).scalar_one_or_none()

    if invite is None:
        return False, "邀请码不存在"
    if invite.used_at is not None:
        return False, "该邀请码已被使用"
    if invite.is_expired:
        return False, "该邀请码已过期，请向管理员索取新邀请码"

    invite_role = invite.role.value if hasattr(invite.role, "value") else str(invite.role)
    if invite_role != expected_role:
        wanted_label = (
            "站点管理员"
            if expected_role == INVITE_ROLE_SITE_ADMIN
            else "树洞管理员"
        )
        return False, f"该邀请码不适用于此学号段（仅{wanted_label}可用）"

    # 原子标记已用：用 used_at IS NULL 防止两个注册请求同时抢同一个码
    result = db.session.execute(
        db.update(InviteCode)
        .where(InviteCode.id == invite.id, InviteCode.used_at.is_(None))
        .values(used_at=datetime.utcnow())
    )
    db.session.commit()
    if result.rowcount == 0:
        return False, "该邀请码已被使用"

    return True, ""


def _patch_invite_code_user(code: str, user_id: int) -> None:
    """注册成功后把邀请码的 ``used_by`` 补成新用户 id。

    与 :func:`consume_admin_invite_code` 配对调用。仅当 ``used_by`` 还是
    NULL 且 ``used_at`` 已标记时才回填，避免在异常分支里重复覆盖。
    """
    code = (code or "").strip()
    if not code or not user_id:
        return

    code_hash = _hash_code(code)
    db.session.execute(
        db.update(InviteCode)
        .where(
            InviteCode.code_hash == code_hash,
            InviteCode.used_by.is_(None),
            InviteCode.used_at.is_not(None),
        )
        .values(used_by=user_id)
    )
    db.session.commit()


def list_invite_codes(limit: int = 20) -> list[dict]:
    """列出最近 N 个邀请码，供 admin 面板渲染。

    每行带创建者昵称、使用者昵称、状态：``unused`` / ``used`` / ``expired``。

    注意：新模型只存 ``code_hash``（不存明文），因此返回的 ``code`` 字段
    取 ``code_hash`` 以兼容旧模板对 ``code`` 字段的引用；同时提供
    ``code_hash`` 字段。
    """
    stmt = (
        select(InviteCode)
        .options(
            joinedload(InviteCode.creator),
            joinedload(InviteCode.used_by_user),
        )
        .order_by(InviteCode.created_at.desc(), InviteCode.id.desc())
        .limit(int(limit))
    )
    invites = db.session.execute(stmt).scalars().all()

    result: list[dict] = []
    for inv in invites:
        role_value = inv.role.value if hasattr(inv.role, "value") else str(inv.role)

        # 状态：used > expired > unused
        if inv.used_at is not None:
            status = "used"
        elif inv.is_expired:
            status = "expired"
        else:
            status = "unused"

        result.append({
            # 兼容旧模板字段名（明文不再可还原，用 code_hash 充当展示标识）
            "code": inv.code_hash,
            "code_hash": inv.code_hash,
            "role": role_value,
            "role_label": _role_label(role_value),
            "bound_student_no": inv.bound_student_no,
            "created_at": inv.created_at,
            "expires_at": inv.expires_at,
            "used_at": inv.used_at,
            "used_by": inv.used_by,
            "created_by_name": inv.creator.nickname if inv.creator is not None else "",
            "used_by_name": inv.used_by_user.nickname if inv.used_by_user is not None else "",
            "status": status,
        })
    return result
