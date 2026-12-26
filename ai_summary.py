# -*- coding: utf-8 -*-
"""
VLSH - AI 文章总结（智谱 GLM 免费模型）

不依赖第三方 SDK，只用标准库 urllib 直接调 HTTP 接口。
API Key 从 <根>\\ai_config.json 读取，不写死在代码里。

智谱的 API Key 有两种形态：
  - 老格式：一串 32 位十六进制
  - 新格式：{id}.{secret}，中间有且仅有一个英文句点
两种都直接用，接口自己认。
"""
import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_ROOT = os.path.dirname(HERE)
AI_CONFIG_FILE = os.path.join(DATA_ROOT, "ai_config.json")

DEFAULT_CONFIG = {
    "enabled": True,

    # ---- 后端选择
    # "glm"      = 智谱云端免费 Flash，所有登录用户都能用
    # "deepseek" = DeepSeek 云端 deepseek-flash（要钱，只有月租用户能用）
    # 注意：deepseek 以前指本机 Ollama，现在改成云端 API，与智谱并列。
    # 用户未显式选择引擎时可继续跟随这里的全局默认；显式选 Claude/GPT 才走新渠道。
    "default_provider": "glm",

    # ---- 智谱云端（免费档）
    "base_url": "https://open.bigmodel.cn/api/paas/v4/chat/completions",
    # GLM-4.5-Flash 已下线；GLM-4.7-Flash 在智谱定价表中仍为免费文本模型。
    "models": ["glm-4.7-flash"],
    "api_key": "",
    "timeout": 45,

    # ---- DeepSeek 云端（月租档）
    # V4.1-Flash 的模型名就是 deepseek-flash（deepseek-v4-flash 是兼容别名）
    "ds_base_url": "https://api.deepseek.com/chat/completions",
    "ds_model": "deepseek-flash",
    "ds_api_key": "",
    "ds_timeout": 60,
    "ai_api_key": "",
    "claude_api_key": "",
    "relay_api_key": "",
    "relay_base_url": "https://api.lmuai.ai/v1/models",
    "ai_timeout": 60,
    "claude_base_url": "https://api.lmuai.ai/v1/messages",
    "claude_model": "claude-sonnet-5-6",
    "gpt_base_url": "https://api.lmuai.ai/v1/chat/completions",
    "gpt_model": "gpt-6.2-sol",
    # 视觉输入：deepseek = 带图片时自动调用 deepseek-flash 原生多模态；空/glm = 文本模型，不发送图片块
    "vision_provider": "deepseek",
    # GLM 侧的视觉模型（用户明确选择 GLM 视觉时可配置，如 glm-4.6v-flash）；空 = 不启用视觉
    "glm_vision_model": "",

    # 额外请求的 Premium 模型：上游 /v1/models 尚未返回/实测 model_not_found，暂显示「供应商未开通」。
    "extra_premium_enabled": False,

    "max_chars": 6000,          # 送给模型的正文上限，超长截断
}

# 简单的内存限流：同一用户 60 秒内最多 3 次（免费档）
# 月租用户不走这条（见 rate_limited），他们按 token 计量。
RATE_WINDOW = 60
RATE_MAX = 3
_rate = {}          # uid -> [timestamp, ...]




# 可选的高级赞助候选；需在 LMU 针对该模型实测开通后再启用。
# 默认显示待启用，不能按旧供应商的结论标成可用或伪装为其他模型。
RELAY_PENDING_MODELS = ("kimi-k3", "kimi-k2.5", "glm-5.3", "glm-4.7-flash",
                         "qwen3.8-max", "minimax-m3", "doubao-seed-2.1-pro")
LMU_BASE_URL = "https://api.lmuai.ai/v1/chat/completions"
LMU_API_ORIGIN = "https://api.lmuai.ai/v1"
LEGACY_RELAY_BASE_URL = "https://www.token8341.com/v1/chat/completions"
RELAY_ALLOWED_MODELS = ("claude-sonnet-5-6", "gpt-6.2-sol")
# 旧默认在本次 Key 的渠道中返回 model_not_found，迁移到已实际验证的别名。
# 仅迁移这两个旧默认；其它显式配置原样保留。
RELAY_MODEL_MIGRATIONS = {
    "claude_model": {"claude-opus-5-5": "claude-sonnet-5-6", "claude-opus-5-5-cc": "claude-sonnet-5-6"},
    "gpt_model": {"gpt-6.3-astra": "gpt-6.2-sol", "gpt-6-astra": "gpt-6.2-sol", "gpt-oss-120b": "gpt-6.2-sol"},
}


def relay_error_reason(exc):
    """仅用于管理员诊断，不回显 Key、请求体或任意上游文本。"""
    try:
        data = json.loads(exc.read(4096).decode("utf-8"))
    except Exception:
        data = {}
    code = data.get("code") if isinstance(data, dict) else ""
    code = code if isinstance(code, str) else ""
    if code == "INVALID_API_KEY" or exc.code in (401, 403):
        return "LMU 鉴权失败，请检查付费通道 API Key 和权限分组"
    if code == "model_not_found" or exc.code == 404:
        return "LMU 未提供所请求的模型，请核对模型名称"
    return "模型上游请求失败（HTTP %s%s）" % (
        exc.code, "：" + code[:64] if code else "")


