"""一次性 seed 脚本：为明天的演示营造一个"已经活跃"的氛围。

对每个专题至少写 1 篇真实感帖子 + 多人互动评论 + 点赞。
所有新增账号密码统一 demo123，与 README 演示账号一致。

跑法：
  cd GBU_campus_notes
  python seed_demo_activity.py

幂等性：靠帖子标题去重——同标题已存在则跳过整条剧本。
所以可以重复执行；已经播种过的不会重复创建。
"""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

# 让 import database 成功
BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

import database as db
from app_utils.constants import POST_TAGS


# =====================================================
# 1. 演示用账号（学号 25100002-25100012）
# =====================================================

DEMO_USERS = [
    ("25100002", "阿酥"),
    ("25100003", "麦麦"),
    ("25100004", "老李"),
    ("25100005", "喵酱"),
    ("25100006", "桥本"),
    ("25100007", "小七"),
    ("25100008", "阿凯"),
    ("25100009", "林深"),
    ("25100010", "苏打"),
    ("25100011", "小满"),
    ("25100012", "陈也"),
]

DEMO_PASSWORD = "demo123"


def ensure_users():
    """注册缺失的演示账号；已存在的跳过。"""
    created = []
    skipped = []
    for student_no, username in DEMO_USERS:
        if db.is_student_no_registered(student_no):
            skipped.append(student_no)
            continue
        try:
            db.create_user(student_no, username, DEMO_PASSWORD)
            created.append(student_no)
        except ValueError as exc:
            print(f"  ! 跳过 {student_no} ({username}): {exc}")
    return created, skipped


# =====================================================
# 2. 工具：按昵称解析 user_id（带缓存）
# =====================================================

_NAME_CACHE = {}


def uid(username):
    """昵称 → user_id。整脚本只用昵称，便于校对。"""
    if username in _NAME_CACHE:
        return _NAME_CACHE[username]
    user_id = db.get_user_id_by_username(username)
    if user_id is None:
        raise RuntimeError(f"找不到用户：{username}")
    _NAME_CACHE[username] = user_id
    return user_id


# =====================================================
# 3. 工具：幂等创建一篇帖子 + 评论 + 点赞
# =====================================================

def title_exists(title):
    with closing(db.get_db_connection()) as conn:
        row = conn.execute(
            "SELECT id FROM posts WHERE title = ? LIMIT 1",
            (title,),
        ).fetchone()
        return row["id"] if row else None


def seed_post(author, title, content, tag, comments=None, likers=None):
    """创建一篇帖子并按剧本写评论/点赞。

    comments 格式：
      [
        {"by": "昵称", "text": "内容", "replies": [{"by": ..., "text": ...}, ...]},
        ...
      ]
    likers 是给主帖点赞的昵称列表。
    """
    existing = title_exists(title)
    if existing:
        print(f"  - 跳过（已存在）：{title}")
        return existing

    post_id = db.create_post(uid(author), title, content, tag=tag)

    # 评论
    for c in comments or []:
        cid = db.create_comment(post_id, uid(c["by"]), content=c["text"])
        # 给评论自身点几个赞
        for liker in c.get("liked_by", []):
            db.toggle_like(uid(liker), "comment", cid)
        # 子回复
        for r in c.get("replies", []):
            rid = db.create_comment(post_id, uid(r["by"]), content=r["text"], parent_id=cid)
            for liker in r.get("liked_by", []):
                db.toggle_like(uid(liker), "comment", rid)

    # 主帖点赞
    for liker in likers or []:
        db.toggle_like(uid(liker), "post", post_id)

    print(f"  ✓ 已创建：[{tag}] {title}")
    return post_id


# =====================================================
# 4. 剧本（按 13 个专题逐个走）
# =====================================================

