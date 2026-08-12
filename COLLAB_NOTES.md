# 项目协作与后续 AI 改动注意事项

这份文档给队员和后续接手的 AI 使用。修改代码前请先看这里，避免把已经修好的约束改坏。

## 1. 运行与仓库约定

- 主入口固定是 `app.py`，不要再启动旧版 `control.py`。
- `app.py` 现在只剩 ~300 行的 `create_app` 风格薄壳；具体路由按业务子系统拆到 `blueprints/` 里 8 个模块，跨子系统共用的工具函数和常量放在 `app_utils/`。详见下方 §15。
- 数据库函数统一放在 `database.py`，页面路由尽量只负责接收参数、调用数据库函数、渲染模板。
- 真实 `.env`、`campus_notes.db`、`static/uploads/`、`.idea/`、虚拟环境目录不要提交到仓库。
- 新增依赖后必须同步更新 `requirements.txt`。
- 修改后至少运行：

```powershell
python -m py_compile app.py database.py
node --check static/site.js
```

## 2. 管理员与权限

- 管理员只允许学号 `25100081` 到 `25100085`。
- 判断管理员必须调用 `db.is_admin(user_id)`，不要在模板或路由里重新写一套判断。
- 管理员功能主要在 `/admin` 和 `/admin/notifications`。
- 管理员处理举报时会记录处理人，多个管理员同时处理时，后提交的人必须看到“已被其他管理员处理/正在处理”的提示。

## 3. 举报处理流程

- 用户举报后，`reports.status` 初始为 `pending`。
- 管理员点击“开始处理”后，状态变为 `in_review`，并写入 `handler_admin_id`。
- 管理员可以选择：
  - 删除被举报帖子或评论，状态变为 `deleted`。
  - 驳回举报，状态变为 `rejected`。
- 处理完成后必须通知三类人：
  - 举报人：告知举报处理结果。
  - 被举报内容作者：告知内容被举报以及处理结果。
  - 其他管理员：告知该举报已经由某位管理员处理完成。
- 删除内容前要先收集图片和附件路径，删除数据库记录后再清理文件，避免留下无效上传文件。

- 认领必须是原子的 `pending → in_review` 状态转换：最先认领者独占审核权，其他管理员看到?审核中｜管理员：XXX?并收到站内提示?此内容已在审核中?。
- 审核人可主动?放弃审核?，内容恢复 `pending`；不设自动超时。

## 4. 浏览量规则

- 帖子详情页刷新不能增加浏览量。
- 只有从列表、推荐、专题置顶、个人主页等入口点击进入时才增加浏览量。
- 入口链接需要带 `?source=list`、`?source=recommend`、`?source=topic-pin` 或 `?source=profile`。
- 详情页收到 `source` 参数后会先增加浏览量，再重定向到干净的 `/post/<id>`，避免用户刷新刷量。

## 5. 通知系统

- 普通用户通知中心是 `/notifications`。
- 管理员专用处理中心是 `/admin/notifications`。
- 管理员收到举报相关通知时，通知链接应跳到 `/admin/notifications`，不是普通帖子详情页。
- 举报闭环：发起举报时通知所有已注册站点管理员；处理完成后通知举报人、被举报内容作者和其余站点管理员。
- 树洞闭环：用户投稿时通知所有已注册树洞管理员；审批通过时通知投稿人并跳到发布后的帖子，驳回时通知投稿人并跳到 `/tree-hole/my`。
- 新增通知时使用 `db.create_notification()`，不要直接写 `notifications` 表。

- 树洞审核同样先原子认领：`pending → in_review`，只有认领者能通过、驳回或放弃审核。


### SQLite 并发约定

- 继续使用 SQLite，启动迁移时必须保持 WAL 日志模式。
- 每条连接均设置 5 秒 busy timeout 和 NORMAL 同步策略；短暂写锁竞争应等待，不能立即向用户暴露 database is locked。
- SQLite 仍然是单写入者，不要试图用并行写入绕过它；需要群发时用一个事务批量插入。
- 发布前运行 python -B tests/test_interactions.py；其中的 160 次混合读写测试是数据库层冒烟测试，不等同于真实 160 人业务流量。

## 6. AI 问答功能

- AI 浮窗由 `static/site.js` 中的 `ensureAiAssistant()` 动态生成。
- AI 只读取公开帖子、公开评论、公告和用户公开资料，不读取密码、密钥、举报和后台敏感数据。
- AI 欢迎语会读取左侧用户卡片里的用户名；不要把用户名写死。
- 部署机器需要在 `.env` 配置 `DEEPSEEK_API_KEY`，真实密钥不要写进代码或仓库。

## 7. 前端交互与样式

- 点赞、评论、回复等交互优先使用 AJAX 局部刷新，避免整页刷新。
- 局部替换评论区或操作区后，要重新绑定图片预览、按钮样式等前端增强逻辑。
- 按钮焦点样式不要使用浏览器默认黑框，统一使用青蓝色 `focus-visible` 样式。
- 回到顶部按钮在左下角，文案是“回到顶部”，不要写成“回到首页”。
- 帖子列表和推荐卡片必须考虑浏览器缩放，统计信息要允许换行，不能挤压标题或错位。