def _migrate_relay_models(cfg):
    if cfg.get("models") in (["glm-4-flash", "glm-4.7-flash"], ["glm-4.5-flash"]):
        cfg["models"] = list(DEFAULT_CONFIG["models"])
    for k, aliases in RELAY_MODEL_MIGRATIONS.items():
        old = cfg.get(k)
        if isinstance(old, str) and old.strip().lower() in aliases:
            cfg[k] = aliases[old.strip().lower()]
    # 仅迁移旧渠道和裸接口；不返回或清理鉴权材料。
    hosts = (LEGACY_RELAY_BASE_URL, LEGACY_RELAY_BASE_URL.removesuffix("/chat/completions"),
             "https://api.lmuai.ai", "https://api.lmuai.ai/v1/responses",
             LMU_BASE_URL, LMU_API_ORIGIN, *sorted({DEFAULT_CONFIG[k] for k in ("claude_base_url", "gpt_base_url", "relay_base_url")}))
    for k in ("claude_base_url", "gpt_base_url"):
        url = str(cfg.get(k) or "").strip()
        old = url.rstrip("/") in hosts
        if k == "claude_base_url" and (not url or old):
            cfg[k] = DEFAULT_CONFIG[k]
        elif k == "gpt_base_url" and (not url or old):
            cfg[k] = DEFAULT_CONFIG[k]
    relay_url = str(cfg.get("relay_base_url") or "").strip()
    if relay_url.rstrip("/") in hosts:
        cfg["relay_base_url"] = DEFAULT_CONFIG["relay_base_url"]
    settings = dict(cfg)
    cfg.clear()
    cfg.update(settings)
    return cfg


def _is_lmu_protocol_url(url, provider):
    """许可生产 LMU 协议端点；不把 Key 发送到别的域名。"""
    try:
        parts = urllib.parse.urlsplit(url)
    except (TypeError, ValueError, AttributeError):
        return False
    path = "/v1/messages" if provider == "claude" else "/v1/chat/completions"
    return (parts.scheme == "https" and parts.hostname == "api.lmuai.ai"
            and parts.port is None and parts.username is None and parts.password is None
            and parts.path == path and not parts.query and not parts.fragment)


def load_config():
    """先加载默认配置再覆盖文件；旧默认别名迁移，自定义配置保留。"""
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(AI_CONFIG_FILE, "r", encoding="utf-8") as f:
            user = json.load(f)
        if isinstance(user, dict):
            cfg.update(user)
    except Exception:
        pass
    return _migrate_relay_models(cfg)


_file_defaults = load_config


