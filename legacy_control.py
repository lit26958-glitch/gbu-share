# --- 项目说明 ---
# 校园分享平台 CampusShare 的控制层代码。
# 本文件负责三件事：
#   1. 接收用户在浏览器中的操作（如填写注册表单、点击发帖按钮等），
#      对用户输入的内容进行合法性检查，检查通过后交给数据库层保存。
#   2. 管理用户的登录状态：用户登录成功后，服务器会记住他是谁，
#      这样后续发帖、评论、点赞等操作就不需要反复输入账号密码。
#   3. 把数据库中的数据组装好后传给前端页面，让前端展示帖子列表、
#      评论内容、点赞数量等信息。
#
# 本文件同时支持两种访问模式：
#   - 网页模式：普通用户在浏览器中访问 / /login /register /new /logout，
#     每个路径对应一个完整的网页页面。
#   - 数据接口模式：前端页面中的动态操作（如不刷新页面就点赞），
#     可以调用 /api/ 开头的地址，直接获取或提交数据，
#     服务器返回结构化的结果而不是网页。
#
# 依赖：pip install flask werkzeug
# 启动：python control.py  然后浏览器打开 http://localhost:5000
#
# ========== 待前端队友(xiaozexi)配合的事项 ==========
#
# 【A】所有页面左侧栏 — 登录后添加「我的主页」导航链接
#   后端已提供：所有模板均可通过 session.get('user_id') 获取当前登录用户的 id。
#   需要你在每个页面的 .user-card 区域（登录状态下）加一个链接：
#     <a href="/user/{{ session.get('user_id') }}">我的主页</a>
#   涉及文件：index.html / post_detail.html / announcement_list.html
#            announcement_detail.html / announcement_form.html / new_post.html
#   user_profile.html 特殊处理：访问自己主页时不显示，访问别人主页时显示「我的主页」。
#
# 【B】用户个人主页(user_profile.html) — 头像/背景图上传
#   后端路由：POST /user/media  接收 avatar 和 background_image 两个 file 字段。
#   需要你在 「session.user_id == user.id」 分支中添加上传表单：
#     <form method="POST" action="/user/media" enctype="multipart/form-data">
#       <input type="file" name="avatar" accept="image/*">
#       <input type="file" name="background_image" accept="image/*">
#       <button type="submit">上传</button>
#     </form>
#   支持 jpg/jpeg/png/gif/webp，单张不超过 5MB。
#   文件自动保存到 static/uploads/avatars/ 和 static/uploads/backgrounds/。
#   上传成功后 session["avatar"] 自动更新，刷新页面即可看到新头像。
#
# 【C】用户个人主页(user_profile.html) — 点击头像触发文件选择
#   后端已提供用户头像路径 user.avatar。
#   需要你把头像 <img> 包在 <label for="avatar-upload"> 中，
#   配合一个 display:none 的 <input type="file" id="avatar-upload" name="avatar" onchange="this.form.submit()"> 实现点击头像即选文件即上传。
#
# 【D】帖子卡片整块可点击进入详情页
#   后端提供的帖子链接为 /post/<post_id>。
#   需要你把 forum-post 做成整块可点击（加 onclick="location.href='/post/...'" 或包在 <a> 中）。
#   卡片内部的子链接（作者名等）需要 stopPropagation 阻止冒泡。
#   涉及：index.html 和 user_profile.html 的帖子列表区域。
#
# 【E】帖子详情页 — 非管理员也能删除自己的帖子
#   后端已支持：作者或管理员均可删除（路由 POST /post/<id>/delete 已修改）。
#   需要你在 post_detail.html 的删除按钮条件中改为：
#     {% if current_user_admin or session.get('user_id') == post.user_id %}
#   同时首页 index.html 的帖子列表中也需要同样的条件。
#
# 【F】关注列表 & 粉丝列表 — 新建页面
#   后端路由已就绪：
#     GET /user/<user_id>/following   →  返回 following_users 列表
#     GET /user/<user_id>/followers   →  返回 follower_users 列表
#   每条用户数据包含：id, username, avatar, signature
#   同时在 user_profile.html 的统计行添加可点击链接：
#     关注 {{ user.following_count }}  →  href="/user/{{ user.id }}/following"
#     粉丝 {{ user.fan_count }}       →  href="/user/{{ user.id }}/followers"
#   需要你创建新模板：follow_list.html，展示关注/粉丝的用户卡片列表。
#   后端传给模板的变量：
#     - title: 页面标题（如 "xxx 关注的人" 或 "xxx 的粉丝"）
#     - users: 用户列表，每项 {id, username, avatar, signature}
#     - current_user_admin: 当前用户是否是管理员
#
# ========== 待前端队友配合事项结束 ==========

import json
import time
import re
import random
import uuid
from functools import wraps
from datetime import datetime, timedelta
from pathlib import Path

try:
    import jieba
    _jieba_loaded = True
    print("[控制层] jieba 分词已加载，搜索支持智能分词匹配")
except ImportError:
    _jieba_loaded = False
    print("[控制层] jieba 未安装，搜索使用子串匹配模式")

# --- 依赖库导入 ---
# 检查服务器运行所必需的第三方软件包是否已安装。
# 如果缺少某个包，启动时会在屏幕上显示具体的安装命令，而不是直接崩溃闪退。
try:
    from flask import (Flask, request, jsonify, g, render_template,
                       redirect, url_for, session, flash)
except ImportError:
    print("=" * 60)
    print(" 请先安装 Flask：pip install flask")
    print("=" * 60)
    raise

# 密码安全处理工具：注册时把用户输入的明文密码做不可逆的加密处理再存储，
# 登录时把用户输入的密码用同样方式处理后再与数据库中存的比对。
# 这样即使数据库文件泄露，攻击者也看不到用户的原始密码。
try:
    from werkzeug.security import generate_password_hash, check_password_hash
    from werkzeug.utils import secure_filename
except ImportError:
    print("=" * 60)
    print(" 请先安装 Werkzeug：pip install werkzeug")
    print("=" * 60)
    raise

# 加载数据库同学编写的数据库操作文件。这个文件提供了用户注册、
# 登录校验、帖子增删查等基础功能。首次运行时会自动创建数据库文件。
try:
    import database as db
    db.init_db_if_needed()
    print("[控制层] 数据库模块加载完成")
except ImportError:
    print("=" * 60)
    print(" 未找到 database.py！请确认它与 control.py 在同一目录")
    print("=" * 60)
    raise

# --- 启动服务器 ---
# 启动一个 Web 服务器实例，配置前端网页文件夹和静态资源文件夹（CSS、图片等）。
# 设置一个密钥用于加密用户的登录状态信息，防止被篡改。
# 同时开启中文支持，确保返回的中文内容不会变成乱码。
app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = "campus_share_secret_key_2024"
app.config["JSON_AS_ASCII"] = False

# 不当言论内容哈希表：管理员删除的帖子内容会被记录在这里，
# 用户不能发布与这些内容相同的新帖子（即使草稿也不允许）。
# 哈希用简单的取模方式，防止内容完全一致就能匹配。
BANNED_CONTENT_SIGNATURES = set()

def ban_content_signature(title, content):
    sig = str(hash(title.strip() + "||" + content.strip()))
    BANNED_CONTENT_SIGNATURES.add(sig)

def is_content_banned(title, content):
    sig = str(hash(title.strip() + "||" + content.strip()))
    return sig in BANNED_CONTENT_SIGNATURES

BASE_DIR = Path(__file__).resolve().parent
POST_IMAGE_UPLOAD_DIR = BASE_DIR / "static" / "uploads" / "posts"
POST_IMAGE_STATIC_PREFIX = "uploads/posts"
USER_AVATAR_UPLOAD_DIR = BASE_DIR / "static" / "uploads" / "avatars"
USER_BACKGROUND_UPLOAD_DIR = BASE_DIR / "static" / "uploads" / "backgrounds"
USER_AVATAR_STATIC_PREFIX = "uploads/avatars"
USER_BACKGROUND_STATIC_PREFIX = "uploads/backgrounds"
DEFAULT_AVATAR_PATH = "avatars/default.png"
ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp"}
MAX_POST_IMAGES = 3
MAX_IMAGE_SIZE_BYTES = 5 * 1024 * 1024

POST_IMAGE_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
USER_AVATAR_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
USER_BACKGROUND_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# --- 统一的数据返回格式 ---
# 功能描述：
#   所有数据接口返回的结果都通过这个处理，保证数据结构统一，前端解析方便。
#   每次返回都包含三部分信息：
#     - 结果代码：用数字快速表示本次操作的情况。200 表示操作成功，
#       400 表示用户输入有问题（如没填密码），401 表示需要先登录，
#       403 表示没有操作权限，404 表示要查的内容不存在，
#       500 表示服务器内部出了问题。
#     - 提示文字：用人类能看懂的话描述本次结果，如"注册成功"、
#       "密码不能为空"等，前端可以直接展示给用户看。
#     - 业务数据：接口实际要返回的内容，比如用户信息、帖子列表等。
#       如果没有要返回的数据则为空。
def make_response(code=200, message="success", data=None):
    return jsonify({"code": code, "message": message, "data": data}), code

# --- 数据库查询结果的格式转换 ---
# 功能描述：
#   数据库同学写的底层操作返回的是数据库专用的记录格式，这种格式
#   不能直接发送给前端。这里做两步转换：
#     - 单条记录转成普通的键值对（类似名片信息）。
#     - 多条记录转成键值对组成的列表（类似一叠名片）。
#   如果查询结果是空的（没找到数据），返回空而不是报错。
def row_to_dict(row):
    if row is None:
        return None
    return dict(row)

def rows_to_list(rows):
    return [dict(r) for r in rows]

