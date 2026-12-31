# -*- coding: utf-8 -*-
"""
VLSH - SQLite 数据访问层

所有读写都走这里。用 WAL 模式 + 读写分离连接池，写入不会阻塞读取。

表结构
------
posts    帖子（images/videos 以 JSON 文本存在同一条记录里）
replies  留言（同上）
索引     覆盖「按分类筛 / 按作者筛 / 按时间排序 / 全文搜索」四条主路径

为什么不用 JSON 文件
--------------------
json 方案每次写都要整份重新序列化 + 落盘。帖子到几千条时，一次留言就要
重写整个 replies.json（MB 级），并发写入还会互相覆盖。SQLite 单条 INSERT
是常数级的，而且自带事务和索引。
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
import secrets
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# Test servers may isolate all runtime state; normal installs keep the same location.
_TEST_ROOT = os.environ.get("VLSH_DATA_ROOT", "").strip() if os.environ.get("ASS_TEST_MODE") == "1" else ""
DATA_DIR = os.path.join(os.path.abspath(_TEST_ROOT), "data") if _TEST_ROOT else os.path.join(HERE, "data")
DB_FILE = os.path.join(DATA_DIR, "forum.db")

# 每个线程一个连接（sqlite3 连接不是线程安全的）
_local = threading.local()
_write_lock = threading.RLock()
_init_lock = threading.Lock()
_initialized = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL DEFAULT '',
    category      TEXT NOT NULL DEFAULT 'general',
    tags          TEXT NOT NULL DEFAULT '[]',
    images        TEXT NOT NULL DEFAULT '[]',
    videos        TEXT NOT NULL DEFAULT '[]',
    -- 任意附件：[{name, orig, size, mime}]，name 是落盘的随机文件名
    files         TEXT NOT NULL DEFAULT '[]',
    uid           TEXT NOT NULL,
    name          TEXT NOT NULL,
    createdAt     INTEGER NOT NULL,
    updatedAt     INTEGER NOT NULL,
    lastReplyAt   INTEGER NOT NULL,
    replyCount    INTEGER NOT NULL DEFAULT 0,
    pinned        INTEGER NOT NULL DEFAULT 0,
    locked        INTEGER NOT NULL DEFAULT 0,
    -- AI 摘要缓存（空字符串 = 还没总结过）
    aiSummary     TEXT NOT NULL DEFAULT '',
    aiModel       TEXT NOT NULL DEFAULT '',
    aiAt          INTEGER NOT NULL DEFAULT 0,
    -- 生成摘要时的内容指纹，内容一变就失效
    aiFingerprint TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS replies (
    id         TEXT PRIMARY KEY,
    postId     TEXT NOT NULL,
    uid        TEXT NOT NULL,
    name       TEXT NOT NULL,
    body       TEXT NOT NULL DEFAULT '',
    images     TEXT NOT NULL DEFAULT '[]',
    videos     TEXT NOT NULL DEFAULT '[]',
    createdAt  INTEGER NOT NULL
);

-- AI 工具结果缓存（出题 / 学习卡 / 相关推荐 / 关键词）
-- 一次调用要几秒，同一篇帖子反复点不该反复调模型。
-- key 由「工具名 + 帖子 id + 内容指纹」组成，内容一改自动失效。
CREATE TABLE IF NOT EXISTS ai_cache (
    ckey      TEXT PRIMARY KEY,
    tool      TEXT NOT NULL,
    postId    TEXT NOT NULL DEFAULT '',
    payload   TEXT NOT NULL,
    model     TEXT NOT NULL DEFAULT '',
    createdAt INTEGER NOT NULL,
    expiresAt INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_posts_category   ON posts(category);
CREATE INDEX IF NOT EXISTS idx_posts_uid        ON posts(uid);
CREATE INDEX IF NOT EXISTS idx_posts_sort       ON posts(pinned DESC, lastReplyAt DESC);
CREATE INDEX IF NOT EXISTS idx_posts_created    ON posts(createdAt DESC);
CREATE INDEX IF NOT EXISTS idx_replies_post     ON replies(postId, createdAt);

-- AI 助手会话
CREATE TABLE IF NOT EXISTS chat_sessions (
    id        TEXT PRIMARY KEY,
    uid       TEXT NOT NULL,
    title     TEXT NOT NULL DEFAULT '',
    createdAt INTEGER NOT NULL,
    updatedAt INTEGER NOT NULL,
    msgCount  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id        TEXT PRIMARY KEY,
    sessionId TEXT NOT NULL,
    role      TEXT NOT NULL,
    content   TEXT NOT NULL,
    createdAt INTEGER NOT NULL,
    seq       INTEGER NOT NULL DEFAULT 0,
    attachments TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS chat_upload_registry (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    uid       TEXT NOT NULL,
    data      TEXT NOT NULL DEFAULT '{}',
    createdAt INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_chat_upload_uid ON chat_upload_registry(uid, createdAt DESC);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_uid ON chat_sessions(uid, updatedAt DESC);
CREATE INDEX IF NOT EXISTS idx_chat_messages_sid ON chat_messages(sessionId, seq);

CREATE TABLE IF NOT EXISTS notifications (
    id        TEXT PRIMARY KEY,
    uid       TEXT NOT NULL,          -- 收通知的人
    type      TEXT NOT NULL,          -- mention / reply / like / system
    fromUid   TEXT NOT NULL DEFAULT '',
    fromName  TEXT NOT NULL DEFAULT '',   -- 快照，对方改名后仍可读
    postId    TEXT NOT NULL DEFAULT '',
    postTitle TEXT NOT NULL DEFAULT '',   -- 快照
    replyId   TEXT NOT NULL DEFAULT '',
    text      TEXT NOT NULL DEFAULT '',   -- 直接展示的一句话
    link      TEXT NOT NULL DEFAULT '',   -- 前端跳转用的 hash
    readAt    INTEGER NOT NULL DEFAULT 0, -- 0 = 未读
    createdAt INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS reply_votes (
    replyId  TEXT NOT NULL,
    uid      TEXT NOT NULL,
    vote     INTEGER NOT NULL,        -- 1 赞 / -1 踩
    createdAt INTEGER NOT NULL,
    PRIMARY KEY (replyId, uid)
);

-- 个人书签（干货夹）
--
-- 收藏是私有数据：别人看不到你存了什么。
-- 所以 posts 表不加 bookmarkCount，不对外暴露收藏数。
-- (uid, postId) 复合主键天然防重复收藏。
CREATE TABLE IF NOT EXISTS bookmarks (
    uid       TEXT NOT NULL,
    postId    TEXT NOT NULL,
    createdAt INTEGER NOT NULL,
    PRIMARY KEY (uid, postId)
);
CREATE INDEX IF NOT EXISTS idx_bookmarks_uid
    ON bookmarks(uid, createdAt DESC);

CREATE TABLE IF NOT EXISTS points_ledger (
    id        TEXT PRIMARY KEY,
    uid       TEXT NOT NULL,
    delta     INTEGER NOT NULL,       -- 正数加，负数扣
    reason    TEXT NOT NULL,          -- checkin / spend_glow / task ...
    note      TEXT NOT NULL DEFAULT '',
    balance   INTEGER NOT NULL,       -- 这笔之后的余额，便于对账
    createdAt INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS checkins (
    uid       TEXT NOT NULL,
    day       TEXT NOT NULL,          -- YYYY-MM-DD（本地时区）
    streak    INTEGER NOT NULL DEFAULT 1,
    createdAt INTEGER NOT NULL,
    PRIMARY KEY (uid, day)
);

-- 用户徽章
-- UNIQUE(uid, badgeId) 保证同一枚徽章不会重复发放。
CREATE TABLE IF NOT EXISTS badges (
    uid       TEXT NOT NULL,
    badgeId   TEXT NOT NULL,
    earnedAt  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, badgeId)
);

-- 单词卡
--
-- 字段说明：
--   word      要背的单词（正面）
--   phonetic  音标，如 /ˈdɪkʃənri/
--   pos       词性，如 n. / v. / adj.
--   meaning   中文释义（背面）
--   example   例句（帮你把词放进语境，比死记释义有效）
--   book      词书/来源，比如「考研核心」「高中必修三」
--   sm2 字段和 flashcards 一致
CREATE TABLE IF NOT EXISTS word_cards (
    id            TEXT PRIMARY KEY,
    uid           TEXT NOT NULL,
    word          TEXT NOT NULL,
    phonetic      TEXT NOT NULL DEFAULT '',
    pos           TEXT NOT NULL DEFAULT '',
    meaning       TEXT NOT NULL,
    example       TEXT NOT NULL DEFAULT '',
    book          TEXT NOT NULL DEFAULT '',
    next_review_at INTEGER NOT NULL DEFAULT 0,
    interval      INTEGER NOT NULL DEFAULT 0,
    ease_factor   REAL NOT NULL DEFAULT 2.5,
    reps          INTEGER NOT NULL DEFAULT 0,
    lapses        INTEGER NOT NULL DEFAULT 0,
    createdAt     INTEGER NOT NULL DEFAULT 0,
    lastReviewedAt INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_word_due ON word_cards(uid, next_review_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_word_uniq ON word_cards(uid, book, word);

-- 单词例句缓存：按语言+单词缓存 AI 生成结果（例句 / 词性 / 近义词 / 日语假名罗马音）。
-- 多个用户查同一个词不重复调模型。
CREATE TABLE IF NOT EXISTS word_cache (
    ckey      TEXT PRIMARY KEY,
    payload   TEXT NOT NULL,
    createdAt INTEGER NOT NULL
);

-- GitHub 仓库摘要缓存：仓库的 star / 描述变更才重新生成。
CREATE TABLE IF NOT EXISTS github_cache (
    ckey      TEXT PRIMARY KEY,
    payload   TEXT NOT NULL,
    createdAt INTEGER NOT NULL
);

-- 课文卡（语文 / 英语）
--
--   subject   chinese / english
--   grade     年级，如「高二上」
--   title     课文标题，如《赤壁赋》
--   body      要背的原文（可以只填一段）
--   hint      提示（段落首字、译文、要点）
--
-- 为什么正文单独存而不是塞 meaning：
--   课文要「通读一遍再背」，正面展示标题 + 提示，
--   背面展示全文。长度可能上千字，需要独立的展示区域。
CREATE TABLE IF NOT EXISTS text_cards (
    id            TEXT PRIMARY KEY,
    uid           TEXT NOT NULL,
    subject       TEXT NOT NULL DEFAULT 'chinese',
    grade         TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    author        TEXT NOT NULL DEFAULT '',
    hint          TEXT NOT NULL DEFAULT '',
    next_review_at INTEGER NOT NULL DEFAULT 0,
    interval      INTEGER NOT NULL DEFAULT 0,
    ease_factor   REAL NOT NULL DEFAULT 2.5,
    reps          INTEGER NOT NULL DEFAULT 0,
    lapses        INTEGER NOT NULL DEFAULT 0,
    createdAt     INTEGER NOT NULL DEFAULT 0,
    lastReviewedAt INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_text_due ON text_cards(uid, next_review_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_text_uniq ON text_cards(uid, subject, title);

-- 复习流水：跨类型统计用
--
--   kind  word / text / flash
--   记下每次打分，方便算「今天复习了多少」「正确率」
CREATE TABLE IF NOT EXISTS review_logs (
    id        TEXT PRIMARY KEY,
    uid       TEXT NOT NULL,
    kind      TEXT NOT NULL,
    cardId    TEXT NOT NULL,
    quality   INTEGER NOT NULL,
    correct   INTEGER NOT NULL DEFAULT 0,
    interval  INTEGER NOT NULL DEFAULT 0,
    createdAt INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_revlog_uid ON review_logs(uid, createdAt);

-- 错题本 / SRS 闪卡
--
-- 一张卡 = 一个知识点（问 + 答）。
-- next_review_at 是「下次该复习的时间戳」，到期后出现在「今日复习」里。
-- interval 是当前间隔（天），ease_factor 是 SM-2 的难度系数。
-- reps/lapses 只用于统计和调试，算法本身不依赖它们。
CREATE TABLE IF NOT EXISTS flashcards (
    id            TEXT PRIMARY KEY,
    uid           TEXT NOT NULL,
    question      TEXT NOT NULL,
    answer        TEXT NOT NULL,
    sourcePostId  TEXT NOT NULL DEFAULT '',   -- 来自哪篇帖子（可空）
    variant_of    TEXT NOT NULL DEFAULT '',   -- 变式题：来源错题 id
    next_review_at INTEGER NOT NULL DEFAULT 0,
    interval      INTEGER NOT NULL DEFAULT 0,  -- 天
    ease_factor   REAL NOT NULL DEFAULT 2.5,
    reps          INTEGER NOT NULL DEFAULT 0,
    lapses        INTEGER NOT NULL DEFAULT 0,
    createdAt     INTEGER NOT NULL DEFAULT 0,
    lastReviewedAt INTEGER NOT NULL DEFAULT 0
);

-- 变式题题库：从错题生成的同知识点变式题。
-- 同一道错题（variant_of）只生成一次，结果按来源错题 id 缓存。
CREATE TABLE IF NOT EXISTS quiz_bank (
    id            TEXT PRIMARY KEY,
    uid           TEXT NOT NULL,
    source_id     TEXT NOT NULL,              -- 来源错题 id（flashcards.id）
    question      TEXT NOT NULL,
    options       TEXT NOT NULL DEFAULT '[]', -- JSON 数组
    answer        INTEGER NOT NULL DEFAULT 0, -- 正确选项下标
    explain       TEXT NOT NULL DEFAULT '',
    createdAt     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_quiz_bank_uid ON quiz_bank(uid, source_id);
CREATE INDEX IF NOT EXISTS idx_flash_due
    ON flashcards(uid, next_review_at);
CREATE INDEX IF NOT EXISTS idx_flash_src
    ON flashcards(uid, sourcePostId);

-- 番茄钟专注记录
--
-- 为什么存 startedAt 而不是让前端报时长：
--   前端报什么都不可信。开始时间记在服务端，
--   结束时用 now - startedAt 算真实经过的时长。
--
-- day 按本地时区存，周统计时直接按字符串比大小（YYYY-MM-DD 可排序）。
CREATE TABLE IF NOT EXISTS focus_sessions (
    id        TEXT PRIMARY KEY,
    uid       TEXT NOT NULL,
    startedAt INTEGER NOT NULL,       -- 服务端时间戳（毫秒）
    endedAt   INTEGER NOT NULL DEFAULT 0,
    minutes   INTEGER NOT NULL DEFAULT 0,   -- 实际专注分钟数
    target    INTEGER NOT NULL DEFAULT 25,  -- 目标时长，默认一个番茄
    day       TEXT NOT NULL DEFAULT '',     -- YYYY-MM-DD（本地时区）
    points    INTEGER NOT NULL DEFAULT 0,   -- 本次拿到的积分
    done      INTEGER NOT NULL DEFAULT 0    -- 1=完成，0=中途放弃
);
CREATE INDEX IF NOT EXISTS idx_focus_uid_day
    ON focus_sessions(uid, day, done);

CREATE TABLE IF NOT EXISTS tasks (
    id        TEXT PRIMARY KEY,
    uid       TEXT NOT NULL,          -- 发布任务的人
    title     TEXT NOT NULL DEFAULT '',
    body      TEXT NOT NULL DEFAULT '',
    reward    INTEGER NOT NULL DEFAULT 0,   -- 悬赏积分
    status    TEXT NOT NULL DEFAULT 'open', -- open / taken / done / cancelled
    takerUid  TEXT NOT NULL DEFAULT '',
    takerName TEXT NOT NULL DEFAULT '',
    result    TEXT NOT NULL DEFAULT '',
    createdAt INTEGER NOT NULL,
    updatedAt INTEGER NOT NULL
);

-- 全量重建时用的版本号，见 meta
CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT
);

-- AI 用量：按「用户 + 日期」累计 token，每天一行。
-- day 用本地日期 YYYY-MM-DD，跨天自然分开，第二天自动归零。
CREATE TABLE IF NOT EXISTS ai_usage (
    uid TEXT NOT NULL,
    day TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    last_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, day)
);

-- DeepSeek 日对话轮数：单独一张表，不和 ai_usage 的 calls 混。
-- calls 把摘要/翻译/出题都算进去了，这里的「一轮对话」只算聊天问答。
CREATE TABLE IF NOT EXISTS ai_chat_turns (
    uid TEXT NOT NULL,
    day TEXT NOT NULL,
    turns INTEGER NOT NULL DEFAULT 0,
    last_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, day)
);

-- 每日联网搜索次数：赞助用户每天最多 10 次。
-- 搜索会把 prompt 涨到几千 tokens，单独限次免得把额度烧光。
CREATE TABLE IF NOT EXISTS ai_web_searches (
    uid TEXT NOT NULL,
    day TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    last_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, day)
);

-- 月租：一人一行，expires_at 是到期时间（毫秒）。
-- 过期了就当没开通，不需要定时任务去改状态。
CREATE TABLE IF NOT EXISTS subscriptions (
    uid TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0
);

-- 赞助：一人一行，金额随意，赞助过就永久可用 DeepSeek。
-- 和 subscriptions 分开存：那张表是「月租 + 到期时间」的模型，
-- 这里的规则是「给过钱就一直能用」，用金额当判据更直接。
CREATE TABLE IF NOT EXISTS sponsors (
    uid TEXT PRIMARY KEY,
    total_yuan REAL NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0
);

-- 赞助申请：用户填「金额 + 微信交易单号」提交，站长核对后通过。
-- status: pending（待核对）/ approved（已通过）/ rejected（已驳回）
CREATE TABLE IF NOT EXISTS sponsor_claims (
    id TEXT PRIMARY KEY,
    uid TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL DEFAULT 0,
    trade_no TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at INTEGER NOT NULL DEFAULT 0,
    decided_at INTEGER NOT NULL DEFAULT 0,
    decided_by TEXT NOT NULL DEFAULT ''
);

-- 同一个交易单号只能出现在一条「有效」申请里（待核对或已通过）：
-- 驳回的可以重新提交（输错了单号还能改）。空单号不管（允许用户不填）。
CREATE UNIQUE INDEX IF NOT EXISTS idx_claim_trade_no
    ON sponsor_claims(trade_no)
    WHERE trade_no != '' AND status != 'rejected';

-- AI 学习画像：每天/每周一份，按 uid+period 存（period: day:YYYY-MM-DD / week:YYYY-MM-DD）
CREATE TABLE IF NOT EXISTS user_ai_profile (
    uid       TEXT NOT NULL,
    period    TEXT NOT NULL,
    data      TEXT NOT NULL DEFAULT '{}',
    createdAt INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, period)
);

-- AI 智能组卷：一份卷子一行，题目以 JSON 存（题目 id / 题干 / 选项 / 答案 / 解析）
CREATE TABLE IF NOT EXISTS quiz_papers (
    id        TEXT PRIMARY KEY,
    uid       TEXT NOT NULL,
    topic     TEXT NOT NULL DEFAULT '',
    title     TEXT NOT NULL DEFAULT '',
    questions TEXT NOT NULL DEFAULT '[]',
    answers   TEXT NOT NULL DEFAULT '',
    score     INTEGER NOT NULL DEFAULT -1,
    doneAt    INTEGER NOT NULL DEFAULT 0,
    createdAt INTEGER NOT NULL DEFAULT 0,
    cardAdded TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_quiz_papers_uid ON quiz_papers(uid, createdAt DESC);

-- 帖子知识点（供图谱 / RAG / 推荐复用）
CREATE TABLE IF NOT EXISTS post_concepts (
    postId    TEXT NOT NULL,
    concept   TEXT NOT NULL,
    createdAt INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (postId, concept)
);
CREATE INDEX IF NOT EXISTS idx_post_concepts_concept ON post_concepts(concept);

-- AI 作文 / 答案批改：按 content hash 缓存
CREATE TABLE IF NOT EXISTS ai_feedback (
    uid        TEXT NOT NULL,
    hash       TEXT NOT NULL,
    data       TEXT NOT NULL DEFAULT '{}',
    createdAt  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, hash)
);

-- AI 学习路线图：一份路线图一行，进度存 done（JSON 数组的步骤下标）
CREATE TABLE IF NOT EXISTS study_roadmaps (
    id        TEXT PRIMARY KEY,
    uid       TEXT NOT NULL,
    goal      TEXT NOT NULL DEFAULT '',
    weeks     TEXT NOT NULL DEFAULT '[]',
    done      TEXT NOT NULL DEFAULT '[]',
    createdAt INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_study_roadmaps_uid ON study_roadmaps(uid, createdAt DESC);

-- 画像刷新配额按用户日期持久化（服务重启不清零）和按天推荐缓存。
CREATE TABLE IF NOT EXISTS user_profile_quota (
    uid TEXT NOT NULL, day TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, day)
);
CREATE TABLE IF NOT EXISTS user_daily_picks (
    uid TEXT NOT NULL, day TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}',
    createdAt INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (uid, day)
);

-- 帖子版本：每次发稿/内容编辑追加一行，不因删帖丢失副本。
CREATE TABLE IF NOT EXISTS post_revisions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    postId      TEXT NOT NULL,
    version     INTEGER NOT NULL DEFAULT 1,
    uid         TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',
    category    TEXT NOT NULL DEFAULT 'general',
    tags        TEXT NOT NULL DEFAULT '[]',
    files       TEXT NOT NULL DEFAULT '[]',
    createdAt   INTEGER NOT NULL DEFAULT 0,
    UNIQUE(postId, version)
);
CREATE INDEX IF NOT EXISTS idx_post_revisions_post ON post_revisions(postId, version DESC);

-- 学习专题 / 专栏合集：排序权重越大越靠前，私密合集不出现在他人接口。
CREATE TABLE IF NOT EXISTS collections (
    id          TEXT PRIMARY KEY,
    uid         TEXT NOT NULL,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    isPublic    INTEGER NOT NULL DEFAULT 1,
    createdAt   INTEGER NOT NULL DEFAULT 0,
    updatedAt   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_collections_public ON collections(isPublic, updatedAt DESC);
CREATE TABLE IF NOT EXISTS collection_items (
    collectionId TEXT NOT NULL,
    postId       TEXT NOT NULL,
    sortOrder    INTEGER NOT NULL DEFAULT 0,
    addedAt      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (collectionId, postId)
);
CREATE INDEX IF NOT EXISTS idx_collection_items_order ON collection_items(collectionId, sortOrder DESC, addedAt);

-- 关注关系：followee 是关注的人，粉丝数是反向查询。
CREATE TABLE IF NOT EXISTS follows (
    followerUid TEXT NOT NULL,
    followeeUid TEXT NOT NULL,
    createdAt   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (followerUid, followeeUid),
    CHECK (followerUid <> followeeUid)
);
CREATE INDEX IF NOT EXISTS idx_follows_followee ON follows(followeeUid, createdAt DESC);

-- 个人 API Token：只存 SHA-256 摘要，明文只在创建时返回一次。
CREATE TABLE IF NOT EXISTS api_tokens (
    id           TEXT PRIMARY KEY,
    uid          TEXT NOT NULL,
    name         TEXT NOT NULL DEFAULT '',
    scope        TEXT NOT NULL DEFAULT 'read',
    tokenHash    TEXT NOT NULL UNIQUE,
    createdAt    INTEGER NOT NULL DEFAULT 0,
    lastUsedAt   INTEGER NOT NULL DEFAULT 0,
    revokedAt    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_api_tokens_uid ON api_tokens(uid, createdAt DESC);

-- 每用户每天每事件去重，避免补发/重试导致重复 Webhook。
CREATE TABLE IF NOT EXISTS webhook_events (
    eventKey   TEXT PRIMARY KEY,
    eventType  TEXT NOT NULL,
    payload    TEXT NOT NULL DEFAULT '{}',
    createdAt  INTEGER NOT NULL DEFAULT 0,
    deliveredAt INTEGER NOT NULL DEFAULT 0,
    attempts   INTEGER NOT NULL DEFAULT 0,
    lastError  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_webhook_events_time ON webhook_events(createdAt DESC);

-- 用户自己的 Webhook 目的地；SSRF 过滤在投递前执行，不保存密钥到日志。
CREATE TABLE IF NOT EXISTS webhook_endpoints (
    id         TEXT PRIMARY KEY,
    uid        TEXT NOT NULL,
    url        TEXT NOT NULL,
    secret     TEXT NOT NULL DEFAULT '',
    events     TEXT NOT NULL DEFAULT '[]',
    enabled    INTEGER NOT NULL DEFAULT 1,
    createdAt  INTEGER NOT NULL DEFAULT 0,
    lastStatus INTEGER NOT NULL DEFAULT 0,
    lastAt     INTEGER NOT NULL DEFAULT 0,
    lastError  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_webhook_endpoints_uid ON webhook_endpoints(uid, enabled);

-- RSS / Atom 发布缓存：由数据库写入时间戳生成，不依赖缓存文件。
CREATE INDEX IF NOT EXISTS idx_posts_feed_time ON posts(createdAt DESC, updatedAt DESC);
"""


