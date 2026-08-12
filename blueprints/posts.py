"""posts blueprint: 帖子核心子系统 —— 发帖、详情、删帖、评论、点赞、投票、置顶、举报、附件下载。

路由：
- GET/POST /new                                       -> posts.new
- GET  /post/<int:post_id>                            -> posts.detail
- GET/POST /post/<int:post_id>/edit                   -> posts.edit       （仅作者本人，禁树洞贴）
- GET  /post/<int:post_id>/attachment                 -> posts.attachment
- POST /post/<int:post_id>/delete                     -> posts.delete
- POST /post/<int:post_id>/poll/delete                -> posts.delete_poll （仅作者本人）
- POST /post/<int:post_id>/profile-pin                -> posts.profile_pin
- POST /post/<int:post_id>/topic-pin                  -> posts.topic_pin
- POST /poll/<int:poll_id>/vote                       -> posts.vote_poll
- POST /comment/<int:post_id>                         -> posts.comment
- POST /comment/<int:comment_id>/delete               -> posts.delete_comment
- POST /like/post/<int:post_id>                       -> posts.like
- POST /like/comment/<int:comment_id>/<int:post_id>   -> posts.like_comment
- POST /report/<target_type>/<int:target_id>          -> posts.report

评论 / 投票 / 点赞 / 举报本来可以单独拆 bp，但跟帖子是强耦合关系
（评论必须挂在 post 上、投票挂在 post 上、举报靠 admin 处理但触发点在 post 详情页），
独立 bp 反而会让 import 关系变复杂，所以并入 posts。
"""

from pathlib import Path

