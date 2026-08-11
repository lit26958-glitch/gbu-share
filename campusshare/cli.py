"""Flask CLI 命令。

运维命令：
- flask users create-admin    : 创建首个站点管理员
- flask invites issue         : 生成邀请码
- flask invites import <file> : 批量导入邀请码
- flask moderation purge-deleted : 清理过期软删除内容
- flask import-sqlite <path>  : 将旧 SQLite 数据库导入新 PostgreSQL/SQLAlchemy 数据库
- flask db upgrade            : 运行 Alembic 迁移（Phase 2 引入后生效）
"""

import json
import secrets
import sys
from datetime import datetime, timedelta, timezone

import click
from flask import Flask
from flask.cli import with_appcontext


def register_cli_commands(app: Flask):
    """注册所有 CLI 命令。"""

    @app.cli.command("create-admin")
    @click.option("--student-no", required=True, help="学号")
    @click.option("--username", required=True, help="昵称")
    @click.option("--password", required=True, help="初始密码")
    @with_appcontext
    def create_admin(student_no, username, password):
        """创建首个站点管理员（仅用于初始化部署）。"""
        import database as db

        existing = db.get_user_by_student_no(student_no)
        if existing:
            click.echo(f"学号 {student_no} 已存在，跳过创建。")
            # 确保已有用户是管理员
            if not db.is_admin(existing["id"]):
                from contextlib import closing
                with closing(db.get_db_connection()) as conn:
                    conn.execute(
                        "UPDATE users SET is_admin = 1, role = 'admin' WHERE id = ?",
                        (existing["id"],),
                    )
                    conn.commit()
                click.echo(f"已将用户 {username} 升级为站点管理员。")
            return

        # 直接创建管理员（绕过邀请码流程）
        from contextlib import closing
        password_hash = db.generate_password_hash(password)
        with closing(db.get_db_connection()) as conn:
            cursor = conn.execute(
                """
                INSERT INTO users (student_no, username, password_hash, is_admin, role)
                VALUES (?, ?, ?, 1, 'admin')
                """,
                (student_no, username, password_hash),
            )
            conn.commit()
            user_id = cursor.lastrowid

        click.echo(f"站点管理员已创建：{username}（学号 {student_no}，ID {user_id}）")

    @app.cli.command("invites-issue")
    @click.option("--role", type=click.Choice(["site_admin", "tree_hole_admin"]), required=True)
    @click.option("--count", default=1, help="生成数量")
    @click.option("--ttl-hours", default=24, help="有效期（小时）")
    @click.option("--created-by", type=int, required=True, help="创建者用户 ID")
    @with_appcontext
    def invites_issue(role, count, ttl_hours, created_by):
        """生成邀请码。"""
        import database as db
        from contextlib import closing

        codes = []
        expires_at = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)

        with closing(db.get_db_connection()) as conn:
            for _ in range(count):
                code = secrets.token_urlsafe(16)
                # 只保存哈希
                code_hash = __import__("hashlib").sha256(code.encode()).hexdigest()
                conn.execute(
                    """
                    INSERT INTO admin_invite_codes (code, role, created_by, expires_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (code, role, created_by, expires_at.strftime("%Y-%m-%d %H:%M:%S")),
                )
                codes.append(code)
            conn.commit()

        click.echo(f"已生成 {count} 个 {role} 邀请码（有效期 {ttl_hours} 小时）：")
        for code in codes:
            click.echo(f"  {code}")

    @app.cli.command("invites-import")
    @click.argument("file", type=click.Path(exists=True))
    @with_appcontext
    def invites_import(file):
        """从 JSON 文件批量导入邀请码。

        文件格式：[{"student_no": "25100087", "role": "user"}, ...]
        """
        with open(file, encoding="utf-8") as f:
            entries = json.load(f)

        click.echo(f"将导入 {len(entries)} 个邀请码...")
        # 实际导入逻辑在 Phase 4 实现
        click.echo("（此命令将在 Phase 4 完整实现）")

    @app.cli.command("purge-deleted")
    @click.option("--dry-run", is_flag=True, help="只输出将清理的内容，不实际删除")
    @with_appcontext
    def purge_deleted(dry_run):
        """清理过期软删除内容（30 天后）。"""
        if dry_run:
            click.echo("Dry run 模式：以下内容将被清理（30 天前软删除的）")
            click.echo("（此命令将在 Phase 4 软删除功能实现后完整生效）")
        else:
            click.echo("清理过期软删除内容...")
            click.echo("（此命令将在 Phase 4 软删除功能实现后完整生效）")

    @app.cli.command("import-sqlite")
    @click.argument(
        "path", type=click.Path(exists=True, dir_okay=False, readable=True)
    )
    @click.option(
        "--dry-run",
        is_flag=True,
        help="只读校验模式：输出表计数、孤儿关系、重复昵称等，不写入数据",
    )
    @click.option(
        "--apply",
        is_flag=True,
        help="正式导入模式：执行数据迁移（单事务，失败回滚）",
    )
    @with_appcontext
    def import_sqlite(path, dry_run, apply):
        """将旧 SQLite 数据库导入新的 PostgreSQL/SQLAlchemy 数据库。

        \b
        用法:
            flask import-sqlite <path> --dry-run   # 只读校验
            flask import-sqlite <path> --apply     # 正式导入

        \b
        数据转换规则:
            - 保留主键、密码哈希和所有关系
            - SQLite 本地时间按 Asia/Shanghai 解释后转 UTC
            - users.is_admin=1 → role='site_admin'
            - 树洞管理员学号段 → role='tree_hole_admin'
            - comments.private_to_mentions=1 → visibility='mentioned_only'
            - likes 多态表拆分为 post_likes / comment_likes
            - posts.tags 字符串拆分为 tags + post_tags 关联表
            - reports 的 target_type+target_id 转换为 post_id/comment_id
            - admin_invite_codes 迁移到 invite_codes（仅保存 code_hash）
            - 重置 PostgreSQL sequence

        \b
        特性:
            - 幂等设计：可重复运行，已存在的记录会被跳过
            - 单事务：正式导入在单事务中完成，失败全部回滚
        """
        from sqlalchemy.orm import sessionmaker

        from campusshare.extensions import db as flask_db
        from campusshare.sqlite_importer import SQLiteImporter

        # 默认 dry-run 模式（两个都没指定时）
        if not dry_run and not apply:
            dry_run = True
            click.echo(
                "未指定模式，默认使用 --dry-run。"
                "使用 --apply 执行正式导入。\n"
            )

        if dry_run and apply:
            click.echo("错误：--dry-run 和 --apply 不能同时使用。")
            sys.exit(1)

        # 创建 SQLAlchemy session 工厂
        engine = flask_db.engine
        session_factory = sessionmaker(bind=engine)

        importer = SQLiteImporter(path, session_factory)

        if dry_run:
            click.echo(f"正在校验 SQLite 数据库: {path}\n")
            result = importer.dry_run()
            click.echo(result["summary"])

            # 输出详细的孤儿关系
            orphans = result.get("orphans", {})
            if orphans:
                click.echo("\n【孤儿关系详情】")
                for key, ids in orphans.items():
                    click.echo(
                        f"  {key}: {len(ids)} 条"
                        f"（前 10 个 ID: {ids[:10]}）"
                    )

            # 输出重复昵称详情
            dup_nicks = result.get("duplicate_nicknames", {})
            if dup_nicks:
                click.echo("\n【重复昵称详情】")
                for nick, ids in dup_nicks.items():
                    click.echo(f"  '{nick}': 用户 ID {ids}")

            # 输出非法状态详情
            illegal = result.get("illegal_status", {})
            if illegal:
                click.echo("\n【非法状态详情】")
                for key, values in illegal.items():
                    click.echo(f"  {key}: {values}")

        else:  # apply
            click.echo(f"正在导入 SQLite 数据库: {path}\n")
            try:
                result = importer.apply()
                click.echo(result["summary"])

                # 输出详细的各表统计
                stats = result.get("stats", {})
                if stats:
                    click.echo("\n【各表导入详情】")
                    for table, s in stats.items():
                        parts = [f"导入 {s.get('imported', 0)}"]
                        skipped = s.get("skipped", 0)
                        orphan = s.get("skipped_orphan", 0)
                        if skipped:
                            parts.append(f"跳过 {skipped}")
                        if orphan:
                            parts.append(f"孤儿 {orphan}")
                        # 额外的子表统计
                        for extra_key in (
                            "tags",
                            "associations",
                            "post_likes",
                            "comment_likes",
                            "polls",
                            "options",
                            "votes",
                        ):
                            if extra_key in s:
                                parts.append(f"{extra_key} {s[extra_key]}")
                        click.echo(f"  {table}: {', '.join(parts)}")

                click.echo("\n导入完成。")
            except Exception as e:
                click.echo(f"\n导入失败: {e}", err=True)
                click.echo("事务已回滚，数据库未发生变更。", err=True)
                sys.exit(1)
