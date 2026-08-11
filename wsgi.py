"""Gunicorn WSGI 入口。

生产部署：
    gunicorn --bind 0.0.0.0:8000 --workers 4 --worker-class gthread wsgi:app

开发：
    python app.py  （仍保留 Flask 开发服务器）
"""

import os

# 确保 APP_ENV 默认为 production（通过 Gunicorn 启动时）
if "APP_ENV" not in os.environ:
    os.environ["APP_ENV"] = "production"

from campusshare import create_app

app = create_app()

if __name__ == "__main__":
    app.run()