def run_scripts():
    # ---------- 生涯规划 ----------
    seed_post(
        "林深",
        "大二选方向：保研/考研/直接工作，过来人怎么选？",
        ("下学期就要分流，最近一直在纠结。\n\n"
         "目前 GPA 3.6 左右，编程基础一般，对 AI 方向有点兴趣但也怕卷不动。\n"
         "想听听学长学姐当时是怎么权衡的，特别是工作那条线，简历需要在大二就开始准备了吗？"),
        "生涯规划",
        comments=[
            {"by": "francis", "text": "我个人经验：先别急着选赛道，**先把一门拿手语言练到能写 demo**，三条线哪条都能走。",
             "liked_by": ["阿酥", "麦麦", "桥本"]},
            {"by": "老李", "text": "GPA 3.6 不低了，保研在我们学院前 15% 大概率有戏，但要看院里政策。可以先去找辅导员问清楚名额。",
             "replies": [
                 {"by": "林深", "text": "好的，谢谢老李！我去问一下，回头反馈"},
             ]},
            {"by": "苏打", "text": "工作线建议大二暑期就找一段实习，哪怕是小公司也行，简历比一切都重要。"},
            {"by": "桥本", "text": "AI 卷是真卷，但岗位也多，关键看你能不能坚持读论文。",
             "liked_by": ["francis"]},
        ],
        likers=["阿酥", "麦麦", "桥本", "苏打", "francis", "小七", "user1"],
    )

    seed_post(
        "麦麦",
        "想去交换一年，时间会不会耽误保研？",
        ("学校有一批英国和新加坡的交换项目，下学期可以申请。\n"
         "听说交换那年成绩不计入保研 GPA，但课时会断档，怕回来跟不上。有交换过的同学说说体验吗？"),
        "生涯规划",
        comments=[
            {"by": "小七", "text": "我大三上去过香港半年，回来确实补课比较累，但是经历真的值。",
             "liked_by": ["麦麦", "苏打"]},
            {"by": "阿凯", "text": "保研政策每年都可能调整，建议直接去问教务处，论坛听到的版本都不一定准。"},
        ],
        likers=["小七", "林深", "苏打"],
    )

    # ---------- 求助&答疑 ----------
    seed_post(
        "喵酱",
        "学校 VPN 一直掉线，有人有解吗？",
        ("最近想在外面连校内图书馆数据库，但 VPN 客户端每次连上 5 分钟就断。\n"
         "用的是学校官网下载的版本，Windows 11。有同学遇到一样的问题吗？"),
        "求助&答疑",
        comments=[
            {"by": "桥本", "text": "我也是！我换成了 OpenVPN 配置文件，稳定多了。需要的话我私聊给你。",
             "liked_by": ["喵酱", "陈也"]},
            {"by": "阿酥", "text": "试试关掉 IPv6，我之前就是这个问题。",
             "replies": [
                 {"by": "喵酱", "text": "试了关 IPv6，确实稳定了一点，先观察一晚！"},
             ]},
        ],
        likers=["桥本", "陈也", "阿凯"],
    )

    seed_post(
        "user1",
        "图书馆研讨间预约规则有人知道吗？",
        ("看官网写每天 18:00 放第二天的号，但我连续三天 18:00:01 抢都说"
         "今日预约已满。是不是有什么我不知道的内幕？"),
        "求助&答疑",
        comments=[
            {"by": "苏打", "text": "你要 18:00 整点点确认，**不是 18:00 才点进页面**，提前 30 秒打开页面预填好。",
             "liked_by": ["user1", "麦麦", "阿酥"],
             "replies": [
                 {"by": "user1", "text": "原来如此，今晚试试！"},
             ]},
            {"by": "陈也", "text": "另外周一开放一周的需求量是最大的，建议错峰约周二周三。"},
        ],
        likers=["苏打", "陈也", "麦麦"],
    )

    # ---------- 校园生活 ----------
    seed_post(
        "阿酥",
        "北门夜宵摊安利：那家炒粉真的太香了",
        ("最近发现北门拐角新开了一家夜宵摊，老板娘做的干炒河粉一绝。\n"
         "每晚 21:00 后开业到 1:00，人均 15。\n\n"
         "推荐组合：干炒河粉 + 蒸蛋 + 紫菜汤，吃完晚自习刚刚好。"),
        "校园生活",
        comments=[
            {"by": "苏打", "text": "已经吃了三次了！配冰豆浆更绝。",
             "liked_by": ["阿酥", "麦麦"]},
            {"by": "桥本", "text": "老板娘东北的吧？说话有股大碴子味儿哈哈哈。"},
            {"by": "陈也", "text": "下周组个团一起去！",
             "replies": [
                 {"by": "阿酥", "text": "好啊，周三晚 21:30 北门集合？"},
                 {"by": "桥本", "text": "+1，叫上小七"},
             ]},
        ],
        likers=["苏打", "桥本", "陈也", "小七", "麦麦", "user1"],
    )

    seed_post(
        "小满",
        "雨季宿舍除湿小妙招收集",
        ("最近南方梅雨季快到了，去年我柜子里的衣服全发霉了😭\n"
         "求大家分享下用过有效的除湿方法，最好是预算 100 以内的。"),
        "校园生活",
        comments=[
            {"by": "卡卡西", "text": "炭包 + 抽湿盒组合，淘宝十几块一套，每周晒一次能用一学期。",
             "liked_by": ["小满"]},
            {"by": "小爱同学", "text": "我宿舍买了个小米的小型除湿机，299 但是真的很顶。"},
            {"by": "波波头", "text": "记得别把衣服塞太满，留出透气空间也很重要。"},
        ],
        likers=["卡卡西", "小爱同学", "波波头"],
    )

    # ---------- 课程学习 ----------
    seed_post(
        "波波头",
        "高数下期末复习：互换一下整理过的笔记？",
        ("现在重点章节：多元函数微分 / 重积分 / 曲线曲面积分 / 级数。\n"
         "我整理了多元微分这章，但后面几章还没动。有人交换吗？\n"
         "另：想问下今年是 A 卷 B 卷分开吗？"),
        "课程学习",
        comments=[
            {"by": "小爱同学", "text": "我有重积分的，我们可以建个共享文档一起补。",
             "liked_by": ["波波头", "卡卡西"],
             "replies": [
                 {"by": "波波头", "text": "好！我建一个石墨文档，把链接放评论区"},
                 {"by": "小爱同学", "text": "等你的链接"},
             ]},
            {"by": "麦麦", "text": "A B 卷分开应该是的，往年的安排都是这样。",
             "liked_by": ["波波头"]},
            {"by": "卡卡西", "text": "曲面积分我整理过，发个链接到群里？"},
        ],
        likers=["小爱同学", "麦麦", "卡卡西", "苏打", "user1"],
    )

    seed_post(
        "陈也",
        "离散数学第七章习题答案对一下，第 18 题感觉不对",
        ("第 18 题让证明 R 是等价关系，我做出来反对称性不成立但答案说成立，"
         "有同学也算过吗？纠结一晚上了。"),
        "课程学习",
        comments=[
            {"by": "林深", "text": "你看错了，答案让证的是**自反性 + 对称性 + 传递性**，没有反对称。等价关系不需要反对称。",
             "liked_by": ["陈也", "麦麦"],
             "replies": [
                 {"by": "陈也", "text": "啊啊啊我又把等价关系和偏序关系搞混了，谢谢救我一命！"},
             ]},
        ],
        likers=["林深", "麦麦"],
    )

    # ---------- 技术讨论 ----------
    seed_post(
        "桥本",
        "Python 装包推荐用哪个国内镜像源？",
        ("最近 pypi 直接装老超时。我之前一直用清华源，但有时候新包要等几天才同步。\n"
         "大家现在都用什么源？要不要切换 uv 或者 pdm 这种新工具？"),
        "技术讨论",
        comments=[
            {"by": "francis", "text": "清华 + 阿里双源，pip 配 `index-url` + `extra-index-url`，基本不会卡。",
             "liked_by": ["桥本", "苏打", "林深", "user1"]},
            {"by": "苏打", "text": "uv 真的香，安装速度肉眼可见快一个数量级，强推。",
             "replies": [
                 {"by": "桥本", "text": "今晚就试试，谢谢苏打！"},
             ],
             "liked_by": ["francis"]},
            {"by": "阿凯", "text": "顺便提醒：换源之后记得 `pip cache purge`，不然有时候会拿旧缓存。"},
        ],
        likers=["francis", "苏打", "阿凯", "林深", "user1"],
    )

    seed_post(
        "阿凯",
        "VSCode 写 C++ 最简配置（Windows）",
        ("看到不少同学被 VSCode 配置劝退，整理一份最简流程：\n\n"
         "1. 装 MSYS2，pacman 装 mingw-w64-ucrt-x86_64-gcc\n"
         "2. 把 ucrt64\\bin 加 PATH\n"
         "3. VSCode 装 C/C++ 扩展\n"
         "4. F5 第一次按下让它生成默认 launch.json / tasks.json，改两行路径就能跑\n\n"
         "比 Code::Blocks 香太多了。"),
        "技术讨论",
        comments=[
            {"by": "francis", "text": "建议把 `compile_commands.json` 也讲一下，clangd 体验完爆默认的 IntelliSense。",
             "liked_by": ["阿凯"]},
            {"by": "麦麦", "text": "马住，下周配一下"},
            {"by": "陈也", "text": "感谢！我之前用 Dev-C++ 写算法题，准备换了。"},
        ],
        likers=["francis", "麦麦", "陈也", "苏打"],
    )

    # ---------- 校园动态 ----------
    seed_post(
        "user1",
        "校运会 6/20 开幕，有人组班级方阵吗？",
        ("辅导员通知 6/20 开幕式班级方阵自愿参加，每班需要 30 人。\n"
         "我们班目前才报了 12 个，有没有同学愿意凑个数？走完一圈就行，每人发一件队服。"),
        "校园动态",
        comments=[
            {"by": "小满", "text": "我可以！顺便能拿队服，香",
             "liked_by": ["user1"]},
            {"by": "阿酥", "text": "+1",
             "liked_by": ["user1"]},
            {"by": "苏打", "text": "看下排练时间，如果不冲掉考试就报"},
        ],
        likers=["小满", "阿酥", "苏打", "桥本"],
    )

    seed_post(
        "麦麦",
        "图书馆暑假开放时间调整，转一下",
        ("看到官网通知：7/1 起图书馆改为 9:00–17:00，周日闭馆。\n"
         "考研同学注意，自习还是去 A 教 / B 教，那边 24h 开放。"),
        "校园动态",
        comments=[
            {"by": "陈也", "text": "周日闭馆是真的难受……"},
            {"by": "林深", "text": "感谢提醒！差点暑假白跑一趟。",
             "liked_by": ["麦麦"]},
        ],
        likers=["陈也", "林深", "user1"],
    )

    # ---------- 二手交易 ----------
    seed_post(
        "老李",
        "出闲置自行车 200 块，捷安特通勤车",
        ("毕业要走了，车留着也没用。\n\n"
         "捷安特通勤款，骑了一年多，车况良好，刚换过刹车线。\n"
         "原价 800+，现 200 出，自取地点：南区宿舍门口。\n"
         "有意向私聊我或评论区扣 1。"),
        "二手交易",
        comments=[
            {"by": "阿凯", "text": "1，有照片吗？",
             "liked_by": ["老李"],
             "replies": [
                 {"by": "老李", "text": "晚点拍给你！"},
                 {"by": "桥本", "text": "如果阿凯不要我接力 + 1"},
             ]},
        ],
        likers=["阿凯", "桥本", "小满"],
    )

    seed_post(
        "苏打",
        "考研一整套二手资料，便宜出",
        ("数学 / 英语 / 政治 全套书 + 部分手写笔记，原价 500+，现 120 打包。\n"
         "适合 26 届想考研的学弟学妹。书都没乱画，干净。"),
        "二手交易",
        comments=[
            {"by": "林深", "text": "保留一份给我看看？我学弟可能要，明天联系你",
             "liked_by": ["苏打"]},
            {"by": "陈也", "text": "祝苏打学姐offer多多🥰"},
        ],
        likers=["林深", "陈也"],
    )

    # ---------- 体育专区 ----------
    seed_post(
        "阿凯",
        "周三晚 7 点篮球场约赛 5v5",
        ("周三晚 19:00 体育馆 3 号场，差 2 个人，水平不限，主要图开心。\n"
         "有意向评论区报名，先到先得。"),
        "体育专区",
        comments=[
            {"by": "桥本", "text": "+1，控卫位置可以吗？",
             "liked_by": ["阿凯"]},
            {"by": "小七", "text": "+1，能打全场🏀",
             "replies": [
                 {"by": "阿凯", "text": "够人了，桥本 + 小七加微信群，备注「篮球」"},
             ]},
        ],
        likers=["桥本", "小七", "苏打", "麦麦"],
    )

    seed_post(
        "小七",
        "夜跑搭子招募！每周二四晚 8 点操场",
        ("一个人跑太枯燥，想招 1-2 个稳定搭子。\n"
         "配速 6'00-6'30，每次 5 公里，全程聊天不耽误。\n"
         "**女生优先**，男生也可以但希望文明礼貌哈哈。"),
        "体育专区",
        comments=[
            {"by": "喵酱", "text": "我我我！我女生，配速差不多，下周二开始？",
             "liked_by": ["小七", "麦麦"],
             "replies": [
                 {"by": "小七", "text": "成交！加个微信吧"},
             ]},
        ],
        likers=["喵酱", "麦麦", "阿酥"],
    )

    # ---------- 失物招领 ----------
    seed_post(
        "小爱同学",
        "拾到一卡通：王*希，已交学生事务中心",
        ("今天中午在二食堂二楼洗手台旁边捡到一张一卡通，名字「王*希」。\n"
         "我已经交到学生事务中心了，麻烦同学转告本人去领。"),
        "失物招领",
        comments=[
            {"by": "桥本", "text": "好人一生平安！",
             "liked_by": ["小爱同学"]},
            {"by": "user1", "text": "我帮转到我们班群试试"},
        ],
        likers=["桥本", "user1", "麦麦"],
    )

    seed_post(
        "小满",
        "丢了一个蓝色保温杯，A302 教室",
        ("下午 3 点左右离开 A302 时忘在窗台了，深蓝色膳魔师，杯身有一个小猫贴纸。\n"
         "比较有纪念意义，捡到的同学求联系，必有酬谢🙏"),
        "失物招领",
        comments=[
            {"by": "陈也", "text": "我下午 5 点路过 A302 还看到一个蓝色的杯子，可能被收到失物处了？",
             "liked_by": ["小满"],
             "replies": [
                 {"by": "小满", "text": "谢谢！明天一早去问问！"},
             ]},
        ],
        likers=["陈也", "卡卡西"],
    )

    # ---------- 游戏开黑 ----------
    seed_post(
        "桥本",
        "原神世界等级 8 求带深渊 12 层下半",
        ("自己卡 36 星已经很久了，差最后 9 星。\n"
         "我主 C 是雷神配万叶班尼特钟离，缺一个稳定输出位。\n"
         "求大佬带带，可以晚上空闲时间一起冲冲。"),
        "游戏开黑",
        comments=[
            {"by": "阿凯", "text": "我胡桃满命可以带，UID 私聊。",
             "liked_by": ["桥本"]},
            {"by": "苏打", "text": "求顺路带我一个😭世界等级 7 太脆了"},
        ],
        likers=["阿凯", "苏打"],
    )

    seed_post(
        "陈也",
        "瓦罗兰特周末上分，缺一个 4 排",
        ("当前段位黄金 2，目标本赛季冲铂金。\n"
         "现在 3 人车，缺一个稳定的辅助/守卫位。\n"
         "时间：每周六日 20:00-23:00。"),
        "游戏开黑",
        comments=[
            {"by": "林深", "text": "我可以！我是赛智主玩，黄金 1。",
             "liked_by": ["陈也"],
             "replies": [
                 {"by": "陈也", "text": "完美 加我微信"},
             ]},
        ],
        likers=["林深", "苏打", "阿凯"],
    )

    # ---------- 文化娱乐 ----------
    seed_post(
        "麦麦",
        "周末校园观影：《流浪地球 3》报名",
        ("校园文化节本周六晚 19:30 大礼堂放《流浪地球 3》，免费。\n"
         "需要在公众号上提前预约，每场限 200 人。\n"
         "我已经约好了，有同学一起去吗？"),
        "文化娱乐",
        comments=[
            {"by": "阿酥", "text": "约约约，今晚就预约。",
             "liked_by": ["麦麦"]},
            {"by": "桥本", "text": "+1 看完一起去吃北门那家炒粉🍜",
             "replies": [
                 {"by": "麦麦", "text": "无缝衔接哈哈"},
             ]},
        ],
        likers=["阿酥", "桥本", "苏打", "小七"],
    )

    seed_post(
        "小七",
        "同好群：想拉一个动漫剪辑/AMV 制作群",
        ("最近在学剪辑，想找一些同样对 AMV 感兴趣的同学一起切磋。\n"
         "群里只聊技术 + 资源分享，不水。有兴趣的扣 1 我发群二维码。"),
        "文化娱乐",
        comments=[
            {"by": "喵酱", "text": "1，我自学剪映半年了。",
             "liked_by": ["小七"]},
            {"by": "陈也", "text": "1，纯小白可以加吗？",
             "replies": [
                 {"by": "小七", "text": "都可以！明天晚上拉群。"},
             ]},
        ],
        likers=["喵酱", "陈也"],
    )

    # ---------- 文件分享 ----------
    seed_post(
        "francis",
        "大一计算机导论复习资料合集（含历年卷）",
        ("整理了我们这届用过的计算机导论资料，包括：\n\n"
         "- 课程 PPT 全集\n"
         "- 实验报告模板\n"
         "- 2022/2023 期末卷 + 参考答案\n"
         "- 我自己的复习笔记 PDF\n\n"
         "压缩包传不上来评论区，附件已附在帖子里，自取。\n"
         "（学弟学妹拿了之后能给个赞嘛🙏）"),
        "文件分享",
        comments=[
            {"by": "小满", "text": "感谢学长！收藏了！",
             "liked_by": ["francis"]},
            {"by": "陈也", "text": "这种分享真的功德无量啊。"},
            {"by": "林深", "text": "建议置顶。"},
        ],
        likers=["小满", "陈也", "林深", "麦麦", "小七", "桥本", "user1"],
    )

    seed_post(
        "卡卡西",
        "线性代数往年卷 + 答案打包（2018-2024）",
        ("从学长那里继承下来的线代真题，整理成了一个 PDF。\n"
         "包含 2018-2024 全部 A 卷 + 部分 B 卷 + 详细答案。\n"
         "复习冲刺很有用！"),
        "文件分享",
        comments=[
            {"by": "波波头", "text": "刚需！收下了！",
             "liked_by": ["卡卡西"]},
            {"by": "小爱同学", "text": "B 卷答案有 2023 的吗？",
             "replies": [
                 {"by": "卡卡西", "text": "B 卷答案只到 2022，今年 B 卷还没找到。"},
             ]},
        ],
        likers=["波波头", "小爱同学", "user1", "麦麦"],
    )

    # ---------- 反馈 ----------
    seed_post(
        "苏打",
        "网站建议：暗色模式下评论区的引用块对比度有点低",
        ("先夸一下 —— 整体暗色模式做得很舒服！\n\n"
         "唯一一个小问题：评论里如果引用别人的话用 `>` 包起来，"
         "在暗色下背景色和正常评论几乎一样，要瞪着眼睛找。\n"
         "建议引用块背景再深一点或者左边竖条颜色更亮一些。"),
        "反馈",
        comments=[
            {"by": "francis", "text": "感谢反馈！周末我看下能不能改。",
             "liked_by": ["苏打", "麦麦", "陈也"]},
            {"by": "陈也", "text": "+1 我也觉得，特别是用学校电脑那种偏色屏幕，差点看不见。"},
            {"by": "林深", "text": "顺便提一句：暗色下「🌳 树洞君」头像背景有点突兀。"},
        ],
        likers=["francis", "麦麦", "陈也", "林深"],
    )

    # ---------- 二次扩充：精品贴 + 跨专题热帖 ----------
    seed_post(
        "小爱同学",
        "调研：大家最希望本网站再加哪个功能？",
        ("我看大家这两天对网站的反馈挺多的，整理了几个高频建议大家投个票，"
         "@francis 学长说会按票数高的优先做。\n\n"
         "**候选功能：**\n"
         "1. 站内私信（一对一聊天）\n"
         "2. 帖子草稿箱\n"
         "3. 关注的人发新帖时推送通知\n"
         "4. 移动端 H5 适配\n"
         "5. 帖子收藏 / 稍后阅读\n\n"
         "在评论里投票，写「我投 X」即可（可多选 1-2 个）。"),
        "反馈",
        comments=[
            {"by": "桥本", "text": "我投 1、3。私信真的太需要了，目前 @ 完只能等对方主动看通知。",
             "liked_by": ["小爱同学", "麦麦", "苏打", "陈也"]},
            {"by": "麦麦", "text": "我投 3、5。关注推送 + 收藏，刚需。",
             "liked_by": ["小爱同学"]},
            {"by": "苏打", "text": "我投 5。每次想存个干货贴只能截图，太原始了。"},
            {"by": "林深", "text": "我投 4。在地铁上想刷一下，但页面在手机上字太小了。"},
            {"by": "francis", "text": "感谢调研！下周排期就照票数走。",
             "liked_by": ["小爱同学", "桥本", "麦麦", "苏打", "林深", "user1", "陈也"]},
        ],
        likers=["桥本", "麦麦", "苏打", "林深", "francis", "user1", "陈也", "阿酥", "卡卡西"],
    )

    seed_post(
        "卡卡西",
        "【经验贴】大一一年踩过的坑（避雷向）",
        ("写给即将入学的学弟学妹，今年才发现的「早知道就好了」清单：\n\n"
         "1. **校园卡千万分开放**：饭卡和门禁卡分开。我丢饭卡那天还困在宿舍楼下半小时\n"
         "2. **选课别只看 GPA**：水课刷分不可持续，大二专业课老师会问的\n"
         "3. **早睡早起真的重要**：第二学期我熬到凌晨 2 点，结果免疫力下降一个月感冒两次\n"
         "4. **食堂二楼比一楼好吃多了**：一楼是给家长来参观看的\n"
         "5. **加入一个社团就够了**：贪多嚼不烂，最后哪个都没办法深入\n\n"
         "欢迎大家补充。"),
        "校园生活",
        comments=[
            {"by": "小爱同学", "text": "第 4 条暴击！我大一一直在一楼吃……",
             "liked_by": ["卡卡西", "波波头"]},
            {"by": "波波头", "text": "补一条：**洗澡卡余额低于 10 块就充值**，否则关键时刻断水真的崩溃。",
             "liked_by": ["卡卡西", "陈也", "小满"]},
            {"by": "苏打", "text": "再补一条：**期末周打印店要排长队**，提前一周打好讲义。"},
            {"by": "麦麦", "text": "马住！准备转发给学弟。",
             "liked_by": ["卡卡西"]},
            {"by": "陈也", "text": "建议加精！",
             "liked_by": ["卡卡西"]},
        ],
        likers=["小爱同学", "波波头", "苏打", "麦麦", "陈也", "小满", "user1", "林深", "桥本", "阿酥", "francis"],
    )

    seed_post(
        "苏打",
        "求推荐：暑假留校学习的话，哪栋楼空调最稳？",
        ("打算暑假留校自习准备秋招，听说有几栋楼空调会限时关。\n"
         "求过来人说说哪里能踏实坐一天不被赶 + 空调够给力？预算的话愿意打车换。"),
        "求助&答疑",
        comments=[
            {"by": "林深", "text": "B 教 5 楼，空调暑假全天开，去年我考研就在那里。缺点是有点偏。",
             "liked_by": ["苏打"]},
            {"by": "陈也", "text": "图书馆三楼自习区也行，但 17 点闭馆。",
             "liked_by": ["苏打"]},
            {"by": "francis", "text": "如果有研讨间预约权限，研讨间空调最猛。但要拼手速。"},
        ],
        likers=["林深", "陈也", "francis", "麦麦"],
    )


    seed_post(
        "陈也",
        "建议首页「本周最赞」加上时间范围说明",
        ("现在首页有「🔥 今日热议 / 👍 本周最赞 / 🌱 新人发帖」三栏，\n"
         "但「本周」是自然周还是滚动 7 天没看出来，每次刷新栏目里的帖子顺序差别也挺大。\n"
         "建议在栏目标题下加一行小字说明算法范围。"),
        "反馈",
        comments=[
            {"by": "francis", "text": "好建议，确实第一次看到的人会摸不着头脑。我加个 tooltip。",
             "liked_by": ["陈也"]},
            {"by": "麦麦", "text": "+1 鼠标 hover 上去显示一下算法说明就够了。"},
        ],
        likers=["francis", "麦麦", "苏打"],
    )


