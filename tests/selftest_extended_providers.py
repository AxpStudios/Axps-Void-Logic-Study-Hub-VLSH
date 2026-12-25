# -*- coding: utf-8 -*-
"""Claude / GPT sponsorship, provider transport, retries and accounting (no paid calls)."""
import http.server
import json
import os
import pathlib
import sys
import tempfile
import threading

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
        self.__class__.calls.append({'path': self.path, 'auth': self.headers.get('Authorization'), 'body': body})
        if self.path.startswith('/error'):
            self.send_response(402); self.end_headers(); return
        if self.path.startswith('/500'):
            self.send_response(500); self.end_headers(); return
        if body.get('stream'):
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
            if self.path.startswith('/stream'):
                data = 'data: ' + json.dumps({'choices': [{'delta': {'content': 'PLAN'}}]}) + '\n\ndata: ' + json.dumps({'choices': [], 'usage': {'prompt_tokens': 12, 'completion_tokens': 3}}) + '\n\ndata: [DONE]\n\n'
            else:
                data = 'data: ' + json.dumps({'choices': [{'delta': {'content': 'fallback'}}]}) + '\n\ndata: [DONE]\n\n'
            self.wfile.write(data.encode('utf-8')); return
        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers()
        self.wfile.write(json.dumps({'model': body['model'], 'choices': [{'message': {'content': '{"ok":true}'}}], 'usage': {'prompt_tokens': 11, 'completion_tokens': 4}}).encode('utf-8'))

srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Mock)
threading.Thread(target=srv.serve_forever, daemon=True).start()
root = 'http://127.0.0.1:%d' % srv.server_port
orig_load = ai.load_config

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
        try:
            ai.save_config({'api_key':'dummy-zhipu-format','ai_api_key':'dummy-relay-key','ds_api_key':'dummy-ds','claude_model':'claude-opus-5-5','gpt_model':'gpt-6-astra','enabled':True,'default_provider':'glm'})
            base_cfg = ai.load_config()
            check('真实可选四档，其他七项显示待开通', [(x['id'],x['available']) for x in ai.list_providers() if x['available']] == [('glm',True),('deepseek',True),('claude',True),('gpt',True)] and len(ai.list_providers())==11)
            check('密钥保存不回传', 'ai_api_key' not in json.dumps(ai.list_providers()))
            for pid, model in [('claude','claude-opus-5-5'),('gpt','gpt-6-astra')]:
                cfg=dict(base_cfg)
                cfg[pid+'_base_url'] = root+'/v1/chat/completions'
                ai.load_config = lambda c=cfg: c
                Mock.calls.clear(); ok,out,meta = ai.ask_msgs([{'role':'user','content':'test'}],provider=pid,retries=0)
                check('新供应商非流式 '+pid, ok and meta['provider']==pid and meta['usage']['prompt_tokens']==11 and meta['model']==model)
                req = Mock.calls[0]; check('新供应商正确端点/Key/模型 '+pid, req['path']=='/v1/chat/completions' and req['auth']=='Bearer dummy-relay-key' and req['body']['model']==model)
                check('新供应商不带 DS 专属字段 '+pid, 'tools' not in req['body'] and 'reasoning_effort' not in req['body'])
                cfg['api_key']=''; ai.load_config = lambda c=cfg:c; r=ai.ask_msgs([{'role':'user','content':'test'}],provider=pid,retries=0)
                check('无 GLM 后备不静默拒绝 '+pid, not r[0] and r[2] is None)
                cfg[pid+'_base_url']=root+'/error'; cfg['api_key']='dummy-glm-key'; cfg['base_url']=root+'/glm'; ai.load_config = lambda c=cfg:c; r=ai.ask_msgs([{'role':'user','content':'test'}],provider=pid,retries=0)
                check('有 GLM 后备可降级 '+pid, r[0] and r[2]['provider']=='glm' and r[2]['fallback_from']==pid, (r, Mock.calls))
                cfg[pid+'_base_url']=root+'/stream'; ai.load_config = lambda c=cfg:c; Mock.calls.clear()
                chunks=list(ai.ask_msgs_stream([{'role':'user','content':'test'}],provider=pid)); done=[x[1] for x in chunks if x[0]=='done'][-1]
                check('新供应商 SSE '+pid, done['provider']==pid and done['usage']['completion_tokens']==3 and not done['fallback'] and not any(x[0]=='error' for x in chunks))
                req=Mock.calls[0]; check('SSE 端点/Key/模型 '+pid, req['auth']=='Bearer dummy-relay-key' and req['body']['model']==model and not ('tools' in req['body'] or 'reasoning_effort' in req['body']))
                cfg[pid+'_base_url']=root+'/error'
                chunks=list(ai.ask_msgs_stream([{'role':'user','content':'test'}],provider=pid)); done=[x[1] for x in chunks if x[0]=='done'][-1]
                check('SSE 降级 GLM '+pid, done['provider']=='glm' and done['fallback'] and any(x[0]=='text' and x[1]=='fallback' for x in chunks), chunks)
                cfg[pid+'_base_url']=root+'/500'; ai.load_config=lambda c=cfg:c; Mock.calls.clear(); start=__import__('time').time(); r=ai.ask_msgs([{'role':'user','content':'test'}],provider=pid,retries=1)
                check('5xx 最大重试两次 '+pid, sum(c['path']=='/500' for c in Mock.calls)==2 and __import__('time').time()-start>=1 and r[0] and r[2]['provider']=='glm', (Mock.calls, r))
                cfg[pid+'_base_url']=root+'/v1/chat/completions'; ai.load_config=lambda c=cfg:c
            check('GPT 与 Claude 分别使用各自模型名', base_cfg['claude_model']!=base_cfg['gpt_model'] and base_cfg['gpt_model']=='gpt-6-astra')
        finally:
            ai.load_config=orig_load; ai.AI_CONFIG_FILE=old_cfg
finally:
    srv.shutdown(); srv.server_close()
# Migration checks against isolated cfg, including explicit alternate supported model.
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
    old_cfg = ai.AI_CONFIG_FILE; ai.AI_CONFIG_FILE = os.path.join(td, 'cfg.json')
    try:
        ai.save_config({'claude_model':'claude-opus-5-5-cc','gpt_model':'gpt-oss-120b'})
        m=ai.load_config(); check('旧默认迁移到可用别名', m['claude_model']=='claude-opus-5-5' and m['gpt_model']=='gpt-6-astra', (m['claude_model'],m['gpt_model']))
        ai.save_config({'claude_model':'claude-opus-5-4','gpt_model':'gpt-5.5'})
        m=ai.load_config(); check('自定义及可选模型不被覆盖', m['claude_model']=='claude-opus-5-4' and m['gpt_model']=='gpt-5.5')
        m=ai.load_config(); check('默认模型正确', ai.DEFAULT_CONFIG['claude_model']=='claude-opus-5-5' and ai.DEFAULT_CONFIG['gpt_model']=='gpt-6-astra')
    finally: ai.AI_CONFIG_FILE=old_cfg
print('FAILED:', len(FAILS))
sys.exit(bool(FAILS))
