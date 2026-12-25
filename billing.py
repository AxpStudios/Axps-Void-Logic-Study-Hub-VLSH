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

# 赞助用户每天最多联网搜索几次（自然日）。
# 一次搜索会把 prompt 涨到几千 tokens，不限次会把 5000 额度瞬间烧光。
DAILY_SEARCH_LIMIT = 10

# Claude / GPT 累计金额须严格大于 50；沿用相同日 token 与对话轮数上限。
PREMIUM_MIN_SPONSOR = 50.0
# 待 8341 开通的名单仅用于显示状态及额度规则；切换/配置入口必须校验已配置的模型。
PREMIUM_PROVIDERS = ("claude", "gpt", "kimi-k3", "kimi-k2.5", "glm-5.3",
                     "glm-4.7-flash", "qwen3.8-max", "minimax-m3", "doubao-seed-2.1-pro")
PROVIDER_CAPS = {pid: {"id": pid, "daily_chat": DAILY_CHAT_LIMIT,
                       "daily_tokens": DAILY_TOKEN_LIMIT} for pid in PREMIUM_PROVIDERS}

# 免费档每分钟次数（与 ai_summary.RATE_MAX 对应，独立配置便于调整）
FREE_RATE_MAX = 3
FREE_RATE_WINDOW = 60

# 收款信息放仓库外面的配置文件里（和 mail_config.json 同级），
# 这样收款码/微信名不会被提交到 GitHub。
# db.DATA_DIR 是 <仓库>/data，再上两级才是 <根>（对应当前的 D:\ltcs）。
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


def unlock_for(uid, provider="deepseek"):
    """按后端判断赞助档；站长/管理员例外，新档须累计金额严格大于 50。"""
    provider = (provider or "glm").strip().lower()
    if provider == "glm" or is_owner(uid):
        return True, ""
    amount = sponsor_amount(uid)
    if provider == "deepseek":
        return (True, "") if amount > 0 else (False, "DeepSeek 需要先赞助，金额随意")
    if provider in PREMIUM_PROVIDERS:
        if amount > PREMIUM_MIN_SPONSOR:
            return True, ""
        return False, "%s 需要累计赞助超过 ¥%.0f（当前 ¥%.2f）" % (
            (provider.capitalize()), PREMIUM_MIN_SPONSOR, amount)
    return False, "未知的 AI 后端"


def can_chat_provider(uid, provider="deepseek"):
    """所有付费档共用每日 30 轮与 5000 tokens；轮数仅约束聊天。"""
    provider = (provider or "glm").strip().lower()
    if provider not in PREMIUM_PROVIDERS and provider != "deepseek":
        return True, ""
    ok, why = unlock_for(uid, provider)
    if not ok or is_owner(uid):
        return ok, why
    if is_quota_exhausted(uid):
        return False, ("今天的 %d tokens 已经用完了，明天自动恢复" % DAILY_TOKEN_LIMIT)
    if is_chat_limit_hit(uid):
        return False, ("今天的 %d 轮对话已经用完了，明天自动恢复" % DAILY_CHAT_LIMIT)
    return True, ""


def provider_for_user(uid, want):
    """得到用户的选择提示；用于订阅页展示对应的解锁/额度原因。"""
    want = (want or "glm").strip().lower()
    if want in PREMIUM_PROVIDERS or want == "deepseek":
        ok, why = can_chat_provider(uid, want)
        return want, (None if ok else why)
    return "glm", None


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
        out = [dict(r) for r in rows]
        # 补上用户名，后台直接显示名字，不用看裸 uid
        try:
            import accounts as _acct
            users = _acct.load_users()
            for it in out:
                u = users.get(it.get("uid")) or {}
                it["name"] = u.get("name") or ""
        except Exception:
            pass
        return out
    except Exception:
        return []


# ---------------------------------------------------------------- 赞助申请
# 用户转账后自己提交「金额 + 微信交易单号」，站长在后台核对微信账单后点通过。
# 这一步省掉的是「来回问用户名」，核对金额仍然得站长亲自看微信 —— 个人收款码
# 没有支付回调，这是绕不开的。
CLAIM_STATUS = ("pending", "approved", "rejected")


def _claim_dict(row):
    if not row:
        return None
    d = dict(row)
    try:
        d["amount"] = float(d.get("amount") or 0)
    except (TypeError, ValueError):
        d["amount"] = 0.0
    return d