# =====================================================
# 5. 额外丰富：公告 / 关注 / 浏览量
# =====================================================

def seed_announcements():
    """admin 发 2 条公告，其中 1 条置顶。"""
    from contextlib import closing as _closing
    admin_id = uid("francis")

    # 公告也按标题幂等
    with _closing(db.get_db_connection()) as conn:
        existing_titles = {
            r["title"]
            for r in conn.execute("SELECT title FROM announcements").fetchall()
        }

    PINNED = "【演示日 / 6.17】CampusShare 功能速览"
    NORMAL = "暑期社区行为规范小提醒"

    if PINNED not in existing_titles:
        ann_id = db.create_announcement(
            admin_id,
            PINNED,
            ("亲爱的同学们：\n\n"
             "明天我们将在课程汇报上演示 CampusShare 校园分享平台，本帖列出主要可看点：\n\n"
             "**🔥 内容流**：13 个专题分类、最新/最热排序、高级搜索（支持分词）、专题置顶\n"
             "**💬 评论体系**：多级评论、评论点赞、@ 候选下拉、私聊评论（仅 @ 的人可见）\n"
             "**🌳 匿名树洞**：投稿 → 树洞管理员审核 → 「🌳 树洞君」代发，作者身份对所有人匿名\n"
             "**🏠 个人主页**：头像/背景裁剪上传、签名、关注/粉丝、内容画像\n"
             "**🤖 AI 助手**：右下角浮窗，可总结本帖 / 自由提问，只读公开数据\n"
             "**🛠 管理后台**：举报处理、邀请码生成、并发处理防冲突\n"
             "**🎨 视觉**：暗色模式跟随系统 + 手动、自动头像、双轨返回按钮\n\n"
             "演示账号在 README 里都有列出，密码统一 `demo123`。\n"
             "欢迎大家在评论区提问～"),
        )
        db.set_announcement_pinned(ann_id, admin_id, pinned=True)
        print(f"  ✓ 已创建并置顶公告：{PINNED}")
    else:
        print(f"  - 跳过（已存在）：{PINNED}")

    if NORMAL not in existing_titles:
        db.create_announcement(
            admin_id,
            NORMAL,
            ("暑假即将到来，自习贴和约伴贴会变多，提醒大家：\n\n"
             "1. **二手交易**不要直接公开手机号，建议私聊或微信，注意财产安全\n"
             "2. **失物招领**捡到一卡通建议直接交学生事务中心，比放评论里安全\n"
             "3. **匿名树洞**只接受表达自己情绪，**不接受指名道姓地议论他人**\n"
             "4. 看到不合适的内容，右上角「举报」一键反馈，管理员会处理\n\n"
             "祝大家暑假愉快。"),
        )
        print(f"  ✓ 已创建公告：{NORMAL}")
    else:
        print(f"  - 跳过（已存在）：{NORMAL}")


