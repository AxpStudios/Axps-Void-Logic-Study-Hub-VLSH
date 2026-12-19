# -*- coding: utf-8 -*-
r"""
github_data.py —— GitHub 数据抓取与缓存

单独成一个模块而不是塞进 serve.py：
  抓取 + 限流 + 缓存 + 解析加起来 300 行，混进 serve.py 只会更难找。
"""
import datetime
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(os.path.dirname(HERE), "data")

# 缓存有效期。GitHub 匿名 60 次/小时，三个人一起刷就能用完，
# 6 小时是「数据看起来不旧」和「不把额度烧光」之间的折中。
TTL = 6 * 3600

# 用户名规则：GitHub 允许字母数字和单个连字符，1-39 位，不能以连字符开头结尾
NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")

_UA = "VLSH-forum/1.0 (+https://github.com/AxpStudios/Axps-Void-Logic-Study-Hub-VLSH)"
_lock = threading.Lock()


def _cache_file():
    return os.path.join(CACHE_DIR, "github_cache.json")


def _load_cache():
    try:
        with open(_cache_file(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(d):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = _cache_file() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, _cache_file())
    except OSError:
        pass


def _get(url, timeout=12):
    """GET JSON。返回 (ok, data_or_error, status)"""
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", _UA)
    req.add_header("Accept", "application/vnd.github+json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, json.loads(r.read().decode("utf-8")), r.status
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False, "找不到这个 GitHub 用户", 404
        if e.code == 403 or e.code == 429:
            # 限流。GitHub 会给 X-RateLimit-Reset，但我们不解析，
            # 直接告诉调用方「现在拿不到，用缓存」。
            return False, "GitHub 接口限流了，过一会儿再试", e.code
        return False, "GitHub 返回 %d" % e.code, e.code
    except Exception as e:
        return False, "连不上 GitHub：%s" % str(e)[:60], 0


def _heatmap_from_events(events, days=182):
    """
    从 public events 攒提交热力图。

    为什么是近似值：
      PushEvent 里有 commits 数组和 size 字段，但没有「这一天的总提交数」
      接口。而且 events 只公开最近 90 天、最多 300 条。

    返回 {"days": [{"date": "YYYY-MM-DD", "count": n}], "total": n}
    """
    today = datetime.date.today()
    start = today - datetime.timedelta(days=days - 1)
    acc = {}
    for ev in events or []:
        if ev.get("type") != "PushEvent":
            continue
        when = ev.get("created_at") or ""
        # 2026-12-07T12:34:56Z
        day = when[:10]
        if not day:
            continue
        try:
            d = datetime.date.fromisoformat(day)
        except ValueError:
            continue
        if d < start or d > today:
            continue
        payload = ev.get("payload") or {}
        n = payload.get("size")
        if not isinstance(n, int):
            n = len(payload.get("commits") or [])
        if n <= 0:
            n = 1
        acc[day] = acc.get(day, 0) + n

    out = []
    d = start
    while d <= today:
        k = d.isoformat()
        out.append({"date": k, "count": acc.get(k, 0)})
        d += datetime.timedelta(days=1)
    return {"days": out, "total": sum(acc.values())}


def fetch(username, force=False):
    """
    取某个 GitHub 用户的数据。返回 (ok, data_or_error, meta)

    meta: {"cached": bool, "stale": bool, "age": 秒}
    """
    name = (username or "").strip()
    if not NAME_RE.match(name):
        return False, "GitHub 用户名格式不对", {}

    with _lock:
        cache = _load_cache()
    ent = cache.get(name.lower())
    now = int(time.time())

    if ent and not force:
        age = now - int(ent.get("at") or 0)
        if age < TTL:
            return True, ent.get("data") or {}, {"cached": True, "stale": False, "age": age}

    # 需要刷新
    base = "https://api.github.com"
    qn = urllib.parse.quote(name)

    ok, user, st = _get(base + "/users/" + qn)
    if not ok:
        # 拉不到但手上有旧数据 → 返回旧的，标记 stale
        if ent and ent.get("data"):
            age = now - int(ent.get("at") or 0)
            return True, ent["data"], {"cached": True, "stale": True, "age": age}
        return False, user, {}

    stars = 0
    ok2, repos, _ = _get(base + "/users/" + qn + "/repos?per_page=100&sort=pushed")
    if ok2 and isinstance(repos, list):
        for r in repos:
            stars += int(r.get("stargazers_count") or 0)

    ok3, events, _ = _get(base + "/users/" + qn + "/events/public?per_page=100")
    heat = _heatmap_from_events(events if (ok3 and isinstance(events, list)) else [])

    data = {
        "login": user.get("login") or name,
        "name": user.get("name") or "",
        "avatar": user.get("avatar_url") or "",
        "bio": user.get("bio") or "",
        "htmlUrl": user.get("html_url") or ("https://github.com/" + name),
        "publicRepos": int(user.get("public_repos") or 0),
        "followers": int(user.get("followers") or 0),
        "following": int(user.get("following") or 0),
        "stars": stars,
        "createdAt": user.get("created_at") or "",
        # 热力图是近似值，见 _heatmap_from_events 的注释
        "heatmap": heat,
        "approximate": True,
    }

    with _lock:
        cache = _load_cache()
        cache[name.lower()] = {"at": now, "data": data}
        _save_cache(cache)

    return True, data, {"cached": False, "stale": False, "age": 0}


def bind(uid, username):
    """把 GitHub 用户名绑到某个站内用户。存 users.json 的 settings 里。"""
    import accounts as acct
    name = (username or "").strip()
    if not NAME_RE.match(name):
        return False, "GitHub 用户名格式不对"
    with acct._lock:
        users = acct.load_users()
        u = users.get(uid)
        if not u:
            return False, "用户不存在"
        st = u.get("settings")
        if not isinstance(st, dict):
            st = {}
        st["github"] = name
        u["settings"] = st
        users[uid] = u
        acct.save_users(users)
    return True, name


def unbind(uid):
    import accounts as acct
    with acct._lock:
        users = acct.load_users()
        u = users.get(uid)
        if not u:
            return False, "用户不存在"
        st = u.get("settings")
        if isinstance(st, dict):
            st.pop("github", None)
            u["settings"] = st
            users[uid] = u
            acct.save_users(users)
    return True, ""


def bound_name(uid):
    """读某人绑的 GitHub 用户名，没有返回空串。"""
    import accounts as acct
    users = acct.load_users()
    u = users.get(uid) or {}
    st = u.get("settings")
    if isinstance(st, dict):
        return str(st.get("github") or "")
    return ""


# ---------------------------------------------------------------- 仓库摘要卡
REPOS_TTL = 24 * 3600  # 仓库卡缓存 24h
README_CHARS = 2000


def _fetch_readme(full_name):
    """取仓库 README 前 2000 字。拿不到返回空串。"""
    try:
        url = "https://api.github.com/repos/%s/readme" % full_name
        req = urllib.request.Request(url, method="GET")
        req.add_header("User-Agent", _UA)
        req.add_header("Accept", "application/vnd.github.raw")
        with urllib.request.urlopen(req, timeout=12) as r:
            raw = r.read().decode("utf-8", "replace")
        return raw[:README_CHARS]
    except Exception:
        return ""


def repos(username, limit=6):
    """取某人的仓库：元数据 + 语言统计 + GLM 生成的一句话摘要（60 字）。

    缓存 24h，按「star 数 + 描述」变化才重新生成摘要。
    返回 (ok, {"repos": [...], "cached": bool} 或错误)。
    """
    name = (username or "").strip()
    if not NAME_RE.match(name):
        return False, "GitHub 用户名格式不对"

    import ai_summary as ai
    import db as _db

    base = "https://api.github.com"
    ok, raw, _st = _get(base + "/users/" + urllib.parse.quote(name) +
                        "/repos?per_page=%d&sort=pushed" % limit)
    if not ok or not isinstance(raw, list):
        return False, str(raw)

    out = []
    for r in raw[:limit]:
        if not isinstance(r, dict):
            continue
        full = r.get("full_name") or ""
        if not full:
            continue
        stars = int(r.get("stargazers_count") or 0)
        desc = (r.get("description") or "").strip()
        lang = r.get("language") or ""
        # 缓存 key：仓库全名 + star 数 + 描述哈希（star/描述变了就重新生成）
        fp = "%s|%d|%s" % (full, stars, desc[:80])
        ckey = "ghrepo:%s" % full.lower()
        cached = _db.github_cache_get(ckey)
        if cached and cached["data"].get("fp") == fp:
            summary = cached["data"].get("summary", "")
            out.append({"full_name": full, "stars": stars,
                        "description": desc, "language": lang,
                        "url": r.get("html_url") or ("https://github.com/" + full),
                        "summary": summary, "cached": True})
            continue

        # 重新生成摘要：元数据 + README 前 2000 字
        readme = _fetch_readme(full) if ai.is_configured("glm") else ""
        summary = ""
        if ai.is_configured("glm"):
            prompt = ("仓库：%s\n描述：%s\n语言：%s\n\nREADME 前 2000 字：\n%s\n\n"
                      "请用 60 字以内的一句话简介这个仓库，只输出这句话。"
                      % (full, desc, lang, readme))
            try:
                ok2, text, _meta = ai.ask_msgs(
                    [{"role": "user", "content": prompt}],
                    max_tokens=150, temperature=0.3, provider="glm")
                if ok2:
                    summary = (text or "").strip()[:120]
            except Exception:
                summary = ""
        try:
            _db.github_cache_put(ckey, {"fp": fp, "summary": summary})
        except Exception:
            pass
        out.append({"full_name": full, "stars": stars,
                    "description": desc, "language": lang,
                    "url": r.get("html_url") or ("https://github.com/" + full),
                    "summary": summary, "cached": False})

    return True, {"repos": out}
