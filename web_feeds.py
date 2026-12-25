# -*- coding: utf-8 -*-
"""RSS 2.0 / Atom 1.0 与 Webhook 投递：纯 Python，无 AI/第三方依赖。"""
import hmac
import hashlib
import html
import ipaddress
import json
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from xml.etree import ElementTree as ET

import db

EVENT_TYPES = ("post.new", "post.updated", "daily.question", "answer.accepted")


def xml_safe(value):
    value = "" if value is None else str(value)
    return "".join(c for c in value if c in "\t\n\r" or ord(c) >= 0x20).replace("\ufffe", "").replace("\uffff", "")


def esc(value):
    return html.escape(xml_safe(value), quote=True)


def canonical_base(base):
    return (base or "").strip().rstrip("/")


def feed_posts(category="", tag="", author="", limit=60):
    db.init()
    where, args = [], []
    if category and category != "all":
        where.append("category=?"); args.append(category)
    if tag:
        where.append("lower(tags) LIKE ?"); args.append('%"' + tag.lower() + '"%')
    if author:
        where.append("(uid=? OR lower(name)=?)"); args.extend([author, author.lower()])
    w = (" WHERE " + " AND ".join(where)) if where else ""
    size = max(1, min(200, int(limit)))
    rows = db._connect().execute(
        "SELECT * FROM posts" + w + " ORDER BY createdAt DESC, id LIMIT ?", tuple(args + [size])
    ).fetchall()
    posts = [db._row_to_post(r) for r in rows]
    if tag:
        t = tag.lower()
        posts = [p for p in posts if t in [str(x).lower() for x in p.get("tags", [])]]
    return posts


def feed_path(fmt, category="", tag="", author=""):
    p = "/atom.xml" if fmt == "atom" else "/rss.xml"
    q = urllib.parse.urlencode({k: v for k, v in (("category", category), ("tag", tag), ("author", author)) if v})
    return p + ("?" + q if q else "")


def build_rss(base, category="", tag="", author=""):
    base = canonical_base(base)
    title = "VLSH 学习论坛"
    suffix = " / ".join(x for x in (category if category != "all" else "", ("#" + tag) if tag else "") if x)
    if suffix: title += " · " + suffix
    self_url = base + feed_path("rss", category, tag, author)
    items = []
    for p in feed_posts(category, tag, author):
        url = base + "/forum.html#p=" + urllib.parse.quote(p["id"], safe="")
        pub = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(p.get("createdAt", 0) / 1000))
        desc = (p.get("body") or "")[:8000]
        items.append(
            "  <item>\n"
            f"    <title>{esc(p.get('title', ''))}</title>\n"
            f"    <link>{esc(url)}</link>\n"
            f"    <guid isPermaLink=\"false\">vls-{esc(p['id'])}</guid>\n"
            f"    <pubDate>{pub}</pubDate>\n"
            f"    <author>{esc(p.get('name', ''))}</author>\n"
            f"    <category>{esc(p.get('category', ''))}</category>\n"
            f"    <description>{esc(desc)}</description>\n"
            "  </item>"
        )
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel>\n'
            f'  <title>{esc(title)}</title>\n  <link>{esc(base + "/forum.html")}</link>\n'
            f'  <description>VLSH 学习资料与讨论订阅</description>\n  <language>zh-CN</language>\n'
            f'  <lastBuildDate>{time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime())}</lastBuildDate>\n'
            f'  <atom:link href="{esc(self_url)}" rel="self" type="application/rss+xml"/>\n'
            + "\n".join(items) + "\n</channel></rss>").encode("utf-8")


def build_atom(base, category="", tag="", author=""):
    base = canonical_base(base)
    updated = int(time.time() * 1000)
    entries = []
    for p in feed_posts(category, tag, author):
        if p.get("updatedAt", 0) > updated: updated = p["updatedAt"]
        url = base + "/forum.html#p=" + urllib.parse.quote(p["id"], safe="")
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p.get("updatedAt", p.get("createdAt", 0)) / 1000))
        entries.append(
            "  <entry>\n"
            f"    <id>vls-{esc(p['id'])}</id>\n"
            f"    <title>{esc(p.get('title', ''))}</title>\n"
            f"    <link href=\"{esc(url)}\"/>\n"
            f"    <updated>{stamp}</updated>\n"
            f"    <author><name>{esc(p.get('name', ''))}</name></author>\n"
            f"    <category term=\"{esc(p.get('category', ''))}\"/>\n"
            f"    <summary type=\"text\">{esc((p.get('body') or '')[:8000])}</summary>\n"
            "  </entry>"
        )
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(updated / 1000))
    self_url = base + feed_path("atom", category, tag, author)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<feed xmlns="http://www.w3.org/2005/Atom">\n'
            '  <id>vls-feed</id>\n'
            f'  <title>{esc("VLSH 学习论坛" + ((" · " + category) if category and category != "all" else "") + ((" #" + tag) if tag else ""))}</title>\n'
            f'  <link rel="self" href="{esc(self_url)}"/>\n'
            f'  <link href="{esc(base + "/forum.html")}"/>\n'
            f'  <updated>{stamp}</updated>\n'
            + "\n".join(entries) + "\n</feed>").encode("utf-8")


def _new_id(prefix):
    return prefix + uuid.uuid4().hex[:15]