# 关注网络：让「关注/粉丝」页有内容；admin 也被几个人关注、admin 也关注几个活跃用户。
# 不构造大 V 一边倒，而是模拟「同学之间互关 + 几个意见领袖」的真实图谱。
FOLLOW_EDGES = [
    # 跟着 francis（admin）的几个粉丝
    ("阿酥", "francis"), ("麦麦", "francis"), ("陈也", "francis"),
    ("林深", "francis"), ("小满", "francis"), ("user1", "francis"),
    # admin 反向关注几个发干货的
    ("francis", "卡卡西"), ("francis", "苏打"), ("francis", "小爱同学"),
    # 同学之间互关（同好群感）
    ("桥本", "小七"), ("小七", "桥本"),
    ("阿酥", "苏打"), ("苏打", "阿酥"),
    ("麦麦", "林深"), ("林深", "麦麦"),
    # 单向关注（fan 关注内容产出者）
    ("陈也", "卡卡西"), ("小满", "卡卡西"), ("user1", "卡卡西"),
    ("陈也", "苏打"), ("小满", "苏打"),
    ("阿酥", "小爱同学"), ("波波头", "小爱同学"),
    ("阿凯", "桥本"), ("喵酱", "小七"),
    ("林深", "老李"),
]


def seed_follows():
    new_count = 0
    for fan, idol in FOLLOW_EDGES:
        if db.follow_user(uid(fan), uid(idol)):
            new_count += 1
    print(f"  新增关注关系：{new_count} / 总剧本 {len(FOLLOW_EDGES)}（已存在的自动跳过）")