def save_config(cfg):
    """只落盘配置里允许出现的键；旧渠道别名仅迁移旧默认。"""
    cfg = _migrate_relay_models(dict(cfg))
    keys = ("enabled", "default_provider", "base_url", "models", "api_key",
            "timeout", "ds_base_url", "ds_model", "ds_api_key", "ds_timeout",
            "max_chars", "vision_provider", "glm_vision_model",
            "ai_api_key", "ai_timeout", "claude_base_url", "claude_model",
            "gpt_base_url", "gpt_model", "extra_premium_enabled",
            "relay_api_key", "relay_base_url", "claude_api_key")
    out = {k: cfg[k] for k in keys if k in cfg}
    parent = os.path.dirname(AI_CONFIG_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = AI_CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    os.replace(tmp, AI_CONFIG_FILE)


def is_configured(provider=None):
    """
    当前能不能用 AI。

    GLM、直连 DeepSeek、LMU Claude 与 GPT 各查自己的配置；未开通候选始终禁用。
    """
    cfg = load_config()
    if not cfg.get("enabled"):
        return False
    provider = provider or cfg.get("default_provider") or "glm"
    if provider not in ("glm", "glm_vision", "deepseek", "claude", "gpt"):
        return False
    if provider == "deepseek":
        return bool((cfg.get("ds_api_key") or "").strip())
    if provider == "glm_vision":
        return bool((cfg.get("api_key") or "").strip()
                    and (cfg.get("glm_vision_model") or "").strip())
    if provider == "glm":
        return bool((cfg.get("api_key") or "").strip())
    if provider in ("claude", "gpt"):
        return _provider_ready(cfg, provider)
    return bool((cfg.get("api_key") or "").strip())


def list_providers():
    """
    返回可用后端清单，给前端渲染选择器用。
    每项带 available 标记，前端可以据此灰掉不可用的选项。

    reason 说明「为什么不可用」，前端据此给不同文案：
      ""        —— 可用
      "nokey"   —— 站长没填 key，谁都别想用
      "paid"    —— 要月租，这个用户没开通
      "quota"   —— 开通了，但本期额度用完了
    """
    cfg = load_config()
    glm_key = (cfg.get("api_key") or "").strip()
    ds_key = (cfg.get("ds_api_key") or "").strip()

    out = [
        {
            "id": "glm",
            "name": MODEL_DISPLAY["glm"],
            "desc": "智谱 GLM-4.7-Flash，免费，需要联网",
            "available": bool(glm_key),
            "reason": "" if glm_key else "nokey",
            "default": (cfg.get("default_provider") or "glm") == "glm",
            "model": (cfg.get("models") or ["glm-4.7-flash"])[0],
            "paid": False,
        },
        {
            "id": "deepseek",
            "name": MODEL_DISPLAY["deepseek"],
            "desc": "DeepSeek-V4.1-Flash，更强，需赞助",
            "available": bool(ds_key),
            "reason": "" if ds_key else "nokey",
            "default": (cfg.get("default_provider") or "glm") == "deepseek",
            "model": cfg.get("ds_model") or "deepseek-flash",
            "paid": True,
            "min_sponsor": 0,
        },
    ]
    # 灵眸分组模型可能不同：Claude/GPT 各查可用性，其他模型在实测开通前显式禁用。
    for pid, name in (("claude", "Claude Sonnet 5.6"), ("gpt", "GPT-6.2 Sol")):
        ready = _provider_ready(cfg, pid)
        out.append({
            "id": pid, "name": MODEL_DISPLAY[pid],
            "desc": "LMU AI · %s · 累计赞助超过 ¥50 解锁（站长/管理员例外）" % MODEL_DISPLAY[pid],
            "available": ready,
            "reason": "" if ready else "nokey",
            "default": (cfg.get("default_provider") or "glm") == pid,
            "model": cfg.get(pid + "_model") or pid, "paid": True,
            "min_sponsor": 50, "strict_min": True,
        })
    return out


PAID_PROVIDERS = ("deepseek", "claude", "gpt")
MODEL_DISPLAY = {"glm":"GLM-4.7-Flash","deepseek":"DeepSeek V4.1-Flash","claude":"Claude Sonnet 5.6","gpt":"GPT-6.2 Sol"}

def _provider_ready(cfg, pid):
    if pid in ("claude", "gpt"):
        return bool(_is_lmu_protocol_url(str(cfg.get(pid+"_base_url") or "").strip(),pid) and str(cfg.get("claude_api_key" if pid=="claude" else "relay_api_key") or "").strip())
    if pid in PAID_PROVIDERS:
        return bool(str(cfg.get("ds_api_key" if pid=="deepseek" else "relay_api_key") or "").strip())
    return bool(str(cfg.get("api_key") or "").strip())


def paid_provider_config(cfg, provider):
    pid = (provider or "").strip().lower()
    if pid not in PAID_PROVIDERS:
        return None
    return {
        "url": (cfg.get("ds_base_url") or DEFAULT_CONFIG["ds_base_url"]) if pid == "deepseek" else
               (cfg.get(pid + "_base_url") or DEFAULT_CONFIG[pid + "_base_url"]),
        "model": (cfg.get("ds_model") or DEFAULT_CONFIG["ds_model"]) if pid == "deepseek" else
                 (cfg.get(pid + "_model") or DEFAULT_CONFIG[pid + "_model"]),
        "key": (cfg.get("ds_api_key") if pid == "deepseek" else
                 (cfg.get("relay_api_key") or "") if pid == "gpt" else
                 (cfg.get("claude_api_key") or "")),
        "timeout": int(cfg.get(pid + "_timeout" if pid == "deepseek"
                               else "ai_timeout") or 60),
        "label": "DeepSeek" if pid == "deepseek"
                 else ("Claude" if pid == "claude" else ("GPT" if pid == "gpt" else pid)),
    }


def _post_anthropic(url, payload, key, timeout, event_handler=None):
    """LMU 原生 Messages：同一把通道 Key，不把 Claude 当 OpenAI Chat 中转。"""
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST")
    for name, value in (("Content-Type", "application/json"), ("x-api-key", key), ("Authorization", "Bearer " + key),
                        ("anthropic-version", "2023-06-01"),
                        ("Accept", "text/event-stream" if payload.get("stream") else "application/json")):
        req.add_header(name, value)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if payload.get("stream"):
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data:"):
                    line = line[5:].strip()
                if line == "[DONE]":
                    break
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if event_handler:
                    event_handler(data)
        else:
            data = json.loads(resp.read().decode("utf-8"))
    return data


def _anthropic_result(data):
    if not isinstance(data, dict) or data.get("type") != "message":
        raise ValueError("未返回 Messages 响应")
    return _anthropic_text(data)


def _anthropic_payload(pc, messages, max_tokens, temperature, stream=False):
    system = [m["content"] for m in messages if m.get("role") == "system"]
    turns = []
    for m in messages:
        if m.get("role") == "system":
            continue
        text = m.get("content") or ""
        if not isinstance(text, str):
            continue  # 未声明视觉时不能把 OpenAI image_url 直接发给 Anthropic。
        role = "assistant" if m.get("role") == "assistant" else "user"
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"] += "\n" + text
        else:
            turns.append({"role": role, "content": text})
    if not turns:
        turns = [{"role": "user", "content": "请回复 OK"}]
    payload = {"model": pc["model"], "max_tokens": max(256, int(max_tokens)),
               "messages": turns, "stream": bool(stream)}
    if system:
        payload["system"] = "\n\n".join(system)
    elif temperature and not str(pc.get("model") or "").lower().startswith("claude-sonnet-5-6"):
        payload["temperature"] = temperature
    return payload


def _anthropic_text(data):
    if data.get("stop_reason") == "refusal":
        raise ValueError("模型拒绝该请求")
    return "".join(b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text")


def _anthropic_usage(data):
    usage = data.get("usage") or {}
    # Anthropic 的缓存 input token 不在 input_tokens 中，不能因此少记额度。
    cached = sum(usage.get(k, 0) or 0 for k in
                 ("cache_read_input_tokens", "cache_creation_input_tokens"))
    return {"prompt_tokens": (usage.get("input_tokens", 0) or 0) + cached,
            "completion_tokens": usage.get("output_tokens", 0) or 0}


def _stream_anthropic(pc, messages, max_tokens, temperature, usage_out=None):
    if usage_out is None:
        usage_out = {}
    def on_event(obj):
        kind = obj.get("type")
        if kind == "content_block_delta":
            piece = (obj.get("delta") or {}).get("text")
            return [("text", piece)] if piece else []
        elif kind == "message_start":
            u = _anthropic_usage((obj.get("message") or {}))
            usage_out.update(u)
        elif kind == "message_delta":
            u = obj.get("usage") or {}
            if "output_tokens" in u:
                usage_out["completion_tokens"] = u["output_tokens"] or 0
        elif kind == "error":
            raise ValueError("Claude SSE 返回错误")
        return []
    # 边读边交给调用方，不能等整个响应返回才输出。
    req = urllib.request.Request(pc["url"], data=json.dumps(_anthropic_payload(
        pc, messages, max_tokens, temperature, True), ensure_ascii=False).encode("utf-8"), method="POST")
    for name, value in (("Content-Type", "application/json"), ("x-api-key", pc["key"]), ("Authorization", "Bearer " + pc["key"]),
                        ("anthropic-version", "2023-06-01"), ("Accept", "text/event-stream")):
        req.add_header(name, value)
    try:
        with urllib.request.urlopen(req, timeout=pc["timeout"]) as resp:
            for raw in resp:
                if not isinstance(raw, (bytes, bytearray)):
                    continue  # SSE 只读字节；忽略非规范事件行，避免误判成计费成功。
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("data:"):
                    line = line[5:].strip()
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                for event in on_event(obj):
                    yield event
    except urllib.error.HTTPError as exc:
        yield ("error", relay_error_reason(exc))
    except Exception as exc:
        yield ("error", "读取流失败：" + (str(exc)[:80] if isinstance(exc, ValueError) else type(exc).__name__))


def mask_key(key):
    """给前端看的脱敏形态：a1b2****{结尾4位}"""
    key = (key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return key[:4] + "****" + key[-4:]


def _is_paid(uid):
    """月租是否有效。延迟 import 避免 ai_summary <-> billing 循环引用。"""
    try:
        import billing
        return billing.is_active(uid)
    except Exception:
        return False


def rate_limited(uid):
    # 月租用户不限频率（他们按 token 计量，另有每日上限兜着）
    if _is_paid(uid):
        return False, 0
    now = time.time()
    arr = [t for t in _rate.get(uid, []) if now - t < RATE_WINDOW]
    if len(arr) >= RATE_MAX:
        _rate[uid] = arr
        return True, RATE_WINDOW - int(now - arr[0])
    arr.append(now)
    _rate[uid] = arr
    return False, 0


# ---------------------------------------------------------------- 分功能限流
# 摘要、出题、卡片、翻译……各算各的额度。
# 否则用户点一篇帖子的「出题+卡片+关键词」三次就把整分钟的额度耗光了。
_rate_by_tool = {}      # (uid, tool) -> [timestamps]

TOOL_RATE_MAX = {
    "summarize": 8,
    "quiz": 6,
    "cards": 6,
    "keywords": 8,
    "related": 10,
    "translate": 8,
    "dict": 10,
    "refine": 6,
    "tutor": 8,
    # AI Pro+ 新增
    # 计划是分批生成的，100 天要 15 批，额度必须够
    "plan": 20,
    "diagnose": 6,
    "compare": 8,
    "polish": 8,
    "ask": 8,
    # 新功能
    "profile": 6,
    "profile_review": 6,
    "paper": 6,
    "paper_questions": 6,
    "code_error": 10,
    "tags": 10,
    "post_tags": 10,
    "feedback": 8,
    "essay_feedback": 8,
    "roadmap": 6,
    "study_roadmap": 6,
}
TOOL_RATE_DEFAULT = 6


def rate_limited_tool(uid, tool):
    """
    按功能分桶的限流。返回 (是否超限, 等待秒数)。
    每个功能独立计数，互不影响。月租用户不限频率。
    """
    if _is_paid(uid):
        return False, 0
    key = (uid, tool)
    limit = TOOL_RATE_MAX.get(tool, TOOL_RATE_DEFAULT)
    now = time.time()
    arr = [t for t in _rate_by_tool.get(key, []) if now - t < RATE_WINDOW]
    if len(arr) >= limit:
        _rate_by_tool[key] = arr
        return True, RATE_WINDOW - int(now - arr[0])
    arr.append(now)
    _rate_by_tool[key] = arr
    return False, 0


def check_tool_limit(uid, tool):
    """检查但不占额度；用于会按日期再计数的入口。"""
    if _is_paid(uid):
        return False, 0
    now = time.time()
    arr = [t for t in _rate_by_tool.get((uid, tool), []) if now - t < RATE_WINDOW]
    limit = TOOL_RATE_MAX.get(tool, TOOL_RATE_DEFAULT)
    if len(arr) >= limit:
        return True, RATE_WINDOW - int(now - arr[0])
    return False, 0


SUMMARY_PROMPT = (
    "你是一个学习论坛的总结助手。下面是一篇论坛帖子，请用简体中文总结。\n"
    "要求：\n"
    "1. 先用一句话概括核心观点（不超过 40 字）\n"
    "2. 再分 2-4 条列出关键要点，每条一行，以「- 」开头\n"
    "3. 最后如果帖子里有明确的问题或求助，用一行「待解决：…」指出\n"
    "4. 只输出总结本身，不要开场白、不要复述原文、不要加标题\n"
    "5. 总字数控制在 200 字以内\n"
)


def _post_json(url, payload, api_key, timeout):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + api_key)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _clean_reply(text):
    text = (text or "").strip()
    # 去掉模型偶尔自带的 markdown 标题符号
    lines = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        ln = ln.lstrip("#").strip()
        lines.append(ln)
    return "\n".join(lines).strip()


def ask(system_prompt, user_content, api_key=None, retries=1,
        max_tokens=700, temperature=0.3, provider=None):
    """单轮：system + user 两条消息，返回 (ok, text_or_error, meta)"""
    return ask_msgs(
        [{"role": "system", "content": system_prompt},
         {"role": "user", "content": user_content}],
        api_key=api_key, retries=retries,
        max_tokens=max_tokens, temperature=temperature,
        provider=provider)


def _ask_glm(cfg, messages, key, retries, max_tokens, temperature, models_override=None):
    """云端智谱 GLM。原逻辑保持不变。"""
    models = models_override or cfg.get("models") or ["glm-4.7-flash"]
    if isinstance(models, str):
        models = [models]
    timeout = int(cfg.get("timeout") or 45)
    url = cfg.get("base_url") or DEFAULT_CONFIG["base_url"]

    last_err = None
    for model in models:
        for attempt in range(retries + 1):
            payload = {
                "model": model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": False,
            }
            try:
                data = _post_json(url, payload, key, timeout)
                choices = data.get("choices") or []
                if not choices:
                    last_err = "模型没有返回内容"
                    break
                msg = choices[0].get("message") or {}
                text = _clean_reply(msg.get("content"))
                if (not text and model == "glm-4.7-flash" and msg.get("reasoning_content")
                        and choices[0].get("finish_reason") in ("stop", "length")):
                    # Free reasoning models can exhaust the allowance before any final text.
                    text = _clean_reply(msg["reasoning_content"])
                if not text:
                    last_err = "模型返回了空内容"
                    break
                return True, text, {
                    "model": data.get("model") or model,
                    "provider": "glm",
                    "usage": data.get("usage") or {},
                }
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode("utf-8", "replace")[:300]
                except Exception:
                    pass
                # 401/403 是 key 问题，换模型没用
                if e.code in (401, 403):
                    return False, "API Key 无效或没有权限（HTTP %d）" % e.code, None
                if e.code == 429:
                    # 智谱的限流是「每秒/每分钟」的，立刻重试必然再撞。
                    # 之前这里直接 continue，2 个模型 × 2 次重试全打在同一瞬间，
                    # 结果每次都要等满 40 多秒才失败，用户只看到一直转圈。
                    # 现在：绝不立刻重试，直接返回，让前端提示用户稍后再来。
                    last_err = "AI 服务繁忙，请稍等十几秒再试"
                    return False, last_err, None
                # 4xx 其他情况（如模型不存在）换下一个模型
                if 400 <= e.code < 500:
                    last_err = "模型 %s 不可用（HTTP %d）%s" % (
                        model, e.code, detail and "：" + detail)
                    break
                last_err = "服务端错误（HTTP %d）" % e.code
                time.sleep(1.0)
            except Exception as e:
                last_err = "网络请求失败：%s" % e
                time.sleep(1.0)
    return False, last_err or "调用失败", None


def _ask_paid(cfg, provider, messages, key, retries, max_tokens, temperature,
              web_search=False):
    """OpenAI 兼容的赞助档；仅 DeepSeek 附带其原生 web_search 工具。"""
    pc = paid_provider_config(cfg, provider)
    if not pc:
        return False, "未知的 AI 后端", None
    if provider != "deepseek":
        key = pc["key"]
    if provider in ("claude", "gpt") and not _is_lmu_protocol_url(pc["url"], provider):
        return False, "仅支持 LMU 的对应协议地址", None
    if not pc["url"] or not key:
        return False, "LMU 渠道未开通该模型，或缺少受支持接口/独立 Key", None
    if messages_have_image(messages) and provider not in ("deepseek", "glm"):
        return False, "%s 暂未配置视觉输入，请文字描述图片或切换带视觉的引擎" % pc["label"], None
    if provider == "claude":
        for attempt in range(max(0, int(retries)) + 1):
            try:
                started = time.time()
                data = _post_anthropic(pc["url"], _anthropic_payload(pc, messages, max_tokens, temperature), key, pc["timeout"])
                text = _clean_reply(_anthropic_result(data))
                if not text:
                    return False, "模型返回了空内容", None
                return True, text, {"model": data.get("model") or pc["model"], "provider": provider,
                                    "usage": _anthropic_usage(data), "ms": int((time.time() - started) * 1000)}
            except urllib.error.HTTPError as exc:
                if exc.code == 402:
                    return False, "AI 服务额度不足，请联系站长", None
                if exc.code == 429:
                    return False, "AI 服务繁忙，请稍等十几秒再试", None
                if exc.code in (401, 403, 404) or 400 <= exc.code < 500:
                    return False, relay_error_reason(exc), None
                last_err = "服务端错误（HTTP %d）" % exc.code
            except Exception as exc:
                last_err = "Claude 响应失败：" + (str(exc)[:100] if isinstance(exc, ValueError) else type(exc).__name__)
            if attempt < retries:
                time.sleep(1.0)
        return False, last_err or "调用失败", None
    last_err = None
    for attempt in range(max(0, int(retries)) + 1):
        payload = {"model": pc["model"], "messages": messages,
                   "temperature": temperature, "max_tokens": max_tokens,
                   "stream": False}
        # 只对 DeepSeek 发送 reasoning_effort=none；其他兼容端点可能拒绝该字段。
        if provider == "deepseek":
            payload["reasoning_effort"] = "none"
        if web_search and provider == "deepseek":
            payload["tools"] = [{"type": "deepseek_web_search"}]
        try:
            started = time.time()
            data = _post_json(pc["url"], payload, key, pc["timeout"])
            choices = data.get("choices") or []
            if not choices:
                last_err = "模型没有返回内容"
                break
            msg = choices[0].get("message") or {}
            text = _clean_reply(msg.get("content"))
            if not text:
                last_err = "模型返回了空内容"
                break
            return True, text, {"model": data.get("model") or pc["model"],
                                "provider": provider,
                                "usage": data.get("usage") or {},
                                "ms": int((time.time() - started) * 1000)}
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return False, "%s API Key 无效或没有权限（HTTP %d）" % (pc["label"], e.code), None
            if e.code == 402:
                return False, "AI 服务额度不足，请联系站长", None
            if e.code == 429:
                return False, "AI 服务繁忙，请稍等十几秒再试", None
            if 400 <= e.code < 500:
                return False, (relay_error_reason(e) if provider == "gpt" else
                               "DeepSeek 模型 %s 不可用（HTTP %d）" % (pc["model"], e.code)), None
            last_err = "服务端错误（HTTP %d）" % e.code
            if attempt < retries:
                time.sleep(1.0)
        except Exception as e:
            last_err = "网络请求失败：" + (type(e).__name__ if provider == "gpt" else str(e)[:100])
            if attempt < retries:
                time.sleep(1.0)
    return False, last_err or "调用失败", None


def _ask_deepseek(cfg, messages, key, retries, max_tokens, temperature,
                  web_search=False):
    """云端 DeepSeek（V4.1-Flash，模型名 deepseek-flash）。

    接口和智谱一样是 OpenAI ChatCompletions 格式，差别只在地址、模型名和
    错误文案。赞助用户才走这条路，所以用完要把 usage 记到账上。

    思考模式要关掉（reasoning_effort=none）：
      V4.1 默认先「想」一段再答，那些推理 token 也计入 max_tokens 和账单。
      实测「1+1等于几」开思考要 50 tokens、0.5 秒；关掉只要 6 tokens、0.3 秒，
      答案质量看不出差别。学习问答不值得为思考付钱。

    web_search=True 时带上 deepseek_web_search 服务端工具：模型会自己判断
    要不要搜，搜完带来源引用。一次搜索会让 prompt 涨到几千 tokens，所以
    只在用户明确勾选了「联网搜索」时才开。
    """
    model = cfg.get("ds_model") or "deepseek-flash"
    timeout = int(cfg.get("ds_timeout") or 60)
    url = cfg.get("ds_base_url") or DEFAULT_CONFIG["ds_base_url"]

    last_err = None
    for attempt in range(retries + 1):
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
            "reasoning_effort": "none",
        }
        if web_search:
            payload["tools"] = [{"type": "deepseek_web_search"}]
        try:
            data = _post_json(url, payload, key, timeout)
            choices = data.get("choices") or []
            if not choices:
                last_err = "模型没有返回内容"
                break
            msg = choices[0].get("message") or {}
            text = _clean_reply(msg.get("content"))
            if not text:
                last_err = "模型返回了空内容"
                break
            return True, text, {
                "model": data.get("model") or model,
                "provider": "deepseek",
                "usage": data.get("usage") or {},
            }
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            if e.code in (401, 403):
                return False, "DeepSeek API Key 无效或没有权限（HTTP %d）" % e.code, None
            if e.code == 402:
                # 余额不足是站长侧的问题，用户不该看到裸错误码
                return False, "AI 服务额度不足，请联系站长", None
            if e.code == 429:
                return False, "AI 服务繁忙，请稍等十几秒再试", None
            if 400 <= e.code < 500:
                last_err = "模型 %s 不可用（HTTP %d）%s" % (
                    model, e.code, detail and "：" + detail)
                break
            last_err = "服务端错误（HTTP %d）" % e.code
            time.sleep(1.0)
        except Exception as e:
            last_err = "网络请求失败：%s" % e
            time.sleep(1.0)

    return False, last_err or "调用失败", None


def messages_have_image(messages):
    for m in (messages or []):
        c = m.get("content")
        if isinstance(c, list):
            for b in c:
                if isinstance(b, dict) and b.get("type") in ("image_url", "image", "input_image"):
                    return True
    return False


def ask_msgs(messages, api_key=None, retries=1, max_tokens=700, temperature=0.3,
             provider=None, web_search=False):
    """
    多轮：直接给完整 messages 列表，返回 (ok, text_or_error, meta)

    summarize() / ai_guard / ai_tutor / AI Pro+ 全都走这里，
    所以**后端分发也放在这里** —— 改这一处，所有功能都跟着变。

    provider 参数：
      None        → 用配置里的 default_provider
      "glm"       → 强制用云端智谱（免费档，所有登录用户可用）
      "deepseek"  → 强制用云端 DeepSeek（月租档，deepseek-flash）

    web_search=True 时给 DeepSeek 带上 deepseek_web_search 工具（模型自判要不要搜）。
    智谱没有这个能力，传了会被忽略。

    返回的 meta 里带 provider 字段，调用方可以知道实际用了哪个后端。
    """
    cfg = load_config()
    if not cfg.get("enabled"):
        return False, "AI 功能未启用", None

    want = (provider or cfg.get("default_provider") or "glm").strip().lower()
    if want in PAID_PROVIDERS and want != "deepseek":
        pc = paid_provider_config(cfg, want)
        if not pc["key"] or not pc["url"]:
            return False, "LMU 渠道未配置 %s 的 Key 或受支持接口" % pc["label"], None
        ok, text, meta = _ask_paid(cfg, want, messages, pc["key"], retries,
                                   max_tokens, temperature)
        if ok:
            return True, text, meta
        glm_key = (api_key or cfg.get("api_key") or "").strip()
        if not glm_key:
            return False, text, meta
        if messages_have_image(messages):
            gm = (cfg.get("glm_vision_model") or "").strip()
            if gm:
                ok2, text2, meta2 = _ask_glm(cfg, messages, glm_key, retries,
                                             max_tokens, temperature, models_override=[gm])
            else:
                return False, text, meta
        else:
            ok2, text2, meta2 = _ask_glm(cfg, messages, glm_key, retries,
                                         max_tokens, temperature)
        if ok2 and meta2:
            meta2 = dict(meta2)
            meta2["fallback_from"] = want
            meta2["fallback_reason"] = str(text)[:100]
        return ok2, text2, meta2
    if want not in ("glm", "deepseek", "glm_vision"):
        return False, "未知的 AI 后端", None

    # ---- 智谱视觉模型（图片输入）：固定使用 glm_vision_model，不回退文本模型
    if want == "glm_vision":
        gm = (cfg.get("glm_vision_model") or "").strip()
        key = (api_key or cfg.get("api_key") or "").strip()
        if not gm or not key:
            return False, "未配置 GLM 视觉模型", None
        return _ask_glm(cfg, messages, key, retries, max_tokens, temperature, models_override=[gm])

    # ---- DeepSeek 云端（月租档）
    if want == "deepseek":
        ds_key = (cfg.get("ds_api_key") or "").strip()
        glm_key = (api_key or cfg.get("api_key") or "").strip()
        if not ds_key:
            # 站长还没填 DeepSeek key：有免费的就先用免费的，别让用户直接失败
            if glm_key:
                ok0, text0, meta0 = _ask_glm(cfg, messages, glm_key, retries,
                                             max_tokens, temperature)
                if ok0 and meta0:
                    meta0 = dict(meta0)
                    meta0["fallback_from"] = "deepseek"
                    meta0["fallback_reason"] = "站长还没有配置 DeepSeek 的 Key"
                return ok0, text0, meta0
            return False, "站长还没有配置 DeepSeek 的 Key", None
        ok, text, meta = _ask_deepseek(cfg, messages, ds_key, retries,
                                       max_tokens, temperature,
                                       web_search=web_search)
        if ok:
            return True, text, meta
        # DeepSeek 挂了就降级到免费的智谱，别让月租用户白白失败。
        # 但视觉请求不能退回纯文本 GLM（会把 image_url 块当非法参数 1210）；只有配置了 GLM 视觉模型才降级。
        if messages_have_image(messages):
            gm = (cfg.get("glm_vision_model") or "").strip()
            if not glm_key or not gm:
                return False, text, meta
            ok2, text2, meta2 = _ask_glm(cfg, messages, glm_key, retries,
                                         max_tokens, temperature, models_override=[gm])
        else:
            if not glm_key:
                return False, text, meta
            ok2, text2, meta2 = _ask_glm(cfg, messages, glm_key, retries,
                                         max_tokens, temperature)
        if ok2 and meta2:
            meta2 = dict(meta2)
            meta2["fallback_from"] = "deepseek"
            meta2["fallback_reason"] = str(text)[:100]
        return ok2, text2, meta2

    # ---- 智谱云端（免费档）
    key = (api_key or cfg.get("api_key") or "").strip()
    if not key:
        return False, "站长还没有配置智谱 API Key", None

    return _ask_glm(cfg, messages, key, retries, max_tokens, temperature)


# ---------------------------------------------------------------- 流式输出
#
# 智谱和 DeepSeek 都是 OpenAI 兼容的 SSE 格式，所以共用一套解析，
# 只有地址 / 模型名 / 超时不同，由调用方传进来。
# 为什么不用 requests：项目只依赖标准库，urllib 也能做流式读取。

def _stream_openai(url, model, key, messages, max_tokens, temperature, timeout,
                   reasoning_effort=None, web_search=False, usage_out=None):
    """
    流式调一个 OpenAI 兼容接口（智谱 / DeepSeek）。
    yield (kind, payload)，kind 是 "text" 或 "error"。

    reasoning_effort: 传 "none" 关掉思考模式（DeepSeek V4.1 支持）。
      智谱不认这个字段，所以默认 None 就不带，避免被当成非法参数。
    web_search: DeepSeek 的 deepseek_web_search 服务端工具，智谱不用。
    """
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    if web_search:
        payload["tools"] = [{"type": "deepseek_web_search"}]
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + key)
    req.add_header("Accept", "text/event-stream")

    try:
        r = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        if e.code in (401, 403):
            yield ("error", "API Key 无效或没有权限（HTTP %d）" % e.code)
        elif e.code == 402:
            yield ("error", "AI 服务额度不足，请联系站长")
        elif e.code == 429:
            yield ("error", "AI 服务繁忙，请稍等十几秒再试")
        else:
            yield ("error", "服务端错误（HTTP %d）%s" % (e.code, detail))
        return
    except Exception as e:
        yield ("error", "网络请求失败：%s" % str(e)[:100])
        return

    try:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if line.startswith("data:"):
                line = line[5:].strip()
            if line == "[DONE]":
                break
            try:
                obj = json.loads(line)
            except Exception:
                continue
            usage = obj.get("usage")
            if isinstance(usage, dict) and usage and usage_out is not None:
                usage_out.clear()
                usage_out.update({"prompt_tokens": usage.get("prompt_tokens") or usage.get("input_tokens") or 0,
                                  "completion_tokens": usage.get("completion_tokens") or usage.get("output_tokens") or 0,
                                  "has_text": bool(usage_out.get("has_text"))})
            choices = obj.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            piece = delta.get("content")
            if piece:
                yield ("text", piece)
                if usage_out is not None:
                    usage_out["has_text"] = True
            if choices[0].get("finish_reason") and usage_out is not None:
                usage_out["finish_reason"] = choices[0]["finish_reason"]
            if (not piece and model == "glm-4.7-flash" and delta.get("reasoning_content")
                    and choices[0].get("finish_reason") in ("stop", "length")
                    and usage_out is not None and not usage_out.get("has_text")):
                # Reasoning backends can finish with no visible answer when allowance is spent.
                # Only report completed thinking, not a live "thinking…" turn.
                yield ("text", _clean_reply(delta["reasoning_content"]))
    except Exception as e:
        yield ("error", "读取流失败：%s" % str(e)[:80])
    finally:
        try:
            r.close()
        except Exception:
            pass


