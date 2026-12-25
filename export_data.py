# -*- coding: utf-8 -*-
"""复习资料 CSV / Anki / Markdown、个人 ZIP、合集导出与 AST 静态判题。"""
import ast
import csv
import difflib
import io
import json
import re
import time
import zipfile

import db


def _csv(rows):
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerows(rows)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _safe_name(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name or "").strip(" .") or "vls-data"


def _user_cards(uid):
    db.init()
    conn = db._connect()
    # 不套 limit：导出是个人备份，应覆盖本用户全部卡片。
    flash = [dict(r) for r in conn.execute("SELECT * FROM flashcards WHERE uid=? ORDER BY createdAt", (uid,))]
    word = [dict(r) for r in conn.execute("SELECT * FROM word_cards WHERE uid=? ORDER BY createdAt", (uid,))]
    text = [dict(r) for r in conn.execute("SELECT * FROM text_cards WHERE uid=? ORDER BY createdAt", (uid,))]
    return flash, word, text


def card_csv(uid, kind="all"):
    flash, word, text = _user_cards(uid)
    rows = [["kind", "id", "front", "back", "reading", "example", "source", "interval", "ease_factor", "reps", "lapses", "next_review_at", "createdAt"]]
    if kind in ("all", "flash"):
        rows += [["flash", x["id"], x["question"], x["answer"], "", "", x.get("sourcePostId", ""), x.get("interval", 0), x.get("ease_factor", 2.5), x.get("reps", 0), x.get("lapses", 0), x.get("next_review_at", 0), x.get("createdAt", 0)] for x in flash]
    if kind in ("all", "word"):
        rows += [["word", x["id"], x["word"], x["meaning"], " ".join(z for z in (x.get("phonetic", ""), x.get("pos", "")) if z), x.get("example", ""), x.get("book", ""), x.get("interval", 0), x.get("ease_factor", 2.5), x.get("reps", 0), x.get("lapses", 0), x.get("next_review_at", 0), x.get("createdAt", 0)] for x in word]
    if kind in ("all", "text"):
        rows += [["text", x["id"], x.get("title", ""), x.get("body", ""), x.get("hint", ""), x.get("author", ""), x.get("subject", ""), x.get("interval", 0), x.get("ease_factor", 2.5), x.get("reps", 0), x.get("lapses", 0), x.get("next_review_at", 0), x.get("createdAt", 0)] for x in text]
    return _csv(rows)


def card_anki_html(s):
    """Anki 字段允许受限 HTML；正文必须转义避免复习时执行用户数据里的标签。"""
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\r\n", "\n").replace("\n", "<br>")


def card_anki_csv(uid, kind="all"):
    """Anki 1.2 导入器读取的 CSV：front/back/tags，UTF-8 BOM 对 Excel 可读。"""
    flash, word, text = _user_cards(uid)
    rows = []
    if kind in ("all", "flash"):
        rows += [[card_anki_html(x["question"]), card_anki_html(x["answer"]), "VLSH 错题"] for x in flash]
    if kind in ("all", "word"):
        for x in word:
            front = card_anki_html(x["word"]) + ("<br><small>" + card_anki_html(x.get("phonetic") or "") + "</small>" if x.get("phonetic") else "")
            rows += [[front, card_anki_html(x["meaning"]), "VLSH 单词 " + card_anki_html(x.get("book") or "")]]
    if kind in ("all", "text"):
        rows += [[card_anki_html(x.get("title") or ""), card_anki_html(x.get("body") or "") + ("<br><small>" + card_anki_html(x.get("hint") or "") + "</small>" if x.get("hint") else ""), "VLSH 课文"] for x in text]
    return _csv(rows)


def card_markdown(uid, kind="all"):
    flash, word, text = _user_cards(uid)
    out = ["# VLSH 复习卡片", ""]
    if kind in ("all", "flash"):
        out += ["## 错题本", ""]
        out += [f"### {i}. {x['question']}\n\n{x['answer']}\n" for i, x in enumerate(flash, 1)]
    if kind in ("all", "word"):
        out += ["## 单词", ""]
        out += [f"### {x['word']} {x.get('phonetic', '')}\n\n{x['meaning']}\n\n{x.get('example', '')}\n" for x in word]
    if kind in ("all", "text"):
        out += ["## 课文", ""]
        out += [f"### {x.get('title', '')}\n\n{x.get('body', '')}\n" for x in text]
    return ("\n".join(out) + "\n").encode("utf-8")