def get_claim(cid):
    if not cid:
        return None
    try:
        conn = db._connect()
        row = conn.execute(
            "SELECT * FROM sponsor_claims WHERE id = ?", (cid,)).fetchone()
        return _claim_dict(row)
    except Exception:
        return None


def list_claims(status="pending", limit=100):
    """列赞助申请。status 传 'all' 看全部。"""
    try:
        conn = db._connect()
        if status == "all":
            rows = conn.execute(
                "SELECT * FROM sponsor_claims ORDER BY created_at DESC LIMIT ?",
                (limit,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM sponsor_claims WHERE status = ? "
                "ORDER BY created_at DESC LIMIT ?", (status, limit)).fetchall()
        return [_claim_dict(r) for r in rows]
    except Exception:
        return []


def claim_counts():
    """各状态的条数，后台标签上显示小红点用"""
    try:
        conn = db._connect()
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM sponsor_claims GROUP BY status"
        ).fetchall()
        out = {"pending": 0, "approved": 0, "rejected": 0}
        for r in rows:
            if r["status"] in out:
                out[r["status"]] = int(r["n"] or 0)
        return out
    except Exception:
        return {"pending": 0, "approved": 0, "rejected": 0}


def submit_claim(uid, name, amount, trade_no="", note=""):
    """用户提交一条赞助申请。返回 (ok, 结果或错误文案)。

    校验：
      - 金额必须 > 0（金额随意，但不填或填 0 没意义）
      - 单号是 0-40 字，可留空
      - 单号不能和已有「待核对/已通过」的申请重复（防一张截图反复领）
      - 同一用户同时只能有一条待核对的申请（避免刷屏）
    """
    if not uid:
        return False, "请先登录"
    try:
        amt = float(amount or 0)
    except (TypeError, ValueError):
        amt = 0.0
    if amt <= 0:
        return False, "金额要大于 0"
    if amt > 100000:
        return False, "金额太大了，确认一下是不是填错了"
    trade_no = (trade_no or "").strip()
    if len(trade_no) > 40:
        trade_no = trade_no[:40]

    conn = db._connect()
    try:
        # 同一用户已有待核对的申请 → 不让他重复提交
        row = conn.execute(
            "SELECT id FROM sponsor_claims WHERE uid = ? AND status = 'pending'",
            (uid,)).fetchone()
        if row:
            return False, "你已经有一条申请在等站长核对，不用重复提交"

        if trade_no:
            dup = conn.execute(
                "SELECT id, uid FROM sponsor_claims WHERE trade_no = ? "
                "AND status != 'rejected'", (trade_no,)).fetchone()
            if dup:
                return False, "这个交易单号已经提交过了"

        cid = "sc_" + os.urandom(8).hex()
        now = now_ms()
        conn.execute(
            "INSERT INTO sponsor_claims (id, uid, name, amount, trade_no, note, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
            (cid, uid, (name or "").strip()[:40], amt, trade_no,
             (note or "").strip()[:200], now))
        _notify_owner_claim(cid, (name or "").strip()[:40], amt, trade_no,
                            (note or "").strip()[:200])
        return True, {"id": cid, "amount": amt}
    except Exception as e:
        return False, "提交失败：%s" % str(e)[:60]


def _notify_owner_claim(cid, name, amount, trade_no, note):
    """用户提交赞助申请后，给站长邮箱发一封通知。

    失败不影响用户提交 —— 通知是附加功能，邮件挂了不能让用户白填。
    """
    try:
        import accounts
        to_addr = ""
        try:
            cfg = accounts._load(accounts.MAIL_CONFIG_FILE, None) or {}
            to_addr = (cfg.get("to") or cfg.get("user") or "").strip()
        except Exception:
            pass
        if not to_addr:
            return False
        body = (
            "VLSH 收到一条新的赞助申请，请去后台核对微信账单。\n\n"
            "用户：%s\n"
            "金额：¥%.2f\n"
            "交易单号：%s\n"
            "备注：%s\n"
            "申请号：%s\n\n"
            "核对后到 后台 → 会员 → 赞助申请 里点「通过」或「驳回」。\n"
            % (name or "(没填)", amount or 0,
               trade_no or "(没填)", note or "(没填)", cid)
        )
        accounts._send_mail(to_addr, "VLSH 有新的赞助申请：%s ¥%.2f"
                            % (name or "(没填)", amount or 0), body)
        return True
    except Exception:
        return False


