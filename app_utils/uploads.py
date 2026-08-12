"""图片 / 附件保存与清理。

包含：
- 图片单张 / 多张保存（帖子 / 公告 / 评论 / 头像 / 背景图）
- 附件保存（带 TTL 过期时间）
- 失败回滚清理 cleanup_uploaded_assets
- 删帖/删评前的资源路径收集
- 前端 canvas 裁剪 PNG data URL 保存
"""

import base64
import binascii
import logging
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.utils import secure_filename

import database as db

from .constants import (
    ALLOWED_ATTACHMENT_EXTENSIONS,
    ALLOWED_IMAGE_EXTENSIONS,
    ALLOWED_IMAGE_FORMATS,
    ANNOUNCEMENT_IMAGE_STATIC_PREFIX,
    ANNOUNCEMENT_IMAGE_UPLOAD_DIR,
    BASE_DIR,
    COMMENT_IMAGE_STATIC_PREFIX,
    COMMENT_IMAGE_UPLOAD_DIR,
    MAX_ANNOUNCEMENT_IMAGES,
    MAX_ATTACHMENT_SIZE_BYTES,
    MAX_COMMENT_IMAGES,
    MAX_IMAGE_SIZE_BYTES,
    MAX_POST_IMAGES,
    POST_ATTACHMENT_TTL_DAYS,
    POST_ATTACHMENT_UPLOAD_DIR,
    POST_IMAGE_STATIC_PREFIX,
    POST_IMAGE_UPLOAD_DIR,
    USER_AVATAR_STATIC_PREFIX,
    USER_AVATAR_UPLOAD_DIR,
    USER_BACKGROUND_STATIC_PREFIX,
    USER_BACKGROUND_UPLOAD_DIR,
)
from .tags import split_post_images
from .time_text import parse_local_timestamp, row_to_dict, rows_to_list, safe_int


_logger = logging.getLogger("campus_share.uploads")


def is_allowed_image_filename(filename):
    """判断图片后缀是否合法。"""

    ext = Path(filename).suffix.lower().lstrip(".")
    return ext in ALLOWED_IMAGE_EXTENSIONS


def get_attachment_extension(filename):
    """识别附件后缀，兼容 .tar.gz 这类双后缀压缩包。"""

    filename = str(filename or "").strip().lower()

    for ext in (".tar.gz", ".tar.bz2", ".tar.xz"):
        if filename.endswith(ext):
            return ext

    return Path(filename).suffix.lower()


def is_allowed_attachment_filename(filename):
    """判断文件分享附件是否为允许的压缩包格式。"""

    return get_attachment_extension(filename).lstrip(".") in ALLOWED_ATTACHMENT_EXTENSIONS


def clean_original_filename(filename):
    """去掉浏览器可能带来的路径，只保留用户原始文件名。"""

    filename = str(filename or "").replace("\\", "/")
    return filename.rsplit("/", 1)[-1].strip() or "attachment"


def format_file_size(size):
    """把字节数格式化为适合页面展示的大小。"""

    size = safe_int(size)

    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"

    if size >= 1024:
        return f"{size / 1024:.1f} KB"

    return f"{size} B"


def save_single_image(file, upload_dir, static_prefix):
    """
    保存单张图片。

    返回：
        static 下的相对路径，例如 uploads/avatars/xxx.png
    """

    if not file or not file.filename:
        return ""

    if not is_allowed_image_filename(file.filename):
        raise ValueError("图片只支持 jpg、jpeg、png、gif、webp 格式")

    # 检查文件大小
    file.stream.seek(0, 2)
    file_size = file.stream.tell()
    file.stream.seek(0)

    if file_size > MAX_IMAGE_SIZE_BYTES:
        raise ValueError("单张图片不能超过 5MB")

    try:
        image = Image.open(file.stream)
        detected_format = (image.format or "").upper()
        image.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError("图片文件内容无法识别，请上传真实图片") from exc

    if detected_format not in ALLOWED_IMAGE_FORMATS:
        raise ValueError("图片内容格式只支持 jpg、jpeg、png、gif、webp")

    file.stream.seek(0)
    image = Image.open(file.stream)
    image = ImageOps.exif_transpose(image)
    ext, save_format = ALLOWED_IMAGE_FORMATS[detected_format]

    filename = secure_filename(
        f"{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:8]}{ext}"
    )

    save_path = upload_dir / filename

    if save_format == "JPEG" and image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    elif save_format in ("PNG", "WEBP") and image.mode == "P":
        image = image.convert("RGBA")

    image.save(save_path, format=save_format)

    return f"{static_prefix}/{filename}"


