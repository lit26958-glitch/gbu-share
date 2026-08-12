# CampusShare 校园分享平台

GBU 校园同学的小型分享社区：发帖、评论、点赞、关注、公告、AI 问答、匿名树洞、举报后台一站搞定。

后端 **Flask + PostgreSQL 18.4 + Redis 7**，前端 Jinja 模板 + 原生 JS，生产部署使用 **Docker Compose**（Caddy + Gunicorn + PostgreSQL + Redis）。

## 快速开始

### 开发模式（本地 SQLite）

```powershell
cd GBU_ShareForum
pip install -r requirements.txt
python app.py
```

浏览器打开 `http://127.0.0.1:5000`

### 生产部署（Docker Compose）

```bash
cd deploy
cp .env.example .env
# 编辑 .env，填入 SECRET_KEY、POSTGRES_PASSWORD、DOMAIN 等

docker compose -f docker-compose.yml up -d
```

Caddy 自动申请 HTTPS 证书，服务启动后访问 `https://<你的域名>`。

详细部署说明见 [`deploy/`](deploy/) 目录。

## 演示账号

仓库附带 `campus_notes.db` 演示数据库（仅开发用，**不可用于生产**），所有账号密码统一为 `demo123`：

| 学号 | 角色 | 进去能干什么 |
|---|---|---|
| `25100001` | 普通用户 | 发帖、评论、点赞、关注、投稿树洞 |
| `25100081` | 站点管理员 | 普通用户全部 + 发公告 + 删帖 + 举报后台 `/admin` |
| `25100086` | 树洞管理员 | 审批/发布树洞投稿 `/admin/tree-hole` |

想从干净状态开始，删 `campus_notes.db` 再启动即可。

## 环境变量

开发环境可选配置，生产环境必须配置。参考 `deploy/.env.example`：

| 变量 | 说明 | 默认值 |
|---|---|---|
| `SECRET_KEY` | Flask session 密钥，生产必须设置 | 开发用默认值 |
| `DATABASE_URL` | PostgreSQL 连接串 | 本地 SQLite |
| `REDIS_URL` | Redis 连接串 | `redis://localhost:6379/0` |
| `DOMAIN` | 公开域名（Caddy 用） | — |
| `TRUSTED_HOSTS` | 可信主机列表（逗号分隔） | `localhost,127.0.0.1` |
| `PUBLIC_UPLOAD_ROOT` | 公开上传根目录 | `static/uploads` |
| `PRIVATE_UPLOAD_ROOT` | 私密上传根目录 | `private` |
| `AI_ENABLED` | AI 问答开关 | `0` |
| `PROXY_FIX_X_FOR` | 代理信任跳数 | `1` |
| `RATELIMIT_ENABLED` | 限流开关 | 开发关 / 生产开 |

## 当前功能亮点

**内容与社交**
- 帖子流：发帖、按专题筛选、高级搜索、排序、分页
- 多级评论 + 评论点赞 + 私聊评论（@提及 + 仅可见控制）
- 关注 / 粉丝 + 通知中心
- 个人主页：头像/背景裁剪上传、签名编辑、内容画像
- 公告中心：管理员发布/编辑/置顶

**匿名树洞（表白墙模式）**
- 用户投稿 → 树洞管理员审核 → 通过后由系统账号代发
- 楼主真实身份只对本人 + 管理员可见

**多媒体与互动**
- 帖子、评论、公告支持图片上传 + 灯箱预览
- 发帖可附带压缩包附件、创建投票

**智能体验**
- AI 浮窗（总结本帖 / 自由提问），只读公开内容
- @小浪 AI 机器人自动回复
- 时间感知问候、自动头像生成

**管理与安全**
- 举报后台：管理员认领、处理、删除被举报内容
- 软删除 + 30 天保留 + 管理员可恢复
- 用户封禁/解禁 + 审计日志
- CSRF 保护 + nonce 型 CSP + Host 头校验
- 限流（登录 10次/分钟，AI 按用户+IP 双维度）

**视觉与无障碍**
- 暗色模式、回到顶部、双轨返回按钮

## 项目结构