### 7.1 返回按钮统一规则（双轨返回）

页面里只允许两种「返回」入口，不要再凭直觉新增第三种：

1. **侧栏「🏠 返回首页」**：所有有侧栏的页面，在用户卡片下方、
   「发布帖子」按钮上方 `{% include "partials/sidebar_home_link.html" %}`。
   样式 `.sidebar-home-btn`（中性灰），目标永远是 `/`，文案永远是「返回首页」。
   首页本身不要 include 它。
2. **主体顶部「← 返回 / ← 返回 XX」**：通过 `{% include "partials/back_link.html" %}`
   渲染。`back_link` 由 `app_utils/back_link.py` 的 `inject_back_link()` context processor 根据
   `BACK_LINK_DEFAULTS[endpoint]` 自动注入；新增路由要去 `BACK_LINK_DEFAULTS` 加一行。
   文案规则：命中同站 referrer 显「← 返回」，命中默认上一级显「← 返回 XX」。

禁止事项：
- 不要再写 `<a href="javascript:history.back()">`，referrer 不可用时 JS 兜底会跳出站。
- 不要把 `data-back-history` 标记删掉或改成直接跳 href：
  命中同站 referrer 时 `static/site.js` 的 `setupBackLinks()` 会拦截点击改走
  `history.back()`（浏览器历史是"每按一次弹一格"的真栈）。这是修多级导航
  A→B→C→D 后「返回」在相邻两页间来回跳的循环 bug 的关键——
  纯 referrer 链接每次导航 Referer 都刷新，C 的「返回」→ D 后，
  D 的 referrer 又变成 C，永远回不到 A。href 仍是真实 URL，
  无 JS / 中键新开标签时退化为普通跳转；无标记的兜底链接不受影响。
- 不要再用 `.back-btn` 这个老 class 表示「返回」。
  「真正的返回」走 `.back-link`，「跳到另一个页面的导航」走 `.nav-link-btn`
  （视觉上带 → 箭头，和返回按钮一眼能分开）。`.back-btn` 已无残留，新代码也不要写。
- 不要在同一页面塞多个「返回 XX」按钮目标各不相同；侧栏返回首页 + 主体返回上一级，已经够了。

后端 helper：
- `resolve_back_target(default_href, default_label, ignore_paths=None)` 是底层；
  正常情况直接靠 `BACK_LINK_DEFAULTS` 即可，不需要每个路由手动调用。
- 如果某个路由想覆盖默认（例如根据查询参数走不同上一级），
  可以在 `render_template(..., back_link=resolve_back_target(...))` 显式传入。

## 8. 首页视觉增强（已移除"智能看板"）

- 首页原本有一个"校园智能看板"模块，集中展示站内统计和 AI 快捷问题；
  小组讨论后认为属于冗余功能，已删除：移除了 `app.py` 的 `smart_board` 计算、
  `index.html` 的 `.smart-board` section、以及 `style.css` 中
  `.smart-board* / .smart-metric-card / .smart-highlight-card / .smart-topic-strip`
  及配套 `@keyframes boardSignal`。
- `.ai-inline-trigger` 样式与 JS 绑定仍保留：它现在只服务于帖子详情页的
  "AI 总结本帖"和"AI 推荐追问"两个按钮，未来若有别的页面需要 AI 快捷入口，
  仍可直接复用这个 class + `data-ai-prompt`，由 `static/site.js` 统一处理，
  不要在模板里另外写一套 AI 请求逻辑。
- 帖子卡片增强（`.post-thumb`、`.post-feature-row`、`.post-feature-badge`）保留，
  仍要求首页每个帖子有 `images`、`has_attachment`、`has_poll`、`tag_badges` 字段。

## 9. 帖子详情页 AI 前置入口

- 帖子详情页 `templates/post_detail.html` 新增了 `AI 总结本帖` 和 `AI 推荐追问` 按钮。
- 这两个按钮不直接调用后端，而是通过 `.ai-inline-trigger` 交给全站 AI 浮窗处理。
- 后端 AI 仍然只走 `/api/ai/chat`，不要新增散落的 AI 接口，避免鉴权、限流和错误处理重复。
- 如果调整按钮文案，记得同步调整 `data-ai-prompt`，否则 AI 收到的问题和按钮显示可能不一致。

## 10. 个人主页内容画像

- 用户主页 `templates/user_profile.html` 新增了“个人内容画像”，展示常发专题、互动热度和代表帖子。
- 画像数据在 `blueprints/users.py` 的 `profile()` 路由里由已有帖子统计出来，没有新增数据库表。
- `user.top_topics` 来自用户公开帖子标签，`user.featured_post` 优先取主页置顶帖，没有置顶时取最近帖子。
- 后续如果要做更复杂的画像，可以优先扩展 `database.py` 的统计查询，避免在路由里做大量循环查询。

## 11. 数据库迁移

- 新字段要同时改：
  - `database.py` 的 `init_db_if_needed()` 迁移逻辑。
  - `schema.sql` 的新库初始化结构。