def approve_claim(cid, who=""):
    """站长通过一条申请：记账 + 标记已通过。返回 (ok, 结果或错误)。"""
    claim = get_claim(cid)
    if not claim:
        return False, "没有这条申请"
    if claim.get("status") != "pending":
        return False, "这条申请已经处理过了"
    conn = db._connect()
    try:
        # 先标记状态（带上 status='pending' 条件，防并发重复处理）
        cur = conn.execute(
            "UPDATE sponsor_claims SET status = 'approved', decided_at = ?, "
            "decided_by = ? WHERE id = ? AND status = 'pending'",
            (now_ms(), (who or "")[:40], cid))
        if cur.rowcount == 0:
            return False, "这条申请已经被处理过了"
        # 再记一笔赞助（金额进累计）
        total = grant(claim.get("uid"), amount=claim.get("amount") or 0,
                      note="申请 %s" % cid)
        return True, {"id": cid, "uid": claim.get("uid"),
                      "amount": claim.get("amount"), "total": total}
    except Exception as e:
        return False, "通过失败：%s" % str(e)[:60]


def reject_claim(cid, who=""):
    """驳回一条申请"""
    claim = get_claim(cid)
    if not claim:
        return False, "没有这条申请"
    if claim.get("status") != "pending":
        return False, "这条申请已经处理过了"
    conn = db._connect()
    try:
        cur = conn.execute(
            "UPDATE sponsor_claims SET status = 'rejected', decided_at = ?, "
            "decided_by = ? WHERE id = ? AND status = 'pending'",
            (now_ms(), (who or "")[:40], cid))
        if cur.rowcount == 0:
            return False, "这条申请已经被处理过了"
        return True, {"id": cid}
    except Exception as e:
        return False, "驳回失败：%s" % str(e)[:60]


def my_latest_claim(uid):
    """这个用户最近一条申请（前端显示状态用）"""
    if not uid:
        return None
    try:
        conn = db._connect()
        row = conn.execute(
            "SELECT * FROM sponsor_claims WHERE uid = ? "
            "ORDER BY created_at DESC LIMIT 1", (uid,)).fetchone()
        return _claim_dict(row)
    except Exception:
        return None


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


# ---------------------------------------------------------------- 联网搜索次数
def search_used_today(uid):
    """今天已经用了几次联网搜索"""
    if not uid:
        return 0
    try:
        conn = db._connect()
        row = conn.execute(
            "SELECT used FROM ai_web_searches WHERE uid = ? AND day = ?",
            (uid, today())).fetchone()
        return int(row["used"] or 0) if row else 0
    except Exception:
        return 0


def add_search(uid, n=1):
    """记一次联网搜索。异常吞掉，别影响正常对话。"""
    if not uid:
        return
    try:
        conn = db._connect()
        conn.execute(
            "INSERT INTO ai_web_searches (uid, day, used, last_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(uid, day) DO UPDATE SET "
            "used = used + excluded.used, last_at = excluded.last_at",
            (uid, today(), max(0, int(n)), now_ms()))
    except Exception:
        pass


def search_remaining(uid):
    """今天还能联网搜索几次"""
    return max(0, DAILY_SEARCH_LIMIT - search_used_today(uid))


def is_search_limit_hit(uid):
    """今天的联网搜索次数是不是用完了"""
    return search_used_today(uid) >= DAILY_SEARCH_LIMIT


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
    sponsor = sponsor_amount(uid)
    return {
        "paid": active,
        "owner": owner,
        "sponsor": sponsor,
        "premium_unlocked": owner or sponsor > PREMIUM_MIN_SPONSOR,
        "premium_min_sponsor": PREMIUM_MIN_SPONSOR,
        "provider_caps": dict(PROVIDER_CAPS),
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
        # 今天的联网搜索次数（站长不限）
        "search_used": search_used_today(uid),
        "search_limit": DAILY_SEARCH_LIMIT,
        "search_remaining": search_remaining(uid),
        "search_exhausted": active and not owner and is_search_limit_hit(uid),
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
    return can_chat_provider(uid, "deepseek")


def can_chat_deepseek(uid):
    """聊天专用的判断：在 can_use_deepseek 之上再加「今天 30 轮」。"""
    return can_chat_provider(uid, "deepseek")


def pick_provider(uid, want):
    """决定这次调用实际用哪个后端。

    用户想用 deepseek 但没权限时，自动退回免费的 glm，而不是报错卡死。
    返回 (provider, note)，note 是给用户看的提示，None 表示没降级。
    """
    want = (want or "glm").strip().lower()
    actual, why = provider_for_user(uid, want)
    if actual != "glm" and why is not None:
        return "glm", why
    return actual, None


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
