"""Add report target snapshot columns and relax exclusive CHECK constraint.

Revision ID: a8b3c2d4e5f6
Revises: 4811a7bc1cbb
Create Date: 2026-08-12 17:00:00

背景：
- 举报表 reports 的 CHECK 约束 ck_reports_target_exclusive 要求
  post_id 和 comment_id 恰好一个非空。
- 两个外键都使用 ON DELETE SET NULL。
- 30 天清理逻辑（moderation_service.purge_deleted）会物理删除帖子/评论。
- PostgreSQL 在物理删除被举报帖子时，会尝试把 post_id 设为 NULL，
  随后违反「必须有一个目标」的 CHECK 约束，导致清理事务失败。

修复：
1. 新增 target_type_snapshot（创建时写入，不可变）和 target_id_snapshot。
2. 将 CHECK 约束从「恰好一个非空」改为「不能同时非空」，
   允许实体被物理清理后两个外键均为 NULL。
3. 回填现有记录的快照字段。

注意：SQLite 不支持直接 ALTER CONSTRAINT，必须使用 batch_alter_table
（copy-and-move 策略）。PostgreSQL 原生支持，batch 模式对 PostgreSQL
也是安全的（会检测方言并选择直接 ALTER）。
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "a8b3c2d4e5f6"
down_revision = "4811a7bc1cbb"
branch_labels = None
depends_on = None


def upgrade():
    # 1. 新增快照列（带 server_default 确保现有行有值）
    with op.batch_alter_table("reports", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "target_type_snapshot",
                sa.String(length=16),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(
            sa.Column(
                "target_id_snapshot",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )

    # 2. 回填现有记录的快照字段
    op.execute(
        "UPDATE reports SET target_type_snapshot = 'post', "
        "target_id_snapshot = post_id WHERE post_id IS NOT NULL"
    )
    op.execute(
        "UPDATE reports SET target_type_snapshot = 'comment', "
        "target_id_snapshot = comment_id WHERE comment_id IS NOT NULL"
    )

    # 3. 替换 CHECK 约束：从「恰好一个非空」改为「不能同时非空」
    # SQLite 不支持 DROP CONSTRAINT，必须用 batch 模式重建表。
    with op.batch_alter_table("reports", schema=None) as batch_op:
        batch_op.drop_constraint("ck_reports_target_exclusive", type_="check")
        batch_op.create_check_constraint(
            "ck_reports_target_exclusive",
            "NOT (post_id IS NOT NULL AND comment_id IS NOT NULL)",
        )
        batch_op.create_check_constraint(
            "ck_reports_target_snapshot_valid",
            "target_type_snapshot IN ('post', 'comment') "
            "AND target_id_snapshot > 0",
        )


def downgrade():
    # 恢复旧的 CHECK 约束（注意：如果已有记录的两个外键均为 NULL，会失败）
    with op.batch_alter_table("reports", schema=None) as batch_op:
        batch_op.drop_constraint(
            "ck_reports_target_snapshot_valid", type_="check"
        )
        batch_op.drop_constraint("ck_reports_target_exclusive", type_="check")
        batch_op.create_check_constraint(
            "ck_reports_target_exclusive",
            "(post_id IS NOT NULL AND comment_id IS NULL) "
            "OR (post_id IS NULL AND comment_id IS NOT NULL)",
        )
        batch_op.drop_column("target_id_snapshot")
        batch_op.drop_column("target_type_snapshot")
