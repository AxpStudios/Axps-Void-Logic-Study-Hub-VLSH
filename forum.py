# -*- coding: utf-8 -*-
"""
VLSH - 数据层

纯 JSON 文件存储：先写 .tmp 再 os.replace，避免写一半崩溃留下坏文件。
帖子与留言分文件，避免每次读留言都要载入全部帖子。

data/posts.json
{
  "p_xxxx": {
    "id": "p_xxxx", "title": "...", "body": "...", "category": "math",
    "tags": ["..."], "uid": "u...", "name": "...",
    "createdAt": 0, "updatedAt": 0, "replyCount": 0,
    "lastReplyAt": 0, "pinned": false, "locked": false
  }
}

data/replies.json
{ "p_xxxx": [ {"id": "r_xxxx", "uid": "...", "name": "...", "body": "...", "createdAt": 0} ] }
"""
import hashlib
import json
import os
import re
import secrets
import threading
import time

import content_policy as cp
import db

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
# 旧版的 JSON 文件路径只用于「首次启动时迁移」，不再作为主存储
POSTS_FILE = os.path.join(DATA_DIR, "posts.json")
REPLIES_FILE = os.path.join(DATA_DIR, "replies.json")

_lock = threading.RLock()

TITLE_MAX = 80
BODY_MAX = 20000
REPLY_MAX = 4000
TAG_LEN_MAX = 16
MAX_TAGS = 6
MAX_POSTS = 20000

# 图片：存成相对路径 uploads/<文件名>，由 serve.py 提供静态访问
MAX_IMAGES = 9               # 每篇帖子最多几张图
MAX_VIDEOS = 1               # 每个帖子/留言最多几个视频
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_VIDEO_BYTES = 80 * 1024 * 1024

# 图片与视频共用一套文件名规则：随机 hex + 白名单扩展名
IMG_NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}\.(jpg|jpeg|png|gif|webp)$")
MEDIA_NAME_RE = re.compile(
    r"^[A-Za-z0-9_\-]{1,64}\.(jpg|jpeg|png|gif|webp|mp4|webm|ogg)$")
VIDEO_NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}\.(mp4|webm|ogg)$")
# 附件统一以 .bin 落盘（详见 attachments.py 的说明）
FILE_NAME_RE = re.compile(r"^[a-f0-9]{24}\.bin$")

# 分类：固定表，前端用同一份渲染标签。
# 结构：(id, 名称, 学科方向)  direction = "sci" 理科 / "art" 文科 / "" 通用
CATEGORIES = [
    # ---- 通用
    ("general", "综合讨论", ""),
    ("ask", "求助提问", ""),
    ("note", "学习笔记", ""),
    ("exam", "考试经验", ""),
    ("resource", "资料分享", ""),

    # ---- 理科
    ("math", "数学", "sci"),
    ("physics", "物理", "sci"),
    ("chemistry", "化学", "sci"),
    ("biology", "生物", "sci"),
    ("geo", "地理", "sci"),
    ("cs", "计算机", "sci"),
    ("eng", "工程与技术", "sci"),
    ("med", "医学", "sci"),

    # ---- 文科
    ("lang", "语文/汉语", "art"),
    ("english", "英语", "art"),
    ("foreign", "其他外语", "art"),
    ("history", "历史", "art"),
    ("politics", "政治", "art"),
    ("philosophy", "哲学", "art"),
    ("law", "法学", "art"),
    ("econ", "经济", "art"),
    ("literature", "文学", "art"),
    ("art", "艺术", "art"),
    ("psych", "心理学", "art"),
]
CATEGORY_IDS = {c[0] for c in CATEGORIES}
CATEGORY_NAMES = {c[0]: c[1] for c in CATEGORIES}


def category_list():
    """给前端用的结构：带方向，方便分组显示"""
    return [{"id": cid, "name": cname, "dir": cdir} for cid, cname, cdir in CATEGORIES]


def category_counts():
    """每个分类有多少帖子（用于分类标签上的数字）"""
    return db.category_counts()

TAG_RE = re.compile(r"^[\w\u4e00-\u9fa5\-]{1,%d}$" % TAG_LEN_MAX)


# ---------------------------------------------------------------- storage
# 实际存储交给 db.py（SQLite + WAL）。这里只保留初始化入口和数量上限。
def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)
    db.init()


def now_ms():
    return int(time.time() * 1000)


def _clean(text, limit):
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > limit:
        text = text[:limit]
    return text


def parse_tags(raw):
    """接受 list 或逗号/空格分隔的字符串，返回去重后的标签列表。"""
    if isinstance(raw, str):
        parts = re.split(r"[,，\s]+", raw)
    elif isinstance(raw, (list, tuple)):
        parts = list(raw)
    else:
        parts = []
    out, seen = [], set()
    for p in parts:
        p = str(p).strip().lstrip("#")
        if not p or not TAG_RE.match(p):
            continue
        low = p.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(p)
        if len(out) >= MAX_TAGS:
            break
    return out


