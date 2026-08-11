"""限流策略定义。

按计划要求：
- 登录：账号与 IP 组合 5 次/10 分钟，校园 NAT 纯 IP 上限 50 次/10 分钟
- 注册：10 次/IP/小时
- 发帖：5 次/分钟且 30 次/小时
- 评论：10 次/分钟且 100 次/小时
- 举报：5 次/小时

在开发/测试环境中通过 RATELIMIT_ENABLED=False 禁用，不影响测试。
生产环境通过 Redis 后端共享限流状态。
"""

from flask_limiter import Limit

# --- 登录限流 ---
# 纯 IP 上限（校园 NAT 场景放宽）
LOGIN_IP_LIMIT = Limit("50 per 10 minutes", methods=["POST"])

# --- 注册限流 ---
REGISTER_LIMIT = Limit("10 per hour", methods=["POST"])

# --- 发帖限流 ---
POST_LIMITS = [
    Limit("5 per minute", methods=["POST"]),
    Limit("30 per hour", methods=["POST"]),
]

# --- 评论限流 ---
COMMENT_LIMITS = [
    Limit("10 per minute", methods=["POST"]),
    Limit("100 per hour", methods=["POST"]),
]

# --- 举报限流 ---
REPORT_LIMIT = Limit("5 per hour", methods=["POST"])

# --- AI 限流（首发默认关闭，保留配置） ---
AI_LIMITS = [
    Limit("3 per second", methods=["POST"]),
    Limit("12 per minute", methods=["POST"]),
]