# 老库升级：缺哪个列就补哪个（CREATE TABLE IF NOT EXISTS 不会改已有表）
_PENDING_COLUMNS = [
    ("files", "TEXT NOT NULL DEFAULT '[]'"),
    ("aiSummary", "TEXT NOT NULL DEFAULT ''"),
    ("aiModel", "TEXT NOT NULL DEFAULT ''"),
    ("aiAt", "INTEGER NOT NULL DEFAULT 0"),
    ("aiFingerprint", "TEXT NOT NULL DEFAULT ''"),
]

# replies 的列（赞踩 + 发光特效）
#   likeCount / dislikeCount：直接存计数，读的时候不用聚合
#   glowUntil：帖子标题发光到期时间（用积分兑换的特效）
_REPLY_PENDING = [
    ("likeCount", "INTEGER NOT NULL DEFAULT 0"),
    ("dislikeCount", "INTEGER NOT NULL DEFAULT 0"),
]

# posts 的发光特效（回复也可以有，但主要用帖子）
#   glowUntil    标题发光到期时间
#   pinnedUntil  商店买的「置顶一天」到期时间（0 = 没买过）
#
# 为什么不用现成的 pinned 布尔字段：
#   pinned 是站长手动置顶用的，永久生效。
#   商店买的是「24 小时」，必须能自动到期 —— 否则用户买一次就永久置顶了。
_POST_GLOW = [
    ("glowUntil", "INTEGER NOT NULL DEFAULT 0"),
    ("pinnedUntil", "INTEGER NOT NULL DEFAULT 0"),
]

# 帖子类型与采纳（「已解决」标签）
#   kind             discuss / question
#   acceptedReplyId  被采纳的留言 id（空 = 未采纳）
#   solvedAt         采纳时间（0 = 未解决）
_POST_SOLVE = [
    ("kind", "TEXT NOT NULL DEFAULT 'discuss'"),
    ("acceptedReplyId", "TEXT NOT NULL DEFAULT ''"),
    ("solvedAt", "INTEGER NOT NULL DEFAULT 0"),
]

# chat_messages 的列（老库也要补）
_CHAT_PENDING = [
    ("seq", "INTEGER NOT NULL DEFAULT 0"),
]


_PROFILE_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_daily_uid_date ON daily_answers(uid, date)",
    "CREATE INDEX IF NOT EXISTS idx_focus_uid_started ON focus_sessions(uid, startedAt)",
    "CREATE INDEX IF NOT EXISTS idx_points_uid_time ON points_ledger(uid, createdAt)",
    "CREATE INDEX IF NOT EXISTS idx_ai_usage_uid_day ON ai_usage(uid, day)",
    "CREATE INDEX IF NOT EXISTS idx_ai_cache_expires ON ai_cache(expiresAt)",
)


def _migrate(conn):
    have = {r["name"] for r in conn.execute("PRAGMA table_info(posts)").fetchall()}
    for name, decl in _PENDING_COLUMNS + _POST_GLOW + _POST_SOLVE:
        if name not in have:
            conn.execute("ALTER TABLE posts ADD COLUMN %s %s" % (name, decl))
            print("   [db] posts 表补列：%s" % name, flush=True)

    # replies：赞踩计数
    rhave = {r["name"] for r in conn.execute("PRAGMA table_info(replies)").fetchall()}
    for name, decl in _REPLY_PENDING:
        if name not in rhave:
            conn.execute("ALTER TABLE replies ADD COLUMN %s %s" % (name, decl))
            print("   [db] replies 表补列：%s" % name, flush=True)

    # chat_messages：补 seq 并按时间回填，保证老数据也有确定顺序
    chat_cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
    if chat_cols and "seq" not in chat_cols:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN seq INTEGER NOT NULL DEFAULT 0")
        # 按会话分组、按时间+rowid 回填连续序号
        rows = conn.execute(
            "SELECT id, sessionId FROM chat_messages ORDER BY sessionId, createdAt, rowid"
        ).fetchall()
        n, cur = 0, None
        for r in rows:
            if r["sessionId"] != cur:
                cur, n = r["sessionId"], 0
            n += 1
            conn.execute("UPDATE chat_messages SET seq=? WHERE id=?", (n, r["id"]))
        print("   [db] chat_messages 补列：seq（已回填 %d 条）" % len(rows), flush=True)

    # ai_cache：统一缓存层的过期时间（0 = 永不过期）
    chat_cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
    if chat_cols and "attachments" not in chat_cols:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN attachments TEXT NOT NULL DEFAULT '[]'")
        print("   [db] chat_messages 补列：attachments", flush=True)
    acc = {r["name"] for r in conn.execute("PRAGMA table_info(ai_cache)").fetchall()}
    if acc and "expiresAt" not in acc:
        conn.execute(
            "ALTER TABLE ai_cache ADD COLUMN expiresAt INTEGER NOT NULL DEFAULT 0")
        print("   [db] ai_cache 补列：expiresAt", flush=True)

    # 老库升级：quiz_papers 的错题去重标记；旧缓存里的代码错误结果改为 24h 过期
    qp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(quiz_papers)").fetchall()}
    if qp_cols and "cardAdded" not in qp_cols:
        conn.execute("ALTER TABLE quiz_papers ADD COLUMN cardAdded TEXT NOT NULL DEFAULT '[]'")
    conn.execute(
        "UPDATE ai_cache SET expiresAt=? WHERE tool='code_error' AND expiresAt=0",
        (int(time.time() * 1000) + 24 * 3600 * 1000,))

    # 知识点：拆掉大小写/空白差异，保留小写归一键，删除无效条目
    rows = conn.execute("SELECT rowid, postId, concept FROM post_concepts").fetchall()
    seen = {}
    for r in rows:
        c = " ".join((r["concept"] or "").split())
        key = c.casefold()
        if len(c) < 2 or len(c) > 60 or not r["postId"]:
            conn.execute("DELETE FROM post_concepts WHERE rowid=?", (r["rowid"],))
            continue
        k = (r["postId"], key)
        if k in seen:
            conn.execute("DELETE FROM post_concepts WHERE rowid=?", (r["rowid"],))
        else:
            seen[k] = r["rowid"]
            if c != r["concept"]:
                conn.execute("UPDATE post_concepts SET concept=? WHERE rowid=?", (c, r["rowid"]))

    # 清理没有对应帖子的知识点
    conn.execute("DELETE FROM post_concepts WHERE postId NOT IN (SELECT id FROM posts)")

    # flashcards：变式题来源错题 id（老库没有就补）
    fhave = {r["name"] for r in conn.execute("PRAGMA table_info(flashcards)").fetchall()}
    if fhave and "variant_of" not in fhave:
        conn.execute(
            "ALTER TABLE flashcards ADD COLUMN variant_of TEXT NOT NULL DEFAULT ''")
        print("   [db] flashcards 补列：variant_of", flush=True)

    # 老库也保留发稿初始版本，绝不因升级丢失上下文。
    try:
        missing = conn.execute(
            "SELECT p.id, p.uid, p.title, p.body, p.category, p.tags, p.files, p.createdAt "
            "FROM posts p WHERE NOT EXISTS (SELECT 1 FROM post_revisions r WHERE r.postId=p.id)"
        ).fetchall()
        for p in missing:
            conn.execute(
                "INSERT INTO post_revisions (postId, version, uid, title, body, category, tags, files, createdAt) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (p["id"], 1, p["uid"], p["title"], p["body"], p["category"],
                 p["tags"] or "[]", p["files"] or "[]", p["createdAt"]))
    except Exception:
        pass


# 搜索用的索引：title/body/tags 一起搜，用 LIKE 就够（几千条量级）
SEARCH_COLS = "title || char(10) || body || char(10) || tags || char(10) || name"


def _connect():
    """取当前线程的连接（没有就建一个）"""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        return conn
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    # WAL：读不阻塞写；NORMAL 同步模式在 WAL 下足够安全
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    _local.conn = conn
    return conn


def init():
    """建表 + 建索引，幂等；进程内只跑一次"""
    global _initialized
    if _initialized:
        return
    with _init_lock:
        if _initialized:
            return
        conn = _connect()
        conn.executescript(SCHEMA)
        _migrate(conn)
        _daily_tables(conn)
        for sql in _PROFILE_INDEXES:
            conn.execute(sql)
        if not _fts_ready(conn):
            conn.executescript("""
                CREATE VIRTUAL TABLE posts_fts USING fts5(
                    postId UNINDEXED, title_t, body_t, tags_t, name_t
                );
            """)
            for r in conn.execute(
                    "SELECT id, title, body, tags, name FROM posts").fetchall():
                _fts_put(conn, r["id"], r["title"], r["body"], r["tags"], r["name"])
        _initialized = True


def backup_to(dest=None):
    """在线一致性备份到临时文件再替换（不能直接复制正在写的 WAL 主库）。
    使用 SQLite backup API，会包含已提交的 WAL 内容。"""
    init()
    import pathlib
    import tempfile
    if dest is None:
        dest = os.path.join(os.path.dirname(DB_FILE), "backups",
                            "forum-%s.db" % time.strftime("%Y%m%d-%H%M%S"))
    target = pathlib.Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".backup-", dir=str(target.parent))
    os.close(fd)
    try:
        with _write_lock:
            src = _connect()
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
            finally:
                dst.close()
        os.replace(tmp, str(target))
        return str(target)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


# ---------------------------------------------------------------- 序列化辅助
def _loads(text, default):
    if not text:
        return default
    try:
        v = json.loads(text)
        return v if isinstance(v, (list, dict)) else default
    except Exception:
        return default


def _dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


POST_FIELDS = ("id", "title", "body", "category", "tags", "images", "videos",
               "files",
               "uid", "name", "createdAt", "updatedAt", "lastReplyAt",
               "replyCount", "pinned", "locked",
               "aiSummary", "aiModel", "aiAt", "aiFingerprint",
               # 帖子类型与采纳（「已解决」标签）
               "kind", "acceptedReplyId", "solvedAt")

JSON_FIELDS = ("tags", "images", "videos", "files")
BOOL_FIELDS = ("pinned", "locked")


def _row_to_post(row):
    d = dict(row)
    for k in JSON_FIELDS:
        d[k] = _loads(d.get(k), [])
    for k in BOOL_FIELDS:
        d[k] = bool(d.get(k))
    return d


def _row_to_reply(row):
    d = dict(row)
    for k in ("images", "videos"):
        d[k] = _loads(d.get(k), [])
    return d


# ---------------------------------------------------------------- 帖子
# 插入时这些字段可以缺省
FIELD_DEFAULT = {
    "aiSummary": "", "aiModel": "", "aiAt": 0, "aiFingerprint": "",
    "tags": [], "images": [], "videos": [], "files": [],
    "pinned": False, "locked": False, "replyCount": 0, "body": "",
    "kind": "discuss", "acceptedReplyId": "", "solvedAt": 0,
}


def _field_value(p, f):
    if f in p:
        v = p[f]
    else:
        v = FIELD_DEFAULT.get(f)
        if v is None:
            raise KeyError(f)
    if f in JSON_FIELDS:
        return _dumps(v)
    if f in BOOL_FIELDS:
        return 1 if v else 0
    return v


# ---------------------------------------------------------------- 全文检索（FTS5）
#
# 中文必须预分词，原因见文件顶部的说明。
# 这里只用 Python 实现，因为触发器调不到 Python 函数。

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+|[A-Za-z0-9_]+")


def fts_tokenize(text):
    """
    把文本切成 FTS 能用的 token 串（空格分隔）。

    - 中文段按 bigram 切，并额外保留末字
      （不保留的话「点积」里的「积」单独搜不到）
    - 英文/数字原样保留，unicode61 会处理大小写
    - 标点丢弃
    """
    if not text:
        return ""
    out = []
    for seg in _TOKEN_RE.findall(str(text)):
        if _CJK_RE.match(seg[0]):
            if len(seg) == 1:
                out.append(seg)
            else:
                out.extend(seg[i:i + 2] for i in range(len(seg) - 1))
                out.append(seg[-1])
        else:
            out.append(seg)
    return " ".join(out)


def _fts_query_tokens(q):
    """
    查询用的 token：**只切 bigram，不加末字**。

    为什么和索引侧不一样：
      索引侧加末字是为了让「单字」能被命中。
      查询侧再加末字就变成 "'点积' AND '积'" —— '积' 是冗馀条件，
      只会让结果变少，而且让它和「搜单字」两种情况混在一起。
    """
    if not q:
        return []
    out = []
    for seg in _TOKEN_RE.findall(str(q)):
        if _CJK_RE.match(seg[0]):
            if len(seg) == 1:
                out.append(seg)
            else:
                out.extend(seg[i:i + 2] for i in range(len(seg) - 1))
        else:
            out.append(seg)
    return out


def fts_expr(q):
    """
    把用户输入转成 MATCH 表达式。

      '点积'      -> '"点积"'
      '向量 点积'  -> '"向量" AND "点积"'    多个词都要命中
      '积'        -> '"积"'                 单字直接搜

    返回空串 = 没有有效 token，调用方应退回原来的 LIKE。
    """
    toks = _fts_query_tokens(q)
    seen, uniq = set(), []
    for t in toks:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    if not uniq:
        return ""
    # 双引号包住，避免用户输入的符号被当成 FTS 语法
    return " AND ".join('"%s"' % t.replace('"', "") for t in uniq)


def _fts_ready(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='posts_fts'"
    ).fetchone() is not None


def ensure_fts():
    """
    建 FTS 表并回填现有帖子。幂等：已经有就什么都不做。

    为什么用普通 FTS 表而不是 external content：
      external content 模式下，更新一条就要提供旧值，
      而旧值也得是「预分词后的」形式 —— 做不到（旧文本在 posts 里是原文）。
      所以这里存一份分词后的文本，简单可靠。
      空间代价：索引本身也就比正文大一点，帖子量级下可以接受。
    """
    conn = _connect()
    if _fts_ready(conn):
        return False
    with _write_lock:
        conn.execute(
            """
            CREATE VIRTUAL TABLE posts_fts USING fts5(
                postId UNINDEXED,
                title_t, body_t, tags_t, name_t
            )
            """
        )
        rows = conn.execute(
            "SELECT id, title, body, tags, name FROM posts").fetchall()
        for r in rows:
            _fts_put(conn, r["id"], r["title"], r["body"], r["tags"], r["name"])
        conn.commit()
    print("   [db] posts_fts 建好，回填 %d 条" % len(rows), flush=True)
    return True


def _fts_put(conn, pid, title, body, tags, name):
    """写入一条索引（先删旧的，保证不重复）"""
    if not _fts_ready(conn):
        return
    conn.execute("DELETE FROM posts_fts WHERE postId=?", (pid,))
    conn.execute(
        "INSERT INTO posts_fts (postId, title_t, body_t, tags_t, name_t) "
        "VALUES (?,?,?,?,?)",
        (pid,
         fts_tokenize(title),
         fts_tokenize(body),
         fts_tokenize(tags),
         fts_tokenize(name)))


def _fts_del(conn, pid):
    if not _fts_ready(conn):
        return
    conn.execute("DELETE FROM posts_fts WHERE postId=?", (pid,))