from flask import (
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

import database as db

from app_utils.anonymity import is_anonymous_post, mask_comment_for_view
from app_utils.auth_helpers import require_login_or_json, wants_json_response
from app_utils.avatars import get_user_avatar_path, normalize_avatar_path
from app_utils.ban import ban_content_signature, is_content_banned
from app_utils.bot import post_bot_reply, should_trigger_for_comment
from app_utils.constants import (
    ANONYMOUS_TAG,
    DEFAULT_POST_TAG,
    MAX_ATTACHMENT_SIZE_BYTES,
    MAX_POLL_OPTIONS,
    MAX_POST_IMAGES,
    MAX_POST_TAGS,
    POST_ATTACHMENT_UPLOAD_DIR,
    POST_TAGS,
)
from app_utils.hot_strip import build_post_stats
from app_utils.markdown import render_comment_markdown, render_markdown
from app_utils.mentions import extract_mention_names, resolve_mentions
from app_utils.notifications import (
    notification_actor_name,
    notify_admins,
    notify_comment_owner,
    notify_post_owner,
)
from app_utils.reports import report_target_label
from app_utils.tags import (
    build_topic_badges,
    normalize_post_tags,
    split_post_images,
    split_post_tags,
)
from app_utils.time_text import row_to_dict, rows_to_list, safe_int
from app_utils.uploads import (
    build_post_attachment_view,
    cleanup_uploaded_assets,
    collect_comment_asset_paths,
    collect_post_asset_paths,
    save_comment_images,
    save_post_attachment,
    save_post_images,
)
from app_utils.anonymity import _row_field  # noqa: F401  (used inside build_comments_view)

from campusshare.extensions import limiter
from campusshare.policies.comment_visibility import can_interact_with_comment


bp = Blueprint("posts", __name__)


# =====================================================
# 本模块私有 helper
# =====================================================
# 这些函数只被 posts 路由使用，独立放在这里避免膨胀 app_utils。

def _is_current_user_liked(target_type, target_id):
    """判断当前登录用户是否点赞。未登录直接返回 False。"""

    user_id = session.get("user_id")

    if not user_id:
        return False

    return db.is_liked(
        user_id=user_id,
        target_type=target_type,
        target_id=str(target_id),
    )


def _parse_poll_form():
    """读取发帖表单中的投票字段。"""

    poll_enabled = request.form.get("has_poll") == "1"
    poll_question = request.form.get("poll_question", "").strip()
    poll_options = [
        option.strip()
        for option in request.form.getlist("poll_options")
        if option.strip()
    ]

    if not poll_enabled:
        return False, "", []

    if not poll_question:
        raise ValueError("请填写投票题目")

    if len(poll_options) < 2:
        raise ValueError("投票至少需要 2 个选项")

    if len(poll_options) > MAX_POLL_OPTIONS:
        raise ValueError(f"投票选项最多 {MAX_POLL_OPTIONS} 个")

    return True, poll_question, poll_options


def _render_new_post_form(
    title="",
    content="",
    selected_tags=None,
    poll_enabled=False,
    poll_question="",
    poll_options=None,
    edit_mode=False,
    edit_post_id=None,
    existing_images=None,
    existing_poll=None,
):
    """统一渲染发帖/编辑表单，避免校验失败时丢失用户已填写内容。

    edit_mode=True 时：标题/按钮文案改为编辑语义；表单 action 指向 /post/<id>/edit；
    投票区禁用（参见 COLLAB §17 编辑约束），但已有投票时渲染"删除投票"按钮。
    existing_images 是预览用的图片相对路径列表（编辑模式才会传）。
    """

    return render_template(
        "new_post.html",
        post_tags=POST_TAGS,
        anonymous_tag=ANONYMOUS_TAG,
        max_post_tags=MAX_POST_TAGS,
        max_post_images=MAX_POST_IMAGES,
        max_attachment_size_mb=MAX_ATTACHMENT_SIZE_BYTES // (1024 * 1024),
        allowed_attachment_extensions="zip、7z、rar、tar、gz、tgz、bz2、xz",
        max_poll_options=MAX_POLL_OPTIONS,
        draft_title=title,
        draft_content=content,
        selected_tags=selected_tags or [],
        poll_enabled=poll_enabled,
        poll_question=poll_question,
        poll_options=poll_options or ["", ""],
        edit_mode=edit_mode,
        edit_post_id=edit_post_id,
        existing_images=existing_images or [],
        existing_poll=existing_poll,
    )


def _build_comments_view(post_id, post=None):
    """构建评论树。

    数据库里的 comments.parent_id 已经支持任意一条评论作为父级。
    这里把按时间排序的扁平数据组装成树，模板就能递归渲染"回复的回复"。

    如果 post 是匿名树洞贴：
    - 评论作者的 username/avatar/user_id 会被 mask 成假名（楼主显示「🌟 楼主」）。
    - reply_to_username 也是 mask 后的值（不会用真实昵称泄露身份）。
    """

    comment_rows = rows_to_list(db.get_comments_by_post_id(post_id))
    current_user_id = session.get("user_id")
    current_user_admin = db.is_admin(current_user_id)
    liked_comment_ids = db.get_liked_comment_ids(
        current_user_id,
        [comment["id"] for comment in comment_rows],
    )

    # post 没传时尝试自己拉一份，保持向后兼容
    if post is None:
        post = row_to_dict(db.get_post_by_id(post_id)) or {}

    post_author_id = post.get("user_id") if isinstance(post, dict) else None
    if post_author_id is None and post:
        post_author_id = _row_field(post, "user_id") or None

    # 一次性把本帖所有评论的 mention 列表取出来，避免 N+1
    mentions_by_comment = db.get_mentions_for_post(post_id)
    # 计算当前 viewer 被 @ 的 comment_id 集合（私聊可见性判定用）
    viewer_mentioned_in = set()
    if current_user_id:
        for cid, mlist in mentions_by_comment.items():
            if any(m["id"] == current_user_id for m in mlist):
                viewer_mentioned_in.add(cid)

    comment_map = {}
    root_comments = []

    for comment in comment_rows:
        is_private = bool(safe_int(comment.get("private_to_mentions")))
        cid = comment["id"]
        # 可见性判定（COLLAB_NOTES §17）：
        # - 非私聊评论：所有人可见
        # - 私聊评论：作者 / 被 @ 用户 / 站点 admin 可见；其他人和未登录全部隐藏
        if is_private:
            is_author = comment.get("user_id") == current_user_id
            if not (is_author or current_user_admin or cid in viewer_mentioned_in):
                continue

        comment_view = {
            "id": cid,
            "content": render_comment_markdown(
                comment.get("content", ""),
                mentions=mentions_by_comment.get(cid, []),
            ),
            "images": split_post_images(comment.get("images", "")),
            "created_at": comment.get("created_at", ""),
            "user_id": comment.get("user_id"),
            "username": comment.get("username", "未知用户"),
            "avatar": normalize_avatar_path(comment.get("avatar")),
            "like_count": safe_int(comment.get("like_count")),
            "is_liked": cid in liked_comment_ids,
            "can_delete": (
                current_user_admin or comment.get("user_id") == current_user_id
            ),
            "parent_id": comment.get("parent_id"),
            "reply_to_username": "",
            "children": [],
            "posted_as_submitter": bool(safe_int(comment.get("posted_as_submitter"))),
            "private_to_mentions": is_private,
            "mentions": mentions_by_comment.get(cid, []),
            # 当 viewer 是 admin 且非被 @ / 非作者时，提示其以管理员身份审阅了私聊评论
            "viewed_as_admin": bool(
                is_private
                and current_user_admin
                and comment.get("user_id") != current_user_id
                and cid not in viewer_mentioned_in
            ),
        }
        # 必须在父子关系建立之前 mask；否则 reply_to_username 会读到真实昵称
        comment_map[cid] = mask_comment_for_view(
            comment_view, post, post_author_id, current_user_id
        )

    for comment in comment_map.values():
        parent = comment_map.get(comment.get("parent_id"))

        if parent:
            comment["reply_to_username"] = parent["username"]
            parent["children"].append(comment)
        else:
            root_comments.append(comment)

    # 视觉扁平化：把每个顶层评论下「孙子辈及更深」的回复全部 hoist 到顶层评论
    # 的 children 平级。原因：评论卡片是真嵌套在 DOM 里的（外层 padding 会
    # 推挤内层），无限嵌套会把页面向右挤成阶梯。
    # 数据层不变（parent_id、reply_to_username 都按真实父子关系保留），用户
    # 仍能从「回复 XX」蓝标看清谁回的谁；只是渲染最多两层（楼层 → 回复）。
    for root in root_comments:
        flat_children = []

        def _collect(node):
            for child in node.get("children", []):
                flat_children.append(child)
                _collect(child)

        _collect(root)
        # 按 id 升序 = 按发布时间正序，保证后回复的排在更下面
        flat_children.sort(key=lambda c: c["id"])
        # 替换为扁平列表；清空每个 child 的 children 避免模板继续递归
        root["children"] = flat_children
        for child in flat_children:
            child["children"] = []

    return root_comments


# =====================================================
# 发布帖子 / 详情 / 删除
# =====================================================

@bp.route("/new", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
@limiter.limit("30 per hour", methods=["POST"])
def new():
    """发布新帖子。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    if db.get_user_by_id(session["user_id"]) is None:
        session.clear()
        flash("登录状态已失效，请重新登录")
        return redirect(url_for("auth.login"))

    # 树洞管理员不能发普通帖（避免角色越界）。
    # 他们能做的是审批树洞投稿、发树洞公告，普通发帖入口对他们关闭。
    if db.is_tree_hole_admin(session["user_id"]):
        flash("树洞管理员账号不能发普通帖，请使用「🌳 我审树洞」入口")
        return redirect(url_for("core.index"))

    if request.method == "GET":
        return _render_new_post_form()

    title = request.form.get("title", "").strip()
    content = request.form.get("content", "").strip()
    raw_tags = request.form.getlist("tags")
    poll_enabled = request.form.get("has_poll") == "1"
    poll_question = request.form.get("poll_question", "").strip()
    poll_option_inputs = request.form.getlist("poll_options")

    tags = normalize_post_tags(raw_tags)

    if not tags:
        tags = [DEFAULT_POST_TAG]

    if not title or not content:
        flash("标题和内容不能为空")
        return _render_new_post_form(
            title=title,
            content=content,
            selected_tags=tags,
            poll_enabled=poll_enabled,
            poll_question=poll_question,
            poll_options=poll_option_inputs,
        )

    if len(raw_tags) > MAX_POST_TAGS:
        flash(f"主题标签最多选择 {MAX_POST_TAGS} 个")
        return _render_new_post_form(
            title=title,
            content=content,
            selected_tags=tags,
            poll_enabled=poll_enabled,
            poll_question=poll_question,
            poll_options=poll_option_inputs,
        )

    if len(title) > 200:
        flash("标题不能超过 200 字")
        return _render_new_post_form(
            title=title,
            content=content,
            selected_tags=tags,
            poll_enabled=poll_enabled,
            poll_question=poll_question,
            poll_options=poll_option_inputs,
        )

    if is_content_banned(title, content):
        flash("该内容被标记为不当言论，无法再次发布")
        return _render_new_post_form(
            title=title,
            content=content,
            selected_tags=tags,
            poll_enabled=poll_enabled,
            poll_question=poll_question,
            poll_options=poll_option_inputs,
        )

    try:
        poll_enabled, poll_question, poll_options = _parse_poll_form()
    except ValueError as error:
        flash(str(error))
        return _render_new_post_form(
            title=title,
            content=content,
            selected_tags=tags,
            poll_enabled=True,
            poll_question=poll_question,
            poll_options=poll_option_inputs,
        )

    post_id = None
    post_images = []
    post_attachment = None

    try:
        post_images = save_post_images(request.files.getlist("images"))
        post_attachment = save_post_attachment(request.files.get("attachment"))

        post_id = db.create_post(
            user_id=session["user_id"],
            title=title,
            content=content,
            tags=tags,
            images=post_images,
            attachment=post_attachment,
        )

        if poll_enabled:
            db.create_poll(post_id, poll_question, poll_options)

    except ValueError as error:
        if post_id is not None:
            db.delete_post(post_id)

        cleanup_uploaded_assets(post_images, post_attachment)
        flash(str(error))
        return _render_new_post_form(
            title=title,
            content=content,
            selected_tags=tags,
            poll_enabled=poll_enabled,
            poll_question=poll_question,
            poll_options=poll_options if poll_enabled else poll_option_inputs,
        )

    flash("发布成功")
    return redirect(url_for("core.index"))


@bp.route("/post/<int:post_id>")
def detail(post_id):
    """帖子详情页。"""

    post = row_to_dict(db.get_post_by_id(post_id))

    if not post:
        return "<h2>帖子不存在</h2>", 404

    # 只有从帖子列表、推荐区、个人主页等入口点击进入时才增加浏览量。
    # 增加后立即重定向到干净详情页，避免用户刷新详情页反复刷浏览量。
    if request.args.get("source") in {"list", "recommend", "topic-pin", "profile"}:
        db.increment_post_view_count(post_id)
        return redirect(url_for("posts.detail", post_id=post_id))

    # 重新读取帖子，保证浏览量是最新的
    post = row_to_dict(db.get_post_by_id(post_id))
    author = row_to_dict(db.get_user_by_id(post.get("user_id")))
    stats = build_post_stats(post)

    post_view = {
        "id": post["id"],
        "title": post.get("title", ""),
        "content": render_markdown(post.get("content", "")),
        "tag": post.get("tag", "") or DEFAULT_POST_TAG,
        "tags": split_post_tags(post.get("tag", "")),
        "tag_badges": build_topic_badges(post.get("tag", "")),
        "topic_pinned_tags": db.get_topic_pins_for_post(post_id),
        "profile_pinned": bool(safe_int(post.get("profile_pinned"))),
        "images": split_post_images(post.get("images", "")),
        "attachment": build_post_attachment_view(post),
        "user_id": post.get("user_id"),
        "username": author.get("username", "未知用户") if author else "未知用户",
        "avatar": get_user_avatar_path(post.get("user_id")),
        "created_at": post.get("created_at", ""),
        "edited_at": post.get("edited_at") or "",
        "view_count": stats["view_count"],
        "like_count": stats["like_count"],
        "is_liked": _is_current_user_liked("post", post_id),
        "comment_count": stats["comment_count"],
        "is_anonymous": is_anonymous_post(post),
    }
    # 表白墙模式下，树洞贴的作者本身就是「🌳 树洞君」系统账号；
    # 真实身份保护是通过"投稿人 ↔ 帖子"的映射存到 tree_hole_submissions，
    # 帖子层面不再 mask 作者位（否则会把"树洞君"换成假名，反而破坏栏目署名）。

    # 投稿人身份评论：
    # - 仅匿名树洞贴有效
    # - 当前登录用户必须是这条贴对应投稿的真实 submitter_id
    viewer_is_submitter = (
        post_view["is_anonymous"]
        and session.get("user_id") is not None
        and db.is_tree_hole_post_submitter(post_id, session.get("user_id"))
    )

    # @ 候选名单：树洞贴禁用 @ → 列表为空，前端隐藏所有 @ 入口。
    # 普通帖 = 楼主 + 已评论用户（去重，db 层负责）。
    mention_candidates = (
        [] if post_view["is_anonymous"] else db.list_post_participants(post_id)
    )

    return render_template(
        "post_detail.html",
        post=post_view,
        comments=_build_comments_view(post_id, post=post),
        poll=db.get_poll_results(post_id, session.get("user_id")),
        current_user_admin=db.is_admin(session.get("user_id")),
        viewer_is_submitter=viewer_is_submitter,
        mention_candidates=mention_candidates,
    )


@bp.route("/post/<int:post_id>/attachment")
def attachment(post_id):
    """下载帖子文件分享附件。"""

    post = row_to_dict(db.get_post_by_id(post_id))

    if not post:
        return "<h2>帖子不存在</h2>", 404

    attachment_view = build_post_attachment_view(post)

    if not attachment_view:
        return "<h2>附件不存在</h2>", 404

    if attachment_view["expired"]:
        flash("附件已超过两周有效期，无法下载")
        return redirect(url_for("posts.detail", post_id=post_id))

    filename = Path(attachment_view["path"]).name
    file_path = POST_ATTACHMENT_UPLOAD_DIR / filename

    if not file_path.exists():
        flash("附件文件不存在，可能已被清理")
        return redirect(url_for("posts.detail", post_id=post_id))

    return send_from_directory(
        POST_ATTACHMENT_UPLOAD_DIR,
        filename,
        as_attachment=True,
        download_name=attachment_view["filename"],
    )


@bp.route("/poll/<int:poll_id>/vote", methods=["POST"])
def vote_poll(poll_id):
    """提交帖子里的单选投票。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    poll = row_to_dict(db.get_poll_by_id(poll_id))

    if not poll:
        return "<h2>投票不存在</h2>", 404

    option_id = safe_int(request.form.get("option_id"))

    if not option_id:
        flash("请选择一个选项")
        return redirect(url_for("posts.detail", post_id=poll["post_id"]))

    try:
        db.vote_poll(poll_id, option_id, session["user_id"])
        flash("投票成功")
    except ValueError as error:
        flash(str(error))

    return redirect(url_for("posts.detail", post_id=poll["post_id"]))


@bp.route("/post/<int:post_id>/delete", methods=["POST"])
def delete(post_id):
    """删除帖子：作者本人或管理员可以删除。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    post = row_to_dict(db.get_post_by_id(post_id))

    if not post:
        flash("帖子不存在")
        return redirect(url_for("core.index"))

    is_owner = post.get("user_id") == session["user_id"]
    is_admin_user = db.is_admin(session["user_id"])

    if not is_owner and not is_admin_user:
        flash("只能删除自己的帖子")
        return redirect(url_for("core.index"))

    if is_admin_user and not is_owner:
        ban_content_signature(
            post.get("title", ""),
            post.get("content", ""),
        )

    image_paths, attachment_path = collect_post_asset_paths(post_id)
    # 管理员删除时传入 deleted_by 以写入审计日志
    deleted_by = session["user_id"] if (is_admin_user and not is_owner) else None
    db.delete_post(post_id, deleted_by=deleted_by)
    # 软删除：30 天保留期内不删除对应文件，由 purge-deleted CLI 统一清理

    flash("帖子已删除")
    return redirect(url_for("core.index"))


# =====================================================
# 编辑帖子（仅作者本人；树洞贴禁止编辑）
# =====================================================

def _guard_post_edit(post_id):
    """所有编辑相关路由统一鉴权入口；返回 (post_dict, error_redirect)。

    满足任一条件即拒绝（error_redirect 非 None）：
    - 未登录
    - 帖子不存在
    - 当前用户不是作者
    - 是匿名树洞贴（树洞贴一经审批不可编辑，须先删后重投）
    """

    if not session.get("user_id"):
        return None, redirect(url_for("auth.login"))

    post = row_to_dict(db.get_post_by_id(post_id))
    if not post:
        flash("帖子不存在")
        return None, redirect(url_for("core.index"))

    if int(post.get("user_id") or 0) != int(session["user_id"]):
        flash("只能编辑自己的帖子")
        return None, redirect(url_for("posts.detail", post_id=post_id))

    if is_anonymous_post(post):
        flash("树洞贴一经审批不可编辑；如需修改请联系树洞管理员删除后重新投稿")
        return None, redirect(url_for("posts.detail", post_id=post_id))

    return post, None


@bp.route("/post/<int:post_id>/edit", methods=["GET", "POST"])
def edit(post_id):
    """作者编辑自己的帖子：标题/正文/标签/图片。投票和附件由独立入口处理。"""

    post, guard = _guard_post_edit(post_id)
    if guard is not None:
        return guard

    existing_images = split_post_images(post.get("images", ""))
    existing_poll = db.get_poll_results(post_id, session.get("user_id"))
    selected_tags = split_post_tags(post.get("tags") or post.get("tag") or "")

    if request.method == "GET":
        return _render_new_post_form(
            title=post.get("title", ""),
            content=post.get("content", ""),
            selected_tags=selected_tags,
            edit_mode=True,
            edit_post_id=post_id,
            existing_images=existing_images,
            existing_poll=existing_poll,
        )

    # POST
    title = request.form.get("title", "").strip()
    content = request.form.get("content", "").strip()
    raw_tags = request.form.getlist("tags")
    tags = normalize_post_tags(raw_tags) or [DEFAULT_POST_TAG]

    # 表单回显参数（编辑失败时复用）
    render_failure = lambda: _render_new_post_form(  # noqa: E731
        title=title,
        content=content,
        selected_tags=tags,
        edit_mode=True,
        edit_post_id=post_id,
        existing_images=existing_images,
        existing_poll=existing_poll,
    )

    if not title or not content:
        flash("标题和内容不能为空")
        return render_failure()

    if len(raw_tags) > MAX_POST_TAGS:
        flash(f"主题标签最多选择 {MAX_POST_TAGS} 个")
        return render_failure()

    if len(title) > 200:
        flash("标题不能超过 200 字")
        return render_failure()

    if is_content_banned(title, content):
        flash("该内容被标记为不当言论，无法发布")
        return render_failure()

    # 图片管理：编辑模式下接收
    #   keep_images (重复字段，每个值是要保留的旧图相对路径)
    #   images (新上传文件列表，追加)
    keep_paths = [
        p.strip() for p in request.form.getlist("keep_images") if p.strip()
    ]
    # 只保留确实存在于原帖里的路径，防止伪造路径夹带 URL
    keep_paths = [p for p in keep_paths if p in existing_images]

    new_uploaded = []
    try:
        new_uploaded = save_post_images(request.files.getlist("images"))
    except ValueError as error:
        flash(str(error))
        return render_failure()

    final_images = keep_paths + new_uploaded
    if len(final_images) > MAX_POST_IMAGES:
        # 清掉刚上传的新图，避免留下孤儿
        cleanup_uploaded_assets(new_uploaded, None)
        flash(f"帖子图片最多 {MAX_POST_IMAGES} 张")
        return render_failure()

    try:
        ok = db.update_post(
            post_id=post_id,
            user_id=session["user_id"],
            title=title,
            content=content,
            tags=tags,
            images=final_images,
        )
    except ValueError as error:
        cleanup_uploaded_assets(new_uploaded, None)
        flash(str(error))
        return render_failure()

    if not ok:
        cleanup_uploaded_assets(new_uploaded, None)
        flash("更新失败，请刷新后重试")
        return render_failure()

    # 删除"用户取消保留"的旧图磁盘文件
    removed = [p for p in existing_images if p not in keep_paths]
    if removed:
        cleanup_uploaded_assets(removed, None)

    flash("帖子已更新")
    return redirect(url_for("posts.detail", post_id=post_id))


@bp.route("/post/<int:post_id>/poll/delete", methods=["POST"])
def delete_poll(post_id):
    """作者删除自己帖子上的投票。编辑流程里投票本身不可改，只能整体删。"""

    post, guard = _guard_post_edit(post_id)
    if guard is not None:
        return guard

    ok = db.delete_poll_by_post(post_id, session["user_id"])
    flash("投票已删除" if ok else "该帖子没有投票或已被删除")
    return redirect(url_for("posts.edit", post_id=post_id))


# =====================================================
# 评论 / 回复
# =====================================================

@bp.route("/comment/<int:post_id>", methods=["POST"])
@limiter.limit("10 per minute", methods=["POST"])
@limiter.limit("100 per hour", methods=["POST"])
def comment(post_id):
    """发表评论或回复评论。"""

    guard = require_login_or_json("comment")
    if guard is not None:
        return guard

    content = request.form.get("content", "").strip()
    parent_id = request.form.get("parent_id", "").strip()
    # 「以投稿人身份评论」勾选框：只有树洞贴的真实投稿人能用
    requested_as_submitter = request.form.get("as_submitter") == "1"
    posted_as_submitter = (
        requested_as_submitter
        and db.is_tree_hole_post_submitter(post_id, session.get("user_id"))
    )
    # 「仅 @ 的人可见」勾选框（COLLAB_NOTES §17）
    private_requested = request.form.get("private_to_mentions") == "1"

    # 取一次帖子用于树洞判定 + 候选 @ 用户名单
    post_row = row_to_dict(db.get_post_by_id(post_id))
    if post_row is None:
        if wants_json_response():
            return jsonify({"ok": False, "error": "帖子不存在"}), 404
        flash("帖子不存在")
        return redirect(url_for("core.index"))

    is_anonymous = is_anonymous_post(post_row)

    # 解析 @ + 私聊勾选：树洞贴一律拒绝
    mention_users = []
    if not is_anonymous and content:
        allowed = db.list_post_participants(post_id)
        mention_users = resolve_mentions(content, allowed)
    elif is_anonymous and (private_requested or extract_mention_names(content)):
        # 树洞贴里有人想用 @ / 私聊 —— 直接拒绝，不静默忽略
        if wants_json_response():
            return jsonify({
                "ok": False,
                "error": "匿名树洞贴不支持 @ 和私聊评论"
            }), 400
        flash("匿名树洞贴不支持 @ 和私聊评论")
        return redirect(url_for("posts.detail", post_id=post_id))

    # 私聊勾选生效条件：非树洞贴 + 至少 @ 了一个有效用户
    private_to_mentions = bool(private_requested and mention_users and not is_anonymous)
    if private_requested and not mention_users and not is_anonymous:
        if wants_json_response():
            return jsonify({
                "ok": False,
                "error": "勾选「仅 @ 的人可见」时必须至少 @ 一个本帖参与过的用户"
            }), 400
        flash("勾选「仅 @ 的人可见」时必须至少 @ 一个本帖参与过的用户")
        return redirect(url_for("posts.detail", post_id=post_id))

    try:
        comment_images = save_comment_images(request.files.getlist("images"))
    except ValueError as error:
        if wants_json_response():
            return jsonify({"ok": False, "error": str(error)}), 400
        flash(str(error))
        return redirect(url_for("posts.detail", post_id=post_id))

    if not content and not comment_images:
        if wants_json_response():
            return jsonify({"ok": False, "error": "评论内容和图片不能同时为空"}), 400
        flash("评论内容和图片不能同时为空")
        return redirect(url_for("posts.detail", post_id=post_id))

    if len(content) > 500:
        if wants_json_response():
            return jsonify({"ok": False, "error": "评论不能超过 500 字"}), 400
        flash("评论不能超过 500 字")
        return redirect(url_for("posts.detail", post_id=post_id))

    try:
        comment_id = db.create_comment(
            user_id=session["user_id"],
            post_id=post_id,
            content=content,
            reply_to=parent_id,
            images=comment_images,
            posted_as_submitter=posted_as_submitter,
            private_to_mentions=private_to_mentions,
            mention_user_ids=[u["id"] for u in mention_users],
        )
        actor_name = notification_actor_name()

        # 通知去重集合：避免楼主同时是被 @ 的人、或父评论作者同时被 @ 时发两条
        already_notified = set()
        commenter_id = session["user_id"]
        already_notified.add(commenter_id)  # 自己评论自己不发通知

        # 被 @ 的用户通知（私聊评论时这是唯一的通知通道）
        for mu in mention_users:
            if mu["id"] in already_notified:
                continue
            already_notified.add(mu["id"])
            db.create_notification(
                recipient_id=mu["id"],
                actor_id=commenter_id,
                notification_type="mention",
                message=f"{actor_name} 在评论里 @ 了你",
                post_id=post_id,
                comment_id=comment_id,
            )

        # 私聊评论不发"楼主有新评论"/"父评论被回复"通知——这是私聊语义的核心。
        if not private_to_mentions:
            if parent_id:
                parent_row = row_to_dict(db.get_comment_by_id(int(parent_id)))
                parent_author = (parent_row or {}).get("user_id")
                if parent_author and parent_author not in already_notified:
                    already_notified.add(parent_author)
                    notify_comment_owner(
                        parent_id,
                        "reply_comment",
                        f"{actor_name} 回复了你的评论",
                        related_comment_id=comment_id,
                    )
            else:
                post_author = post_row.get("user_id")
                if post_author and post_author not in already_notified:
                    already_notified.add(post_author)
                    notify_post_owner(
                        post_id,
                        "comment_post",
                        f"{actor_name} 评论了你的帖子",
                        comment_id=comment_id,
                    )
    except ValueError as error:
        cleanup_uploaded_assets(comment_images)
        if wants_json_response():
            return jsonify({"ok": False, "error": str(error)}), 400
        flash(str(error))
        return redirect(url_for("posts.detail", post_id=post_id))

    # 「🌊 小浪」机器人触发：评论作者 @ 了 bot 时同步调 DeepSeek 落一条 bot 回复。
    # 防自我循环 / 限流 / AI 未配置 / 调用失败 全部在 bot 模块里兜底，永不抛异常。
    # 私聊评论里 bot 虽是被 @ 的人之一，但其回复必须继承私聊可见范围，
    # 并把原评论作者作为 bot 回复的可见对象，不能把私聊语义带到公开区。
    if should_trigger_for_comment(commenter_id, [u["id"] for u in mention_users]):
        post_bot_reply(
            post_id=post_id,
            parent_comment_id=comment_id,
            trigger_comment_text=content,
            trigger_author_name=actor_name,
            trigger_author_id=commenter_id,
            private_to_mentions=private_to_mentions,
        )

    if wants_json_response():
        return jsonify(
            {
                "ok": True,
                "post_id": post_id,
                "comment_count": len(rows_to_list(db.get_comments_by_post_id(post_id))),
            }
        )

    return redirect(url_for("posts.detail", post_id=post_id))


@bp.route("/comment/<int:comment_id>/delete", methods=["POST"])
def delete_comment(comment_id):
    """允许评论作者和管理员删除一棵评论子树。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    comment_row = row_to_dict(db.get_comment_by_id(comment_id))

    if not comment_row:
        flash("评论不存在")
        return redirect(url_for("core.index"))

    post_id = comment_row.get("post_id")

    if comment_row.get("user_id") != session.get("user_id") and not db.is_admin(session.get("user_id")):
        flash("只能删除自己的评论")
        return redirect(url_for("posts.detail", post_id=post_id))

    image_paths = collect_comment_asset_paths(comment_id)
    # 管理员删除时传入 deleted_by 以写入审计日志
    is_admin_user = db.is_admin(session.get("user_id"))
    is_owner = comment_row.get("user_id") == session.get("user_id")
    deleted_by = session["user_id"] if (is_admin_user and not is_owner) else None
    db.delete_comment(comment_id, deleted_by=deleted_by)
    # 软删除：30 天保留期内不删除对应文件，由 purge-deleted CLI 统一清理
    flash("评论已删除")
    return redirect(url_for("posts.detail", post_id=post_id))


# =====================================================
# 点赞
# =====================================================

@bp.route("/like/post/<int:post_id>", methods=["POST"])
def like(post_id):
    """点赞或取消点赞帖子。"""

    guard = require_login_or_json("like_post")
    if guard is not None:
        return guard

    action = db.toggle_like(
        user_id=session["user_id"],
        target_type="post",
        target_id=str(post_id),
    )
    if action == "liked":
        notify_post_owner(
            post_id,
            "like_post",
            f"{notification_actor_name()} 点赞了你的帖子",
        )

    if wants_json_response():
        return jsonify(
            {
                "ok": True,
                "target_type": "post",
                "target_id": post_id,
                "is_liked": action == "liked",
                "like_count": db.get_like_count("post", str(post_id)),
            }
        )

    return redirect(url_for("posts.detail", post_id=post_id))


@bp.route("/like/comment/<int:comment_id>/<int:post_id>", methods=["POST"])
def like_comment(comment_id, post_id):
    """点赞或取消点赞评论。"""

    guard = require_login_or_json("like_comment")
    if guard is not None:
        return guard

    # 可见性校验：必须能看到评论才能点赞
    if not can_interact_with_comment(comment_id, session.get("user_id")):
        flash("评论不存在")
        return redirect(url_for("posts.detail", post_id=post_id))

    if not db.is_comment_in_post(comment_id, post_id):
        flash("评论不存在或不属于当前帖子")
        return redirect(url_for("posts.detail", post_id=post_id))

    action = db.toggle_like(
        user_id=session["user_id"],
        target_type="comment",
        target_id=str(comment_id),
    )
    if action == "liked":
        notify_comment_owner(
            comment_id,
            "like_comment",
            f"{notification_actor_name()} 点赞了你的评论",
        )

    if wants_json_response():
        return jsonify(
            {
                "ok": True,
                "target_type": "comment",
                "target_id": comment_id,
                "post_id": post_id,
                "is_liked": action == "liked",
                "like_count": db.get_like_count("comment", str(comment_id)),
            }
        )

    return redirect(url_for("posts.detail", post_id=post_id))


# =====================================================
# 置顶
# =====================================================

@bp.route("/post/<int:post_id>/profile-pin", methods=["POST"])
def profile_pin(post_id):
    """作者在自己的主页置顶或取消置顶帖子。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    pinned = request.form.get("pinned") == "1"

    try:
        db.set_profile_pin(post_id, session["user_id"], pinned)
        flash("已置顶到个人主页" if pinned else "已取消个人主页置顶")
    except (ValueError, PermissionError) as error:
        flash(str(error))

    return redirect(url_for("users.profile", user_id=session["user_id"]))


@bp.route("/post/<int:post_id>/topic-pin", methods=["POST"])
def topic_pin(post_id):
    """管理员在帖子所属专题中置顶或取消置顶帖子。"""

    if not session.get("user_id"):
        return redirect(url_for("auth.login"))

    tag = request.form.get("tag", "").strip()
    pinned = request.form.get("pinned") == "1"

    try:
        db.set_topic_pin(post_id, tag, session["user_id"], pinned)
        flash(f"已在“{tag}”专题置顶" if pinned else f"已取消“{tag}”专题置顶")
    except (ValueError, PermissionError) as error:
        flash(str(error))

    return redirect(url_for("posts.detail", post_id=post_id))


# =====================================================
# 举报
# =====================================================
# 举报提交在 posts 这边（用户从帖子/评论详情页发起），
# 处理（认领 / 删除 / 驳回）在 blueprints/admin.py。

@bp.route("/report/<target_type>/<int:target_id>", methods=["POST"])
@limiter.limit("5 per hour", methods=["POST"])
def report(target_type, target_id):
    """提交对帖子或评论的举报。"""

    guard = require_login_or_json("report")
    if guard is not None:
        return guard

    # 评论举报需要可见性校验：看不到的评论不允许举报
    if target_type == "comment":
        if not can_interact_with_comment(target_id, session.get("user_id")):
            flash("评论不存在")
            redirect_post_id = request.form.get("post_id", "").strip()
            if redirect_post_id:
                return redirect(url_for("posts.detail", post_id=redirect_post_id))
            return redirect(url_for("core.index"))

    reason = request.form.get("reason", "").strip()
    redirect_post_id = request.form.get("post_id", "").strip()

    try:
        report_id = db.create_report(
            target_type=target_type,
            target_id=target_id,
            reporter_id=session["user_id"],
            reason=reason,
        )
        report_row = row_to_dict(db.get_report_by_id(report_id))
        notify_admins(
            "admin_report_pending",
            f"有新的举报待处理：{report_target_label(report_row)}",
            actor_id=session.get("user_id"),
            post_id=report_row.get("post_id"),
            comment_id=report_row.get("target_id") if target_type == "comment" else None,
        )
        flash("举报已提交，管理员会尽快处理")
    except ValueError as error:
        flash(str(error))

    if redirect_post_id:
        return redirect(url_for("posts.detail", post_id=redirect_post_id))

    if target_type == "post":
        return redirect(url_for("posts.detail", post_id=target_id))

    return redirect(url_for("core.index"))
