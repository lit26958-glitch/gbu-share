"""CampusShare 校园分享平台 —— Flask 应用入口。

本文件现在委托给 campusshare.create_app() 工厂函数。
保留此文件是为了向后兼容现有测试和开发流程。

生产部署请使用：
    gunicorn --bind 0.0.0.0:8000 --workers 4 wsgi:app

开发：
    python app.py
"""

# 以下导入保留向后兼容（测试和调试可能引用）
from app_utils.back_link import BACK_LINK_DEFAULTS  # noqa: F401

from campusshare import create_app

app = create_app()


if __name__ == "__main__":
    import os

    port = int(os.environ.get("PORT", "5000"))
    debug = app.config.get("DEBUG", False)

    print("=" * 60)
    print("CampusShare 校园分享平台")
    print(f"访问地址：http://localhost:{port}")
    print(f"调试模式：{'开启' if debug else '关闭'}")
    print("=" * 60)

    app.run(
        host="0.0.0.0",
        port=port,
        debug=debug,
        load_dotenv=False,
    )