def _events(raw):
    if not isinstance(raw, list):
        return []
    return [x for x in EVENT_TYPES if x in raw]


def _valid_url(url):
    try:
        u = urllib.parse.urlsplit(url)
        return u.scheme in ("http", "https") and bool(u.hostname) and len(url) <= 2000 and u.username is None
    except Exception:
        return False


def _public_host(host, port):
    """拒绝 loopback、私网、link-local、保留地址与可解析到这些地址的主机。"""
    if not host or host.lower() in ("localhost", "localhost.", "internal", "ip6-localhost"):
        return False
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except Exception:
        return False
    if not infos: return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
        except ValueError:
            return False
        if (not ip.is_global) or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


def endpoint_add(uid, url, events=None, secret=""):
    url = (url or "").strip()
    if not _valid_url(url):
        return False, "Webhook 地址必须是 http(s) URL"
    try:
        parsed = urllib.parse.urlsplit(url)
        if not _public_host(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)):
            return False, "Webhook 地址不能访问本机/私网，且必须能解析"
    except ValueError:
        return False, "Webhook 地址格式或端口不合法"
    events = _events(events or list(EVENT_TYPES))
    if not events:
        return False, "至少选择一个事件"
    if secret and (not isinstance(secret, str) or len(secret) > 200):
        return False, "签名密钥最多 200 个字符"
    eid = _new_id("wh_")
    now = int(time.time() * 1000)
    db.init()
    with db._write_lock:
        db._connect().execute(
            "INSERT INTO webhook_endpoints (id,uid,url,secret,events,enabled,createdAt) VALUES (?,?,?,?,?,?,?)",
            (eid, uid, url, secret or "", json.dumps(events), 1, now))
    return True, {"id": eid, "url": url, "events": events, "enabled": True, "createdAt": now}


def endpoint_list(uid):
    db.init()
    out = []
    for r in db._connect().execute("SELECT * FROM webhook_endpoints WHERE uid=? ORDER BY createdAt DESC", (uid,)):
        d = dict(r); d["events"] = db._loads(d["events"], [])
        d.pop("secret", None)
        out.append(d)
    return out


def endpoint_delete(uid, eid):
    db.init()
    with db._write_lock:
        return db._connect().execute("DELETE FROM webhook_endpoints WHERE id=? AND uid=?", (eid, uid)).rowcount > 0


def enqueue_event(event_type, subject_id="", payload=None, key=None):
    """内部事件入队，never raises the caller's core action."""
    try:
        db.init()
        event_key = key or (event_type + ":" + str(subject_id))
        now = int(time.time() * 1000)
        with db._write_lock:
            db._connect().execute(
                "INSERT OR IGNORE INTO webhook_events(eventKey,eventType,payload,createdAt) VALUES (?,?,?,?)",
                (event_key, event_type, json.dumps(payload or {}, ensure_ascii=False), now))
        return event_key
    except Exception:
        return None


def deliver_event(event_key, sender=None):
    """向已配置、启用的 endpoint 尽力投递；事件只尝试一次，不阻塞保存主流程。"""
    db.init()
    conn = db._connect()
    ev = conn.execute("SELECT * FROM webhook_events WHERE eventKey=?", (event_key,)).fetchone()
    if not ev or ev["deliveredAt"]:
        return {"delivered": 0, "failed": 0, "skipped": True}
    eps = conn.execute("SELECT * FROM webhook_endpoints WHERE enabled=1").fetchall()
    data = json.dumps({"event": ev["eventType"], "id": event_key, "timestamp": ev["createdAt"],
                       "data": db._loads(ev["payload"], {})}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    delivered = failed = 0
    for ep in eps:
        events = db._loads(ep["events"], [])
        if ev["eventType"] not in events:
            continue
        url = ep["url"]
        try:
            parsed = urllib.parse.urlsplit(url)
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if not _public_host(parsed.hostname, port):
                raise ValueError("目的地址不允许（私网/本机/无法解析）")
            if sender is None:
                headers = {"Content-Type": "application/json", "User-Agent": "VLSH-Webhook/1"}
                if ep["secret"]:
                    sig = "sha256=" + hmac.new(ep["secret"].encode(), data, hashlib.sha256).hexdigest()
                    headers["X-VLSH-Signature"] = sig
                req = urllib.request.Request(url, data=data, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=4) as resp:
                    status = resp.status
            else:
                status = sender(url, data, dict(ep))
            if not (200 <= int(status) < 300):
                raise ValueError("HTTP %s" % status)
            delivered += 1
            error = ""
        except Exception as e:
            failed += 1
            error = str(e)[:160]
            status = 0
        now = int(time.time() * 1000)
        with db._write_lock:
            db._connect().execute(
                "UPDATE webhook_endpoints SET lastStatus=?,lastAt=?,lastError=? WHERE id=?",
                (status, now, error, ep["id"]))
            status = 0
    with db._write_lock:
        db._connect().execute(
            "UPDATE webhook_events SET deliveredAt=?,attempts=attempts+1,lastError=? WHERE eventKey=?",
            (int(time.time() * 1000), "；".join(x for x in [error] if x)[:240], event_key))
    return {"delivered": delivered, "failed": failed}


def notify_async(event_key):
    if not event_key: return
    import threading
    threading.Thread(target=deliver_event, args=(event_key,), daemon=True, name="vls-webhook").start()
