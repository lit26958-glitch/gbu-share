"""likes 表数据拆分迁移脚本。

将旧的多态 ``likes`` 表（``target_type`` + ``target_id`` + ``user_id``）
拆分为：
- ``post_likes``：target_type='post' 的记录
- ``comment_likes``：target_type='comment' 的记录

使用方式：
    flask migrate-likes          # 执行拆分
    flask migrate-likes --dry-run # 仅预览，不写入

也可在代码中直接调用：
    from campusshare.migrations_data.split_likes import run_split
    run_split(dry_run=False)

前置条件：
- ``post_likes`` 和 ``comment_likes`` 表已存在（由 Alembic 初始迁移创建）
- 旧 ``likes`` 表仍存在（含数据）

安全保证：
- 使用 INSERT OR IGNORE 防止重复插入
- 事务内执行，失败回滚
- 记录详细的迁移统计
"""

from __future__ import annotations

import click
from flask import current_app
from flask.cli import with_appcontext
from sqlalchemy import text, inspect


@click.command("migrate-likes")
@click.option("--dry-run", is_flag=True, default=False, help="仅预览，不实际写入")
@with_appcontext
def migrate_likes_command(dry_run: bool):
    """将旧 likes 表数据拆分到 post_likes + comment_likes。"""

    stats = run_split(dry_run=dry_run)

    click.echo("=" * 60)
    click.echo("likes 表数据拆分迁移结果")
    click.echo("=" * 60)
    click.echo(f"源表 likes 总记录数:  {stats['source_total']}")
    click.echo(f"  - post 类型:         {stats['post_count']}")
    click.echo(f"  - comment 类型:      {stats['comment_count']}")
    click.echo(f"  - 其他/无效:         {stats['invalid_count']}")
    click.echo(f"写入 post_likes:       {stats['post_likes_inserted']}")
    click.echo(f"写入 comment_likes:    {stats['comment_likes_inserted']}")
    if dry_run:
        click.echo("(dry-run 模式，未实际写入)")
    click.echo("=" * 60)


def run_split(dry_run: bool = False) -> dict:
    """执行 likes 表数据拆分。

    Args:
        dry_run: True 时仅统计不写入。

    Returns:
        包含迁移统计信息的 dict。
    """
    from campusshare.extensions import db

    inspector = inspect(db.engine)
    existing_tables = set(inspector.get_table_names())

    stats = {
        "source_total": 0,
        "post_count": 0,
        "comment_count": 0,
        "invalid_count": 0,
        "post_likes_inserted": 0,
        "comment_likes_inserted": 0,
    }

    # 检查源表是否存在
    if "likes" not in existing_tables:
        current_app.logger.info("likes 表不存在，跳过拆分迁移。")
        return stats

    # 检查目标表是否存在
    target_tables_ok = {"post_likes", "comment_likes"}.issubset(existing_tables)
    if not target_tables_ok:
        current_app.logger.warning(
            "post_likes 或 comment_likes 表不存在，请先运行 Alembic 迁移。"
        )
        return stats

    # 检查 likes 表是否有 target_type 列（旧版可能只有 post_id+user_id）
    likes_columns = {col["name"] for col in inspector.get_columns("likes")}

    with db.engine.begin() as conn:
        if "target_type" in likes_columns and "target_id" in likes_columns:
            # 新版多态 likes 表
            stats.update(_split_polymorphic_likes(conn, dry_run))
        elif "post_id" in likes_columns:
            # 旧版 likes(post_id, user_id) 表
            stats.update(_split_legacy_likes(conn, dry_run))
        else:
            current_app.logger.warning(
                "likes 表结构无法识别，跳过拆分。列: %s", likes_columns
            )

    return stats


def _split_polymorphic_likes(conn, dry_run: bool) -> dict:
    """拆分多态 likes 表（target_type + target_id 结构）。"""
    # 统计源数据
    result = conn.execute(text("SELECT COUNT(*) FROM likes"))
    total = result.scalar() or 0

    post_result = conn.execute(
        text("SELECT COUNT(*) FROM likes WHERE target_type = 'post'")
    )
    post_count = post_result.scalar() or 0

    comment_result = conn.execute(
        text("SELECT COUNT(*) FROM likes WHERE target_type = 'comment'")
    )
    comment_count = comment_result.scalar() or 0

    invalid_count = total - post_count - comment_count

    if dry_run:
        return {
            "source_total": total,
            "post_count": post_count,
            "comment_count": comment_count,
            "invalid_count": invalid_count,
            "post_likes_inserted": 0,
            "comment_likes_inserted": 0,
        }

    # 拆分到 post_likes
    post_inserted = conn.execute(text("""
        INSERT OR IGNORE INTO post_likes (post_id, user_id, created_at)
        SELECT target_id, user_id, created_at
        FROM likes
        WHERE target_type = 'post'
    """)).rowcount or 0

    # 拆分到 comment_likes
    comment_inserted = conn.execute(text("""
        INSERT OR IGNORE INTO comment_likes (comment_id, user_id, created_at)
        SELECT target_id, user_id, created_at
        FROM likes
        WHERE target_type = 'comment'
    """)).rowcount or 0

    return {
        "source_total": total,
        "post_count": post_count,
        "comment_count": comment_count,
        "invalid_count": invalid_count,
        "post_likes_inserted": post_inserted,
        "comment_likes_inserted": comment_inserted,
    }


def _split_legacy_likes(conn, dry_run: bool) -> dict:
    """拆分旧版 likes(post_id, user_id) 表。"""
    result = conn.execute(text("SELECT COUNT(*) FROM likes"))
    total = result.scalar() or 0

    if dry_run:
        return {
            "source_total": total,
            "post_count": total,
            "comment_count": 0,
            "invalid_count": 0,
            "post_likes_inserted": 0,
            "comment_likes_inserted": 0,
        }

    # 检查是否有 created_at 列
    likes_columns = {col["name"] for col in inspect(conn).get_columns("likes")}
    if "created_at" in likes_columns:
        inserted = conn.execute(text("""
            INSERT OR IGNORE INTO post_likes (post_id, user_id, created_at)
            SELECT post_id, user_id, created_at FROM likes
        """)).rowcount or 0
    else:
        inserted = conn.execute(text("""
            INSERT OR IGNORE INTO post_likes (post_id, user_id)
            SELECT post_id, user_id FROM likes
        """)).rowcount or 0

    return {
        "source_total": total,
        "post_count": total,
        "comment_count": 0,
        "invalid_count": 0,
        "post_likes_inserted": inserted,
        "comment_likes_inserted": 0,
    }