# 给热门帖人为加浏览量，让首页「🔥 今日热议」「👍 本周最赞」差异化
# 按"标题前缀"匹配，避免硬编码 post_id
# 数字范围 30-180，分布得有点起伏，看起来才像真实流量
VIEW_BOOST = {
    "大二选方向：保研": 156,
    "Python 装包推荐": 142,
    "VSCode 写 C++ 最简配置": 118,
    "大一计算机导论复习资料合集": 187,
    "线性代数往年卷": 134,
    "高数下期末复习": 121,
    "调研：大家最希望本网站再加哪个功能": 98,
    "【经验贴】大一一年踩过的坑": 174,
    "北门夜宵摊安利": 89,
    "学校 VPN 一直掉线": 76,
    "校运会 6/20 开幕": 64,
    "周末校园观影": 53,
    "出闲置自行车": 41,
    "周三晚 7 点篮球场约赛": 47,
    "求助：暑假留校学习": 38,
    "图书馆研讨间预约规则": 71,
    "原神世界等级 8 求带": 35,
    "瓦罗兰特周末上分": 32,
    "雨季宿舍除湿": 28,
    "夜跑搭子招募": 22,
}


def seed_views():
    from contextlib import closing as _closing
    updated = 0
    with _closing(db.get_db_connection()) as conn:
        for prefix, views in VIEW_BOOST.items():
            cur = conn.execute(
                "UPDATE posts SET view_count = ? WHERE title LIKE ? || '%'",
                (views, prefix),
            )
            if cur.rowcount:
                updated += cur.rowcount
        conn.commit()
    print(f"  已写入浏览量到 {updated} 条帖子")


