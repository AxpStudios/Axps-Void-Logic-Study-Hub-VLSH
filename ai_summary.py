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
    # 仅两个云端引擎：智谱 GLM-4.7-Flash（免费）与 DeepSeek V4.1-Flash（赞助）。
    "default_provider": "glm",

    # ---- 智谱云端（免费档）
    "base_url": "https://open.bigmodel.cn/api/paas/v4/chat/completions",
    "models": ["glm-4.7-flash"],
    "api_key": "",
    "timeout": 45,

    # ---- DeepSeek 云端（赞助档）
    # V4.1-Flash 的模型名就是 deepseek-flash（deepseek-v4-flash 是兼容别名）
    "ds_base_url": "https://api.deepseek.com/chat/completions",
    "ds_model": "deepseek-flash",
    "ds_api_key": "",
    "ds_timeout": 60,

    "max_chars": 6000,          # 送给模型的正文上限，超长截断
}

# 简单的内存限流：同一用户 60 秒内最多 3 次（免费档）
# 月租用户不走这条（见 rate_limited），他们按 token 计量。
RATE_WINDOW = 60
RATE_MAX = 3
_rate = {}          # uid -> [timestamp, ...]




def _migrate_config(cfg):
    if cfg.get("models") in (["glm-4-flash", "glm-4.7-flash"], ["glm-4.5-flash"]):
        cfg["models"] = list(DEFAULT_CONFIG["models"])
    cfg["models"] = list(DEFAULT_CONFIG["models"])
    if cfg.get("default_provider") not in MODEL_DISPLAY:
        cfg["default_provider"] = "glm"
    cfg["ds_model"] = DEFAULT_CONFIG["ds_model"]
    cfg["ds_base_url"] = DEFAULT_CONFIG["ds_base_url"]
    settings = dict(cfg)
    cfg.clear()
    cfg.update(settings)
    return cfg


def load_config():
    """加载 GLM 与 DeepSeek 的有效配置；已移除渠道不再导入。"""
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(AI_CONFIG_FILE, "r", encoding="utf-8") as f:
            user = json.load(f)
        if isinstance(user, dict):
            cfg.update({k: user[k] for k in DEFAULT_CONFIG if k in user})
    except (OSError, ValueError):
        pass
    return _migrate_config(cfg)


_file_defaults = load_config


