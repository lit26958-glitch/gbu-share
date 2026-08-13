"""子进程包装器：隔离运行有模块级副作用的测试文件。

这些测试文件在 import 时创建自己的 Flask app 和临时数据库，无法在同一
pytest 会话中共存。本文件将每个测试文件作为独立子进程运行，检查退出码。

每个子进程内部使用各自的 main() 入口按顺序执行所有测试用例，
退出码 0 表示全部通过，非 0 表示有失败。

运行：
    pytest -q
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_DIR = Path(__file__).resolve().parent.parent

# 有模块级副作用的测试文件列表（与 conftest.py 的 collect_ignore 保持一致）
SUBPROCESS_TEST_FILES = [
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


@pytest.mark.parametrize("filename", SUBPROCESS_TEST_FILES)
def test_run_isolated(filename):
    """将测试文件作为独立子进程运行，验证退出码为 0。"""
    test_path = PROJECT_DIR / "tests" / filename
    assert test_path.exists(), f"测试文件不存在: {test_path}"

    child_env = os.environ.copy()
    child_env["PYTHONUTF8"] = "1"

    result = subprocess.run(
        [sys.executable, str(test_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(PROJECT_DIR),
        env=child_env,
        timeout=300,
    )

    # 始终打印输出，方便调试
    if result.stdout:
        print(result.stdout)
    if result.stderr:
        print(result.stderr, file=sys.stderr)

    assert result.returncode == 0, (
        f"\n{filename} 退出码 {result.returncode}（有测试失败）\n"
        f"--- stdout (最后 2000 字符) ---\n{result.stdout[-2000:]}\n"
        f"--- stderr (最后 1000 字符) ---\n{result.stderr[-1000:]}"
    )