# =====================================================
# 5.5. 已通过的树洞贴 + 互动（额外几篇，让「匿名树洞」栏目有内容）
# =====================================================
#
# 走完整的"投稿 → 审批 → 树洞君代发"流程：
#   - 用 25100086 树洞君小桃 作为审批人
#   - 每条投稿都直接置为 approved 并由树洞君代发为帖
#   - 评论：其他人实名出现；**楼主（投稿人）回复时用 posted_as_submitter=True**，
#     渲染层会把作者位显示为「🌟 投稿人」，这是楼主唯一不暴露身份的回复方式
#   - 树洞贴禁用 @ 与私聊评论（DB 层强约束），评论统统走普通公开评论
#
# 幂等：每条投稿用 (submitter, 内容前 20 字) 去重

TREE_HOLE_SCRIPTS = [
    {
        "by": "user1",
        "content": (
            "去年期末复习我抑郁了一个月，整天躲在宿舍不出门。\n"
            "是隔壁宿舍的男生察觉到不对，每天敲门叫我下楼吃饭，"
            "从来不问发生了什么，只是说「走，吃饭去」。\n"
            "后来我才慢慢好起来。今天看到他在食堂，我没敢上前道谢。\n"
            "如果他能看到这条树洞——谢谢你，那段时间真的是你救了我。"
        ),
        "anonymous": True,
        "comments": [
            {"by": "麦麦", "text": "看哭了……希望这位男生能看到。",
             "liked_by": ["陈也", "小满", "苏打", "林深"]},
            {"by": "陈也", "text": "好人。这种朋友一辈子都难得遇到。"},
            {"by": "卡卡西", "text": "我前段时间状态也不太好，看到这个，明天也去敲一下我朋友的门。",
             "liked_by": ["麦麦", "小满"]},
            {"by": "submitter", "text": "谢谢大家，看到这么多回应我又哭了一次。其实想说但又怕太煽情，所以匿名了。"},
        ],
        "likers": ["麦麦", "陈也", "卡卡西", "小满", "苏打", "林深", "小七", "user1", "阿酥", "波波头"],
    },
    {
        "by": "麦麦",
        "content": (
            "想和喜欢三年的人表白，但又怕连朋友都做不成。\n"
            "我们高中同班，大学居然又分到同一个学校。\n"
            "她已经知道我对她有意思，但什么都没说，关系一直停留在「最好的朋友」。\n"
            "下个学期她要去交换一年，我是不是应该在她走之前说清楚？"
        ),
        "anonymous": True,
        "comments": [
            {"by": "苏打", "text": "说吧。不说会后悔一辈子，说了顶多难过一阵子。",
             "liked_by": ["麦麦", "林深", "卡卡西", "陈也"]},
            {"by": "林深", "text": "支持说。但也要做好任何结果的准备。"},
            {"by": "小满", "text": "她什么都没说也可能是怕你尴尬。给她一个回应的机会。"},
            {"by": "波波头", "text": "我之前类似情况，没说，现在我们连普通朋友都做不成了。"},
            {"by": "submitter", "text": "谢谢大家的话，我决定下周约她吃饭说。不管结果如何，至少不留遗憾。",
             "liked_by": ["苏打", "林深", "小满"]},
        ],
        "likers": ["苏打", "林深", "小满", "波波头", "陈也", "卡卡西", "阿酥", "user1"],
    },
    {
        "by": "陈也",
        "content": (
            "今天突然意识到自己已经大三了。\n"
            "大一刚来的时候觉得四年好长好长，结果一眨眼只剩一年。\n"
            "什么都没做出来：没拿奖学金、没谈过恋爱、没去过想去的城市、\n"
            "甚至连一直想学的吉他都还在角落里吃灰。\n"
            "好像一直在等一个「合适的时机」，但合适的时机一直没出现。"
        ),
        "anonymous": True,
        "comments": [
            {"by": "卡卡西", "text": "我有句话：种一棵树最好的时间是十年前，其次是现在。",
             "liked_by": ["陈也", "麦麦", "苏打", "小满", "林深"]},
            {"by": "小七", "text": "感同身受……我大二开始学画画，现在也没成什么大师，但每次画完心情都很好。先做就是了。"},
            {"by": "阿酥", "text": "「等合适的时机」是最大的陷阱，因为它会永远等下去。"},
            {"by": "submitter", "text": "看完评论我去把吉他从床下拖出来了。先弹一首烂的总比一首都不弹强。",
             "liked_by": ["卡卡西", "小七", "阿酥", "麦麦", "苏打"]},
        ],
        "likers": ["卡卡西", "小七", "阿酥", "麦麦", "苏打", "林深", "波波头", "小满", "user1"],
    },
    {
        "by": "苏打",
        "content": (
            "周末和家人视频，妈妈说外婆又住院了。\n"
            "我没敢说我考研排名其实不太理想。在电话里只说一切都好，让她别担心。\n"
            "挂掉视频后哭了很久。\n"
            "突然很想回家，但又怕回去就走不掉了。"
        ),
        "anonymous": True,
        "comments": [
            {"by": "林深", "text": "如果可以的话就回去看看吧，考研可以补，外婆等不了。",
             "liked_by": ["苏打", "陈也", "麦麦", "小满"]},
            {"by": "麦麦", "text": "抱抱。家人在的时候多陪陪。"},
            {"by": "波波头", "text": "我去年也是这样，最后请了三天假回去陪外婆，回来反而效率更高了。"},
            {"by": "submitter", "text": "看了大家的话决定下周末回去一趟。谢谢。",
             "liked_by": ["林深", "麦麦", "波波头", "陈也"]},
        ],
        "likers": ["林深", "麦麦", "波波头", "陈也", "小满", "卡卡西", "苏打", "user1"],
    },
    {
        "by": "桥本",
        "content": (
            "宿舍有个室友总是凌晨三四点才回来，开灯、刷牙、外放视频，一套流程把全宿舍都吵醒。\n"
            "委婉提醒过几次，他都说「好好好下次注意」，然后第二天照旧。\n"
            "我已经一周没睡好觉了。要不要直接和他撕破脸？室友群里那种「请大家相互体谅」的官话也说过了，没用。"
        ),
        "anonymous": True,
        "comments": [
            {"by": "阿凯", "text": "直接说。委婉只会让对方觉得「问题不严重」。",
             "liked_by": ["桥本", "苏打", "林深"]},
            {"by": "user1", "text": "也可以请宿管出面，他们处理这种问题很有经验。"},
            {"by": "小满", "text": "我之前类似情况，找辅导员协调过一次，立马收敛了。"},
            {"by": "submitter", "text": "今晚就和他正面聊一次。如果没用就请辅导员。",
             "liked_by": ["阿凯", "user1", "小满"]},
        ],
        "likers": ["阿凯", "user1", "小满", "苏打", "林深", "陈也"],
    },
]


def _approve_existing_pending_seed():
    """前几轮 seed 里给 25100086 留了一条 user1 的 pending 投稿；
    演示给"申请审批 → 通过"链路用的，这里不动它，保留作为「待审」入口。"""
    pass


