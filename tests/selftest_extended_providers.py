# -*- coding: utf-8 -*-
"""Claude / GPT sponsorship, provider transport, retries and accounting (no paid calls)."""
import http.server
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import types

HERE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
import ai_summary as ai
import billing as b
import db as d

FAILS = []
def check(name, ok, extra=''):
    print(('PASS ' if ok else 'FAIL ') + name + ((' ' + str(extra)) if not ok else ''))
    if not ok:
        FAILS.append(name)

class Mock(http.server.BaseHTTPRequestHandler):
    calls = []
    def log_message(self, *args):
        pass
    def do_POST(self):
        n = int(self.headers.get('Content-Length', '0'))
        body = json.loads(self.rfile.read(n))
        self.__class__.calls.append({'path': self.path, 'auth': self.headers.get('Authorization'), 'x-api-key': self.headers.get('x-api-key'), 'protocol-version': self.headers.get('anthropic-version'), 'body': body})
        if self.path.startswith('/error'):
            self.send_response(402); self.end_headers(); return
        if self.path.startswith('/500'):
            self.send_response(500); self.end_headers(); return
        anthropic = self.path.startswith(('/messages', '/v1/messages', '/stream/messages'))
        stream = bool(body.get('stream'))
        if stream:
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
            if anthropic and not self.path.startswith('/stream'):
                events = [{'type':'message_start','message':{'type':'message','id':'msg_dummy','role':'assistant','model':body['model'],'usage':{'input_tokens':6,'cache_read_input_tokens':5,'cache_creation_input_tokens':1,'output_tokens':0},'content':[], 'stop_reason':None}}, {'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':'PLAN'}}, {'type':'message_delta','delta':{'stop_reason':'end_turn'},'usage':{'output_tokens':3}}]
                data=''.join('event: %s\ndata: %s\n\n'%(e['type'],json.dumps(e)) for e in events)
            elif not self.path.startswith('/stream'):
                data = 'data: ' + json.dumps({'choices': [{'delta': {'content': 'PLAN'}}]}) + '\n\ndata: ' + json.dumps({'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 3}}) + '\n\ndata: [DONE]\n\n'
            else:
                data = 'data: ' + json.dumps({'choices': [{'delta': {'content': 'fallback'}}]}) + '\n\ndata: [DONE]\n\n'
            # Anthropic SSE already contains its message result; never append OpenAI [DONE] frames.
            self.wfile.write(data.encode('utf-8')); return
        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers()
        reply={'type':'message','id':'msg_dummy','role':'assistant','model':body['model'],'content':[{'type':'text','text':'{"ok":true}'}],'stop_reason':'end_turn','usage':{'input_tokens':9,'cache_read_input_tokens':2,'output_tokens':4}} if anthropic else {'model': body['model'], 'choices': [{'message': {'content': '{"ok":true}'}}], 'usage': {'prompt_tokens': 11, 'completion_tokens': 4}}
        self.wfile.write(json.dumps(reply).encode('utf-8'))

class Response(io.BytesIO):
    def __init__(self, data=b'', headers=None):
        super().__init__(data)
        self.headers = headers or {}
    def getcode(self): return int(self.headers.get('Status', '200').split()[0])
    def getheader(self, name, default=None): return self.headers.get(name, default)
    def info(self): return self.headers
    def geturl(self): return self.headers.get('url', 'https://api.lmuai.ai/')
    @property
    def status(self): return self.getcode()
    def read1(self, n=-1): return self.read(n)
    def __enter__(self):
        return self
    def __exit__(self, *args):
        self.close()

orig_load = ai.load_config
orig_ask = ai._ask_paid

# Run entitlement/account unit tests against a private db only.
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
    orig_file, orig_lock = d.DB_FILE, d._initialized
    old_conn = getattr(d._local, 'conn', None)
    if old_conn is not None: old_conn.close()
    d._local.conn = None; d.DB_FILE = os.path.join(td, 'private.db'); d._initialized = False
    d.init()
    try:
        orig_owner, orig_amount, orig_usage, orig_turns = b.is_owner, b.sponsor_amount, b.usage_of, b.chat_turns_today
        try:
            b.is_owner = lambda uid: False
            for amount, expected in ((0, False), (.01, False), (49.99, False), (50, False), (50.01, True)):
                b.sponsor_amount = lambda uid, v=amount: v
                check('赞助 %.2f 档位正确' % amount, b.unlock_for('u','gpt')[0] is expected)
                check('赞助 %.2f 的 DS 独立' % amount, b.unlock_for('u','deepseek')[0] is (amount > 0))
            b.sponsor_amount = orig_amount
            b.grant('u', 50, 'test'); check('grant 50 未解锁', not b.unlock_for('u','claude')[0])
            b.grant('u', .01, 'test'); check('累计超过 50 解锁', b.unlock_for('u','gpt')[0])
            b.sponsor_amount = lambda uid: 100
            b.usage_of = lambda uid: {'total_tokens':5000}
            check('付费 5000 额度用尽', not b.can_chat_provider('u','gpt')[0] and not b.can_chat_provider('u','claude')[0] and not b.can_chat_provider('u','deepseek')[0])
            check('用尽回退 GLM', b.pick_provider('u','gpt') == ('glm', '今天的 5000 tokens 已经用完了，明天自动恢复'))
            b.usage_of = lambda uid: {'total_tokens':0}
            b.chat_turns_today = lambda uid: 30
            check('付费 30 轮上限', not b.can_chat_provider('u','gpt')[0] and not b.can_chat_provider('u','deepseek')[0])
            b.is_owner = lambda uid: True; b.chat_turns_today = lambda uid: 99; b.usage_of = lambda uid: {'total_tokens':10000}
            check('站长不限', b.can_chat_provider('u','gpt')[0] and b.pick_provider('u','claude') == ('claude', None))
        finally:
            b.is_owner, b.sponsor_amount, b.usage_of, b.chat_turns_today = orig_owner, orig_amount, orig_usage, orig_turns
    finally:
        if d._local.conn: d._local.conn.close()
        d._local.conn = None; d.DB_FILE = orig_file; d._initialized = orig_lock

# Configuration/mock transport tests. All keys are obvious dummy values, no paid network calls.
try:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        old_cfg = ai.AI_CONFIG_FILE; ai.AI_CONFIG_FILE = os.path.join(td, 'cfg.json')
        def _bounded_fallback(url, payload, key, timeout, test_root='http://127.0.0.1:1'):
            if url.startswith('http://127.0.0.1:') or url == test_root+'/glm':
                Mock.calls.append({'path':'/glm'+url.split(':',3)[-1], 'auth': None, 'body': payload})
                return {'choices':[{'message':{'content':'fallback'}}], 'usage':{'prompt_tokens':1,'completion_tokens':1}}
            if url.startswith(('https://open.bigmodel.cn/', 'https://not-lmu.example/')) or url == test_root+'/glm':
                return {'choices':[{'message':{'content':'fallback'}}], 'usage':{'prompt_tokens':1,'completion_tokens':1}}
            return orig_post_json(url, payload, key, timeout)
        orig_post_json = ai._post_json
        orig_http = ai.urllib.request.urlopen
        def _loopback_http(req, timeout=None):
            if req.full_url.startswith('https://api.lmuai.ai/'):
                path = req.full_url.split('api.lmuai.ai', 1)[1]
                class MemoryRequest:
                    calls = Mock.calls
                    def __init__(self):
                        self.path = path; self.headers = dict(req.headers)
                        self.headers['Content-Length'] = str(len(req.data))
                        self.headers['Authorization'] = req.headers.get('Authorization', '')
                        self.headers['anthropic-version'] = req.headers.get('Anthropic-version', '')
                        self.rfile = io.BytesIO(req.data); self.wfile = io.BytesIO()
                    def send_response(self, code, msg=None): self.wfile.write(('STATUS %s\r\n' % code).encode())
                    def send_header(self, name, value): self.wfile.write(('%s: %s\r\n' % (name, value)).encode())
                    def end_headers(self): self.wfile.write(b'\r\n')
                    def log_message(self, *args): pass
                    def log_request(self, *args): pass
                    requestline = 'POST / HTTP/1.1'
                response = MemoryRequest(); Mock.do_POST(response)
                raw = response.wfile.getvalue(); head, _, body = raw.partition(b'\r\n\r\n')
                if not head.startswith(b'STATUS 200'):
                    raise urllib.error.HTTPError(req.full_url, int(head.split()[1]), 'mock', {}, io.BytesIO(body))
                return Response(body, {'url': req.full_url, 'Content-Type': 'text/event-stream' if b'text/event-stream' in head else 'application/json'})
            return orig_http(req, timeout)
        ai._post_json = _bounded_fallback
        ai.urllib.request.urlopen = _loopback_http
        try:
            ai.save_config({'api_key':'dummy-zhipu-format','relay_api_key':'dummy-relay-key','ds_api_key':'dummy-ds','claude_api_key':'dummy-claude-lmu','claude_model':'claude-sonnet-5-6','gpt_model':'gpt-6.2-sol','enabled':True,'default_provider':'glm'})
            base_cfg = orig_load()
            ai.load_config = lambda c=base_cfg: c
            ai._stream_deepseek = lambda *args, **kw: [('error','mock-disabled')]
            check('GLM、直连 DS、LMU Claude、GPT 可用，只显示四款指定模型', [(x['id'],x['available']) for x in ai.list_providers() if x['available']] == [('glm',True),('deepseek',True),('claude',True),('gpt',True)] and len(ai.list_providers())==4, [(x['id'],x['available']) for x in ai.list_providers()])
            check('密钥保存不回传', 'ai_api_key' not in json.dumps(ai.list_providers()))
            test_root = 'http://127.0.0.1:1'
            for pid, model in [('claude','claude-sonnet-5-6'),('gpt','gpt-6.2-sol')]:
                cfg=dict(base_cfg)
                cfg[pid+'_base_url'] = ai.DEFAULT_CONFIG[pid+'_base_url']; cfg['relay_base_url'] = ''
                ai.load_config = lambda c=cfg: c
                Mock.calls.clear(); ok,out,meta = ai.ask_msgs([{'role':'user','content':'test'}],provider=pid,retries=0)
                check('新供应商非流式 '+pid, ok and meta['provider']==pid and meta['usage']['prompt_tokens']==11 and meta['model']==model, (out, Mock.calls))
                k='claude_api_key' if pid=='claude' else 'relay_api_key'
                req = Mock.calls[0]; check('新供应商正确端点/Key/模型 '+pid, req['path']==('/v1/messages' if pid=='claude' else '/v1/chat/completions') and req['auth']==('Bearer dummy-claude-lmu' if pid=='claude' else 'Bearer dummy-relay-key') and req['body']['model']==model, req['path'])
                check('新供应商不带 DS 专属字段 '+pid, 'tools' not in req['body'] and 'reasoning_effort' not in req['body'])
                if pid=='claude' and meta: check('Claude原生角色与缓存计费', req['body']['messages']==[{'role':'user','content':'test'}] and meta['usage']['prompt_tokens']==11, req['body'])
                elif pid=='claude': check('Claude原生角色与缓存计费', False, (out, req['body']))
                cfg['api_key']=''; cfg[pid+'_base_url']='https://not-lmu.example/error'; Mock.calls.clear(); ai.load_config = lambda c=cfg:c; r=ai.ask_msgs([{'role':'user','content':'test'}],provider=pid,retries=0)
                check('无 GLM 后备不静默拒绝 '+pid, not r[0] and r[2] is None)
                check('无 GLM Key 时不请求 GLM '+pid, not any('glm' in x['path'] for x in Mock.calls), Mock.calls)
                cfg[pid+'_base_url']='https://not-lmu.example/error'; cfg['api_key']='dummy-glm-key'; cfg['base_url']=test_root+'/glm'; ai.load_config = lambda c=cfg:c; r=ai.ask_msgs([{'role':'user','content':'test'}],provider=pid,retries=0)
                check('有 GLM 后备可降级 '+pid, r[0] and r[2]['provider']=='glm' and r[2]['fallback_from']==pid, (r, Mock.calls))
                cfg[pid+'_base_url']=ai.DEFAULT_CONFIG[pid+'_base_url']; cfg['relay_base_url']=''; ai.load_config = lambda c=cfg:c; Mock.calls.clear()
                chunks=list(ai.ask_msgs_stream([{'role':'user','content':'test'}],provider=pid)); done=[x[1] for x in chunks if x[0]=='done'][-1]
                check('新供应商 SSE '+pid, done['provider']==pid and done['usage']['completion_tokens']==3 and not done['fallback'] and not any(x[0]=='error' for x in chunks))
                req=Mock.calls[0]; check('SSE 端点/Key/模型 '+pid, req['auth']==('Bearer dummy-claude-lmu' if pid=='claude' else 'Bearer dummy-relay-key') and req['body']['model']==model and not ('tools' in req['body'] or 'reasoning_effort' in req['body']))
                cfg[pid+'_base_url']='https://not-lmu.example/error'; Mock.calls.clear()
                chunks=list(ai.ask_msgs_stream([{'role':'user','content':'test'}],provider=pid)); done=[x[1] for x in chunks if x[0]=='done'][-1]
                check('非协议端点不请求或降级 '+pid, done.get('provider')=='glm' and done.get('fallback') and not Mock.calls, (chunks,Mock.calls))
                cfg[pid+'_base_url']=ai.DEFAULT_CONFIG[pid+'_base_url']; cfg['relay_base_url']=''; ai.load_config=lambda c=cfg:c
                orig_high, orig_low = ai.DEFAULT_CONFIG['claude_base_url'], ai.DEFAULT_CONFIG['gpt_base_url']
                try:
                    ai.DEFAULT_CONFIG['claude_base_url'] = 'https://api.lmuai.ai/v1/messages'
                    ai.DEFAULT_CONFIG['gpt_base_url'] = 'https://api.lmuai.ai/v1/chat/completions'
                    ai.save_config({'claude_model':'claude-opus-5-5-cc','gpt_model':'gpt-oss-120b',
                                    'api_key':'qa-free-glm','ds_api_key':'qa-direct-ds',
                                    'base_url':ai.DEFAULT_CONFIG['base_url'],
                                    'ds_base_url':'https://api.deepseek.com/v1/chat/completions',
                                    'claude_base_url':'https://www.token8341.com/v1/conversation',
                                    'gpt_base_url':'https://www.token8341.com/v1/responses'})
                    m=orig_load()
                finally:
                    ai.DEFAULT_CONFIG['claude_base_url'], ai.DEFAULT_CONFIG['gpt_base_url'] = orig_high, orig_low
            check('GPT 与 Claude 分别使用各自模型名', base_cfg['claude_model']!=base_cfg['gpt_model'] and base_cfg['gpt_model']=='gpt-6.2-sol')
        finally:
            ai.load_config=orig_load; ai.AI_CONFIG_FILE=old_cfg
            ai._post_json=orig_post_json; ai.urllib.request.urlopen=orig_http
finally:
    pass
# Migration checks against isolated cfg, including explicit alternate supported model.
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
    ai.load_config = orig_load
    old_cfg = ai.AI_CONFIG_FILE; ai.AI_CONFIG_FILE = os.path.join(td, 'cfg.json')
    try:
        ai.save_config({'claude_model':'claude-opus-5-5-cc','gpt_model':'gpt-oss-120b',
                        'api_key':'qa-free-glm','ds_api_key':'qa-direct-ds',
                        'base_url':ai.DEFAULT_CONFIG['base_url'],
                        'ds_base_url':'https://api.deepseek.com/v1/chat/completions',
                        'claude_base_url':'https://api.lmuai.ai/v1',
                        'gpt_base_url':'https://api.lmuai.ai/v1/responses'})
        ai.load_config = orig_load
        m=ai.load_config()
        check('旧默认迁移到可用别名', m['claude_model']=='claude-sonnet-5-6' and m['gpt_model']=='gpt-6.2-sol', (m['claude_model'],m['gpt_model']))
        actual_urls = [m['claude_base_url'], m['gpt_base_url'], m['relay_base_url'], m['base_url'], m['ds_base_url'], m['ds_api_key']]
        expected_urls = [ai.DEFAULT_CONFIG['claude_base_url'], 'https://api.lmuai.ai/v1/chat/completions', 'https://api.lmuai.ai/v1/models', ai.DEFAULT_CONFIG['base_url'], 'https://api.deepseek.com/v1/chat/completions', 'qa-direct-ds']
        check('旧付费地址迁移 LMU，GLM/DS 直连不变', actual_urls == expected_urls, (actual_urls, expected_urls))
        ai.save_config({'claude_model':'claude-opus-5-4','gpt_model':'gpt-5.5'})
        m=ai.load_config(); check('自定义及可选模型不被覆盖', m['claude_model']=='claude-opus-5-4' and m['gpt_model']=='gpt-5.5')
        m=ai.load_config(); check('默认模型正确', ai.DEFAULT_CONFIG['claude_model']=='claude-sonnet-5-6' and ai.DEFAULT_CONFIG['gpt_model']=='gpt-6.2-sol')
    finally: ai.AI_CONFIG_FILE=old_cfg
    try:
        ai.save_config({'claude_base_url':'https://api.lmuai.ai/v1'})
        check('非协议地址归一化，不另连网关', ai.load_config()['claude_base_url']=='https://api.lmuai.ai/v1/messages')
        ai.save_config({'claude_base_url':'https://custom.example/v1/chat/completions'})
        check('其他地址不被悄悄改写', ai.load_config()['claude_base_url']=='https://custom.example/v1/chat/completions')
    finally: ai.AI_CONFIG_FILE=old_cfg
# Only a fake credential against the real LMU endpoint checks rejection. Never read production keys.
import types
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
    old_cfg = ai.AI_CONFIG_FILE
    orig_ready, orig_paid, orig_mask = ai.is_configured, ai._ask_paid, ai.mask_key
    orig_list = ai.list_providers
    import accounts, serve
    old_serv = [(serve, k) for k in ('UPLOAD_DIR', 'VIDEO_DIR', 'ADMINS_FILE') if hasattr(serve, k)]
    ai.AI_CONFIG_FILE = os.path.join(td, 'cfg.json')
    try:
        import inspect
        assert 'extra_premium_enabled' in inspect.getsource(ai.save_config)
        ai.save_config(dict(ai.DEFAULT_CONFIG, api_key='qa-glm-free', ds_api_key='qa-ds-direct',
                            relay_api_key='qa-gpt-only', claude_api_key='qa-claude-only'))
        cfg = ai.load_config()
        orig_paid_config, orig_ask = ai.paid_provider_config, ai._ask_paid
        pcfgs = {}
        def mock_paid(c, p, m, key, retries, max_tokens, temp, web_search=False):
            pcfgs[p] = key
            return p == 'claude', 'OK' if p == 'claude' else 'error', {'model': p + '-dummy'}
        class App:
            def _require_admin(self): return {'role':'owner'}
            def _err(self, msg, code=400): return code, {'error': msg}, None
            def _ok(self, **kw): return 200, kw, None
        ai._ask_paid = mock_paid
        ai.paid_provider_config = lambda c,p: dict(orig_paid_config(c,p) or {'model':'unused','key':'','url':''}, model=p+'-dummy')
        code, r, _ = serve.h_POST_api_admin_ai_test(App(), {'q':{}, 'body':{'provider':'gpt'}})
        check('单线路测试失败拒绝且不把 Claude Key 发给 GPT', code==502 and 'error' in r and pcfgs=={'gpt':'qa-gpt-only'}, (code, pcfgs))
        ai._ask_paid = lambda *a, **k: (False, 'HTTP 401 无效', None)
        original_unknown = orig_ask
        code, r, _ = serve.h_POST_api_admin_ai_test(App(), {'q':{}, 'body':{'provider':'claude'}})
        check('Claude 测试失败不借 GLM 或 GPT', code==502 and 'error' in r, r)
        for who, is_lmu in [('glm',True),('deepseek',True),('claude',True),('gpt',True)]:
            ai.load_config = lambda: cfg
            ai.is_configured = lambda target: target != 'gpt'
            code, r, _ = serve.h_POST_api_admin_ai_test(App(), {'q':{}, 'body':{'provider':who}})
            if who == 'gpt': check('GPT无 Key是配置未就绪，不冒用Claude Key', code==502 and 'error' in r,r)
        got = orig_load.__globals__['_file_defaults']()
        for who, key, field in [('glm', 'qa-glm-free','api_key'),('deepseek','qa-ds-direct','ds_api_key'),('claude','qa-claude-only','claude_api_key'),('gpt','qa-gpt-only','relay_api_key')]:
            check('保存后的各自配置隔离 '+who, got.get(field)==key, who)
        ai.is_configured, ai._ask_paid, ai.paid_provider_config = orig_ready, original_unknown, orig_paid_config
        ai.load_config = orig_load
        sent = []
        orig_post = ai._post_json
        ai._post_json = lambda *a, **k: sent.append(True)
        try:
            code, r, _ = ai.ask_msgs([{'role':'user','content':'test'}], provider='kimi-k3', retries=0)
        finally:
            ai._post_json = orig_post
        check('未知后端拒绝且不请求或静默切 GLM', not code and r and ('后端' in r or '未启用' in r) and not sent, (code,r,sent))
        ai.save_config(dict(ai.DEFAULT_CONFIG, relay_base_url='', relay_api_key='qa-gpt-only'))
        ai.load_config = orig_load
        check('有 GPT Key、未启候选仍禁用', orig_ready('kimi-k3') is False and orig_ready('fakeprovider') is False)
        ai.save_config(dict(ai.DEFAULT_CONFIG, ai_api_key='qa-old-generic-only'))
        ai.load_config = orig_load
        check('旧通用Key不混入或显示为LMU Claude/GPT', len(ai.list_providers())==4 and [p['id'] for p in ai.list_providers() if p['available']]==[] and [p['id'] for p in ai.list_providers()][:4]==['glm','deepseek','claude','gpt'] and not ai.is_configured('claude') and not ai.is_configured('gpt'), [(p['id'],p['available']) for p in ai.list_providers()])
        local = dict(cfg, extra_premium_enabled=True, relay_api_key='qa-gpt-only', claude_api_key='qa-claude-only', relay_base_url='')
        ai.save_config(local)
        ai.load_config = orig_load
        check('名单外模型不能因历史标记或 GPT Key 绕过', not orig_ready('kimi-k3') and all(x['id'] in {'glm','deepseek','claude','gpt'} for x in orig_list()))
        ai.load_config = lambda: local
        ok, err, _ = orig_ask(local, 'kimi-k3', [{'role':'user','content':'hi'}], 'qa-gpt-only', 0, 16, 0.2)
        check('未知后端绝不发 GPT 线路', not ok and '未知' in str(err), err)
        ai.load_config = orig_load
        # Prove real transport rejects bad key, with real key never loaded or logged.
        ai.save_config(dict(ai.DEFAULT_CONFIG, enabled=True, api_key='qa-free-only', claude_api_key='qa-this-is-not-a-valid-LMU-key'))
        try:
            ok, err, meta = orig_ask(ai.load_config(), 'claude', [{'role':'user','content':'hi'}], 'qa-this-is-not-a-valid-LMU-key', 0, 16, 0.2)
            check('错误 LMU Key 得到明确错误', not ok and meta is None and 'qa-this-is-not-a-valid-LMU-key' not in str(err), err)
        except Exception as e:
            check('错误 LMU Key 不会抛未处理异常', False)
    finally:
        ai.AI_CONFIG_FILE = old_cfg
        ai.load_config  = orig_load
        ai.is_configured, ai._ask_paid, ai.paid_provider_config = orig_ready, orig_ask, orig_paid_config
        for mod, key in old_serv:
            setattr(mod, key, globals().get('old_' + key))
        if hasattr(ai, 'mask_key') and ai.mask_key is not orig_mask: ai.mask_key = orig_mask
print('FAILED:', len(FAILS))
sys.exit(bool(FAILS))
