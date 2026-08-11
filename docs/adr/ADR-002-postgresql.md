# ADR-002: 使用 PostgreSQL 作为生产数据库

**状态**: 已接受  
**日期**: 2026-08-11  

## 背景

当前应用使用 SQLite，存在以下生产级问题：

1. **单写者模型**: SQLite 在 WAL 模式下仍只允许一个写者，几十人同时点赞、评论、投票时会出现 `database is locked`。
2. **竞态条件**: 举报认领、树洞审批、点赞切换等"先查后写"操作在 SQLite 下无法靠行锁保证正确性。
3. **启动迁移冲突**: 多个 WSGI worker 同时执行启动迁移会产生竞态。
4. **类型限制**: SQLite 没有原生 `timestamptz`、`JSONB`、数组类型，时间存储为本地无时区字符串。

## 决策

生产环境使用 PostgreSQL 18.4 作为主数据库，通过 SQLAlchemy 2 抽象数据访问。

具体含义：
- 所有时间字段使用 UTC `timestamptz`。
- 开发和测试可使用 SQLite（SQLAlchemy 抽象层兼容），但生产必须使用 PostgreSQL。
- 数据库 schema 由 Alembic 迁移管理，禁止应用启动时自动改库。
- 利用 PostgreSQL 的行锁、条件更新和约束保证并发正确性。
- PostgreSQL 18 当前受官方支持至 2030 年，部署时固定最新安全补丁版。

## 理由

1. **并发安全**: PostgreSQL 的 MVCC 模型天然支持多写者并发，无需应用层加锁。
2. **数据完整性**: 外键约束、CHECK 约束、唯一约束在数据库层强制执行。
3. **运维成熟**: `pg_dump -Fc` 逻辑备份、PITR 时间点恢复、restic 异机加密备份方案成熟。
4. **SQLAlchemy 兼容**: 同一套模型代码可在 SQLite（测试）和 PostgreSQL（生产）上运行。

## 后果

- 需要引入 SQLAlchemy 2 + Alembic，数据访问层需要全面重构。
- 需要提供 SQLite 导入工具（虽然当前无真实数据，但保留可重复的迁移路径）。
- 开发环境可选择 SQLite 降低门槛，但需要在 CI 中跑 PostgreSQL 测试覆盖差异。
- PostgreSQL 需要在 Docker Compose 中运行，增加一个服务依赖。
