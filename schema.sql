-- CampusShare 数据库初始化结构。
-- 注意：init_db() 会重建数据库，日常启动由 app.py 调用 init_db_if_needed()
-- 进行安全初始化和迁移，不会每次启动都清空数据。
--
-- 协作约定：
-- 1. 新增字段时必须同步修改 database.py 的迁移逻辑和本文件。
-- 2. 本文件用于全新部署，database.py 的迁移逻辑用于旧数据库升级。
-- 3. 主页置顶、专题置顶、通知、举报等答辩重点功能不能从这里删掉。

PRAGMA foreign_keys = OFF;

DROP TABLE IF EXISTS comment_mentions;
DROP TABLE IF EXISTS notifications;
DROP TABLE IF EXISTS admin_invite_codes;
DROP TABLE IF EXISTS tree_hole_submissions;
DROP TABLE IF EXISTS user_profiles;
DROP TABLE IF EXISTS follows;
DROP TABLE IF EXISTS comment_likes;
DROP TABLE IF EXISTS post_likes;
DROP TABLE IF EXISTS poll_votes;
DROP TABLE IF EXISTS poll_options;
DROP TABLE IF EXISTS polls;
DROP TABLE IF EXISTS topic_pins;
DROP TABLE IF EXISTS reports;
DROP TABLE IF EXISTS likes;
DROP TABLE IF EXISTS post_views;
DROP TABLE IF EXISTS announcements;
DROP TABLE IF EXISTS comments;
DROP TABLE IF EXISTS posts;
DROP TABLE IF EXISTS users;

PRAGMA foreign_keys = ON;

CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_no TEXT NOT NULL UNIQUE,
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    avatar TEXT NOT NULL DEFAULT 'avatars/default.png',
    background_image TEXT NOT NULL DEFAULT '',
    signature TEXT NOT NULL DEFAULT '这个人很懒，还没有写签名。',
    is_admin INTEGER NOT NULL DEFAULT 0,
    role TEXT NOT NULL DEFAULT 'user',
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '校园生活',
    images TEXT NOT NULL DEFAULT '[]',
    attachment_path TEXT NOT NULL DEFAULT '',
    attachment_filename TEXT NOT NULL DEFAULT '',
    attachment_size INTEGER NOT NULL DEFAULT 0,
    attachment_uploaded_at TIMESTAMP,
    attachment_expires_at TIMESTAMP,
    view_count INTEGER NOT NULL DEFAULT 0,
    profile_pinned INTEGER NOT NULL DEFAULT 0,
    profile_pinned_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    -- 作者本人编辑后写入；详情页据此渲染"最后编辑 X 前"印记。
    -- 树洞贴永不会有这个值（树洞贴禁止编辑）。
    edited_at TIMESTAMP,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    parent_id INTEGER DEFAULT NULL,
    content TEXT NOT NULL,
    images TEXT NOT NULL DEFAULT '[]',
    -- 1 = 仅评论作者 + 被 @ 用户 + 站点 admin 可见（详见 COLLAB_NOTES.md §17）。
    -- 树洞贴的评论永远 = 0（树洞贴禁用 @ 与私聊评论）。
    -- 子评论不继承，必须单独勾选。
    private_to_mentions INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY(parent_id) REFERENCES comments(id) ON DELETE CASCADE
);

CREATE TABLE likes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_type TEXT NOT NULL CHECK (target_type IN ('post', 'comment')),
    target_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(target_type, target_id, user_id)
);

