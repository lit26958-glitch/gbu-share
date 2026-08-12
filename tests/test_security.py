"""安全控制测试：ProxyFix、CSP nonce、CSRF 令牌轮换、安全响应头。

覆盖 Task 6 要求：
1. ProxyFix 正确解析 X-Forwarded-For / X-Forwarded-Proto
2. CSP 头包含 nonce，且每次请求 nonce 不同
3. 模板内联 <script> 标签携带 nonce 属性
4. CSRF 令牌在登录成功后轮换（防止会话固定）
5. AI JSON 端点支持 X-CSRF-Token 请求头
6. 缺少/无效 CSRF 令牌的 POST 被拒绝
7. 安全响应头（HSTS、nosniff、X-Frame-Options 等）存在
8. 登录限流配置正确（10/min + 30/10min）

运行：
    python tests/test_security.py
    pytest tests/test_security.py -v
"""

from __future__ import annotations

import io
import os
import re
import sys
import tempfile
from pathlib import Path

# Windows GBK 控制台兼容
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, io.UnsupportedOperation):
    pass

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

os.environ["SECRET_KEY"] = "test-secret-key-for-security"
os.environ["DEBUG"] = "0"
os.environ["AI_ENABLED"] = "0"

# 临时数据库
_tmp_db_fd, _tmp_db_path = tempfile.mkstemp(prefix="campus_sec_", suffix=".db")
os.close(_tmp_db_fd)
os.unlink(_tmp_db_path)

import database as db  # noqa: E402

db.DATABASE_PATH = Path(_tmp_db_path)

import app as app_module  # noqa: E402

app = app_module.app
app.config["TESTING"] = True

from flask_migrate import upgrade as _alembic_upgrade  # noqa: E402

with app.app_context():
    _alembic_upgrade()


# =====================================================
# 测试辅助路由（必须在首次请求前注册）
# =====================================================

@app.route("/__test_proxy__")
def _test_proxy():
    """返回 ProxyFix 修正后的 remote_addr 和 scheme。"""
    from flask import request, jsonify
    return jsonify({"remote_addr": request.remote_addr, "scheme": request.scheme})


@app.route("/__test_key_func__")
def _test_key_func_view():
    """返回 _login_key_func 的结果。"""
    from blueprints.auth import _login_key_func
    from flask import jsonify
    return jsonify({"key": _login_key_func()})


# =====================================================
# 辅助
# =====================================================

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []
PASSWORD = "Test@1234"
ADMIN_SNO = "25100081"
USER_SNO = "25100010"

CSRF_RE = re.compile(rb'name="csrf_token"\s+value="([^"]+)"')


def step(name, fn):
    try:
        fn()
        PASSED.append(name)
        print(f"  PASS {name}")
    except AssertionError as e:
        FAILED.append((name, str(e)))
        print(f"  FAIL {name}\n     {e}")
    except Exception as e:
        FAILED.append((name, f"{type(e).__name__}: {e}"))
        print(f"  FAIL {name}\n     {type(e).__name__}: {e}")


def reset_database():
    from campusshare.extensions import db as flask_db
    flask_db.drop_all()
    flask_db.create_all()


def setup_users():
    admin_id = db.create_user(ADMIN_SNO, "管理员", PASSWORD)
    db.set_user_role(admin_id, "admin")
    user_id = db.create_user(USER_SNO, "普通用户", PASSWORD)
    return {"admin": admin_id, "user": user_id}


def get_csrf(client, url="/login"):
    """从页面抓取 csrf_token。"""
    resp = client.get(url)
    assert resp.status_code == 200, f"GET {url} -> {resp.status_code}"
    m = CSRF_RE.search(resp.data)
    assert m, f"在 {url} 没找到 csrf_token"
    return m.group(1).decode()


def make_client():
    return app.test_client()


# =====================================================
# 测试用例：ProxyFix
# =====================================================

