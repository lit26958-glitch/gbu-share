"""
Legacy entrypoint notice.

The active CampusShare application is app.py.  This file is kept only so
teammates who still type `python control.py` get a clear message instead of
starting the older, duplicated Flask app.
"""

from app import app, APP_DEBUG, APP_PORT


if __name__ == "__main__":
    print("=" * 60)
    print("control.py 已停用：请统一使用 app.py 作为项目入口。")
    print("推荐启动命令：python app.py")
    print("访问地址：http://127.0.0.1:%s" % APP_PORT)
    print("=" * 60)
    app.run(host="0.0.0.0", port=APP_PORT, debug=APP_DEBUG)
