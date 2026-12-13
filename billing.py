# -*- coding: utf-8 -*-
"""
VLSH - 月租与 AI 用量记账

规则（站长定）：
  - 免费用户：只能用智谱 GLM-4-Flash（免费），每分钟 3 次
  - 月租用户：可以用 DeepSeek-V4.1-Flash，每 30 天 30 万 tokens
             额度用完 → 退回免费模型；续费后重新计算
  - 4.99 元 / 30 天，站长手动开通

设计要点：
  - 用量按天分桶存（day 是本地日期 YYYY-MM-DD），但额度按**订阅周期**
    累计：起点 = 到期时间 - 30 天。用户哪天开通就从哪天算，不是按自然月，
    这样 28 号开通的人不会一开通就只剩 3 天额度。
  - 到期判断用「expires_at > now」，过期即失效，不需要任何定时任务。
  - 记账失败绝不能影响 AI 调用本身：统计坏了是小事，
    把用户的正常提问弄挂是大事。
"""
import datetime
import json
import os
import time

import db

# 月租单价与时长
PRICE_YUAN = 4.99
DAYS_PER_PERIOD = 30

# 每个订阅周期的 DeepSeek 额度（不是每天！）
# 30 万 tokens 约等于每天 1 万，正常问几十道题够用；
# 成本上限约 2-3 元，4.99 的定价收得住。
QUOTA_PER_PERIOD = 300000

# 月租用户每天最多问几轮 DeepSeek 对话（自然日，第二天自动重置）
# 和 token 额度是两道独立的闸：谁先到谁生效。
DAILY_CHAT_LIMIT = 25

# 免费档每分钟次数（与 ai_summary.RATE_MAX 对应，独立配置便于调整）
FREE_RATE_MAX = 3
FREE_RATE_WINDOW = 60

# 收款信息放仓库外面的配置文件里（和 mail_config.json 同级），
# 这样收款码/微信名不会被提交到 GitHub。
# db.DATA_DIR 是 <仓库>/data，再上两级才是 <根>（对应当前的 D:\dsh）。
PAY_FILE = os.path.abspath(os.path.join(db.DATA_DIR, "..", "..", "pay_config.json"))

# 收款码图片同样放仓库外面，避免被 git 提交
PAY_QR_FILE = os.path.abspath(os.path.join(db.DATA_DIR, "..", "..", "pay-qr.png"))


def load_pay():
    """读收款配置。没有就返回空配置（前端据此提示「联系站长」）。"""
    default = {"wechat": "", "note": "", "qr": False}
    try:
        with open(PAY_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            default.update({k: d.get(k) for k in default if k in d})
    except Exception:
        pass
    return default


def save_pay(cfg):
    """只落盘认识的字段"""
    keys = ("wechat", "note", "qr")
    out = {k: cfg[k] for k in keys if k in cfg}
    os.makedirs(os.path.dirname(PAY_FILE), exist_ok=True)
    tmp = PAY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PAY_FILE)


def today():
    """本地日期字符串，按天分桶用"""
    return datetime.date.today().isoformat()


def now_ms():
    return int(time.time() * 1000)


# ---------------------------------------------------------------- 月租
def get_subscription(uid):
    """返回该用户的月租记录，没有就返回 None"""
    if not uid:
        return None
    conn = db._connect()
    row = conn.execute(
        "SELECT uid, expires_at, note, created_at, updated_at "
        "FROM subscriptions WHERE uid = ?", (uid,)).fetchone()
    return dict(row) if row else None


def is_active(uid):
    """月租是否在有效期内"""
    sub = get_subscription(uid)
    if not sub:
        return False
    return int(sub.get("expires_at") or 0) > now_ms()


def expires_at(uid):
    sub = get_subscription(uid)
    return int(sub.get("expires_at") or 0) if sub else 0


def grant(uid, days=DAYS_PER_PERIOD, note="", extend=True):
    """给用户开通/续费。

    extend=True 时在原到期时间上顺延（续费不浪费剩余天数），
    否则从当前时间重新算。
    """
    if not uid:
        return None
    now = now_ms()
    cur = get_subscription(uid)
    base = now
    if extend and cur and int(cur.get("expires_at") or 0) > now:
        base = int(cur["expires_at"])
    new_exp = base + int(days) * 86400000
    conn = db._connect()
    conn.execute(
        "INSERT INTO subscriptions (uid, expires_at, note, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(uid) DO UPDATE SET expires_at = excluded.expires_at, "
        "note = excluded.note, updated_at = excluded.updated_at",
        (uid, new_exp, note or "", (cur or {}).get("created_at") or now, now))
    return new_exp