def normalize_images(raw):
    """把前端传来的图片列表规整成 [{name, w, h}]；非法项直接丢掉"""
    out = []
    if not isinstance(raw, (list, tuple)):
        return out
    for it in raw:
        if len(out) >= MAX_IMAGES:
            break
        if isinstance(it, str):
            name, w, h = it, 0, 0
        elif isinstance(it, dict):
            name = str(it.get("name") or "")
            try:
                w = int(it.get("w") or 0)
                h = int(it.get("h") or 0)
            except (TypeError, ValueError):
                w = h = 0
        else:
            continue
        name = name.strip()
        # 只认我们自己生成的文件名，防止路径穿越
        if not IMG_NAME_RE.match(name):
            continue
        out.append({"name": name, "w": max(0, min(w, 20000)), "h": max(0, min(h, 20000))})
    return out


def image_url(name):
    return "/uploads/" + name


def normalize_videos(raw):
    """视频列表规整成 [{name, w, h, duration}]，只认白名单文件名"""
    out = []
    if not isinstance(raw, (list, tuple)):
        return out
    for it in raw:
        if len(out) >= MAX_VIDEOS:
            break
        if isinstance(it, str):
            name, w, h, dur = it, 0, 0, 0
        elif isinstance(it, dict):
            name = str(it.get("name") or "")
            try:
                w = int(it.get("w") or 0)
                h = int(it.get("h") or 0)
                dur = float(it.get("duration") or 0)
            except (TypeError, ValueError):
                w = h = 0
                dur = 0
        else:
            continue
        name = name.strip()
        if not VIDEO_NAME_RE.match(name):
            continue
        out.append({"name": name, "w": max(0, min(w, 20000)),
                    "h": max(0, min(h, 20000)), "duration": max(0, min(dur, 86400))})
    return out