def save_post_attachment(file):
    """保存帖子文件分享附件；文件本身不放在 static 下，必须走下载路由。"""

    if not file or not file.filename:
        return None

    original_name = clean_original_filename(file.filename)

    if not is_allowed_attachment_filename(original_name):
        raise ValueError("附件只支持 zip、7z、rar、tar、gz、tgz、bz2、xz 等压缩包格式")

    file.stream.seek(0, 2)
    file_size = file.stream.tell()
    file.stream.seek(0)

    if file_size > MAX_ATTACHMENT_SIZE_BYTES:
        raise ValueError("附件大小不能超过 20MB")

    ext = get_attachment_extension(original_name)
    filename = secure_filename(
        f"{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:8]}{ext}"
    ) or f"{uuid.uuid4().hex}{ext}"
    save_path = POST_ATTACHMENT_UPLOAD_DIR / filename
    file.save(save_path)

    uploaded_at = datetime.now()
    expires_at = uploaded_at + timedelta(days=POST_ATTACHMENT_TTL_DAYS)

    return {
        "path": filename,
        "filename": original_name,
        "size": file_size,
        "uploaded_at": uploaded_at.strftime("%Y-%m-%d %H:%M:%S"),
        "expires_at": expires_at.strftime("%Y-%m-%d %H:%M:%S"),
    }


def build_post_attachment_view(post):
    """把数据库里的附件字段整理成模板可直接展示的结构。"""

    path = str(post.get("attachment_path") or "").strip()

    if not path:
        return None

    expires_at_text = post.get("attachment_expires_at") or ""
    expires_at = parse_local_timestamp(expires_at_text)
    expired = bool(expires_at and datetime.now() > expires_at)

    return {
        "path": path,
        "filename": str(post.get("attachment_filename") or Path(path).name).strip(),
        "size": safe_int(post.get("attachment_size")),
        "size_label": format_file_size(post.get("attachment_size")),
        "uploaded_at": post.get("attachment_uploaded_at") or "",
        "expires_at": expires_at_text,
        "expired": expired,
    }


def save_post_images(files):
    """保存帖子图片，最多 MAX_POST_IMAGES 张。"""

    selected_files = [
        file
        for file in files
        if file and file.filename
    ]

    if len(selected_files) > MAX_POST_IMAGES:
        raise ValueError(f"图片最多上传 {MAX_POST_IMAGES} 张")

    image_paths = []

    for file in selected_files:
        image_paths.append(
            save_single_image(
                file=file,
                upload_dir=POST_IMAGE_UPLOAD_DIR,
                static_prefix=POST_IMAGE_STATIC_PREFIX,
            )
        )

    return [
        image_path
        for image_path in image_paths
        if image_path
    ]


def save_announcement_images(files):
    """保存公告图片，最多 MAX_ANNOUNCEMENT_IMAGES 张。"""

    selected_files = [
        file
        for file in files
        if file and file.filename
    ]

    if len(selected_files) > MAX_ANNOUNCEMENT_IMAGES:
        raise ValueError(f"公告图片最多上传 {MAX_ANNOUNCEMENT_IMAGES} 张")

    image_paths = []

    for file in selected_files:
        image_paths.append(
            save_single_image(
                file=file,
                upload_dir=ANNOUNCEMENT_IMAGE_UPLOAD_DIR,
                static_prefix=ANNOUNCEMENT_IMAGE_STATIC_PREFIX,
            )
        )

    return [
        image_path
        for image_path in image_paths
        if image_path
    ]


def save_comment_images(files):
    """保存评论图片，最多 MAX_COMMENT_IMAGES 张。"""

    selected_files = [
        file
        for file in files
        if file and file.filename
    ]

    if len(selected_files) > MAX_COMMENT_IMAGES:
        raise ValueError(f"评论图片最多上传 {MAX_COMMENT_IMAGES} 张")

    image_paths = []

    for file in selected_files:
        image_paths.append(
            save_single_image(
                file=file,
                upload_dir=COMMENT_IMAGE_UPLOAD_DIR,
                static_prefix=COMMENT_IMAGE_STATIC_PREFIX,
            )
        )

    return [
        image_path
        for image_path in image_paths
        if image_path
    ]


