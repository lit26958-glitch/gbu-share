"""Pytest 配置：隔离有模块级副作用的测试文件。

以下 8 个测试文件在 import 时会：
1. 设置环境变量
2. 创建临时数据库
3. 修改 database.DATABASE_PATH
4. import app（触发 create_app）
5. 执行 Alembic upgrade

当 pytest 在同一会话中收集这些文件时，第一个文件导入后 database 和 app
模块就缓存在 sys.modules 中，后续文件的模块级代码无法重新初始化这些模块，
导致 SystemExit 或迁移失败。

解决方案：将这些文件排除出 pytest 正常收集，改由 test_subprocess_runner.py
作为独立子进程运行，每个子进程拥有干净的 Python 环境。

test_app_factory.py 和 test_migrations.py 不在此列表中，因为它们的测试
函数是自包含的（每个函数内部创建自己的 app 实例并清理环境）。
"""

collect_ignore = [
    "test_interactions.py",
    "test_moderation.py",
    "test_security.py",
    "test_deployment.py",
    "test_private_comment_policy.py",
    "test_private_comment_media.py",
    "test_registration_transactions.py",
    "test_upload_persistence.py",
    "test_report_purge.py",
]