# --- 获取当前时间 ---
# 功能描述：
#   返回当下的日期和时间，格式为"年-月-日 时:分:秒"。
#   发帖、评论、点赞等操作都会用这个时间作为记录的创建时间。
def now_timestamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def relative_time(timestamp_str):
    if not timestamp_str:
        return ""
    try:
        t = datetime.strptime(timestamp_str, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return timestamp_str
    delta = datetime.now() - t
    seconds = delta.total_seconds()
    if seconds < 0:
        return "刚刚"
    if seconds < 60:
        return "刚刚"
    minutes = seconds // 60
    if minutes < 60:
        return f"{int(minutes)}分钟前"
    hours = minutes // 60
    if hours < 24:
        return f"{int(hours)}小时前"
    days = hours // 24
    if days < 15:
        if days < 7:
            return f"{int(days)}天前"
        weeks = days // 7
        return f"{int(weeks)}周前"
    return t.strftime("%Y年%m月%d日")

try:
    from markdown_it import MarkdownIt
    _md = MarkdownIt()
    def render_markdown(text):
        if not text:
            return ""
        return _md.render(text)
    print("[控制层] Markdown 渲染已启用")
except ImportError:
    def render_markdown(text):
        if not text:
            return ""
        text = str(text)
        paragraphs = text.split("\n")
        result = []
        for p in paragraphs:
            p = p.strip()
            if p:
                result.append(f"<p>{p}</p>")
        return "\n".join(result) if result else text
    print("[控制层] Markdown 库未安装，使用纯文本模式")

app.add_template_filter(relative_time, "relative_time")
app.add_template_filter(render_markdown, "render_markdown")

POST_TAGS = ["学习讨论", "生活交流", "失物招领", "游戏开黑", "吐槽专区"]
MAX_POST_TAGS = 3


def normalize_post_tags(tags):
    valid_tags = []
    for tag in tags:
        tag = str(tag).strip()
        if tag in POST_TAGS and tag not in valid_tags:
            valid_tags.append(tag)
    return valid_tags[:MAX_POST_TAGS]


def split_post_tags(tag_text):
    if not tag_text:
        return []
    return [tag.strip() for tag in str(tag_text).split("、") if tag.strip()]


app.add_template_filter(split_post_tags, "split_post_tags")


def split_post_images(images_text):
    if not images_text:
        return []
    if isinstance(images_text, list):
        images = images_text
    else:
        try:
            images = json.loads(str(images_text))
        except json.JSONDecodeError:
            images = []
    return [str(image).strip() for image in images if str(image).strip()][:MAX_POST_IMAGES]


def normalize_post_images(images):
    if images is None:
        return []
    if isinstance(images, str):
        images = [images]
    if not isinstance(images, list):
        raise ValueError("images 必须是字符串列表")
    image_paths = [str(image).strip() for image in images if str(image).strip()]
    if len(image_paths) > MAX_POST_IMAGES:
        raise ValueError(f"图片最多上传 {MAX_POST_IMAGES} 张")
    return image_paths


def is_allowed_image_filename(filename):
    ext = Path(filename).suffix.lower().lstrip(".")
    return ext in ALLOWED_IMAGE_EXTENSIONS


def normalize_avatar_path(avatar):
    avatar = str(avatar or "").strip()
    if not avatar:
        return DEFAULT_AVATAR_PATH
    if avatar.startswith("avatars/") or avatar.startswith("uploads/avatars/"):
        return avatar
    return f"avatars/{avatar}"


def normalize_background_path(background_image):
    background_image = str(background_image or "").strip()
    if not background_image:
        return ""
    if background_image.startswith("uploads/backgrounds/"):
        return background_image
    return background_image


def get_user_avatar_path(user_id):
    user = row_to_dict(db.get_user_by_id(user_id))
    if user and user.get("avatar"):
        return normalize_avatar_path(user.get("avatar"))
    extra_avatar = _ext.get_user_extra(user_id).get("avatar", "") if "_ext" in globals() else ""
    return normalize_avatar_path(extra_avatar)


def get_user_background_path(user_id):
    user = row_to_dict(db.get_user_by_id(user_id))
    if user and user.get("background_image"):
        return normalize_background_path(user.get("background_image"))
    return ""


def save_single_image(file, upload_dir, static_prefix):
    if not file or not file.filename:
        return ""
    original_filename = secure_filename(file.filename)
    if not original_filename or not is_allowed_image_filename(file.filename):
        raise ValueError("图片只支持 jpg、jpeg、png、gif、webp 格式")

    file.stream.seek(0, 2)
    file_size = file.stream.tell()
    file.stream.seek(0)
    if file_size > MAX_IMAGE_SIZE_BYTES:
        raise ValueError("单张图片不能超过 5MB")

    ext = Path(file.filename).suffix.lower()
    unique_name = secure_filename(
        f"{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:8]}{ext}"
    )
    save_path = upload_dir / unique_name
    file.save(save_path)
    return f"{static_prefix}/{unique_name}"


def save_post_images(files):
    selected_files = [file for file in files if file and file.filename]
    if len(selected_files) > MAX_POST_IMAGES:
        raise ValueError(f"图片最多上传 {MAX_POST_IMAGES} 张")

    image_paths = []
    for file in selected_files:
        original_filename = secure_filename(file.filename)
        if not is_allowed_image_filename(file.filename):
            raise ValueError("图片只支持 jpg、jpeg、png、gif、webp 格式")

        file.stream.seek(0, 2)
        file_size = file.stream.tell()
        file.stream.seek(0)
        if file_size > MAX_IMAGE_SIZE_BYTES:
            raise ValueError("单张图片不能超过 5MB")

        ext = Path(file.filename).suffix.lower()
        unique_name = f"{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:8]}{ext}"
        unique_name = secure_filename(unique_name)
        if not original_filename:
            unique_name = f"{uuid.uuid4().hex}{ext}"

        save_path = POST_IMAGE_UPLOAD_DIR / unique_name
        file.save(save_path)
        image_paths.append(f"{POST_IMAGE_STATIC_PREFIX}/{unique_name}")

    return image_paths


app.add_template_filter(split_post_images, "split_post_images")


def safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_post_time(timestamp_str):
    try:
        return datetime.strptime(str(timestamp_str), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def build_post_stats(post):
    post_id = str(post["id"])
    view_count = safe_int(post.get("view_count"))
    comment_count = _ext.get_comments(post_id)["total"]
    like_count = _ext.get_like_count("post", post_id)
    heat_score = view_count * 0.2 + comment_count * 0.3 + like_count * 0.5
    return {
        "view_count": view_count,
        "comment_count": comment_count,
        "like_count": like_count,
        "heat_score": heat_score,
    }


def build_recommendations(posts):
    now = datetime.now()

    def recent_top(days):
        start_time = now - timedelta(days=days)
        candidates = []
        for post in posts:
            created_at = parse_post_time(post.get("created_at", ""))
            if created_at is None or created_at < start_time:
                continue
            item = dict(post)
            item.update(build_post_stats(post))
            item["created_time"] = created_at
            candidates.append(item)
        candidates.sort(
            key=lambda p: (p["heat_score"], p.get("created_time"), p.get("id", 0)),
            reverse=True,
        )
        return candidates[:10]

    weekly_top = recent_top(7)
    daily_top = recent_top(1)
    recommendations = []

    weekly_pick = random.sample(weekly_top, min(1, len(weekly_top)))
    for item in weekly_pick:
        item["recommend_label"] = "本周热帖"
        recommendations.append(item)

    used_ids = {item["id"] for item in recommendations}
    daily_pool = [item for item in daily_top if item["id"] not in used_ids]
    daily_pick = random.sample(daily_pool, min(2, len(daily_pool)))
    for item in daily_pick:
        item["recommend_label"] = "今日热帖"
        recommendations.append(item)

    return recommendations


def tokenize(text):
    text = re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9]", " ", text.lower())
    if _jieba_loaded:
        return set(jieba.cut_for_search(text))
    tokens = set()
    for t in text.split():
        t = t.strip()
        if t:
            tokens.add(t)
            for i in range(1, len(t)):
                tokens.add(t[:i])
    return tokens

def keyword_match(text, query):
    if not query:
        return False
    post_tokens = tokenize(text)
    query_tokens = tokenize(query)
    return bool(query_tokens & post_tokens)

# --- 必填信息检查 ---
# 功能描述：
#   接收一份用户提交的内容（如注册表单填写的数据），以及一份"必须填写"的
#   信息清单。逐项检查清单中的每一项是否都填了且内容不为空。
#   如果全部填了，返回"通过"信号；如果有缺失，返回缺失的是哪些项目。
#   例如用户注册时忘了填密码，这个检查会返回"密码这一项缺失"的信息，
#   后续就可以生成"密码不能为空"的提示发给用户。
def require_fields(data, *fields):
    missing = [f for f in fields if not data.get(f)]
    return missing if missing else None

# ===================================================================
# --- 用户登录状态管理 ---
# 功能描述：
#   这个平台支持两种不同的登录记忆方式，两种方式可以同时存在：
#
#   1. 网页记忆方式（在浏览器中登录的用户使用）：
#      用户在登录页面输入学号和密码并登录成功后，服务器端会记住
#      "当前这个人是谁"。之后用户在这个浏览器中访问任何需要登录
#      才能操作的页面（如发帖页面），服务器会自动识别他的身份，
#      不需要他再次输入密码。用户点击"退出登录"后，这个记忆被清除，
#      用户回到未登录状态。这种记忆保存在服务器上，由密钥加密保护。
#
#   - 凭证记忆方式（程序调用接口时使用）：
#      外部程序通过登录接口传入学号和密码登录成功后，服务器会生成
#      一个随机的登录凭证（一串 32 位字符）并返回给调用者。
#      之后调用者每次请求数据接口时，都需要在请求中附带这个凭证。
#      服务器收到请求后检查凭证是否有效、是否超过 48 小时有效期，
#      通过后才允许操作。凭证过期后需要再次登录获取新的。
#
#   两种方式互相独立：网页登录不会生成凭证，接口登录不会影响网页记忆。
#   如果在同一次请求中同时存在两种方式的身份信息，优先使用网页记忆。
TOKEN_STORE = {}
TOKEN_EXPIRE_SECONDS = 48 * 60 * 60

# --- 生成登录凭证 ---
# 功能描述：
#   为指定用户生成一个新的随机登录凭证，并记下它的过期时间。
#   新凭证有效期为 48 小时，从生成那一刻开始计时。
#   超过 48 小时后，这个凭证自动作废，用户需要重新登录。
def create_token(user_id):
    import uuid
    token = uuid.uuid4().hex
    TOKEN_STORE[token] = {"user_id": int(user_id), "expire_at": time.time() + TOKEN_EXPIRE_SECONDS}
    return token

# --- 强制登录检查 ---
# 功能描述：
#   用在需要登录才能操作的功能上（如发帖、评论、点赞）。
#   当一个请求到达时，按以下顺序检查操作者身份：
#     1. 先检查是否有网页记忆（之前通过登录页面登录过）。
#        如果有，说明是已登录的网页用户，记录他的身份后放行。
#     2. 如果没有网页记忆，再检查请求中是否携带了有效的登录凭证。
#        如果有且未过期，同样记录身份后放行。
#     3. 两种都没有，返回"请先登录"的提示，拒绝操作。
#   身份确认后，将当前操作者的基本信息记录下来，后续的业务代码
#   就可以直接知道"是谁在操作"了。
def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if session.get("user_id"):
            g.current_user_id = session["user_id"]
            g.current_user = {"id": session["user_id"], "nickname": session.get("nickname", "")}
            return func(*args, **kwargs)
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:]
            token_data = TOKEN_STORE.get(token)
            if token_data and time.time() <= token_data["expire_at"]:
                g.current_user_id = token_data["user_id"]
                g.current_user = row_to_dict(db.get_user_by_id(g.current_user_id))
                return func(*args, **kwargs)
        return make_response(401, "请先登录后再操作")
    return wrapper