def post_revision_snapshot(conn, pid, uid=None):
    """把帖子的当前可读版本追加为 revision。只追加内容变化，不重复记空操作。"""
    row = conn.execute(
        "SELECT id, uid, title, body, category, tags, files FROM posts WHERE id=?", (pid,)
    ).fetchone()
    if not row:
        return None
    latest = conn.execute(
        "SELECT title, body, category, tags, files, version FROM post_revisions "
        "WHERE postId=? ORDER BY version DESC LIMIT 1", (pid,)
    ).fetchone()
    current = (row["title"], row["body"], row["category"], row["tags"] or "[]", row["files"] or "[]")
    if latest and tuple(latest[k] for k in ("title", "body", "category", "tags", "files")) == current:
        return int(latest["version"])
    version = int(latest["version"]) + 1 if latest else 1
    conn.execute(
        "INSERT INTO post_revisions (postId, version, uid, title, body, category, tags, files, createdAt) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (pid, version, uid or row["uid"], *current, int(time.time() * 1000)))
    return version


def fts_search(q, limit=50):
    """
    FTS 检索，返回 (ok, postId 列表 或 错误)。

    ok=False 时调用方退回 LIKE —— 索引没建好、查询语法炸了，都算。
    """
    expr = fts_expr(q)
    if not expr:
        return False, "空查询"
    conn = _connect()
    if not _fts_ready(conn):
        return False, "索引未建"
    try:
        rows = conn.execute(
            "SELECT postId FROM posts_fts WHERE posts_fts MATCH ? "
            "ORDER BY rank LIMIT ?", (expr, int(limit))).fetchall()
        return True, [r["postId"] for r in rows]
    except sqlite3.Error as e:
        return False, "查询失败：%s" % e


def fts_rebuild():
    """重建整个索引（改分词规则后用）"""
    conn = _connect()
    with _write_lock:
        conn.execute("DROP TABLE IF EXISTS posts_fts")
    return ensure_fts()


def insert_post(p):
    init()
    with _write_lock:
        conn = _connect()
        conn.execute(
            "INSERT INTO posts (%s) VALUES (%s)" % (
                ",".join(POST_FIELDS), ",".join("?" * len(POST_FIELDS))),
            tuple(_field_value(p, f) for f in POST_FIELDS))
    # 同步 FTS 索引。
    # 不用触发器是因为触发器只能写 SQL，调不到 fts_tokenize。
    with _write_lock:
        _c = _connect()
        _fts_put(_c, p["id"], p.get("title", ""), p.get("body", ""),
                 p.get("tags", ""), p.get("name", ""))
        post_revision_snapshot(_c, p["id"], p.get("uid"))
        _c.commit()


def get_post(pid):
    init()
    row = _connect().execute("SELECT * FROM posts WHERE id=?", (pid,)).fetchone()
    return _row_to_post(row) if row else None


def update_post_row(pid, fields):
    """按字段增量更新，没传的字段不动"""
    if not fields:
        return
    init()
    cols = [f for f in fields if f in POST_FIELDS and f != "id"]
    if not cols:
        return
    vals = []
    for f in cols:
        v = fields[f]
        vals.append(_dumps(v) if f in JSON_FIELDS else
                    (1 if v else 0) if f in BOOL_FIELDS else v)
    vals.append(pid)
    with _write_lock:
        _connect().execute(
            "UPDATE posts SET %s WHERE id=?" % ",".join("%s=?" % c for c in cols),
            tuple(vals))
    # 改了正文/标题/标签就要重建这条索引
    with _write_lock:
        _c = _connect()
        row = _c.execute(
            "SELECT title, body, tags, name FROM posts WHERE id=?", (pid,)
        ).fetchone()
        if row:
            _fts_put(_c, pid, row["title"], row["body"], row["tags"], row["name"])
            post_revision_snapshot(_c, pid)
            _c.commit()


def delete_post_row(pid):
    init()
    with _write_lock:
        conn = _connect()
        conn.execute("DELETE FROM replies WHERE postId=?", (pid,))
        conn.execute("DELETE FROM collection_items WHERE postId=?", (pid,))
        conn.execute("DELETE FROM posts WHERE id=?", (pid,))


def list_posts(q="", category="", tag="", author="", page=1, size=20, sort="active"):
    """返回 {posts, total, page, pages, size}，列表页用（不带 images/videos 全文）"""
    init()
    # 商店买的置顶到期了要自动失效（懒过期，没有定时任务）
    try:
        expire_pins()
    except Exception:
        pass
    where, args = [], []
    if category and category != "all":
        where.append("category=?")
        args.append(category)
    if author:
        where.append("(uid=? OR lower(name)=?)")
        args += [author, author.lower()]
    if tag:
        # tags 存成 JSON 数组，用 LIKE 粗筛后在 Python 里精筛
        where.append("lower(tags) LIKE ?")
        args.append('%"' + tag.lower() + '"%')
    # ---- 搜索：优先 FTS5，不可用就退回 LIKE
    #
    # 退回的条件：没有有效 token（纯标点）、索引没建、MATCH 语法出错。
    # 退回后行为和以前完全一样，只是慢、没有相关度排序。
    fts_ids = None
    if q:
        ok_fts, res = fts_search(q, limit=2000)
        if ok_fts:
            fts_ids = res
            if not fts_ids:
                # FTS 确认没有命中 —— 不用再 LIKE 一遍。
                # 注意 "0" 是常量条件，不占用占位符，不能往 args 里塞东西。
                where.append("0")
        else:
            where.append("lower(%s) LIKE ?" % SEARCH_COLS)
            args.append("%" + q.lower() + "%")
    if fts_ids:
        where.append("id IN (%s)" % ",".join("?" * len(fts_ids)))
        args.extend(fts_ids)

    w = ("WHERE " + " AND ".join(where)) if where else ""
    if sort == "new":
        order = "ORDER BY createdAt DESC"
    elif sort == "hot":
        order = "ORDER BY (pinned OR pinnedUntil>0) DESC, replyCount DESC, createdAt DESC"
    elif fts_ids is not None:
        # 搜索时按相关度排。FTS 返回的 fts_ids 已经按 rank 排好，
        # 排序在 Python 里做（见下面），SQL 只负责取数据。
        order = "ORDER BY (pinned OR pinnedUntil>0) DESC, lastReplyAt DESC"
    else:
        order = "ORDER BY (pinned OR pinnedUntil>0) DESC, lastReplyAt DESC"

    conn = _connect()
    total = conn.execute("SELECT COUNT(*) FROM posts %s" % w, tuple(args)).fetchone()[0]

    try:
        size = max(1, min(50, int(size)))
    except (TypeError, ValueError):
        size = 20
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    pages = max(1, (total + size - 1) // size)
    page = min(page, pages)
    offset = (page - 1) * size

    rows = conn.execute(
        "SELECT * FROM posts %s %s LIMIT ? OFFSET ?" % (w, order),
        tuple(args + [size, offset])).fetchall()
    items = [_row_to_post(r) for r in rows]

    # 搜索时按 FTS 的 rank 重排（越相关越靠前）。
    # 排序在 Python 里做而不是 SQL：FTS 的 rank 是虚拟表内部的，
    # 拼到 ORDER BY 里要写 CASE，容易出错且不好读。
    # 用户显式选了 sort=new / hot 时尊重用户的选择，不重排。
    if fts_ids and sort not in ("new", "hot"):
        _rank = {pid: i for i, pid in enumerate(fts_ids)}
        _pin = {x["id"]: bool(x.get("pinned")) for x in items}
        items.sort(key=lambda x: (not _pin.get(x["id"]), _rank.get(x["id"], 9999)))

    # tags 精筛（LIKE 只能粗筛，避免 "ai" 命中 "gain"）
    if tag:
        tl = tag.lower()
        items = [p for p in items if tl in [t.lower() for t in p["tags"]]]
        total = len(items)

    return {"posts": items, "total": total, "page": page, "pages": pages, "size": size}


def all_posts():
    """后台用：全部帖子，带正文"""
    init()
    rows = _connect().execute("SELECT * FROM posts ORDER BY createdAt DESC").fetchall()
    return [_row_to_post(r) for r in rows]


# ---------------------------------------------------------------- 留言
def insert_reply(r):
    init()
    cols = ("id", "postId", "uid", "name", "body", "images", "videos", "createdAt")
    with _write_lock:
        _connect().execute(
            "INSERT INTO replies (%s) VALUES (%s)" % (",".join(cols), ",".join("?" * len(cols))),
            tuple(_dumps(r[c]) if c in ("images", "videos") else r[c] for c in cols))


def list_replies(pid):
    init()
    rows = _connect().execute(
        "SELECT * FROM replies WHERE postId=? ORDER BY createdAt ASC", (pid,)).fetchall()
    return [_row_to_reply(r) for r in rows]


def get_reply(rid):
    init()
    row = _connect().execute("SELECT * FROM replies WHERE id=?", (rid,)).fetchone()
    return _row_to_reply(row) if row else None


# ---------------------------------------------------------------- AI 缓存
def ai_cache_get(ckey):
    init()
    row = _connect().execute(
        "SELECT payload, model, createdAt, expiresAt FROM ai_cache WHERE ckey=?",
        (ckey,)).fetchone()
    if not row:
        _cache_bump("miss")
        return None
    # expiresAt = 0 表示永不过期
    exp = int(row["expiresAt"] or 0)
    if exp and exp <= int(time.time() * 1000):
        with _write_lock:
            _connect().execute("DELETE FROM ai_cache WHERE ckey=?", (ckey,))
        _cache_bump("miss")
        return None
    try:
        _cache_bump("hit")
        return {"data": json.loads(row["payload"]),
                "model": row["model"], "at": row["createdAt"]}
    except Exception:
        _cache_bump("miss")
        return None


def ai_cache_put(ckey, tool, post_id, data, model="", ttl_seconds=0):
    """写缓存。ttl_seconds=0 表示永不过期（帖子级缓存，靠内容指纹失效）。
    非 0 时到点自动过期。"""
    init()
    now = int(time.time() * 1000)
    exp = now + int(ttl_seconds) * 1000 if ttl_seconds else 0
    with _write_lock:
        _connect().execute(
            "INSERT INTO ai_cache (ckey, tool, postId, payload, model, createdAt, expiresAt) "
            "VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(ckey) DO UPDATE SET payload=excluded.payload, "
            "model=excluded.model, createdAt=excluded.createdAt, "
            "expiresAt=excluded.expiresAt",
            (ckey, tool, post_id or "", json.dumps(data, ensure_ascii=False),
             model or "", now, exp))


def _cache_bump(kind):
    """记一次缓存命中/未命中（写入 meta 表，后台统计用）。"""
    try:
        with _write_lock:
            conn = _connect()
            row = conn.execute(
                "SELECT v FROM meta WHERE k=?", ("cache_" + kind,)).fetchone()
            n = int(row["v"]) if row else 0
            conn.execute(
                "INSERT INTO meta (k, v) VALUES (?, ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                ("cache_" + kind, str(n + 1)))
    except Exception:
        pass


def ai_cache_hits():
    """返回 (hits, misses)。"""
    init()
    try:
        conn = _connect()
        rows = {r["k"]: r["v"] for r in conn.execute(
            "SELECT k, v FROM meta WHERE k IN ('cache_hit', 'cache_miss')").fetchall()}
        return (int(rows.get("cache_hit") or 0),
                int(rows.get("cache_miss") or 0))
    except Exception:
        return (0, 0)


def ai_cache_drop_post(post_id):
    """帖子内容变了，把它的 AI 缓存全清掉。"""
    init()
    with _write_lock:
        _connect().execute("DELETE FROM ai_cache WHERE postId=?", (post_id,))


def ai_cache_drop_all():
    """清空整个 ai_cache（后台维护用）。"""
    init()
    with _write_lock:
        _connect().execute("DELETE FROM ai_cache")


def ai_cache_table_stats():
    """ai_cache 表的行数 / 最老时间（第一个 ai_cache_stats 已合并到主函数）。"""
    init()
    row = _connect().execute(
        "SELECT COUNT(*) AS n, MIN(createdAt) AS oldest FROM ai_cache").fetchone()
    return {"count": row["n"] if row else 0,
            "oldest": row["oldest"] if row else 0}


def delete_chat_message(mid):
    init()
    with _write_lock:
        _connect().execute("DELETE FROM chat_messages WHERE id=?", (mid,))


def delete_reply_row(rid):
    init()
    with _write_lock:
        _connect().execute("DELETE FROM replies WHERE id=?", (rid,))


def count_replies(pid):
    init()
    return _connect().execute(
        "SELECT COUNT(*) FROM replies WHERE postId=?", (pid,)).fetchone()[0]


def refresh_reply_stats(pid):
    """重算 replyCount / lastReplyAt"""
    init()
    row = _connect().execute(
        "SELECT COUNT(*) AS n, MAX(createdAt) AS last FROM replies WHERE postId=?",
        (pid,)).fetchone()
    n = row["n"] or 0
    last = row["last"]
    with _write_lock:
        conn = _connect()
        if last is not None:
            conn.execute("UPDATE posts SET replyCount=?, lastReplyAt=? WHERE id=?",
                         (n, last, pid))
        else:
            conn.execute(
                "UPDATE posts SET replyCount=0, lastReplyAt=createdAt WHERE id=?", (pid,))


def all_replies_with_post():
    """后台用：所有留言 + 所属帖子标题"""
    init()
    rows = _connect().execute(
        "SELECT r.*, p.title AS postTitle FROM replies r "
        "LEFT JOIN posts p ON p.id = r.postId "
        "ORDER BY r.createdAt DESC").fetchall()
    out = []
    for r in rows:
        d = _row_to_reply(r)
        d["postTitle"] = r["postTitle"] or "（帖子已删除）"
        out.append(d)
    return out


# ---------------------------------------------------------------- AI 摘要缓存
def save_ai_summary(pid, text, model, fingerprint):
    init()
    with _write_lock:
        _connect().execute(
            "UPDATE posts SET aiSummary=?, aiModel=?, aiAt=?, aiFingerprint=? WHERE id=?",
            (text or "", model or "", int(time.time() * 1000), fingerprint or "", pid))


def get_ai_summary(pid, fingerprint):
    '''返回缓存的摘要；指纹不匹配（内容改过）就当没有'''
    init()
    row = _connect().execute(
        "SELECT aiSummary, aiModel, aiAt, aiFingerprint FROM posts WHERE id=?",
        (pid,)).fetchone()
    if not row:
        return None
    if not row["aiSummary"]:
        return None
    if (row["aiFingerprint"] or "") != (fingerprint or ""):
        return None          # 内容变了，旧摘要作废
    return {"text": row["aiSummary"], "model": row["aiModel"], "at": row["aiAt"]}


def clear_ai_summary(pid):
    init()
    with _write_lock:
        _connect().execute(
            "UPDATE posts SET aiSummary='', aiModel='', aiAt=0, aiFingerprint='' WHERE id=?",
            (pid,))


def ai_cache_stats():
    '''缓存命中统计，后台用'''
    init()
    row = _connect().execute(
        "SELECT COUNT(*) AS total, "
        "SUM(CASE WHEN aiSummary != '' THEN 1 ELSE 0 END) AS cached "
        "FROM posts").fetchone()
    total = row["total"] or 0
    cached = row["cached"] or 0
    hits, misses = ai_cache_hits()
    n_all = hits + misses
    rate = round(100.0 * hits / n_all, 1) if n_all else 0.0
    row2 = _connect().execute(
        "SELECT COUNT(*) AS n, MIN(createdAt) AS oldest FROM ai_cache").fetchone()
    return {"total": total, "cached": cached, "missing": total - cached,
            "entries": row2["n"] if row2 else 0,
            "oldest": row2["oldest"] if row2 else 0,
            "hits": hits, "misses": misses, "hit_rate": rate}


# ---------------------------------------------------------------- AI 助手会话
def create_session(sid, uid, title=""):
    init()
    now = int(time.time() * 1000)
    with _write_lock:
        _connect().execute(
            "INSERT INTO chat_sessions (id, uid, title, createdAt, updatedAt, msgCount) "
            "VALUES (?,?,?,?,?,0)", (sid, uid, title or "", now, now))


def get_session(sid, uid=None):
    init()
    if uid:
        row = _connect().execute(
            "SELECT * FROM chat_sessions WHERE id=? AND uid=?", (sid, uid)).fetchone()
    else:
        row = _connect().execute(
            "SELECT * FROM chat_sessions WHERE id=?", (sid,)).fetchone()
    return dict(row) if row else None


def list_sessions(uid, limit=30):
    init()
    rows = _connect().execute(
        "SELECT * FROM chat_sessions WHERE uid=? ORDER BY updatedAt DESC LIMIT ?",
        (uid, limit)).fetchall()
    return [dict(r) for r in rows]


def touch_session(sid, title=None):
    """更新时间和条数，标题只在第一次有消息时写"""
    init()
    now = int(time.time() * 1000)
    with _write_lock:
        conn = _connect()
        if title:
            conn.execute(
                "UPDATE chat_sessions SET updatedAt=?, title=?, "
                "msgCount=(SELECT COUNT(*) FROM chat_messages WHERE sessionId=?) WHERE id=?",
                (now, title, sid, sid))
        else:
            conn.execute(
                "UPDATE chat_sessions SET updatedAt=?, "
                "msgCount=(SELECT COUNT(*) FROM chat_messages WHERE sessionId=?) WHERE id=?",
                (now, sid, sid))


def delete_chat_upload_registry(uid):
    init()
    with _write_lock:
        _connect().execute("DELETE FROM chat_upload_registry WHERE uid=?", (uid,))


def delete_session(sid, uid=None):
    init()
    with _write_lock:
        conn = _connect()
        if uid:
            row = conn.execute(
                "SELECT id FROM chat_sessions WHERE id=? AND uid=?", (sid, uid)).fetchone()
            if not row:
                return False
        conn.execute("DELETE FROM chat_messages WHERE sessionId=?", (sid,))
        conn.execute("DELETE FROM chat_sessions WHERE id=?", (sid,))
    return True


def insert_chat_message(mid, sid, role, content, attachments=None):
    """seq 在会话内自增。时间戳同毫秒会重复，顺序必须靠 seq。"""
    init()
    atts = []
    for a in (attachments or []):
        if isinstance(a, dict) and a.get("name"):
            atts.append({"name": str(a.get("name", ""))[:80],
                         "orig": str(a.get("orig") or "附件")[:120],
                         "ext": str(a.get("ext") or "")[:12],
                         "size": int(a.get("size") or 0),
                         "sizeText": str(a.get("sizeText") or "")[:24]})
    with _write_lock:
        conn = _connect()
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM chat_messages WHERE sessionId=?",
            (sid,)).fetchone()
        conn.execute(
            "INSERT INTO chat_messages (id, sessionId, role, content, createdAt, seq, attachments) "
            "VALUES (?,?,?,?,?,?,?)",
            (mid, sid, role, content, int(time.time() * 1000), row["n"] if row else 1,
             json.dumps(atts[:3], ensure_ascii=False)))


def list_chat_messages(sid, limit=None):
    """按时间正序返回，给模型的历史只取最近 limit 条"""
    init()
    if limit:
        rows = _connect().execute(
            "SELECT * FROM chat_messages WHERE sessionId=? "
            "ORDER BY seq DESC LIMIT ?", (sid, limit)).fetchall()
        rows = list(reversed(rows))
    else:
        rows = _connect().execute(
            "SELECT * FROM chat_messages WHERE sessionId=? ORDER BY seq ASC",
            (sid,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            a = json.loads(d.get("attachments") or "[]")
            d["attachments"] = a if isinstance(a, list) else []
        except Exception:
            d["attachments"] = []
        out.append(d)
    return out


# ---------------------------------------------------------------- 统计
def stats():
    init()
    conn = _connect()
    posts = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    replies = conn.execute("SELECT COUNT(*) FROM replies").fetchone()[0]
    authors = conn.execute("SELECT COUNT(DISTINCT uid) FROM posts").fetchone()[0]
    week_ago = int(time.time() * 1000) - 7 * 24 * 3600 * 1000
    active = conn.execute(
        "SELECT COUNT(*) FROM posts WHERE lastReplyAt >= ?", (week_ago,)).fetchone()[0]
    imgs = vids = 0
    for r in conn.execute("SELECT images, videos FROM posts").fetchall():
        imgs += len(_loads(r["images"], []))
        vids += len(_loads(r["videos"], []))
    return {"posts": posts, "replies": replies, "authors": authors,
            "activeWeek": active, "images": imgs, "videos": vids}


def category_counts():
    init()
    rows = _connect().execute(
        "SELECT category, COUNT(*) AS n FROM posts GROUP BY category").fetchall()
    return {r["category"]: r["n"] for r in rows}


def hot_tags(limit=20):
    init()
    counts = {}
    for r in _connect().execute("SELECT tags FROM posts").fetchall():
        for t in _loads(r["tags"], []):
            counts[t] = counts.get(t, 0) + 1
    return sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:limit]


def all_media_names():
    """所有被引用的图片/视频文件名，用于清理孤儿文件"""
    init()
    used = set()
    conn = _connect()
    for row in conn.execute("SELECT images, videos FROM posts").fetchall():
        for k in ("images", "videos"):
            for m in _loads(row[k], []):
                used.add(m.get("name"))
    for row in conn.execute("SELECT images, videos FROM replies").fetchall():
        for k in ("images", "videos"):
            for m in _loads(row[k], []):
                used.add(m.get("name"))
    # AI 对话里上传的文件也存在 uploads/，并且被 message.content/attachments 引用，不能当孤儿删除。
    try:
        for row in conn.execute("SELECT attachments FROM chat_messages").fetchall():
            for m in _loads(row["attachments"], []):
                if isinstance(m, dict) and m.get("name"):
                    used.add(m.get("name"))
    except Exception:
        pass
    used.discard(None)
    return used


# 已知测试账号前缀（和 cleanup_test_data.py 保持一致）
TEST_NAME_PREFIXES = (
    "t_", "p_", "pol_", "n_", "ow_", "img_", "vid_", "key_", "aic_", "gd_",
    "e2e", "own_", "ui_", "sec_", "dbg", "tmx", "ph", "tut_", "hist_",
    "prof_", "shows", "sw", "sz", "sp", "cc", "uit", "uic", "ait_", "fl_",
    "fa", "lg_", "pf_", "md_", "a365", "dy_", "pv_", "st_", "ss_", "nt_",
    "dg_", "ib_", "mt_", "rt_", "fx_", "c101_", "gr_", "op_", "wb_", "wv_",
    "wdbg_", "bl_", "bla", "blb", "ic_", "alice", "bob", "u_test_", "u_aitest",
    "cacheuser", "bm_", "bm2_", "bmr_", "bmr2_", "bmw_", "dbg",
    "soltest", "bms_", "bma_", "soA_", "soB_", "sa_", "sb_",
)


def clear_test_data(extra_prefixes=()):
    """
    只删测试账号发的帖子，**绝不清整表**。

    为什么不能直接用 clear_all()：
      它删整张表。测试拿它当清理，每次跑测试都会抹掉真实用户的帖子。
      这和「按『非站长就删』的白名单删账号」是同一类错误。

    返回删掉的条数。
    """
    conn = _connect()
    prefixes = tuple(TEST_NAME_PREFIXES) + tuple(extra_prefixes)
    rows = conn.execute("SELECT id, uid, name FROM posts").fetchall()
    n = 0
    for r in rows:
        uid = (r["uid"] or "")
        nm = (r["name"] or "")
        hit = (any(uid.startswith(x) for x in prefixes) or
               any(nm.startswith(x) for x in prefixes))
        if not hit:
            continue
        conn.execute("DELETE FROM replies WHERE postId=?", (r["id"],))
        conn.execute("DELETE FROM ai_cache WHERE postId=?", (r["id"],))
        conn.execute("DELETE FROM post_concepts WHERE postId=?", (r["id"],))
        conn.execute("DELETE FROM posts WHERE id=?", (r["id"],))
        n += 1
    return n


def clear_all():
    """清空所有表。**只有迁移脚本能用**。

    测试套件禁止调用 —— 它会抹掉真实用户的数据。
    测试请用 clear_test_data()。
    """
    init()
    with _write_lock:
        conn = _connect()
        n_posts = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
        n_replies = conn.execute("SELECT COUNT(*) FROM replies").fetchone()[0]
        conn.execute("DELETE FROM replies")
        conn.execute("DELETE FROM posts")
    return {"posts": n_posts, "replies": n_replies}


# ================================================================ 赞踩
# ---------------------------------------------------------------- 书签


def add_bookmark(uid, postId):
    """
    收藏一篇帖子。返回 (ok, 状态)。

    幂等：已经收藏过就返回 True + "已收藏"，不报错。
    为什么不报错：用户连点两下不该看到红色错误提示。
    """
    if not uid or not postId:
        return False, "参数缺失"
    conn = _connect()
    # 先确认帖子存在 —— 防止收藏一个已删除的帖子（之后列表里出现空条目）
    row = conn.execute("SELECT id FROM posts WHERE id=?", (postId,)).fetchone()
    if not row:
        return False, "帖子不存在"
    try:
        conn.execute(
            "INSERT OR IGNORE INTO bookmarks (uid, postId, createdAt) VALUES (?,?,?)",
            (uid, postId, int(time.time() * 1000)))
        conn.commit()
        return True, "已收藏"
    except sqlite3.Error as e:
        return False, "收藏失败：%s" % e


def remove_bookmark(uid, postId):
    """取消收藏。幂等：没收藏过也返回成功。"""
    if not uid or not postId:
        return False, "参数缺失"
    conn = _connect()
    conn.execute("DELETE FROM bookmarks WHERE uid=? AND postId=?", (uid, postId))
    conn.commit()
    return True, "已取消收藏"


def is_bookmarked(uid, postId):
    """某人是否收藏了某帖"""
    if not uid or not postId:
        return False
    conn = _connect()
    row = conn.execute(
        "SELECT 1 FROM bookmarks WHERE uid=? AND postId=?", (uid, postId)).fetchone()
    return row is not None


def bookmarked_ids(uid):
    """某人收藏的所有帖子 id，用于批量标记按钮状态"""
    if not uid:
        return set()
    conn = _connect()
    rows = conn.execute(
        "SELECT postId FROM bookmarks WHERE uid=?", (uid,)).fetchall()
    return {r["postId"] for r in rows}


def list_bookmarks(uid, limit=50, offset=0):
    """
    某人的收藏列表，按收藏时间倒序。

    返回 [{post..., bookmarkedAt}]。
    用 JOIN 拿帖子信息，已经删掉的帖子自动排除（JOIN 不上）。
    """
    if not uid:
        return []
    conn = _connect()
    rows = conn.execute(
        """
        SELECT p.*, b.createdAt AS bookmarkedAt
          FROM bookmarks b
          JOIN posts p ON p.id = b.postId
         WHERE b.uid = ?
         ORDER BY b.createdAt DESC
         LIMIT ? OFFSET ?
        """, (uid, int(limit), int(offset))).fetchall()
    return [dict(r) for r in rows]


def count_bookmarks(uid):
    """收藏总数（分页用）"""
    if not uid:
        return 0
    conn = _connect()
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM bookmarks WHERE uid=?", (uid,)).fetchone()
    return int(row["n"] or 0)


def vote_reply(replyId, uid, vote):
    """
    给回复投赞成/反对。vote: 1 赞，-1 踩，0 取消。

    返回 (ok, 结果 dict 或错误)。

    规则：
      - 同一个人只能有一个态度，换态度时改 vote，取消时删记录
      - 计数和投票记录在同一个事务里更新，不会出现「记录有但计数没加」

    为什么要单独存投票记录：
      likeCount 字段只是缓存，真正的「谁投过」在这里。
      没有它的话，用户点一下赞就能无限刷新计数。
    """
    if vote not in (1, -1, 0):
        return False, "vote 只能是 1 / -1 / 0"
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT likeCount, dislikeCount FROM replies WHERE id=?",
                           (replyId,)).fetchone()
        if not row:
            conn.execute("ROLLBACK")
            return False, "回复不存在"
        like = int(row["likeCount"] or 0)
        dis = int(row["dislikeCount"] or 0)

        old = conn.execute(
            "SELECT vote FROM reply_votes WHERE replyId=? AND uid=?",
            (replyId, uid)).fetchone()
        old_v = int(old["vote"]) if old else 0

        if old_v == vote:
            # 状态没变，直接返回（幂等）
            conn.execute("COMMIT")
            return True, {"like": like, "dislike": dis, "my": vote}

        # 先撤掉旧票
        if old_v == 1:
            like = max(0, like - 1)
        elif old_v == -1:
            dis = max(0, dis - 1)

        # 再记新票
        if vote == 1:
            like += 1
        elif vote == -1:
            dis += 1

        if vote == 0:
            conn.execute("DELETE FROM reply_votes WHERE replyId=? AND uid=?",
                         (replyId, uid))
        elif old_v == 0:
            conn.execute(
                "INSERT INTO reply_votes (replyId, uid, vote, createdAt) "
                "VALUES (?,?,?,?)", (replyId, uid, vote, int(time.time())))
        else:
            conn.execute(
                "UPDATE reply_votes SET vote=?, createdAt=? "
                "WHERE replyId=? AND uid=?",
                (vote, int(time.time()), replyId, uid))

        conn.execute("UPDATE replies SET likeCount=?, dislikeCount=? WHERE id=?",
                     (like, dis, replyId))
        conn.execute("COMMIT")
        return True, {"like": like, "dislike": dis, "my": vote}
    except Exception as e:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return False, "投票失败：%s" % str(e)[:80]


def votes_for(uid, reply_ids):
    """一次取出一批回复里，这个用户投过什么。返回 {replyId: vote}。"""
    if not uid or not reply_ids:
        return {}
    conn = _connect()
    qs = ",".join("?" * len(reply_ids))
    rows = conn.execute(
        "SELECT replyId, vote FROM reply_votes WHERE uid=? AND replyId IN (%s)" % qs,
        (uid,) + tuple(reply_ids)).fetchall()
    return {r["replyId"]: int(r["vote"]) for r in rows}


# ================================================================ 通知
def add_notification(uid, ntype, fromUid="", fromName="", postId="",
                     postTitle="", replyId="", text="", link=""):
    """写一条通知。返回 id。uid 为空或等于自己时不写（不给自己发通知）。"""
    if not uid:
        return ""
    if fromUid and fromUid == uid:
        return ""       # 自己 @ 自己、自己赞自己，不发通知
    conn = _connect()
    nid = "n_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO notifications (id, uid, type, fromUid, fromName, postId, "
        "postTitle, replyId, text, link, readAt, createdAt) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,0,?)",
        (nid, uid, ntype, fromUid, fromName, postId, postTitle, replyId,
         text, link, int(time.time())))
    return nid


def list_notifications(uid, limit=50, only_unread=False):
    conn = _connect()
    sql = "SELECT * FROM notifications WHERE uid=?"
    if only_unread:
        sql += " AND readAt=0"
    sql += " ORDER BY createdAt DESC LIMIT ?"
    rows = conn.execute(sql, (uid, max(1, min(int(limit), 200)))).fetchall()
    return [dict(r) for r in rows]


def unread_count(uid):
    if not uid:
        return 0
    conn = _connect()
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM notifications WHERE uid=? AND readAt=0",
        (uid,)).fetchone()
    return int(row["n"] or 0)


