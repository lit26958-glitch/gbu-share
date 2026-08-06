"""自动生成头像 + 头像/背景路径解析。

设计目标：让默认头像告别千篇一律的 default.png。
- 只要用户没自己上传头像（数据库里是 'avatars/default.png' 或为空），
  就根据昵称/学号生成一个稳定的渐变色 + 首字符头像。
- 同一个 seed 永远渲染成同一张图，方便用户辨认。
- SVG 由 core blueprint 的 /avatar/auto/<token>.svg 路由直接返回，
  浏览器可强缓存；不依赖 Pillow。
"""

import hashlib
import html

from flask import url_for

import database as db

from .constants import DEFAULT_AVATAR_PATH
from .runtime_state import _AVATAR_SEED_CACHE
from .time_text import row_to_dict


# 特殊账号的头像字符 override：seed 命中下表 → 用 emoji 代替首字符。
# 关键场景：「小浪」首字符是「小」太冷淡了，换成 🐋 一眼能认出来是 AI；
# 「树洞君」也顺手给个 🌳 让对外署名更整体。
# 注意 seed 是昵称的完整字符串（来自 _AVATAR_SEED_CACHE），不是首字符。
_AVATAR_EMOJI_OVERRIDES = {
    "小浪": "🐋",
    "🌳 树洞君": "🌳",
}


# 一组对暗色文字友好的柔和渐变（避开太刺眼的纯色）。
_AVATAR_GRADIENT_PALETTE = [
    ("#00b7c2", "#7d6bff"),
    ("#39d5ff", "#0098a5"),
    ("#ff6dd8", "#7d6bff"),
    ("#ff8a3d", "#ff4f8b"),
    ("#61ffd7", "#1c6bff"),
    ("#ffce5c", "#ff6dd8"),
    ("#5bd1ff", "#2f80ed"),
    ("#a76bff", "#39d5ff"),
    ("#34c38f", "#00b7c2"),
    ("#f76e8c", "#a76bff"),
    ("#ffb86b", "#34c38f"),
    ("#2dd4bf", "#7d6bff"),
]


def normalize_avatar_path(avatar):
    """
    统一头像路径。
    数据库存的是 static 下相对路径，例如：
    - avatars/default.png
    - uploads/avatars/xxx.png
    """

    avatar = str(avatar or "").strip()

    if not avatar:
        return DEFAULT_AVATAR_PATH

    if avatar.startswith("avatars/") or avatar.startswith("uploads/avatars/"):
        return avatar

    return f"avatars/{avatar}"


def normalize_background_path(background_image):
    """统一主页背景图路径。"""

    background_image = str(background_image or "").strip()

    if not background_image:
        return ""

    if background_image.startswith("uploads/backgrounds/"):
        return background_image

    return background_image


def get_user_avatar_path(user_id):
    """根据用户 id 获取头像路径。"""

    user = row_to_dict(db.get_user_by_id(user_id))

    if user and user.get("avatar"):
        return normalize_avatar_path(user.get("avatar"))

    return DEFAULT_AVATAR_PATH


def get_user_background_path(user_id):
    """根据用户 id 获取背景图路径。"""

    user = row_to_dict(db.get_user_by_id(user_id))

    if user and user.get("background_image"):
        return normalize_background_path(user.get("background_image"))

    return ""


def _is_auto_avatar(avatar):
    """是否还没有上传过头像，需要走自动生成。"""

    value = (avatar or "").strip()
    return value == "" or value == DEFAULT_AVATAR_PATH


def _avatar_initial(seed):
    """取 seed 第一个可显示字符当作头像主字符。

    特殊账号（小浪 / 树洞君）直接命中 _AVATAR_EMOJI_OVERRIDES，
    返回完整 emoji 而不是首字符。
    """

    text = (seed or "").strip()
    if not text:
        return "·"

    override = _AVATAR_EMOJI_OVERRIDES.get(text)
    if override:
        return override

    return text[0].upper()


def _avatar_gradient(seed):
    """根据 seed 稳定选一对渐变色。"""

    digest = hashlib.md5((seed or "").encode("utf-8")).digest()
    index = digest[0] % len(_AVATAR_GRADIENT_PALETTE)
    return _AVATAR_GRADIENT_PALETTE[index]


def render_auto_avatar_svg(seed):
    """生成稳定渐变 + 首字符的圆形头像 SVG。"""

    initial = _avatar_initial(seed)
    color_a, color_b = _avatar_gradient(seed)
    # 让渐变方向也跟着 seed 变一点，避免所有头像都一个角度
    digest = hashlib.md5((seed or "").encode("utf-8")).digest()
    angle = (digest[1] % 12) * 30

    # 中文/emoji 字符宽，缩小一点字号避免溢出。
    # emoji 在 BMP 外（码点 > 0xFFFF，例如 🐋 U+1F40B），需要再小一点以居中显示。
    if initial and ord(initial[0]) > 0xFFFF:
        font_size = 72  # 单 emoji 占满圆心，反而要大一点
    elif initial and ord(initial[0]) > 127:
        font_size = 56
    else:
        font_size = 68
    safe_initial = html.escape(initial)

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">'
        f'<defs><linearGradient id="g" gradientTransform="rotate({angle} 0.5 0.5)">'
        f'<stop offset="0%" stop-color="{color_a}"/>'
        f'<stop offset="100%" stop-color="{color_b}"/>'
        '</linearGradient></defs>'
        '<rect width="128" height="128" rx="64" fill="url(#g)"/>'
        '<text x="64" y="64" text-anchor="middle" dominant-baseline="central"'
        ' fill="#ffffff" font-family="Microsoft YaHei,Arial,sans-serif"'
        f' font-size="{font_size}" font-weight="600"'
        ' style="paint-order:stroke;letter-spacing:0">'
        f'{safe_initial}</text></svg>'
    )


def _avatar_seed_token(seed):
    """把 seed 里的非 ASCII 字符压缩成稳定短哈希，便于放进 URL。

    昵称里中文很常见，用作 URL 段会被 %xx 转义看着很丑，
    所以这里直接哈希一下当作路由参数。
    """

    raw = (seed or "").strip() or "anon"
    digest = hashlib.md5(raw.encode("utf-8")).hexdigest()
    return digest[:16]


def auto_avatar_url(seed):
    """生成用于 <img src> 的自动头像 URL。

    端点名当前是 "page_auto_avatar"（在 app.py 里注册）。
    迁移到 core blueprint 后，会统一改成 "core.auto_avatar"。
    """

    raw = (seed or "").strip() or "anon"
    token = _avatar_seed_token(raw)
    _AVATAR_SEED_CACHE[token] = raw
    return url_for("core.auto_avatar", token=token)


def avatar_url(avatar, *seed_candidates):
    """模板里统一用这个拿头像 URL。

    - 有上传过头像 -> 走 /static/<avatar>
    - 没上传头像   -> 用第一个非空的 seed_candidate 生成 SVG
    """

    if not _is_auto_avatar(avatar):
        return url_for("static", filename=normalize_avatar_path(avatar))

    for candidate in seed_candidates:
        if candidate is None:
            continue
        text = str(candidate).strip()
        if text:
            return auto_avatar_url(text)

    return auto_avatar_url("anon")