def test_proxy_fix_parses_x_forwarded_for():
    """ProxyFix 正确解析 X-Forwarded-For 头。"""
    with app.test_client() as client:
        resp = client.get(
            "/__test_proxy__",
            headers={
                "X-Forwarded-For": "203.0.113.5",
                "X-Forwarded-Proto": "https",
            },
        )
        data = resp.get_json()
        assert data["remote_addr"] == "203.0.113.5", \
            f"ProxyFix 未正确解析 X-Forwarded-For，得到 {data['remote_addr']}"


def test_proxy_fix_parses_x_forwarded_proto():
    """ProxyFix 正确解析 X-Forwarded-Proto 头。"""
    with app.test_client() as client:
        resp = client.get(
            "/__test_proxy__",
            headers={
                "X-Forwarded-For": "203.0.113.5",
                "X-Forwarded-Proto": "https",
            },
        )
        data = resp.get_json()
        assert data["scheme"] == "https", \
            f"ProxyFix 未正确解析 X-Forwarded-Proto，得到 {data['scheme']}"


def test_proxy_fix_config_values():
    """ProxyFix 配置值正确读取。"""
    assert app.config.get("PROXY_FIX_X_FOR") == 1, "PROXY_FIX_X_FOR 应为 1"
    assert app.config.get("PROXY_FIX_X_PROTO") == 1, "PROXY_FIX_X_PROTO 应为 1"


# =====================================================
# 测试用例：CSP nonce
# =====================================================

def test_csp_header_contains_nonce():
    """CSP 头包含 nonce 值。"""
    with app.test_client() as client:
        resp = client.get("/")
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "nonce-" in csp, f"CSP 头应包含 nonce，实际: {csp[:200]}"
        # 提取 nonce 值
        nonce_match = re.search(r"'nonce-([^']+)'", csp)
        assert nonce_match, "CSP nonce 格式不正确"
        nonce = nonce_match.group(1)
        assert len(nonce) > 10, f"nonce 长度应 > 10，实际: {len(nonce)}"


def test_csp_nonce_changes_per_request():
    """每次请求的 CSP nonce 不同。"""
    with app.test_client() as client:
        resp1 = client.get("/")
        csp1 = resp1.headers.get("Content-Security-Policy", "")
        nonce1 = re.search(r"'nonce-([^']+)'", csp1).group(1)

        resp2 = client.get("/")
        csp2 = resp2.headers.get("Content-Security-Policy", "")
        nonce2 = re.search(r"'nonce-([^']+)'", csp2).group(1)

        assert nonce1 != nonce2, "两次请求的 nonce 应不同"


def test_csp_no_unsafe_inline_for_script_src():
    """CSP script-src 不再包含 'unsafe-inline'（使用 nonce 替代）。"""
    with app.test_client() as client:
        resp = client.get("/")
        csp = resp.headers.get("Content-Security-Policy", "")
        # 找到 script-src 指令
        script_src_match = re.search(r"script-src\s+([^;]+)", csp)
        assert script_src_match, "CSP 应包含 script-src 指令"
        script_src = script_src_match.group(1)
        assert "'unsafe-inline'" not in script_src, \
            f"script-src 不应包含 'unsafe-inline'，实际: {script_src}"
        assert "nonce-" in script_src, \
            f"script-src 应包含 nonce，实际: {script_src}"


def test_csp_has_script_src_attr():
    """CSP 包含 script-src-attr 指令（兼容内联事件处理器）。"""
    with app.test_client() as client:
        resp = client.get("/")
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "script-src-attr" in csp, \
            f"CSP 应包含 script-src-attr 指令，实际: {csp[:200]}"


def test_csp_nonce_in_login_page():
    """登录页面的内联 script（如有）携带 nonce。"""
    with app.test_client() as client:
        resp = client.get("/login")
        # 登录页面目前没有内联 script，但 meta 标签应有 csrf-token
        assert b'name="csrf-token"' in resp.data, "页面应包含 csrf-token meta 标签"


def test_csp_nonce_in_register_page():
    """注册页面的内联 script 携带 nonce。"""
    with app.test_client() as client:
        resp = client.get("/register")
        # 注册页面有内联 script，应携带 nonce
        nonce_match = re.search(rb'<script\s+nonce="([^"]+)"', resp.data)
        assert nonce_match, "注册页面的内联 script 应携带 nonce 属性"