def mark_read(uid, ids=None):
    """
    标记已读。ids 为空就全部已读。
    返回实际标记的条数。
    """
    conn = _connect()
    now = int(time.time())
    if not ids:
        cur = conn.execute(
            "UPDATE notifications SET readAt=? WHERE uid=? AND readAt=0",
            (now, uid))
        return cur.rowcount
    qs = ",".join("?" * len(ids))
    cur = conn.execute(
        "UPDATE notifications SET readAt=? WHERE uid=? AND readAt=0 AND id IN (%s)" % qs,
        (now, uid) + tuple(ids))
    return cur.rowcount


def delete_notification(uid, nid):
    conn = _connect()
    cur = conn.execute("DELETE FROM notifications WHERE uid=? AND id=?", (uid, nid))
    return cur.rowcount > 0


def clear_notifications(uid):
    conn = _connect()
    cur = conn.execute("DELETE FROM notifications WHERE uid=?", (uid,))
    return cur.rowcount


# ================================================================ 积分
# 余额存在 users 表外，用一个专门的表更干净：
# users.json 是账号文件，积分是业务数据，放一起会让账号文件越来越大。
def _ensure_balance_table(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS balances ("
        "  uid TEXT PRIMARY KEY,"
        "  points INTEGER NOT NULL DEFAULT 0,"
        "  updatedAt INTEGER NOT NULL DEFAULT 0)")


def balance(uid):
    if not uid:
        return 0
    conn = _connect()
    _ensure_balance_table(conn)
    row = conn.execute("SELECT points FROM balances WHERE uid=?", (uid,)).fetchone()
    return int(row["points"]) if row else 0


# ---------------------------------------------------------------- 成就徽章
#
# 规则写在 Python 里而不是数据表：
#   每条规则要查不同的表、算不同的聚合，纯数据表达不了。
#   badge_definitions 作为「目录」存在下面的 BADGE_DEFS 里，
#   前端也是从这里拿清单（名称、图标、描述）。

BADGE_DEFS = [
    {"id": "first_post", "icon": "✍️", "name": "初次落笔",
     "desc": "发布第一个帖子"},
    {"id": "posts_10", "icon": "📚", "name": "笔耕不辍",
     "desc": "累计发帖 10 篇"},
    {"id": "posts_50", "icon": "📖", "name": "著作等身",
     "desc": "累计发帖 50 篇"},
    {"id": "replies_20", "icon": "💬", "name": "热心肠",
     "desc": "累计留言 20 条"},
    {"id": "checkin_7", "icon": "🔥", "name": "七日不断",
     "desc": "连续签到 7 天"},
    {"id": "checkin_30", "icon": "🏅", "name": "月度全勤",
     "desc": "连续签到 30 天"},
    {"id": "accepted_1", "icon": "✅", "name": "第一个采纳",
     "desc": "回答被采纳 1 次"},
    {"id": "accepted_10", "icon": "🎯", "name": "问题终结者",
     "desc": "回答被采纳 10 次"},
    {"id": "focus_10", "icon": "🍅", "name": "专注新手",
     "desc": "累计完成 10 个番茄"},
    {"id": "focus_50", "icon": "⏱️", "name": "心流状态",
     "desc": "累计完成 50 个番茄"},
    {"id": "flash_20", "icon": "🧠", "name": "记忆术士",
     "desc": "错题本收录 20 张卡"},
    {"id": "solved_5", "icon": "💡", "name": "解惑达人",
     "desc": "提出的 5 个问题被解决"},
]

_BADGE_MAP = {d["id"]: d for d in BADGE_DEFS}


def badge_catalog():
    """全部徽章定义（给前端渲染）"""
    return [dict(d) for d in BADGE_DEFS]


def badges_of(uid):
    """某用户持有的徽章 id 集合"""
    if not uid:
        return set()
    conn = _connect()
    rows = conn.execute("SELECT badgeId FROM badges WHERE uid=?", (uid,)).fetchall()
    return {r["badgeId"] for r in rows}


def badge_progress(uid):
    """
    返回每枚徽章的状态：[{...定义, earned: bool, earnedAt: int}]

    前端要显示「未获得」的徽章（灰色），所以不能只返回已获得的。
    """
    have = badges_of(uid)
    conn = _connect()
    stamps = {}
    if uid:
        for r in conn.execute("SELECT badgeId, earnedAt FROM badges WHERE uid=?",
                              (uid,)).fetchall():
            stamps[r["badgeId"]] = int(r["earnedAt"] or 0)
    out = []
    for d in BADGE_DEFS:
        item = dict(d)
        item["earned"] = d["id"] in have
        item["earnedAt"] = stamps.get(d["id"], 0)
        out.append(item)
    return out


def _badge_counts(conn, uid):
    """一次性把需要的统计数字算出来，避免每条规则各查一遍"""
    one = lambda sql, args=(): conn.execute(sql, args).fetchone()[0]
    return {
        "posts": one("SELECT COUNT(*) FROM posts WHERE uid=?", (uid,)),
        "replies": one("SELECT COUNT(*) FROM replies WHERE uid=?", (uid,)),
        "accepted": one(
            "SELECT COUNT(*) FROM replies r JOIN posts p ON p.id=r.postId "
            "WHERE r.uid=? AND p.acceptedReplyId=r.id", (uid,)),
        "solved": one(
            "SELECT COUNT(*) FROM posts WHERE uid=? AND acceptedReplyId<>''",
            (uid,)),
        "streak": one(
            "SELECT MAX(streak) FROM checkins WHERE uid=?", (uid,)) or 0,
        "focus": one(
            "SELECT COUNT(*) FROM focus_sessions WHERE uid=? AND done=1",
            (uid,)),
        "flash": one("SELECT COUNT(*) FROM flashcards WHERE uid=?", (uid,)),
    }


def check_badges(uid):
    """
    检查并发放满足条件的徽章。返回新拿到的徽章 id 列表。

    设计成幂等：已经有的跳过，重复调用不会重复发。
    """
    if not uid:
        return []
    conn = _connect()
    have = badges_of(uid)
    c = _badge_counts(conn, uid)
    rules = {
        "first_post": c["posts"] >= 1,
        "posts_10": c["posts"] >= 10,
        "posts_50": c["posts"] >= 50,
        "replies_20": c["replies"] >= 20,
        "checkin_7": int(c["streak"]) >= 7,
        "checkin_30": int(c["streak"]) >= 30,
        "accepted_1": int(c["accepted"]) >= 1,
        "accepted_10": int(c["accepted"]) >= 10,
        "focus_10": int(c["focus"]) >= 10,
        "focus_50": int(c["focus"]) >= 50,
        "flash_20": int(c["flash"]) >= 20,
        "solved_5": int(c["solved"]) >= 5,
    }
    now = int(time.time() * 1000)
    new = []
    for bid, ok in rules.items():
        if ok and bid not in have:
            conn.execute(
                "INSERT OR IGNORE INTO badges (uid, badgeId, earnedAt) VALUES (?,?,?)",
                (uid, bid, now))
            new.append(bid)
    if new:
        conn.commit()
    return new


def badge_index(uid):
    """
    给「头像旁展示」用的：最近拿到的 3 枚徽章。
    返回 [{id, icon, name}]
    """
    if not uid:
        return []
    conn = _connect()
    rows = conn.execute(
        "SELECT badgeId, earnedAt FROM badges WHERE uid=? "
        "ORDER BY earnedAt DESC LIMIT 3", (uid,)).fetchall()
    out = []
    for r in rows:
        d = _BADGE_MAP.get(r["badgeId"])
        if d:
            out.append({"id": d["id"], "icon": d["icon"], "name": d["name"]})
    return out


# ---------------------------------------------------------------- 积分商店
#
# 商品定义写在 Python 里（和徽章一样）：每件商品的效果要调不同的函数，
# 纯数据表达不了。
#
# 库存类型 kind：
#   consumable  一次性，买了就用（用掉才扣库存）
#   permanent   永久，限购 1 次
#   daily       每天限购 N 次

SHOP_ITEMS = [
    {
        "id": "pin",
        "icon": "📌",
        "name": "置顶一天",
        "desc": "把自己的一个帖子在列表里置顶 24 小时，提问更容易被看到",
        "price": 120,
        "kind": "consumable",
        "max_per_day": 1,
        # 置顶是高频需求，但不该被刷屏：一天只能买一次
    },
    {
        "id": "glow",
        "icon": "✨",
        "name": "标题发光",
        "desc": "帖子标题带上流光效果，持续 7 天",
        "price": 80,
        "kind": "consumable",
        "max_per_day": 2,
    },
    # 「改名卡」没上架：本项目的改名本来就不限次数、没有冷却，
    # 这件商品找不到一个真实的作用。
    # 卖一件什么也不做的商品比不卖更糟 —— 用户会觉得自己被坑了。
    # 如果以后真的加了改名冷却，再把它加回来。
    {
        "id": "undo_dislike",
        "icon": "🩹",
        "name": "撤销踩",
        "desc": "把收到的一个踩改成赞（手滑的补救机会）",
        "price": 40,
        "kind": "consumable",
        "max_per_day": 3,
    },
    {
        "id": "checkin_x2",
        "icon": "🍀",
        "name": "明日双倍签到",
        "desc": "下一次签到积分翻倍",
        "price": 30,
        "kind": "consumable",
        "max_per_day": 1,
    },
    {
        "id": "badge_curator",
        "icon": "🗂️",
        "name": "收藏家徽章",
        "desc": "限定徽章，商店专属，永久保留",
        "price": 400,
        "kind": "permanent",
    },
    {
        "id": "badge_patron",
        "icon": "👑",
        "name": "赞助者徽章",
        "desc": "限定徽章，证明你养过这个论坛",
        "price": 1200,
        "kind": "permanent",
    },
]

_SHOP_MAP = {i["id"]: i for i in SHOP_ITEMS}

# 买了但还没用掉的实物（改名卡、置顶券、撤销券）
# 存成一张表，key 是 uid + itemId，value 是剩余次数
_SHOP_PURCHASES_TABLE = """
CREATE TABLE IF NOT EXISTS shop_purchases (
    uid      TEXT NOT NULL,
    itemId   TEXT NOT NULL,
    remaining INTEGER NOT NULL DEFAULT 0,
    createdAt INTEGER NOT NULL DEFAULT 0,
    updatedAt INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, itemId)
);
"""


def _ensure_shop_tables(conn):
    conn.executescript(_SHOP_PURCHASES_TABLE)


def shop_catalog(uid=None):
    """
    商品清单 + 用户已购买数量。价格、库存状态都算好，前端直接渲染。
    """
    conn = _connect()
    _ensure_shop_tables(conn)
    owned = {}
    today_cnt = {}
    if uid:
        for r in conn.execute(
                "SELECT itemId, remaining FROM shop_purchases WHERE uid=?", (uid,)).fetchall():
            owned[r["itemId"]] = int(r["remaining"] or 0)
        today = time.strftime("%Y-%m-%d")
        for r in conn.execute(
                "SELECT note, COUNT(*) AS n FROM points_ledger "
                "WHERE uid=? AND reason='shop' AND note LIKE ? GROUP BY note",
                (uid, today + "%")).fetchall():
            # note 格式：2026-12-06|itemId
            try:
                _d, iid = (r["note"] or "").split("|", 1)
                today_cnt[iid] = int(r["n"])
            except ValueError:
                pass

    out = []
    for it in SHOP_ITEMS:
        item = dict(it)
        item["owned"] = owned.get(it["id"], 0)
        cap = it.get("max_per_day") or 0
        item["boughtToday"] = today_cnt.get(it["id"], 0)
        item["soldOut"] = bool(cap and item["boughtToday"] >= cap)
        # permanent 且已拥有 -> 不能再买
        if it["kind"] == "permanent" and item["owned"] > 0:
            item["soldOut"] = True
        out.append(item)
    return out


# 站长判定钩子。
#
# 不在这里 import accounts 的原因：
#   db.py 是被 accounts.py 依赖的底层模块，反向 import 会成环。
#   serve.py 启动时调 set_owner_resolver() 把实现装进来。
_owner_resolver = None


def set_owner_resolver(fn):
    """注入「判断这个 uid 是不是站长」的函数。fn(uid) -> bool"""
    global _owner_resolver
    _owner_resolver = fn


def is_owner_uid(uid):
    if not uid or not _owner_resolver:
        return False
    try:
        return bool(_owner_resolver(uid))
    except Exception:
        return False


def shop_buy(uid, itemId):
    """
    买一件。返回 (ok, 结果 或 错误)。

    扣分和发货必须在同一个事务里 —— 否则扣了分没发货，用户会炸。
    用 BEGIN IMMEDIATE 直接拿写锁，避免两个人同时买到最后一件。

    站长（owner）买东西不扣分，但**仍然记流水** ——
    每日限购是数今天的流水实现的，不记的话置顶/发光会变成无限次，
    列表会被自己刷满。免费不等于不限量。
    """
    if not uid:
        return False, "缺少用户"
    it = _SHOP_MAP.get(itemId)
    if not it:
        return False, "没有这件商品"
    free = is_owner_uid(uid)

    conn = _connect()
    _ensure_shop_tables(conn)
    _ensure_balance_table(conn)

    try:
        conn.execute("BEGIN IMMEDIATE")

        # 已拥有永久商品
        if it["kind"] == "permanent":
            row = conn.execute(
                "SELECT remaining FROM shop_purchases WHERE uid=? AND itemId=?",
                (uid, itemId)).fetchone()
            if row:
                conn.execute("ROLLBACK")
                return False, "你已经有了"

        # 每日限购
        cap = it.get("max_per_day") or 0
        if cap:
            today = time.strftime("%Y-%m-%d")
            n = conn.execute(
                "SELECT COUNT(*) AS n FROM points_ledger "
                # 站长的流水带 |free 后缀，所以用 LIKE 前缀匹配
                "WHERE uid=? AND reason='shop' AND note LIKE ?",
                (uid, today + "|" + itemId + "%")).fetchone()["n"]
            if int(n) >= cap:
                conn.execute("ROLLBACK")
                return False, "今天已经买过了（每日限 %d 次）" % cap

        # 余额检查 + 扣分。
        # 站长免单：跳过检查和扣减，余额原样不动。
        row = conn.execute("SELECT points FROM balances WHERE uid=?", (uid,)).fetchone()
        cur = int(row["points"]) if row else 0
        price = int(it["price"])
        now = int(time.time())
        nowms = int(time.time() * 1000)
        today = time.strftime("%Y-%m-%d")

        if free:
            nxt = cur            # 站长：余额不变
            delta = 0
            note = today + "|" + itemId + "|free"
        else:
            if cur < price:
                conn.execute("ROLLBACK")
                return False, "积分不够（还差 %d）" % (price - cur)
            nxt = cur - price
            delta = -price
            note = today + "|" + itemId
            if row:
                conn.execute("UPDATE balances SET points=?, updatedAt=? WHERE uid=?",
                             (nxt, now, uid))
            else:
                conn.execute(
                    "INSERT INTO balances (uid, points, updatedAt) VALUES (?,?,?)",
                    (uid, nxt, now))

        # 注意 points_ledger 有 7 个必填字段（id / uid / delta / reason /
        # note / balance / createdAt），少一个就 NOT NULL 失败。
        # 特别是 balance：要写「变动后的余额」，不是变动量。
        conn.execute(
            "INSERT INTO points_ledger "
            "(id, uid, delta, reason, note, balance, createdAt) "
            "VALUES (?,?,?,?,?,?,?)",
            ("pl_" + secrets.token_hex(8), uid, delta, "shop",
             note, nxt, now))

        # 发货
        effect = {}
        if it["kind"] == "permanent":
            conn.execute(
                "INSERT OR REPLACE INTO shop_purchases "
                "(uid, itemId, remaining, createdAt, updatedAt) VALUES (?,?,1,?,?)",
                (uid, itemId, nowms, nowms))
            effect = {"type": "badge", "badgeId": itemId}
        else:
            conn.execute(
                "INSERT INTO shop_purchases (uid, itemId, remaining, createdAt, updatedAt) "
                "VALUES (?,?,1,?,?) "
                "ON CONFLICT(uid, itemId) DO UPDATE SET "
                "remaining = remaining + 1, updatedAt = excluded.updatedAt",
                (uid, itemId, nowms, nowms))
            effect = {"type": "token", "itemId": itemId}

        conn.execute("COMMIT")
        return True, {"balance": nxt, "effect": effect, "item": it["name"],
                      "free": free}
    except Exception as e:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return False, "购买失败：%s" % str(e)[:80]


def shop_owned(uid):
    """用户手里还没用掉的券"""
    if not uid:
        return {}
    conn = _connect()
    _ensure_shop_tables(conn)
    rows = conn.execute(
        "SELECT itemId, remaining FROM shop_purchases WHERE uid=? AND remaining>0",
        (uid,)).fetchall()
    return {r["itemId"]: int(r["remaining"] or 0) for r in rows}


def shop_consume(uid, itemId):
    """
    用掉一张券。返回 (ok, 错误或 None)。

    注意：这只是把券扣掉，**具体效果由调用方执行**
    （置顶要改 posts、改名要改 users），因为效果都依赖别的模块。
    """
    if not uid:
        return False, "缺少用户"
    conn = _connect()
    _ensure_shop_tables(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT remaining FROM shop_purchases WHERE uid=? AND itemId=?",
            (uid, itemId)).fetchone()
        if not row or int(row["remaining"] or 0) <= 0:
            conn.execute("ROLLBACK")
            return False, "没有可用的「%s」" % (_SHOP_MAP.get(itemId, {}).get("name", itemId))
        left = int(row["remaining"]) - 1
        conn.execute(
            "UPDATE shop_purchases SET remaining=?, updatedAt=? WHERE uid=? AND itemId=?",
            (left, int(time.time() * 1000), uid, itemId))
        conn.execute("COMMIT")
        return True, None
    except Exception as e:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return False, str(e)[:80]


# ---------------------------------------------------------------- 艾宾浩斯：单词 & 课文
#
# 两种卡共用 db.sm2，只是承载的字段不同。
# 所有写操作都走 _ebbinghaus_review 这一个出口 ——
# 三处复制粘贴打分逻辑，早晚会有一处忘了记 review_logs。

WORD_MAX = 8000
TEXT_MAX = 500


def _log_review(conn, uid, kind, card_id, quality, correct, interval):
    conn.execute(
        "INSERT INTO review_logs (id, uid, kind, cardId, quality, correct, "
        "interval, createdAt) VALUES (?,?,?,?,?,?,?,?)",
        ("rl_" + secrets.token_hex(8), uid, kind, card_id, int(quality),
         1 if correct else 0, int(interval), int(time.time() * 1000)))


def word_add(uid, word, meaning, phonetic="", pos="", example="", book=""):
    """加一个单词。同一个词书里同名单词不重复加。返回 (ok, 卡 或 错误)。"""
    w = (word or "").strip()
    m = (meaning or "").strip()
    if not uid:
        return False, "缺少用户"
    if not w:
        return False, "单词不能为空"
    if not m:
        return False, "释义不能为空"
    if len(w) > 80:
        return False, "单词太长"
    book = (book or "").strip()[:40]

    conn = _connect()
    n = conn.execute("SELECT COUNT(*) AS n FROM word_cards WHERE uid=?",
                     (uid,)).fetchone()["n"]
    if int(n) >= WORD_MAX:
        return False, "单词卡太多了（上限 %d）" % WORD_MAX

    dup = conn.execute(
        "SELECT id FROM word_cards WHERE uid=? AND book=? AND word=?",
        (uid, book, w)).fetchone()
    if dup:
        return True, {"id": dup["id"], "duplicate": True}

    now = int(time.time() * 1000)
    cid = "w_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO word_cards (id, uid, word, phonetic, pos, meaning, example, "
        "book, next_review_at, createdAt) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (cid, uid, w, (phonetic or "").strip()[:80], (pos or "").strip()[:20],
         m[:500], (example or "").strip()[:500], book, now, now))
    conn.commit()
    return True, {"id": cid}


def word_bulk_add(uid, lines, book=""):
    """
    批量导入。每行格式：
        单词 | 释义
        单词 | 释义 | 音标 | 词性 | 例句
    用竖线分隔（不用逗号，例句里常有逗号）。
    返回 (成功数, 跳过数, 错误列表)。
    """
    added = skipped = 0
    errors = []
    for raw in (lines or "").split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [x.strip() for x in line.split("|")]
        if len(parts) < 2:
            errors.append("格式不对：" + line[:30])
            continue
        w, m = parts[0], parts[1]
        phon = parts[2] if len(parts) > 2 else ""
        pos = parts[3] if len(parts) > 3 else ""
        ex = parts[4] if len(parts) > 4 else ""
        ok, res = word_add(uid, w, m, phon, pos, ex, book)
        if ok:
            if res.get("duplicate"):
                skipped += 1
            else:
                added += 1
        else:
            errors.append("%s：%s" % (w[:20], res))
    return added, skipped, errors


def word_list(uid, due_only=False, limit=100, book=None):
    if not uid:
        return []
    conn = _connect()
    now = int(time.time() * 1000)
    sql = "SELECT * FROM word_cards WHERE uid=?"
    args = [uid]
    if due_only:
        sql += " AND next_review_at<=?"
        args.append(now)
    if book:
        sql += " AND book=?"
        args.append(book)
    sql += " ORDER BY next_review_at ASC LIMIT ?"
    args.append(max(1, min(int(limit), 500)))
    return [dict(r) for r in conn.execute(sql, tuple(args)).fetchall()]


def word_stats(uid):
    if not uid:
        return {"due": 0, "total": 0, "mastered": 0}
    conn = _connect()
    now = int(time.time() * 1000)
    q = lambda sql, a: int(conn.execute(sql, a).fetchone()[0] or 0)
    return {
        "due": q("SELECT COUNT(*) FROM word_cards WHERE uid=? AND next_review_at<=?",
                 (uid, now)),
        "total": q("SELECT COUNT(*) FROM word_cards WHERE uid=?", (uid,)),
        "mastered": q("SELECT COUNT(*) FROM word_cards WHERE uid=? AND interval>=21",
                      (uid,)),
    }


def word_cache_get(key):
    """取单词例句缓存。没有返回 None。"""
    init()
    try:
        row = _connect().execute(
            "SELECT payload, createdAt FROM word_cache WHERE ckey=?",
            (key,)).fetchone()
        if not row:
            return None
        return {"data": json.loads(row["payload"]), "at": row["createdAt"]}
    except Exception:
        return None


def word_cache_put(key, data):
    init()
    with _write_lock:
        _connect().execute(
            "INSERT INTO word_cache (ckey, payload, createdAt) VALUES (?,?,?) "
            "ON CONFLICT(ckey) DO UPDATE SET payload=excluded.payload, "
            "createdAt=excluded.createdAt",
            (key, json.dumps(data, ensure_ascii=False), int(time.time() * 1000)))


def github_cache_get(key):
    init()
    try:
        row = _connect().execute(
            "SELECT payload, createdAt FROM github_cache WHERE ckey=?",
            (key,)).fetchone()
        if not row:
            return None
        return {"data": json.loads(row["payload"]), "at": row["createdAt"]}
    except Exception:
        return None


def github_cache_put(key, data):
    init()
    with _write_lock:
        _connect().execute(
            "INSERT INTO github_cache (ckey, payload, createdAt) VALUES (?,?,?) "
            "ON CONFLICT(ckey) DO UPDATE SET payload=excluded.payload, "
            "createdAt=excluded.createdAt",
            (key, json.dumps(data, ensure_ascii=False), int(time.time() * 1000)))


