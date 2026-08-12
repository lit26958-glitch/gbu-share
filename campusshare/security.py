"""安全响应头中间件。

为所有响应添加 CSP（nonce 型）、HSTS、nosniff、frame 限制和 Referrer Policy。
同时提供 TrustedHost 校验，防止 Host 头注入攻击。

CSP 策略：
- script-src 使用 nonce：所有 <script> 标签必须携带 nonce 属性才能执行，
  阻止注入的 inline 脚本。
- script-src-attr 允许 'unsafe-inline'：兼容现有 onclick/onsubmit 等内联事件
  处理器（后续逐步迁移到 addEventListener 后可移除）。
- style-src 保留 'unsafe-inline'：内联样式迁移成本高且风险低于脚本注入。
"""

import secrets

from flask import Flask, g, request


# 始终允许的 Host（容器内健康检查用 127.0.0.1）
_ALWAYS_ALLOWED_HOSTS = {"localhost", "127.0.0.1"}


def init_security_headers(app: Flask):
    """注册 after_request 钩子，为每个响应添加安全头。"""

    @app.before_request
    def _generate_csp_nonce():
        """为每个请求生成 CSP nonce，供 <script> 标签和 CSP 头使用。"""
        g.csp_nonce = secrets.token_urlsafe(32)

    @app.after_request
    def _set_security_headers(response):
        nonce = getattr(g, "csp_nonce", "")

        # --- Content-Security-Policy ---
        # nonce 型 script-src：只有携带正确 nonce 的 <script> 才能执行
        csp_parts = [
            "default-src 'self'",
            f"script-src 'self' 'nonce-{nonce}'",
            # 内联事件处理器（onclick 等）暂时允许，后续迁移到 addEventListener
            "script-src-attr 'unsafe-inline'",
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
                    csp_parts[6] = (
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


def init_trusted_host_check(app: Flask):
    """注册 before_request 钩子，校验 Host 头防止 Host 头注入。

    生产环境强制校验：只允许 TRUSTED_HOSTS 列表中的 Host。
    开发/测试环境跳过校验。
    始终允许 localhost / 127.0.0.1（容器内健康检查需要）。
    """

    @app.before_request
    def _check_trusted_host():
        if app.config.get("TESTING") or app.config.get("DEBUG"):
            return None

        trusted_hosts = set(app.config.get("TRUSTED_HOSTS", []))
        if not trusted_hosts:
            return None

        # 始终允许 localhost（容器内健康检查）
        allowed = trusted_hosts | _ALWAYS_ALLOWED_HOSTS

        # request.host 包含端口，取 hostname 部分
        host = request.host.split(":")[0].lower()
        if host in allowed:
            return None

        from flask import abort
        abort(400, description="Invalid Host header")


def inject_nonce_to_templates(app: Flask):
    """让模板能访问 CSP nonce（Phase 6 启用）。"""

    @app.context_processor
    def inject_nonce():
        return {"csp_nonce": getattr(g, "csp_nonce", "")}