```
GBU_ShareForum/
├── app.py                  ← 应用入口，委托给 campusshare.create_app()
├── wsgi.py                 ← 生产 WSGI 入口（gunicorn 用）
├── database.py             ← 数据库委托层，转发到服务层
├── requirements.txt        ← 锁定依赖
├── campusshare/            ← 应用工厂 + 服务层 + 策略层
│   ├── __init__.py             create_app() 工厂
│   ├── config.py               环境配置（dev/prod/test）
│   ├── extensions.py           SQLAlchemy / Flask-Migrate / Limiter
│   ├── security.py             CSP nonce + TrustedHost + 安全头
│   ├── health.py               /health/live + /health/ready
│   ├── cli.py                  flask purge-deleted 等命令
│   ├── rate_limits.py          限流策略
│   ├── models/                 SQLAlchemy ORM 模型
│   ├── services/               服务层（按领域拆分）
│   ├── policies/               统一访问策略
│   ├── migrations_data/        数据迁移脚本
│   └── sqlite_importer.py      SQLite → PostgreSQL 迁移工具
├── blueprints/             ← 路由按业务子系统拆分
├── app_utils/              ← 跨 blueprint 共享工具函数
├── templates/              ← Jinja 模板
├── static/                 ← CSS / JS / 静态资源
├── migrations/             ← Alembic 迁移脚本
├── deploy/                 ← Docker 部署配置
│   ├── Dockerfile              多阶段构建（app + backup）
│   ├── docker-compose.yml      生产全栈编排
│   ├── docker-compose.override.yml  开发覆盖配置
│   ├── Caddyfile               HTTPS 反向代理
│   ├── entrypoint.sh           迁移 + 启动
│   ├── backup.sh               pg_dump + tar + restic
│   ├── restore.sh              --dry-run + pg_restore + tar
│   └── .env.example            环境变量模板
├── tests/                  ← 10 个测试文件，243 条测试
├── docs/adr/               ← 架构决策记录
├── COLLAB_NOTES.md         ← 协作约定（必读）
└── AI_SETUP.md             ← AI 问答部署说明
```

## 测试

```powershell
# 逐个运行（推荐，避免全局状态冲突）
python tests\test_interactions.py       # 75 条核心交互测试
python tests\test_app_factory.py         # 7 条应用工厂测试
python tests\test_migrations.py          # 5 条迁移测试
python tests\test_registration_transactions.py  # 10 条注册事务测试
python tests\test_private_comment_policy.py     # 9 条私密评论策略测试
python tests\test_private_comment_media.py      # 7 条私密评论媒体测试
python tests\test_upload_persistence.py         # 11 条上传持久化测试
python tests\test_moderation.py                 # 27 条审核测试
python tests\test_security.py                   # 29 条安全测试
python tests\test_deployment.py                 # 63 条部署验收测试
```

所有测试必须通过才合并。总计 **243 条测试**。

## 生产架构

```
Internet → Caddy (HTTPS/HTTP3) → Gunicorn (4 workers, gthread) → Flask app
                                     ↓
                              PostgreSQL 18.4 + Redis 7
```

- **Caddy**：自动 HTTPS、HTTP/3、反向代理、静态文件长缓存
- **Gunicorn**：4 worker + gthread，tini 作为 PID 1，非 root 运行
- **PostgreSQL 18.4**：WAL 模式，仅内部网络可达
- **Redis 7**：AOF 持久化，限流共享存储
- **Backup**：pg_dump -Fc + tar + restic，每 6 小时，保留 28h/14d/8w

## 协作约定

- **应用入口固定使用 `app.py`**，生产用 `wsgi.py`
- **路由按业务进 `blueprints/`，工具函数进 `app_utils/`**
- **所有数据库访问通过服务层**（`campusshare/services/`），禁止直接 `db.session`
- **数据库结构由 Alembic 管理**，`flask db upgrade` 迁移，不自动建表
- **接手代码前请先读 `COLLAB_NOTES.md`**

## DeepSeek AI 问答配置

在 `.env` 中配置：

```text
AI_ENABLED=1
DEEPSEEK_API_BASE=http://10.10.4.99:2025/v1
DEEPSEEK_API_KEY=your-school-deepseek-key
DEEPSEEK_MODEL=dsflash
```

AI 安全约束：只读公开内容，按 IP + 用户 ID 双维度限流，聊天记录不入库。详见 [`AI_SETUP.md`](AI_SETUP.md)。