def text_add(uid, title, body, subject="chinese", grade="", author="", hint=""):
    """加一篇要背的课文。同科目同名不重复。"""
    t = (title or "").strip()
    b = (body or "").strip()
    if not uid:
        return False, "缺少用户"
    if not t:
        return False, "课文标题不能为空"
    if not b:
        return False, "要背的正文不能为空"
    if len(b) > 20000:
        return False, "正文太长（上限 2 万字）"
    subj = "english" if (subject or "").lower().startswith("en") else "chinese"

    conn = _connect()
    n = conn.execute("SELECT COUNT(*) AS n FROM text_cards WHERE uid=?",
                     (uid,)).fetchone()["n"]
    if int(n) >= TEXT_MAX:
        return False, "课文卡太多了（上限 %d）" % TEXT_MAX

    dup = conn.execute(
        "SELECT id FROM text_cards WHERE uid=? AND subject=? AND title=?",
        (uid, subj, t)).fetchone()
    if dup:
        return True, {"id": dup["id"], "duplicate": True}

    now = int(time.time() * 1000)
    cid = "t_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO text_cards (id, uid, subject, grade, title, body, author, "
        "hint, next_review_at, createdAt) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (cid, uid, subj, (grade or "").strip()[:20], t[:120], b,
         (author or "").strip()[:40], (hint or "").strip()[:300], now, now))
    conn.commit()
    return True, {"id": cid}


def text_list(uid, due_only=False, limit=50, subject=None):
    if not uid:
        return []
    conn = _connect()
    now = int(time.time() * 1000)
    sql = "SELECT * FROM text_cards WHERE uid=?"
    args = [uid]
    if due_only:
        sql += " AND next_review_at<=?"
        args.append(now)
    if subject:
        sql += " AND subject=?"
        args.append("english" if str(subject).lower().startswith("en") else "chinese")
    sql += " ORDER BY next_review_at ASC LIMIT ?"
    args.append(max(1, min(int(limit), 200)))
    return [dict(r) for r in conn.execute(sql, tuple(args)).fetchall()]


def text_stats(uid):
    if not uid:
        return {"due": 0, "total": 0, "mastered": 0}
    conn = _connect()
    now = int(time.time() * 1000)
    q = lambda sql, a: int(conn.execute(sql, a).fetchone()[0] or 0)
    return {
        "due": q("SELECT COUNT(*) FROM text_cards WHERE uid=? AND next_review_at<=?",
                 (uid, now)),
        "total": q("SELECT COUNT(*) FROM text_cards WHERE uid=?", (uid,)),
        "mastered": q("SELECT COUNT(*) FROM text_cards WHERE uid=? AND interval>=21",
                      (uid,)),
    }


def _ebbinghaus_review(table, kind, uid, cid, quality):
    """
    单词卡 / 课文卡的统一复习入口。

    抽出来是因为两种卡的 sm2 流程一模一样，
    唯一区别是表名。写两份必然有一份忘记记 review_logs。
    """
    if not uid or not cid:
        return False, "参数缺失"
    try:
        q = int(quality)
    except (TypeError, ValueError):
        return False, "quality 要 0-5"
    q = max(0, min(5, q))

    conn = _connect()
    row = conn.execute(
        "SELECT * FROM %s WHERE id=? AND uid=?" % table, (cid, uid)).fetchone()
    if not row:
        return False, "卡片不存在"

    iv, ef, rp, ok_answer = sm2(row["interval"], row["ease_factor"],
                                row["reps"], q)
    now = int(time.time() * 1000)
    nxt = now + iv * 24 * 3600 * 1000
    lapses = int(row["lapses"] or 0) + (0 if ok_answer else 1)

    conn.execute(
        "UPDATE %s SET interval=?, ease_factor=?, reps=?, lapses=?, "
        "next_review_at=?, lastReviewedAt=? WHERE id=?" % table,
        (iv, ef, rp, lapses, nxt, now, cid))
    _log_review(conn, uid, kind, cid, q, ok_answer, iv)
    conn.commit()
    return True, {
        "interval": int(iv), "ease": round(ef, 3), "reps": int(rp),
        "correct": bool(ok_answer), "nextReviewAt": int(nxt), "lapses": lapses,
    }


def word_review(uid, cid, quality):
    return _ebbinghaus_review("word_cards", "word", uid, cid, quality)


def text_review(uid, cid, quality):
    return _ebbinghaus_review("text_cards", "text", uid, cid, quality)


def word_delete(uid, cid):
    conn = _connect()
    conn.execute("DELETE FROM word_cards WHERE id=? AND uid=?", (cid, uid))
    conn.commit()
    return True, {"deleted": True}


def text_delete(uid, cid):
    conn = _connect()
    conn.execute("DELETE FROM text_cards WHERE id=? AND uid=?", (cid, uid))
    conn.commit()
    return True, {"deleted": True}


def memory_overview(uid):
    """
    三种卡片的合并概览 —— 个人主页 / 今日复习用。
    """
    w = word_stats(uid)
    t = text_stats(uid)
    f = flash_stats(uid)
    today_start = int(time.mktime(time.strptime(
        time.strftime("%Y-%m-%d"), "%Y-%m-%d")) * 1000)
    conn = _connect()
    row = conn.execute(
        "SELECT COUNT(*) AS n, SUM(correct) AS ok FROM review_logs "
        "WHERE uid=? AND createdAt>=?", (uid, today_start)).fetchone()
    reviewed_today = int(row["n"] or 0)
    correct_today = int(row["ok"] or 0)
    return {
        "word": w, "text": t, "flash": f,
        "due": w["due"] + t["due"] + f["due"],
        "total": w["total"] + t["total"] + f["total"],
        "reviewedToday": reviewed_today,
        "correctToday": correct_today,
        "accuracy": (round(correct_today * 100.0 / reviewed_today, 1)
                     if reviewed_today else 0),
    }


# ---------------------------------------------------------------- 错题本 / SRS

FLASH_EF_MIN = 1.3      # ease factor 下限
FLASH_MAX_NEW = 500     # 单用户卡片上限，防刷


def sm2(interval, ease, reps, quality):
    """
    SM-2 一步计算。返回 (新 interval(天), 新 ease, 新 reps, 是否算答对)。

    quality: 0-5
      0-2 = 忘了（重置）
      3   = 勉强想起来（间隔几乎不涨）
      4   = 想起来了（正常）
      5   = 秒答（加速）
    """
    q = max(0, min(5, int(quality)))
    ef = float(ease or 2.5)
    iv = max(0, int(interval or 0))
    rp = max(0, int(reps or 0))

    # EF 更新（SM-2 原公式）
    ef = ef + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    if ef < FLASH_EF_MIN:
        ef = FLASH_EF_MIN

    if q < 3:
        # 答错：重新开始，明天再见
        return 1, ef, 0, False

    if rp == 0:
        ni = 1
    elif rp == 1:
        ni = 6
    else:
        ni = int(round(iv * ef)) if iv else 6
        if ni < 1:
            ni = 1
    return ni, ef, rp + 1, True


def flash_add(uid, question, answer, postId="", variant_of=""):
    """录一张卡。返回 (ok, 卡 dict 或错误)。"""
    q = (question or "").strip()
    a = (answer or "").strip()
    if not uid:
        return False, "缺少用户"
    if not q:
        return False, "题目不能为空"
    if not a:
        return False, "答案不能为空"
    if len(q) > 1000 or len(a) > 2000:
        q, a = q[:1000], a[:2000]

    conn = _connect()
    n = conn.execute(
        "SELECT COUNT(*) AS n FROM flashcards WHERE uid=?", (uid,)).fetchone()["n"]
    if int(n) >= FLASH_MAX_NEW:
        return False, "卡片太多了（上限 %d 张）" % FLASH_MAX_NEW

    # 同一帖子同一题目不重复录
    if postId:
        dup = conn.execute(
            "SELECT id FROM flashcards WHERE uid=? AND sourcePostId=? AND question=?",
            (uid, postId, q)).fetchone()
        if dup:
            return True, {"id": dup["id"], "question": q, "answer": a,
                          "duplicate": True}

    now = int(time.time() * 1000)
    cid = "c_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO flashcards (id, uid, question, answer, sourcePostId, variant_of, "
        "next_review_at, interval, ease_factor, reps, lapses, createdAt) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (cid, uid, q, a, postId or "", variant_of or "", now, 0, 2.5, 0, 0, now))
    conn.commit()
    return True, {"id": cid, "question": q, "answer": a}


# ---------------------------------------------------------------- 变式题
def quiz_bank_add(uid, source_id, question, options, answer, explain=""):
    """往题库里存一道变式题。返回 (ok, 题 或 错误)。"""
    if not uid or not source_id:
        return False, "缺少参数"
    q = (question or "").strip()
    if not q:
        return False, "题干不能为空"
    try:
        ans = int(answer)
    except (TypeError, ValueError):
        ans = 0
    opts = options if isinstance(options, list) else []
    if len(opts) < 2:
        return False, "选项至少 2 个"
    qid = "v_" + secrets.token_hex(8)
    now = int(time.time() * 1000)
    with _write_lock:
        _connect().execute(
            "INSERT INTO quiz_bank (id, uid, source_id, question, options, "
            "answer, explain, createdAt) VALUES (?,?,?,?,?,?,?,?)",
            (qid, uid, source_id, q[:500],
             json.dumps([str(o)[:200] for o in opts], ensure_ascii=False),
             ans, (explain or "")[:600], now))
    return True, {"id": qid, "question": q, "options": opts,
                  "answer": ans, "explain": explain or ""}


def quiz_bank_get(uid, source_id):
    """查这道错题是否已生成过变式题。没有返回 None。"""
    if not uid or not source_id:
        return None
    try:
        conn = _connect()
        row = conn.execute(
            "SELECT * FROM quiz_bank WHERE uid=? AND source_id=?",
            (uid, source_id)).fetchone()
        if not row:
            return None
        return {"id": row["id"], "question": row["question"],
                "options": json.loads(row["options"] or "[]"),
                "answer": row["answer"], "explain": row["explain"] or ""}
    except Exception:
        return None


def quiz_bank_list(uid, limit=50):
    if not uid:
        return []
    try:
        rows = _connect().execute(
            "SELECT * FROM quiz_bank WHERE uid=? ORDER BY createdAt DESC LIMIT ?",
            (uid, int(limit))).fetchall()
        out = []
        for r in rows:
            out.append({"id": r["id"], "source_id": r["source_id"],
                        "question": r["question"],
                        "options": json.loads(r["options"] or "[]"),
                        "answer": r["answer"], "explain": r["explain"] or ""})
        return out
    except Exception:
        return []


def flash_list(uid, due_only=False, limit=50):
    """
    列出卡片。due_only=True 只返回到期的（next_review_at <= now）。

    排序：到期时间早的在前（最该复习的先看）。
    """
    if not uid:
        return []
    conn = _connect()
    now = int(time.time() * 1000)
    if due_only:
        rows = conn.execute(
            "SELECT * FROM flashcards WHERE uid=? AND next_review_at<=? "
            "ORDER BY next_review_at ASC LIMIT ?", (uid, now, int(limit))).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM flashcards WHERE uid=? "
            "ORDER BY next_review_at ASC LIMIT ?", (uid, int(limit))).fetchall()
    return [dict(r) for r in rows]


def flash_stats(uid):
    """今日到期数 + 总数 + 已掌握数"""
    if not uid:
        return {"due": 0, "total": 0, "mastered": 0}
    conn = _connect()
    now = int(time.time() * 1000)
    due = conn.execute(
        "SELECT COUNT(*) AS n FROM flashcards WHERE uid=? AND next_review_at<=?",
        (uid, now)).fetchone()["n"]
    total = conn.execute(
        "SELECT COUNT(*) AS n FROM flashcards WHERE uid=?", (uid,)).fetchone()["n"]
    # 「已掌握」= 间隔超过 21 天（大约复习 4 次以后）
    mastered = conn.execute(
        "SELECT COUNT(*) AS n FROM flashcards WHERE uid=? AND interval>=21",
        (uid,)).fetchone()["n"]
    return {"due": int(due), "total": int(total), "mastered": int(mastered)}


def flash_review(uid, cid, quality):
    """
    复习一张卡，按 SM-2 更新下次复习时间。返回 (ok, 结果 或 错误)。
    """
    if not uid or not cid:
        return False, "参数缺失"
    try:
        q = int(quality)
    except (TypeError, ValueError):
        return False, "quality 要 0-5"
    q = max(0, min(5, q))

    conn = _connect()
    row = conn.execute(
        "SELECT * FROM flashcards WHERE id=? AND uid=?", (cid, uid)).fetchone()
    if not row:
        return False, "卡片不存在"

    iv, ef, rp, ok_answer = sm2(row["interval"], row["ease_factor"],
                                row["reps"], q)
    now = int(time.time() * 1000)
    nxt = now + iv * 24 * 3600 * 1000
    lapses = int(row["lapses"] or 0) + (0 if ok_answer else 1)

    conn.execute(
        "UPDATE flashcards SET interval=?, ease_factor=?, reps=?, lapses=?, "
        "next_review_at=?, lastReviewedAt=? WHERE id=?",
        (iv, ef, rp, lapses, nxt, now, cid))
    conn.commit()
    return True, {
        "interval": int(iv), "ease": round(ef, 3), "reps": int(rp),
        "correct": bool(ok_answer), "nextReviewAt": int(nxt),
        "lapses": lapses,
    }


def flash_delete(uid, cid):
    """删卡"""
    if not uid or not cid:
        return False, "参数缺失"
    conn = _connect()
    conn.execute("DELETE FROM flashcards WHERE id=? AND uid=?", (cid, uid))
    conn.commit()
    return True, {"deleted": True}


# ---------------------------------------------------------------- 采纳（已解决）


def accept_reply(postId, uid, replyId):
    """
    楼主采纳某条留言为该帖的正确答案。

    返回 (ok, 结果 dict 或错误)。

    校验：
      1. 帖子存在
      2. 调用者是楼主（只有楼主能判断「这个答案对不对」）
      3. 留言确实属于这个帖子（否则跨帖伪造）
    """
    if not (postId and uid and replyId):
        return False, "参数缺失"
    conn = _connect()
    post = conn.execute(
        "SELECT uid, solvedAt FROM posts WHERE id=?", (postId,)).fetchone()
    if not post:
        return False, "帖子不存在"
    if post["uid"] != uid:
        return False, "只有楼主能采纳答案"
    rep = conn.execute(
        "SELECT id FROM replies WHERE id=? AND postId=?",
        (replyId, postId)).fetchone()
    if not rep:
        return False, "这条留言不属于这个帖子"

    now = int(time.time() * 1000)
    conn.execute(
        "UPDATE posts SET acceptedReplyId=?, solvedAt=? WHERE id=?",
        (replyId, now, postId))
    conn.commit()
    return True, {"acceptedReplyId": replyId, "solvedAt": now}


def unaccept_reply(postId, uid):
    """取消采纳（点错了要能改）"""
    if not (postId and uid):
        return False, "参数缺失"
    conn = _connect()
    post = conn.execute("SELECT uid FROM posts WHERE id=?", (postId,)).fetchone()
    if not post:
        return False, "帖子不存在"
    if post["uid"] != uid:
        return False, "只有楼主能取消采纳"
    conn.execute(
        "UPDATE posts SET acceptedReplyId='', solvedAt=0 WHERE id=?",
        (postId,))
    conn.commit()
    return True, {"acceptedReplyId": "", "solvedAt": 0}


def is_solved(post):
    """帖子是否已解决（传入一行 dict）"""
    if not post:
        return False
    return bool(post.get("acceptedReplyId") or post.get("solvedAt"))


# ---------------------------------------------------------------- 番茄钟

FOCUS_MIN_MINUTES = 25      # 满多少分钟算一个完整番茄
FOCUS_POINTS = 20           # 一个番茄的积分
FOCUS_DAILY_CAP = 8         # 每天最多几个番茄有积分（防刷分）


def focus_start(uid, target=FOCUS_MIN_MINUTES):
    """
    开始一个番茄。返回 (ok, {sessionId} 或错误)。

    如果用户上次的番茄还没结束（比如中途关了网页），
    直接作废上一条，开新的 —— 不让悬空记录累积。
    """
    if not uid:
        return False, "缺少用户"
    conn = _connect()
    now = int(time.time() * 1000)
    # 作废未结束的旧记录
    conn.execute(
        "UPDATE focus_sessions SET done=0, endedAt=?, minutes=0 "
        "WHERE uid=? AND endedAt=0", (now, uid))
    sid = "f_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO focus_sessions (id, uid, startedAt, target) VALUES (?,?,?,?)",
        (sid, uid, now, int(target)))
    conn.commit()
    return True, {"sessionId": sid, "startedAt": now,
                  "target": int(target), "points": FOCUS_POINTS}


def focus_finish(uid, sid, day):
    """
    结束番茄。day 是本地时区的 YYYY-MM-DD（由调用方算好）。

    返回 (ok, 结果)。结果含：
      minutes  实际专注分钟数
      done     是否算完成（满 25 分钟）
      points   本次得分
      capped   是否撞到每日上限
      balance  当前积分

    **关键：时长由服务端算，不看前端说什么。**
    """
    if not uid or not sid:
        return False, "缺少参数"
    conn = _connect()
    now = int(time.time() * 1000)
    row = conn.execute(
        "SELECT startedAt, target, endedAt FROM focus_sessions "
        "WHERE id=? AND uid=?", (sid, uid)).fetchone()
    if not row:
        return False, "这个番茄不存在"
    if int(row["endedAt"] or 0) > 0:
        return False, "这个番茄已经结束过了"

    elapsed_ms = now - int(row["startedAt"])
    minutes = max(0, elapsed_ms // 60000)
    target = int(row["target"] or FOCUS_MIN_MINUTES)
    need = max(FOCUS_MIN_MINUTES, target)
    done = 1 if minutes >= need else 0

    points = 0
    capped = False
    if done:
        # 今天已经完成几个番茄？
        today_done = conn.execute(
            "SELECT COUNT(*) AS n FROM focus_sessions "
            "WHERE uid=? AND day=? AND done=1", (uid, day)).fetchone()["n"]
        if int(today_done) >= FOCUS_DAILY_CAP:
            capped = True
        else:
            points = FOCUS_POINTS

    conn.execute(
        "UPDATE focus_sessions SET endedAt=?, minutes=?, day=?, done=?, points=? "
        "WHERE id=?", (now, minutes, day, done, points, sid))
    conn.commit()

    balance = None
    if points:
        okp, res = add_points(uid, points, "focus",
                              "%d 分钟专注" % minutes)
        if okp:
            balance = res
        else:
            # 加分失败也不能让番茄记录丢掉，只是没拿到分
            points = 0

    return True, {
        "minutes": int(minutes),
        "done": bool(done),
        "points": int(points),
        "capped": capped,
        "need": int(need),
        "balance": balance,
    }


def focus_today(uid, day):
    """今天已经专注了多少分钟、拿了多少分、完成了几个番茄"""
    if not uid:
        return {"minutes": 0, "points": 0, "sessions": 0}
    conn = _connect()
    # 已结束的 + 正在进行的（进行中的按 now-startedAt 估算）
    rows = conn.execute(
        "SELECT minutes, points, done FROM focus_sessions "
        "WHERE uid=? AND day=? AND done=1", (uid, day)).fetchall()
    minutes = sum(int(r["minutes"] or 0) for r in rows)
    points = sum(int(r["points"] or 0) for r in rows)
    return {"minutes": minutes, "points": points, "sessions": len(rows)}


def focus_week(uid, days):
    """
    最近 N 天（含今天）的专注统计。

    days 是日期字符串列表，调用方按本地时区生成。
    返回 {totalMinutes, days: [{day, minutes, sessions}], byDay: {...}}
    """
    if not uid or not days:
        return {"totalMinutes": 0, "days": [], "byDay": {}}
    conn = _connect()
    marks = ",".join("?" * len(days))
    rows = conn.execute(
        "SELECT day, SUM(minutes) AS m, COUNT(*) AS n "
        "FROM focus_sessions "
        "WHERE uid=? AND done=1 AND day IN (%s) "
        "GROUP BY day" % marks, (uid, *days)).fetchall()
    by_day = {r["day"]: {"minutes": int(r["m"] or 0),
                         "sessions": int(r["n"] or 0)} for r in rows}
    out = []
    total = 0
    for d in days:
        rec = by_day.get(d, {"minutes": 0, "sessions": 0})
        out.append({"day": d, **rec})
        total += rec["minutes"]
    return {"totalMinutes": total, "days": out, "byDay": by_day}


def focus_has_running(uid):
    """有没有正在进行的番茄（用来恢复页面状态）"""
    if not uid:
        return None
    conn = _connect()
    row = conn.execute(
        "SELECT id, startedAt, target FROM focus_sessions "
        "WHERE uid=? AND endedAt=0 ORDER BY startedAt DESC LIMIT 1",
        (uid,)).fetchone()
    if not row:
        return None
    return {"sessionId": row["id"], "startedAt": int(row["startedAt"]),
            "target": int(row["target"] or FOCUS_MIN_MINUTES)}


def add_points(uid, delta, reason, note=""):
    """
    加/扣积分。返回 (ok, 新余额 或 错误)。

    扣分时余额不足直接拒绝，不会变成负数。
    余额和流水在同一个事务里改。
    """
    if not uid:
        return False, "缺少用户"
    conn = _connect()
    _ensure_balance_table(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT points FROM balances WHERE uid=?", (uid,)).fetchone()
        cur = int(row["points"]) if row else 0
        nxt = cur + int(delta)
        if nxt < 0:
            conn.execute("ROLLBACK")
            return False, "积分不够（当前 %d，需要 %d）" % (cur, -int(delta))
        now = int(time.time())
        if row:
            conn.execute("UPDATE balances SET points=?, updatedAt=? WHERE uid=?",
                         (nxt, now, uid))
        else:
            conn.execute("INSERT INTO balances (uid, points, updatedAt) VALUES (?,?,?)",
                         (uid, nxt, now))
        conn.execute(
            "INSERT INTO points_ledger (id, uid, delta, reason, note, balance, createdAt) "
            "VALUES (?,?,?,?,?,?,?)",
            ("pl_" + secrets.token_hex(8), uid, int(delta), reason, note, nxt, now))
        conn.execute("COMMIT")
        return True, nxt
    except Exception as e:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return False, "积分操作失败：%s" % str(e)[:80]


def ledger(uid, limit=50):
    conn = _connect()
    rows = conn.execute(
        "SELECT * FROM points_ledger WHERE uid=? ORDER BY createdAt DESC LIMIT ?",
        (uid, max(1, min(int(limit), 200)))).fetchall()
    return [dict(r) for r in rows]


# ================================================================ 每周学习报告
def weekly_report(uid):
    """本周（周一到今天）的个人学习统计。

    时间：按本地日期算周一。返回 dict：发帖、回复、番茄钟、答题、积分、AI 使用。
    """
    init()
    if not uid:
        return {}
    import datetime as _dt
    today = _dt.date.today()
    monday = today - _dt.timedelta(days=today.weekday())
    start_iso = monday.isoformat()
    start_ms = int(_dt.datetime(monday.year, monday.month, monday.day).timestamp() * 1000)
    conn = _connect()

    def _one(sql, args):
        r = conn.execute(sql, args).fetchone()
        return int((r or [0])[0] or 0) if r else 0

    posts = _one("SELECT COUNT(*) FROM posts WHERE uid=? AND createdAt>=?",
                 (uid, start_ms))
    replies = _one("SELECT COUNT(*) FROM replies WHERE uid=? AND createdAt>=?",
                   (uid, start_ms))
    focus_min = _one(
        "SELECT COALESCE(SUM(minutes),0) FROM focus_sessions WHERE uid=? AND startedAt>=?",
        (uid, start_ms))
    focus_n = _one(
        "SELECT COUNT(*) FROM focus_sessions WHERE uid=? AND startedAt>=?",
        (uid, start_ms))
    daily_n = _one("SELECT COUNT(*) FROM daily_answers WHERE uid=? AND date>=?",
                   (uid, start_iso))
    daily_right = _one(
        "SELECT COUNT(*) FROM daily_answers WHERE uid=? AND correct=1 AND date>=?",
        (uid, start_iso))
    points = _one(
        "SELECT COALESCE(SUM(delta),0) FROM points_ledger WHERE uid=? AND createdAt>=?",
        (uid, start_ms))
    ai_calls = _one("SELECT COALESCE(SUM(calls),0) FROM ai_usage WHERE uid=? AND day>=?",
                    (uid, start_iso))
    ai_tokens = _one(
        "SELECT COALESCE(SUM(prompt_tokens+completion_tokens),0) FROM ai_usage "
        "WHERE uid=? AND day>=?", (uid, start_iso))
    checkins = _one("SELECT COUNT(*) FROM checkins WHERE uid=? AND day>=?",
                    (uid, start_iso))

    return {
        "week_start": start_iso,
        "posts": posts, "replies": replies,
        "focus_minutes": focus_min, "focus_sessions": focus_n,
        "daily_answered": daily_n, "daily_correct": daily_right,
        "points_delta": points, "ai_calls": ai_calls,
        "ai_tokens": ai_tokens, "checkins": checkins,
    }


# ================================================================ AI 学习画像
#
# 画像数据全部在本地用 SQL 算好（不把原始流水喂给模型）。
# AI 只在「解读 + 下一步建议」时调用，结果缓存进 user_ai_profile 表。
def profile_stats(uid):
    """本地统计：薄弱知识点、遗忘曲线、活跃时段、常错题型。

    只读聚合数据，返回 dict（全是纯 Python 值，可直接 json 化）。
    """
    init()
    if not uid:
        return {}
    import datetime as _dt
    now = int(time.time() * 1000)
    conn = _connect()
    out = {}

    # ---- 1. 错题本/闪卡：待复习、卡壳（lapses>0）、按题库分组的薄弱项
    rows = conn.execute(
        "SELECT kind, COUNT(*) n, SUM(CASE WHEN quality < 3 THEN 1 ELSE 0 END) wrong "
        "FROM review_logs WHERE uid=? GROUP BY kind", (uid,)).fetchall()
    by_kind = {r["kind"]: r for r in rows}
    out["review_by_kind"] = {k: {"n": int(v["n"] or 0),
                                 "wrong": int(v["wrong"] or 0)}
                             for k, v in by_kind.items()}
    due = conn.execute(
        "SELECT COUNT(*) n FROM flashcards WHERE uid=? AND next_review_at<=?",
        (uid, now)).fetchone()
    out["flash_due"] = int(due["n"] or 0)
    weak_cards = conn.execute(
        "SELECT question, lapses, reps FROM flashcards WHERE uid=? "
        "AND (lapses > 0 OR reps = 0) ORDER BY lapses DESC, reps ASC LIMIT 5",
        (uid,)).fetchall()
    out["weak_cards"] = [
        {"q": (r["question"] or "")[:60], "lapses": int(r["lapses"] or 0),
         "reps": int(r["reps"] or 0)} for r in weak_cards]

    # ---- 2. 每日一题：正确率、最近错的知识点
    row = conn.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(correct),0) ok FROM daily_answers WHERE uid=?",
        (uid,)).fetchone()
    out["daily"] = {"answered": int(row["n"] or 0), "correct": int(row["ok"] or 0)}
    wrong_daily = conn.execute(
        "SELECT a.date, c.body, c.title FROM daily_answers a "
        "JOIN daily_challenges c ON c.date = a.date "
        "WHERE a.uid=? AND a.correct=0 ORDER BY a.date DESC LIMIT 3",
        (uid,)).fetchall()
    out["wrong_daily"] = [
        {"date": r["date"], "title": (r["title"] or "")[:40],
         "q": (r["body"] or "")[:60]} for r in wrong_daily]

    # ---- 3. 活跃时段：按小时分组 review_logs / focus_sessions / daily_answers
    hour_rows = conn.execute(
        "SELECT CAST(strftime('%H', createdAt/1000, 'unixepoch', 'localtime') AS INTEGER) h, "
        "COUNT(*) n FROM review_logs WHERE uid=? GROUP BY h", (uid,)).fetchall()
    hours = [0] * 24
    for r in hour_rows:
        h = int(r["h"] or 0)
        if 0 <= h < 24:
            hours[h] += int(r["n"] or 0)
    out["active_hours"] = hours
    out["peak_hour"] = hours.index(max(hours)) if any(hours) else -1

    # ---- 4. 常错题型：按 flashcard.interval==0 / lapses 高 / review_logs wrong 来看
    wrong = conn.execute(
        "SELECT kind, COUNT(*) n FROM review_logs WHERE uid=? AND quality < 3 "
        "GROUP BY kind ORDER BY n DESC LIMIT 5", (uid,)).fetchall()
    out["wrong_kinds"] = [(r["kind"], int(r["n"] or 0)) for r in wrong]

    # ---- 5. 番茄钟 / 积分 / AI 使用（聚合）
    focus = conn.execute(
        "SELECT COALESCE(SUM(minutes),0) m, COUNT(*) n FROM focus_sessions WHERE uid=?",
        (uid,)).fetchone()
    out["focus"] = {"minutes": int(focus["m"] or 0), "sessions": int(focus["n"] or 0)}
    pts = conn.execute(
        "SELECT COALESCE(SUM(delta),0) d FROM points_ledger WHERE uid=?",
        (uid,)).fetchone()
    out["points"] = int(pts["d"] or 0)
    ai_sum = conn.execute(
        "SELECT COALESCE(SUM(calls),0) c, COALESCE(SUM(prompt_tokens+completion_tokens),0) t "
        "FROM ai_usage WHERE uid=?", (uid,)).fetchone()
    out["ai"] = {"calls": int(ai_sum["c"] or 0), "tokens": int(ai_sum["t"] or 0)}

    # ---- 6. 最近 7 天学习活跃（按天）
    today = _dt.date.today()
    days = []
    for i in range(6, -1, -1):
        d = (today - _dt.timedelta(days=i)).isoformat()
        n = conn.execute(
            "SELECT COUNT(*) FROM review_logs WHERE uid=? AND "
            "date(createdAt/1000,'unixepoch','localtime')=?", (uid, d)).fetchone()[0]
        days.append({"day": d, "n": int(n or 0)})
    out["last7"] = days

    return out


