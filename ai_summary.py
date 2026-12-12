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
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_ROOT = os.path.dirname(HERE)
AI_CONFIG_FILE = os.path.join(DATA_ROOT, "ai_config.json")

DEFAULT_CONFIG = {
    "enabled": True,

    # ---- 后端选择
    # "glm"      = 智谱云端（默认，快、免费额度）
    # "deepseek" = 本地 DeepSeek（离线、免费、慢）
    # 用户可以自己选，这里只是「新用户的默认值」
    "default_provider": "glm",

    # ---- 智谱云端
    "base_url": "https://open.bigmodel.cn/api/paas/v4/chat/completions",
    # 免费模型：GLM-4-Flash 永久免费；GLM-4.5-Flash 也是免费的，但 2026-01-30 下线
    "models": ["glm-4-flash", "glm-4.5-flash"],
    "api_key": "",
    "timeout": 45,

    # ---- 本地 DeepSeek（走 Ollama）
    "local_url": "http://127.0.0.1:11434",
    "local_model": "deepseek-r1:1.5b",
    # 本地模型 CPU 推理 10-40 秒，和云端共用一个超时必然失败
    "local_timeout": 180,
    # 本地不可用时自动降级到云端（否则 Ollama 一停全站 AI 挂掉）
    "local_fallback": True,

    "max_chars": 6000,          # 送给模型的正文上限，超长截断
}

# 简单的内存限流：同一用户 60 秒内最多 5 次
RATE_WINDOW = 60
RATE_MAX = 5
_rate = {}          # uid -> [timestamp, ...]


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(AI_CONFIG_FILE, "r", encoding="utf-8") as f:
            user = json.load(f)
        if isinstance(user, dict):
            cfg.update(user)
    except Exception:
        pass
    return cfg