def normalize_files(raw):
    """
    附件列表规整成 [{name, orig, ext, size, mime}]。
    只认服务端生成的 .bin 文件名，其余一律丢弃。
    """
    import attachments as att

    out = []
    if not isinstance(raw, (list, tuple)):
        return out
    for it in raw:
        if len(out) >= att.MAX_FILES:
            break
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        if not FILE_NAME_RE.match(name):
            continue
        orig = att.clean_orig(str(it.get("orig") or name))
        ext = str(it.get("ext") or "").lower()
        if ext and not ext.startswith("."):
            ext = "." + ext
        try:
            size = int(it.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if size < 0 or size > att.ATTACH_MAX:
            continue
        mime = str(it.get("mime") or att.mime_of(ext))[:100]
        out.append({"name": name, "orig": orig, "ext": ext,
                    "size": size, "mime": mime})
    return out


def file_payload(files):
    """加上下载地址和可读大小，给前端直接用。"""
    import attachments as att

    return [{"name": f["name"], "orig": f["orig"], "ext": f["ext"],
             "size": f["size"], "sizeText": att.human_size(f["size"]),
             "mime": f["mime"], "url": "/api/file/" + f["name"],
             "readable": att.is_text(f["ext"])} for f in files]


def media_payload(imgs, vids):
    return (
        [{"name": i["name"], "url": image_url(i["name"]),
          "w": i["w"], "h": i["h"]} for i in imgs],
        [{"name": v["name"], "url": image_url(v["name"]), "w": v["w"],
          "h": v["h"], "duration": v["duration"]} for v in vids],
    )


# ---------------------------------------------------------------- posts
def create_post(uid, name, title, body, category="general", tags=None,
                images=None, videos=None, files=None, kind="discuss"):
    # kind: discuss（讨论）/ question（提问）
    # 提问帖可以「采纳」答案，采纳后标题显示 [已解决]
    title = _clean(title, TITLE_MAX)
    body = _clean(body, BODY_MAX)
    imgs = normalize_images(images)
    vids = normalize_videos(videos)
    fls = normalize_files(files)
    # 允许「只有附件没有文字」的帖子
    if not title:
        return None, "标题不能为空"
    if not body and not imgs and not vids and not fls:
        return None, "内容不能为空"
    clean_tags = parse_tags(tags)
    ok, hit = cp.check_text(title, body, clean_tags)
    if not ok:
        return None, cp.reject_message(hit, "帖子")
    if category not in CATEGORY_IDS:
        category = "general"
    if db.stats()["posts"] >= MAX_POSTS:
        return None, "帖子数量已达上限"
    pid = "p_" + secrets.token_hex(6)
    ts = now_ms()
    cur_imgs, cur_vids = media_payload(imgs, vids)
    post = {
        "id": pid,
        "title": title,
        "body": body,
        "images": cur_imgs,
        "videos": cur_vids,
        "files": file_payload(fls),
        "category": category,
        "tags": clean_tags,
        "uid": uid,
        "name": name,
        "createdAt": ts,
        "updatedAt": ts,
        "replyCount": 0,
        "kind": ("question" if (kind or "").strip() == "question" else "discuss"),
        "acceptedReplyId": "",
        "solvedAt": 0,
        "lastReplyAt": ts,
        "pinned": False,
        "locked": False,
    }
    db.insert_post(post)
    return post, None


def get_post(pid):
    return db.get_post(pid)


# ---------------------------------------------------------------- AI 摘要缓存
# 摘要依赖「标题 + 正文 + 留言」。任一变化就该重算，
# 用指纹（内容哈希）判断，比记录各种脏标记简单可靠。
def summary_fingerprint(post, replies=None):
    """帖子内容 + 留言内容的 SHA1 前 16 位"""
    if replies is None:
        replies = db.list_replies(post["id"]) if post else []
    parts = [
        post.get("title", "") if post else "",
        post.get("body", "") if post else "",
        "\x00".join(r.get("body", "") for r in (replies or [])),
        "\x00".join(r.get("id", "") for r in (replies or [])),
    ]
    raw = "\x01".join(parts).encode("utf-8", "replace")
    return hashlib.sha1(raw).hexdigest()[:16]


def get_cached_summary(pid):
    """有缓存返回 {text, model, at}，没有返回 None"""
    p = db.get_post(pid)
    if not p:
        return None
    fp = summary_fingerprint(p)
    return db.get_ai_summary(pid, fp)


def cache_summary(pid, text, model):
    p = db.get_post(pid)
    if not p:
        return
    db.save_ai_summary(pid, text, model, summary_fingerprint(p))


def list_posts(q="", category="", tag="", author="", page=1, size=20, sort="active"):
    """sort: 'active'（最后回复）| 'new'（发帖时间）| 'hot'（回复数）"""
    return db.list_posts(q=q, category=category, tag=tag, author=author,
                         page=page, size=size, sort=sort)


def update_post(pid, uid, role=None, title=None, body=None, category=None, tags=None,
                pinned=None, locked=None, moderated=None, images=None,
                videos=None):
    """role: 'admin' / 'owner' / None；moderated=True 时跳过内容过滤（后台改稿）"""
    is_admin = role in ("admin", "owner")
    p = get_post(pid)
    if not p:
        return None, "帖子不存在"
    owner = (p["uid"] == uid)
    if not owner and not is_admin:
        return None, "无权修改"
    if p.get("locked") and not is_admin:
        return None, "帖子已锁定"

    nt = _clean(title, TITLE_MAX) if title is not None else None
    nb = _clean(body, BODY_MAX) if body is not None else None
    ntags = parse_tags(tags) if tags is not None else None
    if not moderated:
        ok, hit = cp.check_text([nt] if nt else [], [nb] if nb else [],
                                ntags if ntags is not None else [])
        if not ok:
            return None, cp.reject_message(hit, "帖子")

    patch = {}
    if nt is not None:
        if not nt:
            return None, "标题不能为空"
        patch["title"] = nt
    if nb is not None:
        patch["body"] = nb
    if images is not None:
        patch["images"] = [{"name": i["name"], "url": image_url(i["name"]),
                            "w": i["w"], "h": i["h"]}
                           for i in normalize_images(images)]
    if videos is not None:
        patch["videos"] = [{"name": v["name"], "url": image_url(v["name"]),
                            "w": v["w"], "h": v["h"], "duration": v["duration"]}
                           for v in normalize_videos(videos)]
    # 正文、图片、视频不能同时清空（用更新后的有效值判断）
    final_body = patch.get("body", p.get("body", ""))
    final_imgs = patch.get("images", p.get("images") or [])
    final_vids = patch.get("videos", p.get("videos") or [])
    if not final_body and not final_imgs and not final_vids:
        return None, "内容不能为空"
    if ntags is not None:
        patch["tags"] = ntags
    if category is not None and category in CATEGORY_IDS:
        patch["category"] = category
    if is_admin:
        if pinned is not None:
            patch["pinned"] = bool(pinned)
        if locked is not None:
            patch["locked"] = bool(locked)
    patch["updatedAt"] = now_ms()
    db.update_post_row(pid, patch)
    # 标题/正文/标签变了：旧知识点和 AI 缓存作废，重新生成。
    if any(k in patch for k in ("title", "body", "tags")):
        db.post_concepts_drop(pid)
        db.ai_cache_drop_post(pid)
    return get_post(pid), None


def delete_post(pid, uid, role=None):
    is_admin = role in ("admin", "owner")
    p = get_post(pid)
    if not p:
        return False, "帖子不存在"
    if p["uid"] != uid and not is_admin:
        return False, "无权删除"
    db.post_concepts_drop(pid)
    db.ai_cache_drop_post(pid)
    db.delete_post_row(pid)      # 外键级联删留言
    return True, None


# ---------------------------------------------------------------- replies
def add_reply(pid, uid, name, body, images=None, videos=None):
    body = _clean(body, REPLY_MAX)
    imgs = normalize_images(images)
    vids = normalize_videos(videos)
    if not body and not imgs and not vids:
        return None, "留言不能为空"
    ok, hit = cp.check_text(body)
    if not ok:
        return None, cp.reject_message(hit, "留言")
    p = get_post(pid)
    if not p:
        return None, "帖子不存在"
    if p.get("locked"):
        return None, "帖子已锁定，不能留言"
    cur_imgs, cur_vids = media_payload(imgs, vids)
    item = {"id": "r_" + secrets.token_hex(6), "postId": pid, "uid": uid,
            "name": name, "body": body, "createdAt": now_ms(),
            "images": cur_imgs, "videos": cur_vids}
    db.insert_reply(item)
    db.refresh_reply_stats(pid)
    return item, None


def list_replies(pid):
    return db.list_replies(pid)


def delete_reply(pid, rid, uid, role=None):
    is_admin = role in ("admin", "owner")
    r = db.get_reply(rid)
    if not r or r.get("postId") != pid:
        return False, "留言不存在"
    if r.get("uid") != uid and not is_admin:
        return False, "无权删除"
    db.delete_reply_row(rid)
    db.refresh_reply_stats(pid)
    return True, None


# ---------------------------------------------------------------- admin backend
def admin_list_posts(q="", category="", page=1, size=30):
    """后台用：带正文，按发帖时间倒序"""
    items = db.all_posts()
    ql = (q or "").strip().lower()
    cat = (category or "").strip()
    if cat and cat != "all":
        items = [p for p in items if p.get("category") == cat]
    if ql:
        items = [p for p in items
                 if ql in (p.get("title", "") + "\n" + p.get("body", "") + "\n" +
                           p.get("name", "")).lower()]
    items.sort(key=lambda p: p.get("createdAt", 0), reverse=True)
    try:
        size = max(1, min(100, int(size)))
    except (TypeError, ValueError):
        size = 30
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    total = len(items)
    pages = max(1, (total + size - 1) // size)
    page = min(page, pages)
    start = (page - 1) * size
    return {"posts": items[start:start + size], "total": total,
            "page": page, "pages": pages, "size": size}


def admin_list_replies(page=1, size=50):
    """后台用：所有留言平铺，带所属帖子标题"""
    rows = db.all_replies_with_post()
    try:
        size = max(1, min(100, int(size)))
    except (TypeError, ValueError):
        size = 50
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    total = len(rows)
    pages = max(1, (total + size - 1) // size)
    page = min(page, pages)
    start = (page - 1) * size
    return {"replies": rows[start:start + size], "total": total,
            "page": page, "pages": pages}


def purge_forbidden():
    """按词表扫一遍：删掉命中娱乐/游戏词的帖子与留言（站长专用）"""
    removed_posts, removed_replies = [], []
    for p in db.all_posts():
        pid = p["id"]
        ok, hit = cp.check_text(p.get("title", ""), p.get("body", ""), p.get("tags", []))
        if not ok:
            removed_posts.append({"id": pid, "title": p.get("title", ""), "hit": hit})
            db.post_concepts_drop(pid)
            db.ai_cache_drop_post(pid)
            db.delete_post_row(pid)
            continue
        for r in db.list_replies(pid):
            ok2, hit2 = cp.check_text(r.get("body", ""))
            if not ok2:
                removed_replies.append({"id": r.get("id"), "postId": pid,
                                        "body": r.get("body", "")[:60], "hit": hit2})
                db.delete_reply_row(r["id"])
        db.refresh_reply_stats(pid)
    return {"posts": removed_posts, "replies": removed_replies}


def clear_all_content():
    """清空全部帖子与留言（站长专用）"""
    return db.clear_all()


def all_media_names():
    """当前被引用的图片/视频文件名，用于清理孤儿文件"""
    return db.all_media_names()


# ---------------------------------------------------------------- stats
def site_stats():
    st = db.stats()
    return {
        "posts": st["posts"],
        "replies": st["replies"],
        "images": st["images"],
        "videos": st["videos"],
        "authors": st["authors"],
        "activeWeek": st["activeWeek"],
        "hotTags": [{"tag": t, "count": n} for t, n in db.hot_tags()],
        "categories": category_list(),
        "categoryCounts": category_counts(),
    }
