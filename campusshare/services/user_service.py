"""用户服务。

覆盖原 ``database.py`` 中的用户相关函数：
- 用户 CRUD（注册、查询、密码校验）
- 角色管理（admin / tree_hole_admin 判断、角色切换）
- 系统虚拟账号（树洞君、AI 机器人小浪）
- 学号段位映射

使用 SQLAlchemy ORM 操作 ``users`` 表，返回 dict 以兼容旧调用链。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from typing import Optional

from flask import current_app, has_app_context
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

try:
    from werkzeug.security import (
        check_password_hash as _werkzeug_check_password_hash,
        generate_password_hash as _werkzeug_generate_password_hash,
    )
except ModuleNotFoundError:
    _werkzeug_check_password_hash = None
    _werkzeug_generate_password_hash = None

from campusshare.extensions import db
from campusshare.models.users import User, UserRole, UserStatus
from campusshare.models.user_profile import UserProfile
from campusshare.services import model_to_dict


# =====================================================
# 常量（与旧 database.py 保持一致）
# =====================================================

STUDENT_NO_MIN = 25100001
STUDENT_NO_MAX = 25100090
ADMIN_STUDENT_NOS = {str(no) for no in range(25100081, 25100086)}
TREE_HOLE_ADMIN_STUDENT_NOS = {str(no) for no in range(25100086, 25100091)}

ROLE_USER = "user"
ROLE_ADMIN = "admin"
ROLE_TREE_HOLE_ADMIN = "tree_hole_admin"

INVITE_ROLE_SITE_ADMIN = "site_admin"
INVITE_ROLE_TREE_HOLE_ADMIN = "tree_hole_admin"
INVITE_ROLE_USER = "user"

# 邀请码生成参数（与旧 database.py 保持一致）
INVITE_CODE_DEFAULT_TTL_HOURS = 24
INVITE_CODE_BYTES = 12

TREE_HOLE_SYSTEM_STUDENT_NO = "25100099"
TREE_HOLE_SYSTEM_USERNAME = "🌳 树洞君"

BOT_SYSTEM_STUDENT_NO = "25100098"
BOT_SYSTEM_USERNAME = "小浪"

DEFAULT_SIGNATURE = "这个人很懒，还没有写签名。"
DEFAULT_AVATAR = "avatars/default.png"
DEFAULT_POST_TAG = "校园生活"


# =====================================================
# 密码哈希（兼容旧 database.py 实现）
# =====================================================

def generate_password_hash(password: str) -> str:
    """生成密码哈希；Werkzeug 不可用时使用标准库 PBKDF2 作为兜底。"""
    if _werkzeug_generate_password_hash is not None:
        return _werkzeug_generate_password_hash(password)

    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 260000,
    ).hex()
    return f"pbkdf2_sha256${salt}${digest}"


def check_password_hash(password_hash: str, password: str) -> bool:
    """校验密码；兼容 Werkzeug 哈希和本项目 PBKDF2 兜底哈希。"""
    if str(password_hash).startswith("pbkdf2_sha256$"):
        try:
            _algorithm, salt, expected = str(password_hash).split("$", 2)
        except ValueError:
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), 260000,
        ).hex()
        return hmac.compare_digest(expected, digest)

    if _werkzeug_check_password_hash is not None:
        return _werkzeug_check_password_hash(password_hash, password)

    return False


# =====================================================
# 学号校验 & 段位映射
# =====================================================

def is_valid_student_no(student_no: str) -> bool:
    """学号是否在允许注册的范围内。"""
    if not isinstance(student_no, str):
        return False
    if not student_no.isdigit() or len(student_no) != 8:
        return False
    value = int(student_no)
    return STUDENT_NO_MIN <= value <= STUDENT_NO_MAX


def _is_admin_student_no(student_no: str) -> bool:
    return str(student_no) in ADMIN_STUDENT_NOS


def _is_tree_hole_admin_student_no(student_no: str) -> bool:
    return str(student_no) in TREE_HOLE_ADMIN_STUDENT_NOS


def _role_for_student_no(student_no: str) -> Optional[str]:
    """根据学号段返回邀请码 role；普通段或非法学号返回 None。"""
    student_no = str(student_no or "").strip()
    if student_no in ADMIN_STUDENT_NOS:
        return INVITE_ROLE_SITE_ADMIN
    if student_no in TREE_HOLE_ADMIN_STUDENT_NOS:
        return INVITE_ROLE_TREE_HOLE_ADMIN
    return None


def _registration_mode() -> str:
    """Return the configured registration policy, failing closed on typos."""
    mode = (
        current_app.config.get("REGISTRATION_MODE", "open")
        if has_app_context()
        else "open"
    )
    mode = str(mode or "").strip().lower()
    if mode not in {"open", "invite_only"}:
        raise RuntimeError(
            "REGISTRATION_MODE must be 'open' or 'invite_only'"
        )
    return mode


# =====================================================
# 用户查询
# =====================================================

def _user_dict(user: Optional[User]) -> Optional[dict]:
    """将 User 模型转为 dict，附带旧字段别名以兼容 blueprints。

    别名映射：
    - ``nickname`` → ``username``（旧 blueprints 使用 ``user["username"]``）
    - ``role`` (Enum) → ``role`` (str)
    - ``status`` (Enum) → ``status`` (str)
    - 额外添加 ``is_admin`` (bool) 兼容旧代码
    """
    if user is None:
        return None

    d = model_to_dict(user)
    # 别名：旧 blueprints 用 username
    d["username"] = user.nickname
    # 兼容旧 is_admin 字段
    d["is_admin"] = user.role == UserRole.site_admin
    return d


def get_user_by_student_no(student_no: str) -> Optional[dict]:
    """按学号查询用户。"""
    user = db.session.execute(
        select(User).where(User.student_no == student_no)
    ).scalar_one_or_none()
    return _user_dict(user)


def get_user_by_id(user_id: int) -> Optional[dict]:
    """按 ID 查询用户。"""
    user = db.session.get(User, user_id)
    return _user_dict(user)


def is_student_no_registered(student_no: str) -> bool:
    """学号是否已注册。"""
    return get_user_by_student_no(student_no) is not None


def get_user_id_by_username(username: str) -> Optional[int]:
    """按昵称大小写不敏感匹配返回 user_id；找不到返回 None。"""
    name = (username or "").strip()
    if not name:
        return None
    user = db.session.execute(
        select(User).where(User.nickname_key == name.casefold())
    ).scalar_one_or_none()
    return user.id if user else None


# =====================================================
# 用户创建 & 密码校验
# =====================================================

def create_user(
    student_no: str,
    username: str,
    password: str,
    avatar: str = DEFAULT_AVATAR,
) -> int:
    """注册用户；返回新用户 ID。

    管理员段位学号自动授予 site_admin 角色。
    """
    student_no = student_no.strip()
    username = username.strip()

    if not is_valid_student_no(student_no):
        raise ValueError("学号不在允许注册范围内")
    if not username:
        raise ValueError("昵称不能为空")
    if not password:
        raise ValueError("密码不能为空")

    password_hash = generate_password_hash(password)

    # 根据学号段确定角色
    if _is_admin_student_no(student_no):
        role = UserRole.site_admin
    elif _is_tree_hole_admin_student_no(student_no):
        role = UserRole.tree_hole_admin
    else:
        role = UserRole.user

    user = User(
        student_no=student_no,
        nickname=username,
        nickname_key=username.casefold(),
        password_hash=password_hash,
        avatar=avatar,
        role=role,
    )
    db.session.add(user)
    try:
        db.session.flush()
        # 用户与档案必须在同一事务内创建，避免留下没有档案的半成品用户。
        profile = UserProfile(user_id=user.id, signature=DEFAULT_SIGNATURE)
        db.session.add(profile)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise ValueError("该学号或昵称已经注册")

    return user.id


def register_user(
    student_no: str,
    nickname: str,
    password: str,
    invite_code: Optional[str] = None,
) -> int:
    """原子注册用户；返回新用户 ID。

    管理员段位学号（81-85 / 86-90）必须提供匹配的邀请码；普通段位不需要
    邀请码。整个流程在单个事务中完成：消费邀请码 + 建用户 + 建档案 +
    回填 used_by，任何步骤失败都会回滚全部操作。

    邀请码消费使用条件 UPDATE（WHERE used_at IS NULL）保证原子性：
    两个并发请求同时抢同一个码时，只有一个 UPDATE 的 rowcount=1。

    失败时抛出 :class:`ValueError`，错误消息为面向用户的中文提示。
    """
    student_no = (student_no or "").strip()
    nickname = (nickname or "").strip()
    invite_code = (invite_code or "").strip()

    # ---- 基础校验 ----
    if not student_no:
        raise ValueError("学号不能为空")
    if not nickname:
        raise ValueError("昵称不能为空")
    if not password:
        raise ValueError("密码不能为空")
    if not is_valid_student_no(student_no):
        raise ValueError("学号不在允许注册范围内（25100001 ~ 25100090）")

    required_role = _role_for_student_no(student_no)
    if required_role is None and _registration_mode() == "invite_only":
        required_role = INVITE_ROLE_USER
    needs_invite = required_role is not None

    if needs_invite and not invite_code:
        raise ValueError("该学号段需要邀请码才能注册")

    if not needs_invite and invite_code:
        # 普通段不需要邀请码；忽略传入的码，不报错
        invite_code = ""

    # 学号是否已注册
    existing = db.session.execute(
        select(User).where(User.student_no == student_no)
    ).scalar_one_or_none()
    if existing is not None:
        raise ValueError("该学号已经注册")

    # 昵称唯一性校验（casefold 后比较）
    existing_nick = db.session.execute(
        select(User).where(User.nickname_key == nickname.casefold())
    ).scalar_one_or_none()
    if existing_nick is not None:
        raise ValueError("该昵称已被使用")

    # ---- 邀请码校验 + 原子消费（在事务内）----
    invite_id: Optional[int] = None
    if needs_invite:
        from campusshare.services.invite_service import _hash_code
        from campusshare.models.invite import InviteCode

        code_hash = _hash_code(invite_code)
        invite = db.session.execute(
            select(InviteCode).where(InviteCode.code_hash == code_hash)
        ).scalar_one_or_none()

        if invite is None:
            raise ValueError("邀请码不存在")
        if invite.used_at is not None:
            raise ValueError("该邀请码已被使用")
        if invite.is_expired:
            raise ValueError("该邀请码已过期，请向管理员索取新邀请码")

        invite_role = invite.role.value if hasattr(invite.role, "value") else str(invite.role)
        if invite_role != required_role:
            wanted_labels = {
                INVITE_ROLE_USER: "普通用户",
                INVITE_ROLE_SITE_ADMIN: "站点管理员",
                INVITE_ROLE_TREE_HOLE_ADMIN: "树洞管理员",
            }
            wanted_label = wanted_labels[required_role]
            raise ValueError(f"该邀请码不适用于此学号段（仅{wanted_label}可用）")

        # 校验 bound_student_no：邀请码绑定的学号必须与注册学号一致
        if invite.bound_student_no != student_no:
            raise ValueError("该邀请码不适用于当前学号")

        # 原子消费：条件 UPDATE 防止并发抢码
        result = db.session.execute(
            db.update(InviteCode)
            .where(InviteCode.id == invite.id, InviteCode.used_at.is_(None))
            .values(used_at=datetime.utcnow())
        )
        if result.rowcount == 0:
            db.session.rollback()
            raise ValueError("该邀请码已被使用")

        invite_id = invite.id

    # ---- 创建用户 + 档案 ----
    password_hash = generate_password_hash(password)

    if _is_admin_student_no(student_no):
        role = UserRole.site_admin
    elif _is_tree_hole_admin_student_no(student_no):
        role = UserRole.tree_hole_admin
    else:
        role = UserRole.user

    user = User(
        student_no=student_no,
        nickname=nickname,
        nickname_key=nickname.casefold(),
        password_hash=password_hash,
        avatar=DEFAULT_AVATAR,
        role=role,
    )
    db.session.add(user)

    try:
        db.session.flush()  # 获取 user.id，不提交
    except IntegrityError:
        db.session.rollback()
        raise ValueError("该学号或昵称已被使用")

    # 创建用户档案
    profile = UserProfile(user_id=user.id, signature=DEFAULT_SIGNATURE)
    db.session.add(profile)

    # 回填邀请码 used_by
    if invite_id is not None:
        db.session.execute(
            db.update(InviteCode)
            .where(InviteCode.id == invite_id)
            .values(used_by=user.id)
        )

    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise ValueError("该学号或昵称已被使用")

    return user.id


def check_user_password(student_no: str, password: str) -> Optional[dict]:
    """校验密码；成功返回用户 dict，失败返回 None。"""
    user = db.session.execute(
        select(User).where(User.student_no == student_no)
    ).scalar_one_or_none()

    if user is None:
        return None

    if not check_password_hash(user.password_hash, password):
        return None

    return _user_dict(user)


# =====================================================
# 角色判断
# =====================================================

def is_admin(user_id: Optional[int]) -> bool:
    """是否为站点管理员。"""
    if not user_id:
        return False
    user = db.session.get(User, user_id)
    return bool(user and user.role == UserRole.site_admin)


def is_tree_hole_admin(user_id: Optional[int]) -> bool:
    """是否为树洞管理员。"""
    if not user_id:
        return False
    user = db.session.get(User, user_id)
    return bool(user and user.role == UserRole.tree_hole_admin)


def get_user_role(user_id: int) -> Optional[str]:
    """返回用户角色字符串。"""
    user = db.session.get(User, user_id)
    if user is None:
        return None
    # 兼容旧代码：site_admin 返回 "admin"
    if user.role == UserRole.site_admin:
        return ROLE_ADMIN
    return user.role.value


def set_user_role(user_id: int, role: str) -> bool:
    """设置用户角色（不允许绕过固定管理员学号规则）。

    兼容旧接口：``role`` 参数接受 "user" / "admin"。
    """
    role_map = {
        ROLE_USER: UserRole.user,
        ROLE_ADMIN: UserRole.site_admin,
        "site_admin": UserRole.site_admin,
        "tree_hole_admin": UserRole.tree_hole_admin,
    }
    new_role = role_map.get(role)
    if new_role is None:
        raise ValueError("Role must be user or admin")

    user = db.session.get(User, user_id)
    if user is None:
        return False

    # 管理员段位学号不允许降级
    if _is_admin_student_no(user.student_no) and new_role != UserRole.site_admin:
        raise ValueError("固定管理员学号不允许修改角色")

    user.role = new_role
    db.session.commit()
    return True


def has_any_site_admin() -> bool:
    """判断库里是否已存在任何站点管理员账号。"""
    user = db.session.execute(
        select(User).where(User.role == UserRole.site_admin).limit(1)
    ).scalar_one_or_none()
    return user is not None


# =====================================================
# 系统虚拟账号
# =====================================================

def is_system_tree_hole_user(user_id: Optional[int]) -> bool:
    """判断 user_id 是否为虚拟「树洞君」账号。"""
    if not user_id:
        return False
    user = db.session.get(User, user_id)
    return bool(user and user.student_no == TREE_HOLE_SYSTEM_STUDENT_NO)


def get_or_create_tree_hole_system_user() -> int:
    """确保「树洞君」虚拟用户存在，返回其 user_id。"""
    user = db.session.execute(
        select(User).where(User.student_no == TREE_HOLE_SYSTEM_STUDENT_NO)
    ).scalar_one_or_none()
    if user is not None:
        return user.id

    sentinel_hash = "!disabled:tree_hole_system!"
    user = User(
        student_no=TREE_HOLE_SYSTEM_STUDENT_NO,
        nickname=TREE_HOLE_SYSTEM_USERNAME,
        nickname_key=TREE_HOLE_SYSTEM_USERNAME.casefold(),
        password_hash=sentinel_hash,
        avatar=DEFAULT_AVATAR,
        role=UserRole.user,
    )
    db.session.add(user)
    db.session.commit()
    return user.id


def is_bot_user(user_id: Optional[int]) -> bool:
    """判断 user_id 是否为 AI 机器人「小浪」。"""
    if not user_id:
        return False
    user = db.session.get(User, user_id)
    return bool(user and user.student_no == BOT_SYSTEM_STUDENT_NO)


def get_or_create_bot_user() -> int:
    """确保「小浪」AI 机器人账号存在，返回其 user_id。"""
    user = db.session.execute(
        select(User).where(User.student_no == BOT_SYSTEM_STUDENT_NO)
    ).scalar_one_or_none()
    if user is not None:
        return user.id

    sentinel_hash = "!disabled:bot_xiaolang!"
    user = User(
        student_no=BOT_SYSTEM_STUDENT_NO,
        nickname=BOT_SYSTEM_USERNAME,
        nickname_key=BOT_SYSTEM_USERNAME.casefold(),
        password_hash=sentinel_hash,
        avatar=DEFAULT_AVATAR,
        role=UserRole.user,
    )
    db.session.add(user)
    db.session.commit()

    # 创建用户档案
    profile = UserProfile(
        user_id=user.id,
        signature="AI 机器人。评论里 @ 我可以问我问题，我会基于本帖上下文回答。",
    )
    db.session.add(profile)
    db.session.commit()
    return user.id


# =====================================================
# 管理员辅助
# =====================================================

def get_admin_user_ids() -> list[int]:
    """返回所有站点管理员 user_id。"""
    rows = db.session.execute(
        select(User.id).where(User.role == UserRole.site_admin)
    ).scalars().all()
    return list(rows)


def get_tree_hole_admin_user_ids() -> list[int]:
    """返回所有树洞管理员 user_id。"""
    rows = db.session.execute(
        select(User.id).where(User.role == UserRole.tree_hole_admin)
    ).scalars().all()
    return list(rows)


def list_admin_invite_codes(limit: int = 20) -> list[dict]:
    """列出邀请码（委托到 invite_service，此处保留签名兼容）。"""
    from campusshare.services.invite_service import list_invite_codes
    return list_invite_codes(limit=limit)


# =====================================================
# 用户封禁 / 解封
# =====================================================

def ban_user(
    user_id: int,
    admin_id: int,
    reason: str = "",
) -> bool:
    """封禁用户（委托到 moderation_service）。

    被封禁用户不能登录、不能发帖/评论/点赞/举报。
    不允许封禁管理员或系统虚拟账号。
    """
    from campusshare.services.moderation_service import ban_user as _ban
    return _ban(user_id, admin_id, reason)


def unban_user(user_id: int, admin_id: int) -> bool:
    """解封用户（委托到 moderation_service）。"""
    from campusshare.services.moderation_service import unban_user as _unban
    return _unban(user_id, admin_id)


def is_user_banned(user_id: Optional[int]) -> bool:
    """检查用户是否被封禁。"""
    from campusshare.services.moderation_service import is_user_banned as _check
    return _check(user_id)


# =====================================================
# 用户资料更新
# =====================================================

def update_signature(user_id: int, signature: str) -> None:
    """更新用户签名（存储在 user_profiles 表）。"""
    signature = (signature or "").strip() or DEFAULT_SIGNATURE

    profile = db.session.get(UserProfile, user_id)
    if profile is None:
        profile = UserProfile(user_id=user_id, signature=signature)
        db.session.add(profile)
    else:
        profile.signature = signature
    db.session.commit()


def get_signature(user_id: int) -> str:
    """获取用户个性签名；不存在返回空字符串。"""
    profile = db.session.get(UserProfile, user_id)
    if profile is None:
        return ""
    return profile.signature or ""


def update_user_media(user_id: int, avatar: Optional[str] = None,
                      background_image: Optional[str] = None) -> None:
    """更新用户头像和背景图（存储在 users 表）。"""
    updates = {}
    # 注意：`db.update(...).values(**updates)` 要求 key 是字符串，
    # 直接放 User.avatar 这类列对象会在 ** 展开时抛
    # TypeError: keywords must be strings，因此取列的 .key（列名）。
    if avatar is not None:
        updates[User.avatar.key] = avatar
    if background_image is not None:
        updates[User.background_image.key] = background_image
    if not updates:
        return

    db.session.execute(
        db.update(User)
        .where(User.id == user_id)
        .values(**updates)
    )
    db.session.commit()
