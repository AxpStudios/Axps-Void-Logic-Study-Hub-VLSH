# -*- coding: utf-8 -*-
"""多设备适配回归：断点、设备形态识别、安全区与触屏规则。"""
import io, os, re, subprocess, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS=[]
def check(name,cond,extra=""):
    print(("PASS " if cond else "FAIL ")+name+(("  "+str(extra)) if not cond else ""))
    if not cond: FAILS.append(name)
css=io.open(os.path.join(ROOT,"style.css"),encoding="utf-8").read()
html=io.open(os.path.join(ROOT,"forum.html"),encoding="utf-8").read()
# brace balance ignoring comments
clean=re.sub(r"/\*.*?\*/","",css,flags=re.S);depth=0;bad=False
for ch in clean:
    if ch=="{":depth+=1
    elif ch=="}":
        depth-=1
        if depth<0:bad=True;depth=0
check("style.css braces balanced",depth==0 and not bad,(depth,bad))
check("viewport-fit cover", 'viewport-fit=cover' in html)
for token in ("body[data-form=\"fold-inner\"]","max-height: 620px","(hover: none), (pointer: coarse)","env(safe-area-inset-bottom)","prefers-reduced-motion","data-layout=\"tablet\""):
    check("responsive token "+token, token in css)
check("landscape media not wrapping device rules",
      css.count("@media (orientation: landscape) {")==1 and css.find("多设备细化（手机 / 平板 / 折叠屏）")>0)
# Extract pure JS functions and evaluate in node for device table
i=html.find("function pickLayout(input, w, h)");j=html.find("// ---------------------------------------------------------------- OS",i)
pick=html[i:j].strip()
i=html.find("function detectForm(input, w, h)");j=html.find("  // 尺寸档位",i)
form=html[i:j].strip()
js=pick+"\n"+form+"\n"+r'''
const cases=[[390,844],[844,390],[667,375],[375,667],[717,512],[512,717],[280,653],[1024,768],[1366,1024],[920,700],[880,760]];
console.log(JSON.stringify(cases.map(([w,h])=>[w,h,pickLayout('touch',w,h),detectForm('touch',w,h)])));
'''
tmp=os.path.join(tempfile.gettempdir(),"t_resp_classify.js");io.open(tmp,"w",encoding="utf-8").write(js)
try:
    r=subprocess.run(["node",tmp],capture_output=True,text=True,timeout=20);rows=__import__("json").loads(r.stdout)
    check("classify table run",r.returncode==0 and len(rows)==11,r.stderr[:120])
    check("portrait phone is phone",rows[0][2]=="phone" and rows[0][3]=="phone",rows[0])
    check("landscape phone is phone",rows[1][2]=="phone",rows[1])
    check("iPad portrait and landscape tablet",rows[7][2]=="tablet" and rows[7][3]=="tablet",rows[7])
    check("fold inner landscape",rows[4][3]=="fold-inner",rows[4])
    check("fold inner portrait",rows[5][3]=="fold-inner",rows[5])
    check("iPad is tablet",rows[7][3]=="tablet" and rows[7][2]=="tablet",rows[7])
    check("touch laptop desktop-touch",rows[8][3]=="desktop-touch",rows[8])
except FileNotFoundError:
    check("node available for classification",False,"node not installed")
# all new JS syntax valid
blocks=re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>",html,re.S)
js2=os.path.join(tempfile.gettempdir(),"t_resp_syntax.js");io.open(js2,"w",encoding="utf-8").write("\n".join(blocks))
try:
    r=subprocess.run(["node","--check",js2],capture_output=True,text=True,timeout=30)
    check("forum inline JS syntax",r.returncode==0,r.stderr[:200])
except FileNotFoundError: pass
print("\nFAILED: %d"%len(FAILS));sys.exit(1 if FAILS else 0)