def delete_uploaded_image(static_path):
    """Delete one image saved under static/uploads or private/comments.

    Public images (posts, announcements, avatars, backgrounds) are stored
    under ``static/uploads/`` and referenced as ``uploads/xxx``.
    Private comment images are stored under ``private/comments/`` and
    referenced as ``comments/xxx``.
    """

    static_path = str(static_path or "").strip().replace("\\", "/")

    if not static_path:
        return

    # 公开图片：uploads/posts/xxx.png, uploads/avatars/xxx.png 等
    if static_path.startswith("uploads/"):
        target = (BASE_DIR / "static" / static_path).resolve()
        uploads_root = (BASE_DIR / "static" / "uploads").resolve()
        try:
            target.relative_to(uploads_root)
        except ValueError:
            return
        if target.is_file():
            target.unlink()
        return

    # 私密评论图片：comments/xxx.png
    if static_path.startswith("comments/"):
        target = COMMENT_IMAGE_UPLOAD_DIR / Path(static_path).name
        try:
            target.resolve().relative_to(COMMENT_IMAGE_UPLOAD_DIR.resolve())
        except ValueError:
            return
        if target.is_file():
            target.unlink()
        return


def delete_uploaded_attachment(filename):
    """Delete one private attachment file from the file-share directory."""

    filename = Path(str(filename or "")).name

    if not filename:
        return

    target = (POST_ATTACHMENT_UPLOAD_DIR / filename).resolve()

    try:
        target.relative_to(POST_ATTACHMENT_UPLOAD_DIR.resolve())
    except ValueError:
        return

    if target.is_file():
        target.unlink()


def cleanup_uploaded_assets(image_paths=None, attachment=None):
    """Best-effort cleanup for uploaded files that are no longer referenced."""

    for image_path in image_paths or []:
        try:
            delete_uploaded_image(image_path)
        except OSError:
            _logger.warning("Failed to delete uploaded image %s", image_path)

    if attachment:
        try:
            delete_uploaded_attachment(attachment.get("path") if isinstance(attachment, dict) else attachment)
        except OSError:
            _logger.warning("Failed to delete uploaded attachment %s", attachment)


def collect_post_asset_paths(post_id):
    """Collect post, comment, and attachment files before deleting a post."""

    post = row_to_dict(db.get_post_by_id(post_id))
    images = []
    attachment = None

    if post:
        images.extend(split_post_images(post.get("images", "")))
        attachment = post.get("attachment_path")

    for comment in rows_to_list(db.get_comments_by_post_id(post_id)):
        images.extend(split_post_images(comment.get("images", "")))

    return images, attachment


def collect_comment_asset_paths(comment_id):
    """Collect images for a comment and all nested replies before deletion."""

    comment = row_to_dict(db.get_comment_by_id(comment_id))

    if not comment:
        return []

    comments = rows_to_list(db.get_comments_by_post_id(comment.get("post_id")))
    children_by_parent = {}

    for item in comments:
        children_by_parent.setdefault(item.get("parent_id"), []).append(item)

    images = []
    stack = [comment_id]

    while stack:
        current_id = stack.pop()
        current = next((item for item in comments if item.get("id") == current_id), None)

        if current:
            images.extend(split_post_images(current.get("images", "")))

        stack.extend(child.get("id") for child in children_by_parent.get(current_id, []))

    return images


def save_cropped_image_data(data_url, upload_dir, static_prefix, error_label):
    """保存前端 canvas 裁剪后的 PNG data URL。"""

    data_url = str(data_url or "").strip()

    if not data_url:
        return ""

    prefix = "data:image/png;base64,"

    if not data_url.startswith(prefix):
        raise ValueError(f"{error_label}裁剪数据格式不正确")

    try:
        image_bytes = base64.b64decode(data_url[len(prefix):], validate=True)
    except (ValueError, binascii.Error):
        raise ValueError(f"{error_label}裁剪数据无法解析")

    if len(image_bytes) > MAX_IMAGE_SIZE_BYTES:
        raise ValueError(f"{error_label}图片不能超过 5MB")

    filename = secure_filename(
        f"{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{uuid.uuid4().hex[:8]}.png"
    )
    save_path = upload_dir / filename
    save_path.write_bytes(image_bytes)

    return f"{static_prefix}/{filename}"


def save_cropped_avatar_data(data_url):
    """保存前端 canvas 裁剪后的头像 data URL。"""

    return save_cropped_image_data(
        data_url=data_url,
        upload_dir=USER_AVATAR_UPLOAD_DIR,
        static_prefix=USER_AVATAR_STATIC_PREFIX,
        error_label="头像",
    )


def save_cropped_background_data(data_url):
    """保存前端 canvas 裁剪后的主页背景 data URL。"""

    return save_cropped_image_data(
        data_url=data_url,
        upload_dir=USER_BACKGROUND_UPLOAD_DIR,
        static_prefix=USER_BACKGROUND_STATIC_PREFIX,
        error_label="背景图",
    )
