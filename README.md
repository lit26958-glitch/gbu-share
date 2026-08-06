# CampusShare 校园分享平台

GBU 校园同学的小型分享社区：发帖、评论、点赞、关注、公告、AI 问答、匿名树洞、举报后台一站搞定。后端 Flask + SQLite，前端用 Jinja 模板 + 原生 JS。

## 启动方式

```powershell
cd GBU_campus_notes
.\.venv\Scripts\python.exe app.py
```

浏览器打开：

```text
http://127.0.0.1:5000
```

> `control.py` 只保留兼容入口（启动 `app.py` 并打印迁移提示），不要再在 `control.py` 里加新代码。  
> 旧版单文件实现备份在 `legacy_control.py`，仅作历史参考。

### 想立刻登录看效果？

仓库里附带了 `campus_notes.db` 演示数据库，**所有演示账号密码统一是 `demo123`**：

| 学号 | 角色 | 进去能干什么 |
|---|---|---|
| `25100001` | 普通用户 | 发帖、评论、点赞、关注、投稿树洞 |
| `25100081` | 站点管理员 | 普通用户全部 + 发公告 + 删帖 + 举报后台 `/admin` |
| `25100086` | 树洞管理员 | 审批/发布树洞投稿 `/admin/tree-hole` |

完整账号表见 [`COLLAB_NOTES.md` §14](COLLAB_NOTES.md#14-演示账号campus_notesdb-已纳入版本控制)。想从干净状态开始，删 `campus_notes.db` 再启动即可自动重建空库。

> 想现场演示「管理员邀请码注册」？登 `25100081` → `/admin` → 「管理员邀请码」面板生成一个 → 复制 → 退出 → `/register` 用 `25100087` 粘贴邀请码注册。详见 [`COLLAB_NOTES.md` §13](COLLAB_NOTES.md#13-账号体系与角色)。

## 可选环境变量

可参考 `.env.example` 在 `GBU_campus_notes/.env` 中设置：

- `SECRET_KEY`：Flask session 密钥，必须改成随机字符串；非调试模式缺少它会拒绝启动。
- `DEBUG`：默认 `0`，本地调试需要详细错误页时设为 `1`。
- `PORT`：默认 `5000`。
- `AI_ENABLED` / `DEEPSEEK_*`：AI 问答配置，见本文档最后一节。

PowerShell 示例：

```powershell
$env:DEBUG="1"
$env:SECRET_KEY="your-local-random-secret"
.\.venv\Scripts\python.exe app.py
```

## 当前功能亮点

**内容与社交**
- 帖子流：发帖、按专题筛选、高级搜索（支持分词）、按"最新/最热"排序、分页浏览
- 多级评论 + 评论点赞 + 评论删除（作者/管理员）
- 关注 / 粉丝 + 通知中心
- 个人主页：头像/背景裁剪上传、签名编辑、内容画像（常发专题 + 代表帖）
- 公告中心：管理员发布/编辑/置顶；首页公告条幅

**热门栏**（替代了老版"每日推荐"）
- 首页三栏：🔥 今日热议 / 👍 本周最赞 / 🌱 新人发帖
- 每栏走不同算法，避免老爆款霸屏；详情页可查看完整列表

**匿名树洞（表白墙模式）**
- 用户投稿 → 树洞管理员审核 → 通过后由「🌳 树洞君」系统账号代发
- 楼主真实身份只对本人 + 管理员可见；评论作者实名展示，但可勾选"以投稿人身份评论"

**多媒体与互动**
- 帖子、评论、回复、公告都支持图片上传 + 灯箱预览
- 发帖时可附带压缩包附件（zip/7z/rar/tar.gz 等），适合分享课程资料
- 发帖时可创建投票，详情页直接参与

**智能体验**
- 发帖页根据标题/正文自动推荐专题标签（前端实时计算）
- 详情页右下角 AI 浮窗，可"总结本帖"或自由提问；AI 只读公开内容
- 时间感知问候（早安 / 期末加油 / 节日彩蛋）
- 自动头像：没上传头像的用户根据昵称生成稳定渐变 + 首字符 SVG

**管理与安全**
- 举报后台：管理员认领、处理、删除被举报内容；多管理员防并发处理
- 删除帖子时同步清理图片/附件，避免存储泄漏
- CSRF 保护：所有表单 POST 都校验 session token
- 删除过的不当内容会被签名记忆，禁止再次相同内容发布

**视觉与无障碍**
- 暗色模式（跟随系统 + 手动切换）
- 回到顶部按钮、双轨返回按钮（侧栏返首页 + 主体返上级）

## 项目结构

```
GBU_campus_notes/
├── app.py              ← ~300 行 create_app 风格薄壳；只做配置 + 注册
├── database.py         ← 全部 SQLite 读写函数
├── schema.sql          ← 新库初始化结构（含 14 张表 + 16 个索引）
├── blueprints/         ← 路由按业务子系统拆成 8 个模块
│   ├── auth.py             /login + /register + /logout
│   ├── core.py             / + /tag/<...> + /hot/<...> + /avatar/auto/<...>.svg
│   ├── users.py            /user/* + /follow/* + /notifications
│   ├── announcements.py    /announcements + /announcement/*
│   ├── posts.py            /new + /post/* + /comment/* + /like/* + /report/*
│   ├── tree_hole.py        /tree-hole/* + /admin/tree-hole/*
│   ├── admin.py            /admin + /admin/notifications + /admin/report/*
│   └── ai.py               /api/ai/chat
├── app_utils/          ← 跨 blueprint 共享的工具函数 / 常量 / 单例（17 个模块）
├── templates/          ← Jinja 模板
├── static/             ← CSS / JS / 静态图片 / 自动头像 SVG
├── tests/
│   └── test_interactions.py   ← 24 个集成测试，覆盖全部核心交互链路
├── COLLAB_NOTES.md     ← 协作约定（必读，详见下文）
└── AI_SETUP.md         ← AI 问答详细部署说明
```

## 协作约定

- **主入口固定使用 `app.py`**，不要再启动旧版 `control.py`。
- **路由按业务进 `blueprints/`，工具函数进 `app_utils/`**。不要往 `app.py` 塞业务代码。详见 [`COLLAB_NOTES.md` §15](COLLAB_NOTES.md#15-项目结构拆-blueprint-之后)。
- **数据库函数统一放在 `database.py`**，blueprint 只负责接收参数和渲染模板。
- **管理员账号只允许 `25100081`–`25100085`**；树洞管理员是 `25100086`–`25100090`。
- 新增表单字段时同步检查：blueprint 路由 + `database.py` 函数 + 模板 `name` 属性三处保持一致。
- **接手代码前请先读 `COLLAB_NOTES.md`**，里面记录了举报处理、浏览量规则、AI 安全约束、通知系统、上传清理、数据库迁移、文案约定（特别是「帖子」vs「主题」反复出错过）、账号体系等关键约束。

## 验证修改

提交前至少跑：

```powershell
.\.venv\Scripts\python.exe -m py_compile app.py
node --check static\site.js
.\.venv\Scripts\python.exe tests\test_interactions.py
```

集成测试覆盖了注册/登录/发帖/评论/点赞/关注/通知/举报/公告/管理后台/未登录护栏等 24 条核心链路，**必须全过**才合并。

## DeepSeek AI 问答配置

网站右下角的 AI 问答助手通过 OpenAI 兼容格式转发到学校部署的 DeepSeek。

推荐在 `GBU_campus_notes/.env` 写入：

```text
AI_ENABLED=1
DEEPSEEK_API_BASE=http://10.10.4.99:2025/v1
DEEPSEEK_API_KEY=your-school-deepseek-key
DEEPSEEK_MODEL=dsflash
```

`.env` 不会被提交到仓库；不配置 AI 时网站也能正常运行（AI 浮窗会提示服务暂未配置）。部署机必须配置自己的 `SECRET_KEY`，不要使用示例值。

PowerShell 示例：

```powershell
$env:AI_ENABLED="1"
$env:DEEPSEEK_API_BASE="http://10.10.4.99:2025/v1"
$env:DEEPSEEK_API_KEY="your-school-deepseek-key"
$env:DEEPSEEK_MODEL="dsflash"
.\.venv\Scripts\python.exe app.py
```

AI 安全约束：

- 只对登录用户开放，按 IP + 用户 ID 双维度限流。
- 聊天记录不入库。
- 只检索公开帖子、公开评论、公告和用户公开资料，不读密码、密钥、举报、后台敏感数据。
- 匿名树洞贴的真实作者也对 AI 屏蔽（`_scrub_anonymous_from_ai_context`）。
- 未配 `DEEPSEEK_API_KEY` 时 AI 浮窗显示"服务暂未配置"，不会 500。

更多 AI 配置细节见 [`AI_SETUP.md`](AI_SETUP.md)。