def revoke(uid):
    """立刻取消月租（到期时间设成现在）"""
    if not uid:
        return
    now = now_ms()
    conn = db._connect()
    conn.execute(
        "INSERT INTO subscriptions (uid, expires_at, note, created_at, updated_at) "
        "VALUES (?, 0, '', ?, ?) "
        "ON CONFLICT(uid) DO UPDATE SET expires_at = 0, updated_at = excluded.updated_at",
        (uid, now, now))


def list_subscriptions():
    """所有开通过的记录，按到期时间倒序"""
    conn = db._connect()
    rows = conn.execute(
        "SELECT uid, expires_at, note, created_at, updated_at "
        "FROM subscriptions ORDER BY expires_at DESC").fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- 对话轮数
def chat_turns_today(uid):
    """今天已经问了几轮 DeepSeek 对话"""
    if not uid:
        return 0
    try:
        conn = db._connect()
        row = conn.execute(
            "SELECT turns FROM ai_chat_turns WHERE uid = ? AND day = ?",
            (uid, today())).fetchone()
        return int(row["turns"] or 0) if row else 0
    except Exception:
        return 0


def add_chat_turn(uid):
    """记一轮对话。异常吞掉，别因为记账把正常提问弄挂。"""
    if not uid:
        return
    try:
        conn = db._connect()
        conn.execute(
            "INSERT INTO ai_chat_turns (uid, day, turns, last_at) "
            "VALUES (?, ?, 1, ?) "
            "ON CONFLICT(uid, day) DO UPDATE SET "
            "turns = turns + 1, last_at = excluded.last_at",
            (uid, today(), now_ms()))
    except Exception:
        pass


def chat_remaining(uid):
    """今天还剩几轮对话"""
    return max(0, DAILY_CHAT_LIMIT - chat_turns_today(uid))


def is_chat_limit_hit(uid):
    """今天的对话轮数是不是用完了"""
    return chat_turns_today(uid) >= DAILY_CHAT_LIMIT


# ---------------------------------------------------------------- 用量
def add_usage(uid, prompt_tokens=0, completion_tokens=0, calls=1):
    """累加当天的用量。任何异常都吞掉——记账不能拖垮 AI 调用。"""
    if not uid:
        return
    try:
        p = max(0, int(prompt_tokens or 0))
        c = max(0, int(completion_tokens or 0))
        conn = db._connect()
        conn.execute(
            "INSERT INTO ai_usage (uid, day, prompt_tokens, completion_tokens, "
            "calls, last_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(uid, day) DO UPDATE SET "
            "prompt_tokens = prompt_tokens + excluded.prompt_tokens, "
            "completion_tokens = completion_tokens + excluded.completion_tokens, "
            "calls = calls + excluded.calls, last_at = excluded.last_at",
            (uid, today(), p, c, max(0, int(calls)), now_ms()))
    except Exception:
        pass


def usage_of(uid, day=None):
    """某个用户某天的用量；day 默认今天"""
    if not uid:
        return {"prompt_tokens": 0, "completion_tokens": 0,
                "total_tokens": 0, "calls": 0}
    day = day or today()
    conn = db._connect()
    row = conn.execute(
        "SELECT prompt_tokens, completion_tokens, calls FROM ai_usage "
        "WHERE uid = ? AND day = ?", (uid, day)).fetchone()
    if not row:
        return {"prompt_tokens": 0, "completion_tokens": 0,
                "total_tokens": 0, "calls": 0}
    p = int(row["prompt_tokens"] or 0)
    c = int(row["completion_tokens"] or 0)
    return {"prompt_tokens": p, "completion_tokens": c,
            "total_tokens": p + c, "calls": int(row["calls"] or 0)}


def period_start_ms(uid):
    """当前订阅周期的起点（毫秒）。

    额度按「订阅周期」算，不是按自然月：用户哪天开通，就从哪天开始算 30 天。
    起点 = 到期时间 - 30 天。续费时到期时间顺延，起点自然跟着往后推。
    没开通或已过期就返回 0（表示不适用）。
    """
    exp = expires_at(uid)
    if exp <= now_ms():
        return 0
    return exp - DAYS_PER_PERIOD * 86400000