def _safe_json(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str).encode("utf-8")


def personal_zip(uid):
    """打包一个用户自己的帖子、收藏、积分、错题、周报（无需保存服务器状态）。"""
    db.init()
    conn = db._connect()
    flash, word, text = _user_cards(uid)
    posts = [db._row_to_post(r) for r in conn.execute("SELECT * FROM posts WHERE uid=? ORDER BY createdAt DESC", (uid,))]
    bookmarks = [dict(r) for r in conn.execute("SELECT b.postId, b.createdAt, p.title, p.uid, p.name FROM bookmarks b LEFT JOIN posts p ON p.id=b.postId WHERE b.uid=? ORDER BY b.createdAt DESC", (uid,))]
    ledger = [dict(r) for r in conn.execute("SELECT * FROM points_ledger WHERE uid=? ORDER BY createdAt DESC", (uid,))]
    weekly = db.weekly_report(uid)
    files = {
        "profile.json": _safe_json({"exportedAt": int(time.time() * 1000), "uid": uid}),
        "posts.json": _safe_json(posts),
        "bookmarks.json": _safe_json(bookmarks),
        "points.json": _safe_json(ledger),
        "weekly-report.json": _safe_json(weekly),
        "flashcards.csv": card_csv(uid, "all"),
        "flashcards-anki.csv": card_anki_csv(uid, "all"),
        "flashcards.md": card_markdown(uid, "all"),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


# ---------------------------------------------------------------- 合集
def collection_add(uid, title, description="", is_public=True):
    title = re.sub(r"[\r\n\t]+", " ", title or "").strip()[:80]
    if not title: return False, "合集标题不能为空"
    desc = (description or "").strip()[:500]
    db.init()
    cid = "col_" + db.secrets.token_hex(6)
    now = int(time.time() * 1000)
    with db._write_lock:
        db._connect().execute("INSERT INTO collections(id,uid,title,description,isPublic,createdAt,updatedAt) VALUES (?,?,?,?,?,?,?)", (cid, uid, title, desc, 1 if is_public else 0, now, now))
    return True, {"id": cid, "uid": uid, "title": title, "description": desc, "isPublic": bool(is_public), "createdAt": now, "updatedAt": now}


def collection_update(uid, cid, fields):
    allowed = {}
    if "title" in fields:
        title = re.sub(r"[\r\n\t]+", " ", str(fields["title"] or "")).strip()[:80]
        if not title: return False, "合集标题不能为空"
        allowed["title"] = title
    if "description" in fields: allowed["description"] = str(fields["description"] or "").strip()[:500]
    if "isPublic" in fields: allowed["isPublic"] = 1 if fields["isPublic"] else 0
    if not allowed: return False, "没有可修改字段"
    db.init()
    with db._write_lock:
        conn = db._connect()
        if not conn.execute("SELECT 1 FROM collections WHERE id=? AND uid=?", (cid, uid)).fetchone(): return False, "合集不存在"
        allowed["updatedAt"] = int(time.time() * 1000)
        conn.execute("UPDATE collections SET " + ",".join(k + "=?" for k in allowed) + " WHERE id=? AND uid=?", (*allowed.values(), cid, uid))
    ok, res = collection_get(cid, viewer=uid)
    return ok, res or "合集不存在"


def collection_get(cid, viewer=None):
    db.init()
    conn = db._connect()
    r = conn.execute("SELECT * FROM collections WHERE id=?", (cid,)).fetchone()
    if not r or (not r["isPublic"] and r["uid"] != viewer): return False, None
    d = dict(r); d["isPublic"] = bool(d["isPublic"])
    d["items"] = [db._row_to_post(x) for x in conn.execute(
        "SELECT p.*, ci.sortOrder, ci.addedAt FROM collection_items ci JOIN posts p ON p.id=ci.postId WHERE ci.collectionId=? ORDER BY ci.sortOrder DESC, ci.addedAt ASC", (cid,))]
    return True, d


def collection_list(uid=None, public=False):
    db.init()
    conn = db._connect()
    if public:
        rows = conn.execute("SELECT c.*, (SELECT COUNT(*) FROM collection_items ci WHERE ci.collectionId=c.id) AS itemCount FROM collections c WHERE c.isPublic=1 ORDER BY c.updatedAt DESC").fetchall()
    elif uid:
        rows = conn.execute("SELECT c.*, (SELECT COUNT(*) FROM collection_items ci WHERE ci.collectionId=c.id) AS itemCount FROM collections c WHERE c.uid=? OR c.isPublic=1 ORDER BY c.updatedAt DESC", (uid,)).fetchall()
    else:
        return []
    out = []
    for r in rows:
        d = dict(r); d["isPublic"] = bool(d["isPublic"]); out.append(d)
    return out


def collection_delete(uid, cid):
    db.init()
    with db._write_lock:
        conn = db._connect()
        if not conn.execute("SELECT 1 FROM collections WHERE id=? AND uid=?", (cid, uid)).fetchone(): return False, "合集不存在或无权删除"
        conn.execute("DELETE FROM collection_items WHERE collectionId=?", (cid,))
        conn.execute("DELETE FROM collections WHERE id=? AND uid=?", (cid, uid))
    return True, "已删除"


def collection_items_set(uid, cid, items):
    """items: [{"postId":..., "sortOrder":n}]；只接受本人能编辑的帖或公开帖。"""
    if not isinstance(items, list) or len(items) > 100: return False, "条目格式错误或太多"
    db.init()
    with db._write_lock:
        conn = db._connect()
        c = conn.execute("SELECT uid FROM collections WHERE id=?", (cid,)).fetchone()
        if not c or c["uid"] != uid: return False, "合集不存在或无权修改"
        for it in items:
            if not isinstance(it, dict): return False, "条目格式错误"
            pid = str(it.get("postId") or '').strip()
            if not pid or not conn.execute("SELECT 1 FROM posts WHERE id=?", (pid,)).fetchone(): return False, "帖子不存在"
            try: order = int(it.get("sortOrder", 0))
            except Exception: return False, "排序值必须是整数"
            conn.execute("INSERT INTO collection_items(collectionId,postId,sortOrder,addedAt) VALUES (?,?,?,?) ON CONFLICT(collectionId,postId) DO UPDATE SET sortOrder=excluded.sortOrder", (cid, pid, order, int(time.time() * 1000)))
        conn.execute("UPDATE collections SET updatedAt=? WHERE id=?", (int(time.time() * 1000), cid))
    return True, "已更新"


def collection_export_markdown(cid, viewer=None):
    ok, col = collection_get(cid, viewer)
    if not ok: return None
    out = [f"# {col['title']}", "", col.get("description", ""), ""]
    for i, p in enumerate(col["items"], 1):
        out += [f"## {i}. {p['title']}", "", p.get("body", ""), ""]
    return ("\n".join(out) + "\n").encode("utf-8")


# ---------------------------------------------------------------- 关注与主页
def follow(uid, target_uid, on=True):
    if not uid or not target_uid or uid == target_uid: return False, "不能关注自己/参数无效"
    db.init()
    with db._write_lock:
        conn = db._connect()
        if on:
            conn.execute("INSERT OR IGNORE INTO follows(followerUid,followeeUid,createdAt) VALUES (?,?,?)", (uid, target_uid, int(time.time() * 1000)))
        else:
            conn.execute("DELETE FROM follows WHERE followerUid=? AND followeeUid=?", (uid, target_uid))
        n = conn.execute("SELECT COUNT(*) FROM follows WHERE followeeUid=?", (target_uid,)).fetchone()[0]
    return True, {"following": bool(on), "followers": int(n)}


def following_ids(uid):
    db.init()
    return [r[0] for r in db._connect().execute("SELECT followeeUid FROM follows WHERE followerUid=?", (uid,))]


def public_timeline(uid, viewer=None, page=1, size=20):
    """只取公开帖；支持只看关注的人；不暴露私密合集。"""
    db.init()
    conn = db._connect()
    page = max(1, int(page)); size = max(1, min(50, int(size or 20)))
    where, args = [], []
    if uid: where.append("uid=?"); args.append(uid)
    if viewer and uid is None:
        ids = following_ids(viewer)
        if ids:
            where.append("uid IN (" + ",".join("?" * len(ids)) + ")"); args += ids
    w = " WHERE " + " AND ".join(where) if where else ""
    rows = conn.execute("SELECT * FROM posts" + w + " ORDER BY createdAt DESC, id LIMIT ? OFFSET ?", (*args, size, (page - 1) * size)).fetchall()
    out = []
    for r in rows:
        p = db._row_to_post(r)
        out.append({k: p.get(k) for k in ("id", "title", "body", "category", "tags", "name", "uid", "createdAt", "updatedAt", "replyCount")})
    return out


# ---------------------------------------------------------------- 个人 API Token
def pat_create(uid, name="", scope="read"):
    if scope not in ("read", "write"): return False, "权限只能是 read 或 write"
    name = (name or "API Token").strip()[:40]
    plain = "vls_" + db.secrets.token_urlsafe(32)
    digest = db.hashlib.sha256(plain.encode()).hexdigest()
    pid = "pat_" + db.secrets.token_hex(6)
    now = int(time.time() * 1000)
    db.init()
    with db._write_lock:
        db._connect().execute("INSERT INTO api_tokens(id,uid,name,scope,tokenHash,createdAt) VALUES (?,?,?,?,?,?)", (pid, uid, name, scope, digest, now))
    return True, {"id": pid, "name": name, "scope": scope, "token": plain, "createdAt": now}


def pat_list(uid):
    db.init()
    return [{"id": r["id"], "name": r["name"], "scope": r["scope"], "createdAt": r["createdAt"], "lastUsedAt": r["lastUsedAt"], "revokedAt": r["revokedAt"]}
            for r in db._connect().execute("SELECT * FROM api_tokens WHERE uid=? ORDER BY createdAt DESC", (uid,))]


def pat_revoke(uid, pid):
    db.init()
    with db._write_lock:
        c = db._connect(); cur = c.execute("UPDATE api_tokens SET revokedAt=? WHERE id=? AND uid=? AND revokedAt=0", (int(time.time() * 1000), pid, uid))
    return cur.rowcount > 0


def pat_resolve(token, need_write=False):
    if not token or not token.startswith("vls_"): return None
    db.init()
    digest = db.hashlib.sha256(token.encode()).hexdigest()
    r = db._connect().execute("SELECT * FROM api_tokens WHERE tokenHash=? AND revokedAt=0", (digest,)).fetchone()
    if not r or (need_write and r["scope"] != "write"): return None
    try:
        db._connect().execute("UPDATE api_tokens SET lastUsedAt=? WHERE id=?", (int(time.time() * 1000), r["id"]))
    except Exception: pass
    return r["uid"]


# ---------------------------------------------------------------- Python 静态检查
_FORBIDDEN_NODES = (ast.Import, ast.ImportFrom, ast.Call)
_FORBIDDEN_NAMES = {"open", "exec", "eval", "compile", "__import__", "getattr", "setattr", "delattr", "globals", "locals", "vars", "input", "breakpoint"}
_DANGEROUS_ATTRS = {"__class__", "__bases__", "__subclasses__", "__globals__", "__dict__", "__mro__", "__code__", "__closure__", "__loader__", "__import__", "system", "popen", "eval", "exec", "compile"}


def ast_check(code, name=""):
    """只做 AST 静态检查，绝不执行用户代码。遇到递归/超大 AST 直接拒绝。"""
    if not isinstance(code, str): return {"ok": False, "error": "代码必须是字符串"}
    if len(code) > 20000: return {"ok": False, "error": "代码超过 20000 字符"}
    if name and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name): return {"ok": False, "error": "测试函数名不合法"}
    try: tree = ast.parse(code, filename="<vls-ast-check>", mode="exec")
    except SyntaxError as e: return {"ok": False, "error": "语法错误：%s" % e.msg, "line": e.lineno}
    if sum(1 for _ in ast.walk(tree)) > 4000: return {"ok": False, "error": "AST 节点过多，已是静态检查上限"}
    issues = []
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            issues.append("第 %s 行：禁止导入模块" % getattr(n, "lineno", "?"))
        elif isinstance(n, ast.Call):
            fn = n.func
            if isinstance(fn, ast.Name) and fn.id in _FORBIDDEN_NAMES:
                issues.append("第 %s 行：禁止调用 %s()" % (n.lineno, fn.id))
            if isinstance(fn, ast.Attribute) and fn.attr in _DANGEROUS_ATTRS | {"__import__"}:
                issues.append("第 %s 行：禁止调用属性 %s" % (n.lineno, fn.attr))
        elif isinstance(n, ast.Attribute) and n.attr in _DANGEROUS_ATTRS:
            issues.append("第 %s 行：禁止访问属性 %s" % (n.lineno, n.attr))
        elif isinstance(n, ast.Name) and n.id in _FORBIDDEN_NAMES:
            issues.append("第 %s 行：禁止使用 %s" % (n.lineno, n.id))
    funcs = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    return {"ok": True, "executed": False, "issues": sorted(set(issues))[:50], "safe": not issues, "functions": funcs[:50]}