def save_config(cfg):
    """只落盘配置里允许出现的键，避免把别的东西写进去"""
    keys = ("enabled", "default_provider", "base_url", "models", "api_key",
            "timeout", "local_url", "local_model", "local_timeout",
            "local_fallback", "max_chars")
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

    注意：选了本地 DeepSeek 时**不需要**智谱 key，
    所以不能只检查 api_key —— 否则用户选了本地还是被拦住。
    """
    cfg = load_config()
    if not cfg.get("enabled"):
        return False
    provider = provider or cfg.get("default_provider") or "glm"
    if provider == "deepseek":
        return bool(cfg.get("local_model"))
    return bool((cfg.get("api_key") or "").strip())


def list_providers():
    """
    返回可用后端清单，给前端渲染选择器用。
    每项带 available 标记，前端可以据此灰掉不可用的选项。
    """
    cfg = load_config()
    glm_key = (cfg.get("api_key") or "").strip()
    local_url = (cfg.get("local_url") or "").rstrip("/")

    local_ok = False
    local_models = []
    if local_url:
        try:
            import urllib.request as _u
            with _u.urlopen(local_url + "/api/tags", timeout=3) as r:
                tags = __import__("json").loads(r.read().decode("utf-8"))
            local_models = [m.get("name") for m in (tags.get("models") or [])]
            want = cfg.get("local_model") or ""
            local_ok = bool(want) and (
                want in local_models or
                want.split(":")[0] in [m.split(":")[0] for m in local_models])
        except Exception:
            local_ok = False

    return [
        {
            "id": "glm",
            "name": "GLM 云端",
            "desc": "智谱 GLM-4-Flash，快，需要联网",
            "available": bool(glm_key),
            "default": (cfg.get("default_provider") or "glm") == "glm",
            "model": (cfg.get("models") or ["glm-4-flash"])[0],
        },
        {
            "id": "deepseek",
            "name": "DeepSeek 本地",
            "desc": "本机运行，免费离线，回答稍慢",
            "available": local_ok,
            "default": (cfg.get("default_provider") or "glm") == "deepseek",
            "model": cfg.get("local_model") or "",
            "models": local_models,
        },
    ]


def mask_key(key):
    """给前端看的脱敏形态：a1b2****{结尾4位}"""
    key = (key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return key[:4] + "****" + key[-4:]


def rate_limited(uid):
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
    "refine": 6,
    "tutor": 8,
    # AI365 新增
    # 计划是分批生成的，100 天要 15 批，额度必须够
    "plan": 20,
    "diagnose": 6,
    "compare": 8,
    "polish": 8,
    "ask": 8,
}
TOOL_RATE_DEFAULT = 6


def rate_limited_tool(uid, tool):
    """
    按功能分桶的限流。返回 (是否超限, 等待秒数)。
    每个功能独立计数，互不影响。
    """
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
    """云端智谱 GLM。原逻辑保持不变。"""
    models = cfg.get("models") or ["glm-4-flash"]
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


def _ask_local(cfg, messages, max_tokens, temperature):
    """
    本地 DeepSeek（走 Ollama）。

    和云端的两处差异：
      1. 参数格式：Ollama 用 options.num_predict 而不是顶层 max_tokens
      2. 超时：CPU 推理 10-40 秒，必须用 local_timeout 而不是 timeout

    deepseek-r1 会返回 thinking 字段（思考过程）在 message 里吗？
      Ollama 的 /api/chat 返回 message.content，R1 的思考过程在
      message.thinking（新版本）或混在 content 里（旧版本）。
      这里统一从 content 取，如果只有 thinking 没有 content，
      说明被 num_predict 截断了，给出明确提示。
    """
    base = (cfg.get("local_url") or "http://127.0.0.1:11434").rstrip("/")
    model = cfg.get("local_model") or "deepseek-r1:1.5b"
    timeout = int(cfg.get("local_timeout") or 180)

    # 关键：deepseek-r1 这类推理模型的思考过程也算进 num_predict 里。
    # 如果按云端的 max_tokens 直接传，比如 80，
    # 模型思考到一半就把额度用完了，content 是空的 —— 表现成「思考完被截断」。
    #
    # 所以本地推理模型要**额外给思考留余量**：
    #   实际 num_predict = max_tokens * 2.5 + 512
    # 这样 max_tokens=80 → 712，够它想完再答。
    # 普通模型（qwen 等）没有思考过程，多给的额度不会浪费（生成完就停）。
    if "r1" in model.lower() or "reason" in model.lower():
        local_predict = int(max_tokens * 2.5) + 512
    else:
        local_predict = int(max_tokens) + 256
    local_predict = max(256, min(local_predict, 4096))

    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {
            "temperature": temperature,
            "num_predict": local_predict,
        },
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + "/api/chat", data=body, method="POST")
    req.add_header("Content-Type", "application/json")

    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        if e.code == 404:
            return False, "本地模型 %s 没装，运行：ollama pull %s" % (model, model), None
        return False, "本地模型返回 HTTP %d：%s" % (e.code, detail), None
    except urllib.error.URLError as e:
        return False, "本地 AI 没启动（%s）" % getattr(e, "reason", e), None
    except Exception as e:
        return False, "本地调用失败：%s" % str(e)[:100], None

    msg = data.get("message") or {}
    content = _clean_reply(msg.get("content"))
    thinking = (msg.get("thinking") or "").strip()

    if not content:
        if thinking:
            return False, ("本地模型思考完被截断了，把 max_tokens 调大试试"
                           "（ai_config.json）"), None
        return False, "本地模型返回了空内容", None

    return True, content, {
        "model": data.get("model") or model,
        "provider": "deepseek",
        "ms": int((time.time() - t0) * 1000),
        "usage": {
            "prompt_tokens": data.get("prompt_eval_count"),
            "completion_tokens": data.get("eval_count"),
        },
    }


def ask_msgs(messages, api_key=None, retries=1, max_tokens=700, temperature=0.3,
             provider=None):
    """
    多轮：直接给完整 messages 列表，返回 (ok, text_or_error, meta)

    summarize() / ai_guard / ai_tutor / AI365 全都走这里，
    所以**后端分发也放在这里** —— 改这一处，所有功能都支持本地模型。

    provider 参数：
      None        → 用配置里的 default_provider
      "glm"       → 强制用云端智谱
      "deepseek"  → 强制用本地 DeepSeek

    返回的 meta 里带 provider 字段，调用方可以知道实际用了哪个后端。
    """
    cfg = load_config()
    if not cfg.get("enabled"):
        return False, "AI 功能未启用", None

    want = (provider or cfg.get("default_provider") or "glm").strip().lower()
    if want not in ("glm", "deepseek"):
        want = "glm"

    # ---- 本地
    if want == "deepseek":
        ok, text, meta = _ask_local(cfg, messages, max_tokens, temperature)
        if ok:
            return True, text, meta
        # 本地失败：允许降级就走云端，否则如实报错
        if not cfg.get("local_fallback"):
            return False, text, meta
        glm_key = (api_key or cfg.get("api_key") or "").strip()
        if not glm_key:
            # 没配云端 key，只能报本地错误
            return False, text, meta
        ok2, text2, meta2 = _ask_glm(cfg, messages, glm_key, retries,
                                     max_tokens, temperature)
        if ok2 and meta2:
            meta2 = dict(meta2)
            meta2["fallback_from"] = "deepseek"
            meta2["fallback_reason"] = str(text)[:100]
        return ok2, text2, meta2

    # ---- 云端
    key = (api_key or cfg.get("api_key") or "").strip()
    if not key:
        # 没配云端 key 但本地可用 → 自动用本地，别让用户直接卡死
        local_model = cfg.get("local_model")
        if local_model and cfg.get("local_fallback"):
            ok, text, meta = _ask_local(cfg, messages, max_tokens, temperature)
            if ok and meta:
                meta = dict(meta)
                meta["fallback_from"] = "glm"
                meta["fallback_reason"] = "没配置云端 API Key"
            return ok, text, meta
        return False, "还没有配置智谱 API Key", None

    return _ask_glm(cfg, messages, key, retries, max_tokens, temperature)


# ---------------------------------------------------------------- 流式输出
#
# 两个后端的流格式不一样，各自解析，统一成「yield 文本片段」。
# 为什么不用 requests：项目只依赖标准库，urllib 也能做流式读取。

def _stream_glm(cfg, messages, key, max_tokens, temperature):
    """
    流式调云端 GLM（OpenAI 兼容 SSE）。
    yield (kind, payload)，kind 是 "text" 或 "error"。
    """
    models = cfg.get("models") or ["glm-4-flash"]
    if isinstance(models, str):
        models = [models]
    model = models[0]
    url = cfg.get("base_url") or DEFAULT_CONFIG["base_url"]
    timeout = int(cfg.get("timeout") or 45)

    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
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
            choices = obj.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            piece = delta.get("content")
            if piece:
                yield ("text", piece)
    except Exception as e:
        yield ("error", "读取流失败：%s" % str(e)[:80])
    finally:
        try:
            r.close()
        except Exception:
            pass


def _stream_local(cfg, messages, max_tokens, temperature):
    """
    流式调本地 Ollama（NDJSON）。

    deepseek-r1 的思考过程在 message.thinking 里，
    这部分**不能发给用户**（又长又乱），所以只取 message.content。
    """
    base = (cfg.get("local_url") or "http://127.0.0.1:11434").rstrip("/")
    model = cfg.get("local_model") or "deepseek-r1:1.5b"
    timeout = int(cfg.get("local_timeout") or 180)

    # 推理模型的思考也算 num_predict，要留余量（同 _ask_local）
    if "r1" in model.lower() or "reason" in model.lower():
        local_predict = int(max_tokens * 2.5) + 512
    else:
        local_predict = int(max_tokens) + 256
    local_predict = max(256, min(local_predict, 4096))

    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
        "options": {"temperature": temperature, "num_predict": local_predict},
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + "/api/chat", data=body, method="POST")
    req.add_header("Content-Type", "application/json")

    try:
        r = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            yield ("error", "本地模型 %s 没装，运行：ollama pull %s" % (model, model))
        else:
            yield ("error", "本地模型返回 HTTP %d" % e.code)
        return
    except Exception as e:
        yield ("error", "本地 AI 没启动（%s）" % str(e)[:80])
        return

    got_any = False
    try:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            msg = obj.get("message") or {}
            piece = msg.get("content")
            if piece:
                got_any = True
                yield ("text", piece)
            if obj.get("done"):
                break
    except Exception as e:
        yield ("error", "读取流失败：%s" % str(e)[:80])
    finally:
        try:
            r.close()
        except Exception:
            pass

    if not got_any:
        yield ("error", "本地模型没返回内容（可能思考被截断了，调大 max_tokens）")


def ask_msgs_stream(messages, max_tokens=700, temperature=0.3, provider=None):
    """
    流式版本：yield (kind, payload)，kind 是 "text" / "error" / "done"。

    用法：
        for kind, piece in ask_msgs_stream(msgs):
            if kind == "text": 收集 piece
            elif kind == "error": 处理错误

    降级逻辑和 ask_msgs 一致：本地挂了且允许降级，自动切云端继续流。
    """
    cfg = load_config()
    if not cfg.get("enabled"):
        yield ("error", "AI 功能未启用")
        return

    want = (provider or cfg.get("default_provider") or "glm").strip().lower()
    if want not in ("glm", "deepseek"):
        want = "glm"

    if want == "deepseek":
        got_text = False
        err = ""
        for kind, piece in _stream_local(cfg, messages, max_tokens, temperature):
            if kind == "text":
                got_text = True
                yield ("text", piece)
            elif kind == "error":
                err = piece
        if got_text:
            yield ("done", {"provider": "deepseek", "fallback": False})
            return
        # 本地失败：能降级就降级
        glm_key = (cfg.get("api_key") or "").strip()
        if not (cfg.get("local_fallback") and glm_key):
            yield ("error", err or "本地 AI 不可用")
            return
        yield ("notice", "本地 AI 不可用，已切到云端")
        for kind, piece in _stream_glm(cfg, messages, glm_key,
                                       max_tokens, temperature):
            yield (kind, piece)
        yield ("done", {"provider": "glm", "fallback": True,
                        "fallback_reason": err})
        return

    # 云端
    key = (cfg.get("api_key") or "").strip()
    if not key:
        local_model = cfg.get("local_model")
        if local_model and cfg.get("local_fallback"):
            yield ("notice", "没配置云端 Key，改用本地 AI")
            for kind, piece in _stream_local(cfg, messages, max_tokens,
                                             temperature):
                yield (kind, piece)
            yield ("done", {"provider": "deepseek", "fallback": True,
                            "fallback_reason": "没配置云端 Key"})
            return
        yield ("error", "还没有配置智谱 API Key")
        return

    for kind, piece in _stream_glm(cfg, messages, key, max_tokens, temperature):
        yield (kind, piece)
    yield ("done", {"provider": "glm", "fallback": False})


def summarize(title, body, api_key=None, retries=1, provider=None):
    """给帖子生成摘要，返回 (ok, text_or_error, meta)"""
    cfg = load_config()
    if not cfg.get("enabled"):
        return False, "AI 总结未启用", None
    # 注意：selected=deepseek 时不需要云端 key，不能无条件拦
    want = (provider or cfg.get("default_provider") or "glm").lower()
    if not is_configured(want):
        if want == "deepseek":
            return False, "本地 AI 不可用", None
        return False, "还没有配置智谱 API Key", None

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
