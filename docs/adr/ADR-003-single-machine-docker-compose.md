# ADR-003: 单机 Docker Compose 部署

**状态**: 已接受  
**日期**: 2026-08-11  

## 背景

CampusShare 首发面向一个校园的几百名用户，部署在香港 2 vCPU、4 GB 内存、50 GB SSD 的 VPS 上。需要 HTTPS、反向代理、数据库、缓存、应用进程和备份任务协同运行。

## 决策

使用单机 Docker Compose 运行所有服务，不引入 Kubernetes 或多节点集群。

具体栈：
- **Caddy**: HTTPS 自动证书（Let's Encrypt）+ 反向代理，替代 Nginx 以减少配置复杂度。
- **Gunicorn**: Flask WSGI 服务器，多 worker（2-4），非 root 运行。
- **PostgreSQL 18.4**: 仅开放内部 Docker 网络，不暴露端口到公网。
- **Redis**: 共享限流和缓存，仅开放内部网络。
- **持久化上传卷**: Docker volume 挂载到应用容器。
- **定时备份任务**: 独立容器，每 6 小时执行 `pg_dump -Fc` + 上传卷快照，使用 restic 加密上传到异机对象存储。

## 理由

1. **资源匹配**: 2C4G 单机足以承载 200 活跃用户 / 30 RPS，无需多节点。
2. **运维简单**: 一个 `docker compose up -d` 启动全部服务，一个 `docker compose down` 停止。
3. **隔离性**: 每个服务在独立容器中运行，依赖和配置互不干扰。
4. **安全性**: PostgreSQL 和 Redis 仅内部网络可达，应用容器非 root 运行。
5. **Caddy 优势**: 相比 Nginx，Caddy 的 Caddyfile 配置更简洁，自动 HTTPS 证书管理开箱即用。

## 后果

- 单机故障会导致全站不可用；首发阶段接受此风险，后续可考虑主从复制。
- 备份必须异机存储，本机备份在磁盘损坏时无法恢复。
- Docker Compose 需要安装在 VPS 上，但不需要 Kubernetes 集群运维知识。
- 未来扩展到多机时需要重新设计服务发现和网络。