def period_usage(uid):
    """当前订阅周期内累计的用量。按天分桶存，这里加起来。"""
    empty = {"prompt_tokens": 0, "completion_tokens": 0,
             "total_tokens": 0, "calls": 0}
    if not uid:
        return empty
    start = period_start_ms(uid)
    if not start:
        return empty
    start_day = datetime.date.fromtimestamp(start / 1000).isoformat()
    conn = db._connect()
    row = conn.execute(
        "SELECT COALESCE(SUM(prompt_tokens),0) AS p, "
        "COALESCE(SUM(completion_tokens),0) AS c, "
        "COALESCE(SUM(calls),0) AS n "
        "FROM ai_usage WHERE uid = ? AND day >= ?", (uid, start_day)).fetchone()
    if not row:
        return empty
    p = int(row["p"] or 0)
    c = int(row["c"] or 0)
    return {"prompt_tokens": p, "completion_tokens": c,
            "total_tokens": p + c, "calls": int(row["n"] or 0)}


def remaining_tokens(uid):
    """本周期还剩多少 token 额度（只对月租用户有意义）"""
    used = period_usage(uid)["total_tokens"]
    return max(0, QUOTA_PER_PERIOD - used)


def is_quota_exhausted(uid):
    """本周期内的付费额度是否已经用完"""
    return period_usage(uid)["total_tokens"] >= QUOTA_PER_PERIOD


def usage_summary(uid):
    """给前端显示的一整包状态"""
    active = is_active(uid)
    today_u = usage_of(uid)
    period_u = period_usage(uid) if active else {
        "prompt_tokens": 0, "completion_tokens": 0,
        "total_tokens": 0, "calls": 0}
    return {
        "paid": active,
        "expires_at": expires_at(uid),
        "today": today_u,
        "period": period_u,
        "quota": QUOTA_PER_PERIOD,
        "remaining": max(0, QUOTA_PER_PERIOD - period_u["total_tokens"]),
        "exhausted": active and period_u["total_tokens"] >= QUOTA_PER_PERIOD,
        # 每天 25 轮对话（只影响 DeepSeek 聊天，不影响工具）
        "chat_turns": chat_turns_today(uid),
        "chat_limit": DAILY_CHAT_LIMIT,
        "chat_remaining": chat_remaining(uid),
        "chat_exhausted": active and is_chat_limit_hit(uid),
        "price": PRICE_YUAN,
        "days": DAYS_PER_PERIOD,
        "free_model": "glm-4-flash",
        "paid_model": "deepseek-flash",
        "free_rate_max": FREE_RATE_MAX,
        "free_rate_window": FREE_RATE_WINDOW,
    }


# ---------------------------------------------------------------- 权限
def can_use_deepseek(uid):
    """能不能用付费模型：必须是有效月租，且本周期额度没用完。

    注意：这里**不含**每日对话轮数限制 —— 那个只针对聊天，
    摘要/翻译/出题这些工具不该被「25 轮」卡住（见 can_chat_deepseek）。
    """
    if not is_active(uid):
        return False, "DeepSeek 需要月租，请先开通"
    if is_quota_exhausted(uid):
        return False, ("本月的 %d tokens 额度已用完，" % QUOTA_PER_PERIOD) +\
            "续费后重新计算"
    return True, ""


def can_chat_deepseek(uid):
    """聊天专用的判断：在 can_use_deepseek 之上再加「今天 25 轮」。"""
    ok, why = can_use_deepseek(uid)
    if not ok:
        return False, why
    if is_chat_limit_hit(uid):
        return False, ("今天的 %d 轮对话已经用完了，明天自动恢复"
                       % DAILY_CHAT_LIMIT)
    return True, ""


def pick_provider(uid, want):
    """决定这次调用实际用哪个后端。

    用户想用 deepseek 但没权限时，自动退回免费的 glm，而不是报错卡死。
    返回 (provider, note)，note 是给用户看的提示，None 表示没降级。
    """
    want = (want or "glm").strip().lower()
    if want == "deepseek":
        ok, why = can_use_deepseek(uid)
        if ok:
            return "deepseek", None
        return "glm", why
    return "glm", None


def extract_usage(meta):
    """从 ai_summary 返回的 meta 里取出 (prompt, completion) token 数"""
    if not isinstance(meta, dict):
        return 0, 0
    u = meta.get("usage") or {}
    if not isinstance(u, dict):
        return 0, 0
    try:
        p = int(u.get("prompt_tokens") or 0)
    except (TypeError, ValueError):
        p = 0
    try:
        c = int(u.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        c = 0
    return max(0, p), max(0, c)
