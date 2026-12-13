# -*- coding: utf-8 -*-
"""
VLSH - 打赏与 AI 用量记账

规则（站长定）：
  - 免费用户：只能用智谱 GLM-4-Flash（免费），每分钟 3 次
  - 赞助过的用户：可以用 DeepSeek-V4.1-Flash
         每天最多 30 轮对话，且每天总用量不超过 5000 tokens
  - 赞助金额随意，一次赞助永久可用（没有月租、没有到期时间）

设计要点：
  - 所有额度都按**自然日**算：day 存本地日期 YYYY-MM-DD，跨天自动归零，
    不需要任何定时任务去清零。
  - 两道闸：轮数 30 和 tokens 5000，谁先到谁生效。
  - 记账失败绝不能影响 AI 调用本身：统计坏了是小事，
    把用户的正常提问弄挂是大事。
"""
import datetime
import json
import os
import time

import db

# 赞助用户每天能用的 DeepSeek 总量（token）
DAILY_TOKEN_LIMIT = 5000

# 赞助用户每天最多问几轮 DeepSeek 对话（自然日，第二天自动重置）
# 和 token 上限是两道独立的闸：谁先到谁生效。
DAILY_CHAT_LIMIT = 30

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


# ---------------------------------------------------------------- 赞助
def get_sponsor(uid):
    """返回赞助记录，没赞助过就返回 None"""
    if not uid:
        return None
    try:
        conn = db._connect()
        row = conn.execute(
            "SELECT uid, total_yuan, note, created_at, updated_at "
            "FROM sponsors WHERE uid = ?", (uid,)).fetchone()
        return dict(row) if row else None
    except Exception:
        return None


def is_owner(uid):
    """是不是站长（含在管理员名单里的人）。

    站长的 Key 就是他自己掏的，没必要给自己设限：不限轮数、不限 token。
    """
    if not uid:
        return False
    try:
        import accounts
        users = accounts.load_users()
        u = users.get(uid)
        if not u:
            return False
        return bool(accounts.role_of(u.get("name") or ""))
    except Exception:
        return False


def is_active(uid):
    """这个用户能不能用 DeepSeek。

    - 站长 / 管理员：永远可以（用的是自己的 Key）
    - 其他人：赞助过（金额 > 0）就行，永久有效

    名字保留 is_active，因为 ai_summary / ai_tutor 的限流都调它，
    改名字要动好几处，没必要。
    """
    if is_owner(uid):
        return True
    sp = get_sponsor(uid)
    if not sp:
        return False
    try:
        return float(sp.get("total_yuan") or 0) > 0
    except (TypeError, ValueError):
        return False


def sponsor_amount(uid):
    """累计赞助了多少钱"""
    sp = get_sponsor(uid)
    if not sp:
        return 0.0
    try:
        return float(sp.get("total_yuan") or 0)
    except (TypeError, ValueError):
        return 0.0


def grant(uid, amount=1.0, note=""):
    """记一笔赞助。金额随意，多次赞助累加。

    返回累计金额；uid 为空返回 None。
    """
    if not uid:
        return None
    try:
        amt = float(amount or 0)
    except (TypeError, ValueError):
        amt = 0.0
    now = now_ms()
    cur = get_sponsor(uid)
    total = (float(cur.get("total_yuan") or 0) if cur else 0.0) + amt
    conn = db._connect()
    conn.execute(
        "INSERT INTO sponsors (uid, total_yuan, note, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(uid) DO UPDATE SET total_yuan = excluded.total_yuan, "
        "note = excluded.note, updated_at = excluded.updated_at",
        (uid, total, (note or "").strip()[:200],
         (cur or {}).get("created_at") or now, now))
    return total


def revoke(uid):
    """撤销赞助资格（记录保留，金额清零，方便日后对账）"""
    if not uid:
        return
    now = now_ms()
    conn = db._connect()
    conn.execute(
        "INSERT INTO sponsors (uid, total_yuan, note, created_at, updated_at) "
        "VALUES (?, 0, '', ?, ?) "
        "ON CONFLICT(uid) DO UPDATE SET total_yuan = 0, updated_at = excluded.updated_at",
        (uid, now, now))


def list_sponsors():
    """所有赞助记录，按金额倒序"""
    try:
        conn = db._connect()
        rows = conn.execute(
            "SELECT uid, total_yuan, note, created_at, updated_at "
            "FROM sponsors ORDER BY total_yuan DESC").fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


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


def remaining_tokens(uid):
    """今天还剩多少 token（赞助用户）"""
    used = usage_of(uid)["total_tokens"]
    return max(0, DAILY_TOKEN_LIMIT - used)


def is_quota_exhausted(uid):
    """今天的 token 是不是用完了"""
    return usage_of(uid)["total_tokens"] >= DAILY_TOKEN_LIMIT


def usage_summary(uid):
    """给前端显示的一整包状态"""
    active = is_active(uid)
    today_u = usage_of(uid)
    owner = is_owner(uid)
    return {
        "paid": active,
        "owner": owner,
        "sponsor": sponsor_amount(uid),
        "today": today_u,
        # 今天的 token 额度（站长不限）
        "quota": DAILY_TOKEN_LIMIT,
        "remaining": max(0, DAILY_TOKEN_LIMIT - today_u["total_tokens"]),
        "exhausted": active and not owner and
                     today_u["total_tokens"] >= DAILY_TOKEN_LIMIT,
        "unlimited": owner,
        # 今天的对话轮数（站长不限）
        "chat_turns": chat_turns_today(uid),
        "chat_limit": DAILY_CHAT_LIMIT,
        "chat_remaining": chat_remaining(uid),
        "chat_exhausted": active and not owner and is_chat_limit_hit(uid),
        "free_model": "glm-4-flash",
        "paid_model": "deepseek-flash",
        "free_rate_max": FREE_RATE_MAX,
        "free_rate_window": FREE_RATE_WINDOW,
    }


# ---------------------------------------------------------------- 权限
def can_use_deepseek(uid):
    """能不能用 DeepSeek：赞助过（或站长），且今天的 5000 tokens 没用完。

    站长不受限：Key 是他自己的，给他设限没意义。

    注意：这里**不含**每日对话轮数限制 —— 那个只针对聊天，
    摘要/翻译/出题这些工具不该被「30 轮」卡住（见 can_chat_deepseek）。
    """
    if is_owner(uid):
        return True, ""
    if not is_active(uid):
        return False, "DeepSeek 需要先赞助，金额随意"
    if is_quota_exhausted(uid):
        return False, ("今天的 %d tokens 已经用完了，明天自动恢复"
                       % DAILY_TOKEN_LIMIT)
    return True, ""


def can_chat_deepseek(uid):
    """聊天专用的判断：在 can_use_deepseek 之上再加「今天 30 轮」。"""
    if is_owner(uid):
        return True, ""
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
