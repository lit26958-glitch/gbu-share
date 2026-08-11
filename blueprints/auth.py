"""auth blueprint: 登录 / 注册 / 退出。

路由：
- GET/POST /login    -> auth.login
- GET/POST /register -> auth.register
- POST     /logout   -> auth.logout

依赖：
- app_utils.auth_helpers._safe_next_target （防开放重定向）
- app_utils.avatars.get_user_avatar_path  （登录后写入 session.avatar）
- app_utils.time_text.row_to_dict
- database as db （用户读写）
"""

from flask import Blueprint, flash, redirect, render_template, request, session, url_for

import database as db

from app_utils.auth_helpers import _safe_next_target
from app_utils.avatars import get_user_avatar_path
from app_utils.time_text import row_to_dict

from campusshare.extensions import limiter


bp = Blueprint("auth", __name__)


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("50 per 10 minutes", methods=["POST"])
def login():
    """登录页面。"""

    # GET 或 POST 都从 query string 读 next（表单里也会用 hidden input 透传）
    raw_next = request.values.get("next", "")
    safe_next = _safe_next_target(raw_next)

    if request.method == "GET":
        return render_template("login.html", next_target=safe_next or "")

    student_no = request.form.get("student_no", "").strip()
    password = request.form.get("password", "").strip()

    if not student_no or not password:
        flash("请填写学号和密码")
        return render_template("login.html", next_target=safe_next or "")

    user = db.check_user_password(student_no, password)

    if user is None:
        flash("学号或密码错误")
        return render_template("login.html", next_target=safe_next or "")

    user = row_to_dict(user)

    session["user_id"] = user["id"]
    session["nickname"] = user["username"]
    session["student_no"] = user["student_no"]
    session["avatar"] = get_user_avatar_path(user["id"])

    # 首页端点名最终是 "core.index"，迁移到 core 后会改；
    # 当前阶段 page_index 还在 app.py 注册。
    return redirect(safe_next or url_for("core.index"))


@bp.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def register():
    """注册页面。"""

    if request.method == "GET":
        return render_template("register.html")

    student_no = request.form.get("student_no", "").strip()
    nickname = request.form.get("nickname", "").strip()
    password = request.form.get("password", "").strip()
    invite_code = request.form.get("invite_code", "").strip()

    if not student_no or not nickname or not password:
        flash("请完整填写所有字段")
        return render_template("register.html")

    if len(password) < 6:
        flash("密码至少需要 6 位")
        return render_template("register.html")

    if not db.is_valid_student_no(student_no):
        flash("学号不在可注册范围内（25100001 ~ 25100090）")
        return render_template("register.html")

    if db.is_student_no_registered(student_no):
        flash("该学号已被注册")
        return render_template("register.html")

    # 原子注册：邀请码消费 + 建用户 + 建档案 + 回填 used_by 在同一事务中完成。
    # 首个站点管理员只能通过 CLI ``flask create-admin`` 创建，注册页面不再
    # 提供 bootstrap 例外。
    try:
        user_id = db.register_user(
            student_no=student_no,
            nickname=nickname,
            password=password,
            invite_code=invite_code,
        )
    except ValueError as error:
        flash(str(error))
        return render_template("register.html")

    user = row_to_dict(db.get_user_by_id(user_id))

    session["user_id"] = user["id"]
    session["nickname"] = user["username"]
    session["student_no"] = user["student_no"]
    session["avatar"] = get_user_avatar_path(user_id)

    return redirect(url_for("core.index"))


@bp.route("/logout", methods=["POST"])
def logout():
    """退出登录。"""

    session.clear()
    return redirect(url_for("core.index"))