- 不要只改 `schema.sql`，旧数据库不会自动补字段。
- 不要在迁移里静默吞掉关键结构错误；至少保证核心表和字段能补齐。

## 12. 文案约定

### 「帖子」vs「主题」—— 重要，反复出错过

面向用户的页面文案里：
- 用户发布的那一篇内容 → **统一叫「帖子」**，永远不要叫「主题」「话题」「贴子」。
- 「主题」一词在本项目里**只允许用于分类语境**：侧栏「全部主题」、专题分类等，指的是"话题分类"。
- 已经多次出现"AI 把这里改回去"的情况，改前请先 grep 确认你不是把它改回去：
  ```powershell
  grep -rn "主题标题\|主题内容\|发布第一个主题\|请输入主题" templates/
  ```
  这条命令应该**永远返回空**。如果你看到自己改完后这条命令有命中，就是又改错了。

**正确文案对照表**（出现过的错误改法都列出来）：

| 位置 | ✅ 正确 | ❌ 错误（曾被改成这样） |
|---|---|---|
| 首页空状态 | 还没有帖子，快来发布第一个**帖子**吧！ | 还没有帖子，快来发布第一个**主题**吧！ |
| `new_post.html` 标题输入框 placeholder | 请输入**帖子**标题，最多 200 字 | 请输入**主题**标题，最多 200 字 |
| `new_post.html` 内容输入框 placeholder | 请输入**帖子**内容... | 请输入**主题**内容... |
| 删除确认 | 确定删除这篇**帖子**吗？ | 确定删除这个**主题**吗？ |
| 侧栏导航 | 全部**主题** ← 这里 **保留「主题」** | 全部帖子 |
| 标签 / 专题筛选 | 浏览**专题**：xxx | 浏览**主题**：xxx |

规则一句话：**用户产出的内容叫「帖子」，分类系统叫「主题/专题/标签」。**

### 其它文案约定

- 管理员相关文案要明确写出处理状态、处理管理员和处理结果。
- 面向用户的错误提示要说清楚原因，不要只显示「网络异常」。
- 提示语避免空洞口号（如「努力加载中…」），优先说清楚正在做什么。


## 13. 账号体系与角色

特殊学号段（实际不分配给真实学生，仅保留给管理用账号）：

| 学号段 | 角色 | 权限 |
|---|---|---|
| 25100001 – 25100080 | 普通用户 | 发帖、评论、点赞、投稿到树洞、关注/被关注 |
| 25100081 – 25100085 | 站点 admin | 普通用户全部 + 发公告 + 删除任何帖子/评论 + 处理举报 + 管理后台 |
| 25100086 – 25100090 | 树洞管理员（对外统一署名「🌳 树洞君」） | 内部各自有真实昵称，对外发出的所有树洞贴/公告署名都是「🌳 树洞君」。**不能发普通帖**，**不能投稿到树洞**（避免自审自批）。可以审批/发布/删除树洞投稿，可以发树洞公告 |

判断角色仍然统一走 `database.is_admin(user_id)` 系列函数；新增 `is_tree_hole_admin(user_id)`，**两者互斥**。

### 关于「邀请码」（**已实现 · 2026-06-16**）

81-90 段学号注册时必须凭一次性邀请码激活对应身份，**严格按 role 匹配段位**：

| 邀请码 role | 可注册的学号段 | 错配处理 |
|---|---|---|
| `site_admin` | 25100081 – 25100085 | 拒绝："该邀请码不适用于此学号段（仅站点管理员可用）" |
| `tree_hole_admin` | 25100086 – 25100090 | 拒绝："该邀请码不适用于此学号段（仅树洞管理员可用）" |

实现位置：

- `database.py`：
  - 表 `admin_invite_codes(code, role, created_by, created_at, expires_at, used_by, used_at)`
  - `create_admin_invite_code(created_by, role, ttl_hours=24)` 生成（站点管理员调用）
  - `consume_admin_invite_code(code, expected_role)` 原子消费（注册路由调用）
  - `_patch_invite_code_user(code, user_id)` 注册成功后回填 used_by
  - `list_admin_invite_codes(limit)` 给 /admin 面板用
  - `has_any_site_admin()` 给 bootstrap 例外用
- `blueprints/auth.py` register：81-90 段必须先 `consume_admin_invite_code` 才能 `create_user`
- `blueprints/admin.py` `POST /admin/invite-codes`：**只有 site_admin** 可以生成两种 role
- `templates/register.html`：JS 检测学号段，命中 81-90 时展开邀请码字段
- `templates/admin_dashboard.html`：「管理员邀请码」面板（生成 + 列表 + 复制）

**身份判定逻辑不变**：邀请码只是注册门槛。`is_admin()` / `is_tree_hole_admin()`
仍然只看学号段，所以现有所有权限判定 import / 调用点都不需要改。

**bootstrap 例外**：`admin_invite_codes` 表里没有任何邀请码且数据库中还没有任何站点
管理员账号时，81-85 段第一次注册可免邀请码（解决"第一个 admin 没人能给他生成码"
的鸡生蛋问题）。一旦有了 81-85 段账号或生成过任意邀请码，此例外永久失效。

