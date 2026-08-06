"""被管理员删除的不当内容签名 —— 防止完全相同内容再次发布。

签名集合保存在 runtime_state.BANNED_CONTENT_SIGNATURES（进程内状态，
重启即清空）。如果要持久化，未来可以挪到数据库。
"""

from .runtime_state import BANNED_CONTENT_SIGNATURES


def ban_content_signature(title, content):
    """记录被管理员删除的不当内容。"""

    signature = str(hash(title.strip() + "||" + content.strip()))
    BANNED_CONTENT_SIGNATURES.add(signature)


def is_content_banned(title, content):
    """判断内容是否被封禁。"""

    signature = str(hash(title.strip() + "||" + content.strip()))
    return signature in BANNED_CONTENT_SIGNATURES