CREATE TABLE post_views (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    user_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE follows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    follower_id INTEGER NOT NULL,
    following_id INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(follower_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY(following_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(follower_id, following_id)
);

CREATE TABLE user_profiles (
    user_id INTEGER PRIMARY KEY,
    signature TEXT NOT NULL DEFAULT '',
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE announcements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    images TEXT NOT NULL DEFAULT '[]',
    is_pinned INTEGER NOT NULL DEFAULT 0,
    pinned_at TIMESTAMP,
    pinned_by INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(author_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY(pinned_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE polls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL UNIQUE,
    question TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE CASCADE
);

CREATE TABLE poll_options (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    poll_id INTEGER NOT NULL,
    option_text TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(poll_id) REFERENCES polls(id) ON DELETE CASCADE
);

CREATE TABLE poll_votes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    poll_id INTEGER NOT NULL,
    option_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(poll_id) REFERENCES polls(id) ON DELETE CASCADE,
    FOREIGN KEY(option_id) REFERENCES poll_options(id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(poll_id, user_id)
);

CREATE TABLE reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_type TEXT NOT NULL CHECK (target_type IN ('post', 'comment')),
    target_id INTEGER NOT NULL,
    reporter_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    handler_admin_id INTEGER,
    handled_at TIMESTAMP,
    resolution TEXT NOT NULL DEFAULT '',
    admin_note TEXT NOT NULL DEFAULT '',
    in_review_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(reporter_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY(handler_admin_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE tree_hole_submissions (
    -- 匿名树洞投稿表：投稿人提交 → 待审 → 树洞管理员审批 → 通过则由「🌳 树洞君」
    -- 系统账号代发为帖子。status: pending / approved / rejected。
    -- 通过审批后 post_id 指向新建的帖子；驳回时写入 reject_reason。
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submitter_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    images TEXT NOT NULL DEFAULT '[]',
    is_anonymous INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending',
    reviewer_id INTEGER,
    reject_reason TEXT NOT NULL DEFAULT '',
    post_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    reviewed_at TIMESTAMP,
    FOREIGN KEY(submitter_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY(reviewer_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE SET NULL
);

CREATE TABLE admin_invite_codes (
    -- 一次性邀请码：site_admin（25100081–085）与 tree_hole_admin（25100086–090）
    -- 段位学号注册时必须填一个匹配 role 的未用未过期邀请码。
    -- bootstrap 例外：admin_invite_codes 表为空且数据库里还没有任何站点管理员时，
    -- 81–85 段第一次注册可免邀请码。详见 COLLAB_NOTES.md §13。
    code TEXT PRIMARY KEY,
    role TEXT NOT NULL CHECK(role IN ('site_admin', 'tree_hole_admin')),
    created_by INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    expires_at TIMESTAMP NOT NULL,
    used_by INTEGER,
    used_at TIMESTAMP,
    FOREIGN KEY(created_by) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY(used_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient_id INTEGER NOT NULL,
    actor_id INTEGER,
    type TEXT NOT NULL,
    post_id INTEGER,
    comment_id INTEGER,
    message TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(recipient_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY(actor_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE SET NULL,
    FOREIGN KEY(comment_id) REFERENCES comments(id) ON DELETE SET NULL
);

CREATE TABLE comment_mentions (
    -- 一条评论 @ 一个用户的一条索引行；同评论多次 @ 同一人只算一行（UNIQUE）。
    -- 删除评论或用户都会级联清掉。
    -- 树洞贴的评论永远不写本表（应用层强约束 + posts.py 入口拦截）。
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    comment_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(comment_id) REFERENCES comments(id) ON DELETE CASCADE,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(comment_id, user_id)
);

CREATE TABLE topic_pins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tag TEXT NOT NULL,
    post_id INTEGER NOT NULL,
    pinned_by INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE CASCADE,
    FOREIGN KEY(pinned_by) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(tag, post_id)
);

CREATE INDEX idx_posts_created_at ON posts(created_at DESC, id DESC);
CREATE INDEX idx_posts_user_created ON posts(user_id, created_at DESC);
CREATE INDEX idx_posts_tags ON posts(tags);
CREATE INDEX idx_posts_profile_pinned ON posts(user_id, profile_pinned, profile_pinned_at DESC);
CREATE INDEX idx_comments_post_parent_created ON comments(post_id, parent_id, created_at, id);
CREATE INDEX idx_comments_parent ON comments(parent_id);
CREATE INDEX idx_likes_target ON likes(target_type, target_id);
CREATE INDEX idx_likes_user ON likes(user_id, target_type);
CREATE INDEX idx_post_views_post_id ON post_views(post_id);
CREATE INDEX idx_announcements_created ON announcements(created_at DESC, id DESC);
CREATE INDEX idx_announcements_pinned ON announcements(is_pinned, pinned_at DESC, created_at DESC);
CREATE INDEX idx_follows_follower ON follows(follower_id);
CREATE INDEX idx_follows_following ON follows(following_id);
CREATE INDEX idx_poll_options_poll_id ON poll_options(poll_id);
CREATE INDEX idx_poll_votes_poll_id ON poll_votes(poll_id);
CREATE INDEX idx_poll_votes_option_id ON poll_votes(option_id);
CREATE INDEX idx_reports_status_created ON reports(status, created_at DESC);
CREATE INDEX idx_reports_target ON reports(target_type, target_id);
CREATE INDEX idx_reports_handler ON reports(handler_admin_id, status, handled_at DESC);
CREATE INDEX idx_th_subs_status_created ON tree_hole_submissions(status, created_at DESC);
CREATE INDEX idx_th_subs_submitter_created ON tree_hole_submissions(submitter_id, created_at DESC);
CREATE INDEX idx_th_subs_post ON tree_hole_submissions(post_id);
CREATE INDEX idx_invite_codes_unused ON admin_invite_codes(used_at, expires_at);
CREATE INDEX idx_invite_codes_created ON admin_invite_codes(created_at DESC);
CREATE INDEX idx_notifications_recipient_read ON notifications(recipient_id, is_read, created_at DESC);
CREATE INDEX idx_notifications_post ON notifications(post_id);
CREATE INDEX idx_topic_pins_tag ON topic_pins(tag, created_at DESC);
CREATE INDEX idx_topic_pins_post ON topic_pins(post_id);
CREATE INDEX idx_comment_mentions_comment ON comment_mentions(comment_id);
CREATE INDEX idx_comment_mentions_user ON comment_mentions(user_id);
