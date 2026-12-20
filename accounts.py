# -*- coding: utf-8 -*-
r"""
VLSH - 账号层（自带一份，不依赖任何其它目录）

和原来那套账号规则保持一致：
  - 用户名 2-16 位中文 / 字母 / 数字 / 下划线
  - 注册必须带邮箱或手机号（二选一，都不需要验证码）
  - 密码 sha256(salt + password)，salt 随机
  - 登录可以用 用户名 / 邮箱 / 手机号
  - 找回密码：SMTP 配好就发信，没配就返回重置码

数据文件（<根> = VLSH 的父目录，现在是 D:\ltcs）
--------
    <根>\data\users.json     账号
    <根>\data\resets.json    密码重置码（30 分钟有效）
    <根>\admins.json          管理员名单 {"names": [...]}
    <根>\mail_config.json     SMTP 配置（可选）
"""
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import smtplib
import string
import threading
import time

# 数据根 = 本目录的上一级（VLSH 的父目录），整个项目可以整体搬盘
#
# 注意：这个路径是算出来的，不是写死的。把 VLSH 目录挪到别处（比如
# D:\dsh\VLSH -> E:\VLSH），数据根就跟着变成 E:\，账号会「凭空消失」——
# 系统会当成新站，静默建一个空 users.json，所有人要重新注册。
# 所以：
#   1. 可以用环境变量 VLSH_DATA_ROOT 显式指定，搬家后指回原处即可；
#   2. check_data_root() 会在启动时校验，发现异常打警告，绝不静默建空库。
_ENV_DATA_ROOT = os.environ.get("VLSH_DATA_ROOT", "").strip()
DATA_ROOT = os.path.abspath(_ENV_DATA_ROOT) if _ENV_DATA_ROOT else \
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(DATA_ROOT, "data")
USERS_FILE = os.path.join(DATA_DIR, "users.json")
RESETS_FILE = os.path.join(DATA_DIR, "resets.json")
EMAIL_CODES_FILE = os.path.join(DATA_DIR, "email_codes.json")
EMAIL_SEND_LOG_FILE = os.path.join(DATA_DIR, "email_send_log.json")
ADMINS_FILE = os.path.join(DATA_ROOT, "admins.json")
MAIL_CONFIG_FILE = os.path.join(DATA_ROOT, "mail_config.json")
DATA_ROOT_FROM_ENV = bool(_ENV_DATA_ROOT)

USERNAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fa5]{2,20}$")

# 用户名里不能出现的词。只查「名字」这一处，其他功能不受影响。
# 用子串匹配，所以「玩」「游戏」出现在名字任意位置都会被拒。
NAME_BLOCK_ZH = [
    # 核心：玩
    "玩", "耍",
    # 游戏
    "游戏", "游", "电竞", "开黑", "上分", "掉分", "通关", "关卡", "副本",
    "外挂", "私服", "氪金", "抽卡", "打怪", "联机", "boss", "大佬",
    "王者", "荣耀", "原神", "吃鸡", "星际", "魔兽", "炉石", "传奇",
    # 娱乐
    "娱乐", "综艺", "追剧", "追番", "动漫", "二次元", "追星", "饭圈",
    "摸鱼", "划水", "水怪", "咸鱼", "摆烂", "躺平",
]

NAME_BLOCK_EN = [
    "play", "game", "gamer", "gaming", "lol", "dota", "steam",
    "xbox", "playstation", "nintendo", "minecraft", "arcade",
    "eSport", "wow", "pubg", "csgo", "fortnite", "roblox",
]

# 注意：这里刻意用子串而不是词边界。
# 「GameMaster」「playboy」「LOLKing」这类贴在别的字母上也得拦。
_NAME_EN_RE = re.compile(
    "|".join(re.escape(w) for w in NAME_BLOCK_EN), re.I)


def check_username(name):
    """用户名是否合规。返回 (ok, 命中的词)。"""
    low = (name or "").lower()
    if not low:
        return True, None
    for w in NAME_BLOCK_ZH:
        if w.lower() in low:
            return False, w
    m = _NAME_EN_RE.search(name or "")
    if m:
        return False, m.group(0)
    return True, None
# 用户码（@handle）：4-20 位，字母开头，可含数字下划线。
# 参考 Telegram / X 的做法：不能纯数字、不能有空格和符号。
# 注意：查重**区分大小写**，@Tom 和 @tom 是两个不同的码。
HANDLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,19}$")

# 用户码不能跟这些撞（系统保留，避免和功能路径混淆）
HANDLE_RESERVED = {
    "admin", "administrator", "root", "system", "support", "help", "official",
    # 注意：anxuep 不在这里 —— 站长要用 @AnxueP。
    # 保留它反而挡住了唯一有资格用这个名字的人。
    "anstudy", "everyone", "all", "here", "channel", "group",
    "me", "self", "null", "none", "undefined", "api", "login", "register",
}

# 只允许站长自己注册的用户码（别人注册会被拒）
HANDLE_OWNER_ONLY = {"anxuep"}

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
TOKEN_TTL = 7 * 24 * 3600
RESET_TTL = 30 * 60

_lock = threading.RLock()
_tokens = {}          # token -> {uid, expires}


# ---------------------------------------------------------------- storage
def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)


