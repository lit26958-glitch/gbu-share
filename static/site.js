// ---- 主题模式 bootstrap：兜底逻辑 ----
// 真正消除首屏 FOUC 的 bootstrap 在 templates/partials/theme_bootstrap.html，
// 通过模板 include 在 <link rel="stylesheet"> 之前内联到 <head>，所以
// 浏览器解析 style.css 之前 data-theme 就已经设上了。
// 这里保留同一段逻辑作为 JS 兜底（万一 partial 漏 include 时也能跑），
// 修改时请同步 partials/theme_bootstrap.html。
(function bootstrapTheme() {
    if (document.documentElement.hasAttribute("data-theme")) {
        return; // head 里的 partial 已经设过了，跳过
    }
    try {
        const stored = window.localStorage.getItem("theme");
        const theme = stored === "dark" || stored === "light"
            ? stored
            : (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
                ? "dark"
                : "light");
        document.documentElement.setAttribute("data-theme", theme);
    } catch (_) {
        // localStorage 不可用时默认走亮色
    }
})();

(function () {
    const animatedSelector = [
        ".left-panel",
        ".top-bar",
        ".notice-box",
        ".recommend-box",
        ".recommend-item",
        ".toolbar",
        ".forum-post",
        ".forum-card",
        ".detail-card",
        ".comment-section",
        ".comment-item",
        ".reply-item",
        ".profile-card",
        ".announcement-card",
        ".form-card",
        ".auth-card",
        ".pagination-bar",
        ".empty-box",
        ".admin-stat-card",
        ".admin-panel",
        ".admin-report-card",
        ".notification-item"
    ].join(",");

    function ensureThemeToggleButton() {
        if (document.querySelector(".theme-toggle-btn")) {
            return;
        }

        const button = document.createElement("button");
        button.type = "button";
        button.className = "theme-toggle-btn";
        button.setAttribute("aria-label", "切换暗色 / 亮色模式");

        function syncIcon() {
            const isDark = document.documentElement.getAttribute("data-theme") === "dark";
            // 当前是暗色 -> 按钮显示太阳（点了变亮）；亮色 -> 显示月亮
            button.textContent = isDark ? "☀" : "☾";
            button.title = isDark ? "切换到亮色模式" : "切换到暗色模式";
        }

        button.addEventListener("click", function () {
            const current = document.documentElement.getAttribute("data-theme") === "dark"
                ? "dark"
                : "light";
            const next = current === "dark" ? "light" : "dark";
            document.documentElement.setAttribute("data-theme", next);
            try {
                window.localStorage.setItem("theme", next);
            } catch (_) { /* ignore */ }
            syncIcon();
        });

        document.body.appendChild(button);
        syncIcon();
    }

    function ensureBackToTopButton() {
        let button = document.querySelector(".back-to-top-btn");

        if (!button) {
            button = document.createElement("button");
            button.type = "button";
            button.className = "back-to-top-btn";
            button.setAttribute("aria-label", "回到顶部");
            button.innerHTML = '<span class="back-to-top-icon">↑</span><span class="back-to-top-text">回到顶部</span>';
            document.body.appendChild(button);
        }

        function syncButton() {
            button.classList.toggle("show", window.scrollY > 360);
        }

        window.addEventListener("scroll", syncButton, { passive: true });
        button.addEventListener("click", function () {
            window.scrollTo({ top: 0, behavior: "smooth" });
        });
        syncButton();
    }

    function markMotionReady() {
        document.documentElement.classList.add("js-motion");
        requestAnimationFrame(function () {
            document.body.classList.add("page-ready");
        });
    }

    function ensureCyberBackdrop() {
        if (document.querySelector(".cyber-backdrop")) {
            return;
        }

        const backdrop = document.createElement("div");
        backdrop.className = "cyber-backdrop";
        backdrop.setAttribute("aria-hidden", "true");

        const nodePositions = [
            [8, 16, 0],
            [18, 62, 2],
            [29, 28, 4],
            [42, 72, 1],
            [55, 18, 3],
            [66, 54, 5],
            [76, 30, 2],
            [86, 68, 4],
            [92, 20, 1],
            [12, 82, 3],
            [48, 42, 0],
            [72, 86, 5]
        ];

        backdrop.innerHTML = `
            <div class="cyber-aurora"></div>
            <div class="cyber-grid"></div>
            <div class="cyber-scan"></div>
            <div class="cyber-campus">
                <span></span><span></span><span></span><span></span><span></span>
            </div>
            <div class="cyber-nodes"></div>
        `;

        const nodes = backdrop.querySelector(".cyber-nodes");
        nodePositions.forEach(function (position, index) {
            const node = document.createElement("i");
            node.className = "cyber-node";
            node.style.setProperty("--x", position[0] + "vw");
            node.style.setProperty("--y", position[1] + "vh");
            node.style.setProperty("--delay", position[2] + "s");
            node.style.setProperty("--size", 8 + (index % 4) * 3 + "px");
            nodes.appendChild(node);
        });

        document.body.prepend(backdrop);
    }

    function enhanceButtons() {
        const primarySelectors = [
            ".publish-btn",
            ".action-btn",
            ".follow-btn",
            ".search-form button",
            ".form-card button[type='submit']",
            ".auth-card button[type='submit']",
            ".comment-form button[type='submit']",
            ".reply-form button[type='submit']",
            ".signature-form button[type='submit']",
            ".media-upload-form button[type='submit']"
        ].join(",");

        document.querySelectorAll(primarySelectors).forEach(function (button) {
            button.classList.add("btn-primary");
        });

        document.querySelectorAll(".small-btn, .back-btn, .page-link, .inline-file-picker").forEach(function (button) {
            button.classList.add("btn-secondary");
        });

        document.querySelectorAll(".delete-btn").forEach(function (button) {
            button.classList.add("btn-danger");
        });

        document.querySelectorAll("button, .publish-btn, .action-btn, .follow-btn, .small-btn, .page-link").forEach(function (item) {
            item.addEventListener("pointerdown", function () {
                item.classList.add("is-pressing");
            });

            ["pointerup", "pointercancel", "mouseleave", "blur"].forEach(function (eventName) {
                item.addEventListener(eventName, function () {
                    item.classList.remove("is-pressing");
                });
            });
        });
    }

    function enhancePanelsAndStats() {
        document.querySelectorAll([
            ".user-card",
            ".notice-box",
            ".recommend-item",
            ".forum-post",
            ".detail-card",
            ".comment-section",
            ".comment-item",
            ".reply-item",
            ".profile-card",
            ".announcement-card",
            ".form-card",
            ".auth-card",
            ".poll-box",
            ".attachment-box",
            ".admin-stat-card",
            ".admin-panel",
            ".admin-report-card"
        ].join(",")).forEach(function (panel) {
            panel.classList.add("glass-panel");
        });

        document.querySelectorAll(".view-num, .comment-num, .like-num, .post-right span:not(.tag), .profile-stats a, .profile-stats > span, .page-status").forEach(function (stat) {
            stat.classList.add("stat-pill");
        });
    }

    function setActiveNavigation() {
        const currentPath = decodeURIComponent(window.location.pathname);
        const currentSearch = new URLSearchParams(window.location.search);
        const currentTag = currentSearch.get("tag");

        document.querySelectorAll(".side-nav a").forEach(function (link) {
            const linkUrl = new URL(link.href, window.location.origin);
            const linkPath = decodeURIComponent(linkUrl.pathname);
            let active = false;

            if (currentPath === "/" && linkPath === "/" && !currentTag) {
                active = true;
            } else if (currentPath === "/announcements" && linkPath === "/announcements") {
                active = true;
            } else if (linkPath.startsWith("/tag/")) {
                const linkTag = decodeURIComponent(linkPath.replace("/tag/", ""));
                active = currentTag === linkTag || currentPath === linkPath;
            } else {
                active = currentPath === linkPath && linkPath !== "/";
            }

            link.classList.toggle("active-nav", active);
        });
    }

    function setupScrollAnimations() {
        const elements = Array.from(document.querySelectorAll(animatedSelector));

        elements.forEach(function (element, index) {
            element.classList.add("animate-on-scroll");
            element.style.setProperty("--motion-index", String(Math.min(index, 12)));
        });

        if (!("IntersectionObserver" in window)) {
            elements.forEach(function (element) {
                element.classList.add("is-visible");
            });
            return;
        }

        const observer = new IntersectionObserver(function (entries) {
            entries.forEach(function (entry) {
                if (entry.isIntersecting) {
                    entry.target.classList.add("is-visible");
                    window.setTimeout(function () {
                        entry.target.classList.add("motion-complete");
                    }, 760);
                    observer.unobserve(entry.target);
                }
            });
        }, {
            rootMargin: "0px 0px -8% 0px",
            threshold: 0.08
        });

        elements.forEach(function (element) {
            observer.observe(element);
        });
    }

    function promoteFlashMessages() {
        const messages = Array.from(document.querySelectorAll(".flash-message"));

        if (!messages.length) {
            return;
        }

        let stack = document.querySelector(".toast-stack");

        if (!stack) {
            stack = document.createElement("div");
            stack.className = "toast-stack";
            document.body.appendChild(stack);
        }

        messages.forEach(function (message, index) {
            const toast = document.createElement("div");
            toast.className = "toast-message";
            toast.innerHTML = message.innerHTML;
            stack.appendChild(toast);
            message.remove();

            window.setTimeout(function () {
                toast.classList.add("show");
            }, 80 + index * 90);

            window.setTimeout(function () {
                toast.classList.remove("show");
                window.setTimeout(function () {
                    toast.remove();
                }, 260);
            }, 3600 + index * 500);
        });
    }

    function showToast(text) {
        let stack = document.querySelector(".toast-stack");

        if (!stack) {
            stack = document.createElement("div");
            stack.className = "toast-stack";
            document.body.appendChild(stack);
        }

        const toast = document.createElement("div");
        toast.className = "toast-message";
        toast.textContent = text;
        stack.appendChild(toast);

        window.setTimeout(function () {
            toast.classList.add("show");
        }, 40);

        window.setTimeout(function () {
            toast.classList.remove("show");
            window.setTimeout(function () {
                toast.remove();
            }, 260);
        }, 3000);
    }

    // ---- 未登录交互模态：暗化遮罩 + 文案按 action 切换 ----
    // data 形如 { need_login: true, action: "like_post", title, message, login_url }
    const LOGIN_PROMPT_FALLBACK = {
        like_post: { title: "继续点赞需要登录", message: "登录后你的点赞会被保留，作者也能收到通知。" },
        like_comment: { title: "继续点赞需要登录", message: "登录后你的点赞会被保留，评论者也能收到通知。" },
        comment: { title: "发表评论需要登录", message: "登录后即可发布评论，并接收他人的回复通知。" },
        report: { title: "提交举报需要登录", message: "登录后才能提交举报，方便管理员与你确认情况。" },
        vote_poll: { title: "参与投票需要登录", message: "登录后即可投票，每人每题只能投一次。" },
        follow: { title: "关注用户需要登录", message: "登录后可以关注 TA，第一时间看到新动态。" },
        _default: { title: "继续操作需要登录", message: "登录后即可继续刚才的操作。" }
    };

    function showLoginPrompt(data) {
        const action = (data && data.action) || "_default";
        const fallback = LOGIN_PROMPT_FALLBACK[action] || LOGIN_PROMPT_FALLBACK._default;
        const title = (data && data.title) || fallback.title;
        const message = (data && data.message) || fallback.message;

        // 后端会带 next 参数；万一缺，回退到当前页
        const loginUrl = (data && data.login_url)
            || ("/login?next=" + encodeURIComponent(window.location.pathname + window.location.search + window.location.hash));
        const registerUrl = "/register?next=" + encodeURIComponent(
            (new URL(loginUrl, window.location.origin)).searchParams.get("next") || window.location.pathname
        );

        // 复用同一个 overlay 节点，避免堆叠
        let overlay = document.querySelector(".login-prompt-overlay");

        if (!overlay) {
            overlay = document.createElement("div");
            overlay.className = "login-prompt-overlay";
            overlay.setAttribute("role", "dialog");
            overlay.setAttribute("aria-modal", "true");
            document.body.appendChild(overlay);

            overlay.addEventListener("click", function (event) {
                if (event.target === overlay) {
                    closeLoginPrompt();
                }
            });

            document.addEventListener("keydown", function (event) {
                if (event.key === "Escape" && overlay.classList.contains("is-open")) {
                    closeLoginPrompt();
                }
            });
        }

        overlay.innerHTML = "";
        const card = document.createElement("div");
        card.className = "login-prompt-card";

        const heading = document.createElement("h3");
        heading.textContent = title;
        card.appendChild(heading);

        const body = document.createElement("p");
        body.textContent = message;
        card.appendChild(body);

        const actions = document.createElement("div");
        actions.className = "login-prompt-actions";

        const loginLink = document.createElement("a");
        loginLink.className = "login-prompt-primary";
        loginLink.href = loginUrl;
        loginLink.textContent = "立即登录";
        actions.appendChild(loginLink);

        const cancelButton = document.createElement("button");
        cancelButton.type = "button";
        cancelButton.className = "login-prompt-secondary";
        cancelButton.textContent = "我先看看";
        cancelButton.addEventListener("click", closeLoginPrompt);
        actions.appendChild(cancelButton);

        card.appendChild(actions);

        const registerLink = document.createElement("a");
        registerLink.className = "login-prompt-link";
        registerLink.href = registerUrl;
        registerLink.textContent = "还没账号？去注册 →";
        card.appendChild(registerLink);

        overlay.appendChild(card);
        // 触发过渡：先添加节点，下一帧再加 is-open
        requestAnimationFrame(function () {
            overlay.classList.add("is-open");
            loginLink.focus();
        });
    }

    function closeLoginPrompt() {
        const overlay = document.querySelector(".login-prompt-overlay");
        if (overlay) {
            overlay.classList.remove("is-open");
        }
    }

    function enhanceAdvancedSearch() {
        const toggle = document.querySelector(".search-scope-toggle");
        const popover = document.querySelector(".search-submit-group .search-scope-popover");

        if (!toggle || !popover) {
            return;
        }

        function openMenu() {
            popover.hidden = false;
            toggle.setAttribute("aria-expanded", "true");
        }

        function closeMenu() {
            popover.hidden = true;
            toggle.setAttribute("aria-expanded", "false");
        }

        toggle.addEventListener("click", function (event) {
            event.stopPropagation();
            if (popover.hidden) {
                openMenu();
            } else {
                closeMenu();
            }
        });

        popover.querySelectorAll("input[type='radio']").forEach(function (radio) {
            radio.addEventListener("change", closeMenu);
        });

        document.addEventListener("click", function (event) {
            if (!popover.hidden && !popover.contains(event.target) && !toggle.contains(event.target)) {
                closeMenu();
            }
        });

        document.addEventListener("keydown", function (event) {
            if (event.key === "Escape" && !popover.hidden) {
                closeMenu();
                toggle.focus();
            }
        });
    }

    function setupMobileTopicPicker() {
        const toggle = document.querySelector(".mobile-topic-toggle");
        const menu = document.querySelector(".mobile-topic-menu");

        if (!toggle || !menu) {
            return;
        }

        function closeMenu() {
            menu.hidden = true;
            toggle.setAttribute("aria-expanded", "false");
        }

        toggle.addEventListener("click", function (event) {
            event.stopPropagation();
            const willOpen = menu.hidden;
            menu.hidden = !willOpen;
            toggle.setAttribute("aria-expanded", String(willOpen));
        });

        document.addEventListener("click", function (event) {
            if (!menu.hidden && !menu.contains(event.target) && !toggle.contains(event.target)) {
                closeMenu();
            }
        });

        document.addEventListener("keydown", function (event) {
            if (event.key === "Escape" && !menu.hidden) {
                closeMenu();
                toggle.focus();
            }
        });
    }

    function bindImagePreviews() {
        document.querySelectorAll("input[type='file'][name='images']").forEach(function (input) {
            if (input.dataset.previewBound === "1") {
                return;
            }

            input.dataset.previewBound = "1";
            input.addEventListener("change", function () {
                const form = input.closest("form") || input.parentElement;
                let preview = form.querySelector(".upload-preview");

                if (!preview) {
                    preview = document.createElement("div");
                    preview.className = "upload-preview";
                    input.insertAdjacentElement("afterend", preview);
                }

                preview.innerHTML = "";

                Array.from(input.files || []).slice(0, 6).forEach(function (file) {
                    if (!file.type || !file.type.startsWith("image/")) {
                        return;
                    }

                    const image = document.createElement("img");
                    image.src = URL.createObjectURL(file);
                    image.alt = "待上传图片预览";
                    image.onload = function () {
                        URL.revokeObjectURL(image.src);
                    };
                    preview.appendChild(image);
                });
            });
        });
    }

    async function refreshPostFragments() {
        const scrollY = window.scrollY;
        const response = await fetch(window.location.href, {
            headers: {
                "X-Requested-With": "XMLHttpRequest"
            }
        });

        if (!response.ok) {
            throw new Error("页面片段刷新失败");
        }

        const html = await response.text();
        const doc = new DOMParser().parseFromString(html, "text/html");

        [".comment-section", ".detail-actions"].forEach(function (selector) {
            const current = document.querySelector(selector);
            const fresh = doc.querySelector(selector);

            if (current && fresh) {
                current.replaceWith(fresh);
            }
        });

        bindImagePreviews();
        enhancePanelsAndStats();
        enhanceButtons();
        requestAnimationFrame(function () {
            window.scrollTo({ top: scrollY });
        });
    }

    async function readJsonResponse(response) {
        const text = await response.text();

        try {
            return JSON.parse(text);
        } catch (error) {
            return {
                ok: false,
                error: text.includes("<!DOCTYPE") || text.includes("<html")
                    ? "服务器返回了网页错误，请刷新页面后重试"
                    : "服务器返回内容异常，请稍后再试"
            };
        }
    }

    function setupAjaxInteractions() {
        document.addEventListener("submit", async function (event) {
            const likeForm = event.target.closest("form[action^='/like/']");

            if (likeForm) {
                event.preventDefault();
                const button = likeForm.querySelector("button");

                if (button) {
                    button.disabled = true;
                }

                try {
                    const response = await fetch(likeForm.action, {
                        method: "POST",
                        body: new FormData(likeForm),
                        headers: {
                            "X-Requested-With": "XMLHttpRequest",
                            "Accept": "application/json"
                        }
                    });
                    const data = await readJsonResponse(response);

                    if (!response.ok || !data.ok) {
                        if (data && data.need_login) {
                            showLoginPrompt(data);
                        } else {
                            showToast(data.error || "操作失败，请稍后再试");
                        }
                        return;
                    }

                    if (button) {
                        const likedText = data.is_liked ? "已赞" : "点赞";
                        button.textContent = "👍 " + likedText + " " + data.like_count;
                        button.classList.toggle("liked-btn", Boolean(data.is_liked));
                        button.blur();
                    }
                } catch (error) {
                    showToast("网络异常，点赞失败");
                } finally {
                    if (button) {
                        button.disabled = false;
                    }
                }
                return;
            }

            const commentForm = event.target.closest(".comment-form, .reply-form");

            if (!commentForm) {
                return;
            }

            event.preventDefault();
            const submitButton = commentForm.querySelector("button[type='submit']");

            if (submitButton) {
                submitButton.disabled = true;
                submitButton.dataset.originalText = submitButton.textContent;
                submitButton.textContent = "发布中...";
            }

            try {
                const response = await fetch(commentForm.action, {
                    method: "POST",
                    body: new FormData(commentForm),
                    headers: {
                        "X-Requested-With": "XMLHttpRequest",
                        "Accept": "application/json"
                    }
                });
                    const data = await readJsonResponse(response);

                    if (!response.ok || !data.ok) {
                        if (data && data.need_login) {
                            showLoginPrompt(data);
                        } else {
                            showToast(data.error || "评论发布失败");
                        }
                        return;
                    }

                    await refreshPostFragments();
                    showToast("评论已发布");
                } catch (error) {
                    showToast(error.message || "网络异常，评论发布失败");
                } finally {
                if (submitButton) {
                    submitButton.disabled = false;
                    submitButton.textContent = submitButton.dataset.originalText || "发布";
                }
            }
        });
    }

    function ensureImageLightbox() {
        let lightbox = document.querySelector(".image-lightbox");

        if (!lightbox) {
            lightbox = document.createElement("div");
            lightbox.className = "image-lightbox";
            lightbox.innerHTML = `
                <button type="button" class="image-lightbox-close" aria-label="关闭图片预览">×</button>
                <img src="" alt="图片预览">
            `;
            document.body.appendChild(lightbox);
        }

        const previewImage = lightbox.querySelector("img");
        const closeButton = lightbox.querySelector(".image-lightbox-close");

        function closeLightbox() {
            lightbox.classList.remove("show");
            previewImage.removeAttribute("src");
            document.body.classList.remove("lightbox-open");
        }

        function openLightbox(source, altText) {
            previewImage.src = source;
            previewImage.alt = altText || "图片预览";
            lightbox.classList.add("show");
            document.body.classList.add("lightbox-open");
        }

        document.addEventListener("click", function (event) {
            const image = event.target.closest(".post-image, .comment-image, .announcement-image, .upload-preview img");

            if (!image) {
                return;
            }

            openLightbox(image.currentSrc || image.src, image.alt);
        });

        lightbox.addEventListener("click", function (event) {
            if (event.target === lightbox) {
                closeLightbox();
            }
        });

        closeButton.addEventListener("click", closeLightbox);

        document.addEventListener("keydown", function (event) {
            if (event.key === "Escape" && lightbox.classList.contains("show")) {
                closeLightbox();
            }
        });
    }

    function ensureAiAssistant() {
        if (document.body.dataset.aiEnabled !== "1") {
            return;
        }
        if (document.querySelector(".ai-assistant")) {
            return;
        }

        function getCurrentUserName() {
            const name = (document.querySelector(".user-card h3")?.textContent || "").trim();
            return name && name !== "欢迎光临" ? name : "";
        }

        const currentUserName = getCurrentUserName();
        const welcomeText = currentUserName
            ? "你好，" + currentUserName + "，我可以基于站内公开笔记、评论、公告和用户资料帮你总结、检索和推荐。"
            : "你好，我可以基于站内公开笔记、评论、公告和用户资料帮你总结、检索和推荐。";

        // 全站 AI 浮窗由 JS 统一生成，避免每个模板重复维护同一套结构。
        const assistant = document.createElement("section");
        assistant.className = "ai-assistant";
        assistant.innerHTML = `
            <button type="button" class="ai-toggle" aria-label="打开 AI 问答">AI</button>
            <div class="ai-panel" aria-live="polite">
                <div class="ai-header">
                    <div>
                        <strong>AI 问答助手</strong>
                        <span>DeepSeek-V4-GBU</span>
                    </div>
                    <button type="button" class="ai-close" aria-label="关闭 AI 问答">×</button>
                </div>
                <div class="ai-quick-actions">
                    <button type="button" data-prompt="请总结一下这个网站最近的内容和热门讨论。">总结网站</button>
                    <button type="button" data-prompt="请结合当前页面内容做一个简洁总结。">总结当前页</button>
                    <button type="button" data-prompt="根据站内笔记和发帖人，推荐我应该询问哪位用户，并说明理由。">推荐问谁</button>
                    <button type="button" data-prompt="请帮我查找和课程学习相关的笔记，并给出参考来源。">查找笔记</button>
                </div>
                <div class="ai-messages">
                    <div class="ai-message ai-message-bot" data-ai-welcome></div>
                </div>
                <form class="ai-form">
                    <textarea name="message" rows="2" maxlength="800" placeholder="问问 AI：帮我总结课程学习相关笔记..."></textarea>
                    <button type="submit">发送</button>
                </form>
            </div>
        `;
        document.body.appendChild(assistant);
        assistant.querySelector("[data-ai-welcome]").textContent = welcomeText;

        const toggle = assistant.querySelector(".ai-toggle");
        const panel = assistant.querySelector(".ai-panel");
        const close = assistant.querySelector(".ai-close");
        const form = assistant.querySelector(".ai-form");
        const textarea = assistant.querySelector("textarea");
        const messages = assistant.querySelector(".ai-messages");
        const quickButtons = assistant.querySelectorAll(".ai-quick-actions button");
        const mobileQuery = window.matchMedia("(max-width: 900px)");
        const visualViewport = window.visualViewport;
        let mobileScrollY = 0;
        let sending = false;

        function syncMobileAiViewport() {
            if (!mobileQuery.matches) {
                assistant.classList.remove("ai-keyboard-open");
                document.body.classList.remove("ai-keyboard-active");
                assistant.style.removeProperty("--ai-visual-height");
                assistant.style.removeProperty("--ai-keyboard-offset");
                return;
            }

            const viewportHeight = Math.round(visualViewport ? visualViewport.height : window.innerHeight);
            const viewportTop = visualViewport ? visualViewport.offsetTop : 0;
            const keyboardOffset = Math.max(0, Math.round(window.innerHeight - viewportHeight - viewportTop));
            const keyboardOpen = document.activeElement === textarea && keyboardOffset > 80;

            assistant.style.setProperty("--ai-visual-height", viewportHeight + "px");
            assistant.style.setProperty("--ai-keyboard-offset", keyboardOffset + "px");
            assistant.classList.toggle("ai-keyboard-open", keyboardOpen);
            document.body.classList.toggle("ai-keyboard-active", keyboardOpen);
        }
        const aiHistory = [];  // 多轮对话：累积 {role, content}，请求时带上最近几轮

        function getPageContext() {
            const path = window.location.pathname;
            const search = new URLSearchParams(window.location.search);
            const postMatch = path.match(/^\/post\/(\d+)/);
            const userMatch = path.match(/^\/user\/(\d+)/);

            return {
                path: path,
                post_id: postMatch ? Number(postMatch[1]) : null,
                profile_user_id: userMatch ? Number(userMatch[1]) : null,
                tag: search.get("tag") || "",
                keyword: search.get("keyword") || ""
            };
        }

        function appendMessage(role, text, sources) {
            const message = document.createElement("div");
            message.className = "ai-message ai-message-" + role;
            message.textContent = text;

            if (sources && sources.length) {
                const sourceList = document.createElement("div");
                sourceList.className = "ai-sources";
                sourceList.innerHTML = "<strong>参考来源</strong>";

                sources.forEach(function (source) {
                    const link = document.createElement("a");
                    link.href = source.url;
                    link.textContent = source.title || (source.type + " #" + source.id);
                    sourceList.appendChild(link);
                });

                message.appendChild(sourceList);
            }

            messages.appendChild(message);
            messages.scrollTop = messages.scrollHeight;
            return message;
        }

        function setPanel(open) {
            assistant.classList.toggle("open", open);
            document.body.classList.toggle("ai-panel-active", open && mobileQuery.matches);

            if (open) {
                window.setTimeout(function () {
                    textarea.focus();
                }, 120);
            } else {
                assistant.classList.remove("ai-keyboard-open");
                document.body.classList.remove("ai-keyboard-active");
            }
        }

        async function sendMessage(text) {
            const content = (text || textarea.value || "").trim();

            if (!content || sending) {
                return;
            }

            sending = true;
            form.classList.add("is-sending");
            appendMessage("user", content);
            textarea.value = "";
            const pending = appendMessage("bot", "正在检索站内内容并思考...");

            try {
                const csrfMeta = document.querySelector('meta[name="csrf-token"]');
                const csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";
                const response = await fetch("/api/ai/chat", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRF-Token": csrfToken
                    },
                    body: JSON.stringify({
                        message: content,
                        page_context: getPageContext(),
                        history: aiHistory.slice(-6)
                    })
                });
                const data = await response.json().catch(function () {
                    return { ok: false, error: "AI 服务响应异常" };
                });

                pending.remove();

                if (!response.ok || !data.ok) {
                    appendMessage("bot", data.error || "AI 服务暂时不可用，请稍后再试。");
                    return;
                }

                appendMessage("bot", data.answer || "AI 没有返回内容。", data.sources || []);
                // 多轮：把这轮问答存进历史（下次请求带上，服务端拼进 messages）
                aiHistory.push({ role: "user", content: content });
                if (data.answer) {
                    aiHistory.push({ role: "assistant", content: data.answer });
                }
                if (aiHistory.length > 12) {
                    aiHistory.splice(0, aiHistory.length - 12);
                }
            } catch (error) {
                pending.remove();
                appendMessage("bot", "AI 服务连接失败，请确认校园网或稍后再试。");
            } finally {
                sending = false;
                form.classList.remove("is-sending");
            }
        }

        toggle.addEventListener("click", function () {
            setPanel(!assistant.classList.contains("open"));
        });

        close.addEventListener("click", function () {
            setPanel(false);
        });

        textarea.addEventListener("focus", function () {
            mobileScrollY = window.scrollY;
            syncMobileAiViewport();
            window.setTimeout(function () {
                syncMobileAiViewport();
                if (mobileQuery.matches) {
                    window.scrollTo(0, mobileScrollY);
                }
            }, 80);
        });

        textarea.addEventListener("blur", function () {
            window.setTimeout(syncMobileAiViewport, 80);
        });

        if (visualViewport) {
            visualViewport.addEventListener("resize", syncMobileAiViewport);
            visualViewport.addEventListener("scroll", syncMobileAiViewport);
        }
        window.addEventListener("resize", syncMobileAiViewport);

        document.addEventListener("touchmove", function (event) {
            if (!mobileQuery.matches || !assistant.classList.contains("open")) {
                return;
            }
            if (!messages.contains(event.target)) {
                event.preventDefault();
            }
        }, { passive: false });

        quickButtons.forEach(function (button) {
            button.addEventListener("click", function () {
                setPanel(true);
                sendMessage(button.dataset.prompt);
            });
        });

        document.querySelectorAll(".ai-inline-trigger").forEach(function (button) {
            if (button.dataset.aiBound === "1") {
                return;
            }

            button.dataset.aiBound = "1";
            button.addEventListener("click", function () {
                setPanel(true);
                sendMessage(button.dataset.aiPrompt || button.textContent);
            });
        });

        form.addEventListener("submit", function (event) {
            event.preventDefault();
            sendMessage();
        });
    }

    // ============================================================
    // 评论 @ picker（COLLAB_NOTES §17）
    // 触发条件：
    //   - 只在 .comment-section[data-mention-candidates] 内的 .mention-aware-form 生效
    //   - 候选名单空（树洞贴）时整个功能自动 noop
    // 行为：
    //   - 输入 @ 时弹候选悬浮层，方向键 + Enter 选中插入 "@xxx "
    //   - Esc / 失焦 / 删空触发字符时关闭
    //   - 输入框内只要存在 @ 命中候选 → 启用同表单内 .mention-private-toggle 勾选框
    //     否则禁用并去勾，避免「勾了私聊但其实没 @ 任何人」的歧义
    // ============================================================
    function setupMentionPicker() {
        const section = document.querySelector(".comment-section[data-mention-candidates]");
        if (!section) {
            return;
        }

        let candidates = [];
        try {
            candidates = JSON.parse(section.dataset.mentionCandidates || "[]");
        } catch (_) {
            candidates = [];
        }
        if (!Array.isArray(candidates) || candidates.length === 0) {
            // 树洞贴：候选为空，整套交互不挂
            return;
        }

        const NAME_CHAR = /[A-Za-z0-9_一-龥]/;

        const popup = document.createElement("div");
        popup.className = "mention-popup";
        popup.style.display = "none";
        popup.setAttribute("role", "listbox");
        document.body.appendChild(popup);

        let currentTextarea = null;
        let currentMatchStart = -1;
        let currentItems = [];
        let activeIndex = 0;

        function hidePopup() {
            popup.style.display = "none";
            currentTextarea = null;
            currentMatchStart = -1;
            currentItems = [];
            activeIndex = 0;
        }

        function renderPopup() {
            popup.innerHTML = "";
            currentItems.forEach(function (item, idx) {
                const row = document.createElement("button");
                row.type = "button";
                row.className = "mention-popup-item" + (idx === activeIndex ? " is-active" : "");
                row.textContent = "@" + item.username;
                row.addEventListener("mousedown", function (event) {
                    // mousedown 而不是 click：保留 textarea 焦点
                    event.preventDefault();
                    pickItem(idx);
                });
                popup.appendChild(row);
            });
        }

        function positionPopup() {
            if (!currentTextarea) {
                return;
            }
            const rect = currentTextarea.getBoundingClientRect();
            popup.style.left = (window.scrollX + rect.left) + "px";
            popup.style.top = (window.scrollY + rect.bottom + 4) + "px";
            popup.style.minWidth = Math.max(rect.width / 2, 180) + "px";
            popup.style.display = "block";
        }

        function pickItem(idx) {
            if (!currentTextarea || idx < 0 || idx >= currentItems.length) {
                return;
            }
            const item = currentItems[idx];
            const value = currentTextarea.value;
            const before = value.slice(0, currentMatchStart);
            const cursor = currentTextarea.selectionStart;
            const after = value.slice(cursor);
            const insertion = "@" + item.username + " ";
            currentTextarea.value = before + insertion + after;
            const newPos = (before + insertion).length;
            currentTextarea.setSelectionRange(newPos, newPos);
            hidePopup();
            syncPrivateToggle(currentTextarea);
            currentTextarea.focus();
        }

        function refreshPopup(textarea) {
            const value = textarea.value;
            const cursor = textarea.selectionStart;

            // 向左找最近的 @，且 @ 与游标之间必须全是合法 name 字符
            let i = cursor - 1;
            let matchStart = -1;
            while (i >= 0) {
                const ch = value.charAt(i);
                if (ch === "@") {
                    matchStart = i;
                    break;
                }
                if (!NAME_CHAR.test(ch)) {
                    break;
                }
                i--;
            }
            if (matchStart === -1) {
                hidePopup();
                return;
            }
            // @ 前一位必须是开头或非 name 字符，避免 "email@xxx" 误触发
            if (matchStart > 0) {
                const prev = value.charAt(matchStart - 1);
                if (NAME_CHAR.test(prev)) {
                    hidePopup();
                    return;
                }
            }

            const fragment = value.slice(matchStart + 1, cursor);
            const filtered = candidates.filter(function (u) {
                if (!fragment) return true;
                return u.username.indexOf(fragment) !== -1;
            }).slice(0, 8);

            if (filtered.length === 0) {
                hidePopup();
                return;
            }

            currentTextarea = textarea;
            currentMatchStart = matchStart;
            currentItems = filtered;
            activeIndex = 0;
            renderPopup();
            positionPopup();
        }

        function syncPrivateToggle(textarea) {
            const form = textarea.closest("form");
            if (!form) return;
            const toggle = form.querySelector(".mention-private-toggle input[type='checkbox']");
            if (!toggle) return;
            // 统计文本里有多少 @候选 命中
            const value = textarea.value;
            let hit = false;
            for (let i = 0; i < candidates.length; i++) {
                if (value.indexOf("@" + candidates[i].username) !== -1) {
                    hit = true;
                    break;
                }
            }
            if (hit) {
                toggle.disabled = false;
                toggle.closest(".mention-private-toggle").classList.remove("is-disabled");
            } else {
                toggle.checked = false;
                toggle.disabled = true;
                toggle.closest(".mention-private-toggle").classList.add("is-disabled");
            }
        }

        // 初始时同步所有勾选框为禁用
        section.querySelectorAll(".mention-aware-form textarea").forEach(syncPrivateToggle);

        section.addEventListener("input", function (event) {
            const ta = event.target;
            if (!ta.matches(".mention-aware-form textarea")) return;
            refreshPopup(ta);
            syncPrivateToggle(ta);
        });

        section.addEventListener("keydown", function (event) {
            if (popup.style.display === "none") return;
            const ta = event.target;
            if (ta !== currentTextarea) return;

            if (event.key === "ArrowDown") {
                event.preventDefault();
                activeIndex = (activeIndex + 1) % currentItems.length;
                renderPopup();
            } else if (event.key === "ArrowUp") {
                event.preventDefault();
                activeIndex = (activeIndex - 1 + currentItems.length) % currentItems.length;
                renderPopup();
            } else if (event.key === "Enter") {
                event.preventDefault();
                pickItem(activeIndex);
            } else if (event.key === "Escape") {
                hidePopup();
            }
        });

        section.addEventListener("focusout", function (event) {
            // 延迟关闭：让 mousedown 选项能完成 pick
            setTimeout(function () {
                if (!popup.contains(document.activeElement)) {
                    hidePopup();
                }
            }, 120);
        });

        window.addEventListener("scroll", function () {
            if (currentTextarea) {
                positionPopup();
            }
        }, { passive: true });
    }

    function setupSubmitLoading() {
        document.addEventListener("submit", function (event) {
            const form = event.target;

            if (event.defaultPrevented) {
                return;
            }

            if (
                form.matches(".ai-form")
                || form.matches(".comment-form, .reply-form")
                || form.matches("form[action^='/like/']")
            ) {
                return;
            }

            const button = form.querySelector("button[type='submit']");

            if (!button || button.disabled) {
                return;
            }

            button.dataset.originalText = button.textContent;
            button.classList.add("is-loading");
            button.disabled = true;
            button.textContent = "处理中...";
        });
    }

    function setupBackLinks() {
        // 「← 返回」按钮（partials/back_link.html）：
        // 服务端确认过同站 referrer 的链接带 data-back-history 标记，
        // 点击改走浏览器真实历史 history.back()，而不是跳 href。
        // 多级导航（A→B→C→D）后每页的 Referer 都指向上一页，
        // 纯 referrer 链接会让「返回」在相邻两页间来回跳（循环 bug）；
        // 浏览器历史是"每按一次弹一格"的真栈，天然不会循环。
        // 没带标记的兜底链接（无 referrer / 外站来 / 命中 ignore 列表）
        // 保持普通跳转，永远不经过这里，也就不会跳出站。
        document.addEventListener("click", function (event) {
            if (
                event.defaultPrevented
                || event.metaKey || event.ctrlKey
                || event.shiftKey || event.altKey
            ) {
                return; // 新标签打开等组合键走原生 href
            }

            const link = event.target.closest("a.back-link[data-back-history]");

            if (!link) {
                return;
            }

            event.preventDefault();
            history.back();
        });
    }

    window.toggleReply = function (id) {
        const box = document.getElementById(id);

        if (!box) {
            return;
        }

        const shouldOpen = box.style.display === "none" || box.hidden;
        box.style.display = shouldOpen ? "block" : "none";
        box.classList.toggle("is-expanded", shouldOpen);
    };

    document.addEventListener("DOMContentLoaded", function () {
        ensureCyberBackdrop();
        markMotionReady();
        enhanceButtons();
        enhancePanelsAndStats();
        setActiveNavigation();
        setupScrollAnimations();
        promoteFlashMessages();
        enhanceAdvancedSearch();
        setupMobileTopicPicker();
        ensureBackToTopButton();
        ensureThemeToggleButton();
        bindImagePreviews();
        ensureImageLightbox();
        ensureAiAssistant();
        setupAjaxInteractions();
        setupMentionPicker();
        setupSubmitLoading();
        setupBackLinks();
    });
})();
