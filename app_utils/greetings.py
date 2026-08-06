"""时间感知问候 + 校园彩蛋。

替代千篇一律的「欢迎回来，今天也要好好学习！」。
优先级：节日/季节性事件 > 学期周（期末/开学）> 深夜/早晨/工作时段
返回 {"title": ..., "kind": ...}，模板里可以拿 kind 做装饰（如期末加 banner）。
"""

import random
from datetime import datetime


# 节日按 (月, 日) 命中，写实际想体现校园感的，不堆全部国家假日
_GREETING_FESTIVALS = {
    (1, 1):   ("元旦快乐 🎉 新一年的笔记从这里开始", "festival"),
    (2, 14):  ("情人节 💌 在论坛上找到你的搭子了吗？", "festival"),
    (3, 8):   ("三八节快乐 🌷 致每一位优秀的她", "festival"),
    (3, 12):  ("植树节 🌱 给校园种棵小树", "festival"),
    (4, 1):   ("愚人节 🎭 今天的帖子真假难辨", "festival"),
    (5, 1):   ("劳动节快乐 🛠 别忘了好好休息", "festival"),
    (5, 4):   ("青年节 🚩 致每一个热血的灵魂", "festival"),
    (6, 1):   ("儿童节快乐 🎈 大学生也有过节的权利", "festival"),
    (9, 10):  ("教师节 🌹 别忘了感谢你最喜欢的那位老师", "festival"),
    (10, 1):  ("国庆节 🇨🇳 假期快乐，记得发游记", "festival"),
    (10, 31): ("万圣节 🎃 不给糖就发帖", "festival"),
    (12, 24): ("平安夜 🎄 给同学发个祝福吧", "festival"),
    (12, 25): ("圣诞快乐 🎁 校园的雪还没下吗？", "festival"),
}

# 期末周（粗略估计：中国高校通常 1 月初 + 6 月底/7 月初）
_FINAL_EXAM_WINDOWS = [
    ((1, 1),  (1, 20)),
    ((6, 15), (7, 10)),
    ((12, 25), (12, 31)),  # 早期末
]

_DEEP_NIGHT_TIPS = [
    "凌晨 {h} 点了还不睡？记得给眼睛留口饭",
    "夜猫子上线 🌙 写完帖记得去睡觉",
    "深夜冲浪选手 +1 ☕ 别把脑细胞耗完",
    "都 {h} 点了，明天还有早八吗？",
]

_EARLY_MORNING_TIPS = [
    "早起的鸟儿 🐦 占座的同学辛苦了",
    "新的一天开始啦 ☀️ 今天目标是什么？",
    "{h} 点的校园，安静得能听见自习室翻书声",
]

_AFTERNOON_TIPS = [
    "下午好 ☕ 咖啡续命中？",
    "下午茶时间到 🍵 来论坛喘口气",
    "学得有点累的话，刷会儿帖也不亏 📚",
]

_EVENING_TIPS = [
    "晚上好 🌆 今天在论坛留下了什么？",
    "结束了一天，来看看大家在聊啥吧",
    "夜幕降临 🌃 论坛比朋友圈热闹多了",
]


def _in_window(today_month, today_day, window):
    """判断 (month, day) 是否在 ((m1,d1), (m2,d2)) 窗口里。"""

    (m1, d1), (m2, d2) = window
    today = (today_month, today_day)
    return (m1, d1) <= today <= (m2, d2)


def build_user_greeting(now=None):
    """根据当前时间返回 {"title": str, "kind": str}。

    kind 可能值：festival / final / morning / day / afternoon / evening / night
    模板里可以根据 kind 决定要不要加 banner 装饰。
    """

    if now is None:
        now = datetime.now()

    month_day = (now.month, now.day)
    hour = now.hour

    # 1) 节日：最高优先级
    festival = _GREETING_FESTIVALS.get(month_day)
    if festival is not None:
        title, kind = festival
        return {"title": title, "kind": kind}

    # 2) 期末周
    for window in _FINAL_EXAM_WINDOWS:
        if _in_window(now.month, now.day, window):
            return {
                "title": "期末加油 💪 早睡早起，复习有计划",
                "kind": "final",
            }

    # 3) 时段性问候。文案按时段池子里随机选一条，
    #    用日期 + 小时做种子，保证一小时内同一用户看到的是同一句，
    #    不会因为刷新刷出来一堆不同句子。
    seed = now.year * 1000 + now.timetuple().tm_yday * 24 + hour
    rng = random.Random(seed)

    if 0 <= hour < 5:
        title = rng.choice(_DEEP_NIGHT_TIPS).format(h=hour)
        return {"title": title, "kind": "night"}

    if 5 <= hour < 9:
        title = rng.choice(_EARLY_MORNING_TIPS).format(h=hour)
        return {"title": title, "kind": "morning"}

    if 9 <= hour < 13:
        return {"title": "上午好 ☀️ 今天也要好好上课", "kind": "day"}

    if 13 <= hour < 18:
        title = rng.choice(_AFTERNOON_TIPS)
        return {"title": title, "kind": "afternoon"}

    # 18 - 23
    title = rng.choice(_EVENING_TIPS)
    return {"title": title, "kind": "evening"}