def profile_quota_take(uid, day, limit):
    """每天画像刷新次数：持久化，原子扣减。返回 (ok, used)。"""
    if not uid:
        return False, 0
    init()
    with _write_lock:
        conn = _connect()
        row = conn.execute(
            "SELECT used FROM user_profile_quota WHERE uid=? AND day=?",
            (uid, day)).fetchone()
        used = int(row["used"]) if row else 0
        if used >= int(limit):
            return False, used
        used += 1
        conn.execute(
            "INSERT INTO user_profile_quota (uid, day, used) VALUES (?,?,?) "
            "ON CONFLICT(uid, day) DO UPDATE SET used=excluded.used",
            (uid, day, used))
        return True, used


def profile_daily_cached(uid, day):
    """首页「今日推荐」纯本地结果缓存（避免每次重跑聚合 SQL）。"""
    init()
    row = _connect().execute(
        "SELECT data, createdAt FROM user_daily_picks WHERE uid=? AND day=?",
        (uid, day)).fetchone()
    if not row:
        return None
    try:
        return {"data": json.loads(row["data"] or "{}"), "at": row["createdAt"]}
    except Exception:
        return None


def profile_daily_put(uid, day, data):
    init()
    with _write_lock:
        _connect().execute(
            "INSERT INTO user_daily_picks (uid, day, data, createdAt) VALUES (?,?,?,?) "
            "ON CONFLICT(uid, day) DO UPDATE SET data=excluded.data, "
            "createdAt=excluded.createdAt",
            (uid, day, json.dumps(data, ensure_ascii=False), int(time.time() * 1000)))


def user_profile_get(uid, period):
    init()
    try:
        row = _connect().execute(
            "SELECT data, createdAt FROM user_ai_profile WHERE uid=? AND period=?",
            (uid, period)).fetchone()
        if not row:
            return None
        return {"data": json.loads(row["data"] or "{}"),
                "at": row["createdAt"]}
    except Exception:
        return None


def user_profile_put(uid, period, data):
    init()
    with _write_lock:
        _connect().execute(
            "INSERT INTO user_ai_profile (uid, period, data, createdAt) "
            "VALUES (?,?,?,?) ON CONFLICT(uid, period) DO UPDATE SET "
            "data=excluded.data, createdAt=excluded.createdAt",
            (uid, period, json.dumps(data, ensure_ascii=False),
             int(time.time() * 1000)))


# ================================================================ 签到
CHECKIN_BASE = 5        # 每天基础分
CHECKIN_STREAK_BONUS = 2   # 连签每天多给的分，最多给到 5 天


def checkin(uid, day):
    """
    签到。day 是 'YYYY-MM-DD'（由调用方按本地时区算好）。

    返回 (ok, 结果 dict / 错误)。
    结果含：points（本次得分）、streak（连签天数）、already（今天签过没）
    """
    if not uid or not day:
        return False, "缺少参数"
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        exist = conn.execute(
            "SELECT streak FROM checkins WHERE uid=? AND day=?",
            (uid, day)).fetchone()
        if exist:
            conn.execute("COMMIT")
            return True, {"already": True, "points": 0,
                          "streak": int(exist["streak"] or 1)}

        # 昨天签过就 +1，否则重置为 1
        import datetime as _dt
        y = (_dt.date.fromisoformat(day) - _dt.timedelta(days=1)).isoformat()
        prev = conn.execute(
            "SELECT streak FROM checkins WHERE uid=? AND day=?", (uid, y)).fetchone()
        streak = (int(prev["streak"]) + 1) if prev else 1

        conn.execute(
            "INSERT INTO checkins (uid, day, streak, createdAt) VALUES (?,?,?,?)",
            (uid, day, streak, int(time.time())))
        conn.execute("COMMIT")
    except Exception as e:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return False, "签到失败：%s" % str(e)[:80]

    # 积分单独走 add_points（它自己开事务）
    bonus = min(max(streak - 1, 0), 5) * CHECKIN_STREAK_BONUS
    gained = CHECKIN_BASE + bonus

    # 商店买的「双倍签到」：读出来即消耗，只影响这一次
    mult = pop_checkin_bonus(uid)
    if mult > 1:
        gained *= mult

    ok2, res = add_points(uid, gained, "checkin",
                          "签到第 %d 天" + ("（%d 倍）" % mult if mult > 1 else ""))
    if not ok2:
        return False, res
    return True, {"already": False, "points": gained, "streak": streak,
                  "balance": res, "multiplier": mult}


def checkin_status(uid, today):
    """今天签了没、连签几天、总签几天。"""
    conn = _connect()
    row = conn.execute("SELECT streak FROM checkins WHERE uid=? AND day=?",
                       (uid, today)).fetchone()
    total = conn.execute("SELECT COUNT(*) AS n FROM checkins WHERE uid=?",
                         (uid,)).fetchone()
    last = conn.execute(
        "SELECT day, streak FROM checkins WHERE uid=? ORDER BY day DESC LIMIT 1",
        (uid,)).fetchone()
    # 连签：如果最后一次不是今天也不是昨天，说明断了
    import datetime as _dt
    streak_now = 0
    if last:
        y = (_dt.date.fromisoformat(today) - _dt.timedelta(days=1)).isoformat()
        if last["day"] in (today, y):
            streak_now = int(last["streak"] or 0)
    return {
        "checked": bool(row),
        "todayStreak": int(row["streak"]) if row else 0,
        "streak": streak_now,
        "total": int(total["n"] or 0),
        "lastDay": (last["day"] if last else ""),
    }


# ================================================================ 发光特效
def set_glow(postId, until):
    conn = _connect()
    cur = conn.execute("UPDATE posts SET glowUntil=? WHERE id=?", (int(until), postId))
    return cur.rowcount > 0


def set_checkin_bonus(uid, multiplier):
    """设置下次签到的积分倍率（2 = 双倍）"""
    conn = _connect()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS checkin_bonus "
        "(uid TEXT PRIMARY KEY, multiplier INTEGER NOT NULL DEFAULT 1)")
    conn.execute(
        "INSERT OR REPLACE INTO checkin_bonus (uid, multiplier) VALUES (?,?)",
        (uid, int(multiplier)))
    conn.commit()


def pop_checkin_bonus(uid):
    """读出并清掉倍率（签到成功后调用）。返回整数倍率。"""
    conn = _connect()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS checkin_bonus "
        "(uid TEXT PRIMARY KEY, multiplier INTEGER NOT NULL DEFAULT 1)")
    row = conn.execute(
        "SELECT multiplier FROM checkin_bonus WHERE uid=?", (uid,)).fetchone()
    if not row:
        return 1
    m = int(row["multiplier"] or 1)
    conn.execute("DELETE FROM checkin_bonus WHERE uid=?", (uid,))
    conn.commit()
    return m


def set_pin_until(postId, until):
    """商店买的置顶，带到期时间（毫秒）。0 = 取消。"""
    conn = _connect()
    cur = conn.execute("UPDATE posts SET pinnedUntil=? WHERE id=?",
                       (int(until), postId))
    return cur.rowcount > 0


def expire_pins():
    """
    把到期的商店置顶清掉。返回清掉的条数。

    没有后台定时任务，所以「懒过期」：每次列帖子前跑一次。
    代价是每条列表请求多一条 UPDATE —— 但有 pinnedUntil>0 的帖子很少，
    实际几乎不花时间。
    """
    conn = _connect()
    now = int(time.time() * 1000)
    cur = conn.execute(
        "UPDATE posts SET pinnedUntil=0 WHERE pinnedUntil>0 AND pinnedUntil<=?",
        (now,))
    if cur.rowcount:
        conn.commit()
    return cur.rowcount


# ================================================================ 任务（积分兑换的一种）
def create_task(uid, title, body, reward):
    conn = _connect()
    tid = "tk_" + secrets.token_hex(8)
    now = int(time.time())
    conn.execute(
        "INSERT INTO tasks (id, uid, title, body, reward, status, createdAt, updatedAt) "
        "VALUES (?,?,?,?,?,'open',?,?)", (tid, uid, title, body, int(reward), now, now))
    return tid


def list_tasks(limit=50, status=None):
    conn = _connect()
    if status:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE status=? ORDER BY createdAt DESC LIMIT ?",
            (status, max(1, min(int(limit), 200)))).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM tasks ORDER BY createdAt DESC LIMIT ?",
            (max(1, min(int(limit), 200)),)).fetchall()
    return [dict(r) for r in rows]


def take_task(taskId, uid, name):
    """接任务。同一个任务只能一个人接。"""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status FROM tasks WHERE id=?", (taskId,)).fetchone()
        if not row:
            conn.execute("ROLLBACK")
            return False, "任务不存在"
        if row["status"] != "open":
            conn.execute("ROLLBACK")
            return False, "任务已经被接了"
        conn.execute(
            "UPDATE tasks SET status='taken', takerUid=?, takerName=?, updatedAt=? "
            "WHERE id=?", (uid, name, int(time.time()), taskId))
        conn.execute("COMMIT")
        return True, "已接单"
    except Exception as e:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return False, str(e)[:80]


def finish_task(taskId, takerUid, result):
    """完成任务，把悬赏积分从发布者转给接单人。"""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (taskId,)).fetchone()
        if not row:
            conn.execute("ROLLBACK")
            return False, "任务不存在"
        if row["status"] != "taken":
            conn.execute("ROLLBACK")
            return False, "任务状态不对"
        if row["takerUid"] != takerUid:
            conn.execute("ROLLBACK")
            return False, "只有接单的人能提交"
        conn.execute(
            "UPDATE tasks SET status='done', result=?, updatedAt=? WHERE id=?",
            (result, int(time.time()), taskId))
        conn.execute("COMMIT")
    except Exception as e:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        return False, str(e)[:80]

    # 赏金转账：先扣发布者，再给接单人
    ok1, r1 = add_points(row["uid"], -int(row["reward"]), "task_pay",
                         "任务「%s」赏金" % row["title"][:20])
    if not ok1:
        # 发布者积分不够（理论上不该发生，发布时已冻结）
        return False, "发放赏金失败：%s" % r1
    ok2, r2 = add_points(takerUid, int(row["reward"]), "task_reward",
                         "完成「%s」" % row["title"][:20])
    if not ok2:
        add_points(row["uid"], int(row["reward"]), "task_refund", "赏金退回")
        return False, "发放赏金失败：%s" % r2
    return True, {"reward": int(row["reward"])}


def cancel_task(taskId, uid):
    conn = _connect()
    row = conn.execute("SELECT * FROM tasks WHERE id=?", (taskId,)).fetchone()
    if not row:
        return False, "任务不存在"
    if row["uid"] != uid:
        return False, "只能取消自己发的任务"
    if row["status"] not in ("open",):
        return False, "已经有人接了，不能取消"
    conn.execute("UPDATE tasks SET status='cancelled', updatedAt=? WHERE id=?",
                 (int(time.time()), taskId))
    return True, "已取消"


# ================================================================ 关联图谱
#
# 把 posts / 标签 / 作者 变成节点-边结构，供前端画网状图。
#
# 取舍：节点太多就是一团毛线，看不清也没信息量。所以
#   - 标签默认全收（min_tag=1）。原本设 2，但 14 篇示例帖里 35 个标签
#     只有 1 个重复，图退化成一个作者连所有帖子的星形，没有信息量。
#   - 作者只在写了 >= min_author 篇时出现（1 篇是孤点）
#   - 边按权重截断
def graph_data(min_tag=1, min_author=2, max_nodes=120, max_edges=260):
    """
    返回 {"nodes": [...], "edges": [...], "stats": {...}}

    节点字段：id / label / type(post|tag|author|category) / weight
    边字段：  source / target / weight
    """
    init()
    conn = _connect()

    # ---- 收集帖子，顺便统计标签和作者
    rows = conn.execute(
        "SELECT id, title, uid, name, category, tags FROM posts"
    ).fetchall()

    tag_count = {}
    author_count = {}
    for r in rows:
        for t in _loads(r["tags"], []):
            if t:
                tag_count[t] = tag_count.get(t, 0) + 1
        if r["name"]:
            author_count[r["name"]] = author_count.get(r["name"], 0) + 1

    keep_tags = {t for t, n in tag_count.items() if n >= min_tag}
    keep_authors = {a for a, n in author_count.items() if n >= min_author}

    # ---- 节点
    nodes = []
    seen = set()

    def add_node(nid, label, ntype, weight):
        if nid in seen:
            return False
        seen.add(nid)
        nodes.append({
            "id": nid, "label": label, "type": ntype,
            "weight": int(weight),
        })
        return True

    # 帖子节点：按标签数加权（标签多的帖子是枢纽）
    for r in rows:
        tags = [t for t in _loads(r["tags"], []) if t in keep_tags]
        add_node("p:" + r["id"], r["title"], "post", 1 + len(tags))

    # 标签节点
    for t in keep_tags:
        add_node("t:" + t, t, "tag", tag_count[t])

    # 作者节点
    for a in keep_authors:
        add_node("a:" + a, a, "author", author_count[a])

    # 分类节点：只在分类下有 >=2 篇时加，否则孤点
    cat_count = {}
    for r in rows:
        cat_count[r["category"]] = cat_count.get(r["category"], 0) + 1
    for c, n in cat_count.items():
        if n >= 2 and c:
            add_node("c:" + c, c, "category", n)

    # ---- 边：帖子 <-> 标签，帖子 <-> 作者，标签 <-> 分类
    edges = {}
    def add_edge(a, b, w=1):
        if a not in seen or b not in seen:
            return
        key = (a, b) if a < b else (b, a)
        edges[key] = edges.get(key, 0) + w

    for r in rows:
        pid = "p:" + r["id"]
        tags = [t for t in _loads(r["tags"], []) if t in keep_tags]
        for t in tags:
            add_edge(pid, "t:" + t)
        if r["name"] in keep_authors:
            add_edge(pid, "a:" + r["name"])
        # 标签两两相连（同一个帖子里的标签算相关）
        for i in range(len(tags)):
            for j in range(i + 1, len(tags)):
                add_edge("t:" + tags[i], "t:" + tags[j], 1)
        if r["category"] and ("c:" + r["category"]) in seen:
            for t in tags:
                add_edge("t:" + t, "c:" + r["category"])

    # ---- 截断：节点按权重降序取 top，边按权重降序取 top
    nodes.sort(key=lambda n: -n["weight"])
    if len(nodes) > max_nodes:
        nodes = nodes[:max_nodes]
        kept = {n["id"] for n in nodes}
    else:
        kept = seen

    edge_list = [
        {"source": a, "target": b, "weight": w}
        for (a, b), w in edges.items()
        if a in kept and b in kept
    ]
    edge_list.sort(key=lambda e: -e["weight"])
    edge_list = edge_list[:max_edges]

    # ---- 去掉孤立节点（没连任何边）
    linked = set()
    for e in edge_list:
        linked.add(e["source"])
        linked.add(e["target"])
    nodes = [n for n in nodes if n["id"] in linked]

    by_type = {}
    for n in nodes:
        by_type[n["type"]] = by_type.get(n["type"], 0) + 1

    return {
        "nodes": nodes,
        "edges": edge_list,
        "stats": {
            "nodes": len(nodes),
            "edges": len(edge_list),
            "byType": by_type,
            "posts": len(rows),
            "tags": len(tag_count),
            "tagsShown": len(keep_tags),
        },
    }


# ================================================================ 每日一题
#
# 每天一道题，所有人同一道。设计取舍：
#   - 题目按日期缓存，一天只生成一次（不然每人访问都调一次 AI）
#   - 不依赖定时任务：第一个访问者触发生成并落库
#   - answer 不下发前端，判定在服务端（否则 F12 直接看答案）
#   - AI 不可用时用内置题库兜底，每日一题不会因为限额打不开

