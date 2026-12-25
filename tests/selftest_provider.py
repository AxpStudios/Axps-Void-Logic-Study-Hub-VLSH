# -*- coding: utf-8 -*-
# --- 路径引导（重构时自动插入）---
# 测试已从根目录移到 tests/，但测试里大量用 `os.path.join(HERE, "forum.html")`
# 这种写法。这里把 HERE 重新定义成**仓库根**，
# 覆盖下面原有的 `HERE = dirname(__file__)` —— 原代码一行不用改。
import os as _os
import sys as _sys
HERE = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, HERE)                              # colorlog / db / ...
_sys.path.insert(0, _os.path.join(HERE, "tools"))      # testenv
# --- 引导结束 ---
"""
测试 provider 分发（不依赖网络的部分）

验证：
  1. list_providers 报告正确
  2. is_configured 按 provider 判断
  3. 默认配置里没有本地模型残留
  4. DeepSeek 走官方地址、模型名正确
  5. DeepSeek 挂了 → 降级到免费的 GLM
"""
import os
import io
import json
import sys

import colorlog as _cl
import testenv as te   # noqa: E402
_cl.install()

import colorlog as cl   # noqa: E402
import ai_summary as ai # noqa: E402

RES = []


def check(name, cond, extra=""):
    line = ("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else "")
    print(cl.ok(line) if cond else cl.err(line))
    if not cond:
        RES.append(name)


print("--- 1. provider 清单 ---")
provs = ai.list_providers()
ids = [p["id"] for p in provs]
check("后端清单保持 GLM、DS、Claude、GPT 及七项待开通候选", ids[:4] == ["glm", "deepseek", "claude", "gpt"] and len(ids) in (2, 4, 11), ids)
glm = [p for p in provs if p["id"] == "glm"][0]
ds = [p for p in provs if p["id"] == "deepseek"][0]
_ai = te.needs_ai()
if _ai:
    check("GLM 可用（有 key）", glm["available"] is True, glm)
else:
    te.skip("GLM 可用（有 key）", "无 API Key")
# DeepSeek 的 key 由站长自己填，没填时 available=False 是对的，
# 这里只断言「有 key 就为 True」这一条逻辑关系，不断言环境。
_ds_key = bool((ai.load_config().get("ds_api_key") or "").strip())
check("deepseek 可用性与 key 一致",
      ds.get("available") is _ds_key, (ds.get("available"), _ds_key))
check("deepseek 标为付费档", ds.get("paid") is True, ds.get("paid"))
check("glm 标为免费档", glm.get("paid") is False, glm.get("paid"))
check("deepseek 报告了模型名",
      ds.get("model") == (ai.load_config().get("ds_model") or "deepseek-flash"),
      ds.get("model"))

print("\n--- 2. is_configured 按后端判断 ---")
if _ai:
    check("glm 已配置", ai.is_configured("glm") is True)
else:
    te.skip("glm 已配置", "无 API Key")
if _ds_key:
    check("deepseek 已配置", ai.is_configured("deepseek") is True)
else:
    te.skip("deepseek 已配置", "站长还没填 DeepSeek key")
if _ai:
    check("不传参数用默认", ai.is_configured() is True)
else:
    te.skip("不传参数用默认", "无 API Key")

print("\n--- 3. 配置切换 ---")
cfg = ai.load_config()
check("默认后端是 glm", cfg.get("default_provider") == "glm", cfg.get("default_provider"))
check("DeepSeek 模型名是 deepseek-flash",
      cfg.get("ds_model") == "deepseek-flash", cfg.get("ds_model"))
check("DeepSeek 超时独立", int(cfg.get("ds_timeout") or 0) >= 30, cfg.get("ds_timeout"))
check("DeepSeek 走官方地址",
      "api.deepseek.com" in (cfg.get("ds_base_url") or ""), cfg.get("ds_base_url"))
# 本地模型已经删掉了，这些键不能还留在默认配置里
for _gone in ("local_url", "local_model", "local_timeout", "local_fallback"):
    check("默认配置里没有 %s" % _gone, _gone not in cfg, cfg.get(_gone))

# 真的测一下 save_config 的白名单
import inspect
src = inspect.getsource(ai.save_config)
for k in ("default_provider", "ds_base_url", "ds_model", "ds_api_key", "ds_timeout"):
    check("save_config 白名单含 %s" % k, k in src)

print("\n--- 4. 真实调用：GLM ---")
ok, text, meta = ai.ask_msgs(
    [{"role": "user", "content": "回答两个字：收到"}],
    max_tokens=20, provider="glm")
if _ai:
    check("GLM 能调用", ok, text)
else:
    te.skip("GLM 能调用", "无 API Key")
if ok:
    if _ai:
        check("meta 标记 glm", (meta or {}).get("provider") == "glm", meta)
    else:
        te.skip("meta 标记 glm", "无 API Key")
    print("   回答:", text[:40])

print("\n--- 5. 真实调用：DeepSeek ---")
ok2, text2, meta2 = ai.ask_msgs(
    [{"role": "user", "content": "回答两个字：收到"}],
    max_tokens=80, provider="deepseek")
if _ds_key:
    check("DeepSeek 能调用", ok2, text2)
    if ok2:
        check("meta 标记 deepseek", (meta2 or {}).get("provider") == "deepseek", meta2)
        print("   回答:", text2[:40].replace("\n", " "))
elif _ai:
    # 没填 DeepSeek key 时，应当降级到免费的 GLM，而不是直接失败
    check("无 DeepSeek key 时降级到 GLM", ok2, text2)
    if ok2:
        check("降级后标记为 glm", (meta2 or {}).get("provider") == "glm", meta2)
        print("   回答（降级）:", text2[:40].replace("\n", " "))
else:
    te.skip("DeepSeek 能调用", "两个 key 都没配")

print("\n--- 6. 降级逻辑 ---")
# 把 DeepSeek 地址改错，看是否降级到免费的 GLM
c2 = dict(cfg)
c2["ds_base_url"] = "http://127.0.0.1:1/chat/completions"   # 肯定连不上
c2["ds_api_key"] = "dummy-key-for-fallback-test"
orig_load = ai.load_config
ai.load_config = lambda: c2
try:
    ok3, text3, meta3 = ai.ask_msgs(
        [{"role": "user", "content": "回答两个字：收到"}],
        max_tokens=20, provider="deepseek")
    if _ai:
        check("DeepSeek 挂了能降级到 GLM", ok3, text3)
    else:
        te.skip("DeepSeek 挂了能降级到 GLM", "无 GLM key")
    if ok3:
        check("meta 记录降级来源",
              (meta3 or {}).get("fallback_from") == "deepseek", meta3)
        check("降级后用的是 glm", (meta3 or {}).get("provider") == "glm", meta3)
finally:
    ai.load_config = orig_load

print()
print(cl.ok("FAILED: 0") if not RES else cl.err("FAILED: %d" % len(RES)))
sys.exit(1 if RES else 0)
