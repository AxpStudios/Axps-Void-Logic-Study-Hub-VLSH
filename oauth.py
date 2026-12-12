# -*- coding: utf-8 -*-
r"""
OAuth 登录：GitHub

为什么只留 GitHub
-----------------
微信「网站应用」和 QQ 互联都要求企业主体 + 已备案域名 + 网站上线审核，
个人开发者拿不到凭证。代码写得再对，没有 clientId 也发不出一次授权请求。
占着位置只会让人以为「配一下就能用」，实际配不了 —— 删掉更诚实。

平台抽象保留
------------
PROVIDERS 仍是张表，加平台只要往里塞一个条目 + exchange 里加一个分支。
目前表里只有 github 一行。

关键决定：回调不自动建号
------------------------
本站用户名有约束（2-16 位、过敏感词、不能重名），
第三方昵称经常是「🐟小鱼干」这种，直接拿来建号会失败或撞车。
所以首次 OAuth 登录进「待绑定」状态：第三方身份暂存在短时效 token 里，
让用户自己填用户名和密码。填完才真正建号。

这也避免一个问题：随便谁登个 GitHub 就自动拥有一个叫「AnxueP」的账号。
"""
import base64
import hashlib
import hmac
import io
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONF_PATH = os.path.join(HERE, "data", "oauth.json")

_lock = threading.RLock()
_pending = {}          # 待绑定状态：bindToken -> {provider, ext_id, profile, at}
PENDING_TTL = 900      # 15 分钟内必须填完资料，否则作废


# ================================================================ 配置
DEFAULTS = {
    "baseUrl": "",     # 站点对外地址，如 https://anstuy.example.com
    "github": {"clientId": "", "clientSecret": ""},
}


def _blank():
    return dict((k, dict(v) if isinstance(v, dict) else v)
                for k, v in DEFAULTS.items())


