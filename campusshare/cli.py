"""Flask CLI 命令。

运维命令：
- flask users create-admin    : 创建首个站点管理员
- flask invites issue         : 生成邀请码
- flask invites import <file> : 批量导入邀请码
- flask moderation purge-deleted : 清理过期软删除内容
- flask import-sqlite <path>  : 将旧 SQLite 数据库导入新 PostgreSQL/SQLAlchemy 数据库
- flask db upgrade            : 运行 Alembic 迁移（Phase 2 引入后生效）
"""

import csv
import json
import sys
from pathlib import Path

import click
from flask import Flask
from flask.cli import with_appcontext


def register_cli_commands(app: Flask):
    """注册所有 CLI 命令。"""

    # 注册 likes 数据拆分迁移命令
    from campusshare.migrations_data.split_likes import migrate_likes_command
    app.cli.add_command(migrate_likes_command)

    @app.cli.command("create-admin")
    @click.option("--student-no", required=True, help="学号")
    @click.option("--username", required=True, help="昵称")
    @with_appcontext
    def create_admin(student_no, username):
        """创建首个站点管理员（仅用于初始化部署）。"""
        import database as db

        student_no = str(student_no or "").strip()
        if student_no not in db.ADMIN_STUDENT_NOS:
            raise click.ClickException(
                "站点管理员学号必须在 25100081-25100085 范围内"
            )

        existing = db.get_user_by_student_no(student_no)
        if existing:
            click.echo(f"学号 {student_no} 已存在，跳过创建。")
            # 确保已有用户是管理员
            if not db.is_admin(existing["id"]):
                db.set_user_role(existing["id"], "admin")
                click.echo(f"已将用户 {username} 升级为站点管理员。")
            return

        password = click.prompt(
            "初始密码",
            hide_input=True,
            confirmation_prompt="再次输入初始密码",
        )

        # 直接创建管理员（绕过邀请码流程）
        user_id = db.create_user(student_no, username, password)
        db.set_user_role(user_id, "admin")

        click.echo(f"站点管理员已创建：{username}（学号 {student_no}，ID {user_id}）")

    @app.cli.command("invites-issue")
    @click.option(
        "--role",
        type=click.Choice(["user", "site_admin", "tree_hole_admin"]),
        required=True,
    )
    @click.option("--bound-student-no", required=True, help="绑定学号（仅该学号可使用此邀请码）")
    @click.option("--count", type=click.IntRange(1, 100), default=1, help="生成数量")
    @click.option("--ttl-hours", type=click.IntRange(1, 720), default=24, help="有效期（小时）")
    @click.option("--created-by", type=int, required=True, help="创建者用户 ID")
    @with_appcontext
    def invites_issue(role, bound_student_no, count, ttl_hours, created_by):
        """生成邀请码。

        \b
        用法:
            flask invites-issue --role site_admin --bound-student-no 25100082 --created-by 1

        \b
        bound_student_no 必须与 role 匹配的学号段一致：
            user            → 25100001-25100080
            site_admin      → 25100081-25100085
            tree_hole_admin → 25100086-25100090
        """
        import database as db

        if not db.is_admin(created_by):
            raise click.ClickException("created-by 必须是现有站点管理员 user_id")

        codes = []
        for _ in range(count):
            code = db.create_admin_invite_code(created_by, bound_student_no, role, ttl_hours)
            codes.append(code)

        click.echo(f"已生成 {count} 个 {role} 邀请码（绑定学号 {bound_student_no}，有效期 {ttl_hours} 小时）：")
        for code in codes:
            click.echo(f"  {code}")

    @app.cli.command("invites-import")
    @click.argument("file", type=click.Path(exists=True))
    @click.option("--created-by", type=int, required=True, help="创建者管理员 user_id")
    @click.option(
        "--ttl-hours", type=click.IntRange(1, 720), default=168, show_default=True
    )
    @click.option("--output", type=click.Path(dir_okay=False), required=True)
    @with_appcontext
    def invites_import(file, created_by, ttl_hours, output):
        """从 JSON 文件批量导入邀请码。

        文件格式：[{"student_no": "25100087", "role": "user"}, ...]
        """
        import database as db
        from campusshare.services.invite_service import create_invite_codes_batch

        if not db.is_admin(created_by):
            raise click.ClickException("created-by 必须是现有站点管理员 user_id")

        output_path = Path(output)
        if output_path.exists():
            raise click.ClickException(f"输出文件已存在，拒绝覆盖：{output_path}")
        if not output_path.parent.exists():
            raise click.ClickException(f"输出目录不存在：{output_path.parent}")

        try:
            with open(file, encoding="utf-8") as f:
                entries = json.load(f)
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise click.ClickException(f"无法读取邀请名单 JSON：{error}") from error
        if not isinstance(entries, list):
            raise click.ClickException("邀请名单顶层必须是 JSON 数组")

        click.echo(f"将生成 {len(entries)} 个学号绑定邀请码...")
        try:
            rows = create_invite_codes_batch(entries, created_by, ttl_hours)
        except (ValueError, RuntimeError) as error:
            raise click.ClickException(str(error)) from error

        try:
            with output_path.open("x", newline="", encoding="utf-8-sig") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=["student_no", "role", "code", "expires_at"],
                )
                writer.writeheader()
                for row in rows:
                    writer.writerow({
                        **row,
                        "expires_at": row["expires_at"].isoformat(),
                    })
        except OSError as error:
            click.echo("CSV 写入失败；以下明文邀请码仅显示一次：", err=True)
            for row in rows:
                click.echo(
                    f"{row['student_no']},{row['role']},{row['code']}",
                    err=True,
                )
            raise click.ClickException(f"无法写入输出文件：{error}") from error

        click.echo(f"已生成 {len(rows)} 个邀请码：{output_path}")

    @app.cli.command("purge-deleted")
    @click.option("--dry-run", is_flag=True, help="只输出将清理的内容，不实际删除")
    @with_appcontext
    def purge_deleted(dry_run):
        """清理过期软删除内容（超过 30 天）。

        \b
        用法:
            flask purge-deleted --dry-run   # 预览将清理的内容
            flask purge-deleted              # 实际清理

        \b
        清理范围:
            - 超过 30 天的软删除帖子（物理删除记录）
            - 超过 30 天的软删除评论（物理删除记录 + 关联点赞/提及）
            - 关联的上传文件（如果可收集）

        \b
        保留:
            - 30 天内的软删除内容（可恢复）
            - 举报记录中的内容快照（永久保留）
        """
        from campusshare.services.moderation_service import purge_deleted as _purge

        def file_collector(post_ids, comment_ids):
            """收集要清理的文件路径。"""
            from app_utils.uploads import collect_post_asset_paths, collect_comment_asset_paths
            import database as db_module

            files = []
            for pid in post_ids:
                images, attachment = collect_post_asset_paths(pid)
                files.extend(images)
                if attachment:
                    files.append(attachment.get("path") if isinstance(attachment, dict) else attachment)
            for cid in comment_ids:
                files.extend(collect_comment_asset_paths(cid))
            return files

        if dry_run:
            click.echo("Dry run 模式：以下内容将被清理（超过 30 天的软删除记录）\n")

        result = _purge(dry_run=dry_run, file_collector=file_collector)

        if dry_run:
            candidates = result.get("candidates", {})
            posts = candidates.get("posts", [])
            comments = candidates.get("comments", [])

            click.echo(f"帖子：{result['posts_purged']} 条")
            for p in posts:
                click.echo(f"  ID={p['id']}  title={p['title'][:40]}  deleted_at={p['deleted_at']}")

            click.echo(f"\n评论：{result['comments_purged']} 条")
            for c in comments[:20]:
                click.echo(f"  ID={c['id']}  post_id={c['post_id']}  deleted_at={c['deleted_at']}")
            if len(comments) > 20:
                click.echo(f"  ... 还有 {len(comments) - 20} 条")

            files = result.get("files_collected", [])
            click.echo(f"\n关联文件：{len(files)} 个")
            for f in files[:10]:
                click.echo(f"  {f}")
            if len(files) > 10:
                click.echo(f"  ... 还有 {len(files) - 10} 个")

            click.echo("\n（dry-run 模式，未实际删除任何数据）")
        else:
            click.echo(f"清理完成：")
            click.echo(f"  帖子：{result['posts_purged']} 条")
            click.echo(f"  评论：{result['comments_purged']} 条")
            click.echo(f"  文件：{len(result.get('files_collected', []))} 个")

            # 实际删除文件
            from app_utils.uploads import delete_uploaded_image, delete_uploaded_attachment
            for file_path in result.get("files_collected", []):
                try:
                    if file_path.startswith("uploads/") or file_path.startswith("comments/"):
                        delete_uploaded_image(file_path)
                    else:
                        delete_uploaded_attachment(file_path)
                except OSError:
                    pass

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
