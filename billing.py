# -*- coding: utf-8 -*-
"""
VLSH - 月租与 AI 用量记账

规则（站长定）：
  - 免费用户：只能用智谱 GLM-4-Flash（免费），每分钟 3 次
  - 月租用户：可以用 DeepSeek-V4.1-Flash，每天 30 万 tokens
             当天额度用完 → 第二天自动刷新（不是按月算）
  - 3.99 元 / 30 天，站长手动开通

设计要点：
  - 日期用本地日期 YYYY-MM-DD，不用时间戳算——跨天天然分开，
    不需要任何定时任务去清零。
  - 到期判断用「expires_at > now」，过期即失效，同样不需要定时任务。
  - 记账失败绝不能影响 AI 调用本身：统计坏了是小事，
    把用户的正常提问弄挂是大事。
"""
import datetime
import time

import db

# 每天免费额度之外的付费档用量上限
DAILY_TOKEN_LIMIT = 300000

# 月租单价与时长
PRICE_YUAN = 3.99
DAYS_PER_PERIOD = 30

# 免费档每分钟次数（与 ai_summary.RATE_MAX 对应，独立配置便于调整）
FREE_RATE_MAX = 3
FREE_RATE_WINDOW = 60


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


def remaining_tokens(uid):
    """今天还剩多少 token 额度（只对月租用户有意义）"""
    used = usage_of(uid)["total_tokens"]
    return max(0, DAILY_TOKEN_LIMIT - used)


def is_quota_exhausted(uid):
    """今天的付费额度是否已经用完"""
    return usage_of(uid)["total_tokens"] >= DAILY_TOKEN_LIMIT


def usage_summary(uid):
    """给前端显示的一整包状态"""
    active = is_active(uid)
    u = usage_of(uid)
    return {
        "paid": active,
        "expires_at": expires_at(uid),
        "today": u,
        "daily_limit": DAILY_TOKEN_LIMIT,
        "remaining": max(0, DAILY_TOKEN_LIMIT - u["total_tokens"]),
        "exhausted": active and u["total_tokens"] >= DAILY_TOKEN_LIMIT,
        "price": PRICE_YUAN,
        "days": DAYS_PER_PERIOD,
        "free_model": "glm-4-flash",
        "paid_model": "deepseek-flash",
        "free_rate_max": FREE_RATE_MAX,
        "free_rate_window": FREE_RATE_WINDOW,
    }


# ---------------------------------------------------------------- 权限
def can_use_deepseek(uid):
    """能不能用付费模型：必须是有效月租，且今天的额度没用完"""
    if not is_active(uid):
        return False, "DeepSeek 需要月租，请先开通"
    if is_quota_exhausted(uid):
        return False, "今天的 %d tokens 额度已用完，明天自动恢复" % DAILY_TOKEN_LIMIT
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