def seed_tree_holes():
    """用「树洞君」代发若干条树洞贴 + 实名/投稿人混搭评论。"""
    from contextlib import closing as _closing

    reviewer_id = uid("树洞君小桃")
    sys_uid = db.get_or_create_tree_hole_system_user()

    for script in TREE_HOLE_SCRIPTS:
        submitter_id = uid(script["by"])
        content = script["content"]
        prefix = content[:20]

        # 幂等：(submitter, 内容前缀) 已存在则跳过整条剧本
        with _closing(db.get_db_connection()) as conn:
            existing = conn.execute(
                """SELECT id, post_id, status FROM tree_hole_submissions
                   WHERE submitter_id = ? AND content LIKE ? || '%'""",
                (submitter_id, prefix),
            ).fetchone()
        if existing:
            print(f"  - 跳过（已存在）：{prefix[:18]}…")
            continue

        # 1. 创建投稿
        sub_id = db.create_tree_hole_submission(
            submitter_id, content, is_anonymous=script["anonymous"]
        )

        # 2. 模拟「树洞君」代发：标题取前 30 字 + 「…」，正文原样
        raw = content.strip()
        title = raw.replace("\n", " ").strip()[:30] or "（无标题）"
        if len(raw) > 30:
            title = title + "…"
        post_id = db.create_post(
            user_id=sys_uid,
            title=title,
            content=raw,
            tags=["匿名树洞"],
        )

        # 3. 审批通过、回填 post_id
        db.begin_tree_hole_review(sub_id, reviewer_id)
        db.approve_tree_hole_submission(sub_id, reviewer_id, post_id)

        # 4. 通知投稿人（复刻 blueprint 行为）
        db.create_notification(
            recipient_id=submitter_id,
            actor_id=reviewer_id,
            notification_type="tree_hole_approved",
            message=f"你的树洞投稿已通过审核并发布：{title}",
            post_id=post_id,
        )

        # 5. 评论：其他人实名，"submitter" 这个特殊昵称代表楼主自己
        #    （此时调用 create_comment 时要传 posted_as_submitter=True 让作者位显示为「投稿人」）
        for c in script.get("comments", []):
            if c["by"] == "submitter":
                cid = db.create_comment(
                    post_id, submitter_id, content=c["text"],
                    posted_as_submitter=True,
                )
            else:
                cid = db.create_comment(post_id, uid(c["by"]), content=c["text"])
            for liker in c.get("liked_by", []):
                db.toggle_like(uid(liker), "comment", cid)

        # 6. 主帖点赞
        for liker in script.get("likers", []):
            db.toggle_like(uid(liker), "post", post_id)

        print(f"  ✓ 已代发：[匿名树洞] {title[:24]}…  (sub={sub_id}, post={post_id})")


# =====================================================
# 6. 投票 / 举报 / 树洞投稿（演示流程用）
# =====================================================

POLL_POST_TITLE = "调研：大家最希望本网站再加哪个功能？"
POLL_QUESTION = "如果只能再加一个功能，你最希望是？"
POLL_OPTIONS = [
    "站内私信（一对一聊天）",
    "帖子草稿箱",
    "关注的人发新帖时推送通知",
    "移动端 H5 适配",
    "帖子收藏 / 稍后阅读",
]
# 谁投了哪个选项（按选项的列表索引，0 起步）
POLL_VOTES = [
    ("桥本", 0),
    ("林深", 0),
    ("麦麦", 2),
    ("陈也", 2),
    ("阿酥", 2),
    ("小满", 4),
    ("苏打", 4),
    ("user1", 4),
    ("卡卡西", 4),
    ("小爱同学", 1),
    ("阿凯", 3),
    ("喵酱", 3),
    ("波波头", 2),
]


def seed_poll():
    """给「调研」帖挂一个 polls 投票 + 多人投票（演示投票组件）。"""
    from contextlib import closing as _closing

    post_id = title_exists(POLL_POST_TITLE)
    if not post_id:
        print(f"  ! 找不到目标帖：{POLL_POST_TITLE}（跳过投票）")
        return

    # 幂等：如果已经挂过投票，跳过
    with _closing(db.get_db_connection()) as conn:
        existing = conn.execute(
            "SELECT id FROM polls WHERE post_id = ?", (post_id,),
        ).fetchone()
        if existing:
            print(f"  - 跳过（该帖已有投票，id={existing['id']}）")
            return

    poll_id = db.create_poll(post_id, POLL_QUESTION, POLL_OPTIONS)

    # 把 option_id 顺序映射出来
    with _closing(db.get_db_connection()) as conn:
        option_rows = conn.execute(
            "SELECT id FROM poll_options WHERE poll_id = ? ORDER BY sort_order, id",
            (poll_id,),
        ).fetchall()
    option_ids = [r["id"] for r in option_rows]

    cast = 0
    for voter, idx in POLL_VOTES:
        try:
            db.vote_poll(poll_id, option_ids[idx], uid(voter))
            cast += 1
        except ValueError as exc:
            print(f"  ! {voter} 投票失败：{exc}")
    print(f"  ✓ 投票已创建（poll_id={poll_id}），{cast}/{len(POLL_VOTES)} 票已投")


REPORT_REASON = "评论里好像有点广告倾向，麻烦管理员看一眼？"


def seed_pending_report():
    """user1 举报「考研一整套二手资料」帖的最早一条评论，留给 admin 处理。

    选这条相对中性，演示时 admin 看到原文可以直接「驳回」演示「驳回 → 通知举报人」链路。
    """
    from contextlib import closing as _closing

    with _closing(db.get_db_connection()) as conn:
        post_row = conn.execute(
            "SELECT id FROM posts WHERE title = '考研一整套二手资料，便宜出'",
        ).fetchone()
        if not post_row:
            print("  ! 找不到目标帖（跳过举报）")
            return

        comment_row = conn.execute(
            """
            SELECT id FROM comments
            WHERE post_id = ? AND user_id = ?
            ORDER BY id ASC LIMIT 1
            """,
            (post_row["id"], uid("林深")),
        ).fetchone()
        if not comment_row:
            print("  ! 找不到目标评论（跳过举报）")
            return

        # 幂等：已经被同一个人举报过则跳过
        already = conn.execute(
            """
            SELECT id FROM reports
            WHERE target_type='comment' AND target_id=? AND reporter_id=?
            """,
            (comment_row["id"], uid("user1")),
        ).fetchone()
        if already:
            print(f"  - 跳过（已有举报，report_id={already['id']}）")
            return

    rep_id = db.create_report("comment", comment_row["id"], uid("user1"), REPORT_REASON)
    print(f"  ✓ 已生成 pending 举报（report_id={rep_id}），可登 25100081 → /admin 处理")


TREE_HOLE_SUBMISSION = (
    "今天在图书馆门口和喜欢两年的人擦肩而过，对方应该没注意到我。\n"
    "其实早就想说点什么了，但每次都开不了口。\n"
    "希望毕业前能鼓起勇气说一句「我喜欢你」，哪怕被拒绝也好。\n\n"
    "—— 一个匿名的大三学生"
)