def load():
    """读配置。文件不存在就返回默认骨架，方便用户照着填。"""
    out = _blank()
    if not os.path.isfile(CONF_PATH):
        return out
    try:
        with io.open(CONF_PATH, encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return out
    for k, v in (raw or {}).items():
        # 只认当前配置表里有的键。老配置文件里残留的 wechat / qq
        # 直接丢掉，不让它们跟着活下去。
        if k not in out:
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


def save(conf):
    out = _blank()
    for k, v in (conf or {}).items():
        if k in out:
            out[k] = v
    os.makedirs(os.path.dirname(CONF_PATH), exist_ok=True)
    with io.open(CONF_PATH, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return True


def enabled_providers():
    """
    哪些平台配好了。

    前端靠这个决定显示哪个按钮 —— 没配的点了只会报错，不如直接不显示。
    """
    c = load()
    out = []
    g = c.get("github") or {}
    if g.get("clientId") and g.get("clientSecret"):
        out.append("github")
    return out


def _base_url(fallback=""):
    c = load()
    b = (c.get("baseUrl") or "").rstrip("/")
    return b or (fallback or "").rstrip("/")


def redirect_uri(provider, fallback_base=""):
    return _base_url(fallback_base) + "/api/oauth/" + provider + "/callback"


# ================================================================ 平台表
PROVIDERS = {
    "github": {
        "name": "GitHub",
        "authorize": "https://github.com/login/oauth/authorize",
        "token": "https://github.com/login/oauth/access_token",
        "user": "https://api.github.com/user",
        "emails": "https://api.github.com/user/emails",
        "scope": "read:user user:email",
    },
}


# ================================================================ state
_STATE_KEY = secrets.token_bytes(32)


def _sign(payload):
    """
    给 state 签名。

    state 要能自证真伪：防 CSRF（别人伪造回调把第三方身份绑到攻击者账号上），
    同时带上发起时间，回调时校验时效。
    用 HMAC + 进程内密钥，重启后旧 state 失效 —— 本来就是一次性的。
    """
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    b = base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_STATE_KEY, b.encode("ascii"), hashlib.sha256).hexdigest()[:16]
    return b + "." + sig


def _verify(state):
    if not state or "." not in state:
        return None
    b, _, sig = state.rpartition(".")
    want = hmac.new(_STATE_KEY, b.encode("ascii"), hashlib.sha256).hexdigest()[:16]
    if not hmac.compare_digest(sig, want):
        return None
    try:
        pad = "=" * (-len(b) % 4)
        raw = base64.urlsafe_b64decode(b + pad).decode("utf-8")
        data = json.loads(raw)
    except Exception:
        return None
    if int(data.get("at", 0)) + PENDING_TTL < int(time.time()):
        return None
    return data


def make_state(provider, mode="login", uid=""):
    """
    mode: login（登录）| bind（已登录用户绑定第三方，留位）
    """
    return _sign({"p": provider, "m": mode, "u": uid,
                  "at": int(time.time()), "n": secrets.token_hex(8)})


def parse_state(state):
    return _verify(state)


# ================================================================ 授权 URL
def authorize_url(provider, fallback_base="", mode="login", uid=""):
    p = PROVIDERS.get(provider)
    if not p:
        return None, "不支持的平台"
    c = load()
    state = make_state(provider, mode, uid)
    ru = redirect_uri(provider, fallback_base)

    q = {
        "client_id": (c.get("github") or {}).get("clientId", ""),
        "redirect_uri": ru,
        "scope": p["scope"],
        "state": state,
        "allow_signup": "true",
    }
    return p["authorize"] + "?" + urllib.parse.urlencode(q), ""


# ================================================================ HTTP
def _get(url, headers=None, timeout=20):
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "VLSH-OAuth/1.0")
    req.add_header("Accept", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _post(url, data, headers=None, timeout=20):
    body = data.encode("utf-8") if isinstance(data, str) else data
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("User-Agent", "VLSH-OAuth/1.0")
    req.add_header("Accept", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# ================================================================ 交换
def exchange(provider, code, fallback_base=""):
    """
    用 code 换用户信息。

    返回 (ok, data, error)
      data = {extId, name, login, avatar, email}

    上层只看这个结构，不管底层平台返回什么形状。
    """
    p = PROVIDERS.get(provider)
    if not p:
        return False, None, "不支持的平台"
    c = load()
    ru = redirect_uri(provider, fallback_base)
    try:
        tok = json.loads(_post(
            p["token"],
            urllib.parse.urlencode({
                "client_id": (c.get("github") or {}).get("clientId", ""),
                "client_secret": (c.get("github") or {}).get("clientSecret", ""),
                "code": code, "redirect_uri": ru,
            }),
            {"Content-Type": "application/x-www-form-urlencoded"}))
        at = tok.get("access_token")
        if not at:
            return False, None, "GitHub 未返回 access_token：%s" % (
                tok.get("error_description") or tok.get("error") or "未知")

        u = json.loads(_get(p["user"], {"Authorization": "Bearer " + at}))
        email = u.get("email") or ""
        if not email:
            # 邮箱可能是私有的，单独拉一次 /user/emails
            try:
                ems = json.loads(_get(p["emails"],
                                      {"Authorization": "Bearer " + at}))
                for e in ems:
                    if e.get("primary") and e.get("verified"):
                        email = e.get("email") or ""
                        break
            except Exception:
                pass
        return True, {
            "extId": str(u.get("id") or ""),
            "name": u.get("name") or u.get("login") or "",
            "login": u.get("login") or "",
            "avatar": u.get("avatar_url") or "",
            "email": email,
        }, ""

    except urllib.error.HTTPError as e:
        return False, None, "平台返回 %s" % e.code
    except Exception as e:
        return False, None, "请求失败：%s" % str(e)[:80]


# ================================================================ 待绑定
def make_pending(provider, profile):
    """回调成功后先挂起，等用户填完用户名密码再建号。"""
    with _lock:
        now = int(time.time())
        for k in list(_pending):
            if _pending[k]["at"] + PENDING_TTL < now:
                _pending.pop(k, None)
        tok = "ob_" + secrets.token_urlsafe(24)
        _pending[tok] = {
            "provider": provider,
            "profile": profile,
            "at": now,
        }
        return tok


def peek_pending(tok):
    with _lock:
        item = _pending.get(tok)
        if not item:
            return None
        if item["at"] + PENDING_TTL < int(time.time()):
            _pending.pop(tok, None)
            return None
        return dict(item)


def take_pending(tok):
    """取走并从表里删掉 —— 一次性，防止同一个 token 建两个号。"""
    with _lock:
        item = _pending.pop(tok, None)
        if not item:
            return None
        if item["at"] + PENDING_TTL < int(time.time()):
            return None
        return dict(item)


def clear_pending():
    """测试用。"""
    with _lock:
        _pending.clear()
