# -*- coding: utf-8 -*-
"""帖子历史版本与行级差异（unified diff，纯 Python）。"""
import difflib
import json
import time

import db


def list_revisions(pid):
    db.init()
    rows = db._connect().execute("SELECT * FROM post_revisions WHERE postId=? ORDER BY version DESC", (pid,)).fetchall()
    out = []
    for r in rows:
        out.append({"version": r["version"], "title": r["title"], "body": r["body"],
                    "category": r["category"], "tags": db._loads(r["tags"], []),
                    "createdAt": r["createdAt"], "uid": r["uid"]})
    return out


def get_revision(pid, version):
    db.init()
    try: version = int(version)
    except (TypeError, ValueError): return None
    r = db._connect().execute("SELECT * FROM post_revisions WHERE postId=? AND version=?", (pid, version)).fetchone()
    if not r: return None
    d = dict(r); d["tags"] = db._loads(d.get("tags"), [])
    return d


def diff_revisions(pid, old=None, new=None):
    """返回按行 unified diff 文本，包含标题、正文、标签。"""
    revs = list_revisions(pid)
    if not revs: return []
    if new is None:
        new_rev = revs[0]
    else:
        new_rev = get_revision(pid, new) or {}
    if old is None:
        old_rev = revs[1] if len(revs) > 1 else None
    else:
        old_rev = get_revision(pid, old) or {}
    old_text = ""
    if old_rev:
        old_text = f"# {old_rev.get('title', '')}\n\nTags: {', '.join(old_rev.get('tags') or [])}\n\n{old_rev.get('body', '')}\n"
    new_text = f"# {new_rev.get('title', '')}\n\nTags: {', '.join(new_rev.get('tags') or [])}\n\n{new_rev.get('body', '')}\n"
    return list(difflib.unified_diff(old_text.splitlines(), new_text.splitlines(), fromfile="v%s" % (old_rev.get("version", 0) if old_rev else 0), tofile="v%s" % new_rev.get("version", "?"), lineterm="", n=3))


def restore_revision(pid, uid, version):
    rev = get_revision(pid, version)
    if not rev: return None, "版本不存在"
    p = db.get_post(pid)
    if not p: return None, "帖子不存在"
    # 权限由调用方（论坛层）确认；恢复本身再写入 new revision。
    db.update_post_row(pid, {"title": rev["title"], "body": rev["body"], "category": rev["category"], "tags": rev["tags"], "updatedAt": int(time.time() * 1000)})
    db.post_concepts_drop(pid)
    db.ai_cache_drop_post(pid)
    return db.get_post(pid), None
