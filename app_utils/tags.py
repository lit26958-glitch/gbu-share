"""帖子标签 / 专题相关：清洗、拆分、徽章构造。

数据库中 posts.tags 字段格式：'校园生活、课程学习'（中文顿号分隔）。
"""

import json

from .constants import (
    DEFAULT_POST_TAG,
    MAX_POST_IMAGES,
    MAX_POST_TAGS,
    POST_TAGS,
    TOPIC_STYLE_MAP,
)


def normalize_post_tags(tags):
    """
    清洗用户提交的标签。
    只保留允许的标签，最多 MAX_POST_TAGS 个。

    注意：用户不能直接选「匿名树洞」标签——它只能由审批通过后的树洞投稿走
    create_post() 时由系统注入。这里直接过滤掉，前端误传也不会生效。
    """

    result = []

    for tag in tags:
        tag = str(tag).strip()

        if tag in POST_TAGS and tag not in result:
            result.append(tag)

    return result[:MAX_POST_TAGS]


def split_post_tags(tag_text):
    """
    把数据库中的标签字符串拆成列表。
    例如：'校园生活、课程学习' -> ['校园生活', '课程学习']
    """

    if not tag_text:
        return []

    return [
        tag.strip()
        for tag in str(tag_text).split("、")
        if tag.strip()
    ]


def get_topic_meta(tag):
    icon, key = TOPIC_STYLE_MAP.get(tag, ("#", "default"))
    return {
        "label": tag,
        "icon": icon,
        "key": key,
    }


def build_topic_badges(tag_text):
    return [
        get_topic_meta(tag)
        for tag in split_post_tags(tag_text)
    ] or [get_topic_meta(DEFAULT_POST_TAG)]


def split_post_images(images_text):
    """
    把数据库中的图片 JSON 字符串拆成列表。
    数据库里一般保存为：["uploads/posts/a.png", "uploads/posts/b.png"]
    """

    if not images_text:
        return []

    if isinstance(images_text, list):
        images = images_text
    else:
        try:
            images = json.loads(str(images_text))
        except json.JSONDecodeError:
            images = []

    return [
        str(image).strip()
        for image in images
        if str(image).strip()
    ][:MAX_POST_IMAGES]
