"""健康检查端点。

- GET /health/live  : 进程存活检查（始终返回 200）
- GET /health/ready : 就绪检查（检查数据库、Redis、上传目录）
"""

from flask import Flask, jsonify


def register_health_checks(app: Flask):
    """注册健康检查 blueprint。"""

    from flask import Blueprint

    health_bp = Blueprint("health", __name__)

    @health_bp.route("/health/live")
    def live():
        """存活检查：只要进程能响应就算存活。"""
        return jsonify({"status": "alive"}), 200

    @health_bp.route("/health/ready")
    def ready():
        """就绪检查：检查关键依赖是否可用。"""
        checks = {}
        all_ok = True

        # --- 数据库检查 ---
        try:
            import database as db
            from contextlib import closing
            with closing(db.get_db_connection()) as conn:
                conn.execute("SELECT 1").fetchone()
            checks["database"] = "ok"
        except Exception as e:
            checks["database"] = f"error: {e}"
            all_ok = False

        # --- 上传目录检查 ---
        try:
            from app_utils.constants import POST_IMAGE_UPLOAD_DIR
            if POST_IMAGE_UPLOAD_DIR.exists() and POST_IMAGE_UPLOAD_DIR.is_dir():
                # 尝试写入临时文件验证权限
                test_file = POST_IMAGE_UPLOAD_DIR / ".health_check"
                test_file.write_text("ok", encoding="utf-8")
                test_file.unlink()
                checks["uploads"] = "ok"
            else:
                checks["uploads"] = "error: directory not found"
                all_ok = False
        except Exception as e:
            checks["uploads"] = f"error: {e}"
            all_ok = False

        # --- Redis 检查（可选，生产环境要求） ---
        if app.config.get("APP_ENV") == "production":
            try:
                import redis
                r = redis.from_url(app.config["REDIS_URL"], socket_timeout=2)
                r.ping()
                checks["redis"] = "ok"
            except Exception as e:
                checks["redis"] = f"error: {e}"
                all_ok = False
        else:
            checks["redis"] = "skipped (non-production)"

        status_code = 200 if all_ok else 503
        return jsonify({"status": "ready" if all_ok else "not_ready", "checks": checks}), status_code

    app.register_blueprint(health_bp)
