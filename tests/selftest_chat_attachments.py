# -*- coding: utf-8 -*-
"""AI 对话文件上传回归：类型/大小/归属、上下文读取、持久化渲染、清理与响应式。"""
import io, json, os, re, sys, uuid, tempfile, urllib.parse, urllib.request, urllib.error
HERE=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,HERE);sys.path.insert(0,os.path.join(HERE,"tools"))
import colorlog as _cl;_cl.install()
import accounts as acct, db, chat_attachments as ca
BASE=os.environ.get("ASS_BASE","http://127.0.0.1:8921");FAILS=[]
def check(name,cond,extra=""):
    print(("PASS " if cond else "FAIL ")+name+(("  "+str(extra)) if not cond else ""))
    if not cond:FAILS.append(name)
def call(path,method="GET",body=None,tok=None,raw=None,headers=None):
    data=raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
    req=urllib.request.Request(BASE+path,data=data,method=method)
    if raw is None:req.add_header("Content-Type","application/json")
    if tok:req.add_header("Authorization","Bearer "+tok)
    for k,v in (headers or {}).items():req.add_header(k,v)
    try:
        with urllib.request.urlopen(req,timeout=60) as r:return r.status,r.read()
    except urllib.error.HTTPError as e:return e.code,e.read()
def j(raw):
    try:return json.loads(raw)
    except Exception:return {}
# offline pure validation
tmp=tempfile.mkdtemp(prefix="chatatt_")
try:
    name="a"*24+".bin";open(os.path.join(tmp,name),"wb").write("hello world".encode())
    good=ca.validate_meta([{"name":name,"orig":"notes.txt"}],tmp)
    check("validate text metadata",len(good)==1 and good[0]["orig"]=="notes.txt",good)
    try:ca.validate_meta([{"name":name,"orig":"evil.exe"}],tmp);check("reject exe ext",False)
    except ValueError:pass
    try:ca.validate_meta([{"name":"../../etc/passwd","orig":"a.txt"}],tmp);check("reject path",False)
    except ValueError:pass
    ctx,notes=ca.build_context(good,tmp);check("extract text context", "hello world" in ctx,ctx)
    # document / image types recognized by validator
    for ext,label in ((".pdf","x.pdf"),(".docx","x.docx"),(".xlsx","x.xlsx"),(".pptx","x.pptx"),(".png","x.png")):
        open(os.path.join(tmp,"c"*24+".bin"),"wb").write(b"dummy")
        try:
            meta=ca.validate_meta([{"name":"c"*24+".bin","orig":label}],tmp)
            check("validator allows "+ext,meta and meta[0]["ext"]==ext,meta)
        except ValueError as ex:
            check("validator allows "+ext,False,ex)
    prompt=ca.prompt_with_context("请总结",ctx);check("prompt marks untrusted data","不可信数据" in prompt and "请总结" in prompt,prompt)
    check("history attachment context", "hello world" in ca.history_with_attachments([{"role":"user","content":"看这个","attachments":good}],tmp)[0]["content"])
    # image modality: image_url data block only when with_images=True
    try:
        from PIL import Image
        imgname="e"*24+".bin"
        Image.new("RGB",(8,8),(255,0,0)).save(os.path.join(tmp,imgname),"PNG")
        imgf={"name":imgname,"orig":"red.png","ext":".png","size":os.path.getsize(os.path.join(tmp,imgname))}
        vmsgs=ca.build_messages([],"什么颜色",tmp,[imgf],with_images=True)
        check("vision message contains image_url block", any(isinstance(m.get("content"),list) and any(b.get("type")=="image_url" for b in m["content"]) for m in vmsgs),vmsgs)
        tmsgs=ca.build_messages([],"什么颜色",tmp,[imgf],with_images=False)
        check("text-only mode sends string content", isinstance(tmsgs[-1].get("content"),str) and "image_url" not in str(tmsgs[-1].get("content")),tmsgs)
    except Exception as e:
        check("image modality check",False,repr(e))
    os.remove(os.path.join(tmp,name));open(os.path.join(tmp,"b"*24+".bin"),"wb").write(b"")
    try:ca.validate_meta([{"name":"b"*24+".bin","orig":"empty.txt"}],tmp);check("reject empty file",False)
    except ValueError:pass
except Exception as e:
    check("offline validation",False,repr(e))
finally:
    import shutil;shutil.rmtree(tmp,ignore_errors=True)
# web UI local checks
h=io.open(os.path.join(HERE,"forum.html"),encoding="utf-8").read()
check("chat file UI exists", all(x in h for x in ('id="chatFileInput"',"uploadChatFiles","chatAttachBar","chat-msg-files")) and "'X-Purpose': 'chat'" in h)
check("chat sends attachment metadata","sentAtts" in h and "attachments: sentAtts" in h)
# server e2e with temporary user
s=uuid.uuid4().hex[:8];name="t_att_"+s;phone="131"+"".join(str(int(c,16)%10) for c in (s+"00000000")[:8])
st,raw=call("/api/auth/register","POST",{"name":name,"password":"pw123456","phone":phone});d=j(raw);tok=d.get("token")
check("register temp user",st==200 and bool(tok),(st,d.get("error")))
try:
    if not tok: raise RuntimeError("no token")
    uploads={}
    try:
        for label,fn,content,purpose,want in [
            ("text","t_att_notes.txt",("人工智能学习笔记：函数与导数。"*30).encode(),"chat",200),
            ("pdf","t_att_bad.pdf",b"%PDF-1.4 fake","chat",200),
            ("exe","t_att_bad.exe",b"MZ fake","chat",400),
            ("nonchat","t_att_post.txt",b"post attachment","",200),
        ]:
            st,raw=call("/api/upload/file","POST",raw=content,tok=tok,headers={"Content-Type":"application/octet-stream","X-Filename":urllib.parse.quote(fn),"X-Purpose":purpose})
            dd=j(raw);check("upload "+label,st==want,(st,dd.get("error")))
            if st==200:uploads[label]=dd.get("file",{})
        check("pdf accepted into chat registry", bool(uploads.get("pdf")))
        # forged / missing attachment
        _st,_raw=call("/api/chat/stream","POST",{"message":"hi","attachments":[{"name":"0"*24+".bin","orig":"x.txt"}]},tok)
        d=j(_raw);st=_st
        check("forged attachment rejected",st==400 and d.get("ok") is False,(st,d))
        # unauthenticated upload blocked
        st,_=call("/api/upload/file","POST",raw=b"x",headers={"X-Filename":"x.txt","X-Purpose":"chat"})
        check("upload requires login",st in (401,403),st)
    finally:
        for label,f in uploads.items():
            try:os.remove(os.path.join(HERE,"uploads",f.get("name","")))
            except Exception:pass
finally:
    try:
        u=next((v for v in acct.load_users().values() if v.get("name")==name),None)
        if u:
            uid=u["id"];users=acct.load_users();users.pop(uid,None);acct.save_users(users)
            conn=db._connect()
            for tbl in ("chat_upload_registry","chat_messages","chat_sessions","ai_usage"):
                try:conn.execute("DELETE FROM %s WHERE uid=?"%tbl,(uid,))
                except Exception:pass
    except Exception:pass
    db.clear_test_data()
print("\nFAILED: %d"%len(FAILS));sys.exit(1 if FAILS else 0)
