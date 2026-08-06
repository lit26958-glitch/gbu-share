"""app_utils 子包：跨 blueprint 共享的工具函数、常量、运行时状态。

按主题拆成多个子模块：
- constants:     POST_TAGS / 上传目录 / SEARCH_SCOPES / TOPIC_STYLE_MAP 等纯常量
- runtime_state: 进程内可变单例（BANNED_CONTENT_SIGNATURES 等）
- time_text:     parse_time / relative_time / row_to_dict 等纯文本/转型工具
- markdown:      render_markdown
- tags:          标签 / 专题相关
- csrf:          CSRF 令牌生成与校验
- greetings:     时间感知问候 build_user_greeting
- uploads:       图片 / 附件保存与清理
- avatars:       自动头像 + 头像路径解析
- notifications: 通知发送工具
- anonymity:     匿名树洞脱敏
- hot_strip:     首页热门栏算法
- back_link:     主体「返回」按钮 + BACK_LINK_DEFAULTS
- auth_helpers:  require_login_or_json + _safe_next_target 等
- ban:           被管理员删除的内容防再发布
- ai_client:     DeepSeek API 调用 + AI 上下文构建
"""