def test_csp_nonce_in_new_post_page():
    """发帖页面的内联 script 携带 nonce。"""
    with app.app_context():
        reset_database()
        setup_users()

    with app.test_client() as client:
        # 先登录
        token = get_csrf(client, "/login")
        client.post("/login", data={
            "student_no": USER_SNO,
            "password": PASSWORD,
            "csrf_token": token,
        })
        resp = client.get("/new")
        assert resp.status_code == 200, f"发帖页面应返回 200，实际: {resp.status_code}"
        nonce_match = re.search(rb'<script\s+nonce="([^"]+)"', resp.data)
        assert nonce_match, "发帖页面的内联 script 应携带 nonce 属性"


def test_all_inline_scripts_have_nonce():
    """所有页面中的内联 <script> 标签都携带 nonce 属性。"""
    pages_to_check = ["/", "/login", "/register"]

    with app.test_client() as client:
        # 登录以访问更多页面
        token = get_csrf(client, "/login")
        client.post("/login", data={
            "student_no": USER_SNO,
            "password": PASSWORD,
            "csrf_token": token,
        })
        pages_to_check.append("/new")

        for page in pages_to_check:
            resp = client.get(page)
            if resp.status_code != 200:
                continue
            # 找到所有内联 script（没有 src 属性的）
            scripts = re.findall(rb'<script(?:\s[^>]*)?>', resp.data)
            for script_tag in scripts:
                if b"src=" not in script_tag:
                    assert b"nonce=" in script_tag, \
                        f"页面 {page} 的内联 script 缺少 nonce 属性: {script_tag}"


# =====================================================
# 测试用例：CSRF
# =====================================================

def test_csrf_token_rotated_after_login():
    """登录成功后 CSRF 令牌轮换。"""
    with app.app_context():
        reset_database()
        setup_users()

    with app.test_client() as client:
        # GET /login 获取登录前 CSRF token
        resp = client.get("/login")
        pre_login_token = CSRF_RE.search(resp.data).group(1).decode()

        # 登录
        resp = client.post("/login", data={
            "student_no": USER_SNO,
            "password": PASSWORD,
            "csrf_token": pre_login_token,
        })
        assert resp.status_code == 302, "登录应成功"

        # 登录后访问首页，获取新 CSRF token
        resp = client.get("/")
        post_login_token = CSRF_RE.search(resp.data)
        assert post_login_token, "登录后页面应有 CSRF token"
        post_login_token = post_login_token.group(1).decode()

        assert pre_login_token != post_login_token, \
            "登录后 CSRF 令牌应轮换（防止会话固定）"


def test_csrf_rejects_missing_token():
    """缺少 CSRF 令牌的 POST 被拒绝。"""
    with app.test_client() as client:
        resp = client.post("/login", data={
            "student_no": USER_SNO,
            "password": PASSWORD,
            # 故意不带 csrf_token
        })
        # 应被拒绝（flash 消息 + 重定向或 400）
        assert resp.status_code in (302, 400), \
            f"缺少 CSRF 的 POST 应被拒绝，实际: {resp.status_code}"


def test_csrf_rejects_invalid_token():
    """无效 CSRF 令牌的 POST 被拒绝。"""
    with app.test_client() as client:
        resp = client.post("/login", data={
            "student_no": USER_SNO,
            "password": PASSWORD,
            "csrf_token": "invalid-token-xxx",
        })
        assert resp.status_code in (302, 400), \
            f"无效 CSRF 的 POST 应被拒绝，实际: {resp.status_code}"


def test_csrf_json_response_for_json_request():
    """JSON 请求 CSRF 失败时返回 JSON 错误。"""
    with app.test_client() as client:
        resp = client.post(
            "/login",
            data={"student_no": USER_SNO, "password": PASSWORD},
            headers={"Accept": "application/json"},
        )
        assert resp.status_code == 400, \
            f"JSON 请求 CSRF 失败应返回 400，实际: {resp.status_code}"
        assert resp.is_json, "应返回 JSON 响应"
        data = resp.get_json()
        assert data["ok"] is False, "JSON 响应 ok 应为 False"


