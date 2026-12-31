import io, json, os, pathlib, sys, tempfile, threading, http.server, urllib.request, urllib.error
ROOT = pathlib.Path(r"D:\ltcs\VLSH")
sys.path.insert(0, str(ROOT))
import ai_summary as ai
original_config = (ai.AI_CONFIG_FILE, dict(ai.DEFAULT_CONFIG), ai._post_json, ai.urllib.request.urlopen, ai.urllib.error.HTTPError, ai.time.sleep)
_std_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
_orig_glm, _orig_ds = ai.DEFAULT_CONFIG["base_url"], ai.DEFAULT_CONFIG["ds_base_url"]
fake = "http://127.0.0.1:1/"
ai.DEFAULT_CONFIG.update(base_url=fake+"glm", ds_base_url=fake+"ds")
def send(url, payload=None, auth=None):
    assert url.startswith(fake), "non-loopback URL forbidden in this test"
    port = getattr(srv, "server_port", 0)
    if not port: raise urllib.error.URLError("mock starting")
    req = urllib.request.Request(url.replace(fake, "http://127.0.0.1:%d/" % port), data=payload, headers={"Authorization": auth or ""})
    with _std_open(req, timeout=2) as f: return f.read()
ai._post_json = lambda url, data, key, timeout: json.loads(send(url, json.dumps(data).encode(), "Bearer "+key))
class _Stream(io.BytesIO):
    def __init__(self, b, code=200): super().__init__(b); self.code=code
    def __enter__(self): return self
    def __exit__(self,*args): self.close()
def open_stream(req, timeout=None):
    try:
        return _Stream(send(req.get_full_url(), req.data, req.get_header("Authorization")))
    except urllib.error.HTTPError as e:
        return _Stream(e.read(), e.code)
ai.urllib.request.urlopen = open_stream
class Handler(http.server.BaseHTTPRequestHandler):
    calls = []
    def log_message(self, *args): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        auth = self.headers.get("Authorization")
        self.__class__.calls.append((self.path, auth, body, dict(self.headers)))
        if self.path == "/bad":
            self.send_response(503); self.end_headers(); return
        model = "glm-4.7-flash" if self.path == "/glm" else "deepseek-flash"
        if body.get("stream"):
            raw = "data: " + json.dumps({"model":model,"choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":1}}) + "\n\ndata: [DONE]\n\n"
            mime = "text/event-stream"
        else:
            raw = json.dumps({"model":model,"choices":[{"message":{"content":"OK"},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":1}})
            mime = "application/json"
        raw = raw.encode()
        self.send_response(200); self.send_header("Content-Type", mime); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

srv = http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
threading.Thread(target=srv.serve_forever,daemon=True).start()
fails = []
def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" " + str(detail)[:700]) if not ok else ""))
    if not ok:
        fails.append(name)

def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" " + str(detail)[:700]) if not ok else ""))
    if not ok:
        fails.append(name)

