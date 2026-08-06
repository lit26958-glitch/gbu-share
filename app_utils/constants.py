"""项目级常量：路径、上传限制、专题列表、搜索/排序选项。

注意 BASE_DIR 是项目根目录（GBU_campus_notes/），定义为本模块所在目录的父目录。
所有路径常量都基于它推导。
"""

from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent


# 上传目录（绝对路径）
POST_IMAGE_UPLOAD_DIR = BASE_DIR / "static" / "uploads" / "posts"
POST_ATTACHMENT_UPLOAD_DIR = BASE_DIR / "uploads" / "attachments"
ANNOUNCEMENT_IMAGE_UPLOAD_DIR = BASE_DIR / "static" / "uploads" / "announcements"
COMMENT_IMAGE_UPLOAD_DIR = BASE_DIR / "static" / "uploads" / "comments"
USER_AVATAR_UPLOAD_DIR = BASE_DIR / "static" / "uploads" / "avatars"
USER_BACKGROUND_UPLOAD_DIR = BASE_DIR / "static" / "uploads" / "backgrounds"

# 保存到数据库里的静态路径前缀
POST_IMAGE_STATIC_PREFIX = "uploads/posts"
ANNOUNCEMENT_IMAGE_STATIC_PREFIX = "uploads/announcements"
COMMENT_IMAGE_STATIC_PREFIX = "uploads/comments"
USER_AVATAR_STATIC_PREFIX = "uploads/avatars"
USER_BACKGROUND_STATIC_PREFIX = "uploads/backgrounds"

# 默认头像路径：注意这里是 static 目录下的相对路径
DEFAULT_AVATAR_PATH = "avatars/default.png"

# 上传限制
ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp"}
ALLOWED_IMAGE_FORMATS = {
    "JPEG": (".jpg", "JPEG"),
    "PNG": (".png", "PNG"),
    "GIF": (".gif", "GIF"),
    "WEBP": (".webp", "WEBP"),
}
ALLOWED_ATTACHMENT_EXTENSIONS = {"zip", "7z", "rar", "tar", "gz", "tgz", "bz2", "xz"}
MAX_IMAGE_SIZE_BYTES = 5 * 1024 * 1024
MAX_ATTACHMENT_SIZE_BYTES = 20 * 1024 * 1024
MAX_POST_IMAGES = 3
MAX_ANNOUNCEMENT_IMAGES = 6
MAX_COMMENT_IMAGES = 3
MAX_POLL_OPTIONS = 10
POSTS_PER_PAGE = 20
POST_ATTACHMENT_TTL_DAYS = 14

# 匿名树洞标签：只要帖子 tags 里含有这个值，
# 就在所有面向其他用户的页面里把作者头像/昵称替换成稳定假名，
# 真实 user_id / 真实头像始终在数据库里、对管理员和本人可见。
ANONYMOUS_TAG = "匿名树洞"

# 发帖/侧边栏专题
# 注意：ANONYMOUS_TAG 不放进 POST_TAGS 里，
# 因为它在侧栏要独立成一个"非普通标签"的区块（紫色背景，介于公告和标签之间）。
# 发帖页会单独把这个 tag 显示在标签选择区，并加警告提示。
POST_TAGS = [
    "生涯规划",
    "求助&答疑",
    "校园生活",
    "课程学习",
    "技术讨论",
    "校园动态",
    "二手交易",
    "体育专区",
    "失物招领",
    "游戏开黑",
    "文化娱乐",
    "文件分享",
    "反馈",
]
# 用户发帖时实际可选的全部标签（普通 + 匿名树洞）
ALL_SELECTABLE_TAGS = POST_TAGS + [ANONYMOUS_TAG]
DEFAULT_POST_TAG = "校园生活"
MAX_POST_TAGS = 3
SEARCH_SCOPES = {
    "all": "全部搜索",
    "title": "仅搜索标题",
    "content": "仅搜索内容",
    "author": "搜索发帖人",
}
POST_SORT_OPTIONS = {
    "latest": "最新",
    "hot": "最热",
}
TOPIC_STYLE_MAP = {
    "生涯规划": ("🏃", "career"),
    "求助&答疑": ("✋", "help"),
    "校园生活": ("🏫", "life"),
    "课程学习": ("📚", "course"),
    "技术讨论": ("🧩", "tech"),
    "校园动态": ("🗓", "news"),
    "二手交易": ("🏷", "market"),
    "体育专区": ("⚽", "sports"),
    "失物招领": ("💧", "lost"),
    "游戏开黑": ("🎮", "game"),
    "文化娱乐": ("🌸", "culture"),
    "文件分享": ("📁", "files"),
    "反馈": ("💬", "feedback"),
    "匿名树洞": ("🌳", "anon"),
}