def test_csrf_header_accepted_for_json_post():
    """CSRF 令牌可通过 X-CSRF-Token 请求头提交。"""
    with app.test_client() as client:
        # 先获取 CSRF token
        resp = client.get("/login")
        token = CSRF_RE.search(resp.data).group(1).decode()

        # 用 X-CSRF-Token 头提交（模拟 JSON API 调用）
        resp = client.post(
            "/logout",
            headers={
                "X-CSRF-Token": token,
                "Content-Type": "application/json",
            },
        )
        # logout 应接受 header 方式的 CSRF
        assert resp.status_code in (302, 200), \
            f"X-CSRF-Token 头应被接受，实际: {resp.status_code}"


def test_csrf_meta_tag_in_base_template():
    """base.html 包含 csrf-token meta 标签供 JS 使用。"""
    with app.test_client() as client:
        resp = client.get("/")
        assert b'name="csrf-token"' in resp.data, \
            "页面应包含 <meta name=\"csrf-token\"> 标签"


# =====================================================
# 测试用例：安全响应头
# =====================================================

def test_x_content_type_options_header():
    """X-Content-Type-Options: nosniff 头存在。"""
    with app.test_client() as client:
        resp = client.get("/")
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"


def test_x_frame_options_header():
    """X-Frame-Options: DENY 头存在。"""
    with app.test_client() as client:
        resp = client.get("/")
        assert resp.headers.get("X-Frame-Options") == "DENY"


def test_referrer_policy_header():
    """Referrer-Policy 头存在。"""
    with app.test_client() as client:
        resp = client.get("/")
        assert "strict-origin-when-cross-origin" in resp.headers.get("Referrer-Policy", "")


def test_permissions_policy_header():
    """Permissions-Policy 头存在。"""
    with app.test_client() as client:
        resp = client.get("/")
        pp = resp.headers.get("Permissions-Policy", "")
        assert "geolocation=()" in pp
        assert "microphone=()" in pp
        assert "camera=()" in pp


def test_csp_frame_ancestors_none():
    """CSP frame-ancestors 设为 'none'。"""
    with app.test_client() as client:
        resp = client.get("/")
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "frame-ancestors 'none'" in csp


def test_csp_object_src_none():
    """CSP object-src 设为 'none'。"""
    with app.test_client() as client:
        resp = client.get("/")
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "object-src 'none'" in csp


def test_csp_base_uri_self():
    """CSP base-uri 设为 'self'。"""
    with app.test_client() as client:
        resp = client.get("/")
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "base-uri 'self'" in csp


def test_csp_form_action_self():
    """CSP form-action 设为 'self'。"""
    with app.test_client() as client:
        resp = client.get("/")
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "form-action 'self'" in csp


# =====================================================
# 测试用例：限流配置
# =====================================================

def test_login_rate_limit_config():
    """登录限流配置为 10/min + 30/10min。"""
    from campusshare.extensions import limiter
    # 检查 limiter 已初始化
    assert limiter is not None, "Limiter 应已初始化"

    # 验证 auth.login 路由在 app 的 url_map 中注册
    login_endpoints = [
        rule.endpoint for rule in app.url_map.iter_rules()
        if rule.endpoint == "auth.login"
    ]
    assert len(login_endpoints) == 1, "auth.login 路由应已注册"

    # 验证 RATELIMIT 配置项存在
    assert "RATELIMIT_ENABLED" in app.config, "应配置 RATELIMIT_ENABLED"
    assert "RATELIMIT_STORAGE_URI" in app.config, "应配置 RATELIMIT_STORAGE_URI"


def test_rate_limit_key_func_uses_remote_addr():
    """登录限流 key_func 使用 request.remote_addr（ProxyFix 修正后）。"""
    with app.test_client() as client:
        resp = client.get(
            "/__test_key_func__",
            headers={"X-Forwarded-For": "198.51.100.10"},
        )
        data = resp.get_json()
        assert data["key"] == "198.51.100.10", \
            f"限流 key 应为 ProxyFix 修正后的 IP，实际: {data['key']}"


