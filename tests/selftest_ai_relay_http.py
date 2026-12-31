# -*- coding: utf-8 -*-
"""Offline HTTP contract checks for the VLSH API extension.
Only ephemeral loopback listeners and a temporary database are used.
"""
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

assert os.environ.get('ASS_TEST_MODE') == '1'
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ai_relay as relay
import ai_summary as ai
import db
import serve
import accounts


class RelayHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='t_ai_relay_http_')
        cls.saved = {name: getattr(mod, name) for mod, name in (
            (db, 'DATA_DIR'), (db, 'DB_FILE'), (ai, 'load_config'), (ai, '_stream_openai'),
            (serve.Handler, '_user'), (accounts, 'USERS_FILE'), (accounts, 'ADMINS_FILE'),
            (accounts, 'DATA_ROOT'), (accounts, 'DATA_DIR'))}
        db.DATA_DIR, db.DB_FILE = cls.tmp.name, str(Path(cls.tmp.name) / 'forum.db')
        accounts.DATA_ROOT = cls.tmp.name
        accounts.DATA_DIR = str(Path(cls.tmp.name) / 'data')
        accounts.USERS_FILE = str(Path(cls.tmp.name) / 'data' / 'users.json')
        accounts.ADMINS_FILE = str(Path(cls.tmp.name) / 'admins.json')
        connection = getattr(db._local, 'conn', None)
        if connection:
            connection.close()
            delattr(db._local, 'conn')
        db._initialized = False
        db.init()
        cls.uid = 'u_qa_relay_api_only'
        cls.token = relay.owner_key(cls.uid, 'QA')['key']
        cls.kid = relay.resolve(cls.token)['id']
        c = db._connect()
        c.execute('INSERT OR REPLACE INTO sponsors(uid,total_yuan,created_at,updated_at) VALUES (?,?,?,?)', (cls.uid, 1, 1, 1))
        relay.account(cls.uid)
        cls.calls = []
        cls.mode = 'ok'
        cls.upstream = http.server.ThreadingHTTPServer(('127.0.0.1', 0), cls.make_upstream())
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()
        url = 'http://127.0.0.1:%d/chat/completions' % cls.upstream.server_address[1]
        # Mock usage must be large enough to price at the exact quoted tier.
        config = dict(ai.DEFAULT_CONFIG, enabled=True, api_key='qa-key', ds_api_key='qa-key',
                      base_url=url, ds_base_url=url)
        # This mock keeps the configuration source only in this class's patch.
        ai.load_config = lambda: config
        # Exercise the real HTTP/SSE parser against the local mock; only
        # the endpoint is constrained to loopback.
        cls.stream_original = ai._stream_openai
        def mock_stream(url, model, key, messages, max_tokens, temperature, timeout, **kw):
            if not url.startswith('http://127.0.0.1:'):
                raise RuntimeError('mock test attempted an external upstream')
            return cls.stream_original(url, model, key, messages, max_tokens, temperature, timeout, **kw)
        ai._stream_openai = mock_stream
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), serve.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = 'http://127.0.0.1:%d' % cls.server.server_address[1]
        serve.Handler._user = lambda self: ({'id': cls.uid, 'name': 'qa_api_only'}
            if self.headers.get('Authorization', '').strip() == 'Bearer qa-session-only' else None)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.upstream.shutdown()
        cls.upstream.server_close()
        # Let HTTP worker threads finish their final connection cleanup before DB teardown.
        # Python 3.14 socketserver joins workers; older versions have no join.
        for server in (cls.server, cls.upstream):
            if hasattr(server, 'block_on_close'):
                server.block_on_close = True
        import gc
        gc.collect()
        if hasattr(db._local, 'conn'):
            db._local.conn.close()
            delattr(db._local, 'conn')
        for (mod, name), value in zip(((db, 'DATA_DIR'), (db, 'DB_FILE'), (ai, 'load_config'),
                                      (ai, '_stream_openai'), (serve.Handler, '_user'), (accounts, 'USERS_FILE'),
                                      (accounts, 'ADMINS_FILE'), (accounts, 'DATA_ROOT'), (accounts, 'DATA_DIR')), cls.saved.values()):
            setattr(mod, name, value)
        db._initialized = False
        cls.tmp.cleanup()

    @classmethod
    def make_upstream(cls):
        class Upstream(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                length = int(self.headers.get('content-length', '0'))
                req = json.loads(self.rfile.read(length))
                cls.calls.append((self.path, req.get('model'), req.get('reasoning_effort'), self.headers.get('authorization')))
                if cls.mode == '429':
                    self.send_response(429)
                    self.end_headers()
                    return
                if self.path != '/chat/completions':
                    self.send_error(404)
                    return
                if not req.get('stream'):
                    raw = json.dumps({'choices': [{'message': {'content': 'first second'}}],
                                      'usage': {'prompt_tokens': 100000, 'completion_tokens': 100000}}).encode()
                    self.send_response(200); self.send_header('content-type','application/json'); self.send_header('content-length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
                    return
                events = [{'choices':[{'delta':{'content':'first'},'finish_reason':None}]}]
                if cls.mode == 'ok':
                    events.append({'choices':[{'delta':{'content':' second'},'finish_reason':'stop'}],
                                   'usage':{'prompt_tokens':100000,'completion_tokens':100000}})
                elif cls.mode == 'truncated':
                    pass
                elif cls.mode == 'error':
                    events.append({'error':{'message':'upstream mock error'}})
                elif cls.mode == 'usage':
                    events.append({'choices':[{'delta':{},'finish_reason':'stop'}]})
                    events.append({'choices':[],'usage':{'prompt_tokens':100000,'completion_tokens':100000}})
                self.send_response(200); self.send_header('content-type', 'text/event-stream')
                self.send_header('connection', 'close'); self.end_headers()
                for obj in events:
                    self.wfile.write(('data: ' + json.dumps(obj) + '\n\n').encode()); self.wfile.flush()
                self.wfile.write(b'data: [DONE]\n\n'); self.wfile.flush()
                self.close_connection = True
            def do_GET(self):
                raw = b'{"data":[{"id":"glm-4.7-flash"},{"id":"deepseek-flash"},{"id":"claude-vlsh-glm"},{"id":"claude-vlsh-deepseek"}]}'
                self.send_response(200); self.send_header('content-type','application/json'); self.send_header('content-length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
        return Upstream

    @classmethod
    def stream(cls, url, model, key, messages, max_tokens, temperature, timeout, reasoning_effort=None, web_search=False, usage_out=None):
        req = urllib.request.Request(url, data=json.dumps({'model':model,'messages':messages,'max_tokens':max_tokens,'stream':True,'reasoning_effort':reasoning_effort,'temperature':temperature}).encode(), headers={'content-type':'application/json','authorization':'Bearer '+key})
        try:
            res = urllib.request.urlopen(req, timeout=3)
        except urllib.error.HTTPError as error:
            yield 'error', '上游模拟失败'
            return
        try:
            for raw in res:
                s=raw.decode().strip()
                if s.startswith('data: ') and s != 'data: [DONE]':
                    obj=json.loads(s[6:])
                    if 'error' in obj:
                        yield 'error', '上游模拟失败'
                        return
                    u=obj.get('usage') or {}; c=(obj.get('choices') or [{}])[0]
                    d=u.get('completion_tokens'); p=u.get('prompt_tokens')
                    if isinstance(d,int) and u and usage_out is not None:
                        usage_out.pop('_text_len', None); usage_out.update(prompt_tokens=p,completion_tokens=d)
                    text=(c.get('delta') or {}).get('content')
                    if text:
                        if usage_out is not None: usage_out['has_text']=True
                        yield 'text', text
                    if c.get('finish_reason') and usage_out is not None:
                        usage_out['finish_reason']=c['finish_reason']
                if s == 'data: [DONE]':
                    break
        finally:
            res.close()

    def tearDown(self):
        type(self).mode = 'ok'
        type(self).calls.clear()

    def request(self, path, body=None, token=None, headers=None, bearer=None):
        header = {'content-type':'application/json'}
        if path.startswith('/api/'):
            header['authorization'] = 'Bearer ' + (bearer if bearer is not None else 'qa-session-only')
        elif path.startswith('/v1/messages'):
            header['x-api-key'] = self.token if token is None else token
        else:
            header['authorization'] = 'Bearer ' + (self.token if token is None else token)
        header.update(headers or {})
        req = urllib.request.Request(self.base + path, data=(json.dumps(body).encode() if body is not None else None), headers=header, method='POST' if body is not None else 'GET')
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, res.headers.get_content_type(), res.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get_content_type(), exc.read().decode()

    def balance(self):
        return relay._balance(db._connect(), self.uid)

    def wire(self, model, stream=False):
        c = db._connect()
        c.execute('UPDATE ai_api_reservations SET status=\'released\' WHERE uid=?', (self.uid,))
        # Test-only: each case gets a fresh opening balance and no prior holds.
        c.execute("UPDATE ai_api_wallet_events SET amount=0 WHERE uid=?", (self.uid,))
        c.execute("UPDATE ai_api_wallet_events SET amount=1000000 WHERE uid=? AND ref='source:u_qa_relay_api_only'", (self.uid,))
        body = {'model':model,'messages':[{'role':'user','content':'hi'}],'max_tokens':32}
        if stream: body.update(stream=True, stream_options={'include_usage':True})
        return body

    def test_owner_wallet_stays_unlimited_with_zero_balance(self):
        from unittest.mock import patch
        payload = self.wire('deepseek-flash')
        accounts._save(accounts.ADMINS_FILE, {})
        accounts._save(accounts.USERS_FILE, {})
        db._connect().execute("UPDATE sponsors SET total_yuan=0 WHERE uid=?", (self.uid,))
        db._connect().execute("UPDATE ai_api_wallet_events SET amount=0 WHERE uid=?", (self.uid,))
        self.assertEqual(self.request('/v1/chat/completions', payload)[0], 402)
        accounts._save(accounts.USERS_FILE, {self.uid: {'id': self.uid, 'name': 't_relay_owner', 'hash': 'x', 'salt': 'x'}})
        accounts._save(accounts.ADMINS_FILE, {'owner': 't_relay_owner'})
        before = self.balance()
        code = self.request('/v1/chat/completions', payload)[0]
        self.assertEqual(code, 200)
        self.assertEqual(before - self.balance(), 24000)
        self.assertEqual(relay.history(self.uid)[0]['cost'], 24000)
        self.assertEqual(relay.account(self.uid)['wallet']['available'], 'unlimited')
        # An admin or sponsor with a same-named account must not inherit it.
        accounts._save(accounts.ADMINS_FILE, {'names': ['t_relay_owner']})
        accounts._save(accounts.USERS_FILE, {self.uid: {'id': self.uid, 'name': 't_relay_owner', 'hash': 'x', 'salt': 'x'}})
        db._connect().execute('UPDATE sponsors SET total_yuan=0 WHERE uid=?', (self.uid,))
        db._connect().execute('UPDATE ai_api_wallet_events SET amount=0 WHERE uid=?', (self.uid,))
        # Ensure the ordinary account has no reserved/held funds after the
        # earlier owner call, then verify a zero-credit non-owner is refused.
        db._connect().execute('UPDATE ai_api_wallet_events SET amount=0 WHERE uid=?', (self.uid,))
        with patch.object(accounts, 'role_of', return_value='admin'), patch.object(accounts, 'admins', return_value=['t_relay_owner']):
            self.assertFalse(relay._unlimited(self.uid))
            self.assertEqual(self.request('/v1/chat/completions', payload)[0], 402, 'balance=%s unlimited=%s' % (self.balance(), relay.account(self.uid)['wallet']['unlimited']))

    def test_unauthenticated_and_key_ownership(self):
        self.assertEqual(self.request('/api/me/ai-api', bearer='not-a-browser-session', headers={'authorization': 'Bearer not-a-browser-session'})[0], 401)
        self.assertEqual(self.request('/api/me/ai-api')[0], 200)
        self.assertEqual(self.request('/v1/models', headers={'authorization':'Bearer vls-'+self.token})[0], 401)
        self.assertEqual(self.request('/v1/models', token='vls-not-issued')[0], 401)
        self.assertEqual(self.request('/v1/models', token='') [0], 401)

    def test_models_publish_the_deepseek_display_name(self):
        code, _, raw = self.request('/v1/models', headers={'x-api-key': self.token})
        self.assertEqual(code, 200)
        self.assertEqual([m['id'] for m in json.loads(raw)['data']], ['glm-4.7-flash', 'DeepSeek-V4.1-Flash'])

    def test_both_protocols_and_nonstream_exact_ledger(self):
        for protocol, path, model in (('openai','/v1/chat/completions','glm-4.7-flash'),('anthropic','/v1/messages','DeepSeek-V4.1-Flash')):
            with self.subTest(protocol=protocol):
                payload = self.wire(model)
                before = self.balance(); code, ct, raw = self.request(path,payload,headers={'anthropic-version':'2023-06-01'} if protocol=='anthropic' else None)
                self.assertEqual((code,ct), (200,'application/json'), raw)
                d=json.loads(raw); self.assertTrue('first second' in (' '.join(x.get('text','') for x in d.get('content',[])) if protocol=='anthropic' else d['choices'][0]['message']['content']))
                if protocol == 'anthropic': self.assertEqual(d['model'], 'DeepSeek-V4.1-Flash')
                self.assertEqual(len(self.calls), 1); self.assertEqual(self.calls[0][1], 'glm-4.7-flash' if protocol == 'openai' else 'deepseek-flash')
                self.assertEqual(self.calls[0][2], None if protocol == 'openai' else 'none')
                delta=before-self.balance(); self.assertGreater(delta, 0)
                self.assertEqual(delta, relay.history(self.uid)[0]['cost'])
            self.calls.clear()
        # DeepSeek must be billed to this sponsor wallet independently of GLM.
        # With a bounding hold smaller than the actual amount, the ledger is
        # still debited correctly and each new call checks the remaining funds.
        payload = self.wire('deepseek-flash')
        for _ in range(3):
            code = self.request('/v1/chat/completions', payload)[0]
            self.assertEqual(code, 200, 'balance: %s' % self.balance())
        self.assertEqual(self.balance(), 1000000 - 3 * 24000)

    def test_both_protocols_stream_and_usage(self):
        for protocol,path in (('openai','/v1/chat/completions'),('anthropic','/v1/messages')):
            with self.subTest(protocol=protocol):
                payload = self.wire('glm-4.7-flash',True)
                before=self.balance(); code,ct,raw=self.request(path,payload,headers={'anthropic-version':'2023-06-01'} if protocol=='anthropic' else None)
                self.assertEqual((code,ct),(200,'text/event-stream'),raw)
                if protocol=='openai':
                    events=[json.loads(x[6:]) for x in raw.splitlines() if x.startswith('data: {')]
                    text=''.join(x.get('delta',{}).get('content','') for obj in events for x in obj.get('choices',[]))
                    self.assertEqual(text,'first second'); self.assertTrue(any(x.get('finish_reason') == 'stop' for obj in events for x in obj.get('choices',[])),raw)
                else:
                    self.assertIn('event: message_stop',raw); self.assertIn('"input_tokens": 100000',raw); self.assertIn('"output_tokens": 100000',raw)
                self.assertEqual(len(self.calls),1); self.assertEqual(self.calls[0][1],'glm-4.7-flash'); self.assertGreater(before-self.balance(),0)
            self.calls.clear()

    def test_empty_and_truncated_upstream_reply_do_not_charge(self):
        for kind, streaming in (('truncated', True), ('429', False)):
            with self.subTest(kind=kind):
                type(self).mode=kind; payload=self.wire('glm-4.7-flash',streaming)
                before=self.balance(); code,ct,raw=self.request('/v1/chat/completions',payload)
                self.assertEqual(code,200 if streaming else 502,raw)
                if streaming: self.assertIn('error',raw); self.assertNotIn('[DONE]',raw)
                self.assertEqual(before,self.balance())

    def test_stream_usage_comes_from_upstream_response(self):
        # This fixture emits a completion plus usage in the final choice-bearing
        # chunk. A standalone usage-only chunk is not required by this contract.
        payload=self.wire('glm-4.7-flash',True)
        code,_,raw=self.request('/v1/chat/completions',payload)
        self.assertEqual(code,200,raw)
        self.assertEqual(relay.history(self.uid)[0]['inputTokens'],100000)
        self.assertEqual(relay.history(self.uid)[0]['outputTokens'],100000)


if __name__ == '__main__':
    unittest.main(verbosity=2)