def _stream_glm(cfg, messages, key, max_tokens, temperature):
    """流式调智谱 GLM（免费档）。"""
    models = cfg.get("models") or ["glm-4.7-flash"]
    if isinstance(models, str):
        models = [models]
    gl_usage = {}
    for piece in _stream_openai(
            cfg.get("base_url") or DEFAULT_CONFIG["base_url"],
            models[0], key, messages, max_tokens, temperature,
            int(cfg.get("timeout") or 45), usage_out=gl_usage):
        if piece[0] == "text":
            yield piece
        elif gl_usage.get("finish_reason") == "length" and not gl_usage.get("has_text"):
            yield ("error", "免费模型把输出额度用于思考，未能生成完整回答；请重试或切换引擎")
        else:
            yield piece


def _stream_deepseek(cfg, messages, key, max_tokens, temperature,
                     web_search=False):
    """流式调 DeepSeek（赞助档）。思考模式关掉，理由见 _ask_deepseek。"""
    for piece in _stream_openai(
            cfg.get("ds_base_url") or DEFAULT_CONFIG["ds_base_url"],
            cfg.get("ds_model") or "deepseek-flash",
            key, messages, max_tokens, temperature,
            int(cfg.get("ds_timeout") or 60),
            reasoning_effort="none", web_search=web_search):
        yield piece