**默认参数**：码长度 = `secrets.token_urlsafe(12)`（约 16 字符），TTL 默认 24 小时。

**演示路径**（30 秒）：
1. 登 `25100081` → `/admin` → 「管理员邀请码」面板
2. 选「树洞管理员」→ 生成 → 复制
3. 退出 → `/register` 用 `25100087` → 粘贴邀请码 → 注册成功
4. 反面演示：同一个码再用一次 → 提示"已被使用"


## 14. 演示账号（campus_notes.db 已纳入版本控制）

**为方便队友 clone 之后立即能登录体验**，本仓库连同演示数据库 `campus_notes.db` 一起提交。
所有下面列出的账号密码统一为 **`demo123`**。

> ⚠️ 这是课程演示用账号，不能用在生产部署。线上部署时必须先重置所有密码、或者直接清空 `campus_notes.db` 重新初始化。

| 学号（登录用） | 昵称 | 密码 | 角色 | 可以做什么 |
|---|---|---|---|---|
| `25100001` | user1 | demo123 | 普通用户 | 发帖、评论、点赞、关注、向树洞投稿 |
| `25100061` | 小爱同学 | demo123 | 普通用户 | 同上；当前已有 1 条已通过的树洞投稿 |
| `25100062` | 波波头 | demo123 | 普通用户 | 同上 |
| `25100063` | 卡卡西 | demo123 | 普通用户 | 同上 |
| `25100081` | francis | demo123 | **站点管理员** | 普通用户全部 + 发公告 + 删除任何帖子/评论 + 处理举报 + 进 `/admin` 管理后台 |
| `25100086` | 树洞君小桃 | demo123 | **树洞管理员** | 审批/发布/删除树洞投稿（`/admin/tree-hole`），但**不能发普通帖、不能投稿树洞** |
| `25100099` | 🌳 树洞君 | — | **系统虚拟账号** | 不可登录（密码哈希为哨兵）。所有审批通过的树洞投稿以这个账号身份发出 |

如果需要更多树洞管理员账号演示分权效果，可注册学号 `25100087–25100090`（注册后即自动获得树洞管理员身份；邀请码功能尚未上线，见 §13）。

### 想从干净状态开始？

把 `GBU_campus_notes/campus_notes.db` 删掉再启动 `app.py`，会自动重建空库（仅留必要表结构，没有任何用户）。这种状态下你需要自己注册账号。


## 15. 项目结构（拆 Blueprint 之后）

```
GBU_campus_notes/
├── app.py                  ← ~300 行 create_app 风格薄壳
│                             启动期初始化 + Flask 配置 + 全局钩子 + 注册 blueprint
├── database.py             ← 全部数据库读写函数
├── app_utils/              ← 跨 blueprint 共享的工具函数 / 常量 / 单例
│   ├── constants.py        ← POST_TAGS / 上传目录 / 限额 / TOPIC_STYLE_MAP
│   ├── runtime_state.py    ← 进程内可变单例（封禁签名 / AI 限流桶 / 头像 seed 缓存）
│   ├── time_text.py        ← row_to_dict / safe_int / parse_time / relative_time / keyword_match
│   ├── markdown.py         ← render_markdown
│   ├── tags.py             ← normalize_post_tags / split_post_tags / get_topic_meta / split_post_images
│   ├── greetings.py        ← 时间感知问候 build_user_greeting
│   ├── csrf.py             ← get_csrf_token / csrf_field
│   ├── uploads.py          ← 全部 save_/delete_/cleanup_/collect_ 系列 + 文件名校验
│   ├── avatars.py          ← 头像路径解析 + 自动头像 SVG
│   ├── notifications.py    ← notify_post_owner / notify_comment_owner / notify_admins / notify_tree_hole_admins
│   ├── anonymity.py        ← 匿名树洞脱敏 mask_post_for_view / mask_comment_for_view
│   ├── hot_strip.py        ← 首页热门栏算法 build_hot_strip / mask_hot_strip_sections
│   ├── back_link.py        ← 主体「返回」按钮 BACK_LINK_DEFAULTS + inject_back_link
│   ├── auth_helpers.py     ← require_login_or_json / _safe_next_target / LOGIN_PROMPT_TEXTS
│   ├── ban.py              ← ban_content_signature / is_content_banned
│   ├── reports.py          ← report_target_label / build_admin_report_view（举报视图工具）
│   └── ai_client.py        ← DeepSeek 调用 + 限流 + AI 上下文构建
└── blueprints/             ← 路由按业务子系统拆分；端点名 = "<bp>.<func>"
    ├── auth.py             ← /login + /register + /logout
    ├── core.py             ← / + /tag/<...> + /hot/<...> + /avatar/auto/<token>.svg
    ├── users.py            ← /user/* + /follow/* + /notifications + 签名/头像上传
    ├── announcements.py    ← /announcements + /announcement/*
    ├── posts.py            ← /new + /post/* + /comment/* + /like/* + /poll/* + /report/*
    ├── tree_hole.py        ← /tree-hole/* + /admin/tree-hole/*
    ├── admin.py            ← /admin + /admin/notifications + /admin/report/*
    └── ai.py               ← /api/ai/chat
```