def find_orphan_users():
    """在项目目录里找「被落下的」users.json。

    正常情况账号库在 DATA_ROOT\\data\\ 下（仓库外面）。如果有人在项目目录
    里也放了一份非空 users.json，多半是从前搬过家 / 拷过目录，真正的账号
    库可能就在那儿。返回找到的路径列表，没有就返回空。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [
        os.path.join(here, "data", "users.json"),
        os.path.join(here, "users.json"),
    ]
    found = []
    for p in cands:
        try:
            if not os.path.isfile(p) or os.path.abspath(p) == os.path.abspath(USERS_FILE):
                continue
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d:
                found.append((p, len(d)))
        except Exception:
            continue
    return found


def check_data_root():
    """启动时自检数据根，返回 (level, message) 列表。

    level: "ok" 正常 / "warn" 需要人看一眼
    这里只负责报告，不改任何文件——判断要不要恢复数据是人的事。
    """
    out = []
    users_path = os.path.abspath(USERS_FILE)
    try:
        n = len(load_users())
    except Exception:
        n = 0

    if DATA_ROOT_FROM_ENV:
        out.append(("ok", "账号目录由环境变量 VLSH_DATA_ROOT 指定: " + DATA_ROOT))

    if not os.path.isdir(DATA_ROOT):
        out.append(("warn", "账号目录不存在: " + DATA_ROOT))

    if n > 0:
        out.append(("ok", "账号库: %s（%d 个账号）" % (users_path, n)))
        # 正常有数据时，也提醒一下项目里是否有游离副本
        orphans = find_orphan_users()
        if orphans:
            for p, c in orphans:
                out.append(("warn", "项目目录里还有一份 users.json（%d 个账号）: %s"
                            " —— 正在用的不是它，确认哪份是真数据后清掉多余的" % (c, p)))
        return out

    # 到这里说明读到 0 个账号，这是危险信号
    orphans = find_orphan_users()
    if orphans:
        out.append(("warn",
                    "账号库是空的，但项目目录里找到了有数据的 users.json！"))
        for p, c in orphans:
            out.append(("warn", "    %s（%d 个账号）" % (p, c)))
        out.append(("warn",
                    "    现在的账号目录是 %s" % DATA_ROOT))
        out.append(("warn",
                    "    如果那份才是真数据，用 VLSH_DATA_ROOT 指回它的上一级，例如："))
        out.append(("warn",
                    '      set VLSH_DATA_ROOT=%s' % os.path.dirname(os.path.dirname(orphans[0][0]))))
    else:
        out.append(("warn",
                    "账号库是空的，而且项目目录里也没找到别的 users.json: " + users_path))
        out.append(("warn",
                    "    如果这是第一次部署，忽略这条即可；否则说明数据根指错了。"))
        out.append(("warn",
                    "    当前数据根: " + DATA_ROOT))
    return out


def _load(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    ensure_dirs()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_users():
    users = _load(USERS_FILE, {})
    return users if isinstance(users, dict) else {}


def save_users(users):
    _save(USERS_FILE, users)


def load_resets():
    r = _load(RESETS_FILE, {})
    return r if isinstance(r, dict) else {}


# ---------------------------------------------------------------- admin / mail
def admins():
    """管理员名单。站长即使没写在 names 里也算管理员。"""
    data = _load(ADMINS_FILE, {})
    names = data.get("names") if isinstance(data, dict) else None
    names = list(names) if isinstance(names, list) else []
    owner = data.get("owner") if isinstance(data, dict) else None
    if isinstance(owner, str) and owner.strip() and owner.strip() not in names:
        names.append(owner.strip())
    return names


def is_admin(name):
    return bool(name) and name in admins()


def all_accounts():
    """后台用：账号列表（去掉 salt / hash）"""
    out = []
    for u in load_users().values():
        out.append({
            "id": u.get("id"),
            "name": u.get("name"),
            "email": u.get("email", ""),
            "phone": u.get("phone", ""),
            "createdAt": u.get("createdAt", 0),
            "role": role_of(u.get("name")) or "",
        })
    out.sort(key=lambda x: x.get("createdAt", 0))
    return out


def delete_user(uid):
    """删账号（不删他已发的帖子）"""
    with _lock:
        users = load_users()
        u = users.get(uid)
        if not u:
            return False, "账号不存在", None
        if u.get("name") == owner_name():
            return False, "站长账号不能删除", None
        users.pop(uid, None)
        save_users(users)
        # 踢掉这个人的所有会话
        for tok, rec in list(_tokens.items()):
            if rec.get("uid") == uid:
                _tokens.pop(tok, None)
        return True, None, u.get("name")


# ---------------------------------------------------------------- 后台角色
# 站长由 admins.json 的 "owner" 字段指定；名单里其余人是管理员。
# 光有账号还不够：进后台还要输入站长/管理员密钥。
# 站长可以在后台改这个密钥，改完落盘到 <根>\admin_key.json，重启也保持。
OWNER_FALLBACK = "AnxueP"          # admins.json 没写 owner 时，用这个名字当站长
# 后台密钥没有「默认值」：首次启动随机生成并写入 admin_key.json；
# 文件不存在时由 ensure_owner_key() 在启动时重新随机生成（只打印一次）。
KEY_FILE = os.path.join(DATA_ROOT, "admin_key.json")
KEY_MIN_LEN = 6
KEY_MAX_LEN = 64


def ensure_owner_key():
    """启动时调用：admin_key.json 不存在就随机生成一个并只打印一次。

    返回 (key, generated)。文件存在但内容无效也视为未初始化，重新生成。
    后台解锁接口不会在文件缺失时自动生成（避免被猜出流程）；启动时生成。
    """
    data = _load(KEY_FILE, None)
    if isinstance(data, dict):
        k = data.get("key")
        if isinstance(k, str) and k.strip():
            return k.strip(), False
    import secrets as _secrets
    new_key = "vls" + _secrets.token_urlsafe(18)
    _save(KEY_FILE, {"key": new_key, "updatedAt": int(time.time() * 1000)})
    print("  [后台] 首次启动：已随机生成后台密钥并写入 admin_key.json", flush=True)
    print("  [后台] 后台密钥（只显示这一次，请妥善保存）: %s" % new_key, flush=True)
    return new_key, True


def load_owner_key():
    """返回当前生效的后台密钥；文件不存在时返回空串（不自动生成）。"""
    data = _load(KEY_FILE, None)
    if isinstance(data, dict):
        k = data.get("key")
        if isinstance(k, str) and k.strip():
            return k.strip()
    return ""


def save_owner_key(new_key):
    """校验并落盘新密钥，返回 (ok, err)"""
    k = (new_key or "").strip()
    if len(k) < KEY_MIN_LEN:
        return False, "密钥至少 %d 位" % KEY_MIN_LEN
    if len(k) > KEY_MAX_LEN:
        return False, "密钥最多 %d 位" % KEY_MAX_LEN
    if any(c.isspace() for c in k):
        return False, "密钥不能包含空格"
    _save(KEY_FILE, {"key": k, "updatedAt": int(time.time() * 1000)})
    return True, None


def key_is_custom():
    """后台密钥文件存在且有效。（不存在没有默认密钥，后台会拒绝解锁）"""
    return bool(load_owner_key())


def key_initialized():
    return key_is_custom()

# 密钥尝试限流：同一 IP 5 次失败后锁 10 分钟
_KEY_FAILS = {}                    # ip -> {"count": n, "until": ts}
_KEY_MAX_TRIES = 5
_KEY_LOCK_SECONDS = 600


def owner_name():
    data = _load(ADMINS_FILE, {})
    owner = data.get("owner") if isinstance(data, dict) else None
    if isinstance(owner, str) and owner.strip():
        return owner.strip()
    names = admins()
    return OWNER_FALLBACK if (not names or OWNER_FALLBACK in names) else names[0]


def role_of(name):
    """'owner' / 'admin' / None"""
    if not name:
        return None
    if name == owner_name():
        return "owner"
    if name in admins():
        return "admin"
    return None


def _client_ip(key):
    return key or "-"


def key_locked(ip):
    rec = _KEY_FAILS.get(_client_ip(ip))
    if not rec:
        return 0
    left = int(rec.get("until", 0) - time.time())
    return max(0, left)


def clear_key_fails():
    """改完密钥后把失败锁全部清掉"""
    _KEY_FAILS.clear()


def check_owner_key(key, ip="-"):
    """校验后台密钥。成功返回 True；失败会计数，超限锁定。"""
    if key_locked(ip) > 0:
        return False, "尝试次数过多，请 %d 秒后再试" % key_locked(ip)
    current = load_owner_key()
    if not current:
        return False, "后台密钥尚未初始化，请重启服务或让站长设置"
    if hmac.compare_digest(str(key or ""), current):
        _KEY_FAILS.pop(_client_ip(ip), None)
        return True, None
    rec = _KEY_FAILS.setdefault(_client_ip(ip), {"count": 0, "until": 0})
    rec["count"] = rec.get("count", 0) + 1
    left = _KEY_MAX_TRIES - rec["count"]
    if left <= 0:
        rec["until"] = time.time() + _KEY_LOCK_SECONDS
        rec["count"] = 0
        return False, "尝试次数过多，已锁定 %d 分钟" % (_KEY_LOCK_SECONDS // 60)
    return False, "密钥错误（还可尝试 %d 次）" % left


def mail_configured():
    cfg = _load(MAIL_CONFIG_FILE, None)
    return isinstance(cfg, dict) and bool(cfg.get("host"))


def _send_mail(to_addr, subject, body_text):
    # 测试环境：不真发。
    #
    # 测试账号用 @test.local 这种不存在的域名，真发出去会被退信
    #（163 会回一张「DNS 解析域名失败」的图），既脏了邮箱，
    # 又让每个套件多等十几秒 SMTP 超时。
    # 冒烟测试注册不用邮箱（走手机号），所以这里直接当成功。
    if os.environ.get("ASS_TEST_MODE") == "1":
        return True, None

    cfg = _load(MAIL_CONFIG_FILE, None)
    if not isinstance(cfg, dict) or not cfg.get("host"):
        return False, "not_configured"
    # 配了 SMTP 但还没填授权码时，别去连服务器，直接当没配处理
    if not (cfg.get("password") or "").strip():
        return False, "no_password"
    try:
        from email.header import Header
        from email.mime.text import MIMEText
        msg = MIMEText(body_text, "plain", "utf-8")
        msg["Subject"] = Header(subject, "utf-8")
        sender = (cfg.get("from") or cfg.get("user") or "").strip()
        msg["From"] = sender
        msg["To"] = to_addr
        port = int(cfg.get("port") or 465)
        if int(cfg.get("ssl", 1)):
            srv = smtplib.SMTP_SSL(cfg["host"], port, timeout=15)
        else:
            srv = smtplib.SMTP(cfg["host"], port, timeout=15)
            try:
                srv.starttls()
            except Exception:
                pass
        srv.login(cfg.get("user", ""), cfg.get("password", ""))
        srv.sendmail(sender, [to_addr], msg.as_string())
        srv.quit()
        return True, None
    except smtplib.SMTPAuthenticationError:
        return False, "auth_failed"
    except Exception as e:
        return False, str(e)


# ---------------------------------------------------------------- passwords
def make_salt():
    return secrets.token_hex(16)


def hash_password(password, salt):
    return hashlib.sha256((salt + password).encode("utf-8")).hexdigest()


def verify_password(password, salt, expected):
    return hmac.compare_digest(hash_password(password, salt), expected)


# ---------------------------------------------------------------- lookups
# 账号上的资料字段默认值。老账号没有这些键，读的时候补上。
PROFILE_DEFAULTS = {
    "avatar": "",        # 头像：data URL（小图）或 /uploads/xxx
    "bio": "",           # 个人简介
    "theme": "auto",     # auto / light / dark
    "settings": {},      # 杂项开关
}


def ensure_profile(user):
    """给老账号补上资料字段，返回同一个 dict。"""
    if not isinstance(user, dict):
        return user
    for k, v in PROFILE_DEFAULTS.items():
        if k not in user:
            user[k] = (dict(v) if isinstance(v, dict) else v)
    return user


def rename(uid, new_name):
    """
    改名。用户名是主键式的展示名，改名要做三件事：
      1. 校验格式 + 敏感词 + 重名
      2. 同步 admins.json（否则站长/管理员一改名就掉权限）
      3. 返回新账号

    用户码**不跟着变** —— 按需求锁死。
    """
    new_name = (new_name or "").strip()
    if not USERNAME_RE.match(new_name):
        return False, "用户名需 2-20 位，只能包含中英文、数字、下划线", None
    ok_name, hit = check_username(new_name)
    if not ok_name:
        return False, ("用户名不能包含「%s」这类游戏娱乐相关的字"
                       "（本站只做学习内容）" % hit), None

    with _lock:
        users = load_users()
        u = users.get(uid)
        if not u:
            return False, "账号不存在", None
        old_name = u.get("name") or ""
        if new_name == old_name:
            return True, None, u                    # 没变，直接过

        taken_uid, _ = _by_name(users, new_name)
        if taken_uid and taken_uid != uid:
            return False, "用户名已被占用", None

        u["name"] = new_name
        save_users(users)

        # 同步管理员名单
        try:
            admins = _load(ADMINS_FILE, None)
            if isinstance(admins, dict):
                changed = False
                if admins.get("owner") == old_name:
                    admins["owner"] = new_name
                    changed = True
                names = admins.get("names")
                if isinstance(names, list) and old_name in names:
                    admins["names"] = [new_name if n == old_name else n for n in names]
                    changed = True
                if changed:
                    _save(ADMINS_FILE, admins)
        except Exception as e:
            # 名单同步失败不该让改名失败，但要让调用方知道
            print("   [accounts] 同步 admins.json 失败：%s" % e, flush=True)

        return True, None, u


def update_profile(uid, patch):
    """
    更新资料。patch 里只认以下键：
      avatar / bio / theme / settings
    返回 (ok, error, user)
    """
    allowed = {"avatar", "bio", "theme", "settings"}
    bad = set(patch) - allowed
    if bad:
        return False, "不支持的字段：%s" % "、".join(sorted(bad)), None

    with _lock:
        users = load_users()
        u = users.get(uid)
        if not u:
            return False, "账号不存在", None
        ensure_profile(u)

        if "avatar" in patch:
            av = (patch["avatar"] or "").strip()
            if av and not (av.startswith("data:image/") or av.startswith("/uploads/")):
                return False, "头像格式不正确", None
            if len(av) > 400_000:
                return False, "头像太大了（压缩后仍超过 400KB），换一张吧", None
            u["avatar"] = av

        if "bio" in patch:
            bio = (patch["bio"] or "").strip()
            if len(bio) > 120:
                return False, "个人简介最多 120 字", None
            u["bio"] = bio

        if "theme" in patch:
            t = patch["theme"] or "auto"
            if t not in ("auto", "light", "dark"):
                return False, "主题只能是 auto / light / dark", None
            u["theme"] = t

        if "settings" in patch:
            st = patch["settings"]
            if not isinstance(st, dict):
                return False, "settings 必须是对象", None
            # 默认只允许布尔值，防止塞垃圾进来。
            # 例外：下面是「字符串型」的设置键，要保留原值（转成 bool 会变成
            # True —— 曾经把 ai_provider / grade 存成 True 导致 500）。
            STR_KEYS = ("grade", "ai_provider", "github")
            clean = {}
            for k, v in st.items():
                if not isinstance(k, str) or len(k) > 32:
                    continue
                if k in STR_KEYS:
                    if isinstance(v, str):
                        clean[k] = v.strip()[:20]
                    elif v:
                        # 非字符串真值（旧数据里的 True）不当字符串用，丢掉
                        pass
                    continue
                clean[k] = bool(v)
            u["settings"] = clean

        save_users(users)
        return True, None, u


def normalize_handle(h):
    """去掉前面的 @，去空白。查重和展示都用这个。"""
    return (h or "").strip().lstrip("@").strip()


def handle_taken(users, handle, except_uid=None):
    """用户码是否已经被占。

    **区分大小写**：@Tom 被占了，@tom 还能注册。
    这样每个用户码只有唯一一种写法，不会出现「看着一样其实不同」的混乱。
    """
    h = normalize_handle(handle)
    if not h:
        return False
    for uid, u in users.items():
        if uid == except_uid:
            continue
        if (u.get("handle") or "") == h:
            return True
    return False


def check_handle(h, is_owner=False):
    """检查用户码格式。返回 (ok, error)。

    is_owner=True 时允许使用 HANDLE_OWNER_ONLY 里的码（目前只有 anxuep）。
    """
    h = normalize_handle(h)
    if not h:
        return False, "请填写用户码"
    if not HANDLE_RE.match(h):
        return False, "用户码需 4-20 位，字母开头，只能包含字母、数字、下划线"
    # 保留词不分大小写：@Admin / @ADMIN 也不能给
    low = h.lower()
    if low in HANDLE_RESERVED:
        return False, "这个用户码是系统保留的，换一个吧"
    if low in HANDLE_OWNER_ONLY and not is_owner:
        return False, "这个用户码是站长专用的"
    return True, None


_PINYIN_HINT = {
    "a": "a", "b": "b", "c": "c", "d": "d", "e": "e", "f": "f", "g": "g",
    "h": "h", "i": "i", "j": "j", "k": "k", "l": "l", "m": "m", "n": "n",
    "o": "o", "p": "p", "q": "q", "r": "r", "s": "s", "t": "t", "u": "u",
    "v": "v", "w": "w", "x": "x", "y": "y", "z": "z",
}


def suggest_handle(users, name, seed=""):
    """
    自动生成一个没被占的用户码。

    用户名是中文的话没法直接转拼音（不想引入依赖），
    所以取「能用的字母数字」当底，不够长就用 an + 随机串。

    每次调用都从候选池里随机挑，不会永远给同一个 ——
    否则用户点「随机」等于没点。
    """
    import random as _rnd

    base = "".join(ch for ch in (name or "") if ch.isascii() and ch.isalnum())
    base = re.sub(r"[^A-Za-z0-9_]", "", base)
    if not base or not base[0].isalpha():
        base = "an" + base
    base = base[:16]

    def usable(h):
        return (not handle_taken(users, h)) and h.lower() not in HANDLE_RESERVED

    # 收集一批候选，最后随机挑一个
    pool = []

    # 1) 原名本身（够长才要）
    if len(base) >= 4 and usable(base):
        pool.append(base)

    # 2) 原名 + 短后缀：ab12 这种
    for _ in range(14):
        tail = "".join(_rnd.choice(string.ascii_lowercase + string.digits)
                       for _ in range(_rnd.choice([2, 3, 4])))
        cand = (base or "an")[:20 - len(tail)] + tail
        if cand[0].isalpha() and usable(cand):
            pool.append(cand)

    # 3) 纯随机：an + 8 位，中文名兜底用
    for _ in range(14):
        cand = "an" + "".join(_rnd.choice(string.ascii_lowercase + string.digits)
                              for _ in range(8))
        if usable(cand):
            pool.append(cand)

    if pool:
        return _rnd.choice(pool)

    # 兜底（几乎不会到）：纯数字后缀递增
    i = 1
    while True:
        cand = (base or "an")[:15] + str(i)
        if usable(cand):
            return cand
        i += 1


def _by_handle(users, h):
    """按用户码查（**区分大小写**）。returns (uid, user)。"""
    target = normalize_handle(h)
    if not target:
        return None, None
    for uid, u in users.items():
        if (u.get("handle") or "") == target:
            return uid, u
    return None, None


def _by_name(users, name):
    low = name.lower()
    for uid, u in users.items():
        if u.get("name", "").lower() == low:
            return uid, u
    return None, None


def _by_email(users, email):
    low = email.lower()
    for uid, u in users.items():
        if u.get("email", "").lower() == low:
            return uid, u
    return None, None


def _by_phone(users, phone):
    for uid, u in users.items():
        if u.get("phone", "") == phone:
            return uid, u
    return None, None


# ---------------------------------------------------------------- 注册验证
#
# 为什么要验证：
#   以前注册不验证，填个邮箱/手机号就能建号。按月租收费之后，
#   一个人可以开无限小号，每个号都能领免费额度，收费体系形同虚设。
#
# 怎么验证：
#   只做**邮箱验证码**。手机号要走短信通道（要资质、要钱），暂时不做；
#   所以新注册必须填邮箱，并且收得到验证码。
#
# 对老账号：
#   完全不影响。现在库里有 4 个账号根本没填联系方式，
#   强制验证会把它们锁死，所以只对「新注册」这一步生效。
CODE_TTL = 600          # 验证码 10 分钟有效
CODE_MAX_TRIES = 5      # 最多试 5 次，防止暴力猜


def load_email_codes():
    d = _load(EMAIL_CODES_FILE, {})
    return d if isinstance(d, dict) else {}


def _prune_codes(codes):
    """丢掉过期的，别让文件无限长"""
    now = time.time()
    return {k: v for k, v in codes.items() if (v or {}).get("expires", 0) > now}


def _send_log():
    """邮箱验证码发送记录：用于 IP 限流、每日上限和过期清理。"""
    d = _load(EMAIL_SEND_LOG_FILE, {})
    return d if isinstance(d, dict) else {}


def _send_allowed(email, ip):
    """同一邮箱/IP 每分钟 1 次；同一邮箱每天 5 次、同一 IP 每天 30 次。"""
    now = time.time()
    log = _send_log()
    # 清理：只保留最近 24h 的记录
    log = {k: v for k, v in log.items() if isinstance(v, list) and any(t > now - 86400 for t in v)}
    def recent(key, window):
        return sum(1 for t in log.get(key, []) if t > now - window)
    # 同一邮箱 60 秒（已有旧逻辑也保留）
    if recent("e:" + email, 60) >= 1:
        return False, "发得太频繁，请 60 秒后再试"
    # IP 每分钟 1 次
    if ip and recent("ip:" + ip, 60) >= 1:
        return False, "请求太频繁，请 60 秒后再试"
    # 日上限
    if recent("e:" + email, 86400) >= 5:
        return False, "这个邮箱今天发送次数已用完"
    if ip and recent("ip:" + ip, 86400) >= 30:
        return False, "今天的发送次数已用完，请明天再试"
    return True, ""


def _send_mark(email, ip):
    now = time.time()
    log = _send_log()
    log.setdefault("e:" + email, []).append(now)
    if ip:
        log.setdefault("ip:" + ip, []).append(now)
    _save(EMAIL_SEND_LOG_FILE, log)


def send_register_code(name, email, ip=""):
    """给注册流程发一个验证码。返回 {ok, hint/devCode}。"""
    email = (email or "").strip()
    if not email:
        return {"ok": False, "error": "请填写邮箱，注册需要邮箱验证"}
    if not EMAIL_RE.match(email):
        return {"ok": False, "error": "邮箱格式不正确"}

    with _lock:
        users = load_users()
        if _by_email(users, email)[1]:
            return {"ok": False, "error": "该邮箱已注册"}

        codes = _prune_codes(load_email_codes())
        allowed, why = _send_allowed(email, ip)
        if not allowed:
            return {"ok": False, "error": why}
        old = codes.get(email) or {}
        if old and time.time() - float(old.get("sent", 0)) < 60:
            wait = int(60 - (time.time() - float(old.get("sent", 0))))
            return {"ok": False, "error": "发得太频繁，请 %d 秒后再试" % max(1, wait)}
        _send_mark(email, ip)

        code = "".join(random.choice(string.digits) for _ in range(6))
        codes[email] = {
            "code": code,
            "name": (name or "").strip(),      # 绑定这次要注册的用户名
            "expires": time.time() + CODE_TTL,
            "sent": time.time(),
            "tries": 0,
        }
        _save(EMAIL_CODES_FILE, codes)

    sent, why = _send_mail(
        email, "VLSH 注册验证码",
        "你的注册验证码是 %s，%d 分钟内有效。\n如果不是你本人操作，忽略即可。"
        % (code, CODE_TTL // 60))

    out = {"ok": True, "hint": "验证码已发送到 %s" % email}
    if not sent:
        if why in ("not_configured", "no_password", "auth_failed"):
            # 邮件通道没配好：把码显示给前端，否则谁都注册不了
            out["devCode"] = code
            out["warn"] = "邮件通道没配置好，验证码直接显示"
        else:
            out["warn"] = "邮件发送失败：" + str(why)
    return out


def verify_register_code(email, code):
    """校验注册验证码。返回 (ok, 错误文案)。通过后把码作废。"""
    email = (email or "").strip()
    code = str(code or "").strip()
    if not email or not code:
        return False, "请填写邮箱和验证码"
    with _lock:
        codes = _prune_codes(load_email_codes())
        rec = codes.get(email)
        if not rec:
            return False, "验证码已过期，请重新获取"
        if int(rec.get("tries", 0)) >= CODE_MAX_TRIES:
            codes.pop(email, None)
            _save(EMAIL_CODES_FILE, codes)
            return False, "试错次数太多，请重新获取验证码"
        if not hmac.compare_digest(str(rec.get("code", "")), code):
            rec["tries"] = int(rec.get("tries", 0)) + 1
            codes[email] = rec
            _save(EMAIL_CODES_FILE, codes)
            left = CODE_MAX_TRIES - rec["tries"]
            return False, "验证码不对（还能试 %d 次）" % max(0, left)
        # 验证通过：立刻作废，一个码只能用一次
        codes.pop(email, None)
        _save(EMAIL_CODES_FILE, codes)
        return True, ""


def require_register_verify():
    """是否强制新注册走邮箱验证。

    留一个环境变量开关：本地调试 / 批量建测试号时可以关掉。
    ASS_TEST_MODE=1 时自动关闭——几百个自测在跑，不该被验证码卡住。
    """
    if os.environ.get("ASS_TEST_MODE") == "1":
        return False
    v = os.environ.get("VLSH_REGISTER_VERIFY", "").strip().lower()
    if v in ("0", "false", "off", "no"):
        return False
    return True


# ---------------------------------------------------------------- auth
def register(name, password, email="", phone="", handle="", code=""):
    name = (name or "").strip()
    email = (email or "").strip()
    phone = (phone or "").strip()
    if not USERNAME_RE.match(name):
        return {"ok": False, "error": "用户名需 2-16 位，只能包含中英文、数字、下划线"}
    ok_name, hit = check_username(name)
    if not ok_name:
        return {"ok": False,
                "error": "用户名不能包含「%s」这类游戏娱乐相关的字（本站只做学习内容）" % hit}
    if not email and not phone:
        return {"ok": False, "error": "请填写邮箱或手机号"}
    if email and not EMAIL_RE.match(email):
        return {"ok": False, "error": "邮箱格式不正确"}
    if phone and not PHONE_RE.match(phone):
        return {"ok": False, "error": "手机号格式不正确（11 位）"}
    if len(password or "") < 6:
        return {"ok": False, "error": "密码至少 6 位"}

    # 新注册必须过邮箱验证码：不然可以无限开小号白嫖免费额度
    if require_register_verify():
        if not email:
            return {"ok": False, "error": "注册需要邮箱验证，请填写邮箱"}
        okv, errv = verify_register_code(email, code)
        if not okv:
            return {"ok": False, "error": errv}

    with _lock:
        users = load_users()

        # 用户码：给了就校验，没给就自动生成一个
        want_handle = normalize_handle(handle)
        if want_handle:
            is_owner = (name.lower() == (owner_name() or "").lower())
            ok_h, err_h = check_handle(want_handle, is_owner=is_owner)
            if not ok_h:
                return {"ok": False, "error": err_h}
            if handle_taken(users, want_handle):
                return {"ok": False,
                        "error": "用户码 @%s 已被占用（区分大小写，@%s 是另一个码）"
                                 % (want_handle, want_handle.lower())}
            want_handle = want_handle
        else:
            want_handle = suggest_handle(users, name)

        if _by_name(users, name)[1]:
            return {"ok": False, "error": "用户名已被占用"}
        if email and _by_email(users, email)[1]:
            return {"ok": False, "error": "该邮箱已注册"}
        if phone and _by_phone(users, phone)[1]:
            return {"ok": False, "error": "该手机号已注册"}

        salt = make_salt()
        uid = "u" + secrets.token_hex(8)
        users[uid] = {
            "id": uid, "name": name, "handle": want_handle,
            "email": email, "phone": phone,
            "salt": salt, "hash": hash_password(password, salt),
            "createdAt": int(time.time() * 1000),
            "avatar": "", "bio": "",
            "theme": "auto", "settings": {},
        }
        save_users(users)
        user = users[uid]
        return {"ok": True, "token": issue_token(uid), "user": user}


def login(name, password):
    name = (name or "").strip()
    with _lock:
        users = load_users()
        uid, user = _by_name(users, name)
        if not user:
            uid, user = _by_email(users, name)
        if not user:
            uid, user = _by_phone(users, name)
        if not user and name.startswith("@"):
            uid, user = _by_handle(users, name)
        if not user:
            return {"ok": False, "error": "用户名或密码错误"}
        if not verify_password(password or "", user["salt"], user["hash"]):
            return {"ok": False, "error": "用户名或密码错误"}

        return {"ok": True, "token": issue_token(user["id"]), "user": user}


def issue_token(uid):
    tok = secrets.token_urlsafe(32)
    with _lock:
        _tokens[tok] = {"uid": uid, "expires": time.time() + TOKEN_TTL}
    return tok


def resolve_token(token):
    """
    凭 token 拿用户。

    返回的是**账号完整记录**（含 salt/hash），因为服务端要用来改密码、改资料。
    绝对不要直接把它发给前端 —— 一律先过 serve.py 的 public_user() 脱敏。
    """
    if not token:
        return None
    with _lock:
        rec = _tokens.get(token)
        if not rec:
            return None
        if rec["expires"] < time.time():
            _tokens.pop(token, None)
            return None
    u = load_users().get(rec["uid"])
    if not u:
        return None
    ensure_profile(u)
    return u


def logout(token):
    with _lock:
        _tokens.pop(token or "", None)


# ---------------------------------------------------------------- reset
def forgot(email):
    email = (email or "").strip()
    hint = "如果该邮箱已注册，重置码已发送"
    if not email:
        return {"ok": False, "error": "请填写邮箱"}
    with _lock:
        users = load_users()
        uid, user = _by_email(users, email)
        if not user:
            return {"ok": True, "hint": hint}
        code = "".join(random.choice(string.digits) for _ in range(6))
        resets = {k: v for k, v in load_resets().items() if v.get("expires", 0) > time.time()}
        resets[uid] = {"code": code, "expires": time.time() + RESET_TTL, "tries": 0}
        _save(RESETS_FILE, resets)

    sent, why = _send_mail(email, "VLSH 密码重置码",
                           "你的重置码是 %s，30 分钟内有效。" % code)
    out = {"ok": True, "hint": hint}
    if not sent:
        if why in ("not_configured", "no_password", "auth_failed"):
            # 邮件通道还没配好：直接把码给前端，方便自测和紧急找回
            out["devCode"] = code
            if why == "auth_failed":
                out["warn"] = "邮箱授权码无效，邮件没发出去；先把码显示给你"
        else:
            out["warn"] = "邮件发送失败：" + str(why)
    return out


def reset(email, code, new_password):
    email = (email or "").strip()
    if len(new_password or "") < 6:
        return {"ok": False, "error": "密码至少 6 位"}
    with _lock:
        users = load_users()
        uid, user = _by_email(users, email)
        if not user:
            return {"ok": False, "error": "邮箱或重置码错误"}
        resets = load_resets()
        rec = resets.get(uid)
        if not rec:
            return {"ok": False, "error": "没有待用的重置码，请重新获取"}
        if rec.get("expires", 0) < time.time():
            resets.pop(uid, None)
            _save(RESETS_FILE, resets)
            return {"ok": False, "error": "重置码已过期，请重新获取"}
        if rec.get("tries", 0) >= 5:
            resets.pop(uid, None)
            _save(RESETS_FILE, resets)
            return {"ok": False, "error": "尝试次数过多，请重新获取"}
        rec["tries"] = rec.get("tries", 0) + 1
        if not hmac.compare_digest(rec.get("code", ""), str(code or "").strip()):
            _save(RESETS_FILE, resets)
            return {"ok": False, "error": "邮箱或重置码错误"}

        salt = make_salt()
        user["salt"] = salt
        user["hash"] = hash_password(new_password, salt)
        users[uid] = user
        save_users(users)
        resets.pop(uid, None)
        _save(RESETS_FILE, resets)
        return {"ok": True}


# ================================================================ OAuth 账号
#
# 第三方登录建号跟普通注册共用同一套校验（用户名格式、敏感词、重名），
# 区别只有两点：
#   1. 没有密码 —— 存一份随机 hash，登录走 OAuth，密码登录走不通
#   2. 记录第三方身份，下次登录靠 (provider, extId) 找回账号

def _find_by_oauth(users, provider, ext_id):
    """按第三方身份找本地账号。返回 (uid, user)。"""
    if not provider or not ext_id:
        return None, None
    for uid, u in users.items():
        links = u.get("oauth") or {}
        if str(links.get(provider) or "") == str(ext_id):
            return uid, u
    return None, None


def register_oauth(provider, ext_id, name, password, email="", handle="",
                   avatar="", from_name=""):
    """
    用第三方身份建号。

    password 是用户自己设的 —— OAuth 账号也允许设置密码，
    这样以后既能量码登录也能用密码登录。不给密码就生成一份随机的，
    那份随机密码谁也不知道，等于只能走 OAuth。

    name 建议值来自第三方昵称，但一定过校验；不过就由调用方让用户重填。
    """
    provider = (provider or "").strip().lower()
    ext_id = str(ext_id or "").strip()
    if not provider or not ext_id:
        return {"ok": False, "error": "第三方身份信息缺失"}

    name = (name or "").strip() or (from_name or "").strip()
    email = (email or "").strip()

    if not USERNAME_RE.match(name):
        return {"ok": False, "error": "用户名需 2-16 位，只能包含中英文、数字、下划线"}
    ok_name, hit = check_username(name)
    if not ok_name:
        return {"ok": False,
                "error": "用户名不能包含「%s」这类游戏娱乐相关的字"
                         "（本站只做学习内容）" % hit}
    if len(password or "") < 6:
        return {"ok": False, "error": "密码至少 6 位"}

    with _lock:
        users = load_users()

        # 这个第三方身份已经建过号了吗
        exist_uid, _ = _find_by_oauth(users, provider, ext_id)
        if exist_uid:
            return {"ok": False, "error": "该 %s 账号已绑定其他用户" % provider}

        want_handle = normalize_handle(handle)
        if want_handle:
            is_owner = (name.lower() == (owner_name() or "").lower())
            ok_h, err_h = check_handle(want_handle, is_owner=is_owner)
            if not ok_h:
                return {"ok": False, "error": err_h}
            if handle_taken(users, want_handle):
                return {"ok": False,
                        "error": "用户码 @%s 已被占用" % want_handle}
        else:
            want_handle = suggest_handle(users, name)

        if _by_name(users, name)[1]:
            return {"ok": False, "error": "用户名已被占用"}
        if email and _by_email(users, email)[1]:
            # 邮箱已被普通账号占用时不报错，只是不写进去 ——
            # 否则第三方登录会因为「你注册过」直接失败，
            # 用户会觉得莫名其妙。邮箱留空，让他自己去设置里绑。
            email = ""

        salt = make_salt()
        uid = "u" + secrets.token_hex(8)
        users[uid] = {
            "id": uid, "name": name, "handle": want_handle,
            "email": email, "phone": "",
            "salt": salt, "hash": hash_password(password, salt),
            "createdAt": int(time.time() * 1000),
            "avatar": avatar or "", "bio": "",
            "theme": "auto", "settings": {},
            # 第三方身份表：{"github": "12345", "qq": "ABCD"}
            "oauth": {provider: ext_id},
        }
        save_users(users)
        user = users[uid]
        return {"ok": True, "token": issue_token(uid), "user": user}


def oauth_login(provider, ext_id):
    """
    第三方身份已绑定 → 直接登录。

    没绑定返回 {"ok": False, "needBind": True}，上层据此走「填资料」流程。
    """
    provider = (provider or "").strip().lower()
    ext_id = str(ext_id or "").strip()
    with _lock:
        users = load_users()
        uid, user = _find_by_oauth(users, provider, ext_id)
        if not user:
            return {"ok": False, "needBind": True,
                    "error": "该 %s 账号还没绑定本站账号" % provider}
        return {"ok": True, "token": issue_token(user["id"]), "user": user}


def bind_oauth(uid, provider, ext_id):
    """
    已登录用户绑定第三方账号。

    两种冲突都要拦：
      - 这个第三方身份已经绑给别人了
      - 这个用户已经绑过同平台另一个号
    """
    provider = (provider or "").strip().lower()
    ext_id = str(ext_id or "").strip()
    if not provider or not ext_id:
        return False, "第三方身份信息缺失"
    with _lock:
        users = load_users()
        owner_uid, _ = _find_by_oauth(users, provider, ext_id)
        if owner_uid and owner_uid != uid:
            return False, "该 %s 账号已绑定其他用户" % provider
        u = users.get(uid)
        if not u:
            return False, "账号不存在"
        links = dict(u.get("oauth") or {})
        old = links.get(provider)
        if old and str(old) != ext_id:
            return False, "你已绑定过另一个 %s 账号，请先解绑" % provider
        links[provider] = ext_id
        u["oauth"] = links
        save_users(users)
        return True, ""


def unbind_oauth(uid, provider):
    """
    解绑。解绑前必须确认他还留得下登录方式 ——
    既没有密码也没有别的第三方，解绑后就进不来了。
    """
    provider = (provider or "").strip().lower()
    with _lock:
        users = load_users()
        u = users.get(uid)
        if not u:
            return False, "账号不存在"
        links = dict(u.get("oauth") or {})
        if provider not in links:
            return False, "没有绑定过 %s" % provider
        rest = {k: v for k, v in links.items() if k != provider}
        if not rest:
            return False, "这是你唯一的登录方式，解绑后就进不来了"
        u["oauth"] = rest
        save_users(users)
        return True, ""


def oauth_links(uid):
    """给前端看：这个账号绑了哪些平台。"""
    users = load_users()
    u = users.get(uid)
    if not u:
        return {}
    return dict(u.get("oauth") or {})