def ask_msgs_stream(messages, max_tokens=700, temperature=0.3, provider=None,
                    web_search=False):
    """
    流式版本：yield (kind, payload)，kind 是 "text" / "error" / "done"。

    用法：
        for kind, piece in ask_msgs_stream(msgs):
            if kind == "text": 收集 piece
            elif kind == "error": 处理错误

    降级逻辑和 ask_msgs 一致：DeepSeek 挂了就退回免费的智谱继续流。
    """
    cfg = load_config()
    if not cfg.get("enabled"):
        yield ("error", "AI 功能未启用")
        return

    want = (provider or cfg.get("default_provider") or "glm").strip().lower()
    if want in PAID_PROVIDERS and want != "deepseek":
        pc = paid_provider_config(cfg, want)
        glm_key = (cfg.get("api_key") or "").strip()
        if not pc["key"] or not pc["url"]:
            yield ("error", "LMU 渠道未配置 %s 的 Key 或受支持接口" % pc["label"])
            return
        if messages_have_image(messages):
            yield ("error", "%s 暂未配置视觉输入，请文字描述图片或切换带视觉的引擎" % pc["label"])
            return
        got_text = False
        usage = {}
        err = ""
        pieces = (_stream_anthropic(pc, messages, max_tokens, temperature, usage_out=usage)
                  if want == "claude" else _stream_openai(pc["url"], pc["model"], pc["key"],
                messages, max_tokens, temperature, pc["timeout"],
                reasoning_effort="none" if want == "deepseek" else None, usage_out=usage))
        for kind, piece in pieces:
            if kind == "text":
                got_text = True
                yield (kind, piece)
            elif kind == "error":
                err = piece
                yield (kind, piece)
        if got_text and not err and bool(usage.get("completion_tokens", 0)):
            yield ("done", {"provider": want, "fallback": False, "usage": usage, "model": pc["model"]})
            return
        if got_text and not err:
            err = "未收到模型用量信息，无法确认计费"
        # 新档失败不自动跨到另一个付费厂商；仅在明确开启 GLM 后回退免费档。
        glm_key = (cfg.get("api_key") or "").strip()
        if not glm_key:
            yield ("error", "%s 不可用，免费后备模型未配置" % pc["label"])
            return
        yield ("notice", "%s 不可用，已切到免费模型" % pc["label"])
        for kind, piece in _stream_glm(cfg, messages, glm_key, max_tokens, temperature):
            yield (kind, piece)
        yield ("done", {"provider": "glm", "fallback": True, "fallback_reason": err,
                        "usage": usage})
        return
    if want not in ("glm", "deepseek", "glm_vision"):
        yield ("error", "未知的 AI 后端")
        return

    if want == "glm_vision":
        gm = (cfg.get("glm_vision_model") or "").strip()
        key = (cfg.get("api_key") or "").strip()
        if not gm or not key:
            yield ("error", "未配置 GLM 视觉模型"); return
        for kind, piece in _stream_openai(cfg.get("base_url") or DEFAULT_CONFIG["base_url"], gm, key,
                                          messages, max_tokens, temperature, int(cfg.get("timeout") or 45)):
            yield (kind, piece)
        yield ("done", {"provider": "glm_vision", "fallback": False}); return

    if want == "deepseek":
        ds_key = (cfg.get("ds_api_key") or "").strip()
        if not ds_key:
            yield ("error", "站长还没有配置 DeepSeek 的 Key")
            return
        got_text = False
        err = ""
        for kind, piece in _stream_deepseek(cfg, messages, ds_key,
                                            max_tokens, temperature,
                                            web_search=web_search):
            if kind == "text":
                got_text = True
                yield ("text", piece)
            elif kind == "error":
                err = piece
        if got_text:
            yield ("done", {"provider": "deepseek", "fallback": False})
            return
        # DeepSeek 失败：退回免费的智谱，别让月租用户白白失败。
        # 视觉请求不能降级到纯文本 GLM；只有配置了 glm_vision_model 才用视觉 GLM 降级。
        glm_key = (cfg.get("api_key") or "").strip()
        has_img = messages_have_image(messages)
        gm = (cfg.get("glm_vision_model") or "").strip()
        if has_img and (not glm_key or not gm):
            yield ("error", err or "DeepSeek 视觉服务不可用")
            return
        if not glm_key:
            yield ("error", err or "DeepSeek 不可用")
            return
        if has_img:
            yield ("notice", "DeepSeek 视觉不可用，已切到 GLM 视觉模型")
            for kind, piece in _stream_openai(cfg.get("base_url") or DEFAULT_CONFIG["base_url"], gm, glm_key,
                                              messages, max_tokens, temperature, int(cfg.get("timeout") or 45)):
                yield (kind, piece)
            yield ("done", {"provider": "glm_vision", "fallback": True, "fallback_reason": err})
            return
        yield ("notice", "DeepSeek 不可用，已切到免费模型")
        for kind, piece in _stream_glm(cfg, messages, glm_key,
                                       max_tokens, temperature):
            yield (kind, piece)
        yield ("done", {"provider": "glm", "fallback": True,
                        "fallback_reason": err})
        return

    # 智谱（免费档）
    key = (cfg.get("api_key") or "").strip()
    if not key:
        yield ("error", "站长还没有配置智谱 API Key")
        return

    for kind, piece in _stream_glm(cfg, messages, key, max_tokens, temperature):
        yield (kind, piece)
    yield ("done", {"provider": "glm", "fallback": False})