### 新增功能时找对应模块

- **新增路由** → 找业务最贴近的那个 blueprint 加 `@bp.route`；不要往 `app.py` 加。
- **新增工具函数** → 进 `app_utils/` 对应主题模块（注意 `runtime_state.py` 是给共享可变单例的，不要在那里写函数）。
- **新增模板上下文 / before_request 钩子** → 全局生效的留在 `app.py`，单 bp 用的可放对应 blueprint 模块顶部。
- **跨 blueprint 用的小 helper**（例如 `reports.py` 的 `report_target_label` 同时被 posts 和 admin 用）→ 放 `app_utils/` 而不是某个 blueprint 内部，避免 blueprint 互相 import。

### 端点命名

所有 `url_for(...)` 必须用新的 `"<bp>.<func>"` 形式：
- `core.index` / `core.tag` / `core.hot_section`
- `auth.login` / `auth.register` / `auth.logout`
- `posts.new` / `posts.detail` / `posts.comment` / `posts.like` / `posts.report`
- `users.profile` / `users.follow` / `users.notifications`
- `announcements.list` / `announcements.detail` / `announcements.new`
- `tree_hole.index` / `tree_hole.submit` / `tree_hole.admin`
- `admin.dashboard` / `admin.notifications` / `admin.resolve_report`
- `ai.chat`

旧的 `page_xxx` / `api_ai_chat` 端点名已经全部下线，不要再用别名。


## 16. 帖子编辑（**已实现 · 2026-06-16**）

编辑入口：帖子详情页右上角，**仅作者本人 + 非匿名贴**才渲染。
管理员**不能**编辑别人的帖子（设计：管理员只能删，避免「管理员篡改言论」风险）。

可改字段：标题 / 正文 / 主题标签（≤3 个）/ 图片（追加、勾选保留旧图）
不可改字段：
- 附件：发帖时唯一上传，编辑不能换/删，需更换请删帖重发
- 投票：已有投票只能整体删除（独立按钮），原本没投票时**不能**新增（避免事后偷加投票引导舆论）
- 匿名标签：永远只能由「树洞君」代发，`update_post` 内置不变量阻断
- 浏览量 / 点赞 / 创建时间：显然不能动

数据层：
- `posts.edited_at TIMESTAMP`：作者编辑后写入，详情页用 `relative_time` 渲染"最后编辑 X 前"印记
- `db.update_post(post_id, user_id, ...)` 强制 `WHERE id=? AND user_id=?` 鉴权，任何非作者调用 rowcount=0
- `db.delete_poll_by_post(post_id, user_id)` 同样按作者鉴权

路由（在 `blueprints/posts.py`）：
- `GET/POST /post/<id>/edit` → `posts.edit`
- `POST /post/<id>/poll/delete` → `posts.delete_poll`
- 鉴权统一走 `_guard_post_edit(post_id)` helper：未登录 / 非作者 / 树洞贴 → 直接 redirect

模板：`templates/new_post.html` 用 `{% if edit_mode %}` 双用。编辑模式下：
- title / h1 / 提交按钮文案切「编辑帖子」「保存修改」
- 投票区不渲染创建表单；如果原帖有投票，只渲染只读摘要 + 独立的「删除投票」按钮（必须在外层 `<form>` 之外，HTML 不允许嵌套 form）
- 图片区渲染「现有图片」勾选网格，未勾选的旧图在保存后从磁盘删除

不变量提醒（改这里的代码前请先看）：
- 编辑路径必须经过 `is_content_banned()` 校验，防止"先发干净的→编辑成违规"
- 编辑不触发通知（评论你的人不关心你改了错别字）
- 编辑后旧举报记录保留不重置（设计：依靠重新举报兜底，不联动）
- 树洞贴永远禁止编辑，哪怕真实投稿人；要改只能让树洞管理员删后重投


## 17. 评论 @ 功能 + 私聊评论（**已实现 · 2026-06-16**）

评论里输入 `@昵称 ` 能触发候选下拉补全；命中候选时，该评论自动发一条 `mention` 通知，
并把文本渲染成指向 `/user/<id>` 的链接。可选勾选「🔒 仅 @ 的人可见」让本条变成私聊评论。

### 适用范围（强约束）

- ✅ 普通帖：@ + 私聊都可用
- ❌ **匿名树洞贴：一律禁用**
  - 前端：候选名单为空 → 不渲染勾选框 / 不触发下拉
  - 后端：`blueprints/posts.py` `comment()` 路由对匿名贴显式 reject，
    返回 flash「匿名树洞贴不支持 @ 和私聊评论」+ 302 跳回详情
  - DB：`list_post_participants(post_id)` 对 `tags` 含「匿名」的帖永远返回 `[]`

### 候选名单

