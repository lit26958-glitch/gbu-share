"""进程内共享的可变单例。

不能在 import 时复制 —— 必须所有调用方都引用同一对象，否则修改不可见。
导入约定：`from app_utils.runtime_state import BANNED_CONTENT_SIGNATURES`。
"""

from collections import defaultdict, deque


# 管理员删除过的不当内容签名，防止完全相同内容再次发布
BANNED_CONTENT_SIGNATURES = set()


# AI 限流桶：(user_id, remote_addr) -> deque[timestamp]
AI_RATE_LIMIT_BUCKETS = defaultdict(deque)


# 「🌊 小浪」机器人限流桶：deque[timestamp]
# 全局共享一个桶（bot 是单体账号，没有 per-user/per-IP 维度），
# 上限走环境变量 BOT_HOURLY_LIMIT，默认 30/小时。
BOT_TRIGGER_TIMESTAMPS = deque()


# 自动头像 seed -> 真实昵称/学号 的映射，渲染 SVG 时用来回查
_AVATAR_SEED_CACHE = {}
