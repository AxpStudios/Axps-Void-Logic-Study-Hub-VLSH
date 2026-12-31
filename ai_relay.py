# -*- coding: utf-8 -*-
"""VLSH 的 AI 扩展 API：独立 Key、余额账本与 OpenAI / Anthropic 协议适配。"""
from decimal import Decimal, ROUND_HALF_UP, ROUND_CEILING
import hashlib
import math
import secrets
import threading
import time

import ai_summary as ai
import billing
import db

# 公开报价：元/百万 token（钱包内部用整数微元，不使用浮点余额累加）。
RATE_UNITS = {"glm": 20, "deepseek": 120}
MAX_BODY = 512 * 1024
MAX_TOKENS = 8192
MAX_MESSAGES = 120
MAX_TEXT = 24000
MAX_BLOCKS = 64
_SIGNAL = threading.Event()
MIN_BALANCE = 1  # Minimum per-call hold in micro-yuan.
_current_key = threading.local()


def _now():
    return int(time.time() * 1000)


def _price_model(provider):
    return {"glm": "glm-4.7-flash", "deepseek": "deepseek-flash"}[provider]


def public_model(provider):
    return {"glm": "glm-4.7-flash", "deepseek": "DeepSeek-V4.1-Flash"}[provider]


def provider_for(model):
    name = (model or "").strip().lower()
    return {"glm-4.7-flash": "glm", "vlsh-glm": "glm", "deepseek-flash": "deepseek",
            "deepseek-v4.1-flash": "deepseek", "vlsh-deepseek": "deepseek",
            "claude-vlsh-glm": "glm", "claude-vlsh-deepseek": "deepseek",
            "claude-deepseek-flash": "deepseek"}.get(name, "")