- = 楼主 + 已评论过的用户（去重，按最近发言时间倒序）
- **不暴露全站用户**，防止 @ 框变成爬取工具或骚扰向量
- 由 `database.list_post_participants(post_id)` 提供，
  通过 `<section.comment-section data-mention-candidates="...">` JSON 透给 site.js

### 私聊评论的可见性

整段判定集中在 `blueprints/posts.py` 的 `_build_comments_view()`：

| 角色 | 能看到吗 | 备注 |
|---|---|---|
| 评论作者本人 | ✅ | |
| 任一被 @ 的用户 | ✅ | |
| 站点 admin（`is_admin`） | ✅ | 渲染 `.private-admin-banner` 红色提示 |
| 楼主 | ❌（除非楼主被 @） | 私聊语义的核心 |
| 其它评论者 / 未登录 / 树洞 admin | ❌ | 整条不入 comment 列表 |

**子评论不继承父评论的私聊状态**——子评论默认公开，要私聊必须在回复表单里
重新勾选。这是为了避免「父评论作者偷偷让子评论也变私聊」造成的歧义。

### 通知规则

- 被 @ 的每个用户都收到一条 `mention` 通知；同条评论重复 @ 同一人只发 1 条
- **私聊评论不发**「楼主有新评论」/「父评论被回复」通知（私聊语义的核心）
- 公开评论 + @：除了 `mention` 通知，仍按既有规则发 `comment_post` / `reply_comment`，
  但路由层用 `already_notified` 集合去重，避免楼主同时是被 @ 的人时收到 2 条

### 数据库

- `comments.private_to_mentions INTEGER NOT NULL DEFAULT 0`
- 新表 `comment_mentions(id, comment_id, user_id, created_at)`，
  `UNIQUE(comment_id, user_id)`，级联删除
- 都已加进 `schema.sql` 和 `database.py` 的迁移逻辑

### 渲染：@昵称 → 链接

- `app_utils/markdown.py` 新增 `render_comment_markdown(text, mentions)`：
  先正常 render，再把命中 `mentions` 列表的 `@昵称` 替换成
  `<a href="/user/<id>" class="mention">@xxx</a>`
- 未命中的 `@xxx` 留作纯文本（拼错 / 退出 / 不是本帖参与者）
- 跳过 `<a>` / `<code>` / `<pre>` 区段，防止误伤代码块或已存在链接

### 关键不变量（改前必看）

- 「私聊评论必须至少 @ 一个有效用户」由 `db.create_comment()` 在最底层兜底
  抛 `ValueError`，前端 / 路由层都拦但 DB 层是最后一道防线
- 私聊评论的 admin 可见 banner（`.private-admin-banner`）必须保留，
  这是 admin「以管理员身份审阅」的明示，不能为了 UI 美感悄悄去掉
- 不要把 `data-mention-candidates` 加到非评论页，否则会暴露候选名单
- 树洞贴禁用 @ 是 1) 候选名单为空 + 2) 路由层 reject 双重保险，
  改任何一处之前请同时确认另一处


## 18. 「小浪」AI 机器人账号（**已实现 · 2026-06-17**）

评论里 `@小浪` 会触发 DeepSeek 调用，由它落库一条回复挂在触发评论下方。
对应账号：学号 `25100098`，昵称 `小浪`（**纯文本，不带 emoji** —— 详见
不变量部分），密码哈希哨兵 `!disabled:bot_xiaolang!`，不可登录。

### 适用范围（强约束）

- ✅ 普通帖：@小浪 触发回复
- ❌ **匿名树洞贴：不触发**
  - `list_post_participants` 对树洞贴返回 `[]`，候选名单空 → 前端不显示 bot
  - 即便用户绕过候选直接写 `@小浪`，路由层在树洞贴上对 `@ + 私聊` 都已统一 reject
  - bot 模块内部也通过 mention_user_ids 是否含 bot_id 来决定触发，
    树洞贴里 mention_users 永远是 [] → 自然不触发

私聊评论中 `@小浪` 仍可触发，但小浪的子回复必须继承“仅 @ 的人可见”：回复记录把
触发者作为可见对象，不能把私聊内容或其语义带到公开评论区。

### 触发条件（在 `posts.py comment` 路由末尾）

```python
if should_trigger_for_comment(commenter_id, [u["id"] for u in mention_users]):
    post_bot_reply(post_id, comment_id, content, actor_name)
```

`should_trigger_for_comment` 检查两条：
1. mention_user_ids 含 bot 的 user_id
2. **评论作者本人不是 bot**（防自我循环，bot 不会被 bot 自己触发）

### AI 上下文

bot.py 默认只喂：
- 当前帖的标题/作者/标签/正文（截断）
- 触发评论的公开父链 + 继续回复的公开子树（不含触发评论本身，它单独提供）
- 其他最多 6 条近期公开评论（与分支分开，不含私聊评论）
- 触发评论本身 + 触发人昵称 + 服务端意图分类

仅当用户明确问「站内有没有相关内容」（或同类表述）时，
才检索跨帖的**公开**资料。检索命中的原帖链接以 Markdown 链接附在小浪回复末尾的「资料」下；
没有命中则回「站内暂无相关资料。」。

