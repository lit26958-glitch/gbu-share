"""
集成测试：模拟用户/管理员之间的关键互动。

策略：
- 在 import app 之前，把 database.DATABASE_PATH 切到临时文件，
  这样 safe_init_database() 会在临时数据库里建表，
  真实的 campus_notes.db 完全不会被改动。
- 通过 Flask 提供的 test_client 模拟浏览器；
  每个用户用独立的 client（独立 session/cookie）。
- 所有 POST 都要带 csrf_token。

运行：
    python tests/test_interactions.py
"""

from __future__ import annotations

import io
import os
import re
import sys
import tempfile
from contextlib import closing
from pathlib import Path

# Windows GBK 控制台无法打印 emoji；强制以 UTF-8 输出避免 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, io.UnsupportedOperation):
    pass

# ----------------------------------------------------------------------
# 1) 隔离环境：临时数据库 + 必备环境变量
# ----------------------------------------------------------------------

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

# Flask 在非 debug 模式启动会要求 SECRET_KEY；测试里给一个固定值。
os.environ["SECRET_KEY"] = "test-secret-key-only-for-pytest"
os.environ["DEBUG"] = "0"
os.environ["AI_ENABLED"] = "0"

# 临时数据库文件
_tmp_db_fd, _tmp_db_path = tempfile.mkstemp(prefix="campus_test_", suffix=".db")
os.close(_tmp_db_fd)
# 先删掉空文件，让 init_db_if_needed 走"不存在 → 建表"的分支
os.unlink(_tmp_db_path)

# 注入临时路径必须在 import app 之前
import database as db   # noqa: E402

db.DATABASE_PATH = Path(_tmp_db_path)

import app as app_module   # noqa: E402

app = app_module.app
app.config["TESTING"] = True


# ----------------------------------------------------------------------
# 2) 辅助函数
# ----------------------------------------------------------------------

PASSWORD = "Test@1234"

# 注意：app 里所有 POST 都被 protect_mutating_forms 钩子拦截，必须带 csrf_token
CSRF_RE = re.compile(rb'name="csrf_token"\s+value="([^"]+)"')


def get_csrf(client, url="/login"):
    """从指定页面里抓 csrf_token；该页面必须包含 csrf_field()。"""
    resp = client.get(url)
    assert resp.status_code == 200, f"GET {url} -> {resp.status_code}"
    m = CSRF_RE.search(resp.data)
    assert m, f"在 {url} 没找到 csrf_token"
    return m.group(1).decode()