DAILY_BUILTIN = [
    {"title": "导数的定义",
     "body": "f(x) = x² 在 x = 3 处的导数是多少？",
     "options": ["3", "6", "9", "12"], "answer": 1,
     "explain": "f'(x) = 2x，代入 x=3 得 6。用极限定义：(3+h)²-9 除以 h 化简得 6+h，h→0 得 6。",
     "difficulty": "easy"},
    {"title": "时间复杂度",
     "body": "对 n 个元素做归并排序，时间复杂度是？",
     "options": ["O(n)", "O(n log n)", "O(n²)", "O(log n)"], "answer": 1,
     "explain": "每层合并代价 O(n)，共 log n 层，合计 O(n log n)。",
     "difficulty": "easy"},
    {"title": "英语时态",
     "body": "选择正确的一项：By the time we arrived, the film ____.",
     "options": ["has started", "had started", "starts", "was starting"],
     "answer": 1,
     "explain": "「我们到达」是过去时，电影开始发生在更早的过去，用过去完成时 had started。",
     "difficulty": "medium"},
    {"title": "向量运算",
     "body": "向量 a=(1,2)、b=(3,4)，a·b 等于？",
     "options": ["7", "10", "11", "14"], "answer": 2,
     "explain": "点积 = 1×3 + 2×4 = 11。",
     "difficulty": "easy"},
    {"title": "化学平衡",
     "body": "对于放热反应，升高温度会使平衡向哪个方向移动？",
     "options": ["正反应方向", "逆反应方向", "不移动", "先正后逆"],
     "answer": 1,
     "explain": "勒夏特列原理：升高温度，平衡向吸热方向移动。放热反应的正向是放热，逆向是吸热，所以向逆反应方向移动。",
     "difficulty": "medium"},
    {"title": "Python 陷阱",
     "body": "print([lambda: i for i in range(3)][0]()) 输出什么？",
     "options": ["0", "1", "2", "报错"], "answer": 2,
     "explain": "lambda 里的 i 是引用不是值，调用时 i 已经是 2。要得到 0 得写 lambda i=i: i。",
     "difficulty": "medium"},
    {"title": "牛顿定律",
     "body": "物体做匀速直线运动时，它受到的合外力：",
     "options": ["一定为零", "一定不为零", "方向与速度相同", "无法判断"],
     "answer": 0,
     "explain": "牛顿第一定律：合外力为零时物体保持静止或匀速直线运动。",
     "difficulty": "easy"},
    {"title": "逻辑推理",
     "body": "所有 A 都是 B，有些 B 是 C。下列必然成立的是？",
     "options": ["有些 A 是 C", "有些 C 是 A", "所有 A 都是 B", "所有 B 都是 A"],
     "answer": 2,
     "explain": "「所有 A 都是 B」是给定的前提，必然成立。A 与 C 的关系无法确定，可能完全不相交。",
     "difficulty": "medium"},
    {"title": "概率计算",
     "body": "抛两枚均匀硬币，至少出现一次正面的概率是？",
     "options": ["1/4", "1/2", "3/4", "2/3"], "answer": 2,
     "explain": "反面概率 1/2 × 1/2 = 1/4，至少一次正面 = 1 - 1/4 = 3/4。",
     "difficulty": "easy"},
    {"title": "SQL 语义",
     "body": "SELECT COUNT(*) 与 COUNT(column) 的区别，说法正确的是：",
     "options": ["完全一样", "COUNT(*) 包含 NULL 行，COUNT(column) 不包含",
                 "COUNT(column) 包含 NULL 行", "COUNT(*) 只能用于整表"],
     "answer": 1,
     "explain": "COUNT(*) 数行数；COUNT(col) 只数该列非 NULL 的行。这是 SQL 里最常见的坑之一。",
     "difficulty": "medium"},
    {"title": "英语短语",
     "body": "The new policy will affect ____ all employees.",
     "options": ["in", "on", "to", "不填"], "answer": 3,
     "explain": "affect 是及物动词，直接跟宾语，不加介词。注意不要和 have an effect on 混淆。",
     "difficulty": "medium"},
    {"title": "几何直觉",
     "body": "半径为 r 的圆，周长与面积分别是 2πr 和 πr²。若周长的数值等于面积的数值，r = ?",
     "options": ["1", "2", "π", "2π"], "answer": 1,
     "explain": "2πr = πr²，两边约去 πr（r≠0）得 2 = r。",
     "difficulty": "easy"},
    {"title": "数据结构",
     "body": "需要支持「快速查找最小元素」和「重复插入」，最合适的是：",
     "options": ["数组", "链表", "最小堆", "哈希表"], "answer": 2,
     "explain": "最小堆的堆顶就是最小值，插入和取最小值都是 O(log n)。哈希表不支持有序访问。",
     "difficulty": "medium"},
    {"title": "文言实词",
     "body": "「学而时习之，不亦说乎」中「说」的意思是：",
     "options": ["说话", "劝说", "通「悦」，喜悦", "解释"],
     "answer": 2,
     "explain": "此处「说」通「悦」，读 yuè，意为喜悦。通假字在文言文里很常见。",
     "difficulty": "easy"},
    {"title": "化学计算",
     "body": "18 g 水的物质的量是多少？（H 相对原子质量 1，O 为 16）",
     "options": ["0.5 mol", "1 mol", "2 mol", "18 mol"], "answer": 1,
     "explain": "水 H₂O 的摩尔质量 = 1×2 + 16 = 18 g/mol。18 g ÷ 18 g/mol = 1 mol。",
     "difficulty": "easy"},
    {"title": "位运算",
     "body": "n & (n - 1) 这个操作的常见用途是：",
     "options": ["求 n 的阶乘", "去掉二进制最低位的 1", "判断奇偶",
                 "取 n 的相反数"],
     "answer": 1,
     "explain": "n-1 会把最低位的 1 变成 0、它右边的 0 全变 1，与 n 相与就恰好去掉那一位。常用于统计二进制里 1 的个数。",
     "difficulty": "medium"},
    {"title": "历史常识",
     "body": "科举制度正式创立于哪一朝？",
     "options": ["汉朝", "隋朝", "唐朝", "宋朝"], "answer": 1,
     "explain": "隋朝开始用考试选拔官员（隋炀帝设进士科），到唐朝才完善，通常认为确立于隋。",
     "difficulty": "medium"},
    {"title": "经济学概念",
     "body": "某商品需求价格弹性大于 1（富有弹性），降价会导致总收益：",
     "options": ["上升", "下降", "不变", "先升后降"], "answer": 0,
     "explain": "富有弹性时，降价带来的销量增长幅度大于价格下降幅度，总收益（价格×销量）上升。",
     "difficulty": "hard"},
    {"title": "英语语法",
     "body": "____ hard he tried, he could not solve the problem.",
     "options": ["However", "No matter", "Whatever", "Although"],
     "answer": 0,
     "explain": "However + 形容词/副词 + 主语 + 谓语，表示无论如何。No matter how 也可以，但 No matter 单独不行。",
     "difficulty": "hard"},
    {"title": "算法思维",
     "body": "二分查找要求输入满足什么条件？",
     "options": ["元素互不相同", "元素有序排列", "元素个数为偶数", "元素都是正数"],
     "answer": 1,
     "explain": "二分靠「中间元素与目标的大小关系」排除一半，这要求数据有序。元素可以重复。",
     "difficulty": "easy"},
]


def _daily_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS daily_challenges (
        date TEXT NOT NULL,
        grade TEXT NOT NULL DEFAULT '',
        title TEXT, body TEXT, options TEXT, answer INTEGER,
        explain TEXT, difficulty TEXT, source TEXT,
        createdAt INTEGER,
        PRIMARY KEY (date, grade)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS daily_answers (
        id TEXT PRIMARY KEY,
        date TEXT, uid TEXT, name TEXT, choice INTEGER,
        correct INTEGER, createdAt INTEGER,
        UNIQUE(date, uid)
    )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_daily_score ON daily_answers(date, correct)")
    # 学龄段：2026-12 起每日一题按学龄段分版。
    # 老库的 daily_challenges 主键只有 date（没有 grade 列），需要重建表
    # 成 PRIMARY KEY (date, grade) —— 否则同一 date 只能存一道题。
    try:
        cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(daily_challenges)").fetchall()]
        if cols and "grade" not in cols:
            # 老表没有 grade：加列 + 重建主键，桶到空 grade
            conn.execute(
                "ALTER TABLE daily_challenges ADD COLUMN grade TEXT DEFAULT ''")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS daily_challenges_new ("
                " date TEXT NOT NULL,"
                " grade TEXT NOT NULL DEFAULT '',"
                " title TEXT, body TEXT, options TEXT, answer INTEGER,"
                " explain TEXT, difficulty TEXT, source TEXT,"
                " createdAt INTEGER,"
                " PRIMARY KEY (date, grade))")
            conn.execute(
                "INSERT OR IGNORE INTO daily_challenges_new "
                "(date,grade,title,body,options,answer,explain,difficulty,source,createdAt) "
                "SELECT date, COALESCE(grade,''), title, body, options, answer, "
                "explain, difficulty, source, createdAt FROM daily_challenges")
            conn.execute("DROP TABLE daily_challenges")
            conn.execute(
                "ALTER TABLE daily_challenges_new RENAME TO daily_challenges")
    except Exception:
        pass


# 学龄段取值（每日一题按它出不同难度的题）
#   默认（未选）沿用旧行为：一道题全站共用
DAILY_GRADES = ("", "kindergarten", "p1", "p2", "p3", "p4", "p5", "p6",
                "junior", "senior", "university")


def _grade_key(grade):
    g = (grade or "").strip().lower()
    return g if g in DAILY_GRADES else ""


def daily_get(date_str, grade=""):
    """取某天某个学龄段的题（不含答案）。没有就返回 None。

    grade 为空时沿用旧行为（取 date 那一行，grade 为空）。
    """
    init()
    conn = _connect()
    _daily_tables(conn)
    gk = _grade_key(grade)
    row = conn.execute(
        "SELECT * FROM daily_challenges WHERE date=? AND COALESCE(grade,'')=?",
        (date_str, gk)).fetchone()
    if not row:
        return None
    return {
        "date": row["date"],
        "grade": row["grade"] or "",
        "title": row["title"],
        "body": row["body"],
        "options": _loads(row["options"], []),
        "difficulty": row["difficulty"] or "medium",
        "source": row["source"] or "builtin",
        # 答案不在返回值里
    }


def daily_put(date_str, title, body, options, answer, explain,
              difficulty="medium", source="builtin", grade=""):
    """写入某天某个学龄段的题。已存在就不覆盖（保证同一天同年级题目一致）。"""
    init()
    conn = _connect()
    _daily_tables(conn)
    gk = _grade_key(grade)
    if conn.execute(
            "SELECT 1 FROM daily_challenges WHERE date=? AND COALESCE(grade,'')=?",
            (date_str, gk)).fetchone():
        return False
    with _write_lock:
        conn.execute(
            "INSERT OR IGNORE INTO daily_challenges "
            "(date,title,body,options,answer,explain,difficulty,source,createdAt,grade) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (date_str, title, body, json.dumps(options, ensure_ascii=False),
             int(answer), explain or "", difficulty or "medium",
             source or "builtin", int(time.time()), gk))
    return True


def daily_answer(date_str, uid, name, choice, grade=""):
    """
    提交答案。返回 (ok, result_dict_or_error)

    result: {"correct": bool, "answer": int, "explain": str, "already": bool}
    已经答过就返回原来那次的结果（幂等），并且 already=True。
    """
    init()
    conn = _connect()
    _daily_tables(conn)
    gk = _grade_key(grade)
    row = conn.execute(
        "SELECT * FROM daily_challenges WHERE date=? AND COALESCE(grade,'')=?",
        (date_str, gk)).fetchone()
    if not row:
        return False, "今天还没有题目"
    right = int(row["answer"])
    detail = {"answer": right, "explain": row["explain"] or "",
              "title": row["title"], "focus": row["body"]}

    prev = conn.execute(
        "SELECT * FROM daily_answers WHERE date=? AND uid=?",
        (date_str, uid)).fetchone()
    if prev:
        detail["correct"] = bool(prev["correct"])
        detail["already"] = True
        detail["choice"] = int(prev["choice"])
        return True, detail

    try:
        choice = int(choice)
    except (TypeError, ValueError):
        return False, "选项无效"
    opts = _loads(row["options"], [])
    if choice < 0 or choice >= len(opts):
        return False, "选项无效"

    correct = (choice == right)
    with _write_lock:
        conn.execute(
            "INSERT OR IGNORE INTO daily_answers "
            "(id,date,uid,name,choice,correct,createdAt) VALUES (?,?,?,?,?,?,?)",
            ("d_" + secrets.token_hex(8), date_str, uid, name or "",
             choice, 1 if correct else 0, int(time.time())))
    detail["correct"] = correct
    detail["already"] = False
    detail["choice"] = choice
    return True, detail


def daily_board(date_str, limit=20):
    """当天的答题龙虎榜：按「答对」优先、提交时间升序。"""
    init()
    conn = _connect()
    _daily_tables(conn)
    rows = conn.execute(
        "SELECT name, choice, correct, createdAt FROM daily_answers "
        "WHERE date=? ORDER BY correct DESC, createdAt ASC LIMIT ?",
        (date_str, limit)).fetchall()
    out = []
    for i, r in enumerate(rows, 1):
        out.append({
            "rank": i, "name": r["name"],
            "correct": bool(r["correct"]),
            "createdAt": r["createdAt"],
        })
    total = conn.execute(
        "SELECT COUNT(*) FROM daily_answers WHERE date=?",
        (date_str,)).fetchone()[0]
    right = conn.execute(
        "SELECT COUNT(*) FROM daily_answers WHERE date=? AND correct=1",
        (date_str,)).fetchone()[0]
    return {"list": out, "total": total, "correct": right}


def daily_my(date_str, uid):
    """我今天的答题状态"""
    init()
    conn = _connect()
    _daily_tables(conn)
    r = conn.execute(
        "SELECT * FROM daily_answers WHERE date=? AND uid=?",
        (date_str, uid)).fetchone()
    if not r:
        return None
    return {"choice": int(r["choice"]), "correct": bool(r["correct"]),
            "createdAt": r["createdAt"]}


def daily_streak(uid):
    """连续答对天数。从今天往前数，哪天没答对就停。"""
    init()
    conn = _connect()
    _daily_tables(conn)
    rows = conn.execute(
        "SELECT date, correct FROM daily_answers WHERE uid=? ORDER BY date DESC",
        (uid,)).fetchall()
    if not rows:
        return 0
    import datetime as _dt
    today = _dt.date.today()
    got = {}
    for r in rows:
        got[r["date"]] = bool(r["correct"])
    n = 0
    d = today
    while True:
        k = d.isoformat()
        if k not in got:
            # 今天还没答不算断（还没到截止时间）
            if k == today.isoformat():
                d = d - _dt.timedelta(days=1)
                continue
            break
        if not got[k]:
            break
        n += 1
        d = d - _dt.timedelta(days=1)
    return n


def daily_recent_titles(limit=6):
    """
    最近出过的题目标题。给 AI 出题时做去重用。

    只取标题不取全文 —— 喂全文占 token，而且模型只需要知道
    「最近考过哪些知识点」就能避开。
    """
    init()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT title FROM daily_challenges ORDER BY date DESC LIMIT ?",
            (int(limit),)).fetchall()
        return [r["title"] for r in rows if r["title"]]
    except Exception:
        return []


def daily_pick_builtin(date_str):
    """从内置题库里按日期稳定地挑一道（同一天永远是同一道）。"""
    if not DAILY_BUILTIN:
        return None
    # 用日期的哈希取模，保证同一天稳定、不同天分散
    idx = int(hashlib.sha256(date_str.encode("utf-8")).hexdigest()[:8], 16)
    return DAILY_BUILTIN[idx % len(DAILY_BUILTIN)]