# =====================================================
# 7. 「小浪」AI 机器人预演（COLLAB_NOTES §18）
# =====================================================

# 选 2 帖各演示一次：
#   - #19 VSCode 配 C++（技术讨论）：user1 @小浪 求最简流程
#   - #14 北门夜宵摊（校园生活）：user1 @小浪 求评价
# 每帖各塞 1 条触发评论 + 1 条 bot 回复；幂等：检测 bot 是否已在该帖发过言。

BOT_DEMO_TRIGGERS = [
    {
        "post_title": "VSCode 写 C++ 最简配置（Windows）",
        "by": "user1",
        "text": "@小浪 我是纯小白，能不能用一段话告诉我这个流程的关键是啥？",
        "fallback_reply": (
            "三个关键点：装 MSYS2 拿到 GCC，把 ucrt64\\bin 加进 PATH，"
            "然后 VSCode 装 C/C++ 扩展按 F5 让它自动生成 launch.json。"
            "踩坑最多的是 PATH 没生效——重启一下终端就行。"
        ),
    },
    {
        "post_title": "北门夜宵摊安利：那家炒粉真的太香了",
        "by": "麦麦",
        "text": "@小浪 干炒河粉 + 蒸蛋 + 紫菜汤这套配置评价一下？",
        "fallback_reply": (
            "经典三件套，碳水管够 + 蛋白质 + 解腻汤，凌晨吃刚好不烧心。"
            "唯一槽点是紫菜汤升钠太猛，第二天容易脸肿。"
        ),
    },
]


def seed_bot_demo():
    """让 user1 / 麦麦 在 2 帖里 @小浪，bot 各回一条。"""
    from contextlib import closing as _closing

    bot_uid = db.get_or_create_bot_user()

    for trig in BOT_DEMO_TRIGGERS:
        post_id = title_exists(trig["post_title"])
        if not post_id:
            print(f"  ! 找不到目标帖：{trig['post_title']}")
            continue

        # 幂等：bot 已经在这帖说过话就跳过整条剧本
        with _closing(db.get_db_connection()) as conn:
            already = conn.execute(
                "SELECT id FROM comments WHERE post_id = ? AND user_id = ? LIMIT 1",
                (post_id, bot_uid),
            ).fetchone()
        if already:
            print(f"  - 跳过（bot 已回复过该帖）：{trig['post_title'][:24]}")
            continue

        # 1. 写触发评论 + 写 mention 索引（仿 posts.py 路由的写入）
        trigger_cid = db.create_comment(
            post_id=post_id,
            user_id=uid(trig["by"]),
            content=trig["text"],
            mention_user_ids=[bot_uid],
        )

        # 2. 调真 AI / 走降级；都用 bot 模块自己的兜底
        from app_utils.bot import generate_reply_text
        try:
            reply_text = generate_reply_text(
                post_id=post_id,
                trigger_comment_text=trig["text"],
                trigger_author_name=trig["by"],
            )
            # 真 AI 失败 / 未启用时 generate_reply_text 会落降级文案；
            # 演示场景里降级文案太冷淡，换成手写的 fallback_reply 更好看
            if any(marker in reply_text for marker in (
                "没接 DeepSeek", "没接通 AI", "AI 服务", "上限到了", "返回了空",
            )):
                reply_text = trig["fallback_reply"]
                source = "fallback"
            else:
                source = "DeepSeek"
        except Exception:
            reply_text = trig["fallback_reply"]
            source = "fallback (exception)"

        db.create_comment(
            post_id=post_id,
            user_id=bot_uid,
            content=reply_text,
            parent_id=trigger_cid,
        )
        print(f"  ✓ [{trig['post_title'][:22]}…] {trig['by']} @小浪 → bot 回复（{source}）")


def seed_pending_tree_hole():
    """user1 投一条树洞，pending 状态，留给 25100086 树洞 admin 审。"""
    from contextlib import closing as _closing

    with _closing(db.get_db_connection()) as conn:
        # 幂等：相同投稿人 + 内容前缀已存在则跳过
        prefix = TREE_HOLE_SUBMISSION[:20]
        already = conn.execute(
            """
            SELECT id, status FROM tree_hole_submissions
            WHERE submitter_id = ? AND content LIKE ? || '%'
            """,
            (uid("user1"), prefix),
        ).fetchone()
        if already:
            print(f"  - 跳过（已有同投稿，sub_id={already['id']}, status={already['status']}）")
            return

    sub_id = db.create_tree_hole_submission(uid("user1"), TREE_HOLE_SUBMISSION, is_anonymous=True)
    print(f"  ✓ 已生成 pending 树洞投稿（sub_id={sub_id}），可登 25100086 → /admin/tree-hole 审")


def main():
    print("== 1. 注册缺失的演示账号 ==")
    created, skipped = ensure_users()
    print(f"  新建：{len(created)}；跳过（已存在）：{len(skipped)}")

    print("\n== 2. 播种帖子 + 评论 + 点赞 ==")
    run_scripts()

    print("\n== 2.5. 公告（含 1 条置顶）==")
    seed_announcements()

    print("\n== 2.6. 关注网络 ==")
    seed_follows()

    print("\n== 2.7. 浏览量（让热门栏差异化）==")
    seed_views()

    print("\n== 2.75. 树洞贴（树洞君代发）==")
    seed_tree_holes()

    print("\n== 2.8. 投票（挂在「调研」帖上）==")
    seed_poll()

    print("\n== 2.9. 待处理举报（留给 admin 演示）==")
    seed_pending_report()

    print("\n== 2.10. 待审树洞投稿（留给树洞 admin 演示）==")
    seed_pending_tree_hole()

    print("\n== 2.11. 「小浪」AI 机器人预演 @ 触发 ==")
    seed_bot_demo()

    print("\n== 3. 各专题帖子分布 ==")
    with closing(db.get_db_connection()) as conn:
        rows = conn.execute(
            "SELECT tags, COUNT(*) AS c FROM posts GROUP BY tags ORDER BY tags"
        ).fetchall()
        for r in rows:
            print(f"  {r['tags']:<12}  {r['c']} 帖")
        total_p = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
        total_c = conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0]
        total_l = conn.execute("SELECT COUNT(*) FROM likes").fetchone()[0]
    print(f"\n  TOTAL: posts={total_p}, comments={total_c}, likes={total_l}")

    print("\n== 4. 13 个主题覆盖检查 ==")
    with closing(db.get_db_connection()) as conn:
        rows = conn.execute("SELECT DISTINCT tags FROM posts").fetchall()
        present_tag_words = set()
        for r in rows:
            for part in str(r["tags"]).split("、"):
                present_tag_words.add(part.strip())
    missing = [t for t in POST_TAGS if t not in present_tag_words]
    if missing:
        print(f"  ⚠ 仍缺帖的专题：{missing}")
    else:
        print(f"  ✓ 13 个专题全部覆盖！")


if __name__ == "__main__":
    main()