def register(client, student_no, nickname=None):
    """注册并自动登录（注册接口不会自动 login，需要再调一次 login）。"""
    nickname = nickname or f"u{student_no[-3:]}"
    token = get_csrf(client, "/register")
    resp = client.post(
        "/register",
        data={
            "student_no": student_no,
            "nickname": nickname,
            "password": PASSWORD,
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert resp.status_code in (302, 200), f"register {student_no} -> {resp.status_code}"
    return nickname


def login(client, student_no):
    token = get_csrf(client, "/login")
    resp = client.post(
        "/login",
        data={
            "student_no": student_no,
            "password": PASSWORD,
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302, f"login {student_no} -> {resp.status_code} ({resp.data[:200]!r})"


def logout(client):
    token = get_csrf(client, "/")
    resp = client.post("/logout", data={"csrf_token": token}, follow_redirects=False)
    assert resp.status_code in (302, 200)


def post_form(client, url, data, *, ref="/", follow_redirects=False, expect_json=False):
    """带 csrf_token 提交表单。从 ref 页面抓 token。"""
    data = dict(data)
    data.setdefault("csrf_token", get_csrf(client, ref))
    headers = {"Accept": "application/json"} if expect_json else None
    return client.post(url, data=data, headers=headers, follow_redirects=follow_redirects)


def _register_with_invite(client, student_no, nickname, invite_code):
    """带邀请码的注册，不 assert 状态码，让调用方自己断言。"""
    token = get_csrf(client, "/register")
    return client.post(
        "/register",
        data={
            "student_no": student_no,
            "nickname": nickname,
            "password": PASSWORD,
            "invite_code": invite_code,
            "csrf_token": token,
        },
        follow_redirects=False,
    )


# ----------------------------------------------------------------------
# 3) 测试用例
# ----------------------------------------------------------------------

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


def step(name, fn):
    try:
        fn()
        PASSED.append(name)
        print(f"  ✅ {name}")
    except AssertionError as e:
        FAILED.append((name, str(e)))
        print(f"  ❌ {name}\n     {e}")
    except Exception as e:   # noqa: BLE001
        FAILED.append((name, f"{type(e).__name__}: {e}"))
        print(f"  ❌ {name}\n     {type(e).__name__}: {e}")


def make_client():
    return app.test_client()


# ---- 1. 注册 + 登录 + 退出 ----------------------------------------------

USER_A = "25100010"  # 普通用户 A
USER_B = "25100020"  # 普通用户 B
ADMIN1 = "25100081"  # 管理员 1
ADMIN2 = "25100082"  # 管理员 2


def test_register_login_logout():
    client = make_client()
    register(client, USER_A, "用户A")
    # 注册接口不会自动登入，登录确认
    login(client, USER_A)
    # 主页应能正常访问且能看到昵称
    resp = client.get("/")
    assert resp.status_code == 200
    assert "用户A".encode() in resp.data, "登录后首页应当显示昵称"
    # 退出
    logout(client)
    resp = client.get("/")
    assert "用户A".encode() not in resp.data, "退出后不应再显示昵称"


def test_register_others():
    # 普通段不需要邀请码
    register(make_client(), USER_B, "用户B")
    # ADMIN1 是 81-85 段第一个，吃 bootstrap 例外，免邀请码
    register(make_client(), ADMIN1, "管理员1")
    # ADMIN2 注册时 bootstrap 已失效，必须凭邀请码
    admin1_id = db.get_user_by_student_no(ADMIN1)["id"]
    code = db.create_admin_invite_code(admin1_id, db.INVITE_ROLE_SITE_ADMIN)
    client = make_client()
    resp = _register_with_invite(client, ADMIN2, "管理员2", invite_code=code)
    assert resp.status_code in (302, 303), \
        f"ADMIN2 凭邀请码注册应当重定向，实际 {resp.status_code}"


def test_admin_flag_only_for_admin_sno():
    assert db.is_admin(db.get_user_by_student_no(USER_A)["id"]) is False
    assert db.is_admin(db.get_user_by_student_no(USER_B)["id"]) is False
    assert db.is_admin(db.get_user_by_student_no(ADMIN1)["id"]) is True
    assert db.is_admin(db.get_user_by_student_no(ADMIN2)["id"]) is True


# ---- 1.5 邀请码注册 -----------------------------------------------------
# 注意：执行到这里时库里已有 ADMIN1 / ADMIN2，bootstrap 例外已失效。
# 后续测试默认 ADMIN3+ 段位（83/84/85 + 86-90）必须凭邀请码。

ADMIN3 = "25100083"  # 站点管理员 3：邀请码注册用
ADMIN4 = "25100084"  # 站点管理员 4：错配测试用
TH_ADMIN1 = "25100087"  # 树洞管理员：邀请码注册用
TH_ADMIN2 = "25100088"  # 第二名树洞管理员：并发审核测试用


def test_register_admin_without_invite_fails():
    """81-90 段不填邀请码注册失败。"""
    client = make_client()
    resp = _register_with_invite(client, ADMIN3, "管理员3", invite_code="")
    # 注册失败时 register() 重新渲染 register.html (200)，不会重定向
    assert resp.status_code == 200, f"应留在注册页，实际 {resp.status_code}"
    # 数据库里没有该用户
    assert db.get_user_by_student_no(ADMIN3) is None


def test_register_admin_with_wrong_invite_fails():
    """81-90 段填错邀请码注册失败。"""
    client = make_client()
    resp = _register_with_invite(client, ADMIN3, "管理员3", invite_code="not-a-real-code")
    assert resp.status_code == 200
    assert db.get_user_by_student_no(ADMIN3) is None


def test_register_admin_with_role_mismatched_invite_fails():
    """站点管理员邀请码不能用于树洞段（86-90），反之亦然。"""
    # 由 ADMIN1 生成一个 site_admin 邀请码
    admin1_user_id = db.get_user_by_student_no(ADMIN1)["id"]
    site_code = db.create_admin_invite_code(admin1_user_id, db.INVITE_ROLE_SITE_ADMIN)

    # 树洞段学号 87 用站点码注册 → 失败
    client = make_client()
    resp = _register_with_invite(client, TH_ADMIN1, "树洞君1", invite_code=site_code)
    assert resp.status_code == 200, "错配 role 应当留在注册页"
    assert db.get_user_by_student_no(TH_ADMIN1) is None, "错配 role 不应建用户"

    # 邀请码应当仍未被消费（因为 role 检查发生在 UPDATE 之前）
    refreshed = db.list_admin_invite_codes(limit=5)
    found = next((c for c in refreshed if c["code"] == site_code), None)
    assert found is not None and found["status"] == "unused", \
        f"错配 role 不应消费码，实际 {found and found['status']}"

    # 把这个 site_code 留给下一个测试消费
    globals()["_LEFTOVER_SITE_CODE"] = site_code


def test_register_admin_with_invite_succeeds_and_is_admin():
    """正确邀请码注册成功 + 注册后 is_admin = True。"""
    site_code = globals().get("_LEFTOVER_SITE_CODE")
    assert site_code, "上一个测试应留下一个未消费的 site_admin 码"

    client = make_client()
    resp = _register_with_invite(client, ADMIN3, "管理员3", invite_code=site_code)
    # 注册成功会 redirect 到首页
    assert resp.status_code in (302, 303), f"注册成功应当重定向，实际 {resp.status_code}"

    user = db.get_user_by_student_no(ADMIN3)
    assert user is not None, "用户应当被创建"
    assert db.is_admin(user["id"]) is True, "ADMIN3 注册后应当是站点管理员"

    # 邀请码应当被标记为已用
    refreshed = db.list_admin_invite_codes(limit=5)
    used = next((c for c in refreshed if c["code"] == site_code), None)
    assert used and used["status"] == "used", "邀请码应已标记为 used"
    assert used["used_by_name"] == "管理员3", \
        f"used_by 回填错误，期望 '管理员3'，实际 {used['used_by_name']!r}"


def test_used_invite_cannot_be_reused():
    """同一个邀请码不能用第二次。"""
    # ADMIN3 已经用掉一个 site_admin 码；再尝试用同一个码注册 ADMIN4
    used_code = globals().get("_LEFTOVER_SITE_CODE")
    assert used_code

    client = make_client()
    resp = _register_with_invite(client, ADMIN4, "管理员4", invite_code=used_code)
    assert resp.status_code == 200, "重复使用应失败"
    assert db.get_user_by_student_no(ADMIN4) is None


def test_register_tree_hole_admin_with_invite_succeeds():
    """树洞管理员凭正确邀请码注册后，能被角色查询准确识别。"""
    admin1_id = db.get_user_by_student_no(ADMIN1)["id"]
    code = db.create_admin_invite_code(admin1_id, db.INVITE_ROLE_TREE_HOLE_ADMIN)
    client = make_client()
    resp = _register_with_invite(client, TH_ADMIN1, "树洞管理员1", invite_code=code)
    assert resp.status_code in (302, 303), "树洞管理员注册应成功"
    tree_admin = db.get_user_by_student_no(TH_ADMIN1)
    assert tree_admin is not None and db.is_tree_hole_admin(tree_admin["id"]), \
        "注册后的账号应具有树洞管理员身份"

    code = db.create_admin_invite_code(admin1_id, db.INVITE_ROLE_TREE_HOLE_ADMIN)
    second_client = make_client()
    second = _register_with_invite(second_client, TH_ADMIN2, "树洞管理员2", invite_code=code)
    assert second.status_code in (302, 303), "第二名树洞管理员注册应成功"


# ---- 2. 发帖 / 评论 / 回复 / 通知 ----------------------------------------

POST_ID = None
COMMENT_ID = None
REPLY_ID = None


def test_create_post():
    global POST_ID
    client = make_client()
    login(client, USER_A)
    resp = post_form(
        client,
        "/new",
        {
            "title": "测试帖标题",
            "content": "测试帖正文",
            "tags": "校园生活",
        },
        ref="/new",
    )
    assert resp.status_code == 302, f"/new POST -> {resp.status_code}"
    # 取出最新帖子
    posts = db.get_all_posts()
    assert posts, "应该至少有 1 个帖子"
    POST_ID = posts[0]["id"]
    assert posts[0]["title"] == "测试帖标题"


def test_comment_by_other_user_notifies_author():
    global COMMENT_ID
    client = make_client()
    login(client, USER_B)
    resp = post_form(
        client,
        f"/comment/{POST_ID}",
        {"content": "好帖支持一下"},
        ref=f"/post/{POST_ID}",
    )
    assert resp.status_code == 302
    comments = db.get_comments_by_post(POST_ID)
    assert any(c["content"] == "好帖支持一下" for c in comments)
    COMMENT_ID = [c["id"] for c in comments if c["content"] == "好帖支持一下"][0]

    # A 应该收到一条"评论你的帖子"通知
    a_id = db.get_user_by_student_no(USER_A)["id"]
    notes = db.get_notifications_by_user(a_id)
    assert any(n["type"] == "comment_post" for n in notes), \
        f"作者没有收到 comment_post 通知: {[dict(n) for n in notes]}"


def test_reply_to_comment_notifies_comment_author():
    global REPLY_ID
    client = make_client()
    login(client, USER_A)
    resp = post_form(
        client,
        f"/comment/{POST_ID}",
        {"content": "感谢支持", "parent_id": str(COMMENT_ID)},
        ref=f"/post/{POST_ID}",
    )
    assert resp.status_code == 302
    comments = db.get_comments_by_post(POST_ID)
    replies = [c for c in comments if c["parent_id"] == COMMENT_ID]
    assert replies, "找不到回复"
    REPLY_ID = replies[0]["id"]

    b_id = db.get_user_by_student_no(USER_B)["id"]
    notes = db.get_notifications_by_user(b_id)
    assert any(n["type"] == "reply_comment" for n in notes), \
        f"被回复者没收到 reply_comment 通知: {[dict(n) for n in notes]}"


# ---- 3. 点赞 ------------------------------------------------------------

def test_like_post():
    client = make_client()
    login(client, USER_B)
    resp = post_form(
        client,
        f"/like/post/{POST_ID}",
        {},
        ref=f"/post/{POST_ID}",
        expect_json=True,
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] and data["is_liked"] and data["like_count"] >= 1

    # 作者 A 应该收到点赞通知
    a_id = db.get_user_by_student_no(USER_A)["id"]
    notes = db.get_notifications_by_user(a_id)
    assert any(n["type"] == "like_post" for n in notes), "作者没收到 like_post 通知"


def test_like_comment():
    client = make_client()
    login(client, USER_A)
    resp = post_form(
        client,
        f"/like/comment/{COMMENT_ID}/{POST_ID}",
        {},
        ref=f"/post/{POST_ID}",
        expect_json=True,
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] and data["is_liked"]

    b_id = db.get_user_by_student_no(USER_B)["id"]
    notes = db.get_notifications_by_user(b_id)
    assert any(n["type"] == "like_comment" for n in notes), "评论作者没收到 like_comment 通知"


def test_unlike_post_toggles():
    client = make_client()
    login(client, USER_B)
    resp = post_form(
        client, f"/like/post/{POST_ID}", {},
        ref=f"/post/{POST_ID}", expect_json=True,
    )
    data = resp.get_json()
    assert data["ok"] and not data["is_liked"], "再点一次应取消点赞"


# ---- 3.5 帖子编辑 -------------------------------------------------------
# 这些测试夹在点赞测试和举报测试之间，因为后面的 test_admin_resolve_delete
# 会把 POST_ID 删掉。

def test_edit_post_by_author_succeeds_and_marks_edited_at():
    """作者本人编辑成功 + edited_at 写入。"""
    client = make_client()
    login(client, USER_A)
    token = get_csrf(client, f"/post/{POST_ID}/edit")
    resp = client.post(
        f"/post/{POST_ID}/edit",
        data={
            "title": "（已编辑）测试帖子标题",
            "content": "（已编辑）测试帖子内容",
            "tags": ["校园生活"],
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303), f"编辑成功应当 302，实际 {resp.status_code}"

    post = db.row_to_dict(db.get_post_by_id(POST_ID)) \
        if hasattr(db, "row_to_dict") else dict(db.get_post_by_id(POST_ID))
    assert post["title"].startswith("（已编辑）"), f"标题没更新：{post['title']!r}"
    assert post["content"].startswith("（已编辑）"), f"内容没更新：{post['content']!r}"
    assert post["edited_at"], "edited_at 应被写入"


def test_edit_post_by_other_user_is_rejected():
    """非作者编辑 → 拒绝且帖子内容不变。"""
    client = make_client()
    login(client, USER_B)
    before = dict(db.get_post_by_id(POST_ID))
    token = get_csrf(client, "/")
    resp = client.post(
        f"/post/{POST_ID}/edit",
        data={
            "title": "B 试图篡改",
            "content": "B 试图篡改内容",
            "tags": ["校园生活"],
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    # 路由会 redirect 到 /post/<id>，不是 200
    assert resp.status_code in (302, 303), \
        f"非作者编辑应被拒重定向，实际 {resp.status_code}"
    after = dict(db.get_post_by_id(POST_ID))
    assert after["title"] == before["title"], "非作者不该改到标题"
    assert after["content"] == before["content"], "非作者不该改到内容"


def test_edit_post_by_admin_is_rejected():
    """管理员也不能编辑别人的帖子（设计：管理员只能删）。"""
    client = make_client()
    login(client, ADMIN1)
    before = dict(db.get_post_by_id(POST_ID))
    token = get_csrf(client, "/")
    resp = client.post(
        f"/post/{POST_ID}/edit",
        data={
            "title": "Admin 试图改",
            "content": "Admin 试图改",
            "tags": ["校园生活"],
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303), \
        f"管理员编辑别人的帖子应被拒，实际 {resp.status_code}"
    after = dict(db.get_post_by_id(POST_ID))
    assert after["title"] == before["title"], "管理员不该改到标题"


def test_edit_post_with_empty_title_keeps_original():
    """空标题/空内容 → 留在编辑页，原帖不变。"""
    client = make_client()
    login(client, USER_A)
    before = dict(db.get_post_by_id(POST_ID))
    token = get_csrf(client, f"/post/{POST_ID}/edit")
    resp = client.post(
        f"/post/{POST_ID}/edit",
        data={
            "title": "",
            "content": "新内容",
            "tags": ["校园生活"],
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    # 校验失败重新渲染 form (200)
    assert resp.status_code == 200, f"空标题应留在编辑页，实际 {resp.status_code}"
    after = dict(db.get_post_by_id(POST_ID))
    assert after["title"] == before["title"], "校验失败不该改原帖"


def test_edit_anonymous_post_is_rejected():
    """匿名树洞贴一律不能编辑（哪怕真实投稿人）。"""
    # 直接在数据库里造一个匿名树洞贴 + 投稿映射
    th_uid = db.get_or_create_tree_hole_system_user()
    real_submitter_id = db.get_user_by_student_no(USER_A)["id"]

    th_post_id = db.create_post(
        user_id=th_uid,
        title="（测试）匿名树洞帖",
        content="测试内容",
        tags=["匿名树洞"],
    )
    # 把投稿映射写进去，模拟真实投稿人
    with closing(db.get_db_connection()) as conn:
        conn.execute(
            """
            INSERT INTO tree_hole_submissions
                (submitter_id, content, is_anonymous, status, post_id, reviewed_at)
            VALUES (?, ?, 1, 'approved', ?, datetime('now', 'localtime'))
            """,
            (real_submitter_id, "测试内容", th_post_id),
        )
        conn.commit()

    # 真实投稿人尝试编辑 → 拒绝
    client = make_client()
    login(client, USER_A)
    before = dict(db.get_post_by_id(th_post_id))
    token = get_csrf(client, "/")
    resp = client.post(
        f"/post/{th_post_id}/edit",
        data={
            "title": "投稿人试图改",
            "content": "投稿人试图改",
            "tags": ["校园生活"],
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303), \
        f"匿名贴编辑应被拒，实际 {resp.status_code}"
    after = dict(db.get_post_by_id(th_post_id))
    assert after["title"] == before["title"], "匿名贴不该被编辑"

    # 清理
    db.delete_post(th_post_id)


# ---- 4. 举报 + 管理员处理 -----------------------------------------------

REPORT_ID = None


def test_user_report_post():
    global REPORT_ID
    client = make_client()
    login(client, USER_B)
    resp = post_form(
        client,
        f"/report/post/{POST_ID}",
        {"reason": "测试举报：广告嫌疑", "post_id": str(POST_ID)},
        ref=f"/post/{POST_ID}",
    )
    assert resp.status_code == 302
    reports = db.get_reports_for_admin()
    assert reports, "提交后应有举报记录"
    REPORT_ID = reports[0]["id"]
    assert reports[0]["status"] == "pending"

    # 所有管理员应都收到 admin_report_pending 通知
    for sno in (ADMIN1, ADMIN2):
        uid = db.get_user_by_student_no(sno)["id"]
        notes = db.get_notifications_by_user(uid)
        assert any(n["type"] == "admin_report_pending" for n in notes), \
            f"管理员 {sno} 没收到 admin_report_pending"


def test_report_pending_notification_opens_admin_center():
    """站点管理员点开举报待处理通知，必须进入举报处理中心。"""
    admin_id = db.get_user_by_student_no(ADMIN1)["id"]
    note = next(
        n for n in db.get_notifications_by_user(admin_id, limit=80)
        if n["type"] == "admin_report_pending"
    )
    client = make_client()
    login(client, ADMIN1)
    resp = client.get(f"/notifications/{note['id']}", follow_redirects=False)
    assert resp.status_code in (302, 303)
    assert resp.headers.get("Location", "").endswith("/admin/notifications"), \
        f"举报待处理通知应跳管理员中心，实际 {resp.headers.get('Location')!r}"


def test_admin_claim_report():
    client = make_client()
    login(client, ADMIN1)
    resp = post_form(
        client,
        f"/admin/report/{REPORT_ID}/claim",
        {},
        ref="/admin/notifications",
    )
    assert resp.status_code == 302
    report = db.get_report_by_id(REPORT_ID)
    assert report["status"] == "in_review", f"claim 后应为 in_review，实际 {report['status']}"
    admin1_id = db.get_user_by_student_no(ADMIN1)["id"]
    assert report["handler_admin_id"] == admin1_id


def test_other_admin_cannot_claim_report():
    """第二名管理员提交旧页面时，数据库只能保留最先认领者。"""
    client = make_client()
    login(client, ADMIN2)
    response = post_form(client, f"/admin/report/{REPORT_ID}/claim", {}, ref="/admin/notifications", follow_redirects=True)
    assert "此内容已在审核中" in response.data.decode("utf-8")
    report = db.get_report_by_id(REPORT_ID)
    assert report["handler_admin_id"] == db.get_user_by_student_no(ADMIN1)["id"]


def test_other_admin_cannot_resolve():
    """admin2 不应能 resolve admin1 正在处理的举报。"""
    client = make_client()
    login(client, ADMIN2)
    resp = post_form(
        client,
        f"/admin/report/{REPORT_ID}/resolve",
        {"action": "reject", "admin_note": "尝试抢占"},
        ref="/admin/notifications",
    )
    # 路由返回 302（带 flash 错误），状态应仍是 in_review
    report = db.get_report_by_id(REPORT_ID)
    assert report["status"] == "in_review", \
        f"另一管理员不应能改变状态，实际 {report['status']}"


def test_admin_resolve_reject():
    client = make_client()
    login(client, ADMIN1)
    resp = post_form(
        client,
        f"/admin/report/{REPORT_ID}/resolve",
        {"action": "reject", "admin_note": "不构成违规"},
        ref="/admin/notifications",
    )
    assert resp.status_code == 302
    report = db.get_report_by_id(REPORT_ID)
    assert report["status"] == "rejected", f"实际 {report['status']}"

    # 举报人应收到 report_result
    b_id = db.get_user_by_student_no(USER_B)["id"]
    notes = db.get_notifications_by_user(b_id)
    assert any(n["type"] == "report_result" for n in notes), "举报人没收到 report_result"

    # 被举报作者 A 应收到 report_target_result
    a_id = db.get_user_by_student_no(USER_A)["id"]
    notes_a = db.get_notifications_by_user(a_id)
    assert any(n["type"] == "report_target_result" for n in notes_a), \
        "被举报内容作者没收到 report_target_result"

    # 其他管理员应收到 admin_report_resolved
    admin2_id = db.get_user_by_student_no(ADMIN2)["id"]
    notes_admin2 = db.get_notifications_by_user(admin2_id)
    assert any(n["type"] == "admin_report_resolved" for n in notes_admin2), \
        "其他管理员没收到 admin_report_resolved"


def test_report_result_notifications_open_correct_pages():
    """举报处理完成后的三类收件人都能从通知进入对应页面。"""
    cases = [
        (USER_B, "report_result", f"/post/{POST_ID}"),
        (USER_A, "report_target_result", f"/post/{POST_ID}"),
        (ADMIN2, "admin_report_resolved", "/admin/notifications"),
    ]
    for student_no, notification_type, expected_location in cases:
        user_id = db.get_user_by_student_no(student_no)["id"]
        note = next(
            n for n in db.get_notifications_by_user(user_id, limit=80)
            if n["type"] == notification_type
        )
        client = make_client()
        login(client, student_no)
        resp = client.get(f"/notifications/{note['id']}", follow_redirects=False)
        assert resp.status_code in (302, 303)
        assert resp.headers.get("Location", "").endswith(expected_location), \
            f"{notification_type} 应跳 {expected_location}，实际 {resp.headers.get('Location')!r}"


def test_report_review_can_be_released():
    """审核人放弃后，另一位管理员可以重新认领举报。"""
    author_id = db.get_user_by_student_no(USER_A)["id"]
    reporter_id = db.get_user_by_student_no(USER_B)["id"]
    first_admin_id = db.get_user_by_student_no(ADMIN1)["id"]
    second_admin_id = db.get_user_by_student_no(ADMIN2)["id"]
    post_id = db.create_post(author_id, "审核释放测试", "用于验证举报审核释放", ["校园生活"])
    report_id = db.create_report("post", post_id, reporter_id, "测试审核释放")
    assert db.mark_report_in_review(report_id, first_admin_id)
    assert db.release_report_review(report_id, first_admin_id)
    assert db.mark_report_in_review(report_id, second_admin_id)
    report = db.get_report_by_id(report_id)
    assert report["status"] == "in_review" and report["handler_admin_id"] == second_admin_id
    assert db.release_report_review(report_id, second_admin_id)
    db.delete_post(post_id)


def test_admin_resolve_delete():
    """再开一个举报，这次走删除分支。"""
    # 用户 B 再次举报
    client = make_client()
    login(client, USER_B)
    post_form(
        client, f"/report/post/{POST_ID}",
        {"reason": "再次举报", "post_id": str(POST_ID)},
        ref=f"/post/{POST_ID}",
    )
    new_report = db.get_reports_for_admin(status="pending")[0]
    rid = new_report["id"]

    # 管理员 1 认领后删除
    admin = make_client()
    login(admin, ADMIN1)
    post_form(admin, f"/admin/report/{rid}/claim", {}, ref="/admin/notifications")
    post_form(
        admin, f"/admin/report/{rid}/resolve",
        {"action": "delete", "admin_note": "违规内容"},
        ref="/admin/notifications",
    )
    report = db.get_report_by_id(rid)
    assert report["status"] == "deleted", f"实际 {report['status']}"
    # 帖子应被真删除
    assert db.get_post_by_id(POST_ID) is None, "帖子应被删除"


# ---- 4.5 树洞投稿审核通知 ----------------------------------------------

def _latest_tree_hole_submission(submitter_id, content):
    rows = db.list_my_tree_hole_submissions(submitter_id, limit=20)
    submission = next((row for row in rows if row["content"] == content), None)
    assert submission is not None, f"未找到树洞投稿：{content!r}"
    return submission


def _open_notification_as(student_no, notification_type):
    user_id = db.get_user_by_student_no(student_no)["id"]
    note = next(
        n for n in db.get_notifications_by_user(user_id, limit=80)
        if n["type"] == notification_type
    )
    client = make_client()
    login(client, student_no)
    response = client.get(f"/notifications/{note['id']}", follow_redirects=False)
    assert response.status_code in (302, 303)
    return response


def test_tree_hole_submission_notifies_tree_hole_admins():
    """投稿入库后，所有已注册树洞管理员都应收到待审通知。"""
    content = "通知测试：请树洞管理员审核这条投稿。"
    client = make_client()
    login(client, USER_A)
    response = post_form(
        client,
        "/tree-hole/submit",
        {"content": content, "is_anonymous": "1"},
        ref="/tree-hole/submit",
    )
    assert response.status_code in (302, 303)

    submitter_id = db.get_user_by_student_no(USER_A)["id"]
    submission = _latest_tree_hole_submission(submitter_id, content)
    assert submission["status"] == "pending"

    for admin_id in db.get_tree_hole_admin_user_ids():
        notes = db.get_notifications_by_user(admin_id, limit=80)
        assert any(n["type"] == "tree_hole_pending" for n in notes), \
            f"树洞管理员 {admin_id} 没收到待审通知"

    response = _open_notification_as(TH_ADMIN1, "tree_hole_pending")
    assert response.headers.get("Location", "").endswith("/admin/tree-hole"), \
        f"树洞待审通知应跳审核队列，实际 {response.headers.get('Location')!r}"


def test_tree_hole_review_claim_is_exclusive_and_can_be_released():
    """树洞投稿只能由第一位认领者审核，认领者可主动放弃。"""
    content = "并发审核测试：树洞投稿只能被一位管理员认领。"
    submitter = make_client()
    login(submitter, USER_B)
    post_form(submitter, "/tree-hole/submit", {"content": content, "is_anonymous": "1"}, ref="/tree-hole/submit")
    submission = _latest_tree_hole_submission(db.get_user_by_student_no(USER_B)["id"], content)

    first = make_client()
    login(first, TH_ADMIN1)
    post_form(first, f"/admin/tree-hole/{submission['id']}/claim", {}, ref="/admin/tree-hole")

    second = make_client()
    login(second, TH_ADMIN2)
    response = post_form(second, f"/admin/tree-hole/{submission['id']}/claim", {}, ref="/admin/tree-hole", follow_redirects=True)
    body = response.data.decode("utf-8")
    assert "此内容已在审核中" in body and "树洞管理员1" in body
    locked = db.get_tree_hole_submission(submission["id"])
    assert locked["status"] == "in_review"
    assert locked["reviewer_id"] == db.get_user_by_student_no(TH_ADMIN1)["id"]

    post_form(first, f"/admin/tree-hole/{submission['id']}/release", {}, ref="/admin/tree-hole")
    released = db.get_tree_hole_submission(submission["id"])
    assert released["status"] == "pending" and released["reviewer_id"] is None

    post_form(second, f"/admin/tree-hole/{submission['id']}/claim", {}, ref="/admin/tree-hole")
    reassigned = db.get_tree_hole_submission(submission["id"])
    assert reassigned["reviewer_id"] == db.get_user_by_student_no(TH_ADMIN2)["id"]
    post_form(second, f"/admin/tree-hole/{submission['id']}/release", {}, ref="/admin/tree-hole")


def test_tree_hole_approval_notifies_submitter():
    """树洞审核通过后，投稿人收到通知并可直达发布后的帖子。"""
    content = "通知测试：这条树洞投稿应被通过。"
    submitter = make_client()
    login(submitter, USER_B)
    post_form(
        submitter,
        "/tree-hole/submit",
        {"content": content, "is_anonymous": "1"},
        ref="/tree-hole/submit",
    )
    submitter_id = db.get_user_by_student_no(USER_B)["id"]
    submission = _latest_tree_hole_submission(submitter_id, content)

    reviewer = make_client()
    login(reviewer, TH_ADMIN1)
    post_form(reviewer, f"/admin/tree-hole/{submission['id']}/claim", {}, ref="/admin/tree-hole")
    response = post_form(
        reviewer,
        f"/admin/tree-hole/{submission['id']}/approve",
        {},
        ref="/admin/tree-hole",
    )
    assert response.status_code in (302, 303)

    approved = db.get_tree_hole_submission(submission["id"])
    assert approved["status"] == "approved" and approved["post_id"], \
        "审批通过应更新投稿状态并创建树洞帖子"
    response = _open_notification_as(USER_B, "tree_hole_approved")
    assert response.headers.get("Location", "").endswith(f"/post/{approved['post_id']}"), \
        f"通过通知应跳发布后的帖子，实际 {response.headers.get('Location')!r}"


def test_tree_hole_rejection_notifies_submitter_and_opens_my_submissions():
    """树洞审核驳回后，投稿人收到通知并能回到自己的投稿记录。"""
    content = "通知测试：这条树洞投稿应被驳回。"
    submitter = make_client()
    login(submitter, USER_A)
    post_form(
        submitter,
        "/tree-hole/submit",
        {"content": content, "is_anonymous": "1"},
        ref="/tree-hole/submit",
    )
    submitter_id = db.get_user_by_student_no(USER_A)["id"]
    submission = _latest_tree_hole_submission(submitter_id, content)

    reviewer = make_client()
    login(reviewer, TH_ADMIN1)
    post_form(reviewer, f"/admin/tree-hole/{submission['id']}/claim", {}, ref="/admin/tree-hole")
    response = post_form(
        reviewer,
        f"/admin/tree-hole/{submission['id']}/reject",
        {"reject_reason": "通知测试用驳回理由"},
        ref="/admin/tree-hole",
    )
    assert response.status_code in (302, 303)
    rejected = db.get_tree_hole_submission(submission["id"])
    assert rejected["status"] == "rejected"

    response = _open_notification_as(USER_A, "tree_hole_rejected")
    assert response.headers.get("Location", "").endswith("/tree-hole/my"), \
        f"驳回通知应跳我的投稿，实际 {response.headers.get('Location')!r}"


# ---- 5. 公告 ------------------------------------------------------------

ANNOUNCE_ID = None


def test_admin_creates_announcement():
    global ANNOUNCE_ID
    client = make_client()
    login(client, ADMIN1)
    resp = post_form(
        client,
        "/announcement/new",
        {"title": "测试公告", "content": "公告正文"},
        ref="/announcement/new",
    )
    assert resp.status_code == 302
    items = db.get_all_announcements()
    assert items, "公告未创建"
    ANNOUNCE_ID = items[0]["id"]


def test_regular_user_cannot_create_announcement():
    client = make_client()
    login(client, USER_A)
    # GET /announcement/new 普通用户应被拒（302 跳走 + flash）
    resp = client.get("/announcement/new")
    assert resp.status_code == 302, "普通用户不应能进入公告发布页"

    # 直接 POST 也应被拒：从首页拿 token
    resp = post_form(
        client,
        "/announcement/new",
        {"title": "我不是管理员", "content": "我应该被拒"},
        ref="/",
    )
    assert resp.status_code == 302
    titles = [a["title"] for a in db.get_all_announcements()]
    assert "我不是管理员" not in titles, "普通用户竟能创建公告！"


def test_admin_pin_announcement():
    client = make_client()
    login(client, ADMIN1)
    resp = post_form(
        client,
        f"/announcement/{ANNOUNCE_ID}/pin",
        {"pinned": "1"},
        ref=f"/announcement/{ANNOUNCE_ID}",
    )
    assert resp.status_code == 302
    pinned = db.get_pinned_announcements(limit=3)
    assert any(p["id"] == ANNOUNCE_ID for p in pinned), "公告未被置顶"


def test_admin_edit_and_delete_announcement():
    client = make_client()
    login(client, ADMIN1)
    # 编辑
    resp = post_form(
        client,
        f"/announcement/{ANNOUNCE_ID}/edit",
        {"title": "测试公告（已修改）", "content": "改后的正文"},
        ref=f"/announcement/{ANNOUNCE_ID}/edit",
    )
    assert resp.status_code == 302
    item = db.get_announcement_by_id(ANNOUNCE_ID)
    assert item["title"] == "测试公告（已修改）"
    # 删除
    resp = post_form(
        client,
        f"/announcement/{ANNOUNCE_ID}/delete",
        {},
        ref=f"/announcement/{ANNOUNCE_ID}",
    )
    assert resp.status_code == 302
    assert db.get_announcement_by_id(ANNOUNCE_ID) is None


# ---- 6. 通知中心 + 已读 -----------------------------------------------

def test_notifications_page_renders_unread_and_read_sections():
    """通知中心页能渲染未读区 + 已读区两个 section。"""
    client = make_client()
    login(client, USER_A)
    resp = client.get("/notifications")
    assert resp.status_code == 200
    body = resp.data
    # 未读区 section 标题（"🆕 未读"）始终渲染（即使 0 条也显示空 box）
    assert "🆕 未读".encode() in body, "应渲染未读区标题"


def test_open_single_notification_marks_it_read_and_redirects():
    """点击单条通知 → 标已读 + 302 跳目标 URL。"""
    a_id = db.get_user_by_student_no(USER_A)["id"]
    # 拿一条未读通知作为试点
    unread = [
        n for n in db.get_notifications_by_user(a_id, limit=80)
        if not bool(n["is_read"])
    ]
    assert unread, "前序测试应该给 USER_A 留下未读通知"
    target = unread[0]

    client = make_client()
    login(client, USER_A)
    resp = client.get(f"/notifications/{target['id']}", follow_redirects=False)
    assert resp.status_code in (302, 303), \
        f"点击通知应 302，实际 {resp.status_code}"
    # Location 应当跳到帖子详情（unread[0] 有 post_id）或者首页
    loc = resp.headers.get("Location", "")
    assert loc, "应当带 Location 跳转"

    # 复查这条已被标已读
    refreshed = next(
        (n for n in db.get_notifications_by_user(a_id, limit=80)
         if int(n["id"]) == int(target["id"])),
        None,
    )
    assert refreshed is not None and bool(refreshed["is_read"]), \
        "点击后该通知应被标已读"


def test_mark_read_with_type_filter_only_clears_that_type():
    """POST /notifications/read?type=X 只清该类别，不动其它类别。"""
    a_id = db.get_user_by_student_no(USER_A)["id"]
    b_id = db.get_user_by_student_no(USER_B)["id"]

    # 直接通过 db 接口造两类未读：用 create_notification 而不是走 HTTP，
    # 避免依赖前序测试里被删掉的 POST_ID。
    db.mark_notifications_read(a_id)
    assert db.get_unread_notification_count(a_id) == 0

    db.create_notification(
        recipient_id=a_id, actor_id=b_id,
        notification_type="comment_post",
        message="（测试用）B 评论了你的帖子",
    )
    db.create_notification(
        recipient_id=a_id, actor_id=b_id,
        notification_type="follow",
        message="（测试用）B 关注了你",
    )

    types_now = {
        n["type"]
        for n in db.get_notifications_by_user(a_id, limit=80)
        if not bool(n["is_read"])
    }
    assert "comment_post" in types_now, f"应有 comment_post 未读，现有 {types_now}"
    assert "follow" in types_now, f"应有 follow 未读，现有 {types_now}"

    # 仅清 follow
    a_client = make_client()
    login(a_client, USER_A)
    token = get_csrf(a_client, "/notifications")
    resp = a_client.post(
        "/notifications/read",
        data={"type": "follow", "csrf_token": token},
        follow_redirects=False,
    )
    assert resp.status_code in (302, 303)

    remaining = {
        n["type"]
        for n in db.get_notifications_by_user(a_id, limit=80)
        if not bool(n["is_read"])
    }
    assert "follow" not in remaining, f"follow 应被清干净，剩 {remaining}"
    assert "comment_post" in remaining, f"comment_post 不该被动到，剩 {remaining}"


def test_mark_one_notification_read_blocks_cross_user():
    """db.mark_one_notification_read 不能改别人的通知。"""
    a_id = db.get_user_by_student_no(USER_A)["id"]
    b_id = db.get_user_by_student_no(USER_B)["id"]

    a_notifs = db.get_notifications_by_user(a_id, limit=80)
    assert a_notifs, "A 应当有通知可测"
    target = a_notifs[0]

    # B 拿 A 的通知 id 尝试标已读 → 必须返回 False，且不改任何状态
    ok = db.mark_one_notification_read(b_id, target["id"])
    assert ok is False, "跨用户标已读必须被拒绝"


def test_mark_all_read_then_unread_is_zero():
    """全部已读（不带 type）清零（保留旧行为）。"""
    a_id = db.get_user_by_student_no(USER_A)["id"]
    client = make_client()
    login(client, USER_A)
    resp = post_form(client, "/notifications/read", {}, ref="/notifications")
    assert resp.status_code in (200, 302)
    assert db.get_unread_notification_count(a_id) == 0


def test_admin_notifications_page():
    client = make_client()
    login(client, ADMIN1)
    resp = client.get("/admin/notifications")
    assert resp.status_code == 200


# ---- 7. 未登录交互模态：need_login JSON 协议 -----------------------------

def _make_post_for_anon_tests():
    """专门给未登录测试准备一个新帖；之前的 POST_ID 可能已被删除测试删掉了。"""
    client = make_client()
    login(client, USER_A)
    post_form(
        client, "/new",
        {"title": "未登录用测试帖", "content": "正文", "tags": "校园生活"},
        ref="/new",
    )
    return db.get_all_posts()[0]["id"]


def test_anonymous_like_returns_need_login():
    pid = _make_post_for_anon_tests()
    client = make_client()  # 未登录
    resp = post_form(
        client, f"/like/post/{pid}", {},
        ref=f"/post/{pid}", expect_json=True,
    )
    # 旧行为：302 跳登录 → fetch 看到 HTML → 报"服务器返回网页错误"
    # 新行为：401 + JSON
    assert resp.status_code == 401, f"未登录点赞应返回 401，实际 {resp.status_code}"
    data = resp.get_json()
    assert data and data.get("need_login") is True, f"应携带 need_login=true，实际 {data}"
    assert data.get("action") == "like_post"
    assert "登录" in data.get("title", "")
    assert "/login" in data.get("login_url", "")


def test_anonymous_comment_returns_need_login():
    pid = _make_post_for_anon_tests()
    client = make_client()  # 未登录
    resp = post_form(
        client, f"/comment/{pid}", {"content": "未登录尝试评论"},
        ref=f"/post/{pid}", expect_json=True,
    )
    assert resp.status_code == 401, f"未登录评论应返回 401，实际 {resp.status_code}"
    data = resp.get_json()
    assert data and data.get("need_login") is True
    assert data.get("action") == "comment"
    # 文案区分：评论模态的标题里应该出现"评论"二字
    assert "评论" in data.get("title", ""), f"评论模态标题应含'评论'，实际 {data.get('title')}"


def test_anonymous_report_returns_need_login():
    pid = _make_post_for_anon_tests()
    client = make_client()  # 未登录
    resp = post_form(
        client, f"/report/post/{pid}",
        {"reason": "测试未登录举报", "post_id": str(pid)},
        ref=f"/post/{pid}", expect_json=True,
    )
    assert resp.status_code == 401
    data = resp.get_json()
    assert data and data.get("need_login") is True
    assert data.get("action") == "report"
    assert "举报" in data.get("title", "")


def test_login_next_redirect_safe():
    """登录成功后应按 next 跳回原页（必须是同站相对路径）。"""
    client = make_client()
    register(client, "25100030", "用户next")

    # 1) 合法 next
    token = get_csrf(client, "/login?next=/announcements")
    resp = client.post(
        "/login",
        data={"student_no": "25100030", "password": PASSWORD,
              "csrf_token": token, "next": "/announcements"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/announcements"), \
        f"应跳回 /announcements，实际 {resp.headers['Location']}"

    # 2) 恶意 next 应被丢弃，回退到首页
    client2 = make_client()
    token = get_csrf(client2, "/login")
    resp = client2.post(
        "/login",
        data={"student_no": "25100030", "password": PASSWORD,
              "csrf_token": token, "next": "http://evil.com/steal"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    loc = resp.headers["Location"]
    assert "evil.com" not in loc, f"开放重定向漏洞！Location={loc}"
    assert loc.endswith("/"), f"应跳回首页，实际 {loc}"


# ---- 8. 评论 @ 功能 + 私聊评论（COLLAB_NOTES §17） ----------------------

MENTION_POST_ID = None
MENTION_PRIVATE_COMMENT_ID = None


def _setup_mention_post():
    """造一个普通帖 + 一条 B 的评论，让 A、B 都成为 @ 候选。"""
    global MENTION_POST_ID
    client = make_client()
    login(client, USER_A)
    post_form(
        client, "/new",
        {"title": "（mention 测试）讨论帖", "content": "正文", "tags": "校园生活"},
        ref="/new",
    )
    MENTION_POST_ID = db.get_all_posts()[0]["id"]

    client_b = make_client()
    login(client_b, USER_B)
    post_form(
        client_b, f"/comment/{MENTION_POST_ID}",
        {"content": "我先评一条"},
        ref=f"/post/{MENTION_POST_ID}",
    )


def test_mention_post_setup():
    _setup_mention_post()
    assert MENTION_POST_ID, "mention 测试帖创建失败"


def test_mention_existing_user_creates_link_and_notification():
    """@ 一个本帖参与过的用户：评论里出现 mention 链接 + 被 @ 的人收到通知。"""
    a_id = db.get_user_by_student_no(USER_A)["id"]
    notes_before = db.get_notifications_by_user(a_id)
    mention_before = sum(1 for n in notes_before if n["type"] == "mention")

    # B 评论里 @ 一下 A（A 是楼主，肯定在候选名单）
    client = make_client()
    login(client, USER_B)
    post_form(
        client, f"/comment/{MENTION_POST_ID}",
        {"content": "请教 @用户A 一个问题"},
        ref=f"/post/{MENTION_POST_ID}",
    )

    # 通知：A 多了一条 mention（普通帖里也会同时多一条 comment_post，但这里只看 mention）
    notes_after = db.get_notifications_by_user(a_id)
    mention_after = sum(1 for n in notes_after if n["type"] == "mention")
    assert mention_after == mention_before + 1, \
        f"被 @ 的用户没收到 mention 通知（before={mention_before} after={mention_after}）"

    # 详情页渲染：评论 HTML 应该把 @用户A 转成 a.mention 标签
    detail = client.get(f"/post/{MENTION_POST_ID}").data.decode("utf-8")
    assert 'class="mention"' in detail, "detail 页面里没找到 .mention 链接"
    assert "@用户A</a>" in detail, "@用户A 没被渲染成 mention 链接"


def test_mention_nonexistent_user_stays_plain_text():
    """@ 一个不存在的昵称：不报错，HTML 里就是纯文本。"""
    client = make_client()
    login(client, USER_B)
    resp = post_form(
        client, f"/comment/{MENTION_POST_ID}",
        {"content": "@deadline 一会儿要交了"},
        ref=f"/post/{MENTION_POST_ID}",
    )
    assert resp.status_code == 302
    detail = client.get(f"/post/{MENTION_POST_ID}").data.decode("utf-8")
    # @deadline 不应该被包成 mention 链接
    assert "@deadline</a>" not in detail, "拼错的 @ 不该被渲染成链接"
    # 但原文本仍出现在页面里
    assert "@deadline" in detail, "@deadline 纯文本应该照常显示"


def test_private_comment_visibility():
    """私聊评论：只有 @ 的人 + 评论作者 + admin 能看；楼主和其他人看不到。"""
    global MENTION_PRIVATE_COMMENT_ID

    # B 发一条私聊评论 @ A
    client_b = make_client()
    login(client_b, USER_B)
    resp = post_form(
        client_b, f"/comment/{MENTION_POST_ID}",
        {"content": "@用户A 这个事咱单聊", "private_to_mentions": "1"},
        ref=f"/post/{MENTION_POST_ID}",
    )
    assert resp.status_code == 302, f"发私聊评论失败: {resp.status_code}"

    # 找到刚发的这条
    comments = db.get_comments_by_post(MENTION_POST_ID)
    private = [c for c in comments if "这个事咱单聊" in c["content"]]
    assert private, "私聊评论没写进库"
    MENTION_PRIVATE_COMMENT_ID = private[0]["id"]
    assert int(private[0]["private_to_mentions"]) == 1, \
        "private_to_mentions 标志位没写入"

    # A（被 @ 的人）能看到
    client_a = make_client()
    login(client_a, USER_A)
    detail_a = client_a.get(f"/post/{MENTION_POST_ID}").data.decode("utf-8")
    assert "这个事咱单聊" in detail_a, "被 @ 的人看不到私聊评论"

    # B（评论作者本人）能看到
    detail_b = client_b.get(f"/post/{MENTION_POST_ID}").data.decode("utf-8")
    assert "这个事咱单聊" in detail_b, "评论作者本人看不到自己的私聊评论"

    # 第三方 C 看不到 —— 用一个临时账号
    third_sno = "25100050"
    if not db.is_student_no_registered(third_sno):
        client_c = make_client()
        register(client_c, third_sno, "用户C")
    client_c = make_client()
    login(client_c, third_sno)
    detail_c = client_c.get(f"/post/{MENTION_POST_ID}").data.decode("utf-8")
    assert "这个事咱单聊" not in detail_c, "第三方不该看到私聊评论"

    # 未登录访客也看不到
    detail_anon = make_client().get(f"/post/{MENTION_POST_ID}").data.decode("utf-8")
    assert "这个事咱单聊" not in detail_anon, "未登录访客不该看到私聊评论"


def test_private_comment_admin_sees_with_banner():
    """站点 admin 能看到私聊评论，并显示 admin 审阅 banner。"""
    assert MENTION_PRIVATE_COMMENT_ID, "前置测试没产生私聊评论"

    # ADMIN1 已经在前面注册过；如果没有再造一个
    if not db.is_student_no_registered(ADMIN1):
        # 这种情况不应该发生，但兜底
        client = make_client()
        _register_with_invite(client, ADMIN1, "adminFix",
                              db.create_admin_invite_code(
                                  db.get_user_by_student_no(USER_A)["id"], "site_admin"))

    client = make_client()
    login(client, ADMIN1)
    detail = client.get(f"/post/{MENTION_POST_ID}").data.decode("utf-8")
    assert "这个事咱单聊" in detail, "admin 看不到私聊评论"
    assert "private-admin-banner" in detail, \
        "admin 视角下应该有 private-admin-banner 提示"


def test_private_comment_skips_post_owner_notification():
    """私聊评论不发"楼主有新评论"通知（私聊语义）。"""
    a_id = db.get_user_by_student_no(USER_A)["id"]

    # 记录 A 当前 comment_post 通知数
    notes_before = db.get_notifications_by_user(a_id)
    cp_before = sum(1 for n in notes_before if n["type"] == "comment_post")

    # B 再发一条私聊评论 @ 一个非楼主的人（用 thirdC）
    client = make_client()
    login(client, USER_B)
    post_form(
        client, f"/comment/{MENTION_POST_ID}",
        {"content": "@用户C 你看看", "private_to_mentions": "1"},
        ref=f"/post/{MENTION_POST_ID}",
    )

    notes_after = db.get_notifications_by_user(a_id)
    cp_after = sum(1 for n in notes_after if n["type"] == "comment_post")
    assert cp_after == cp_before, \
        f"私聊评论不该触发楼主通知（before={cp_before} after={cp_after}）"


def test_tree_hole_post_rejects_mention_and_private():
    """树洞贴禁用 @ 和私聊评论：后端要明确拒绝，不能静默通过。"""
    th_uid = db.get_or_create_tree_hole_system_user()
    submitter_id = db.get_user_by_student_no(USER_A)["id"]

    th_post_id = db.create_post(
        user_id=th_uid,
        title="（mention 测试）匿名树洞帖",
        content="测试匿名内容",
        tags=["匿名树洞"],
    )
    with closing(db.get_db_connection()) as conn:
        conn.execute(
            """
            INSERT INTO tree_hole_submissions
                (submitter_id, content, is_anonymous, status, post_id, reviewed_at)
            VALUES (?, ?, 1, 'approved', ?, datetime('now', 'localtime'))
            """,
            (submitter_id, "测试匿名内容", th_post_id),
        )
        conn.commit()

    # B 尝试在树洞贴里 @ A → 拒绝
    client = make_client()
    login(client, USER_B)
    resp = post_form(
        client, f"/comment/{th_post_id}",
        {"content": "树洞里 @用户A"},
        ref=f"/post/{th_post_id}",
    )
    # 302 + flash 提示（页面跳回详情）
    assert resp.status_code in (302, 303), \
        f"树洞 @ 应被路由层拦截，实际 {resp.status_code}"
    # 评论不应入库
    comments = db.get_comments_by_post(th_post_id)
    assert not any("树洞里 @用户A" in c["content"] for c in comments), \
        "树洞贴的 @ 评论不应入库"

    # 同样，勾选私聊也拒绝
    resp2 = post_form(
        client, f"/comment/{th_post_id}",
        {"content": "树洞私聊", "private_to_mentions": "1"},
        ref=f"/post/{th_post_id}",
    )
    assert resp2.status_code in (302, 303)
    comments2 = db.get_comments_by_post(th_post_id)
    assert not any("树洞私聊" in c["content"] for c in comments2), \
        "树洞贴禁止私聊评论"

    # 候选名单接口也应返回空
    assert db.list_post_participants(th_post_id) == [], \
        "树洞贴 @ 候选名单必须为空"

    # 清理
    db.delete_post(th_post_id)


def test_private_requires_at_least_one_mention():
    """勾了私聊但没 @ 任何人 → 后端必须拒绝（防止"没人能看"评论入库）。"""
    client = make_client()
    login(client, USER_B)
    resp = post_form(
        client, f"/comment/{MENTION_POST_ID}",
        {"content": "私聊但忘了 @", "private_to_mentions": "1"},
        ref=f"/post/{MENTION_POST_ID}",
    )
    assert resp.status_code in (302, 303), \
        f"私聊空 @ 应被拒，实际 {resp.status_code}"
    comments = db.get_comments_by_post(MENTION_POST_ID)
    assert not any("私聊但忘了 @" in c["content"] for c in comments), \
        "私聊空 @ 评论不应入库"


def test_mention_same_user_twice_only_one_notification():
    """同条评论 @ 同一人两次只发一条通知（去重）。"""
    a_id = db.get_user_by_student_no(USER_A)["id"]
    notes_before = db.get_notifications_by_user(a_id)
    mention_before = sum(1 for n in notes_before if n["type"] == "mention")

    client = make_client()
    login(client, USER_B)
    post_form(
        client, f"/comment/{MENTION_POST_ID}",
        {"content": "@用户A @用户A 重复 @"},
        ref=f"/post/{MENTION_POST_ID}",
    )

    notes_after = db.get_notifications_by_user(a_id)
    mention_after = sum(1 for n in notes_after if n["type"] == "mention")
    assert mention_after == mention_before + 1, \
        f"重复 @ 同一人应只发 1 条通知（before={mention_before} after={mention_after}）"


def test_sqlite_wal_and_parallel_notification_writes():
    """SQLite uses WAL/busy wait and keeps concurrent notification writes intact."""
    from concurrent.futures import ThreadPoolExecutor

    user_a_id = db.get_user_by_student_no(USER_A)["id"]
    user_b_id = db.get_user_by_student_no(USER_B)["id"]

    with closing(db.get_db_connection()) as conn:
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
        assert int(conn.execute("PRAGMA busy_timeout").fetchone()[0]) >= 5000

    count_before = len(db.get_notifications_by_user(user_b_id, limit=500))
    inserted = db.create_notifications([
        {
            "recipient_id": user_b_id,
            "actor_id": user_a_id,
            "notification_type": "batch_test",
            "message": "batched notification",
        },
        {
            "recipient_id": user_a_id,
            "actor_id": user_a_id,
            "notification_type": "batch_test",
            "message": "self notification must be ignored",
        },
        {
            "recipient_id": 999999,
            "actor_id": user_a_id,
            "notification_type": "batch_test",
            "message": "unknown recipient must be ignored",
        },
    ])
    assert inserted == 1, f"batch notification insert expected 1, got {inserted}"

    def write_one(index):
        return db.create_notification(
            recipient_id=user_b_id,
            actor_id=user_a_id,
            notification_type="parallel_test",
            message=f"parallel notification {index}",
        )

    # 160 virtual peak operations: 120 concurrent public reads plus 40 writes.
    # The pool size is intentionally bounded; it represents a small phone server
    # admitting a larger burst without spawning 160 Python threads at once.
    with ThreadPoolExecutor(max_workers=32) as pool:
        read_futures = [pool.submit(db.get_post_by_id, MENTION_POST_ID) for _ in range(120)]
        write_futures = [pool.submit(write_one, index) for index in range(40)]
        assert all(future.result() is not None for future in read_futures), (
            "peak reads must remain available while writes are pending"
        )
        result_ids = [future.result() for future in write_futures]
    assert all(result_ids), "peak concurrent notification writes must wait and commit"

    count_after = len(db.get_notifications_by_user(user_b_id, limit=500))
    assert count_after - count_before == 41, (
        f"expected 41 saved notifications, got {count_after - count_before}"
    )


def test_home_cards_reuse_list_query_data_without_per_post_queries():
    """Homepage cards reuse list statistics, poll state, and avatar values."""
    from app_utils import hot_strip

    rows = [dict(row) for row in db.get_posts_page(limit=20)]
    assert rows, "homepage list should contain a test post"
    assert {"like_count", "comment_count", "has_poll", "avatar"} <= set(rows[0]), (
        f"homepage list fields missing: {rows[0].keys()}"
    )

    def unexpected_query(*_args, **_kwargs):
        raise AssertionError("homepage list data must not cause a per-post query")

    original_like_count = hot_strip.db.get_like_count
    original_user_lookup = hot_strip.db.get_user_by_id
    original_poll_results = db.get_poll_results
    hot_strip.db.get_like_count = unexpected_query
    hot_strip.db.get_user_by_id = unexpected_query
    db.get_poll_results = unexpected_query
    try:
        for row in rows:
            hot_strip.build_post_stats(row)
        sections = hot_strip.build_hot_strip(rows)
        assert sections, "hot strip should use the loaded post list"
        response = make_client().get("/")
        assert response.status_code == 200, f"homepage should render, got {response.status_code}"
    finally:
        hot_strip.db.get_like_count = original_like_count
        hot_strip.db.get_user_by_id = original_user_lookup
        db.get_poll_results = original_poll_results


def test_templates_use_shared_page_shells():
    """?????????????????????????"""
    templates_dir = PROJECT_DIR / "templates"
    forum_templates = [
        path for path in templates_dir.glob("*.html")
        if path.name not in {"login.html", "register.html", "_notification_link.html", "base.html", "forum_base.html", "auth_base.html"}
    ]
    assert forum_templates, "?????????"
    for path in forum_templates:
        source = path.read_text(encoding="utf-8")
        assert source.startswith('{% extends "forum_base.html" %}'), (
            f"{path.name} ??? forum_base.html"
        )

    for name in ("login.html", "register.html"):
        source = (templates_dir / name).read_text(encoding="utf-8")
        assert source.startswith('{% extends "auth_base.html" %}'), (
            f"{name} ??? auth_base.html"
        )

    for name in ("base.html", "forum_base.html", "auth_base.html",
                 "partials/user_card.html", "partials/sidebar_nav.html"):
        assert (templates_dir / name).is_file(), f"?????????{name}"


# ---- 9. 「🌊 小浪」AI 机器人（COLLAB_NOTES §18） -----------------------
# 测试环境里 AI_ENABLED=0，bot 模块会返回降级文案而不调外网，
# 所以这些测试断言的是「触发链路是否完整」而不是回复内容质量。


def test_bot_user_present_in_mention_candidates():
    """bot 账号在迁移阶段就已存在，且会出现在普通帖的 @ 候选名单末尾。"""
    bot_uid = db.get_or_create_bot_user()
    assert bot_uid, "bot 账号未创建"

    bot_row = db.get_user_by_id(bot_uid)
    assert bot_row["student_no"] == "25100098", "bot 学号错"
    assert bot_row["username"] == "小浪", \
        f"bot 昵称必须是纯文本「小浪」（mention 正则不支持 emoji），实际：{bot_row['username']}"

    # 用 mention 测试帖（普通帖）拉一份候选
    candidates = db.list_post_participants(MENTION_POST_ID)
    bot_in = [c for c in candidates if c["id"] == bot_uid]
    assert bot_in, f"bot 不在 @ 候选名单：{[c['username'] for c in candidates]}"
    # 排在末尾（bot 没真在贴里发言过的话）
    assert candidates[-1]["id"] == bot_uid, \
        f"bot 应排在末尾，实际末尾是 {candidates[-1]['username']}"


def test_bot_not_in_tree_hole_candidates():
    """匿名树洞贴的候选名单应当永远是 []（双重保险：bot 也不能被 @）。"""
    # 造一条树洞贴（用树洞君代发）
    sys_uid = db.get_or_create_tree_hole_system_user()
    th_post_id = db.create_post(
        user_id=sys_uid,
        title="（测试用）匿名树洞",
        content="树洞测试正文",
        tags=["匿名树洞"],
    )
    candidates = db.list_post_participants(th_post_id)
    assert candidates == [], \
        f"树洞贴候选名单应为空，实际：{candidates}"


def test_at_bot_triggers_reply():
    """用户评论里 @ 小浪 → bot 自动落库一条挂在触发评论下的回复。"""
    bot_uid = db.get_or_create_bot_user()

    # B 评论里 @ 小浪（候选名单里包含 bot）
    client = make_client()
    login(client, USER_B)

    comments_before = db.get_comments_by_post(MENTION_POST_ID)
    bot_comments_before = [c for c in comments_before if c["user_id"] == bot_uid]

    post_form(
        client, f"/comment/{MENTION_POST_ID}",
        {"content": "@小浪 这帖讲了啥？"},
        ref=f"/post/{MENTION_POST_ID}",
    )

    comments_after = db.get_comments_by_post(MENTION_POST_ID)
    bot_comments_after = [c for c in comments_after if c["user_id"] == bot_uid]

    new_bot_comments = [
        c for c in bot_comments_after
        if c["id"] not in {x["id"] for x in bot_comments_before}
    ]
    assert len(new_bot_comments) == 1, \
        f"应当只新增 1 条 bot 回复，实际 {len(new_bot_comments)}"
    bot_reply = new_bot_comments[0]

    # bot 回复应该挂在触发评论下（parent_id 不为 None）
    assert bot_reply["parent_id"] is not None, \
        "bot 回复应当是触发评论的子回复，但 parent_id 为 None"

    # 触发评论本身应该是该 parent
    parent = db.get_comment_by_id(bot_reply["parent_id"])
    assert "@小浪" in parent["content"], \
        f"parent 评论不像是 @小浪 的那条：{parent['content'][:40]}"

    # AI_ENABLED=0 时落的应当是降级文案
    assert "DEEPSEEK_API_KEY" in bot_reply["content"] or \
           "没接 DeepSeek" in bot_reply["content"], \
        f"AI_ENABLED=0 时应当落降级文案，实际：{bot_reply['content'][:80]}"


def test_at_bot_does_not_send_notification():
    """@ 小浪是同步阻塞，用户已经亲眼看到回复，不应再发通知（避免「被回了两次」）。"""
    b_id = db.get_user_by_student_no(USER_B)["id"]

    notes_before = db.get_notifications_by_user(b_id)
    bot_reply_before = sum(
        1 for n in notes_before
        if n["type"] == "reply_comment" and n["actor_name"] == "小浪"
    )

    client = make_client()
    login(client, USER_B)
    post_form(
        client, f"/comment/{MENTION_POST_ID}",
        {"content": "@小浪 再问一句"},
        ref=f"/post/{MENTION_POST_ID}",
    )

    notes_after = db.get_notifications_by_user(b_id)
    bot_reply_after = sum(
        1 for n in notes_after
        if n["type"] == "reply_comment" and n["actor_name"] == "小浪"
    )
    assert bot_reply_after == bot_reply_before, (
        f"@小浪 后不应新增 reply_comment 通知（同步阻塞回复，用户已看到），"
        f"before={bot_reply_before} after={bot_reply_after}"
    )


def test_private_at_bot_reply_inherits_private_visibility():
    """私聊评论 @ 小浪时，bot 回复只能由触发者、bot 和管理员看到。"""
    bot_uid = db.get_or_create_bot_user()
    author_id = db.get_user_by_student_no(USER_A)["id"]
    trigger_author_id = db.get_user_by_student_no(USER_B)["id"]
    comments_before = db.get_comments_by_post(MENTION_POST_ID)
    old_ids = {comment["id"] for comment in comments_before}

    client = make_client()
    login(client, USER_B)
    response = post_form(
        client,
        f"/comment/{MENTION_POST_ID}",
        {"content": "@小浪 这句话只给你看", "private_to_mentions": "1"},
        ref=f"/post/{MENTION_POST_ID}",
    )
    assert response.status_code == 302

    new_bot_replies = [
        comment for comment in db.get_comments_by_post(MENTION_POST_ID)
        if comment["id"] not in old_ids and comment["user_id"] == bot_uid
    ]
    assert len(new_bot_replies) == 1, f"应新增 1 条 bot 私密回复，实际 {len(new_bot_replies)}"
    reply = dict(new_bot_replies[0])
    assert int(reply["private_to_mentions"]) == 1, "bot 回复必须继承私密可见范围"
    assert trigger_author_id in {item["id"] for item in db.get_comment_mentions(reply["id"])}, \
        "触发者必须是 bot 私密回复的可见对象"
    assert db.can_view_private_comment(reply, trigger_author_id), "触发者应能看到 bot 回复"
    assert not db.can_view_private_comment(reply, author_id), "无关用户不应看到 bot 私密回复"


def test_normal_comment_does_not_trigger_bot():
    """普通评论（没 @ 小浪）→ 不会触发 bot 回复。"""
    bot_uid = db.get_or_create_bot_user()

    client = make_client()
    login(client, USER_B)

    bot_comments_before = [
        c for c in db.get_comments_by_post(MENTION_POST_ID)
        if c["user_id"] == bot_uid
    ]

    post_form(
        client, f"/comment/{MENTION_POST_ID}",
        {"content": "我就发个普通评论，没 @ 任何人"},
        ref=f"/post/{MENTION_POST_ID}",
    )

    bot_comments_after = [
        c for c in db.get_comments_by_post(MENTION_POST_ID)
        if c["user_id"] == bot_uid
    ]
    assert len(bot_comments_after) == len(bot_comments_before), \
        f"没 @ bot 时不应触发，实际 bot 评论数从 {len(bot_comments_before)} 变成 {len(bot_comments_after)}"


def test_bot_intent_and_branch_context():
    """Intent classification and reply-branch context stay bounded and separated."""
    from app_utils.bot import _classify_intent, _fetch_context, _reply_mode

    assert _classify_intent("@\u5c0f\u6d6a \u7ad9\u5185\u6709\u6ca1\u6709\u76f8\u5173\u5185\u5bb9") == "site_search"
    assert _classify_intent("@\u5c0f\u6d6a \u5e2e\u6211\u603b\u7ed3\u4e00\u4e0b") == "summary"
    assert _classify_intent("@\u5c0f\u6d6a \u8fd9\u4e2a\u62a5\u9519\u600e\u4e48\u89e3\u51b3") == "help"
    assert _classify_intent("@\u5c0f\u6d6a \u4f60\u600e\u4e48\u770b") == "opinion"
    assert _classify_intent("@\u5c0f\u6d6a \u4eca\u665a\u5f00\u9ed1\u5417") == "banter"

    author_id = db.get_user_by_student_no(USER_A)["id"]
    commenter_id = db.get_user_by_student_no(USER_B)["id"]
    post_id = db.create_post(
        user_id=author_id,
        title="bot branch context",
        content="branch context test post",
        tags=["test"],
    )
    root_id = db.create_comment(post_id, author_id, content="root context")
    trigger_id = db.create_comment(
        post_id, commenter_id, content="@\u5c0f\u6d6a please explain", parent_id=root_id
    )
    child_id = db.create_comment(post_id, author_id, content="child reply", parent_id=trigger_id)
    unrelated_id = db.create_comment(post_id, author_id, content="unrelated recent comment")
    private_id = db.create_comment(
        post_id, commenter_id, content="private branch detail",
        parent_id=trigger_id, private_to_mentions=True, mention_user_ids=[author_id],
    )

    _, branch, recent = _fetch_context(post_id, trigger_id)
    branch_ids = {item["id"] for item in branch}
    recent_ids = {item["id"] for item in recent}
    assert root_id in branch_ids, "parent chain must be supplied as branch context"
    assert child_id in branch_ids, "public child reply must be supplied as branch context"
    assert trigger_id not in branch_ids, "trigger is passed in its own prompt section"
    assert unrelated_id in recent_ids, "unrelated recent discussion must remain separate"
    assert private_id not in branch_ids | recent_ids, "private comments must never enter bot context"

    bot_id = db.get_or_create_bot_user()
    first_id = db.create_comment(
        post_id, commenter_id, content="@\u5c0f\u6d6a \u5b66\u4e60\u8d44\u6599\u6709\u5417",
        mention_user_ids=[bot_id],
    )
    second_id = db.create_comment(
        post_id, commenter_id, content="@\u5c0f\u6d6a \u5b66\u4e60\u8d44\u6599\u6709\u5417",
        mention_user_ids=[bot_id],
    )
    first_intent, first_mode = _reply_mode(post_id, commenter_id, first_id, "\u5b66\u4e60\u8d44\u6599\u6709\u5417")
    second_intent, second_mode = _reply_mode(post_id, commenter_id, second_id, "\u5b66\u4e60\u8d44\u6599\u6709\u5417")
    assert first_intent == second_intent == "mention"
    assert first_mode == "playful", "first casual request may receive a short joke"
    assert second_mode == "serious", "same user repeat in one post must become a useful answer"

    source_post_id = db.create_post(
        user_id=author_id,
        title="botcrosssource",
        content="botcrosssource evidence",
        tags=["test"],
    )
    from app_utils.bot import _append_source_links, _site_search_context
    site_context, sources = _site_search_context("@\u5c0f\u6d6a \u7ad9\u5185\u6709\u6ca1\u6709 botcrosssource \u76f8\u5173\u5185\u5bb9")
    assert "botcrosssource" in site_context, "explicit site search must receive public cross-post evidence"
    assert any(source["url"] == f"/post/{source_post_id}" for source in sources), \
        "cross-post evidence must retain a direct post source"
    rendered_reply = _append_source_links("\u627e\u5230\u4e86", sources)
    assert f"](/post/{source_post_id})" in rendered_reply, \
        "bot search replies must append an internal clickable source link"


# ---- 9.5 「← 返回」按钮：多级导航防循环（COLLAB_NOTES §7.1） -------------
# 回归背景：href 由服务端按 Referer 决定，但 Referer 每次导航都会刷新，
# 多级导航 A→B→C→D 后在 C 点「返回」→ D，D 的 referrer 又变成 C → 死循环。
# 修复：命中同站 referrer 的链接带 data-back-history 标记，由
# static/site.js 的 setupBackLinks() 拦截点击改走 history.back()（真栈）。
# 下面断言的是服务端契约：什么时候带标记、什么时候走纯兜底链接。

BACK_LINK_MARK = b"data-back-history"


def _back_link_href(resp):
    """从页面里抽出 back-link 的 href，供断言 referrer / 兜底取值。"""
    m = re.search(rb'<a href="([^"]*)"\s+class="back-link"', resp.data)
    assert m, "页面里应有 back-link 按钮"
    return m.group(1).decode()


def test_back_link_same_site_referrer_gets_history_marker():
    """同站 referrer → 链接带 data-back-history，文案是「← 返回」。"""
    pid = _make_post_for_anon_tests()
    client = make_client()
    resp = client.get(f"/post/{pid}", headers={"Referer": "/"})
    assert resp.status_code == 200
    assert BACK_LINK_MARK in resp.data, "同站 referrer 必须带 data-back-history 标记"
    assert _back_link_href(resp) == "/"
    assert "← 返回首页" not in resp.data.decode("utf-8"), \
        "命中 referrer 时文案应是「← 返回」而不是兜底文案"


def test_back_link_without_referrer_falls_back_to_default():
    """无 referrer（直接进入）→ 不带标记，href 走兜底默认（首页）。"""
    pid = _make_post_for_anon_tests()
    client = make_client()
    resp = client.get(f"/post/{pid}")
    assert resp.status_code == 200
    assert BACK_LINK_MARK not in resp.data, "无 referrer 时不应走 history.back()"
    assert _back_link_href(resp) == "/"
    assert "← 返回首页" in resp.data.decode("utf-8"), \
        "兜底文案应提示用户实际跳到哪"


def test_back_link_edit_page_referrer_still_ignored():
    """详情页的 referrer 是编辑页 → 仍按老规则屏蔽，走兜底（防编辑死循环）。"""
    pid = _make_post_for_anon_tests()
    client = make_client()
    resp = client.get(f"/post/{pid}", headers={"Referer": f"/post/{pid}/edit"})
    assert resp.status_code == 200
    assert BACK_LINK_MARK not in resp.data
    assert _back_link_href(resp) == "/"


def test_back_link_multi_page_chain_keeps_history_marker():
    """多级导航链（首页→帖子→用户主页→关注列表）中间层的 referrer
    是另一站内页 → 必须带标记走 history.back()，不能退回纯链接跳转。"""
    pid = _make_post_for_anon_tests()
    uid = db.get_user_by_student_no(USER_A)["id"]
    client = make_client()
    resp = client.get(f"/user/{uid}/following", headers={"Referer": f"/user/{uid}"})
    assert resp.status_code == 200
    assert BACK_LINK_MARK in resp.data, "链中间层带同站 referrer 时必须有标记"
    assert _back_link_href(resp) == f"/user/{uid}"


# ----------------------------------------------------------------------
# 3.x) AI 上下文可视范围（回归测试）
#   两个曾经的漏洞：
#   1) 全站 AI 浮窗会把「仅 @ 的人可见」的私聊评论喂进上下文 → 任何登录用户
#      都能借 AI「总结本帖」把私聊内容套出来。（AI 帖子可视范围漏洞）
#   2) 树洞贴的 current_post_comments 没带 post_id，_scrub_anonymous_from_ai_context
#      无法识别它属于匿名贴 → 投稿人的真实昵称直接进 AI 上下文。（树洞栏用户显示漏洞）
# ----------------------------------------------------------------------

def test_ai_context_excludes_private_comments():
    """AI 上下文（当前帖 + 全站检索）都不能包含「仅 @ 的人可见」的私聊评论。"""
    from app_utils.ai_client import build_ai_context

    # 依赖 test_private_comment_visibility 已在 MENTION_POST_ID 上留下一条
    # 内容为「这个事咱单聊」的私聊评论。
    secret = "这个事咱单聊"

    ctx_post, _ = build_ai_context("总结本帖", {"post_id": MENTION_POST_ID})
    assert secret not in ctx_post, \
        "私聊评论泄露进了 AI「当前帖子评论」上下文"

    ctx_search, _ = build_ai_context(secret, {})
    assert secret not in ctx_search, \
        "私聊评论泄露进了 AI 全站检索上下文"


def test_ai_context_masks_tree_hole_submitter_identity():
    """树洞贴进 AI 上下文时，投稿人的真实昵称必须被脱敏成「匿名用户」。"""
    from app_utils.ai_client import build_ai_context

    sys_uid = db.get_or_create_tree_hole_system_user()
    submitter = db.get_user_by_student_no(USER_A)
    submitter_id = submitter["id"]
    submitter_name = submitter["username"]

    th_post_id = db.create_post(
        user_id=sys_uid,
        title="（AI 脱敏测试）匿名树洞",
        content="匿名正文：我有个不愿署名的秘密。",
        tags=["匿名树洞"],
    )
    with closing(db.get_db_connection()) as conn:
        conn.execute(
            """
            INSERT INTO tree_hole_submissions
                (submitter_id, content, is_anonymous, status, post_id, reviewed_at)
            VALUES (?, ?, 1, 'approved', ?, datetime('now', 'localtime'))
            """,
            (submitter_id, "匿名正文：我有个不愿署名的秘密。", th_post_id),
        )
        conn.commit()

    db.create_comment(
        th_post_id, submitter_id,
        content="其实这条是我发的，只是不想署名。",
        posted_as_submitter=True,
    )

    try:
        ctx, _ = build_ai_context("总结本帖", {"post_id": th_post_id})
        assert submitter_name not in ctx, \
            f"树洞投稿人真实昵称 {submitter_name!r} 泄露进了 AI 上下文"
        comment_section = ctx[ctx.find("【当前帖子评论】"):]
        assert "匿名用户" in comment_section, \
            "树洞贴评论作者在 AI 上下文里应被脱敏成「匿名用户」"
    finally:
        db.delete_post(th_post_id)


def test_ai_search_tokenizes_natural_language():
    """搜索分词：自然语言整句也能命中关键词（旧实现把整句当一个 LIKE，必然 0 结果）。"""
    author_id = db.get_user_by_student_no(USER_A)["id"]
    pid = db.create_post(
        user_id=author_id,
        title="离散数学期末复习提纲",
        content="第七章 图论 重点整理",
        tags=["课程学习"],
    )
    try:
        ctx = db.get_ai_public_context(query="有没有关于离散数学复习的资料", limit=8)
        titles = [dict(p)["title"] for p in ctx["posts"]]
        assert titles and titles[0] == "离散数学期末复习提纲", \
            f"相关度排序应把最匹配的帖子排第一，titles={titles}"
        terms = db._ai_search_terms("有没有关于离散数学复习的资料")
        assert ("离散" in terms) or ("复习" in terms), f"分词结果异常：{terms}"
    finally:
        db.delete_post(pid)


def test_ai_recommend_excludes_system_and_bot():
    """推荐问谁：可询问用户列表不含系统账号(🌳 树洞君)和机器人(小浪)。"""
    db.get_or_create_tree_hole_system_user()
    db.get_or_create_bot_user()
    ctx = db.get_ai_public_context(query="", limit=12)
    unames = [dict(u)["username"] for u in ctx["users"]]
    assert "🌳 树洞君" not in unames, f"系统账号泄露进推荐：{unames}"
    assert "小浪" not in unames, f"机器人泄露进推荐：{unames}"


def test_background_crop_form_memory_limit_allows_fixed_canvas_result():
    """A 900x320 Base64 crop must not hit Flask's default 500 KB field limit."""
    assert app.config["MAX_FORM_MEMORY_SIZE"] == 2 * 1024 * 1024


# ----------------------------------------------------------------------
# 4) 入口
# ----------------------------------------------------------------------

TEST_FUNCTIONS = [
    # 注册/登录
    ("注册 → 登录 → 主页 → 退出", test_register_login_logout),
    ("注册其他三个账号", test_register_others),
    ("管理员标志仅授予 25100081-25100085", test_admin_flag_only_for_admin_sno),
    # 邀请码注册
    ("81-90 段不填邀请码 → 注册失败", test_register_admin_without_invite_fails),
    ("81-90 段错码 → 注册失败", test_register_admin_with_wrong_invite_fails),
    ("site_admin 码用在 86-90 段 → 拒绝且不消费码", test_register_admin_with_role_mismatched_invite_fails),
    ("正确邀请码 → 注册成功且 is_admin=True", test_register_admin_with_invite_succeeds_and_is_admin),
    ("已用邀请码不能再用", test_used_invite_cannot_be_reused),
    ("树洞管理员邀请码 → 注册成功且角色正确", test_register_tree_hole_admin_with_invite_succeeds),
    # 发帖、评论、回复
    ("普通用户 A 发帖", test_create_post),
    ("用户 B 评论 A 帖 → A 收到通知", test_comment_by_other_user_notifies_author),
    ("用户 A 回复 B 评论 → B 收到通知", test_reply_to_comment_notifies_comment_author),
    # 点赞
    ("B 点赞 A 帖 → A 收到通知", test_like_post),
    ("A 点赞 B 评论 → B 收到通知", test_like_comment),
    ("再点一次取消点赞", test_unlike_post_toggles),
    # 帖子编辑
    ("作者编辑帖子成功 + edited_at 写入", test_edit_post_by_author_succeeds_and_marks_edited_at),
    ("非作者编辑被拒，原帖不变", test_edit_post_by_other_user_is_rejected),
    ("管理员编辑别人的帖子被拒", test_edit_post_by_admin_is_rejected),
    ("空标题留在编辑页，原帖不变", test_edit_post_with_empty_title_keeps_original),
    ("匿名树洞贴一律不能编辑", test_edit_anonymous_post_is_rejected),
    # 举报与处理
    ("B 举报 A 帖 → 所有管理员收到 pending 通知", test_user_report_post),
    ("举报待处理通知 → 管理员处理中心", test_report_pending_notification_opens_admin_center),
    ("管理员 1 认领举报", test_admin_claim_report),
    ("举报并发认领 → 后到管理员收到审核中提示", test_other_admin_cannot_claim_report),
    ("管理员 2 抢占被拒绝", test_other_admin_cannot_resolve),
    ("管理员 1 驳回举报 → 三方通知", test_admin_resolve_reject),
    ("举报处理结果通知 → 对应页面", test_report_result_notifications_open_correct_pages),
    ("举报审核人放弃 → 其他管理员可重新认领", test_report_review_can_be_released),
    ("管理员 1 删除举报内容", test_admin_resolve_delete),
    # 树洞投稿审核通知
    ("投稿树洞 → 树洞管理员收到待审通知", test_tree_hole_submission_notifies_tree_hole_admins),
    ("树洞并发认领 → 后到管理员提示并可在释放后接手", test_tree_hole_review_claim_is_exclusive_and_can_be_released),
    ("树洞通过 → 投稿人收到帖子通知", test_tree_hole_approval_notifies_submitter),
    ("树洞驳回 → 投稿人收到我的投稿通知", test_tree_hole_rejection_notifies_submitter_and_opens_my_submissions),
    # 公告
    ("管理员发布公告", test_admin_creates_announcement),
    ("普通用户无法发布公告", test_regular_user_cannot_create_announcement),
    ("管理员置顶公告", test_admin_pin_announcement),
    ("管理员编辑+删除公告", test_admin_edit_and_delete_announcement),
    # 通知中心
    ("普通通知中心：渲染未读区 + 已读区", test_notifications_page_renders_unread_and_read_sections),
    ("点开单条通知 → 标已读 + 302 跳目标", test_open_single_notification_marks_it_read_and_redirects),
    ("按 type 标已读：只清该类别", test_mark_read_with_type_filter_only_clears_that_type),
    ("mark_one_notification_read 跨用户被拒", test_mark_one_notification_read_blocks_cross_user),
    ("全部已读 → 未读数为 0", test_mark_all_read_then_unread_is_zero),
    ("管理员通知中心可访问", test_admin_notifications_page),
    # 未登录交互模态
    ("未登录点赞 → 401 + need_login(action=like_post)", test_anonymous_like_returns_need_login),
    ("未登录评论 → 401 + need_login(action=comment) 标题含'评论'", test_anonymous_comment_returns_need_login),
    ("未登录举报 → 401 + need_login(action=report) 标题含'举报'", test_anonymous_report_returns_need_login),
    ("登录 next 跳回；恶意 next 被丢弃", test_login_next_redirect_safe),
    # 评论 @ + 私聊评论（COLLAB_NOTES §17）
    ("准备 mention 测试帖", test_mention_post_setup),
    ("@ 已存在用户 → 渲染 mention 链接 + 通知", test_mention_existing_user_creates_link_and_notification),
    ("@ 不存在用户 → 留作纯文本", test_mention_nonexistent_user_stays_plain_text),
    ("私聊评论：仅作者 / 被 @ 的人可见", test_private_comment_visibility),
    ("私聊评论：站点 admin 可见 + 提示 banner", test_private_comment_admin_sees_with_banner),
    ("私聊评论：不发楼主新评论通知", test_private_comment_skips_post_owner_notification),
    ("树洞贴禁用 @ 与私聊评论", test_tree_hole_post_rejects_mention_and_private),
    ("勾私聊但无 @ → 后端拒绝", test_private_requires_at_least_one_mention),
    ("同条评论重复 @ 同一人 → 只发 1 条通知", test_mention_same_user_twice_only_one_notification),
    ("SQLite: WAL + 批量通知 + 160 峰值混合读写", test_sqlite_wal_and_parallel_notification_writes),
    ("Homepage cards reuse loaded data", test_home_cards_reuse_list_query_data_without_per_post_queries),
    ("???????????", test_templates_use_shared_page_shells),
    # 「🌊 小浪」AI 机器人（COLLAB_NOTES §18）
    ("bot: 账号自动创建并出现在 @ 候选末尾", test_bot_user_present_in_mention_candidates),
    ("bot: 树洞贴里候选名单为空 → 不会出现", test_bot_not_in_tree_hole_candidates),
    ("bot: 评论 @小浪 → bot 自动落库一条回复", test_at_bot_triggers_reply),
    ("bot: @小浪 是同步阻塞 → 不发通知", test_at_bot_does_not_send_notification),
    ("bot: 私聊 @小浪 → 回复继承私密可见范围", test_private_at_bot_reply_inherits_private_visibility),
    ("bot: 没 @ 的普通评论 → 不触发 bot", test_normal_comment_does_not_trigger_bot),
    ("bot: 意图识别 + 评论分支上下文", test_bot_intent_and_branch_context),
    # 「← 返回」按钮多级导航防循环（COLLAB_NOTES §7.1）
    ("返回: 同站 referrer → 带 data-back-history 标记", test_back_link_same_site_referrer_gets_history_marker),
    ("返回: 无 referrer → 走兜底链接", test_back_link_without_referrer_falls_back_to_default),
    ("返回: 编辑页 referrer 仍被屏蔽（防编辑循环）", test_back_link_edit_page_referrer_still_ignored),
    ("返回: 多级导航链中间层保留 history 标记", test_back_link_multi_page_chain_keeps_history_marker),
    # AI 上下文可视范围（回归）
    ("AI 上下文不含私聊评论（当前帖 + 全站检索）", test_ai_context_excludes_private_comments),
    ("AI 上下文脱敏树洞投稿人真实昵称", test_ai_context_masks_tree_hole_submitter_identity),
    ("AI 搜索分词：自然语言整句能命中", test_ai_search_tokenizes_natural_language),
    ("AI 推荐问谁：排除系统账号与机器人", test_ai_recommend_excludes_system_and_bot),
    ("background crop form field limit covers fixed canvas output", test_background_crop_form_memory_limit_allows_fixed_canvas_result),
]


def main():
    print(f"使用临时数据库：{_tmp_db_path}\n")
    for name, fn in TEST_FUNCTIONS:
        step(name, fn)

    print("\n" + "=" * 60)
    print(f"通过：{len(PASSED)}    失败：{len(FAILED)}")
    if FAILED:
        print("\n失败明细：")
        for name, err in FAILED:
            print(f"  ❌ {name}\n      {err}")

    # 清理
    try:
        os.unlink(_tmp_db_path)
    except OSError:
        pass

    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