class Handler(http.server.BaseHTTPRequestHandler):
    calls = []
    def log_message(self, *args): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        auth = self.headers.get("Authorization")
        self.__class__.calls.append((self.path, auth, body, dict(self.headers)))
        if self.path == "/bad":
            self.send_response(503); self.end_headers(); return
        model = "glm-4.7-flash" if self.path == "/glm" else "deepseek-flash"
        if body.get("stream"):
            raw = "data: " + json.dumps({"model":model,"choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":1}}) + "\n\ndata: [DONE]\n\n"
            mime = "text/event-stream"
        else:
            raw = json.dumps({"model":model,"choices":[{"message":{"content":"OK"},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":1}})
            mime = "application/json"
        raw = raw.encode()
        self.send_response(200); self.send_header("Content-Type", mime); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

srv = http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
threading.Thread(target=srv.serve_forever,daemon=True).start()
root = "http://127.0.0.1:%d" % srv.server_port
orig_cfg, orig_post, orig_open, orig_sleep = ai.AI_CONFIG_FILE, ai._post_json, ai.urllib.request.urlopen, ai.time.sleep
orig_err = ai._clean_reply
try:
  with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
    ai.AI_CONFIG_FILE = os.path.join(td,"config.json")
    legacy = {"enabled":True, "default_provider":"claude", "models":["glm-4.5-flash","glm-4.7-flash"],
              "api_key":"qa-glm-old","ds_api_key":"qa-ds-old", "claude_api_key":"qa-claude-retired",
              "relay_api_key":"qa-gpt-retired", "ai_api_key":"qa-auxi", "extra_premium_enabled":True,
              "gpt_model":"gpt-6.3-astra", "claude_model":"claude-sonnet-5-6", "claude_base_url":"https://api.lmuai.ai/v1/messages",
              "relay_base_url":"https://example.invalid", "glm_vision_model":"glm-4.6v-flash","vision_provider":"glm",
              "base_url":fake+"glm", "ds_base_url":fake+"ds", "ds_model":"deepseek-flash", "timeout":2,"ds_timeout":2}
    pathlib.Path(ai.AI_CONFIG_FILE).write_text(json.dumps(legacy), encoding="utf-8")
    cfg = ai.load_config()
    check("已移除后端与配置字段不加载",all(k not in cfg for k in ("claude_api_key","relay_api_key","ai_api_key","extra_premium_enabled","gpt_model","claude_model","relay_base_url","claude_base_url","glm_vision_model","vision_provider","gpt_base_url","claude_base_url")))
    check("Key 保留但模型/偏好固定", cfg["api_key"]=="qa-glm-old" and cfg["ds_api_key"]=="qa-ds-old" and cfg["models"]==["glm-4.7-flash"] and cfg["default_provider"]=="glm" and cfg["ds_base_url"]==ai.DEFAULT_CONFIG["ds_base_url"])
    routed = ai.ask_msgs([{"role":"user","content":"hi"}],provider="deepseek",retries=0)
    check("DeepSeek URL不可改指向其它端点", routed[0] and routed[2]["provider"]=="deepseek" and len(Handler.calls)==1 and Handler.calls[0][0]=="/ds" and cfg["ds_base_url"]==ai.DEFAULT_CONFIG["ds_base_url"], Handler.calls)
    Handler.calls.clear()
    ai.save_config(cfg)
    disk = json.loads(pathlib.Path(ai.AI_CONFIG_FILE).read_text(encoding="utf-8"))
    check("写盘仅保留两家白名单且保存正确Key",set(disk)==set(ai.DEFAULT_CONFIG) and disk["api_key"]=="qa-glm-old" and disk["ds_api_key"]=="qa-ds-old")
    check("仅两家模型且两家可用",[(p["id"],p["name"],p["available"]) for p in ai.list_providers()]==[("glm","GLM-4.7-Flash",True),("deepseek","DeepSeek V4.1-Flash",True)])
    check("退役键及未知模型不可配置",all(not ai.is_configured(p) for p in ("claude","gpt","glm_vision","kimi-k3","future")))
    for pid, key, url, model in [("glm","qa-glm-old","/glm","glm-4.7-flash"),("deepseek","qa-ds-old","/ds","deepseek-flash")]:
        for mode in ("json","stream"):
            Handler.calls.clear()
            if mode=="json":
                ok,text,meta=ai.ask_msgs([{"role":"user","content":"hello"}],provider=pid,retries=0)
                check(pid+" JSON",ok and text=="OK" and meta["provider"]==pid and meta["model"]==model)
            else:
                out=list(ai.ask_msgs_stream([{"role":"user","content":"hello"}],provider=pid)); ok=any(k=="text" and v=="OK" for k,v in out)
                check(pid+" SSE",ok and not any(k=="error" for k,v in out))
            req=Handler.calls[0]; check(pid+" endpoint/auth/model "+mode,req[0]==url and req[1]=="Bearer "+key and req[2]["model"]==model and "x-api-key" not in {x.lower() for x in req[3]} and len(Handler.calls)==1)
            check("DeepSeek关闭思考GLM无专属字段 "+mode,req[2].get("reasoning_effort")==("none" if pid=="deepseek" else None))
    Handler.calls.clear()
    ai.DEFAULT_CONFIG["ds_base_url"], ai.DEFAULT_CONFIG["base_url"] = _orig_ds, _orig_glm
    check("纯文本GLM不接图片",not ai.ask_msgs([{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,AA"}}]}],provider="glm",retries=0)[0] and not Handler.calls)
    ai.DEFAULT_CONFIG["ds_base_url"], ai.DEFAULT_CONFIG["base_url"] = "http://127.0.0.1:1/ds", "http://127.0.0.1:1/glm"
    ok,text,meta=ai.ask_msgs([{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,AA"}}]}],provider="deepseek",retries=0)
    check("DeepSeek可用原生图片且不走GLM",ok and meta["provider"]=="deepseek" and Handler.calls[0][0]=="/ds")
    ok,text,meta=ai.ask_msgs([{'role':'user','content':'hi'}],provider='claude',retries=0)
    check('测试模型输入不会误走其它厂商',not ok and meta is None)
    Handler.calls.clear()
    for pid in ("claude","gpt","glm_vision","future","kimi-k3"):
        r=ai.ask_msgs([{"role":"user","content":"hi"}],provider=pid,retries=0);s=list(ai.ask_msgs_stream([{"role":"user","content":"hi"}],provider=pid))
        check("未知/退役模型"+pid+"直接拒绝",not r[0] and "未知" in r[1] and len(s)==1 and s[0][0]=="error" and not Handler.calls)
    import billing as b
    from unittest.mock import patch
    with patch.object(b,"is_owner",return_value=False), patch.object(b,"sponsor_amount",return_value=51), patch.object(b,"is_quota_exhausted",return_value=False), patch.object(b,"is_chat_limit_hit",return_value=False):
        check("正赞助解锁DeepSeek；高级白名单移除",b.unlock_for("u","deepseek")[0] and all(not b.unlock_for("u",p)[0] for p in ("claude","gpt","kimi-k3")))
        check("未知模型聊天权限关闭",all(not b.can_chat_provider("u",p)[0] for p in ("claude","gpt","future")))
    with patch.object(b,"is_owner",return_value=True), patch.object(b,"is_quota_exhausted",return_value=True):
        check("站长额度豁免但仅剩DeepSeek收费档",b.can_chat_provider("u","deepseek")[0] and not b.can_chat_provider("u","accept-original-tier")[0])
    # API route behavior in an explicitly fake app, without writing real account data.
    import serve
    class App:
        def _user(self): return {"id":"u","name":"test","role":"member"}
        def _need_user(self): return self._user()
        def _ok(self, **kw): return kw
        def _err(self,msg,code=400): return {"error":msg,"status":code}
    with patch.object(ai,"load_config",return_value=dict(ai.DEFAULT_CONFIG,api_key="qa-only",ds_api_key="",enabled=True)), patch.object(serve,"_settings_str",return_value=""):
        st=serve.h_GET_api_ai_status(App(),{"q":{}, "body":{}})
        check("状态只含两款且GLM默认",[(i["id"],i["available"]) for i in st["providers"]]==[("glm",True),("deepseek",False)] and st["my_provider"]=="glm" and not any(k.endswith("KeyHint") and "ds" in k for k in st))
    class Admin:
        def _require_admin(self): return {"role":"owner"}
        def _err(self,msg,code=400): return (code,msg)
        def _ok(self,**kw): return (200,kw)
    Handler.calls.clear()
    for pid in ("claude","gpt","future"):
        code,r=serve.h_POST_api_admin_ai_test(Admin(),{"q":{},"body":{"provider":pid}})
        check("后台测试拒绝"+pid,code==400 and not Handler.calls and "未知" in r)
finally:
  ai.AI_CONFIG_FILE, ai.DEFAULT_CONFIG, ai._post_json, ai.urllib.request.urlopen, ai.urllib.error.HTTPError, ai.time.sleep = original_config
  srv.shutdown();srv.server_close()
print("FAILED:",len(fails),flush=True)
sys.exit(bool(fails))
