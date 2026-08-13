# CampusShare RC2 单机部署

生产环境使用标准 PostgreSQL DSN（`postgresql://...`）。应用内部会自动转换为
SQLAlchemy 的 psycopg 驱动 URL，`pg_dump`、`pg_restore` 和 `psql` 继续直接使用
标准 DSN。

## 首次启动

```sh
cp deploy/.env.example deploy/.env
# 编辑 deploy/.env，至少替换 SECRET_KEY、POSTGRES_PASSWORD、DATABASE_URL、
# DOMAIN、PUBLIC_BASE_URL、TRUSTED_HOSTS、RESTIC_PASSWORD 和 COS 凭据。
docker compose --env-file deploy/.env -f deploy/docker-compose.yml build
docker compose --env-file deploy/.env -f deploy/docker-compose.yml up -d
docker compose --env-file deploy/.env -f deploy/docker-compose.yml ps
```

应用容器启动时会等待 PostgreSQL，并执行 `flask db upgrade`。首个管理员密码通过
隐藏提示输入，不进入 Shell 历史：

```sh
docker compose --env-file deploy/.env -f deploy/docker-compose.yml exec app \
  flask create-admin --student-no 25100081 --username 管理员
```

批量生成封闭内测邀请码：

```sh
docker compose --env-file deploy/.env -f deploy/docker-compose.yml cp \
  invites.json app:/tmp/invites.json
docker compose --env-file deploy/.env -f deploy/docker-compose.yml exec app \
  flask invites-import /tmp/invites.json --created-by 1 --ttl-hours 168 \
  --output /tmp/invites.csv
docker compose --env-file deploy/.env -f deploy/docker-compose.yml cp \
  app:/tmp/invites.csv ./invites.csv
docker compose --env-file deploy/.env -f deploy/docker-compose.yml exec app \
  rm -f /tmp/invites.json /tmp/invites.csv
```

明文邀请码只生成一次；导出后应从服务器安全删除临时文件。

## 健康检查

```sh
curl -fsS https://forum.example.com/health/live
curl -fsS https://forum.example.com/health/ready
```

## 备份与恢复演练

每个备份批次包含一个 PostgreSQL dump、公开上传归档、私密上传归档和
`manifest.env`。restic 每个快照只上传一个完整批次。

恢复先运行只读演练：

```sh
docker compose --env-file deploy/.env -f deploy/docker-compose.yml \
  --profile restore run --rm restore latest --dry-run
```

真实恢复是维护操作。先停止应用，再由一次性恢复容器以读写方式挂载上传卷：

```sh
docker compose --env-file deploy/.env -f deploy/docker-compose.yml stop app
docker compose --env-file deploy/.env -f deploy/docker-compose.yml \
  --profile restore run --rm restore latest
docker compose --env-file deploy/.env -f deploy/docker-compose.yml start app
```

对外发放邀请码前，必须完成一次真实备份、临时数据库验证和上传归档恢复演练。

## 上线负载烟雾测试

服务器和 HTTPS 就绪后，在另一台机器安装 k6 并执行：

```sh
k6 run -e BASE_URL=https://forum.example.com tests/load/k6_smoke.js
```

这是匿名只读容量门禁：脚本使用最多 50 个虚拟用户，以 10 RPS 持续 10 分钟；
错误率必须低于 1%，主要请求 P95 必须低于 1 秒，且不得丢弃迭代。重复注册、
重复点赞和重复认领审核由 CI 的真实 PostgreSQL 并发门禁覆盖；首批 5 人试运行时
仍需人工走完发帖、评论、私密回复、举报和管理审核流程。