def save_config(cfg):
    """只落盘当前开放的两家模型；不保留已移除渠道的授权字段。"""
    cfg = _migrate_config(dict(cfg))
    out = {k: cfg[k] for k in DEFAULT_CONFIG if k in cfg}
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

    仅 GLM 与直连 DeepSeek；其它后端值禁用。
    """
    cfg = load_config()
    if not cfg.get("enabled"):
        return False
    provider = provider or cfg.get("default_provider") or "glm"
    if provider not in MODEL_DISPLAY:
        return False
    if provider == "deepseek":
        return bool((cfg.get("ds_api_key") or "").strip())
    return _provider_ready(cfg, provider)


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
            "model": DEFAULT_CONFIG["models"][0],
            "paid": False,
        },
        {
            "id": "deepseek",
            "name": MODEL_DISPLAY["deepseek"],
            "desc": "DeepSeek-V4.1-Flash，更强，需赞助",
            "available": bool(ds_key),
            "reason": "" if ds_key else "nokey",
            "default": (cfg.get("default_provider") or "glm") == "deepseek",
            "model": DEFAULT_CONFIG["ds_model"],
            "paid": True,
            "min_sponsor": 0,
        },
    ]
    return out


PAID_PROVIDERS = ("deepseek",)
MODEL_DISPLAY = {"glm":"GLM-4.7-Flash","deepseek":"DeepSeek V4.1-Flash"}

def _provider_ready(cfg, pid):
    if pid not in MODEL_DISPLAY or not cfg.get("enabled"):
        return False
    return bool(str(cfg.get("ds_api_key" if pid == "deepseek" else "api_key") or "").strip())


def paid_provider_config(cfg, provider):
    pid = (provider or "").strip().lower()
    if pid not in PAID_PROVIDERS:
        return None
    return {"url": DEFAULT_CONFIG["ds_base_url"], "model": DEFAULT_CONFIG["ds_model"],
            "key": str(cfg.get("ds_api_key") or "").strip(),
            "timeout": int(cfg.get("ds_timeout") or 60), "label": "DeepSeek"}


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


def _ask_glm(cfg, messages, key, retries, max_tokens, temperature):
    """仅向智谱 GLM-4.7-Flash 发送；不接收纯文本模型不能处理的图片。"""
    if not isinstance(messages, list) or any(
            not isinstance(m, dict) or m.get("role") not in ("system", "user", "assistant")
            for m in messages) or (len(messages) and messages[0].get("role") == "assistant"):
        return False, "消息列表格式不对", None
    if messages_have_image(messages):
        return False, "当前 GLM 文本模型不支持图片识别，请补充文字描述", None
    url = cfg.get("base_url") or DEFAULT_CONFIG["base_url"]
    model = DEFAULT_CONFIG["models"][0]
    last_err = None
    for attempt in range(retries + 1):
        payload = {"model": model, "messages": messages, "temperature": temperature,
                   "max_tokens": max_tokens, "stream": False}
        try:
            data = _post_json(url, payload, key, int(cfg.get("timeout") or 45))
            choices = data.get("choices") or []
            if not choices:
                last_err = "模型没有返回内容"
                break
            msg = choices[0].get("message") or {}
            text = _clean_reply(msg.get("content"))
            if (not text and msg.get("reasoning_content") and
                    choices[0].get("finish_reason") in ("stop", "length")):
                text = _clean_reply(msg["reasoning_content"])
            if not text:
                last_err = "模型返回了空内容"
                break
            return True, text, {"model": data.get("model") or model, "provider": "glm",
                               "usage": data.get("usage") or {}}
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return False, "API Key 无效或没有权限（HTTP %d）" % e.code, None
            if e.code == 429:
                return False, "AI 服务繁忙，请稍等十几秒再试", None
            if 400 <= e.code < 500:
                return False, "模型 %s 不可用（HTTP %d）" % (model, e.code), None
            last_err = "服务端错误（HTTP %d）" % e.code
        except Exception as e:
            last_err = "网络请求失败：%s" % e
        if attempt < retries:
            time.sleep(1.0)
    return False, last_err or "调用失败", None


def _ask_deepseek(cfg, messages, key, retries, max_tokens, temperature, web_search=False):
    """DeepSeek V4.1-Flash 官方端点，关闭思考模式；不借用其它渠道 Key。"""
    if not isinstance(messages, list) or len(messages) > 200 or any(
            not isinstance(m, dict) or m.get("role") not in ("system", "user", "assistant")
            or not isinstance(m.get("content"), (str, list)) for m in messages):
        return False, "消息列表格式不对", None
    url = DEFAULT_CONFIG["ds_base_url"]
    model = DEFAULT_CONFIG["ds_model"]
    last_err = None
    for attempt in range(retries + 1):
        payload = {"model": model, "messages": messages,
                   "temperature": temperature, "max_tokens": max_tokens,
                   "stream": False, "reasoning_effort": "none"}
        if web_search:
            payload["tools"] = [{"type": "deepseek_web_search"}]
        try:
            data = _post_json(url, payload, key, int(cfg.get("ds_timeout") or 60))
            choices = data.get("choices") or []
            if not choices:
                last_err = "模型没有返回内容"
                break
            text = _clean_reply((choices[0].get("message") or {}).get("content"))
            if not text:
                last_err = "模型返回了空内容"
                break
            return True, text, {"model": data.get("model") or model, "provider": "deepseek",
                                "usage": data.get("usage") or {}}
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return False, "DeepSeek API Key 无效或没有权限（HTTP %d）" % e.code, None
            if e.code == 402:
                return False, "AI 服务额度不足，请联系站长", None
            if e.code == 429:
                return False, "AI 服务繁忙，请稍等十几秒再试", None
            if 400 <= e.code < 500:
                return False, "模型 %s 不可用（HTTP %d）" % (model, e.code), None
            last_err = "服务端错误（HTTP %d）" % e.code
        except Exception as e:
            last_err = "网络请求失败：%s" % str(e)[:100]
        if attempt < retries:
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
    if want not in MODEL_DISPLAY:
        return False, "未知的 AI 后端", None
    if want == "deepseek":
        ds_key = (cfg.get("ds_api_key") or "").strip()
        if not ds_key:
            return False, "站长还没有配置 DeepSeek 的 Key", None
        ok, text, meta = _ask_deepseek(cfg, messages, ds_key, retries, max_tokens, temperature, web_search=web_search)
        if ok:
            return True, text, meta
        glm_key = (api_key or cfg.get("api_key") or "").strip()
        if not glm_key or messages_have_image(messages):
            return False, text, meta
        ok2, text2, meta2 = _ask_glm(cfg, messages, glm_key, retries, max_tokens, temperature)
        if ok2 and meta2:
            meta2 = dict(meta2)
            meta2["fallback_from"] = "deepseek"
            meta2["fallback_reason"] = str(text)[:100]
        return ok2, text2, meta2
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
                                  "has_text": bool(usage_out.get("has_text") or usage_out.get("_text_len"))})
            choices = obj.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            piece = delta.get("content")
            if piece:
                yield ("text", piece)
                if usage_out is not None:
                    usage_out["has_text"] = True
                    usage_out["_text_len"] = usage_out.get("_text_len", 0) + len(piece)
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
    models = [DEFAULT_CONFIG["models"][0]]
    models = [DEFAULT_CONFIG["models"][0]]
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
            DEFAULT_CONFIG["ds_model"],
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
    if want not in MODEL_DISPLAY:
        yield ("error", "未知的 AI 后端")
        return
    if want == "deepseek":
        ds_key = (cfg.get("ds_api_key") or "").strip()
        if not ds_key:
            yield ("error", "站长还没有配置 DeepSeek 的 Key")
            return
        got_text = False
        err = ""
        for kind, piece in _stream_deepseek(cfg, messages, ds_key, max_tokens, temperature, web_search=web_search):
            if kind == "text":
                got_text = True
                yield ("text", piece)
            elif kind == "error":
                err = piece
        if got_text:
            yield ("done", {"provider": "deepseek", "fallback": False})
            return
        glm_key = (cfg.get("api_key") or "").strip()
        if not glm_key or messages_have_image(messages):
            yield ("error", err or "DeepSeek 视觉服务不可用")
            return
        yield ("notice", "DeepSeek 不可用，已切到免费模型")
        for kind, piece in _stream_glm(cfg, messages, glm_key, max_tokens, temperature):
            yield (kind, piece)
        yield ("done", {"provider": "glm", "fallback": True, "fallback_reason": err})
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
