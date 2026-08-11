"""业务服务层。

Blueprint 只做参数接收和响应，业务规则进入按领域拆分的 service。
Phase 2-4 逐步从 database.py 迁移业务逻辑到此层。

所有 service 函数返回 **dict**（而非 SQLAlchemy 模型实例），
以兼容旧 ``row_to_dict()`` 调用链。模型实例到 dict 的转换由
本模块的 :func:`model_to_dict` 统一处理。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional


def model_to_dict(model) -> Optional[dict]:
    """将 SQLAlchemy 模型实例转为 dict。

    自动将 Enum 成员转为 ``.value``，datetime 保持原样。
    返回的 dict 的 key 使用列名（而非 Python 属性名）。
    """
    if model is None:
        return None

    result = {}
    for col in model.__table__.columns:
        value = getattr(model, col.key, None)
        # Enum 成员转为其 .value 字符串
        if hasattr(value, "value"):
            value = value.value
        result[col.key] = value
    return result


def models_to_list(models) -> list[dict]:
    """将 SQLAlchemy 模型实例列表转为 dict 列表。"""
    if models is None:
        return []
    return [model_to_dict(m) for m in models]