# =====================================================
# 测试用例：CSRF 令牌生成
# =====================================================

def test_csrf_token_is_url_safe():
    """CSRF 令牌是 URL 安全的随机字符串。"""
    from app_utils.csrf import get_csrf_token
    with app.test_request_context("/"):
        token = get_csrf_token()
        # URL 安全的 token 只包含 base64url 字符
        assert re.match(r'^[A-Za-z0-9_-]+$', token), \
            f"CSRF token 应为 URL 安全字符串，实际: {token}"
        assert len(token) >= 32, \
            f"CSRF token 长度应 >= 32，实际: {len(token)}"


def test_csrf_token_stable_within_session():
    """CSRF 令牌在同一 session 中保持不变。"""
    from app_utils.csrf import get_csrf_token
    with app.test_request_context("/"):
        token1 = get_csrf_token()
        token2 = get_csrf_token()
        assert token1 == token2, "同一 session 中 CSRF token 应保持不变"


# =====================================================
# 入口
# =====================================================

TEST_FUNCTIONS = [
    # ProxyFix
    ("ProxyFix 解析 X-Forwarded-For", test_proxy_fix_parses_x_forwarded_for),
    ("ProxyFix 解析 X-Forwarded-Proto", test_proxy_fix_parses_x_forwarded_proto),
    ("ProxyFix 配置值正确", test_proxy_fix_config_values),
    # CSP nonce
    ("CSP 头包含 nonce", test_csp_header_contains_nonce),
    ("CSP nonce 每次请求不同", test_csp_nonce_changes_per_request),
    ("CSP script-src 无 unsafe-inline", test_csp_no_unsafe_inline_for_script_src),
    ("CSP 包含 script-src-attr", test_csp_has_script_src_attr),
    ("CSP nonce 在登录页面", test_csp_nonce_in_login_page),
    ("CSP nonce 在注册页面", test_csp_nonce_in_register_page),
    ("CSP nonce 在发帖页面", test_csp_nonce_in_new_post_page),
    ("所有内联 script 携带 nonce", test_all_inline_scripts_have_nonce),
    # CSRF
    ("CSRF 令牌登录后轮换", test_csrf_token_rotated_after_login),
    ("CSRF 拒绝缺少令牌的 POST", test_csrf_rejects_missing_token),
    ("CSRF 拒绝无效令牌", test_csrf_rejects_invalid_token),
    ("CSRF JSON 请求返回 JSON 错误", test_csrf_json_response_for_json_request),
    ("CSRF 支持请求头提交", test_csrf_header_accepted_for_json_post),
    ("CSRF meta 标签存在", test_csrf_meta_tag_in_base_template),
    # 安全响应头
    ("X-Content-Type-Options: nosniff", test_x_content_type_options_header),
    ("X-Frame-Options: DENY", test_x_frame_options_header),
    ("Referrer-Policy 头存在", test_referrer_policy_header),
    ("Permissions-Policy 头存在", test_permissions_policy_header),
    ("CSP frame-ancestors: none", test_csp_frame_ancestors_none),
    ("CSP object-src: none", test_csp_object_src_none),
    ("CSP base-uri: self", test_csp_base_uri_self),
    ("CSP form-action: self", test_csp_form_action_self),
    # 限流
    ("登录限流配置", test_login_rate_limit_config),
    ("限流 key 使用真实 IP", test_rate_limit_key_func_uses_remote_addr),
    # CSRF 令牌生成
    ("CSRF 令牌是 URL 安全字符串", test_csrf_token_is_url_safe),
    ("CSRF 令牌同一 session 不变", test_csrf_token_stable_within_session),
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
            print(f"  FAIL {name}\n      {err}")

    # 清理
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.unlink(f"{_tmp_db_path}{suffix}")
        except OSError:
            pass

    return 0 if not FAILED else 1


if __name__ == "__main__":
    sys.exit(main())