def optional_login(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        g.current_user_id = None
        g.current_user = None
        if session.get("user_id"):
            g.current_user_id = session["user_id"]
            g.current_user = {"id": session["user_id"], "nickname": session.get("nickname", "")}
        else:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                token = auth_header[7:]
                token_data = TOKEN_STORE.get(token)
                if token_data and time.time() <= token_data["expire_at"]:
                    g.current_user_id = token_data["user_id"]
                    g.current_user = row_to_dict(db.get_user_by_id(g.current_user_id))
        return func(*args, **kwargs)
    return wrapper

# ===================================================================
# --- 扩展数据层（评论、点赞、用户扩展资料） ---
# 功能描述：
#   数据库同学目前只实现了"用户表"和"帖子表"的增删查改，暂时不支持
#   评论和点赞功能。为了让前端同学也能同步开发、项目可以完整演示，
#   控制层在这里用服务器的运行内存临时维护评论和点赞的数据。
#   等数据库同学后续在数据库中添加评论表和点赞表之后，
#   只需要替换掉下面这部分对数据库的读写即可，上层的页面路由和
#   数据接口路由代码不需要改动。
#
#   这个临时存储包含四个部分的功能：
#
#   1. 评论存储：
#      每条评论记录包含：评论内容、评论者是谁、评论属于哪篇帖子、
#      回复的是哪条评论（支持楼中楼回复）、评论的发表时间。
#      支持的操作：发表评论、查看某篇帖子的评论列表（分页显示）、删除评论。
#      数据暂存在服务器内存中，重启后会丢失，等数据库补表后持久化。
#
#   2. 点赞存储：
#      用"目标类型+目标编号+用户编号"三个信息组合作为唯一标记，
#      确保同一个人对同一个目标不会重复点赞。
#      点赞是开关式的：点一下是赞，再点同一个按钮就是取消赞。
#      支持的操作：切换点赞或取消点赞状态、统计某个目标获得了多少个赞、
#      判断某人是否已经对某目标点了赞、查看某人点赞过的所有帖子（分页）。
#
#   3. 用户扩展资料：
#      存储用户在基本信息之外的扩展信息，如头像链接、个人简介。
#      如果用户还没有设置扩展资料，自动返回空的默认值，避免前端报错。
#
#   4. 数据持久化说明：
#      当前所有评论、点赞、扩展资料都只在服务器内存中，重启后全部清空。
#      这些是临时方案，等数据库同学补上对应的表后，
#      数据会写入数据库文件，持久保存不会因重启而丢失。
class ExtendDB:
    def __init__(self):
        self.comments = {}
        self.likes = {}
        self.user_extras = {}
        self.follows = {}

    # --- 发表评论 ---
    # 功能描述：
    #   由当前登录用户在一篇帖子下发表一条评论。
    #   生成一个唯一编号来标记这条评论，同时记录评论者是谁、
    #   评论属于哪篇帖子、评论的文字内容、回复的是哪条评论（可选）、
    #   以及评论的发表时间。如果回复目标为空，表示这是直接对帖子的评论，
    #   而不是回复别人已有的评论。
    def create_comment(self, user_id, post_id, content, reply_to=""):
        return db.create_comment(
            user_id=user_id,
            post_id=post_id,
            content=content,
            reply_to=reply_to,
        )

    # --- 获取评论列表 ---
    # 功能描述：
    #   获取某篇帖子下的所有评论，按「评分」从高到低排列。
    #   评分综合考虑发布时间和点赞数：新评论得分高，点赞多的评论
    #   也会获得加分（每个赞约等于 2 小时的"新鲜度"），
    #   这样既保证了新评论优先展示，又让高质量的评论不会被淹没。
    #   支持分页显示。
    def get_comments(self, post_id, page=1, size=20):
        comments = rows_to_list(db.get_comments_by_post_id(post_id))
        now = datetime.now()
        def comment_score(c):
            like_count = self.get_like_count("comment", c["id"])
            c["_like_count"] = like_count
            try:
                t = datetime.strptime(c.get("created_at", ""), "%Y-%m-%d %H:%M:%S")
                hours_ago = (now - t).total_seconds() / 3600
            except ValueError:
                hours_ago = 0
            return like_count * 2 - hours_ago
        comments.sort(key=comment_score, reverse=True)
        total = len(comments)
        page_comments = comments[(page - 1) * size:(page - 1) * size + size]
        for c in page_comments:
            c["reply_to"] = c.get("parent_id")
            c["time_display"] = relative_time(c.get("created_at", ""))
        return {"comments": page_comments, "total": total}

    # --- 删除评论 ---
    # 功能描述：
    #   根据评论编号删除一条评论。删除成功返回"真"，评论不存在返回"假"。
    #   注意：删除评论不会自动删除回复这条评论的其他评论，
    #   那些回复会保留并显示在被删除评论的位置。
    def delete_comment(self, comment_id):
        return db.delete_comment(comment_id)

    # --- 点赞切换 ---
    # 功能描述：
    #   每次用户对某个目标（帖子或评论）点击点赞按钮时调用。
    #   如果这个用户之前没有对这个目标点过赞，则记录这次点赞并返回"已点赞"；
    #   如果之前已经点过赞了，则移除点赞记录（即取消点赞）并返回"已取消"。
    #   这样同一个按钮每次点击都会在点赞和取消之间来回切换。
    def _key(self, target_type, target_id, user_id):
        return f"{target_type}:{target_id}:{user_id}"

    def toggle_like(self, user_id, target_type, target_id):
        return db.toggle_like(user_id, target_type, target_id)

    # --- 统计点赞数 ---
    # 功能描述：
    #   返回某个目标（帖子或评论）当前总共获得了多少个赞。
    def get_like_count(self, target_type, target_id):
        return db.get_like_count(target_type, target_id)

    # --- 判断是否已点赞 ---
    # 功能描述：
    #   检查当前登录用户是否已经对某个目标点过赞。
    #   如果用户还未登录，直接返回"未点赞"。
    #   前端页面用这个信息来决定点赞按钮应该显示"已赞"还是"未赞"的状态。
    def is_liked(self, user_id, target_type, target_id):
        return db.is_liked(user_id, target_type, target_id)

    # --- 查看用户点赞列表 ---
    # 功能描述：
    #   返回某个用户曾经点赞过的所有帖子，按帖子发布时间从新到旧排列，
    #   支持分页。用于"我点赞过的"页面展示。
    def get_user_likes(self, user_id, page=1, size=20):
        result = db.get_user_liked_posts(user_id, page=page, size=size)
        return {"posts": rows_to_list(result["posts"]), "total": result["total"]}

    # --- 获取用户扩展资料 ---
    # 功能描述：
    #   根据用户编号读取该用户的扩展资料（头像、简介等）。
    #   如果这个用户还没有设置扩展资料，自动返回空的默认字段，
    #   避免前端因为某个字段不存在而显示异常。
    def get_user_extra(self, user_id):
        uid = int(user_id)
        if uid not in self.user_extras:
            self.user_extras[uid] = {"avatar": "", "bio": ""}
        return self.user_extras[uid]

    # --- 更新用户扩展资料 ---
    # 功能描述：
    #   更新用户的扩展资料字段（如更换头像链接、修改个人简介）。
    #   只更新本次传入的字段，没传入的字段保持原来的值不变。
    def update_user_extra(self, user_id, data):
        uid = int(user_id)
        extra = self.get_user_extra(uid)
        for k in ["avatar", "bio"]:
            if k in data:
                extra[k] = data[k]

    def get_signature(self, user_id):
        extra = self.get_user_extra(user_id)
        return extra.get("signature", "")

    def set_signature(self, user_id, sig):
        extra = self.get_user_extra(user_id)
        extra["signature"] = sig

    def toggle_follow(self, follower_id, followee_id):
        key = (int(follower_id), int(followee_id))
        if key in self.follows:
            del self.follows[key]
            return False
        self.follows[key] = True
        return True

    def is_following(self, follower_id, followee_id):
        if follower_id is None:
            return False
        return (int(follower_id), int(followee_id)) in self.follows

    def get_follow_counts(self, user_id):
        uid = int(user_id)
        following = sum(1 for (f, t) in self.follows if f == uid)
        fans = sum(1 for (f, t) in self.follows if t == uid)
        return following, fans


_ext = ExtendDB()
print("[控制层] 扩展数据层（评论/点赞）已就绪")

# ===================================================================
# --- 页面路由：首页 ---
@app.route("/")
def page_index():
    keyword = request.args.get("keyword", "").strip()
    current_tag = request.args.get("tag", "").strip() or "全部帖子"
    all_posts = rows_to_list(db.get_all_posts())
    recommendations = build_recommendations(all_posts)
    if keyword:
        all_posts = [p for p in all_posts if keyword_match(p.get("title", "") + " " + p.get("content", ""), keyword)]
    if current_tag and current_tag != "全部帖子":
        all_posts = [p for p in all_posts if current_tag in split_post_tags(p.get("tag", ""))]
    posts = []
    for p in all_posts:
        avatar = get_user_avatar_path(p.get("user_id"))
        stats = build_post_stats(p)
        posts.append({
            "id": p["id"],
            "title": p["title"],
            "username": p.get("username", "未知用户"),
            "user_id": p.get("user_id", 0),
            "avatar": avatar,
            "tag": p.get("tag", "") or "学习讨论",
            "images": split_post_images(p.get("images", "")),
            "created_at": p.get("created_at", ""),
            "view_count": stats["view_count"],
            "comment_count": stats["comment_count"],
            "like_count": stats["like_count"],
        })
    return render_template(
        "index.html",
        posts=posts,
        recommendations=recommendations,
        keyword=keyword,
        current_tag=current_tag,
        announcements=rows_to_list(db.get_all_announcements(limit=3)),
        current_user_admin=db.is_admin(session.get("user_id")),
    )

# --- 页面路由：登录 ---
@app.route("/login", methods=["GET", "POST"])
def page_login():
    if request.method == "GET":
        return render_template("login.html")

    student_no = request.form.get("student_no", "").strip()
    password = request.form.get("password", "").strip()

    if not student_no or not password:
        flash("请填写学号和密码")
        return render_template("login.html")

    user = db.check_user_password(student_no, password)
    if user is None:
        flash("学号或密码错误")
        return render_template("login.html")

    user_dict = row_to_dict(user)
    session["user_id"] = user_dict["id"]
    session["nickname"] = user_dict["username"]
    session["student_no"] = user_dict["student_no"]
    session["avatar"] = get_user_avatar_path(user_dict["id"])
    return redirect(url_for("page_index"))

# --- 页面路由：注册 ---
@app.route("/register", methods=["GET", "POST"])
def page_register():
    if request.method == "GET":
        return render_template("register.html")

    student_no = request.form.get("student_no", "").strip()
    nickname = request.form.get("nickname", "").strip()
    password = request.form.get("password", "").strip()
    avatar = normalize_avatar_path(request.form.get("avatar", "default.png").strip())

    if not student_no or not nickname or not password:
        flash("请完整填写所有字段")
        return render_template("register.html")

    if len(password) < 6:
        flash("密码至少需要 6 位")
        return render_template("register.html")

    if not db.is_valid_student_no(student_no):
        flash("学号不在可注册范围内（25100001 ~ 25100085）")
        return render_template("register.html")

    if db.is_student_no_registered(student_no):
        flash("该学号已被注册")
        return render_template("register.html")

    try:
        user_id = db.create_user(student_no=student_no, username=nickname, password=password)
    except ValueError as e:
        flash(str(e))
        return render_template("register.html")

    user_dict = row_to_dict(db.get_user_by_id(user_id))
    db.update_user_media(user_id, avatar=avatar)
    session["user_id"] = user_dict["id"]
    session["nickname"] = user_dict["username"]
    session["student_no"] = user_dict["student_no"]
    session["avatar"] = avatar
    return redirect(url_for("page_index"))

# --- 页面路由：发布新帖子 ---
@app.route("/new", methods=["GET", "POST"])
def page_new_post():
    if not session.get("user_id"):
        return redirect(url_for("page_login"))

    if request.method == "GET":
        return render_template(
            "new_post.html",
            post_tags=POST_TAGS,
            max_post_tags=MAX_POST_TAGS,
            max_post_images=MAX_POST_IMAGES,
        )

    title = request.form.get("title", "").strip()
    tags = normalize_post_tags(request.form.getlist("tags"))
    content = request.form.get("content", "").strip()

    if not tags:
        tags = ["学习讨论"]

    if not title or not content:
        flash("标题和内容不能为空")
        return render_template(
            "new_post.html",
            post_tags=POST_TAGS,
            max_post_tags=MAX_POST_TAGS,
            max_post_images=MAX_POST_IMAGES,
        )

    if len(request.form.getlist("tags")) > MAX_POST_TAGS:
        flash(f"主题标签最多选择 {MAX_POST_TAGS} 个")
        return render_template(
            "new_post.html",
            post_tags=POST_TAGS,
            max_post_tags=MAX_POST_TAGS,
            max_post_images=MAX_POST_IMAGES,
        )

    if len(title) > 200:
        flash("标题不能超过 200 字")
        return render_template(
            "new_post.html",
            post_tags=POST_TAGS,
            max_post_tags=MAX_POST_TAGS,
            max_post_images=MAX_POST_IMAGES,
        )

    if is_content_banned(title, content):
        flash("该内容被标记为不当言论，无法再次发布")
        return render_template(
            "new_post.html",
            post_tags=POST_TAGS,
            max_post_tags=MAX_POST_TAGS,
            max_post_images=MAX_POST_IMAGES,
        )

    try:
        post_images = save_post_images(request.files.getlist("images"))
        post_id = db.create_post(
            user_id=session["user_id"],
            title=title,
            content=content,
            tags=tags,
            images=post_images,
        )
    except ValueError as e:
        flash(str(e))
        return render_template(
            "new_post.html",
            post_tags=POST_TAGS,
            max_post_tags=MAX_POST_TAGS,
            max_post_images=MAX_POST_IMAGES,
        )

    return redirect(url_for("page_index"))

# --- 页面路由：帖子详情 ---
@app.route("/post/<int:post_id>")
def page_post_detail(post_id):
    post_row = db.get_post_by_id(post_id)
    if not post_row:
        return "<h2>帖子不存在</h2>", 404
    db.increment_post_view_count(post_id)
    post_row = db.get_post_by_id(post_id)

    post = row_to_dict(post_row)
    post_user = row_to_dict(db.get_user_by_id(post.get("user_id")))
    extra = _ext.get_user_extra(post.get("user_id"))
    stats = build_post_stats(post)

    post_view = {
        "id": post["id"],
        "title": post.get("title", ""),
        "content": render_markdown(post.get("content", "")),
        "tag": post.get("tag", "") or _ext.get_user_extra(post.get("user_id")).get("_tag", "") or extra.get("_tag", "学习讨论"),
        "images": split_post_images(post.get("images", "")),
        "user_id": post.get("user_id", 0),
        "username": post_user.get("username", "未知用户") if post_user else "未知用户",
        "avatar": get_user_avatar_path(post.get("user_id")),
        "created_at": post.get("created_at", ""),
        "view_count": stats["view_count"],
        "like_count": stats["like_count"],
        "is_liked": _ext.is_liked(session.get("user_id"), "post", str(post_id)),
        "comment_count": stats["comment_count"],
    }

    comments = build_comments_view(post_id)
    return render_template("post_detail.html", post=post_view, comments=comments,
                           current_user_admin=db.is_admin(session.get("user_id")))


def build_comments_view(post_id):
    result = _ext.get_comments(str(post_id), page=1, size=100)
    comments = []
    for c in result["comments"]:
        user = row_to_dict(db.get_user_by_id(c.get("user_id")))
        extra = _ext.get_user_extra(c.get("user_id"))
        comments.append({
            "id": c["id"],
            "content": render_markdown(c.get("content", "")),
            "created_at": c.get("created_at", ""),
            "user_id": c.get("user_id", 0),
            "username": user.get("username", "未知用户") if user else "未知用户",
            "avatar": get_user_avatar_path(c.get("user_id")),
            "like_count": _ext.get_like_count("comment", c["id"]),
            "is_liked": _ext.is_liked(session.get("user_id"), "comment", c["id"]),
            "parent_id": c.get("parent_id"),
        })
    return comments

# --- 快捷动作：点赞帖子 ---
@app.route("/like/post/<int:post_id>")
def page_like_post(post_id):
    if not session.get("user_id"):
        flash("请先登录后再点赞 — <a href='/login'>点击此处登录</a>")
        return redirect(url_for("page_post_detail", post_id=post_id))
    _ext.toggle_like(session["user_id"], "post", str(post_id))
    flash("操作成功")
    return redirect(url_for("page_post_detail", post_id=post_id))

# --- 快捷动作：点赞评论 ---
@app.route("/like/comment/<int:comment_id>/<int:post_id>")
def page_like_comment(comment_id, post_id):
    if not session.get("user_id"):
        flash("请先登录后再点赞 — <a href='/login'>点击此处登录</a>")
        return redirect(url_for("page_post_detail", post_id=post_id))
    _ext.toggle_like(session["user_id"], "comment", str(comment_id))
    return redirect(url_for("page_post_detail", post_id=post_id))

# --- 快捷动作：发表评论 ---
@app.route("/comment/<int:post_id>", methods=["POST"])
def page_comment(post_id):
    if not session.get("user_id"):
        return redirect(url_for("page_login"))
    content = request.form.get("content", "").strip()
    parent_id = request.form.get("parent_id", "").strip()
    if not content:
        flash("评论不能为空")
        return redirect(url_for("page_post_detail", post_id=post_id))
    if len(content) > 500:
        flash("评论不能超过 500 字")
        return redirect(url_for("page_post_detail", post_id=post_id))
    _ext.create_comment(user_id=session["user_id"], post_id=post_id, content=content, reply_to=parent_id)
    return redirect(url_for("page_post_detail", post_id=post_id))

# --- 管理员删除帖子 ---
@app.route("/post/<int:post_id>/delete", methods=["POST"])
def page_delete_post(post_id):
    if not session.get("user_id"):
        return redirect(url_for("page_login"))
    post = db.get_post_by_id(post_id)
    if not post:
        flash("帖子不存在")
        return redirect(url_for("page_index"))
    post = row_to_dict(post)
    is_owner = (post.get("user_id") == session["user_id"])
    is_admin_user = db.is_admin(session["user_id"])
    if not is_owner and not is_admin_user:
        flash("只能删除自己的帖子")
        return redirect(url_for("page_index"))
    if is_admin_user and not is_owner:
        ban_content_signature(post.get("title", ""), post.get("content", ""))
    db.delete_post(post_id)
    flash("帖子已删除")
    return redirect(url_for("page_index"))

# --- 公告列表页 ---
@app.route("/announcements")
def page_announcements():
    announcements_raw = rows_to_list(db.get_all_announcements())
    announcements = []
    for a in announcements_raw:
        announcements.append({
            "id": a["id"],
            "title": a["title"],
            "created_at": a.get("created_at", ""),
            "username": a.get("username", "管理员"),
        })
    return render_template("announcement_list.html", announcements=announcements,
                           current_user_admin=db.is_admin(session.get("user_id")))

# --- 公告详情页 ---
@app.route("/announcement/<int:announcement_id>")
def page_announcement_detail(announcement_id):
    a = row_to_dict(db.get_announcement_by_id(announcement_id))
    if not a:
        return "<h2>公告不存在</h2>", 404
    announcement = {
        "id": a["id"],
        "title": a["title"],
        "content": render_markdown(a.get("content", "")),
        "created_at": a.get("created_at", ""),
        "updated_at": a.get("updated_at", ""),
        "author_id": a.get("author_id", 0),
        "username": a.get("username", "管理员"),
    }
    return render_template("announcement_detail.html", announcement=announcement,
                           current_user_admin=db.is_admin(session.get("user_id")))

# --- 发布新公告（仅管理员） ---
@app.route("/announcement/new", methods=["GET", "POST"])
def page_new_announcement():
    if not session.get("user_id"):
        return redirect(url_for("page_login"))
    if not db.is_admin(session["user_id"]):
        flash("只有管理员才能发布公告")
        return redirect(url_for("page_announcements"))
    if request.method == "GET":
        return render_template("announcement_form.html", editing=False, announcement={})
    title = request.form.get("title", "").strip()
    content = request.form.get("content", "").strip()
    if not title or not content:
        flash("标题和内容不能为空")
        return render_template("announcement_form.html", editing=False,
                               announcement={"title": title, "content": content})
    try:
        db.create_announcement(author_id=session["user_id"], title=title, content=content)
    except (ValueError, PermissionError) as e:
        flash(str(e))
        return render_template("announcement_form.html", editing=False,
                               announcement={"title": title, "content": content})
    flash("公告发布成功")
    return redirect(url_for("page_announcements"))

# --- 修改公告（仅管理员） ---
@app.route("/announcement/<int:announcement_id>/edit", methods=["GET", "POST"])
def page_edit_announcement(announcement_id):
    if not session.get("user_id"):
        return redirect(url_for("page_login"))
    if not db.is_admin(session["user_id"]):
        flash("只有管理员才能修改公告")
        return redirect(url_for("page_announcement_detail", announcement_id=announcement_id))
    a = row_to_dict(db.get_announcement_by_id(announcement_id))
    if not a:
        return "<h2>公告不存在</h2>", 404
    if request.method == "GET":
        announcement = {"id": a["id"], "title": a["title"], "content": a["content"]}
        return render_template("announcement_form.html", editing=True, announcement=announcement)
    title = request.form.get("title", "").strip()
    content = request.form.get("content", "").strip()
    if not title or not content:
        flash("标题和内容不能为空")
        announcement = {"id": a["id"], "title": title, "content": content}
        return render_template("announcement_form.html", editing=True, announcement=announcement)
    try:
        db.update_announcement(announcement_id, session["user_id"], title, content)
    except (ValueError, PermissionError) as e:
        flash(str(e))
        announcement = {"id": a["id"], "title": title, "content": content}
        return render_template("announcement_form.html", editing=True, announcement=announcement)
    flash("公告修改成功")
    return redirect(url_for("page_announcement_detail", announcement_id=announcement_id))

# --- 删除公告（仅管理员） ---
@app.route("/announcement/<int:announcement_id>/delete", methods=["POST"])
def page_delete_announcement(announcement_id):
    if not session.get("user_id"):
        return redirect(url_for("page_login"))
    if not db.is_admin(session["user_id"]):
        flash("只有管理员才能删除公告")
        return redirect(url_for("page_announcement_detail", announcement_id=announcement_id))
    db.delete_announcement(announcement_id, session["user_id"])
    flash("公告已删除")
    return redirect(url_for("page_announcements"))

# --- 标签分类页 ---
@app.route("/tag/<tag_name>")
def page_tag(tag_name):
    return redirect(url_for("page_index", tag=tag_name))

# --- 用户主页 ---
@app.route("/user/<int:user_id>", methods=["GET", "POST"])
def page_user_profile(user_id):
    user = row_to_dict(db.get_user_by_id(user_id))
    if not user:
        return "<h2>用户不存在</h2>", 404
    extra = _ext.get_user_extra(user_id)
    all_posts = rows_to_list(db.get_all_posts())
    user_posts = [p for p in all_posts if p.get("user_id") == user_id]
    following, fans = _ext.get_follow_counts(user_id)
    user_view = {
        "id": user["id"],
        "username": user.get("username", "未知用户"),
        "avatar": get_user_avatar_path(user_id),
        "background_image": get_user_background_path(user_id),
        "signature": _ext.get_signature(user_id) or "这个人很懒，什么都没写~",
        "post_count": len(user_posts),
        "total_likes": sum(_ext.get_like_count("post", str(p["id"])) for p in user_posts),
        "total_views": sum(safe_int(p.get("view_count")) for p in user_posts),
        "following_count": following,
        "fan_count": fans,
    }
    posts = []
    for p in user_posts:
        stats = build_post_stats(p)
        posts.append({
            "id": p["id"],
            "title": p.get("title", ""),
            "tag": p.get("tag", "") or "学习讨论",
            "created_at": p.get("created_at", ""),
            "view_count": stats["view_count"],
            "comment_count": stats["comment_count"],
            "like_count": stats["like_count"],
        })
    followed = _ext.is_following(session.get("user_id"), user_id)
    return render_template("user_profile.html", user=user_view, posts=posts, followed=followed,
                           current_user_admin=db.is_admin(session.get("user_id")))

# --- 修改个性签名 ---
@app.route("/user/signature", methods=["POST"])
def page_user_signature():
    if not session.get("user_id"):
        return redirect(url_for("page_login"))
    sig = request.form.get("signature", "").strip()
    _ext.set_signature(session["user_id"], sig)
    flash("签名已更新")
    return redirect(url_for("page_user_profile", user_id=session["user_id"]))

# --- 关注 ---
@app.route("/follow/<int:user_id>")
def page_follow(user_id):
    if not session.get("user_id"):
        return redirect(url_for("page_login"))
    _ext.toggle_follow(session["user_id"], user_id)
    return redirect(url_for("page_user_profile", user_id=user_id))

# --- 取消关注 ---
@app.route("/unfollow/<int:user_id>")
def page_unfollow(user_id):
    if not session.get("user_id"):
        return redirect(url_for("page_login"))
    _ext.toggle_follow(session["user_id"], user_id)
    return redirect(url_for("page_user_profile", user_id=user_id))

# --- 关注列表页 ---
# 临时内联渲染，等 xiaozexi 创建 follow_list.html 后替换为 render_template
@app.route("/user/<int:user_id>/following")
def page_user_following(user_id):
    target_user = row_to_dict(db.get_user_by_id(user_id))
    if not target_user:
        return "<h2>用户不存在</h2>", 404
    following_ids = [followee_id for (follower_id, followee_id) in _ext.follows if follower_id == user_id]
    users = []
    for uid in following_ids:
        u = row_to_dict(db.get_user_by_id(uid))
        if u:
            users.append({
                "id": u["id"],
                "username": u.get("username", "未知用户"),
                "avatar": get_user_avatar_path(uid),
                "signature": _ext.get_signature(uid) or "",
            })
    return _render_follow_page(f"{target_user.get('username', '')} 关注的人", users)

# --- 粉丝列表页 ---
# 临时内联渲染，等 xiaozexi 创建 follow_list.html 后替换为 render_template
@app.route("/user/<int:user_id>/followers")
def page_user_followers(user_id):
    target_user = row_to_dict(db.get_user_by_id(user_id))
    if not target_user:
        return "<h2>用户不存在</h2>", 404
    follower_ids = [follower_id for (follower_id, followee_id) in _ext.follows if followee_id == user_id]
    users = []
    for uid in follower_ids:
        u = row_to_dict(db.get_user_by_id(uid))
        if u:
            users.append({
                "id": u["id"],
                "username": u.get("username", "未知用户"),
                "avatar": get_user_avatar_path(uid),
                "signature": _ext.get_signature(uid) or "",
            })
    return _render_follow_page(f"{target_user.get('username', '')} 的粉丝", users)


# 关注/粉丝列表的临时内联渲染函数。
# 等 xiaozexi 创建 follow_list.html 后，直接改为 render_template("follow_list.html", title=..., users=...)
def _render_follow_page(title, users):
    user_items = ""
    for u in users:
        avatar_url = "/static/" + u.get("avatar", "avatars/default.png")
        user_items += f"""
    <div class="forum-post" onclick="location.href='/user/{u['id']}'" style="cursor:pointer;">
        <img src="{avatar_url}" class="post-avatar" style="width:44px;height:44px;border-radius:50%;object-fit:cover;">
        <div class="post-center">
            <span class="forum-title">{u['username']}</span>
            <div class="forum-meta">{u.get('signature', '')}</div>
        </div>
    </div>"""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8"><title>{title}</title>
<link rel="stylesheet" href="/static/style.css"></head>
<body>
<div class="forum-layout">
  <aside class="left-panel">
    <a href="/" class="publish-btn">返回首页</a>
  </aside>
  <main class="forum-main">
    <a href="javascript:history.back()" class="back-btn">← 返回</a>
    <h1 style="margin-top:0;">{title}</h1>
    {user_items if user_items else '<div class="empty-box">暂无数据。</div>'}
  </main>
</div></body></html>"""

# --- 页面路由：退出登录 ---
@app.route("/logout")
def page_logout():
    session.clear()
    return redirect(url_for("page_index"))

# ===================================================================
# --- 数据接口通用说明 ---
# 功能描述：
#   以下所有以 /api/ 开头的地址是数据接口，供前端页面中的动态功能
#   （如不刷新页面就点赞、搜索等）或外部程序调用。
#   这些接口与前面网页页面的区别在于：
#   1. 不返回完整的网页页面，只返回结构化的业务数据。
#   2. 所有接口返回的数据结构完全统一，前端可以先检查"操作是否成功"，
#      再决定如何使用返回的数据。
#   3. 需要登录才能操作的接口（如发帖、评论、点赞），调用者需要
#      在请求中附带之前登录时拿到的登录凭证，服务器检查通过后才执行。
#      如果调用者已经在网页端登录过，也会被自动识别。
#   4. 这些接口和网页页面共用同一套数据库，可以同时使用，互不干扰。
#
#   接口按功能分为五个模块：用户、帖子、评论、点赞、搜索。

# ===================================================================
# --- 数据接口：用户注册 ---
# 功能描述：
#   供前端页面或外部程序调用，通过程序方式注册新用户。
#   整体流程和网页注册一致，区别在于数据通过程序提交和接收，
#   而不是通过网页表单填写和页面跳转。
#   处理逻辑：
#     1. 接收调用者传来的学号、昵称和密码。
#     2. 检查这三项是否都提供了，缺少任何一项则返回"缺少必填信息"的提示。
#     3. 检查密码是否至少 6 位，不够则返回提示。
#     4. 确认学号是否在允许注册的范围内（当前为 25100001 到 25100085），
#        不在范围内则返回提示。
#     5. 确认学号是否已经被别人注册过，已占用则返回提示。
#     6. 全部检查通过后，在数据库中创建这个新用户账号。
#     7. 创建成功后，为这个用户生成一个登录凭证，
#        和用户编号一起返回。调用者应保管好这个凭证，
#        后续调用其他接口时需要一并附上。
@app.route("/api/user/register", methods=["POST"])
def api_user_register():
    data = request.get_json(force=True, silent=True)
    if not data:
        return make_response(400, "请提供 JSON 格式的请求体")
    missing = require_fields(data, "student_no", "username", "password")
    if missing:
        return make_response(400, f"缺少必填字段: {', '.join(missing)}")
    if len(data["password"]) < 6:
        return make_response(400, "密码至少需要 6 位")
    if not db.is_valid_student_no(data["student_no"]):
        return make_response(400, "学号不在可注册范围内（25100001 ~ 25100085）")
    if db.is_student_no_registered(data["student_no"]):
        return make_response(400, "该学号已被注册")
    try:
        user_id = db.create_user(student_no=data["student_no"], username=data["username"], password=data["password"])
    except ValueError as e:
        return make_response(400, str(e))
    token = create_token(user_id)
    return make_response(200, "注册成功", {"token": token, "user_id": user_id})

# --- 数据接口：用户登录 ---
# 功能描述：
#   供前端页面或外部程序通过程序方式登录。
#   传入学号和密码，服务器校验通过后返回一个登录凭证。
#   处理逻辑：
#     1. 接收调用者传来的学号和密码。
#     2. 检查两项是否都提供了。
#     3. 将学号和密码送到底层数据库校验。学号不存在或密码不对时，
#        统一返回"学号或密码错误"，不分别提示，防止有人逐个试探。
#     4. 校验通过后，为这个用户生成一个有效期为 48 小时的登录凭证，
#        和用户编号一起返回。调用者应保管好凭证，后续调用其他接口时附带。
@app.route("/api/user/login", methods=["POST"])
def api_user_login():
    data = request.get_json(force=True, silent=True)
    if not data:
        return make_response(400, "请提供 JSON 格式的请求体")
    missing = require_fields(data, "student_no", "password")
    if missing:
        return make_response(400, f"缺少必填字段: {', '.join(missing)}")
    user = db.check_user_password(data["student_no"], data["password"])
    if user is None:
        return make_response(400, "学号或密码错误")
    user_dict = row_to_dict(user)
    token = create_token(user_dict["id"])
    return make_response(200, "登录成功", {"token": token, "user_id": user_dict["id"]})

# --- 数据接口：获取用户主页 ---
# 功能描述：
#   根据用户编号返回该用户的公开信息。不需要登录即可查看。
#   返回的信息包括：
#     - 用户的基本信息（学号、昵称等，不包含密码相关的敏感数据）。
#     - 用户的扩展资料（头像链接、个人简介，如果还没设置则为空）。
#     - 用户总共发布过多少篇帖子。
#     - 用户最近发布的 5 篇帖子。
#   如果用户编号不存在（比如输错了网址），返回"用户不存在"的提示。
@app.route("/api/user/profile/<int:user_id>", methods=["GET"])
def api_user_profile(user_id):
    user = row_to_dict(db.get_user_by_id(user_id))
    if not user:
        return make_response(404, "用户不存在")
    user.pop("password_hash", None)
    extra = _ext.get_user_extra(user_id)
    user["avatar"] = get_user_avatar_path(user_id)
    user["background_image"] = get_user_background_path(user_id)
    user["bio"] = extra.get("bio", "")
    all_posts = rows_to_list(db.get_all_posts())
    user_posts = [p for p in all_posts if p.get("user_id") == user_id]
    for post in user_posts:
        stats = build_post_stats(post)
        post["images"] = split_post_images(post.get("images", ""))
        post["view_count"] = stats["view_count"]
        post["comment_count"] = stats["comment_count"]
        post["like_count"] = stats["like_count"]
        post["heat_score"] = stats["heat_score"]
    user["post_count"] = len(user_posts)
    user["recent_posts"] = user_posts[:5]
    return make_response(data=user)

# --- 数据接口：更新个人资料 ---
# 功能描述：
#   登录用户更新自己的扩展资料。传入要修改的字段即可，
#   不需要把全部字段都传一遍。目前支持修改两项：
#   头像链接和个人简介。暂不支持通过这个接口修改昵称和密码
#   （这两项可以在后续版本中增加）。
@app.route("/api/user/profile", methods=["PUT"])
@login_required
def api_user_update_profile():
    data = request.get_json(force=True, silent=True)
    if not data:
        return make_response(400, "请提供 JSON 格式的请求体")
    _ext.update_user_extra(g.current_user_id, data)

    avatar = data.get("avatar") if "avatar" in data else None
    background_image = data.get("background_image") if "background_image" in data else None
    if avatar is not None or background_image is not None:
        db.update_user_media(
            g.current_user_id,
            avatar=normalize_avatar_path(avatar) if avatar is not None else None,
            background_image=normalize_background_path(background_image) if background_image is not None else None,
        )
        session["avatar"] = get_user_avatar_path(g.current_user_id)

    return make_response(
        message="资料更新成功",
        data={
            "avatar": get_user_avatar_path(g.current_user_id),
            "background_image": get_user_background_path(g.current_user_id),
        },
    )


@app.route("/api/user/media", methods=["POST"])
@login_required
def api_user_upload_media():
    try:
        avatar_path = save_single_image(
            request.files.get("avatar"),
            USER_AVATAR_UPLOAD_DIR,
            USER_AVATAR_STATIC_PREFIX,
        )
        background_path = save_single_image(
            request.files.get("background_image"),
            USER_BACKGROUND_UPLOAD_DIR,
            USER_BACKGROUND_STATIC_PREFIX,
        )
    except ValueError as e:
        return make_response(400, str(e))

    if not avatar_path and not background_path:
        return make_response(400, "请上传头像或主页背景图片")

    db.update_user_media(
        g.current_user_id,
        avatar=avatar_path or None,
        background_image=background_path or None,
    )
    session["avatar"] = get_user_avatar_path(g.current_user_id)

    return make_response(
        message="图片上传成功",
        data={
            "avatar": get_user_avatar_path(g.current_user_id),
            "background_image": get_user_background_path(g.current_user_id),
        },
    )


@app.route("/user/media", methods=["POST"])
def page_user_upload_media():
    if not session.get("user_id"):
        return redirect(url_for("page_login"))

    try:
        avatar_path = save_single_image(
            request.files.get("avatar"),
            USER_AVATAR_UPLOAD_DIR,
            USER_AVATAR_STATIC_PREFIX,
        )
        background_path = save_single_image(
            request.files.get("background_image"),
            USER_BACKGROUND_UPLOAD_DIR,
            USER_BACKGROUND_STATIC_PREFIX,
        )
    except ValueError as e:
        flash(str(e))
        return redirect(url_for("page_user_profile", user_id=session["user_id"]))

    if not avatar_path and not background_path:
        flash("请上传头像或主页背景图片")
        return redirect(url_for("page_user_profile", user_id=session["user_id"]))

    db.update_user_media(
        session["user_id"],
        avatar=avatar_path or None,
        background_image=background_path or None,
    )
    session["avatar"] = get_user_avatar_path(session["user_id"])
    flash("图片上传成功")
    return redirect(url_for("page_user_profile", user_id=session["user_id"]))

# ===================================================================
# --- 数据接口：发布帖子 ---
# 功能描述：
#   登录用户通过程序方式发布一篇新帖子。
#   传入帖子标题（必填，不超过 200 字）和正文内容（必填）。
#   处理逻辑：
#     1. 确认标题和正文都已提供。
#     2. 确认标题字数不超过 200 字限制。
#     3. 在数据库中创建一条新帖子，自动关联当前登录用户的身份。
#     4. 返回新帖子的编号，前端可以用这个编号跳转到帖子详情页。
@app.route("/api/post/create", methods=["POST"])
@login_required
def api_post_create():
    data = request.get_json(force=True, silent=True)
    if not data:
        return make_response(400, "请提供 JSON 格式的请求体")
    missing = require_fields(data, "title", "content")
    if missing:
        return make_response(400, f"缺少必填字段: {', '.join(missing)}")
    if len(data["title"]) > 200:
        return make_response(400, "标题不能超过 200 字")
    raw_tags = data.get("tags", [])
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    if not isinstance(raw_tags, list):
        return make_response(400, "tags 必须是字符串列表")
    if len(raw_tags) > MAX_POST_TAGS:
        return make_response(400, f"主题标签最多选择 {MAX_POST_TAGS} 个")
    tags = normalize_post_tags(raw_tags) or ["学习讨论"]
    try:
        images = normalize_post_images(data.get("images", []))
    except ValueError as e:
        return make_response(400, str(e))
    try:
        post_id = db.create_post(
            user_id=g.current_user_id,
            title=data["title"],
            content=data["content"],
            tags=tags,
            images=images,
        )
    except ValueError as e:
        return make_response(400, str(e))
    return make_response(200, "发布成功", {"post_id": post_id})

# --- 数据接口：获取帖子详情 ---
# 功能描述：
#   根据帖子编号返回单篇帖子的完整信息，不需要登录即可查看。
#   返回内容包括：
#     - 帖子的基本内容（标题、正文、发布时间）。
#     - 作者的信息（昵称、学号、头像、简介，不含密码）。
#     - 当前这条帖子获得了多少个赞、有多少条评论。
#   如果帖子编号不存在，返回"帖子不存在"的提示。
@app.route("/api/post/<int:post_id>", methods=["GET"])
def api_post_detail(post_id):
    post_row = db.get_post_by_id(post_id)
    if not post_row:
        return make_response(404, "帖子不存在")
    post = row_to_dict(post_row)
    author = row_to_dict(db.get_user_by_id(post.get("user_id")))
    if author:
        author.pop("password_hash", None)
        extra = _ext.get_user_extra(author["id"])
        author["avatar"] = get_user_avatar_path(author["id"])
        author["background_image"] = get_user_background_path(author["id"])
        author["bio"] = extra.get("bio", "")
    stats = build_post_stats(post)
    post["author"] = author if author else {}
    post["view_count"] = stats["view_count"]
    post["like_count"] = stats["like_count"]
    post["comment_count"] = stats["comment_count"]
    post["heat_score"] = stats["heat_score"]
    post["time_display"] = relative_time(post.get("created_at", ""))
    post["content_html"] = render_markdown(post.get("content", ""))
    post["images"] = split_post_images(post.get("images", ""))
    return make_response(data=post)

# --- 数据接口：获取帖子列表 ---
# 功能描述：
#   返回所有帖子的分页列表。不需要登录就可以查看，
#   但如果调用者已经登录，会额外告诉调用者"每条帖子你有没有点过赞"。
#   支持以下筛选和排序条件：
#     - 页码：指定要看第几页，默认第 1 页。
#     - 每页条数：默认 20 条，最多 50 条（防止一次拉太多数据）。
#     - 关键词搜索：按关键词筛选，匹配帖子的标题和正文。
#     - 排序方式：可以选择按发布时间从新到旧排列（默认），
#       或者按点赞数从高到低排列（热门排序）。
#   返回总条数是筛选后的实际结果数量，前端用来计算总页数。
@app.route("/api/posts", methods=["GET"])
@optional_login
def api_posts_list():
    page = request.args.get("page", 1, type=int)
    size = request.args.get("size", 20, type=int)
    keyword = request.args.get("keyword", "").strip()
    sort = request.args.get("sort", "latest").strip()
    page = max(page, 1)
    size = min(size, 50)
    all_posts = rows_to_list(db.get_all_posts())
    if keyword:
        all_posts = [p for p in all_posts if keyword_match(p.get("title", "") + " " + p.get("content", ""), keyword)]
    if sort == "popular":
        all_posts.sort(key=lambda p: _ext.get_like_count("post", str(p["id"])), reverse=True)
    else:
        all_posts.sort(key=lambda p: p.get("created_at", ""), reverse=True)
    total = len(all_posts)
    start = (page - 1) * size
    page_posts = all_posts[start:start + size]
    for post in page_posts:
        stats = build_post_stats(post)
        post["author"] = {
            "id": post.get("user_id"),
            "student_no": post.pop("student_no", ""),
            "username": post.pop("username", "未知用户"),
            "avatar": get_user_avatar_path(post.get("user_id")),
            "background_image": get_user_background_path(post.get("user_id")),
        }
        post["view_count"] = stats["view_count"]
        post["like_count"] = stats["like_count"]
        post["comment_count"] = stats["comment_count"]
        post["heat_score"] = stats["heat_score"]
        post["is_liked"] = _ext.is_liked(g.current_user_id, "post", str(post["id"]))
        post["time_display"] = relative_time(post.get("created_at", ""))
        post["content_html"] = render_markdown(post.get("content", ""))
        post["images"] = split_post_images(post.get("images", ""))
    return make_response(data={"posts": page_posts, "total": total, "page": page, "size": size})

# ===================================================================
# --- 数据接口：发表评论 ---
# 功能描述：
#   登录用户对一篇帖子发表评论。
#   传入帖子编号、评论内容（不超过 500 字），可选传入要回复的
#   那条评论的编号（用于楼中楼回复）。
#   发表前会先确认帖子是否存在，不存在则提示"帖子不存在"。
#   发表成功后返回新评论的编号。
@app.route("/api/comment/create", methods=["POST"])
@login_required
def api_comment_create():
    data = request.get_json(force=True, silent=True)
    if not data:
        return make_response(400, "请提供 JSON 格式的请求体")
    missing = require_fields(data, "post_id", "content")
    if missing:
        return make_response(400, f"缺少必填字段: {', '.join(missing)}")
    if len(data["content"]) > 500:
        return make_response(400, "评论不能超过 500 字")
    if db.get_post_by_id(data["post_id"]) is None:
        return make_response(404, "帖子不存在")
    comment_id = _ext.create_comment(user_id=g.current_user_id, post_id=data["post_id"], content=data["content"], reply_to=data.get("reply_to", ""))
    return make_response(200, "评论成功", {"comment_id": comment_id})

# --- 数据接口：获取评论列表 ---
# 功能描述：
#   获取某篇帖子下的所有评论，按综合评分排列（新评论和点赞高的优先），
#   支持分页显示。每条评论附带评论者的昵称和头像信息，前端可以直接展示。
#   不需要登录就可以查看。
@app.route("/api/comments/<int:post_id>", methods=["GET"])
def api_comments_list(post_id):
    page = request.args.get("page", 1, type=int)
    size = request.args.get("size", 20, type=int)
    page = max(page, 1)
    size = min(size, 50)
    result = _ext.get_comments(str(post_id), page=page, size=size)
    for comment in result["comments"]:
        user = row_to_dict(db.get_user_by_id(comment.get("user_id")))
        if user:
            user.pop("password_hash", None)
            user["avatar"] = get_user_avatar_path(user["id"])
            user["background_image"] = get_user_background_path(user["id"])
        comment["user"] = user if user else {"username": "未知用户"}
        comment["like_count"] = comment.get("_like_count", 0)
        comment["content_html"] = render_markdown(comment.get("content", ""))
        comment.pop("_like_count", None)
    return make_response(data={"comments": result["comments"], "total": result["total"], "page": page, "size": size})

# --- 数据接口：删除评论 ---
# 功能描述：
#   需要登录后操作。删除一条指定的评论。
#   只有评论的原作者本人才能删除，其他人试图删除会收到"没有权限"的提示。
#   如果评论编号不存在，提示"评论不存在"。
@app.route("/api/comment/<comment_id>", methods=["DELETE"])
@login_required
def api_comment_delete(comment_id):
    comment = row_to_dict(db.get_comment_by_id(comment_id))
    if not comment:
        return make_response(404, "评论不存在")
    if comment.get("user_id") != g.current_user_id:
        return make_response(403, "只能删除自己的评论")
    _ext.delete_comment(comment_id)
    return make_response(message="删除成功")

# ===================================================================
# --- 数据接口：点赞切换 ---
# 功能描述：
#   登录用户对某个目标（帖子或评论）进行点赞或取消点赞。
#   这是一个开关式操作：如果之前没点赞，这次就是点赞；
#   如果之前已经点过赞了，这次就是取消点赞。
#   传入两个信息：点赞的目标类型（帖子还是评论）和目标编号。
#   执行后返回这次操作是"点了赞"还是"取消了赞"，
#   以及该目标当前最新的点赞总数。
#   前端可以拿这个总数直接更新页面上显示的点赞数字，
#   不需要再单独查询一次。
@app.route("/api/like/toggle", methods=["POST"])
@login_required
def api_like_toggle():
    data = request.get_json(force=True, silent=True)
    if not data:
        return make_response(400, "请提供 JSON 格式的请求体")
    missing = require_fields(data, "target_type", "target_id")
    if missing:
        return make_response(400, f"缺少必填字段: {', '.join(missing)}")
    if data["target_type"] not in ("post", "comment"):
        return make_response(400, "target_type 仅支持 post 或 comment")
    action = _ext.toggle_like(user_id=g.current_user_id, target_type=data["target_type"], target_id=str(data["target_id"]))
    like_count = _ext.get_like_count(data["target_type"], str(data["target_id"]))
    return make_response(data={"action": action, "like_count": like_count})

# --- 数据接口：我的点赞列表 ---
# 功能描述：
#   需要登录后操作。返回当前登录用户曾经点赞过的所有帖子，
#   按帖子发布时间从新到旧排列，支持分页显示。
#   用于"我点赞过的"页面展示。
@app.route("/api/like/list", methods=["GET"])
@login_required
def api_like_list():
    page = request.args.get("page", 1, type=int)
    size = request.args.get("size", 20, type=int)
    page = max(page, 1)
    size = min(size, 50)
    result = _ext.get_user_likes(g.current_user_id, page=page, size=size)
    return make_response(data={"posts": result["posts"], "total": result["total"], "page": page, "size": size})

# ===================================================================
# --- 数据接口：全局搜索 ---
# 功能描述：
#   不需要登录即可使用。支持两种搜索模式：
#     - 搜索帖子：按关键词匹配帖子的标题和正文内容。
#     - 搜索用户：按关键词匹配用户的昵称和学号。
#   搜索结果按发布时间从新到旧排列，支持分页显示。
#   如果搜索关键词为空，或指定的搜索模式不合法，返回提示。
#   搜索模式默认为搜索帖子。
@app.route("/api/search", methods=["GET"])
def api_search():
    query = request.args.get("q", "").strip()
    search_type = request.args.get("type", "post").strip()
    page = request.args.get("page", 1, type=int)
    size = request.args.get("size", 20, type=int)
    if not query:
        return make_response(400, "请输入搜索关键词")
    if search_type not in ("post", "user"):
        return make_response(400, "type 仅支持 post 或 user")
    page = max(page, 1)
    size = min(size, 50)
    if search_type == "post":
        all_posts = rows_to_list(db.get_all_posts())
        items = [p for p in all_posts if keyword_match(p.get("title", "") + " " + p.get("content", ""), query)]
        items.sort(key=lambda p: p.get("created_at", ""), reverse=True)
    else:
        all_posts = rows_to_list(db.get_all_posts())
        seen_ids = set()
        items = []
        for p in all_posts:
            uid = p.get("user_id")
            if uid not in seen_ids:
                seen_ids.add(uid)
                user = row_to_dict(db.get_user_by_id(uid))
                if user:
                    user.pop("password_hash", None)
                    items.append(user)
        items = [u for u in items if keyword_match(u.get("username", "") + " " + u.get("student_no", ""), query)]
    total = len(items)
    start = (page - 1) * size
    return make_response(data={"items": items[start:start + size], "total": total, "page": page, "size": size})

# ===================================================================
# --- 数据接口：公告相关 ---

@app.route("/api/announcements", methods=["GET"])
def api_announcements_list():
    page = request.args.get("page", 1, type=int)
    size = request.args.get("size", 20, type=int)
    page = max(page, 1)
    size = min(size, 50)
    all_announcements = rows_to_list(db.get_all_announcements())
    total = len(all_announcements)
    start = (page - 1) * size
    page_items = all_announcements[start:start + size]
    for a in page_items:
        a["time_display"] = relative_time(a.get("created_at", ""))
        a["content_html"] = render_markdown(a.get("content", ""))
    return make_response(data={"announcements": page_items, "total": total, "page": page, "size": size})

@app.route("/api/announcement/<int:announcement_id>", methods=["GET"])
def api_announcement_detail(announcement_id):
    a = row_to_dict(db.get_announcement_by_id(announcement_id))
    if not a:
        return make_response(404, "公告不存在")
    a["time_display"] = relative_time(a.get("created_at", ""))
    a["content_html"] = render_markdown(a.get("content", ""))
    return make_response(data=a)

@app.route("/api/announcement/create", methods=["POST"])
@login_required
def api_announcement_create():
    data = request.get_json(force=True, silent=True)
    if not data:
        return make_response(400, "请提供 JSON 格式的请求体")
    missing = require_fields(data, "title", "content")
    if missing:
        return make_response(400, f"缺少必填字段: {', '.join(missing)}")
    try:
        announcement_id = db.create_announcement(author_id=g.current_user_id, title=data["title"], content=data["content"])
    except PermissionError as e:
        return make_response(403, str(e))
    except ValueError as e:
        return make_response(400, str(e))
    return make_response(200, "公告发布成功", {"announcement_id": announcement_id})

@app.route("/api/announcement/<int:announcement_id>", methods=["PUT"])
@login_required
def api_announcement_update(announcement_id):
    if not db.get_announcement_by_id(announcement_id):
        return make_response(404, "公告不存在")
    data = request.get_json(force=True, silent=True)
    if not data:
        return make_response(400, "请提供 JSON 格式的请求体")
    missing = require_fields(data, "title", "content")
    if missing:
        return make_response(400, f"缺少必填字段: {', '.join(missing)}")
    try:
        db.update_announcement(announcement_id, g.current_user_id, data["title"], data["content"])
    except PermissionError as e:
        return make_response(403, str(e))
    except ValueError as e:
        return make_response(400, str(e))
    return make_response(message="公告修改成功")

@app.route("/api/announcement/<int:announcement_id>", methods=["DELETE"])
@login_required
def api_announcement_delete(announcement_id):
    if not db.get_announcement_by_id(announcement_id):
        return make_response(404, "公告不存在")
    try:
        db.delete_announcement(announcement_id, g.current_user_id)
    except PermissionError as e:
        return make_response(403, str(e))
    return make_response(message="公告删除成功")

# --- 数据接口：删除帖子（管理员） ---
@app.route("/api/post/<int:post_id>", methods=["DELETE"])
@login_required
def api_post_delete(post_id):
    post = db.get_post_by_id(post_id)
    if not post:
        return make_response(404, "帖子不存在")
    post = row_to_dict(post)
    is_owner = (post.get("user_id") == g.current_user_id)
    is_admin_user = db.is_admin(g.current_user_id)
    if not is_owner and not is_admin_user:
        return make_response(403, "只能删除自己的帖子")
    if is_admin_user and not is_owner:
        ban_content_signature(post.get("title", ""), post.get("content", ""))
    db.delete_post(post_id)
    return make_response(message="帖子删除成功")

# ===================================================================
# --- 程序启动 ---
# 功能描述：
#   当在命令行中运行 python control.py 时，执行以下步骤：
#   1. 在屏幕上打印平台名称和访问地址，方便开发者确认服务已启动。
#   2. 列出所有网页页面路径和数据接口前缀，方便开发时快速参考。
#   3. 启动 Web 服务器开始接收请求：
#      - 服务器监听本机的全部网络接口，同一局域网内的其他设备
#        也可以通过本机的 IP 地址访问。
#      - 监听端口号为 5000，如果这个端口被其他程序占用，
#        可以修改为其他端口号（如 8080）。
#      - 开启调试模式：开发阶段修改代码后服务器会自动重启，
#        同时在浏览器中出错时会显示详细的错误信息方便排查。
#        调试模式仅用于开发，正式上线部署时需要关闭。
if __name__ == "__main__":
    print("=" * 60)
    print("  校园分享平台 - CampusShare")
    print("  访问地址：http://localhost:5000")
    print("  页面：/ /login /register /new /logout /announcements")
    print("  API：/api/...")
    print("=" * 60)
    app.run(host="0.0.0.0", port=5000, debug=True)

# ========== 给前端队友(xiaozexi)的参考代码 ==========
# 以下是 user_profile.html 中头像/背景上传表单的参考 HTML，
# 队友可以根据视觉设计自由调整样式和位置。
#
# 放在 user_profile.html 中 {% if session.get('user_id') == user.id %} 分支里：
#
# <!-- 头像和背景图上传 -->
# <form method="POST" action="/user/media" enctype="multipart/form-data"
#       class="media-upload-form">
#     <label>更换头像</label>
#     <input type="file" name="avatar" accept="image/*">
#     <label>更换主页背景</label>
#     <input type="file" name="background_image" accept="image/*">
#     <button type="submit">上传</button>
# </form>
#
# 后端处理逻辑：
# - 路由：POST /user/media（见 page_user_upload_media 函数）
# - 文件保存到 static/uploads/avatars/ 和 static/uploads/backgrounds/
# - 文件名自动加时间戳+随机串防重名
# - 支持 jpg/jpeg/png/gif/webp 格式，单张不超过 5MB
# - 上传成功自动更新数据库 users 表的 avatar / background_image 字段
# - 同时更新 session["avatar"]，页面刷新后左侧栏头像自动更新