def _schema():
    conn = db._connect()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS ai_api_keys (
            id TEXT PRIMARY KEY,
            uid TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            keyHash TEXT NOT NULL UNIQUE,
            prefix TEXT NOT NULL,
            creditTotal INTEGER NOT NULL DEFAULT 0,
            spentTotal INTEGER NOT NULL DEFAULT 0,
            createdAt INTEGER NOT NULL DEFAULT 0,
            lastUsedAt INTEGER NOT NULL DEFAULT 0,
            revokedAt INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_ai_api_keys_user ON ai_api_keys(uid, createdAt DESC);
        CREATE TABLE IF NOT EXISTS ai_api_wallet_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL,
            op TEXT NOT NULL,
            amount INTEGER NOT NULL,
            sponsorTotal TEXT NOT NULL DEFAULT '0',
            ref TEXT NOT NULL UNIQUE,
            createdAt INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_ai_api_wallet_user ON ai_api_wallet_events(uid, id DESC);
        CREATE TABLE IF NOT EXISTS ai_api_reservations (
            id TEXT PRIMARY KEY,
            uid TEXT NOT NULL,
            keyId TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            promptText TEXT NOT NULL DEFAULT '',
            reserved INTEGER NOT NULL,
            promptMax INTEGER NOT NULL,
            completionMax INTEGER NOT NULL,
            maxTokens INTEGER NOT NULL,
            temperature TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'held',
            promptTokens INTEGER NOT NULL DEFAULT 0,
            completionTokens INTEGER NOT NULL DEFAULT 0,
            charged INTEGER NOT NULL DEFAULT 0,
            createdAt INTEGER NOT NULL DEFAULT 0,
            settledAt INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_ai_api_res_held ON ai_api_reservations(status, createdAt);
        CREATE TABLE IF NOT EXISTS ai_api_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL,
            keyId TEXT NOT NULL,
            reservationId TEXT NOT NULL DEFAULT '',
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            protocol TEXT NOT NULL DEFAULT '',
            inputTokens INTEGER NOT NULL DEFAULT 0,
            outputTokens INTEGER NOT NULL DEFAULT 0,
            cost INTEGER NOT NULL DEFAULT 0,
            createdAt INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_ai_api_usage_user ON ai_api_usage(uid, id DESC);
    """)


def _sponsor_micros(uid):
    """赞助人民币以十进制文本计；不把旧浮点金额误认为已开通用户的钱包。

    未登记赠款的公开手动赞助是 DeepSeek 的功能开通行为，和 API 余额
    分开记账；已有明确金额的旧赞助只做一次一次性开通迁移。
    """
    conn = db._connect()
    row = conn.execute("SELECT total_yuan FROM sponsors WHERE uid=?", (uid,)).fetchone()
    if row is None:
        return 0
    amount = Decimal(str(row["total_yuan"] or "0"))
    if not amount.is_finite() or amount < 0:
        return 0
    return int((amount * 1000000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _balance(conn, uid):
    return int(conn.execute("SELECT COALESCE(SUM(amount),0) FROM ai_api_wallet_events WHERE uid=?", (uid,)).fetchone()[0] or 0)


def _format_micros(micros):
    yuan = (Decimal(int(micros)) / Decimal(1000000))
    return format(yuan.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP), "f")


def _reconcile(conn, uid, ref="", sponsor=None, op="sponsor"):
    """在调用方事务里对齐赞助与余额，同一来源只记一次。"""
    total = int((Decimal(str(sponsor)) * 1000000).to_integral_value(rounding=ROUND_HALF_UP)) if sponsor is not None else _sponsor_micros(uid)
    key = "source:" + uid
    row = conn.execute("SELECT amount, op, sponsorTotal FROM ai_api_wallet_events WHERE ref=?", (key,)).fetchone()
    if row is None and total > 0:
        conn.execute("INSERT INTO ai_api_wallet_events(uid,op,amount,sponsorTotal,ref,createdAt) VALUES (?,?,?,?,?,?)",
                     (uid, op, total, str(total), key, _now()))
    elif row and int(row["amount"]) != total:
        conn.execute("UPDATE ai_api_wallet_events SET amount=?,sponsorTotal=? WHERE ref=?", (total, str(total), key))
    if ref:
        conn.execute("INSERT OR IGNORE INTO ai_api_wallet_events(uid,op,amount,sponsorTotal,ref,createdAt) VALUES (?,?,?,?,?,?)",
                     (uid, op, total, str(total), ref, _now()))
    return total


def _keyrow(conn, uid, kid):
    row = conn.execute("SELECT * FROM ai_api_keys WHERE id=? AND uid=?", (kid, uid)).fetchone()
    return dict(row) if row else None


def _public_key(row):
    return {k: row[k] for k in ("id", "name", "prefix", "creditTotal", "spentTotal", "createdAt", "lastUsedAt", "revokedAt")}


def _key_hash(plain):
    return hashlib.sha256(plain.encode("ascii")).hexdigest()


def owner_key(uid, name="", max_active=None):
    name = str(name or "VLSH API").strip()[:60] or "VLSH API"
    kid = "ak_" + secrets.token_hex(8)
    plain = "vls-" + secrets.token_urlsafe(32)
    now = _now()
    _schema()
    with db._write_lock:
        c = db._connect()
        if max_active is not None:
            active = c.execute("SELECT COUNT(*) FROM ai_api_keys WHERE uid=? AND revokedAt=0", (uid,)).fetchone()[0]
            if active >= max_active:
                raise ValueError("最多保留 20 个有效 API Key")
        c.execute("INSERT INTO ai_api_keys(id,uid,name,keyHash,prefix,createdAt) VALUES (?,?,?,?,?,?)",
                  (kid, uid, name, _key_hash(plain), plain[:10], now))
    return {**_keyrow(c, uid, kid), "key": plain}


def _list_locked(uid):
    _schema()
    total = _reconcile(db._connect(), uid)
    conn = db._connect()
    return total, _balance(conn, uid), [_public_key(dict(r)) for r in conn.execute(
        "SELECT * FROM ai_api_keys WHERE uid=? ORDER BY createdAt DESC", (uid,))]


def _unlimited(uid):
    """Only the site owner's wallet is unlimited; admins and sponsors stay bounded."""
    try:
        import accounts
        user = accounts.load_users().get(uid)
        return bool(user and accounts.role_of(str(user.get("name") or "")) == "owner")
    except Exception:
        return False


def account(uid):
    _schema()
    unlimited = _unlimited(uid)
    with db._write_lock:
        total, bal, keys = _list_locked(uid)
    prices = {p: {"model": _price_model(p), "input": format(v/Decimal(1000), "f"), "output": format(v/Decimal(1000), "f"), "unit": "CNY per million tokens"} for p, v in RATE_UNITS.items()}
    # Usage is still metered; unlimited only says the wallet does not block calls.
    available = "unlimited" if unlimited else _format_micros(bal)
    return {"wallet": {"sponsorCredit": _format_micros(total), "balance": _format_micros(bal),
                      "available": available, "unlimited": unlimited, "unit": "CNY", "prices": prices},
            "keys": keys}


def history(uid, limit=20):
    _schema()
    rows = db._connect().execute("SELECT id,keyId,provider,model,protocol,inputTokens,outputTokens,cost,createdAt FROM ai_api_usage WHERE uid=? ORDER BY id DESC LIMIT ?", (uid, max(1, min(100, int(limit))))).fetchall()
    return [dict(r) for r in rows]


def revoke(uid, kid):
    _schema()
    with db._write_lock:
        c = db._connect()
        cursor = c.execute("UPDATE ai_api_keys SET revokedAt=? WHERE id=? AND uid=? AND revokedAt=0", (_now(), kid, uid))
        return cursor.rowcount > 0


def resolve(plain, touch=True):
    if not isinstance(plain, str) or not plain.startswith("vls-") or len(plain) > 128:
        return None
    _schema()
    with db._write_lock:
        c = db._connect()
        row = c.execute("SELECT * FROM ai_api_keys WHERE keyHash=? AND revokedAt=0", (_key_hash(plain),)).fetchone()
        if row is None:
            return None
        _reconcile(c, row["uid"])
        if touch:
            c.execute("UPDATE ai_api_keys SET lastUsedAt=? WHERE id=?", (_now(), row["id"]))
        return dict(row)


def _needed(prompt_tokens, price, output_tokens):
    """Price is CNY per million tokens; return integer micro-yuan, rounding once."""
    from fractions import Fraction
    tokens = int(prompt_tokens) + int(output_tokens)
    # (tokens / 1e6 M) * (price CNY/M) * 1e6 micro-CNY/CNY = tokens * price micro-CNY
    micros = Fraction(tokens) * Fraction(str(price))
    # nearest micro-yuan, half up for positive charges
    return (2 * micros.numerator + micros.denominator) // (2 * micros.denominator)

def _estimated_prompt(ms):
    # 没有上游 usage 时：UTF-8 字节数的上界近似。官方有 usage 时以官方为准。
    return max(1, math.ceil(sum(len(m["content"].encode("utf8")) + len(m["role"].encode("utf8")) + 8 for m in ms) / 3))


def _clean_msgs(messages, protocol):
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
        raise ValueError("messages 必须包含 1–120 条消息")
    out = []
    for m in messages:
        if not isinstance(m, dict):
            raise ValueError("消息必须是对象")
        role = m.get("role")
        if role == "developer" and protocol == "openai":
            role = "system"
        if role not in ("system", "user", "assistant"):
            raise ValueError("不支持的 role")
        body = m.get("content", m.get("text") if role == "system" and protocol == "anthropic" else None)
        if isinstance(body, str):
            text = body
        elif isinstance(body, list):
            if len(body) > MAX_BLOCKS:
                raise ValueError("消息块过多")
            text = []
            for b in body:
                if not isinstance(b, dict) or b.get("type") != "text" or not isinstance(b.get("text"), str):
                    raise ValueError("目前支持文本消息，不支持图片或工具块")
                text.append(b["text"])
            text = "\n".join(text)
        else:
            raise ValueError("content 必须是文本或文本块数组")
        if len(text) > MAX_TEXT:
            raise ValueError("单条消息过长")
        out.append({"role": role, "content": text})
    return out


def parse_chat(body, protocol, endpoint_model):
    if not isinstance(body, dict):
        raise ValueError("请求必须是 JSON 对象")
    if endpoint_model:
        model = body.get("model") or endpoint_model
    else:
        model = body.get("model")
    if not isinstance(model, str) or len(model) > 80:
        raise ValueError("缺少 model")
    # Anthropic endpoint may be addressed by its stable model alias.
    if endpoint_model and model == endpoint_model:
        provider = provider_for(endpoint_model)
        model = _price_model(provider)
    else:
        provider = provider_for(model)
        model = _price_model(provider) if provider else model
    if not provider:
        raise ValueError("未知模型，仅支持 glm-4.7-flash 与 DeepSeek-V4.1-Flash")
    if body.get("tools") or body.get("functions") or body.get("tool_choice"):
        raise ValueError("不支持工具调用")
    ms = body.get("messages")
    if not isinstance(ms, list) or not ms:
        raise ValueError("messages 不能为空")
    if endpoint_model and provider_for(model) != provider_for(endpoint_model):
        raise ValueError("模型与接口路径不一致")
    ms = _clean_msgs(ms, protocol)
    if protocol == "anthropic":
        s = body.get("system")
        if s is not None:
            sys = _clean_msgs([{"role": "system", "content": s}], protocol)[0]["content"]
            ms = [{"role": "system", "content": sys}] + ms
    max_tokens = body.get("max_tokens", body.get("max_completion_tokens", 1024))
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or not 1 <= max_tokens <= MAX_TOKENS:
        raise ValueError("max_tokens 必须在 1–8192 之间")
    temp = body.get("temperature", 0.3)
    if isinstance(temp, bool) or not isinstance(temp, (int, float)) or not math.isfinite(temp) or not 0 <= temp <= 2:
        raise ValueError("temperature 必须在 0–2 之间")
    if body.get("stream") not in (None, False, True):
        raise ValueError("stream 仅支持 true / false")
    if body.get("stream_options") is not None and body.get("stream_options") not in ({"include_usage": True}, {"include_usage": False}):
        raise ValueError("stream_options 仅支持 include_usage")
    if body.get("n", 1) != 1 or body.get("top_k") is not None and protocol != "anthropic":
        raise ValueError("仅支持单条输出或当前协议的采样参数")
    if protocol == "anthropic" and body.get("stop_sequences") is not None:
        stop = body["stop_sequences"]
        if not isinstance(stop, list) or len(stop) > 8 or any(not isinstance(x, str) or len(x) > 128 for x in stop):
            raise ValueError("stop_sequences 无效")
    # Upstream 永远不发 tools/web-search；只将文本重新交给允许的两家模型。
    return ms, provider, model, max_tokens, str(temp)


def _quote_units(provider):
    """Quoted CNY per million tokens (0.02 yuan = 20 units of 0.001 yuan)."""
    return RATE_UNITS[provider] / Decimal(1000)


def reserve(uid, provider, ms, max_tokens, model, temperature):
    """Freeze worst-case cost in micro-CNY; settlement releases the remainder."""
    rid = "ar_" + secrets.token_hex(12)
    price = _quote_units(provider)
    now = _now()
    with db._write_lock:
        _schema()
        c = db._connect()
        c.execute("DELETE FROM ai_api_reservations WHERE status='held' AND createdAt < ?", (now - 15 * 60 * 1000,))
        _reconcile(c, uid)
        balance = _balance(c, uid)
        prompt_max = _estimated_prompt(ms)
        completion_max = int(max_tokens)
        # 上游 usage 在调用结束前不可知，所以整次上限先冻结；完成时按实际用量结算、释放多余部分。
        worst = max(1, _needed(int(prompt_max), _quote_units(provider), int(completion_max)))
        if not _unlimited(uid) and worst > balance:
            raise ValueError("API 余额不足")
        c.execute("INSERT INTO ai_api_reservations(id,uid,keyId,provider,model,reserved,promptMax,completionMax,maxTokens,temperature,status,createdAt) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (rid, uid, getattr(_current_key, "value", ""), provider, model, worst, prompt_max, completion_max, max_tokens, temperature, "held", now))
        c.execute("INSERT INTO ai_api_wallet_events(uid,op,amount,sponsorTotal,ref,createdAt) VALUES (?,?,?,?,?,?)",
                  (uid, "hold", -worst, "", "reservation:"+rid+":hold", now))
    return rid, worst


def _settle(uid, rid, written, price, meta, usage, protocol, text=""):
    if not isinstance(usage, dict) or not usage:
        supplied_usage = meta.get("usage") if isinstance(meta, dict) else None
        usage = supplied_usage if isinstance(supplied_usage, dict) else {}
    p, o = billing.extract_usage({"usage": usage})
    supplied = usage.get("prompt_tokens", usage.get("input_tokens"))
    supplied_out = usage.get("completion_tokens", usage.get("output_tokens"))
    def counted(x):
        return isinstance(x, int) and not isinstance(x, bool) and x >= 0
    # Only accept numbers from an actual upstream response. Missing usage is
    # billed by tokenizer approximation, not zero.
    if not counted(supplied) and counted(p) and p > 0:
        supplied = p
    if not counted(supplied_out) and counted(o) and o > 0:
        supplied_out = o
    p = supplied if counted(supplied) and supplied > 0 else 0
    o = supplied_out if counted(supplied_out) and supplied_out > 0 else 0
    if p <= 0:
        p = written or _estimated_prompt([{"role":"user","content":text}])
    if o <= 0:
        o = max(1, math.ceil(len(text.encode("utf8")) / 3))
    if not math.isfinite(price) or price <= 0:
        return 0,0,0
    cost = max(0, _needed(p, price, o))
    _schema()
    with db._write_lock:
        c = db._connect()
        row = c.execute("SELECT * FROM ai_api_reservations WHERE id=? AND uid=? AND status='held'", (rid, uid)).fetchone()
        if row is None:
            return 0, 0, 0
        if not _unlimited(uid):
            cost = min(cost, max(0, _balance(c, uid) + int(row["reserved"])))
        cursor = c.execute("UPDATE ai_api_reservations SET status='settled',promptTokens=?,completionTokens=?,charged=?,settledAt=? WHERE id=? AND uid=? AND status='held'", (p, o, cost, _now(), rid, uid))
        if not cursor.rowcount:
            return 0, 0, 0
        # 同一锁内释放预留并记录实际费用；账本和预留只在此变更一次。
        c.execute("INSERT INTO ai_api_wallet_events(uid,op,amount,sponsorTotal,ref,createdAt) VALUES (?,?,?,?,?,?)",
                  (uid, "settle", int(row["reserved"]), "", "reservation:"+rid+":settled", _now()))
        c.execute("INSERT INTO ai_api_wallet_events(uid,op,amount,sponsorTotal,ref,createdAt) VALUES (?,?,?,?,?,?)",
                  (uid, "settle", -cost, "", "reservation:"+rid+":actual", _now()))
        c.execute("UPDATE ai_api_keys SET spentTotal=spentTotal+? WHERE id=?", (cost, row["keyId"]))
        c.execute("INSERT INTO ai_api_usage(uid,keyId,reservationId,provider,model,protocol,inputTokens,outputTokens,cost,createdAt) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (uid, row["keyId"], rid, row["provider"], row["model"], protocol, p, o, cost, _now()))
    return p, o, cost


def _release(uid, rid):
    release(uid, rid)


def release(uid, rid):
    _schema()
    with db._write_lock:
        c = db._connect()
        row = c.execute("SELECT reserved FROM ai_api_reservations WHERE id=? AND uid=? AND status='held'", (rid, uid)).fetchone()
        if row is None:
            return
        cursor = c.execute("UPDATE ai_api_reservations SET status='released',settledAt=? WHERE id=? AND uid=? AND status='held'", (_now(), rid, uid))
        if cursor.rowcount:
            c.execute("INSERT INTO ai_api_wallet_events(uid,op,amount,sponsorTotal,ref,createdAt) VALUES (?,?,?,?,?,?)",
                      (uid, "settle", int(row["reserved"]), "", "reservation:"+rid+":settled", _now()))


def estimated_tokens(ms):
    return _estimated_prompt(ms)


def prepare(plain, body, protocol, endpoint_model=None):
    key = resolve(plain)
    if key is None:
        return None, None, None
    try:
        _current_key.value = key["id"]
        ms, provider, model, max_tokens, temperature = parse_chat(body, protocol, endpoint_model)
    except ValueError as e:
        return key, None, str(e)
    cfg = ai.load_config()
    if not cfg.get("enabled"):
        return key, None, "AI 扩展暂未开放"
    if not ai.is_configured(provider):
        return key, None, "所选模型暂未配置，不能生成可完成的请求"
    try:
        rid, reserved = reserve(key["uid"], provider, ms, max_tokens, model, temperature)
    except ValueError as error:
        return key, None, str(error)
    finally:
        _current_key.value = ""
    return key, {"reservation": rid, "provider": provider, "model": _price_model(provider), "price": _quote_units(provider),
                 "messages": ms, "max_tokens": max_tokens, "temperature": temperature,
                 "uid": key["uid"], "reserved": reserved, "written": sum(len(m["content"].encode("utf8")) + 16 for m in ms), "protocol": protocol}, None


def complete(req, text=None, meta=None, usage=None):
    """按 chat completion 实际输出解码并结算；流式 done 只能结算一次。"""
    if not req:
        return None
    text = (text or "").strip()
    if not text:
        _release(req["uid"], req["reservation"])
        return None
    price = _quote_units(req["provider"])
    p, o, cost = _settle(req["uid"], req["reservation"], req["written"], price, meta, usage, req["protocol"], text)
    if not p and not o and not cost:
        return None
    return {"reservation": req["reservation"], "id": "msg_" + req["reservation"][3:], "provider": req["provider"],
            "model": req["model"], "protocol": req["protocol"], "input_tokens": p, "output_tokens": o, "cost": cost,
            "text": text}


def ask_once(cfg, req, key, timeout):
    """One upstream attempt; keeps the keyed provider and usage intact for billing."""
    try:
        payload = {"model": req["model"], "messages": req["messages"],
                   "temperature": req["temperature"], "max_tokens": req["max_tokens"],
                   "stream": False}
        if req["provider"] == "deepseek":
            payload["reasoning_effort"] = "none"
            url = (cfg.get("ds_base_url") or "").strip() or ai.DEFAULT_CONFIG["ds_base_url"]
        else:
            url = (cfg.get("base_url") or "").strip() or ai.DEFAULT_CONFIG["base_url"]
        data = ai._post_json(url, payload, key, timeout)
        choices = data.get("choices") or [] if isinstance(data, dict) else []
        msg = choices[0].get("message") or {} if choices and isinstance(choices[0], dict) else {}
        text = ai._clean_reply(msg.get("content") or "")
        if not text and req["provider"] == "glm" and msg.get("reasoning_content") and choices[0].get("finish_reason") in ("stop", "length"):
            text = ai._clean_reply(msg["reasoning_content"])
        if not text:
            return False, "上游没有返回文本", None
        return True, text, {"usage": data.get("usage") if isinstance(data.get("usage"), dict) else {}, "provider": req["provider"], "model": req["model"]}
    except Exception:
        return False, "上游模型调用失败", None


def model_list():
    aliases = {"glm": "glm-4.7-flash", "deepseek": "DeepSeek-V4.1-Flash"}
    return [{"id": aliases[p], "provider": p, "model": _price_model(p), "price": format(RATE_UNITS[p]/Decimal(1000), "f"), "currency": "CNY", "price_unit": "per million tokens",
             "context_window": MAX_TEXT, "max_output_tokens": MAX_TOKENS, "image_input": p == "deepseek"} for p in ("glm", "deepseek")]