def summarize(title, body, api_key=None, retries=1, provider=None):
    """给帖子生成摘要，返回 (ok, text_or_error, meta)"""
    cfg = load_config()
    if not cfg.get("enabled"):
        return False, "AI 总结未启用", None
    # 两个后端各查各的 key。只要有一个能用就放行——选 deepseek 而没配它
    # 的时候，ask_msgs 会自动降级到免费的 GLM，不该在这里提前拦死。
    want = (provider or cfg.get("default_provider") or "glm").lower()
    if not is_configured("glm") and not any(is_configured(p) for p in PAID_PROVIDERS):
        return False, "站长还没有配置任何 AI Key", None

    title = (title or "").strip()
    body = (body or "").strip()
    limit = int(cfg.get("max_chars") or 6000)
    if len(body) > limit:
        body = body[:limit] + "\n……（正文过长，已截断）"
    if not title and not body:
        return False, "帖子是空的", None

    user = "标题：" + title + "\n\n正文：\n" + body
    return ask(SUMMARY_PROMPT, user, api_key=api_key, retries=retries,
               max_tokens=700, temperature=0.3, provider=provider)


if __name__ == "__main__":
    import sys
    cfg = load_config()
    print("配置文件:", AI_CONFIG_FILE)
    print("已存在:", os.path.isfile(AI_CONFIG_FILE))
    print("启用:", cfg.get("enabled"))
    print("API Key:", mask_key(cfg.get("api_key")) or "(未填)")
    print("模型:", cfg.get("models"))
    if "--test" in sys.argv:
        ok, text, meta = summarize("向量点积的几何意义",
                                   "把 b 拆成沿 a 方向和垂直方向两部分，"
                                   "点积量的就是沿 a 那一部分乘 |a|。")
        print("\n测试结果:", "成功" if ok else "失败")
        print(text)
        if meta:
            print("模型:", meta.get("model"), "用量:", meta.get("usage"))
