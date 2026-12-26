# -*- coding: utf-8 -*-
"""VLSH’s four selected models: defaults, adapters and explicit admin validation."""
import os, sys, json, io, tempfile, pathlib, urllib.error, types
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import ai_summary as ai
fails = []
def check(name, ok, more=''):
    print(('PASS ' if ok else 'FAIL ') + name + ((' '+str(more)[:1200]) if not ok else ''))
    if not ok: fails.append(name)

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
    old_cfg = ai.AI_CONFIG_FILE
    ai.AI_CONFIG_FILE = os.path.join(td, 'cfg.json')
    orig_post = ai._post_json
    orig_open, orig_req_open = urllib.request.urlopen, urllib.request.Request
    old_urllib_proxy = ai.urllib
    orig_rand = getattr(ai, 'relay_error_reason', None)
    calls = []
    try:
        expected = {'glm':'glm-4.7-flash','deepseek':'deepseek-flash','claude':'claude-sonnet-5-6','gpt':'gpt-6.2-sol'}
        ai.save_config({'enabled':True,'models':['glm-4-flash','glm-4.7-flash'],'claude_model':'claude-opus-5-5','gpt_model':'gpt-6.3-astra','api_key':'fake-glm','ds_api_key':'fake-ds','claude_api_key':'fake-claude','relay_api_key':'fake-gpt'})
        cfg = ai.load_config()
        check('旧默认模型升级，Key 留存',all(cfg[k] == v for k,v in {'models':['glm-4.7-flash'],'ds_model':'deepseek-flash','claude_model':'claude-sonnet-5-6','gpt_model':'gpt-6.2-sol'}.items()) and all(cfg.get(k)==v for k,v in {'api_key':'fake-glm','ds_api_key':'fake-ds','claude_api_key':'fake-claude','relay_api_key':'fake-gpt'}.items()), [(k,len(cfg.get(k,''))) for k in ('api_key','ds_api_key','claude_api_key','relay_api_key')])
        ai.save_config(dict(cfg,claude_base_url='https://api.lmuai.ai/v1/messages'));cfg=ai.load_config()
        check('四模型，不给名单外模型误报可用',[(p['id'],p['name'],p['model']) for p in ai.list_providers()] == [('glm','GLM-4.7-Flash','glm-4.7-flash'),('deepseek','DeepSeek V4.1-Flash','deepseek-flash'),('claude','Claude Sonnet 5.6','claude-sonnet-5-6'),('gpt','GPT-6.2 Sol','gpt-6.2-sol')] and all(not ai.is_configured(p) for p in ('kimi-k3','fakeprovider')))
        def reply(url, payload, key, timeout):
            calls.append((url,payload,key))
            if payload.get('stream'):
                if 'messages' in url:
                    ev=[{'type':'message_start','message':{'type':'message','model':payload['model'],'content':[],'usage':{'input_tokens':3,'output_tokens':0}}},{'type':'content_block_delta','delta':{'type':'text_delta','text':'OK'}},{'type':'message_delta','usage':{'output_tokens':1}},{'type':'message_stop'}]
                    return io.BytesIO(b''.join(('data: '+json.dumps(v)+'\n\n').encode() for v in ev))
                # Reasoning backends may report an empty visible delta and usage only on this turn.
                reasoning = payload['model'] == 'glm-4.7-flash' and payload.get('max_tokens', 0) > 700
                first = {'delta': {'content': '' if reasoning else 'OK', 'reasoning_content': '思考完毕' if reasoning else ''}, 'finish_reason': 'stop' if reasoning else None}
                return io.BytesIO(b'data: '+json.dumps({'model':payload['model'],'choices':[first],'usage':{'prompt_tokens':3,'completion_tokens':1}}).encode()+b'\n\ndata: [DONE]\n\n')
            if 'messages' in url: return {'type':'message','model':payload['model'],'content':[{'type':'text','text':'OK'}],'usage':{'input_tokens':3,'output_tokens':1}}
            reasoning = payload['model'] == 'glm-4.7-flash' and payload.get('max_tokens', 0) >= 1500
            return {'model':payload['model'],'choices':[{'message':{'content':'OK' if not reasoning else '','reasoning_content':'思考完毕' if reasoning else ''},'finish_reason':'stop'}],'usage':{'prompt_tokens':3,'completion_tokens':1}}
        def fake(url,payload,key,timeout):
            result = reply(url,payload,key,timeout)
            return json.loads(result.read()) if payload.get('stream') and isinstance(result, io.BytesIO) else result
        class R(io.BytesIO):
            def geturl(self): return self.url
            def getcode(self): return 200
            def __enter__(self): return self
            def __exit__(self,*x): self.close()
        def mock_request(url,data=None,method=None,headers=None):
            req=orig_req_open(url,data,method=method)
            for name,value in (headers or {}).items(): req.add_header(name,value)
            return req
        class FakeNet:
            Request = staticmethod(mock_request)
            @staticmethod
            def urlopen(req, timeout=None, **kw):
                url=req.get_full_url() if hasattr(req,'get_full_url') else req.full_url
                payload=json.loads((req.get_data() if callable(getattr(req,'get_data',None)) else req.data).decode())
                auth=req.get_header('Authorization') or ''
                key=(req.get_header('x-api-key') or (auth[7:] if auth.lower().startswith('bearer ') else ''))
                out=reply(url,payload,key,timeout)
                if hasattr(out,'__enter__'): return out
                R.url=url
                return R(json.dumps(out).encode())
        ai._post_json=fake; ai.urllib.request=FakeNet
        positions={'glm':'/api/paas/v4/chat/completions','deepseek':'/chat/completions','claude':'/v1/messages','gpt':'/v1/chat/completions'}
        for pid,model in expected.items():
            for streaming in (False,True):
                calls.clear()
                if streaming:
                    ev=list(ai.ask_msgs_stream([{'role':'system','content':'test'},{'role':'user','content':'hi'}],provider=pid)); ok=not any(k=='error' for k,_ in ev); meta=next((v for k,v in ev if k=='done'),{})
                else: ok,txt,meta=ai.ask_msgs([{'role':'user','content':'hi'}],provider=pid,retries=0)
                assert calls, (pid,streaming,ok,txt if not streaming else ev)
                url,body,key=calls[0]
                assert len(calls)==1, (pid, streaming, len(calls))
                check(f'{pid} 非流式/流式 JSON' if not streaming else f'{pid} SSE',ok and len(calls)==1 and meta.get('provider')==pid and (streaming and pid in ('glm','deepseek') or meta.get('model')==model) and url.endswith(positions[pid]) and body.get('model')==model and (url.startswith('https://api.lmuai.ai/') or key==('fake-ds' if pid=='deepseek' else 'fake-glm')))
        calls.clear()
        ok, txt, meta = ai.ask_msgs([{'role':'user','content':'hi'}],provider='glm',retries=0,max_tokens=2048)
        check('GLM reasoning-only response is reported when completed',ok and txt=='思考完毕' and len(calls)==1)
        for streaming in (False, True):
            calls.clear()
            if streaming:
                events = list(ai.ask_msgs_stream([{'role':'user','content':'hi'}],provider='glm',max_tokens=2048))
                finished = any(kind=='text' and text=='思考完毕' for kind,text in events)
            else:
                ok, txt, meta = ai.ask_msgs([{'role':'user','content':'hi'}],provider='glm',retries=0,max_tokens=2048)
                finished = ok and txt=='思考完毕'
            check('GLM reasoning fallback '+('SSE' if streaming else 'JSON'),finished and len(calls)==1 and calls[0][1].get('model')=='glm-4.7-flash')
        sonnet={}
        for pid,model in expected.items():
            calls.clear(); ai.ask_msgs([{'role':'user','content':'hi'}],provider=pid,retries=0)
            if pid=='claude': sonnet=calls[0][1]
        check('Sonnet 5.6 不传不支持的 temperature', 'temperature' not in sonnet)
        # Explicit unknown provider must fail closed even with real GLM key available.
        calls.clear(); ok,text,meta=ai.ask_msgs([{'role':'user','content':'hi'}],provider='retired',retries=0)
        check('未知后端不发请求，不静默选GLM',not ok and not calls and '未知' in str(text), (ok,text,calls))
        calls.clear(); out=list(ai.ask_msgs_stream([{'role':'user','content':'hi'}],provider='fakeprovider')); check('流式也拒绝未知后端',any(k=='error' and '未知' in str(v) for k,v in out) and not calls,out)
        ai.save_config(dict(ai.load_config(),models=['glm-4.7-flash'],api_key='another-fake'))
        check('自定义模型列表保留', ai.load_config()['models']==['glm-4.7-flash'] and ai.load_config()['api_key']=='another-fake')
        check('LMU 模型别名严格限定', ai._is_lmu_protocol_url('https://api.lmuai.ai/v1/messages','claude') and not ai._is_lmu_protocol_url('https://api.lmuai.ai/v1/messages','gpt'))
        check('LMU 模型保存白名单', ai.RELAY_ALLOWED_MODELS==('claude-sonnet-5-6','gpt-6.2-sol'))
    finally:
        ai.urllib=old_urllib_proxy; ai._post_json=orig_post; urllib.request.urlopen=orig_open; urllib.request.Request=orig_req_open; ai.AI_CONFIG_FILE=old_cfg
print('FAILED:',len(fails),flush=True);sys.exit(bool(fails))