### 限流

`runtime_state.BOT_TRIGGER_TIMESTAMPS` 单例 deque，全局桶。
默认每小时 30 条，可用环境变量 `BOT_HOURLY_LIMIT` 覆盖。
超出时落一条降级文案"我这边一小时上限到了"，不报错。

### 失败兜底（永不抛异常）

- AI_ENABLED=0 / DEEPSEEK_API_KEY 未配：落「我现在没接 DeepSeek 服务」
- DeepSeek 返回错误：落「我刚才没接通 AI 服务」+ 把错误信息括号附上
- DeepSeek 返回空：落「AI 这次返回了空，我也不知道说啥」
- 任何异常一律咽下记日志，**不影响用户评论提交的主流程**

### 人格 prompt（BOT_PERSONA in bot.py）

像一个会接梗、偶尔吹牛的校园讨论参与者，不卖萌、不胡编。
具体规则见 BOT_PERSONA 字符串。改前请保留这些点：
- 首次轻松互动可以用一两句话接梗；不解释笑话、不找补
- 同一用户在同帖再次追问，或者明确求助，必须认真回答
- 不要客套开场白 / hashtag / @，不要复述用户的话
- 不要自己加「小浪：」前缀（已在解析后兜底剝离）
- 不知道就直说，不编造站内资料或用户信息

### 关键不变量（改前必看）

- **bot 昵称必须是纯文本，不能含 emoji**。原因：`app_utils/mentions.py` 的
  `_MENTION_PATTERN` 字符类是 `[A-Za-z0-9_一-龥]`，emoji 在 BMP 之外
  匹配失败，导致 `@小浪` 解析不到。视觉上的 🌊 由前端/头像 SVG 负责。
- bot 是普通 user 角色（不是 admin，不是 tree_hole_admin），
  能被管理员删评论 / 被举报；这是有意的，演示"AI 翻车"也能用举报流程兜底
- 候选名单里 bot 永远排在末尾（除非 bot 在贴里"发过言"——目前只会在被 @ 时
  作为回复出现，所以正常情况下 bot 不在按"最近发言"排序的 candidate 列表里，
  代码末尾 append 后自然就排末位）
- 全局限流桶是**进程内**的，多 worker 部署会失效。课程演示场景是单进程，
  但上线前要换 Redis / SQLite 计数


## 19. 生产化改造（Phase 7，2026-08-12）

### 19.1 架构变更总览

项目从 SQLite 单文件数据库迁移到 **PostgreSQL 18.4 + Redis 7 + Docker Compose** 生产架构。核心变更：

- **数据层**：SQLite → PostgreSQL 18.4 + SQLAlchemy 2 ORM + Alembic 迁移
- **缓存/限流**：进程内字典 → Redis 7 共享存储
- **WSGI**：Flask dev server → Gunicorn（4 worker, gthread, tini PID 1）
- **反代/TLS**：无 → Caddy 2（自动 HTTPS, HTTP/3）
- **部署**：手动 → Docker Compose 全栈编排
- **备份**：无 → pg_dump + tar + restic，每 6 小时

### 19.2 服务层架构（重要）

**所有数据库访问必须通过服务层**（`campusshare/services/`），禁止在 blueprint / app_utils / CLI 中直接使用 `db.session` 或 `get_db_connection()`。

服务层文件按领域拆分：
- `post_service.py` — 帖子 CRUD + 分页 + 搜索
- `comment_service.py` — 评论 CRUD + 私聊评论
- `like_service.py` — 点赞
- `user_service.py` — 用户 + 封禁/解禁
- `report_service.py` — 举报
- `moderation_service.py` — 软删除 + 恢复 + 清理
- `audit_service.py` — 审计日志
- `invite_service.py` — 邀请码（原子事务）
- 其他：announcement / follow / notification / poll / search / topic_pin / tree_hole / admin

`database.py` 保留为委托层，转发到对应服务函数，确保向后兼容。

### 19.3 Alembic 迁移（唯一 schema 权威）

- `create_app()` **不再自动建表**（已移除 `db.create_all()`）
- 表结构变更必须通过 `flask db migrate` + `flask db upgrade`
- 初始迁移：`4811a7bc1cbb_initial_schema_with_production_hardening.py`
- SQLite PRAGMA（WAL / synchronous=NORMAL）仅在 SQLite 连接上执行
- 生产必须设置非空 `SECRET_KEY`，否则 `create_app()` 抛 `RuntimeError`

### 19.4 软删除与审核

- 帖子/评论删除改为**软删除**（设置 `deleted_at` / `deleted_by`），不再硬删除
- 删除评论时整棵子树一起软删除
- 管理员可恢复帖子/评论（`restore_post` / `restore_comment`）
- 30 天以上的已删除记录可由 CLI 清理：`flask purge-deleted --dry-run`
- 举报结案使用事务：保存内容快照 + 软删除内容 + 写审计日志 + 更新举报状态

### 19.5 用户封禁