# ================================================================ 脑图缓存
#
# 一篇帖子生成一次就够了 —— 每次点都调模型既慢又烧额度。
def _mindmap_table(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS mindmaps ("
        " postId TEXT PRIMARY KEY,"
        " code TEXT,"
        " source TEXT,"
        " createdAt INTEGER"
        ")")


def mindmap_get(post_id):
    init()
    conn = _connect()
    _mindmap_table(conn)
    row = conn.execute("SELECT code, source FROM mindmaps WHERE postId=?",
                       (post_id,)).fetchone()
    if not row:
        return None
    return {"code": row["code"] or "", "source": row["source"] or "ai"}


def mindmap_put(post_id, code, source="ai"):
    init()
    conn = _connect()
    _mindmap_table(conn)
    with _write_lock:
        conn.execute(
            "INSERT OR REPLACE INTO mindmaps (postId, code, source, createdAt)"
            " VALUES (?,?,?,?)",
            (post_id, code, source, int(time.time())))
    return True


# ================================================================ 学习仪表盘
#
# 回答三个问题：趋势、掌握度、弱点。
# 与 memory_overview 的分工：那个看「今天要做什么」，这个看「我在往哪走」。

MASTER_INTERVAL = 21      # interval >= 这个值算「已掌握」
LEARN_INTERVAL = 1        # interval >= 1 但 < MASTER 算「学习中」


def _card_table(name):
    """三套卡片存放在不同的表里，字段名一致，统一成 (table, uid_col)。"""
    return {
        "word": "word_cards",
        "text": "text_cards",
        "flash": "flashcards",
    }[name]


def learning_levels(uid):
    """
    把三套卡片按记忆强度分成三档。

    返回 {word:{mastered,learning,new,total}, text:{...}, flash:{...}, all:{...}}
    """
    init()
    conn = _connect()
    out = {}
    agg = {"mastered": 0, "learning": 0, "new": 0, "total": 0}
    for key, table in (("word", "word_cards"), ("text", "text_cards"),
                       ("flash", "flashcards")):
        row = conn.execute(
            "SELECT "
            " SUM(CASE WHEN interval >= ? THEN 1 ELSE 0 END) AS m,"
            " SUM(CASE WHEN interval >= ? AND interval < ? THEN 1 ELSE 0 END) AS l,"
            " SUM(CASE WHEN COALESCE(interval,0) < ? THEN 1 ELSE 0 END) AS n,"
            " COUNT(*) AS t "
            "FROM %s WHERE uid=?" % table,
            (MASTER_INTERVAL, LEARN_INTERVAL, MASTER_INTERVAL,
             LEARN_INTERVAL, uid)).fetchone()
        d = {
            "mastered": int(row["m"] or 0),
            "learning": int(row["l"] or 0),
            "new": int(row["n"] or 0),
            "total": int(row["t"] or 0),
        }
        out[key] = d
        for k in agg:
            agg[k] += d[k]
    out["all"] = agg
    return out


def learning_trend(uid, days=30):
    """
    最近 N 天每天的复习量和正确数。

    返回 [{"date": "2026-12-11", "count": n, "correct": n}, ...]
    没有记录的那天补 0 —— 图表需要连续的横轴，缺日期会让折线错位。
    """
    import datetime as _dt
    init()
    conn = _connect()
    today = _dt.date.today()
    start = today - _dt.timedelta(days=days - 1)
    start_ms = int(time.mktime(start.timetuple()) * 1000)
    rows = conn.execute(
        "SELECT date(createdAt/1000, 'unixepoch', 'localtime') AS d,"
        " COUNT(*) AS n, SUM(correct) AS ok "
        "FROM review_logs WHERE uid=? AND createdAt>=? GROUP BY d",
        (uid, start_ms)).fetchall()
    got = {r["d"]: (int(r["n"] or 0), int(r["ok"] or 0)) for r in rows}
    out = []
    d = start
    while d <= today:
        k = d.isoformat()
        n, ok = got.get(k, (0, 0))
        out.append({"date": k, "count": n, "correct": ok})
        d += _dt.timedelta(days=1)
    return out


def learning_weak(uid, limit=5):
    """
    找出最容易错的卡片。

    判据：复习次数 >= 2 且正确率最低。
    只复习过 1 次的卡不参与排序 —— 一次对错说明不了什么，
    否则新卡错一次就霸占弱点榜。
    """
    init()
    conn = _connect()
    # 卡片表里只有 reps / lapses，没有逐次的 correct 记录。
    # 真正的对错流水在 review_logs 里（kind + cardId + correct），
    # 所以弱点榜要从那边聚合，join 回卡片表拿标题。
    LABEL = {
        "word": ("word_cards", "word"),
        "text": ("text_cards", "title"),
        "flash": ("flashcards", "question"),
    }
    out = []
    for kind, (table, col) in LABEL.items():
        rows = conn.execute(
            "SELECT l.cardId AS id, c.%s AS label,"
            " COUNT(*) AS n, SUM(l.correct) AS ok"
            " FROM review_logs l JOIN %s c ON c.id = l.cardId"
            " WHERE l.uid=? AND l.kind=? AND c.uid=?"
            " GROUP BY l.cardId HAVING n >= 2"
            " ORDER BY (CAST(SUM(l.correct) AS REAL) / COUNT(*)) ASC, n DESC"
            " LIMIT ?" % (col, table),
            (uid, kind, uid, limit)).fetchall()
        for r in rows:
            n = int(r["n"] or 0)
            ok = int(r["ok"] or 0)
            card = conn.execute(
                "SELECT interval FROM %s WHERE id=?" % table, (r["id"],)).fetchone()
            out.append({
                "kind": kind,
                "id": r["id"],
                "label": (r["label"] or "")[:40],
                "reviews": n,
                "correct": ok,
                "rate": round(ok * 100.0 / n, 1) if n else 0,
                "interval": int(card["interval"] or 0) if card else 0,
            })
    out.sort(key=lambda x: (x["rate"], -x["reviews"]))
    return out[:limit]


def learning_streak(uid):
    """
    连续学习天数。今天没复习不算断（还没到截止时间），从昨天往前数。
    """
    import datetime as _dt
    init()
    conn = _connect()
    rows = conn.execute(
        "SELECT DISTINCT date(createdAt/1000, 'unixepoch', 'localtime') AS d "
        "FROM review_logs WHERE uid=? ORDER BY d DESC LIMIT 400", (uid,)).fetchall()
    have = {r["d"] for r in rows}
    if not have:
        return 0
    today = _dt.date.today()
    n = 0
    d = today
    if today.isoformat() not in have:
        d = today - _dt.timedelta(days=1)
    while d.isoformat() in have:
        n += 1
        d -= _dt.timedelta(days=1)
    return n


def learning_subjects(uid):
    """
    按学科方向拆解掌握度。

    单词按 book（词书）分，课文按 subject（语文/英语）分。
    错题本没有学科字段，归到「错题」一档。
    """
    init()
    conn = _connect()
    out = []
    rows = conn.execute(
        "SELECT COALESCE(NULLIF(book,''),'默认词书') AS k, COUNT(*) AS t,"
        " SUM(CASE WHEN interval >= ? THEN 1 ELSE 0 END) AS m "
        "FROM word_cards WHERE uid=? GROUP BY k", (MASTER_INTERVAL, uid)).fetchall()
    for r in rows:
        out.append({"name": "单词 · " + r["k"], "total": int(r["t"]),
                    "mastered": int(r["m"] or 0)})
    rows = conn.execute(
        "SELECT COALESCE(NULLIF(subject,''),'未分类') AS k, COUNT(*) AS t,"
        " SUM(CASE WHEN interval >= ? THEN 1 ELSE 0 END) AS m "
        "FROM text_cards WHERE uid=? GROUP BY k", (MASTER_INTERVAL, uid)).fetchall()
    for r in rows:
        out.append({"name": "课文 · " + r["k"], "total": int(r["t"]),
                    "mastered": int(r["m"] or 0)})
    row = conn.execute(
        "SELECT COUNT(*) AS t, SUM(CASE WHEN interval >= ? THEN 1 ELSE 0 END) AS m "
        "FROM flashcards WHERE uid=?", (MASTER_INTERVAL, uid)).fetchone()
    if int(row["t"] or 0):
        out.append({"name": "错题本", "total": int(row["t"]),
                    "mastered": int(row["m"] or 0)})
    for item in out:
        item["pct"] = (round(item["mastered"] * 100.0 / item["total"], 1)
                       if item["total"] else 0)
    out.sort(key=lambda x: (-x["total"]))
    return out


def learning_dashboard(uid, days=30):
    """仪表盘要的全部数据，一次查完。"""
    ov = memory_overview(uid)
    lv = learning_levels(uid)
    return {
        "overview": ov,
        "levels": lv,
        "trend": learning_trend(uid, days),
        "weak": learning_weak(uid),
        "streak": learning_streak(uid),
        "subjects": learning_subjects(uid),
    }


# ================================================================ 学习提醒
#
# 到期的卡片主动出现在通知里，省得用户每天自己去翻。
#
# 幂等的关键：一天只发一条。判据是「今天有没有发过 type=study 且
# text 里带今天日期的通知」。用日期做键而不是记忆状态，
# 这样服务重启、多进程都不会重复发。

STUDY_REMIND_TYPE = "study"


def _due_counts(uid):
    """三套卡片各自今天到期多少张"""
    init()
    conn = _connect()
    now = int(time.time() * 1000)
    out = {}
    for key, table in (("word", "word_cards"), ("text", "text_cards"),
                       ("flash", "flashcards")):
        n = conn.execute(
            "SELECT COUNT(*) FROM %s WHERE uid=? AND next_review_at<=?" % table,
            (uid, now)).fetchone()[0]
        out[key] = int(n or 0)
    out["total"] = out["word"] + out["text"] + out["flash"]
    return out


def ensure_study_reminder(uid):
    """
    今天有到期卡片就发一条提醒，一天只发一次。

    返回 (sent: bool, counts: dict)
    """
    import datetime as _dt
    if not uid:
        return False, {}
    today = _dt.date.today().isoformat()
    counts = _due_counts(uid)
    if counts["total"] <= 0:
        return False, counts

    init()
    conn = _connect()
    # 单位是**秒**，不是毫秒。
    # notifications.createdAt 存的是 int(time.time())，
    # 而卡片表的 next_review_at 存的是毫秒（两套表用的不是同一个）。
    # 这里按毫秒算过一版，createdAt >= day_start 恒为假，幂等就失效了 ——
    # 每次调用都发一条新通知。
    day_start = int(time.mktime(
        _dt.datetime.combine(_dt.date.today(), _dt.time.min).timetuple()))
    exist = conn.execute(
        "SELECT 1 FROM notifications WHERE uid=? AND type=? AND createdAt>=?"
        " LIMIT 1", (uid, STUDY_REMIND_TYPE, day_start)).fetchone()
    if exist:
        return False, counts

    parts = []
    if counts["word"]:
        parts.append("单词 %d" % counts["word"])
    if counts["text"]:
        parts.append("课文 %d" % counts["text"])
    if counts["flash"]:
        parts.append("错题 %d" % counts["flash"])
    detail = "、".join(parts)
    text = "今天有 %d 张卡到期（%s），花几分钟过一遍？" % (counts["total"], detail)

    nid = "n_" + secrets.token_hex(8)
    with _write_lock:
        conn.execute(
            "INSERT INTO notifications (id, uid, type, fromUid, fromName, postId,"
            " postTitle, replyId, text, link, readAt, createdAt)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,0,?)",
            (nid, uid, STUDY_REMIND_TYPE, "", "", "", "", "",
             text, "memory", int(time.time())))
    return True, counts


def due_summary(uid):
    """
    给顶栏小圆点用的轻量统计。不带任何写操作。
    """
    counts = _due_counts(uid)
    return {
        "word": counts["word"],
        "text": counts["text"],
        "flash": counts["flash"],
        "due": counts["total"],
    }


# ================================================================ 站点洞察
#
# 一次算完整张面板要的数据。
#
# 为什么不拆成多个接口：每个面板块都要扫表，拆开就是七八次往返 +
# 七八次全表扫描。这里共用一个连接、一次请求返回。

# 毫秒时间戳的表
_MS_TABLES = ("posts", "replies", "focus_sessions", "review_logs")
# 秒时间戳的表
_SEC_TABLES = ("checkins", "daily_answers", "points_ledger")


def _acct_users():
    """
    读账号表。db.py 不 import accounts —— accounts 反过来 import db，
    顶层互相 import 会成环。所以这里在函数内 import。
    """
    try:
        import accounts as _acct
        return _acct.load_users() or {}
    except Exception:
        return {}


def _day_expr(col, unit):
    """把时间戳列转成本地日期字符串，unit: 'ms' | 's'"""
    if unit == "ms":
        return ("strftime('%%Y-%%m-%%d', %s/1000, 'unixepoch', 'localtime')" % col)
    return ("strftime('%%Y-%%m-%%d', %s, 'unixepoch', 'localtime')" % col)


def _fill_days(rows, days, key="day"):
    """
    把 GROUP BY 出来的稀疏日期补成连续序列。

    没有数据的日子必须补 0 —— 否则前端折线图会把 12-01 和 12-05
    直接连起来，看起来中间一直在活动。
    """
    import datetime as _dt
    today = _dt.date.today()
    buckets = {}
    for r in rows:
        buckets[r[key]] = r
    out = []
    for i in range(days - 1, -1, -1):
        d = (today - _dt.timedelta(days=i)).isoformat()
        hit = buckets.get(d)
        if hit:
            out.append(dict(hit))
        else:
            out.append({key: d, "n": 0, "uv": 0})
    return out


def site_insights(days=30):
    """
    整张洞察面板的数据。

    days 会被夹在 7..180。返回结构见 README 的「站点洞察」一节。
    """
    init()
    try:
        days = max(7, min(180, int(days)))
    except (TypeError, ValueError):
        days = 30
    import time as _t
    now = int(_t.time())
    # 起点对齐到本地零点，否则「近 7 天」会从 6.4 天前开始算
    import datetime as _dt
    start_local = _dt.datetime.combine(
        _dt.date.today() - _dt.timedelta(days=days - 1), _dt.time.min)
    start_s = int(_t.mktime(start_local.timetuple()))
    start_ms = start_s * 1000

    conn = _connect()
    out = {"days": days, "since": start_s}

    # ---------------- KPI：总量（不随时间窗变）
    def one(sql, args=()):
        v = conn.execute(sql, args).fetchone()[0]
        return int(v or 0)

    kpi = {
        "posts": one("SELECT COUNT(*) FROM posts"),
        "replies": one("SELECT COUNT(*) FROM replies"),
        "users": 0,
        "tags": 0,
        "focusMinutes": one("SELECT SUM(minutes) FROM focus_sessions WHERE done=1"),
        "reviews": one("SELECT COUNT(*) FROM review_logs"),
        "points": one("SELECT SUM(delta) FROM points_ledger"),
        "checkins": one("SELECT COUNT(*) FROM checkins"),
    }
    # 用户数走 accounts.json，不在 SQLite 里
    try:
        users = _acct_users()
        kpi["users"] = len(users)
    except Exception:
        pass
    # 标签去重：tags 存 JSON 数组，只能读出来在 Python 里 set
    try:
        rows = conn.execute("SELECT tags FROM posts").fetchall()
        seen = set()
        for r in rows:
            import json as _json
            try:
                for t in (_json.loads(r["tags"]) or []):
                    if t:
                        seen.add(str(t).lower())
            except Exception:
                pass
        kpi["tags"] = len(seen)
    except Exception:
        pass
    out["kpi"] = kpi

    # ---------------- 时间窗内的增量
    win = {
        "posts": one("SELECT COUNT(*) FROM posts WHERE createdAt>=?", (start_ms,)),
        "replies": one("SELECT COUNT(*) FROM replies WHERE createdAt>=?", (start_ms,)),
        "reviews": one("SELECT COUNT(*) FROM review_logs WHERE createdAt>=?", (start_ms,)),
        "focusMinutes": one("SELECT SUM(minutes) FROM focus_sessions"
                            " WHERE done=1 AND startedAt>=?", (start_ms,)),
        "checkins": one("SELECT COUNT(*) FROM checkins WHERE createdAt>=?", (start_s,)),
        "points": one("SELECT SUM(delta) FROM points_ledger WHERE createdAt>=?", (start_s,)),
    }
    out["window"] = win

    # ---------------- 每日发帖 / 回复
    dp = conn.execute(
        "SELECT %s AS day, COUNT(*) n FROM posts WHERE createdAt>=?"
        " GROUP BY day" % _day_expr("createdAt", "ms"), (start_ms,)).fetchall()
    dr = conn.execute(
        "SELECT %s AS day, COUNT(*) n FROM replies WHERE createdAt>=?"
        " GROUP BY day" % _day_expr("createdAt", "ms"), (start_ms,)).fetchall()
    pmap = {r["day"]: int(r["n"]) for r in dp}
    rmap = {r["day"]: int(r["n"]) for r in dr}
    daily = _fill_days([{"day": d, "n": 0} for d in pmap], days)
    for item in daily:
        d = item["day"]
        item["posts"] = pmap.get(d, 0)
        item["replies"] = rmap.get(d, 0)
        item["n"] = item["posts"] + item["replies"]
    out["daily"] = daily

    # ---------------- 活跃热力图：每天「几个人」×「多少事」
    #
    # 三张表合并算。UNION ALL 之后按 (day, uid) 去重，
    # 再 GROUP BY day 拿 uv 和总事件数。
    act_sql = """
      SELECT day, COUNT(DISTINCT uid) uv, COUNT(*) n FROM (
        SELECT %s AS day, uid FROM posts WHERE createdAt>=?
        UNION ALL
        SELECT %s AS day, uid FROM replies WHERE createdAt>=?
        UNION ALL
        SELECT %s AS day, uid FROM focus_sessions WHERE startedAt>=?
        UNION ALL
        SELECT %s AS day, uid FROM review_logs WHERE createdAt>=?
        UNION ALL
        SELECT %s AS day, uid FROM checkins WHERE createdAt>=?
      ) GROUP BY day
    """ % (
        _day_expr("createdAt", "ms"), _day_expr("createdAt", "ms"),
        _day_expr("startedAt", "ms"), _day_expr("createdAt", "ms"),
        _day_expr("createdAt", "s"),
    )
    act = conn.execute(act_sql, (start_ms, start_ms, start_ms, start_ms,
                                 start_s)).fetchall()
    amap = {r["day"]: r for r in act}
    heat = []
    for i in range(days - 1, -1, -1):
        d = (_dt.date.today() - _dt.timedelta(days=i)).isoformat()
        r = amap.get(d)
        heat.append({
            "day": d,
            "uv": int(r["uv"]) if r else 0,
            "n": int(r["n"]) if r else 0,
        })
    out["heat"] = heat

    # ---------------- 分类分布（环形图 1）
    cats = conn.execute(
        "SELECT COALESCE(category,'general') c, COUNT(*) n FROM posts"
        " GROUP BY c ORDER BY n DESC").fetchall()
    out["categories"] = [{"key": r["c"], "n": int(r["n"])} for r in cats]

    # ---------------- 学习方式分布（环形图 2）
    #
    # 四种卡各自一张表，不是同一个 kind 字段，只能查四次。
    kinds = []
    for key, table in (("word", "word_cards"), ("text", "text_cards"),
                       ("flash", "flashcards")):
        n = one("SELECT COUNT(*) FROM %s" % table)
        if n:
            kinds.append({"key": key, "n": n})
    n = one("SELECT COUNT(*) FROM daily_answers")
    if n:
        kinds.append({"key": "daily", "n": n})
    # 按数量降序 —— 前端环形图希望大的在前，测试也断言了降序。
    kinds.sort(key=lambda x: x["n"], reverse=True)
    out["studyKinds"] = kinds

    # ---------------- 帖子类型（环形图 3）：讨论 / 提问 / 已解决
    kind_rows = conn.execute(
        "SELECT COALESCE(kind,'discuss') k,"
        " SUM(CASE WHEN solvedAt>0 THEN 1 ELSE 0 END) solved,"
        " COUNT(*) n FROM posts GROUP BY k").fetchall()
    kp = {"discuss": 0, "question": 0, "solved": 0}
    for r in kind_rows:
        if r["k"] == "question":
            kp["question"] += int(r["n"]) - int(r["solved"] or 0)
            kp["solved"] += int(r["solved"] or 0)
        else:
            kp["discuss"] += int(r["n"])
    out["postKinds"] = [{"key": k, "n": v} for k, v in kp.items() if v]

    # ---------------- 标签 Top 12
    #
    # 标签存在 JSON 数组里，SQL 侧拆不开，只能取出来在 Python 里数。
    # 这里的成本是「帖子数量 × 每帖标签数」，几千帖是毫秒级。
    import json as _json
    tag_count = {}
    for r in conn.execute("SELECT tags FROM posts WHERE createdAt>=?",
                          (start_ms,)).fetchall():
        try:
            for t in (_json.loads(r["tags"]) or []):
                t = str(t).strip().lower()
                if t:
                    tag_count[t] = tag_count.get(t, 0) + 1
        except Exception:
            pass
    top_tags = sorted(tag_count.items(), key=lambda kv: (-kv[1], kv[0]))[:12]
    out["topTags"] = [{"key": k, "n": v} for k, v in top_tags]

    # ---------------- 作者 Top 12
    authors = conn.execute(
        "SELECT uid, name, COUNT(*) n FROM posts WHERE createdAt>=?"
        " GROUP BY uid ORDER BY n DESC, name LIMIT 12", (start_ms,)).fetchall()
    out["topAuthors"] = [{"uid": r["uid"], "name": r["name"] or "匿名",
                          "n": int(r["n"])} for r in authors]

    # ---------------- 分类 Top 12（横向条形）
    subs = conn.execute(
        "SELECT COALESCE(category,'general') c, COUNT(*) n,"
        " SUM(length(body)) chars FROM posts WHERE createdAt>=?"
        " GROUP BY c ORDER BY n DESC LIMIT 12", (start_ms,)).fetchall()
    out["topCategories"] = [{"key": r["c"], "n": int(r["n"]),
                             "chars": int(r["chars"] or 0)} for r in subs]

    # ---------------- 最近活跃的帖子（底部卡墙）
    recent = conn.execute(
        "SELECT id, title, name, uid, category, replyCount, createdAt,"
        " lastReplyAt, kind, solvedAt, COALESCE(length(body),0) chars"
        " FROM posts ORDER BY lastReplyAt DESC, createdAt DESC LIMIT 12").fetchall()
    out["recentPosts"] = [{
        "id": r["id"], "title": r["title"], "name": r["name"] or "匿名",
        "uid": r["uid"], "category": r["category"],
        "replyCount": int(r["replyCount"] or 0),
        "createdAt": int(r["createdAt"] or 0),
        "lastReplyAt": int(r["lastReplyAt"] or 0),
        "kind": r["kind"] or "discuss",
        "solved": int(r["solvedAt"] or 0) > 0,
        "chars": int(r["chars"] or 0),
    } for r in recent]

    # ---------------- 排行榜：积分 / 专注 / 复习
    # 这三张排行榜表都只有 uid，没有 name —— 用户名在 accounts.json 里。
    # 一次性建一张 uid -> name 的表，免得每行去查一次文件。
    names = {}
    try:
        for _uid, _u in (_acct_users() or {}).items():
            names[_uid] = _u.get("name") or "匿名"
    except Exception:
        pass

    def _rank(sql, args=()):
        rows = conn.execute(sql, args).fetchall()
        return [{"uid": r["uid"], "name": names.get(r["uid"], "匿名"),
                 "n": int(r["n"] or 0)} for r in rows]

    out["topPoints"] = _rank(
        "SELECT uid, SUM(delta) n FROM points_ledger"
        " WHERE delta>0 GROUP BY uid ORDER BY n DESC LIMIT 8")
    out["topFocus"] = _rank(
        "SELECT uid, SUM(minutes) n FROM focus_sessions"
        " WHERE done=1 GROUP BY uid ORDER BY n DESC LIMIT 8")
    out["topReviews"] = _rank(
        "SELECT uid, COUNT(*) n FROM review_logs"
        " GROUP BY uid ORDER BY n DESC LIMIT 8")

    return out


# ================================================================ 智能组卷
def quiz_paper_add(uid, topic, title, questions):
    """服务端生成并保存卷子（含答案）。返回 (ok, paper 或错误)。"""
    if not uid:
        return False, "缺少用户"
    qs = questions or []
    if not isinstance(qs, list) or not (1 <= len(qs) <= 10):
        return False, "卷子没有题目"
    clean = []
    for q in qs:
        if not isinstance(q, dict) or not isinstance(q.get("question"), str) or not q["question"].strip():
            return False, "题目格式不对"
        opts = q.get("options")
        if not isinstance(opts, list) or not (2 <= len(opts) <= 4):
            return False, "选项数量不对"
        opts = [str(o).strip()[:200] for o in opts]
        try:
            ans = int(q.get("answer"))
        except (TypeError, ValueError):
            return False, "答案下标不对"
        if ans < 0 or ans >= len(opts):
            return False, "答案越界"
        clean.append({"question": q["question"].strip()[:500], "options": opts,
                      "answer": ans, "explain": str(q.get("explain") or "")[:400],
                      "source": str(q.get("source") or "ai")[:20]})
    now = int(time.time() * 1000)
    pid = "p_" + secrets.token_hex(8)
    with _write_lock:
        conn = _connect()
        conn.execute(
            "INSERT INTO quiz_papers (id, uid, topic, title, questions, createdAt) "
            "VALUES (?,?,?,?,?,?)",
            (pid, uid, (topic or "")[:100], (title or "")[:120],
             json.dumps(clean, ensure_ascii=False), now))
    return True, {"id": pid, "topic": (topic or "")[:100], "title": (title or "")[:120],
                  "questions": clean, "createdAt": now}


def quiz_paper_get(uid, pid):
    """内部用：取完整卷子（仅限服务端批改/列表，绝不直接回传前端）。"""
    try:
        row = _connect().execute(
            "SELECT * FROM quiz_papers WHERE id=? AND uid=?", (pid, uid)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["questions"] = json.loads(d.get("questions") or "[]")
        d["answers"] = json.loads(d.get("answers") or "[]") if d.get("answers") else []
        return d
    except Exception:
        return None


def quiz_paper_public(uid, pid):
    """给前端：去掉正确答案与解析，只保留题目与选项。"""
    d = quiz_paper_get(uid, pid)
    if not d:
        return None
    public = []
    for q in d.get("questions") or []:
        public.append({"question": q.get("question", ""), "options": q.get("options") or []})
    return {"id": d.get("id"), "topic": d.get("topic", ""), "title": d.get("title", ""),
            "questions": public, "score": d.get("score", -1),
            "doneAt": d.get("doneAt", 0), "createdAt": d.get("createdAt", 0)}


def quiz_paper_list(uid, limit=20):
    try:
        rows = _connect().execute(
            "SELECT * FROM quiz_papers WHERE uid=? ORDER BY createdAt DESC LIMIT ?",
            (uid, int(limit))).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["questions"] = [{"question": q.get("question", ""),
                               "options": q.get("options") or []}
                              for q in json.loads(d.get("questions") or "[]")]
            d["answers"] = json.loads(d.get("answers") or "[]") if d.get("answers") else []
            out.append(d)
        return out
    except Exception:
        return []


def quiz_paper_submit(uid, pid, answers):
    """批改卷子：answers 是用户选的下标数组。返回 (ok, 结果)。"""
    import hashlib
    if not isinstance(answers, list) or len(answers) > 10:
        return False, "答案格式不对"
    with _write_lock:
        p = quiz_paper_get(uid, pid)
        if not p:
            return False, "卷子不存在"
        if p.get("score") is not None and int(p.get("score", -1)) >= 0:
            return False, "这份卷子已经提交过了"
        qs = p.get("questions") or []
        total = len(qs)
        ans, right, wrong_idx = [], 0, []
        for i, q in enumerate(qs):
            got = answers[i] if i < len(answers) else -1
            if isinstance(got, bool) or not isinstance(got, int) or got < 0 or got >= len(q.get("options") or []):
                got = -1
            ans.append(got)
            if got == int(q.get("answer", 0)):
                right += 1
            else:
                wrong_idx.append(i)
        score = int(round(100.0 * right / total)) if total else 0
        now = int(time.time() * 1000)
        cur = _connect().execute(
            "UPDATE quiz_papers SET answers=?, score=?, doneAt=? "
            "WHERE id=? AND uid=? AND score < 0",
            (json.dumps(ans), score, now, pid, uid))
        if cur.rowcount != 1:
            return False, "这份卷子已经提交过了"
        # 同 uid+paper+题目 用带前缀的题目文本去重；重复提交不会复制卡片。
        added = 0
        for i in wrong_idx:
            q = qs[i]
            try:
                opts = q.get("options") or []
                ans_idx = int(q.get("answer", 0))
                right_text = "正确答案：" + str(opts[ans_idx]) if 0 <= ans_idx < len(opts) else "（无选项）"
                qtext = "【组卷 " + pid + "】" + str(q.get("question", ""))[:900]
                ok2, card = flash_add(uid, qtext, right_text)
                if ok2 and not (isinstance(card, dict) and card.get("duplicate")):
                    added += 1
            except Exception:
                pass
    return True, {"score": score, "right": right, "total": total,
                  "wrong": wrong_idx, "flashcards_added": added}


# ================================================================ 帖子知识点
def post_concepts_set(post_id, concepts):
    """替换一篇帖子的知识点。"""
    init()
    cs, seen = [], set()
    for c in (concepts or [])[:10]:
        if not isinstance(c, str):
            continue
        c = " ".join(c.split())[:60]
        key = c.casefold()
        if len(c) >= 2 and key not in seen:
            seen.add(key)
            cs.append(c)
    now = int(time.time() * 1000)
    with _write_lock:
        conn = _connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM post_concepts WHERE postId=?", (post_id,))
            for c in cs:
                conn.execute(
                    "INSERT OR IGNORE INTO post_concepts (postId, concept, createdAt) "
                    "VALUES (?,?,?)", (post_id, c, now))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


def post_concepts_drop(post_id):
    init()
    with _write_lock:
        conn = _connect()
        conn.execute("DELETE FROM post_concepts WHERE postId=?", (post_id,))
        conn.execute("DELETE FROM ai_cache WHERE postId=? AND tool='tags'", (post_id,))


def post_concepts_get(post_id):
    try:
        rows = _connect().execute(
            "SELECT concept FROM post_concepts WHERE postId=? ORDER BY concept",
            (post_id,)).fetchall()
        return [r["concept"] for r in rows]
    except Exception:
        return []


def post_concepts_search(concept, limit=10):
    """按知识点找帖子（供推荐 / 图谱复用）。"""
    try:
        rows = _connect().execute(
            "SELECT DISTINCT postId FROM post_concepts WHERE lower(concept)=? LIMIT ?",
            (" ".join((concept or "").split()).casefold(), int(limit))).fetchall()
        return [r["postId"] for r in rows]
    except Exception:
        return []


# ================================================================ 作文批改
def feedback_get(uid, h):
    try:
        row = _connect().execute(
            "SELECT data, createdAt FROM ai_feedback WHERE uid=? AND hash=?",
            (uid, h)).fetchone()
        if not row:
            return None
        return {"data": json.loads(row["data"] or "{}"), "at": row["createdAt"]}
    except Exception:
        return None


def feedback_put(uid, h, data):
    init()
    with _write_lock:
        _connect().execute(
            "INSERT INTO ai_feedback (uid, hash, data, createdAt) VALUES (?,?,?,?) "
            "ON CONFLICT(uid, hash) DO UPDATE SET data=excluded.data, "
            "createdAt=excluded.createdAt",
            (uid, h, json.dumps(data, ensure_ascii=False),
             int(time.time() * 1000)))


# ================================================================ 学习路线图
def roadmap_add(uid, goal, weeks):
    now = int(time.time() * 1000)
    rid = "r_" + secrets.token_hex(8)
    with _write_lock:
        _connect().execute(
            "INSERT INTO study_roadmaps (id, uid, goal, weeks, createdAt) "
            "VALUES (?,?,?,?,?)",
            (rid, uid, (goal or "")[:200],
             json.dumps(weeks or [], ensure_ascii=False), now))
    return {"id": rid, "goal": goal, "weeks": weeks or [], "done": [],
            "createdAt": now}


def roadmap_get(uid, rid):
    try:
        row = _connect().execute(
            "SELECT * FROM study_roadmaps WHERE id=? AND uid=?", (rid, uid)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["weeks"] = json.loads(d.get("weeks") or "[]")
        d["done"] = json.loads(d.get("done") or "[]")
        return d
    except Exception:
        return None


def roadmap_list(uid, limit=20):
    try:
        rows = _connect().execute(
            "SELECT * FROM study_roadmaps WHERE uid=? ORDER BY createdAt DESC LIMIT ?",
            (uid, int(limit))).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["weeks"] = json.loads(d.get("weeks") or "[]")
            d["done"] = json.loads(d.get("done") or "[]")
            out.append(d)
        return out
    except Exception:
        return []


def roadmap_toggle(uid, rid, step):
    """打勾/取消一步。step 是 "weekIndex-taskIndex" 字符串。"""
    with _write_lock:
        r = roadmap_get(uid, rid)
        if not r:
            return False, "路线图不存在"
        try:
            step = int(step)
        except (TypeError, ValueError):
            return False, "步骤下标不对"
        valid = [wi * 10 + ti for wi, wk in enumerate(r.get("weeks") or [])
                 for ti in range(len(wk.get("tasks") or []))]
        if step not in valid:
            return False, "步骤不存在"
        done = list(r.get("done") or [])
        done = sorted(s for s in done if s in valid and s != step)
        if step not in (r.get("done") or []):
            done.append(step)
        _connect().execute(
            "UPDATE study_roadmaps SET done=? WHERE id=? AND uid=?",
            (json.dumps(sorted(done)), rid, uid))
        return True, {"done": sorted(done)}


def roadmap_delete(uid, rid):
    with _write_lock:
        _connect().execute(
            "DELETE FROM study_roadmaps WHERE id=? AND uid=?", (rid, uid))
    return True, None
