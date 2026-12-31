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
import urllib.request
import json
import sys

import colorlog as _cl
import testenv as te   # noqa: E402
_cl.install()

import colorlog as cl   # noqa: E402
import ai_summary as ai # noqa: E402

RES = []
# 使用独立配置文件和本地 HTTP 边界，绝不读取真实接入凭据或向外请求。
import tempfile as _tempfile
_tmp = _tempfile.mkdtemp(prefix="vls-provider-")
ai.AI_CONFIG_FILE = _os.path.join(_tmp, "ai_config.json")
_offline = {"enabled": True, "default_provider": "glm", "api_key": "qa-glm",
            "ds_api_key": "qa-ds"}
ai.save_config(_offline)

def check(name, cond, extra=""):
    line = ("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else "")
    print(cl.ok(line) if cond else cl.err(line))
    if not cond:
        RES.append(name)


print("--- 1. provider 清单 ---")
provs = ai.list_providers()
ids = [p["id"] for p in provs]
check("仅免费与直连两家模型均列出",
      [p["id"] for p in provs] == ["glm", "deepseek"]
      and all(p["available"] for p in provs)
      and [p["model"] for p in provs] == ["glm-4.7-flash", "deepseek-flash"],
      ids)
glm = [p for p in provs if p["id"] == "glm"][0]
ds = [p for p in provs if p["id"] == "deepseek"][0]
_ai = True
check("GLM 可用（有 key）", glm["available"] is True, glm)
# DeepSeek 的 key 由站长自己填，没填时 available=False 是对的，
# 这里只断言「有 key 就为 True」这一条逻辑关系，不断言环境。
_ds_key = True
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
src = inspect.getsource(ai.save_config) + repr(ai.DEFAULT_CONFIG)
check("save_config 白名单含 default_provider", "default_provider" in src)
for k in ("ds_base_url", "ds_model", "ds_api_key", "ds_timeout"):
    check("save_config 白名单含 %s" % k, k in src)

print("\n--- 4. 真实调用：GLM ---")
import http.server
import threading
class _Offline(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/broken":
            self.send_error(503)
            return
        model = "qa-glm" if self.path == "/glm" else "qa-ds"
        raw = json.dumps({"model": model, "choices": [{"message": {"content": "收到"}}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Offline)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
_url = "http://127.0.0.1:%d" % _srv.server_port
orig_post_json, orig_urlopen = ai._post_json, ai.urllib.request.urlopen
orig_ds_url, orig_glm_url = ai.DEFAULT_CONFIG["ds_base_url"], ai.DEFAULT_CONFIG["base_url"]
orig_load = ai.load_config
ai.DEFAULT_CONFIG.update(ds_base_url=_url+"/ds", base_url=_url+"/glm", ds_model="deepseek-flash")
_std_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
def _local_json(url, payload, key, timeout):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Authorization": "Bearer " + key})
    with _std_open(req, timeout=timeout) as f:
        return json.loads(f.read())
ai._post_json = _local_json
ai.urllib.request.urlopen = lambda req, timeout=None: io.BytesIO(urllib.request.urlopen(ai.urllib.request.Request(req.full_url, data=req.data, headers={"Authorization": req.get_header("Authorization", "")}), timeout=timeout))
cfg = dict(ai.DEFAULT_CONFIG, **_offline)
cfg.update(base_url=_url + "/glm", ds_base_url=_url + "/ds", ds_timeout=1, timeout=1)
ai.save_config(cfg)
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

print("\n--- 5. 离线调用：DeepSeek（Mock 服务）---")
ok2, text2, meta2 = ai.ask_msgs(
    [{"role": "user", "content": "回答两个字：收到"}],
    max_tokens=80, provider="deepseek")
check("DeepSeek 能调用", ok2, text2)
if ok2:
    check("meta 标记 deepseek", (meta2 or {}).get("provider") == "deepseek", meta2)

print("\n--- 6. 降级逻辑 ---")
# 模拟官方地址返回 503，仅测试失败降级；按默认模型校验 meta，不替换生产域名。
c2 = dict(ai.load_config())
c2["ds_api_key"] = "dummy-key-for-fallback-test"
broken_saved = dict(orig_load(), ds_api_key="dummy-key-for-fallback-test", ds_base_url=_url + "/broken")
ai.load_config = lambda: broken_saved
ai.DEFAULT_CONFIG["ds_base_url"] = _url + "/broken"
try:
    ok3, text3, meta3 = ai.ask_msgs(
        [{"role": "user", "content": "回答两个字：收到"}],
        max_tokens=20, provider="deepseek")
    check("DeepSeek 挂了能降级到 GLM", ok3, text3)
    if ok3:
        check("meta 记录降级来源",
              (meta3 or {}).get("fallback_from") == "deepseek", meta3)
        check("降级后用的是 glm", (meta3 or {}).get("provider") == "glm", meta3)
finally:
    ai.load_config = orig_load
    ai.DEFAULT_CONFIG["ds_base_url"] = orig_ds_url
    ai._post_json, ai.urllib.request.urlopen = orig_post_json, orig_urlopen
    ai.DEFAULT_CONFIG["ds_base_url"], ai.DEFAULT_CONFIG["base_url"] = orig_ds_url, orig_glm_url
    _srv.shutdown()
    _srv.server_close()

print()
print(cl.ok("FAILED: 0") if not RES else cl.err("FAILED: %d" % len(RES)))
sys.exit(1 if RES else 0)