- 封禁设置 `users.status = 'banned'` + `banned_at` / `banned_reason` / `banned_by`
- 封禁用户**无法登录**（登录路由检查状态）
- 已登录的封禁用户**下次请求立即失效**（`before_request` 钩子检查）
- 管理员和系统虚拟账号**不可封禁**
- 所有封禁/解禁操作写审计日志

### 19.6 审计日志

审计日志记录以下操作：
- 封禁/解封用户
- 删除/恢复帖子
- 删除/恢复评论
- 举报结案/驳回

审计日志存储在 `audit_logs` 表，包含操作者、目标类型/ID、操作类型、内容快照、时间戳。

### 19.7 安全加固

- **CSP**：nonce 型 `script-src`，每个请求生成随机 nonce，内联脚本必须携带 nonce 属性
- **CSRF**：令牌在登录时轮换，支持 `X-CSRF-Token` 请求头（JSON API）
- **Host 头校验**：`TRUSTED_HOSTS` 配置 + `init_trusted_host_check` 中间件
  - 注意：Werkzeug 内置 `request.host` 也使用 `app.config['TRUSTED_HOSTS']`
  - 测试/开发环境自动清空 `TRUSTED_HOSTS` 以禁用校验
- **ProxyFix**：`x_for=1, x_proto=1`，信任 Caddy 最后一跳
- **限流**：登录 10次/分钟 + 30次/10分钟，使用 Redis 共享存储
- **安全头**：HSTS / X-Frame-Options / X-Content-Type-Options / Referrer-Policy / Permissions-Policy
  - 由 Flask `security.py` 统一设置，Caddy **不重复设置**（避免冲突）

### 19.8 上传目录拆分

- `PUBLIC_UPLOAD_ROOT`（默认 `static/uploads`）：帖子图片、公告图片、头像、背景图
  - 由 Flask static 直接服务，Caddy 对 `/static/` 设置长缓存
- `PRIVATE_UPLOAD_ROOT`（默认 `private`）：评论图片、附件
  - 不在 static 下，必须经过鉴权路由 `/media/` 访问
- Docker Compose 使用命名卷分别持久化

### 19.9 私密评论统一策略

`campusshare/policies/comment_visibility.py` 提供统一的私密评论可见性判定：

| 角色 | 能看到私密评论吗 |
|---|---|
| 评论作者本人 | ✅ |
| 被 @ 的用户 | ✅ |
| 站点 admin | ✅（渲染红色提示 banner） |
| 楼主（未被 @） | ❌ |
| 其他用户 / 未登录 | ❌ |

所有访问路径（帖子详情、点赞、举报、搜索、AI 上下文、通知）均通过此策略过滤。

### 19.10 Docker 部署

- **Dockerfile**：多阶段构建（base → app / backup），非 root 用户（UID 10001），tini PID 1
- **docker-compose.yml**：5 服务（postgres / redis / app / caddy / backup）
  - PostgreSQL / Redis 仅内部网络，不暴露端口
  - Caddy 暴露 80/443（含 HTTP/3 UDP）
  - 所有服务配置 healthcheck + 日志大小限制
- **docker-compose.override.yml**：开发覆盖（暴露 DB 端口、HTTP only、禁用 backup）
- **entrypoint.sh**：等待 PostgreSQL → `flask db upgrade` → `exec gunicorn`
- **backup.sh**：pg_dump -Fc + tar + restic + 校验 + 清理（保留最近 3 份本地 + restic 异机）
- **restore.sh**：支持 `--dry-run`，pg_restore --clean --if-exists + tar 解包 + 覆盖前备份

### 19.11 测试体系

10 个测试文件，243 条测试，**逐个运行**（避免全局状态冲突）：

| 文件 | 测试数 | 覆盖范围 |
|---|---|---|
| test_interactions.py | 75 | 核心交互链路 |
| test_app_factory.py | 7 | 应用工厂 + 配置 |
| test_migrations.py | 5 | Alembic 迁移 |
| test_registration_transactions.py | 10 | 邀请码注册事务 |
| test_private_comment_policy.py | 9 | 私密评论策略 |
| test_private_comment_media.py | 7 | 私密评论媒体 |
| test_upload_persistence.py | 11 | 上传持久化 |
| test_moderation.py | 27 | 软删除/封禁/审计 |
| test_security.py | 29 | CSRF/CSP/限流 |
| test_deployment.py | 63 | Docker/备份/健康检查 |

### 19.12 关键不变量（改前必看）

- **禁止直接 `db.session`**：所有数据库访问通过服务层函数
- **禁止 `db.create_all()`**：表结构由 Alembic 迁移管理
- **禁止 Caddy 设置安全头**：由 Flask `security.py` 统一设置（含 CSP nonce）
- **禁止硬删除帖子/评论**：使用软删除（`deleted_at`），30 天后才可清理
- **封禁用户立即失效**：`before_request` 钩子检查，不需等待 session 过期
- **测试环境禁用 Host 校验**：`TRUSTED_HOSTS = []` 在 TESTING/DEBUG 模式自动设置
- **所有写操作使用事务**：防止竞态条件
- **路由文件不可在中间件重构时修改**：中间件改动只影响 `campusshare/` 包
