"""安全响应头中间件。

为所有响应添加 CSP、HSTS、nosniff、frame 限制和 Referrer Policy。

过渡阶段 CSP 使用 'unsafe-inline'（兼容现有内联脚本），
Phase 6 将迁移到 nonce 型 CSP 并为所有 <script> 标签添加 nonce。
"""

from flask import Flask, g


def init_security_headers(app: Flask):
    """注册 after_request 钩子，为每个响应添加安全头。"""

    @app.before_request
    def _generate_csp_nonce():
        """为每个请求生成 CSP nonce（Phase 6 启用 nonce CSP 时使用）。"""
        import secrets
        g.csp_nonce = secrets.token_urlsafe(32)

    @app.after_request
    def _set_security_headers(response):
        # --- Content-Security-Policy ---
        # 过渡阶段：允许内联脚本和样式（Phase 6 迁移到 nonce）
        csp_parts = [
            "default-src 'self'",
            "script-src 'self' 'unsafe-inline'",
            "style-src 'self' 'unsafe-inline'",
            "img-src 'self' data: blob:",
            "font-src 'self'",
            "connect-src 'self'",
            "frame-ancestors 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "object-src 'none'",
        ]

        # AI 接口需要连接外部 API
        if app.config.get("AI_ENABLED"):
            api_base = app.config.get("DEEPSEEK_API_BASE", "")
            if api_base:
                from urllib.parse import urlparse
                parsed = urlparse(api_base)
                if parsed.scheme and parsed.netloc:
                    csp_parts[5] = (
                        f"connect-src 'self' {parsed.scheme}://{parsed.netloc}"
                    )

        response.headers["Content-Security-Policy"] = "; ".join(csp_parts)

        # --- Strict-Transport-Security ---
        # 仅在 HTTPS（SESSION_COOKIE_SECURE=True）下启用
        if app.config.get("SESSION_COOKIE_SECURE"):
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains"
            )

        # --- X-Content-Type-Options ---
        response.headers["X-Content-Type-Options"] = "nosniff"

        # --- X-Frame-Options（兼容旧浏览器，CSP frame-ancestors 已覆盖） ---
        response.headers["X-Frame-Options"] = "DENY"

        # --- Referrer-Policy ---
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

        # --- Permissions-Policy ---
        response.headers["Permissions-Policy"] = (
            "geolocation=(), microphone=(), camera=(), payment=()"
        )

        return response


def inject_nonce_to_templates(app: Flask):
    """让模板能访问 CSP nonce（Phase 6 启用）。"""

    @app.context_processor
    def inject_nonce():
        return {"csp_nonce": getattr(g, "csp_nonce", "")}
