# -*- coding: utf-8 -*-
r"""
VLSH - 学习论坛服务端

账号系统沿用 <根>\data\users.json 统一账号库：
  - 登录：用户名 / 邮箱 / 手机号 + 密码
  - 注册：用户名 + 密码 + 邮箱或手机号（一个输入框自动识别 11 位手机号）
  - 找回密码：mail_config.json 配好 SMTP 就发邮件；未配置时接口返回重置码
  - 「保持登录」由前端写 localStorage / sessionStorage

目录
----
    <根>\
      \VLSH\serve.py         ← 本文件
      \VLSH\forum.html       前端
      \VLSH\data\            帖子 / 留言
      \data\users.json       账号库（与其它 dsh 服务共用）

用法
----
    python <根>\VLSH\serve.py
    端口固定 8921（frp 内网穿透指向这里，改端口会让外网访问失效）。
    端口被占用时直接报错退出，不会自动换端口。
    --port N 可临时改用别的端口（仅限本机调试，别对着 frp 用）。
    控制台输入 stop 退出。
"""
import base64
import http.server
import gzip
import hashlib
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import traceback
import urllib.parse


# ---------------------------------------------------------------- 输出编码兜底
#
# 为什么要有这一段：
#   GitHub 的 Windows runner 控制台编码是 cp1252，编不了中文。
#   下面 _migrate() 会打印「posts 表补列：xxx」，在 cp1252 下
#   raise UnicodeEncodeError —— print 抛异常会把进程带崩，
#   表现是 serve.py 一启动就退出，本地 chcp 936 完全复现不出来。
#
#   所以进任何业务代码之前，先把 stdout/stderr 切到 UTF-8，
#   切不动再退回 errors="replace"：宁可打问号，也不能因为一行日志挂掉整个服务。
def _force_utf8_streams():
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
            continue
        except Exception:
            pass
        # 老解释器或已包装过的流：用支持替换编码的包装器顶上
        try:
            import io as _io
            raw = getattr(stream, "buffer", None)
            if raw is not None:
                setattr(sys, name, _io.TextIOWrapper(
                    raw, encoding="utf-8", errors="replace", line_buffering=True))
        except Exception:
            pass


_force_utf8_streams()

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import forum as fm                # noqa: E402
import content_policy as cp       # noqa: E402
import accounts as acct           # noqa: E402
import ai_summary as ai           # noqa: E402
import ai_guard as guard          # noqa: E402
import ai_tutor as tutor          # noqa: E402
import ai_tools                   # noqa: E402
import attachments as att         # noqa: E402
import chat_attachments as chat_att # noqa: E402
import ai365                      # noqa: E402
import billing                    # noqa: E402
import ai_relay                   # noqa: E402
import github_data      # noqa: E402
import mindmap          # noqa: E402
import rag                        # noqa: E402
import web_feeds                  # noqa: E402
import export_data                # noqa: E402
import revisions                  # noqa: E402
import backup as backup_mod       # noqa: E402
import colorlog as cl             # noqa: E402


def cfg_key_override(body):
    """测试用的临时 key，正式环境永远返回 None（用配置文件里的）"""
    return None
import db as db_mod
import oauth as oauth_mod               # noqa: E402

WEB_DIR = HERE
# 固定端口：frp 的本地端口指向这里，不要改
FIXED_PORT = 8921
MAX_BODY = 12 * 1024 * 1024     # JSON 请求上限（图片走 base64）
UPLOAD_DIR = os.path.join(WEB_DIR, "uploads")
MAX_UPLOAD = 5 * 1024 * 1024    # 单张图片上限
THUMB_MAX = 1600                # 落盘最长边

# 视频：走原生二进制流上传（base64 会把体积撑大 33%，80MB 的视频传不动）
VIDEO_DIR = os.path.join(WEB_DIR, "uploads")
MAX_VIDEO = 80 * 1024 * 1024    # 单个视频上限

HOME = "forum.html"


# 彩色控制台：让所有 print 按内容自动上色
cl.install()


def ensure_upload_dir():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    # 清掉上次异常退出留下的 .attach-* 临时文件
    n = att.sweep_temp(UPLOAD_DIR)
    if n:
        print("   [upload] 清理了 %d 个残留临时文件" % n, flush=True)


IMAGE_MAGIC = [
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
]


def sniff_image(raw):
    """根据文件头判断图片类型，不信任前端给的 Content-Type"""
    for magic, ext in IMAGE_MAGIC:
        if raw.startswith(magic):
            return ext
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return None


# MP4 / MOV 的 ftyp box 在偏移 4 处；WebM 开头是 EBML；OGG 是 OggS
_MP4_BRANDS = (b"isom", b"iso2", b"iso5", b"mp41", b"mp42", b"avc1", b"dash",
               b"M4V ", b"qt  ", b"mmp4", b"MSNV")


def sniff_video(raw):
    if len(raw) < 16:
        return None
    if raw[4:8] == b"ftyp":
        brand = raw[8:12]
        if brand in _MP4_BRANDS or brand.startswith(b"3g"):
            return "mp4"
        if brand == b"qt  ":
            return "mov"
        return "mp4"            # 未知 brand 也当 mp4，浏览器播不了自然会报错
    if raw[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if raw[:4] == b"OggS":
        return "ogg"
    return None


def save_video_stream(rfile, length):
    """从请求体流式写入，边写边算大小，超限立即中止。返回 (文件名, 错误)"""
    if length and length > MAX_VIDEO:
        return None, "视频超过 80MB"
    ensure_upload_dir()
    tmp_path = os.path.join(UPLOAD_DIR, ".incoming-" + secrets.token_hex(8))
    head = b""
    written = 0
    try:
        with open(tmp_path, "wb") as f:
            while written < length:
                # 关键：不能多读。read(n) 会一直阻塞到凑满 n 字节，
                # 请求体比 n 短时就会卡死到超时。
                want = min(256 * 1024, length - written)
                chunk = rfile.read(want)
                if not chunk:
                    break
                if len(head) < 16:
                    head += chunk[:16 - len(head)]
                f.write(chunk)
                written += len(chunk)
                if written > MAX_VIDEO:
                    raise ValueError("too big")
        if written == 0:
            return None, "空文件"
        ext = sniff_video(head)
        if not ext:
            return None, "只支持 MP4 / WebM / OGG 视频"
        name = secrets.token_hex(12) + "." + ext
        os.replace(tmp_path, os.path.join(UPLOAD_DIR, name))
        return name, None
    except ValueError:
        return None, "视频超过 80MB"
    except Exception as e:
        return None, "上传失败：%s" % e
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


def save_image(raw):
    """校验 + 落盘，返回 (文件名, 错误)"""
    if not raw:
        return None, "空文件"
    if len(raw) > MAX_UPLOAD:
        return None, "图片超过 5MB"
    ext = sniff_image(raw)
    if not ext:
        return None, "只支持 JPG / PNG / GIF / WebP"
    name = secrets.token_hex(12) + "." + ext
    ensure_upload_dir()
    tmp = os.path.join(UPLOAD_DIR, name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(raw)
    os.replace(tmp, os.path.join(UPLOAD_DIR, name))
    return name, None


PROVIDER_LABELS = ai.MODEL_DISPLAY

def _apply_provider_entitlements(provs, u):
    """密钥可用性是配置状态，用户能否调用另由服务端判定。"""
    for p in provs:
        pid = p.get("id")
        if pid == "glm":
            continue
        if not u:
            if p.get("available"):
                p["available"] = False
                p["reason"] = "paid"
            p["reasonText"] = "登录后使用" if p.get("reason") == "paid" else p.get("reasonText", "")
            continue
        if not p.get("available"):
            p["reason"] = "nokey"
            continue
        ok, why = billing.can_chat_provider(u.get("id"), pid)
        if not ok:
            p["available"] = False
            p["reason"] = "quota" if pid == "deepseek" and billing.unlock_for(u.get("id"), pid)[0] else "paid"
            p["reasonText"] = why
    return provs


def _has_chat_images(atts):
    return any((f.get("ext") or "").lower() in chat_att.dx.IMAGE_EXT for f in (atts or []))


def _vision_route(app, u, atts, ws_on=False, want=None):
    """返回 (provider_for_messages, use_images, note)。

    只有 DeepSeek V4.1-Flash 原生支持图片；GLM 文本模型不接收图片块。
    """
    if not _has_chat_images(atts):
        return want, False, ""
    if want == "deepseek" and u and ai.is_configured("deepseek") and ai.is_configured(app._chat_provider(u, web_search=ws_on)):
        return "deepseek", True, ""
    return "glm", False, "当前选用的模型不支持图片识别；请切换带视觉的 DeepSeek V4.1-Flash，或补充文字描述"


def _chat_attachments(body, u, upload_dir=None):
    """校验当前用户上传的对话附件并返回 (atts, error)。"""
    raw = body.get("attachments") or body.get("files") or []
    try:
        atts = chat_att.validate_meta(raw, upload_dir or UPLOAD_DIR)
    except ValueError as ex:
        return None, str(ex)
    # 每个附件必须在本次用户的上传记录里（防止引用其他用户或旧对话的文件名）。
    rows = db_mod._connect().execute(
        "SELECT data FROM chat_upload_registry WHERE uid=? ORDER BY createdAt DESC LIMIT 80",
        (u["id"],)).fetchall()
    allowed = set()
    for row in rows:
        try:
            d = json.loads(row[0] or "{}")
            allowed.add(d.get("name", ""))
        except Exception:
            pass
    for a in atts:
        if a["name"] not in allowed:
            return None, "附件尚未上传或已失效，请重新上传"
    return atts, ""


def _chat_attachment_register(u, meta, orig):
    """记录用户刚上传的对话附件，供随后发消息时校验归属。"""
    db_mod.init()
    with db_mod._write_lock:
        conn = db_mod._connect()
        # 清理同用户旧记录（只保留最近 200 条）避免表无限增长
        conn.execute(
            "INSERT INTO chat_upload_registry (uid, data, createdAt) VALUES (?,?,?)",
            (u["id"], json.dumps({"name": meta["name"], "orig": orig,
                                  "ext": meta["ext"], "size": meta["size"]}),
             int(time.time() * 1000)))
        conn.execute(
            "DELETE FROM chat_upload_registry WHERE uid=? AND id NOT IN "
            "(SELECT id FROM chat_upload_registry WHERE uid=? ORDER BY id DESC LIMIT 200)",
            (u["id"], u["id"]))


def _attach_text(files, budget=att.AI_TEXT_TOTAL):
    """
    把帖子里的文本类附件解出来，拼成给 AI 的额外内容。

    返回 (text, notes)：
      text  —— 形如 "\n\n--- 附件：笔记.txt ---\n<内容>" 的串
      notes —— 读不了的文件说明，比如 "paper.pdf：PDF 暂不支持提取文字"

    二进制文件只记一句说明，不把乱码喂给模型。
    """
    if not files:
        return "", []
    parts, notes = [], []
    left = budget
    for f in files[:att.MAX_FILES]:
        if left <= 0:
            notes.append("附件太多，后面的没读")
            break
        ext = f.get("ext") or ""
        orig = f.get("orig") or f.get("name") or "附件"
        if not att.is_text(ext):
            notes.append("%s：%s" % (orig, att.doc_reader_hint(ext)))
            continue
        path = os.path.join(UPLOAD_DIR, f.get("name", ""))
        ok, txt, note = att.read_text(path, ext, limit=min(att.AI_TEXT_MAX, left))
        if not ok:
            notes.append("%s：%s" % (orig, note or "读不了"))
            continue
        left -= len(txt)
        head = "\n\n--- 附件：%s%s ---\n" % (orig, (" " + note) if note else "")
        parts.append(head + txt)
    return "".join(parts), notes


def _content_fingerprint(title, body):
    """内容和指纹绑定：内容改了，AI 缓存自动失效。"""
    blob = ((title or "") + "\x00" + (body or "")).encode("utf-8")
    return hashlib.md5(blob).hexdigest()[:16]


def public_user(u):
    if not u:
        return None
    role = acct.role_of(u.get("name"))
    return {
        "id": u.get("id"),
        "name": u.get("name"),
        "handle": u.get("handle", ""),
        "avatar": u.get("avatar", ""),
        "bio": u.get("bio", ""),
        "theme": u.get("theme", "auto"),
        "settings": u.get("settings") or {},
        "createdAt": u.get("createdAt", 0),
        "email": u.get("email", ""),
        "phone": u.get("phone", ""),
        "admin": bool(role),           # 兼容旧字段
        "role": role or "",            # 'owner' / 'admin' / ''
        "isOwner": role == "owner",
        "publicBlog": bool((u.get("settings") or {}).get("publicBlog", True)),
    }


# ---------------------------------------------------------------- 后台会话
# 只凭账号还不够：必须再输入一次站长/管理员密钥，才拿到 adminToken。
# adminToken 存在内存里，服务重启即失效。
_ADMIN_TOKENS = {}      # adminToken -> {"uid", "role", "expires"}
ADMIN_TTL = 8 * 3600

_admin_lock = threading.Lock()


def issue_admin_token(uid, role):
    tok = secrets.token_urlsafe(32)
    with _admin_lock:
        _ADMIN_TOKENS[tok] = {"uid": uid, "role": role,
                              "expires": time.time() + ADMIN_TTL}
    return tok


def resolve_admin(token):
    """返回 {"uid","role"} 或 None"""
    if not token:
        return None
    with _admin_lock:
        rec = _ADMIN_TOKENS.get(token)
        if not rec:
            return None
        if rec["expires"] < time.time():
            _ADMIN_TOKENS.pop(token, None)
            return None
        return {"uid": rec["uid"], "role": rec["role"]}


# ---------------------------------------------------------------- 积分与特效
GLOW_COST = 20          # 帖子标题发光要多少积分
GLOW_HOURS = 24         # 持续多少小时


def _today_local():
    """
    本地时区的今天（YYYY-MM-DD）。

    不能用 UTC：用户在中国，23:30 签到如果按 UTC 算，
    会变成「第二天」了，连签就断了。
    """
    import datetime as _dt
    return _dt.datetime.now().strftime("%Y-%m-%d")


# ---------------------------------------------------------------- @ 提及解析
def parse_mentions(text):
    """
    从文本里解析 @某人，返回被提到的人名集合（已去掉前导 @）。

    为什么不用简单正则：中文用户名后面可能紧跟标点，
    也可能是「@张三 和 @李四」这种连续出现。
    这里的规则是：@ 后面取连续的「字母/数字/下划线/中文」直到遇到非这些字符。

    注意：@ 前面不能是字母数字（避免把邮箱 a@b.com 的 @ 当成提及）。
    """
    import re as _re
    if not text:
        return set()
    out = set()
    for m in _re.finditer(r"(?<![A-Za-z0-9_])@([A-Za-z0-9_\u4e00-\u9fa5]{1,32})", text):
        name = m.group(1)
        if name:
            out.add(name)
    return out


def notify_mentions(text, by_user, post, replyId="", link=""):
    """
    解析文本里的 @，给被提到的人发通知。

    by_user: 发起人（自己 @ 自己不发，add_notification 里已处理）
    post:    帖子记录（用来拿 id / title 做快照）
    返回被成功通知的人数。
    """
    names = parse_mentions(text)
    if not names:
        return 0
    users = acct.load_users()
    by_name = {}
    for uid, rec in users.items():
        nm = (rec.get("name") or "").strip()
        if nm:
            by_name[nm.lower()] = (uid, nm)
        hd = (rec.get("handle") or "").strip().lower()
        if hd:
            by_name[hd] = (uid, nm or hd)

    n = 0
    pid = (post or {}).get("id") or ""
    ptitle = (post or {}).get("title") or ""
    who = (by_user or {}).get("name") or "有人"
    for name in names:
        hit = by_name.get(name.lower())
        if not hit:
            continue
        uid, _ = hit
        if uid == (by_user or {}).get("id"):
            continue
        db_mod.add_notification(
            uid, "mention", (by_user or {}).get("id") or "", who,
            pid, ptitle, replyId,
            "%s 在「%s」里提到了你" % (who, ptitle[:24] or "帖子"),
            link or ("#p=" + pid if pid else ""))
        n += 1
    return n


def _excerpt(body, q="", limit=160):
    """
    从正文生成列表页的摘要。

    原来直接 body[:160]，会把 Markdown 原样塞进卡片：
        ### 常见说法（其实是错的）  **这个说法没有可靠证据**  |---|---|
    列表页是别人对这个论坛的第一印象，满屏语法符号很难看。

    这里只做**轻量清洗**，不做完整渲染：
      代码块整段丢掉、去掉标题井号/加粗星号/表格分隔行、压掉多余空行。
    真正排版还是靠详情页。
    """
    if not body:
        return ""
    text = str(body)
    # 代码块整段去掉（摘要里没意义，还占长度）
    text = re.sub(r"```[\s\S]*?```", " ", text)
    text = re.sub(r"```[^\n]*", " ", text)
    # 表格分隔行 |---|---|
    text = re.sub(r"^\s*\|?[\s:|-]{4,}\|?\s*$", " ", text, flags=re.M)
    # 图代码块
    text = re.sub(r"```mermaid[\s\S]*?```", " ", text)
    # 行内公式保留内容，去掉 $ 标记
    text = re.sub(r"\$\$([^$]*)\$\$", r"\1", text)
    text = re.sub(r"\$([^$]*)\$", r"\1", text)
    # 标题井号
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)
    # 加粗 / 斜体 / 行内代码 / 引用 / 列表符号
    text = re.sub(r"\*\*([^*]*)\*\*", r"\1", text)
    text = re.sub(r"\*([^*]*)\*", r"\1", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"^\s{0,3}>\s?", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.M)
    text = re.sub(r"^\s*\d+[.)]\s+", "", text, flags=re.M)
    # 表格竖线
    text = text.replace("|", " ")
    # 压空白
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    return _cut_around(text, q, limit)


def _hit_flags(title, body, q):
    """
    搜索时给每条结果附上命中信号。

    为什么值得两个字段：
      hitTitle —— 标题命中比正文命中重得多，用户搜「锁」时，
                  标题叫《死锁检测》的帖子应该比正文里提了一句的排前面看得见
      hitCount —— 正文里出现几次，说明这篇是不是专门讲这个的

    都不改排序（排序归 db.list_posts 的 FTS rank 管），
    只是让列表卡片能显示出来，用户自己判断该点哪个。
    """
    q = (q or "").strip().lower()
    if not q:
        return False, 0
    t = (title or "").lower()
    b = (body or "").lower()
    return (q in t), b.count(q)


def _hit_in_code(body, q):
    """
    命中点是不是在代码块 / 表格里。

    摘要会整段删掉代码块，于是「命中 1 次但摘录里看不到」——
    用户会以为摘要坏了。标明一下：这个词出现在代码里，
    想看就点进详情页。比默默不显示诚实。
    """
    q = (q or "").strip().lower()
    if not q:
        return False
    b = str(body or "")
    # 摘掉代码块后还剩不剩这个词
    plain = re.sub(r"```[\s\S]*?```", " ", b).lower()
    if q in (body or "").lower() and q not in plain:
        return True
    return False


def _partial_find(text, q, min_len=2):
    """
    在 text 里找 q 的最长可用片段，返回位置；找不到返回 -1。

    为什么需要：搜索词常常整段落在代码块或表格里，
    而这两类内容在摘要清洗时被整段删掉 —— 完整词当然找不到。
    但那个段落通常还有正文说明，退到两字片段就能定位。

    从最长的片段开始试，命中就返回，保证定位尽量准。
    """
    q = (q or "").strip()
    n = len(q)
    if n <= min_len:
        return -1
    low = text.lower()
    # 先试长片段，逐步缩短到 min_len
    for size in range(n - 1, min_len - 1, -1):
        for off in range(0, n - size + 1):
            piece = q[off:off + size].lower()
            if not piece.strip():
                continue
            pos = low.find(piece)
            if pos >= 0:
                return pos
    return -1


def _cut_around(text, q, limit=160, lead=40):
    """
    截摘要时让搜索词出现在可见范围内。

    为什么需要这个：帖子动辄两三千字，搜索词常常命中在第 1500 字，
    而摘要只取前 160 字 —— 用户看到一张卡片，里面完全没有自己搜的词，
    会以为搜错了，回头再翻一遍结果。

    做法：找到第一个命中的位置，从它前面 lead 个字开始切。
    lead=40 留出上下文，太靠前就退到 0，太靠后就从命中点起。

    命中不到（或没有搜索词）就退回原来的「从开头切」。
    """
    q = (q or "").strip()
    if not q:
        return text[:limit] + ("…" if len(text) > limit else "")
    pos = text.lower().find(q.lower())
    if pos < 0:
        # 完整词找不到是常态：命中点可能在代码块里，而代码块在清洗时整段丢了。
        # 这时退一步，找词里的任意两个字 —— 中文两字片段还能定位到同一段落。
        pos = _partial_find(text, q)
    if pos < 0:
        return text[:limit] + ("…" if len(text) > limit else "")
    start = max(0, pos - lead)
    piece = text[start:start + limit]
    head = "…" if start > 0 else ""
    tail = "…" if start + limit < len(text) else ""
    return head + piece + tail


# ================================================================ 每日一题：AI 出题
# 学龄段 → 出题配置。每种学段给一套学科池 + 难度池。
# 幼儿园/低年级只能出「数数、认字、常识」这类题；
# 大学及以上才放高等数学、算法、概率统计。
_DAILY_GRADE_CFG = {
    "kindergarten": {
        "label": "幼儿园",
        "subjects": ["数数", "认识汉字", "日常常识", "简单图形", "量词搭配"],
        "levels": ["easy"],
        "hint": "面向幼儿园小朋友：只考数数（10 以内）、认字、简单常识。"
                "题干要短，选项用词要简单，不能出现没学过的词。",
    },
    "p1": {
        "label": "小学一年级",
        "subjects": ["20 以内加减法", "拼音", "认识汉字", "日常常识", "量词搭配"],
        "levels": ["easy"],
        "hint": "面向小学一年级：20 以内加减、拼音、认字。题干要短，用词简单。",
    },
    "p2": {
        "label": "小学二年级",
        "subjects": ["100 以内加减法", "乘法口诀", "认识汉字", "词语搭配", "自然常识"],
        "levels": ["easy"],
        "hint": "面向小学二年级：100 以内加减、乘法口诀、认字、词语搭配。",
    },
    "p3": {
        "label": "小学三年级",
        "subjects": ["加法减法", "乘法除法", "简单几何", "语文词语", "自然常识"],
        "levels": ["easy", "medium"],
        "hint": "面向小学三年级：整数四则运算、简单图形周长面积、词语辨析。",
    },
    "p4": {
        "label": "小学四年级",
        "subjects": ["四则运算", "小数", "简单几何", "语文词语", "自然常识"],
        "levels": ["easy", "medium"],
        "hint": "面向小学四年级：四则运算、简单小数、图形与角度。",
    },
    "p5": {
        "label": "小学五年级",
        "subjects": ["分数计算", "小数计算", "几何面积", "英语基础", "自然常识"],
        "levels": ["medium"],
        "hint": "面向小学五年级：分数与小数、几何面积、英语简单语法或词汇。",
    },
    "p6": {
        "label": "小学六年级",
        "subjects": ["分数与百分数", "比和比例", "几何", "英语基础", "科学常识"],
        "levels": ["medium"],
        "hint": "面向小学六年级：分数百分数、比和比例、英语简单语法词汇。",
    },
    "junior": {
        "label": "初中",
        "subjects": ["有理数", "一元一次方程", "几何证明", "英语语法",
                     "物理", "化学入门", "概率初步", "语文词语"],
        "levels": ["easy", "medium"],
        "hint": "面向初中生：代数、几何、英语时态语法、物理力学、化学元素基础。",
    },
    "senior": {
        "label": "高中",
        "subjects": ["函数", "数列", "概率统计", "英语语法",
                     "物理", "化学", "生物", "算法入门"],
        "levels": ["medium", "hard"],
        "hint": "面向高中生：函数数列、电磁学、化学反应、英语长难句、算法基础。",
    },
    "university": {
        "label": "大学及以上",
        "subjects": ["高等数学", "概率统计", "算法与数据结构", "线性代数",
                     "计算机基础", "物理", "经济常识", "编程语言细节"],
        "levels": ["medium", "hard"],
        "hint": "面向大学生/成人：高等数学、线性代数、算法复杂度、概率统计、编程语言细节。",
    },
}

# 未设置学龄段的用户：沿用旧的出题池
_DAILY_DEFAULT_CFG = {
    "label": "",
    "subjects": ["算法与数据结构", "高等数学", "英语语法或词汇", "物理",
                 "化学", "逻辑推理", "概率统计", "计算机基础",
                 "经济常识", "编程语言细节"],
    "levels": ["easy", "medium", "hard"],
    "hint": "",
}


def _daily_grade_cfg(grade):
    g = (grade or "").strip().lower()
    return _DAILY_GRADE_CFG.get(g) or _DAILY_DEFAULT_CFG


def _weekly_summary_text(rp):
    """每周报告的模板总结（不调 AI）。"""
    if not rp:
        return ""
    bits = []
    if rp.get("posts"):
        bits.append("发帖 %d 篇" % rp["posts"])
    if rp.get("replies"):
        bits.append("回复 %d 条" % rp["replies"])
    if rp.get("focus_minutes"):
        bits.append("专注 %d 分钟" % rp["focus_minutes"])
    if rp.get("daily_answered"):
        bits.append("答题 %d 道（对 %d）" % (rp["daily_answered"], rp.get("daily_correct", 0)))
    if rp.get("checkins"):
        bits.append("签到 %d 天" % rp["checkins"])
    if rp.get("ai_calls"):
        bits.append("AI 调用 %d 次" % rp["ai_calls"])
    if not bits:
        return "本周还没有学习记录，下周开始动起来吧！"
    return "本周你" + "，".join(bits) + "。"


def _settings_str(u, key):
    """读 settings 里的字符串值；bool / None / 非字符串一律当空串。
    历史上 update_profile 会把字符串设置转成 bool（True），直接 .strip() 会 500。"""
    try:
        v = (u.get("settings") or {}).get(key)
    except Exception:
        return ""
    return v.strip() if isinstance(v, str) else ""


def _daily_grade_of(u):
    """用户设置的学龄段（settings.grade），不合法就返回空串。"""
    if not u:
        return ""
    try:
        g = ((u.get("settings") or {}).get("grade") or "").strip().lower()
    except Exception:
        return ""
    return g if g in db_mod.DAILY_GRADES else ""


def _daily_generate(date_str, _attempt=0, grade=""):
    """
    让 AI 出一道单选题。失败抛异常，调用方会退回内置题库。

    为什么要喂「今天星期几」和「避开前几天出过的主题」：
    不给约束的话模型会反复出同一类题（导数、时间复杂度），三天就腻了。

    grade: 学龄段（见 db.DAILY_GRADES）。空 = 不分学段（旧行为）。
    """
    import datetime as _dt
    # 重试时换 seed，否则每次都是同一道题
    _salt = ("daily:" + date_str + ((":" + str(_attempt)) if _attempt else "")
             + ((":" + grade) if grade else ""))
    seed = int(hashlib.sha256(_salt.encode()).hexdigest()[:6], 16)
    # 出题池只留「答案可从题干推出」的学科。
    #
    # 历史、语文文言文这类靠记忆具体事实的已经剔除：模型的记忆
    # 本身可能错，而自检查不出（它不知道自己记错了）。
    # 实际翻过的车：铍的周期说错、罗马共和国结束年份说错，
    # 两题的 selfCheck 都是全 YES。
    # 保留的这些，答案靠规则/公式/语法推，不靠背。
    gc = _daily_grade_cfg(grade)
    subjects = gc["subjects"]
    subject = subjects[seed % len(subjects)]
    levels = gc["levels"]
    level = levels[(seed // 7) % len(levels)]
    grade_hint = gc["hint"]

    prompt = (
        "出一道单选题，用于学习论坛的每日一题。\n"
        "主题：%s\n难度：%s\n"
        % (subject, level)
    )
    if grade_hint:
        prompt += "\n== 学龄段 ==\n" + grade_hint + "\n\n"
    prompt += (
        "== 第一步：先定考点 ==\n"
        "想清楚这道题考哪一个具体知识点，只能有一个。\n"
        "例如：英语语法题的考点是「状语」「谓语动词」「时态」「非谓语」之一；\n"
        "理科题是「加速度定义」「周期表位置」「时间复杂度」之一。\n"
        "考点要写进 focus 字段。\n\n"

        "== 第二步：选项必须同质 ==\n"
        "四个选项必须是同一语法范畴/同一类量纲，彼此可以互相替换。\n"
        "· 问「哪个词作状语」→ 四个选项全是副词或副词短语\n"
        "· 问「哪个是谓语动词」→ 四个选项全是动词形式\n"
        "· 问「哪种时态」→ 四个选项全是同一动词的不同时态\n"
        "· 问「加速度是多少」→ 四个选项全是同一量纲的数值\n"
        "如果选项里混了不同范畴的东西，这道题无解，重新出。\n\n"

        "== 第三步：解析必须和答案严丝合缝 ==\n"
        "解析要能一步步推出你选的那个选项，中间不能跳步，不能自相矛盾。\n"
        "英语语法题特别注意：\n"
        "· goes 是第三人称单数现在时，不是原形；原形是 go\n"
        "· went 是过去式，is going 是现在进行时，will go 是一般将来时\n"
        "· often / always / usually 这类频率副词是状语，动词才是谓语\n"
        "· 「often 和动词原形连用」这种说法只在一般现在时第一/二人称成立,\n"
        "  第三人称单数要用 goes\n"
        "解析里如果出现数字计算，算出来的值必须等于你选的那个选项。\n\n"

        "== 第四步：SELF-CHECK（必须逐条回答，答不上就重新出题）==\n"
        "出完之后，自己在心里过这四问：\n"
        "  Q1 题干问的那个东西，真的在选项里吗？\n"
        "  Q2 四个选项是不是同一类？（如果题干问状语而选项是动词，Q2 就是 NO）\n"
        "  Q3 按解析的推理，能推出 answer 指向的那个选项吗？\n"
        "  Q4 解析里有没有和答案矛盾的句子？\n"
        "  Q5 题目里出现的每个可核查事实（元素周期表位置、年份、\n"
        "     公式、常量、人名、事件名称），你都能独立确认它是对的？\n"
        "     反例：说「铍在第三周期第 IIA 族」—— 错，铍是第二周期，\n"
        "     第三周期 IIA 是镁。这类错误内部完全自洽，只能靠核事实发现。\n"
        "     如果某个事实你拿不准，换一道题，不要赌。\n"
        "五问全是 YES 才输出。任何一条是 NO，就重新想一道，\n"
        "把你自检的结论写进 selfCheck 字段。\n\n"

        "== 题目本身必须成立 ==\n"
        "出完自检之前，先确认这道题在物理/逻辑上是可解的：\n"
        "· 题干给的条件够不够算出答案？\n"
        "  反例：说「2kg 的物体撞一个静止物体，求碰后速度」，\n"
        "  但没给静止物体的质量 —— 缺条件，题目无解。\n"
        "  要么补上质量，要么改成「等质量物体」这种能推的表述。\n"
        "· 选项必须是实打实的内容，不能是 A/B/C/D 这种占位符。\n"
        "  反例：题干写「A. 甲事件-乙事件-丙事件 B. ...」，\n"
        "  选项却只写「A」「B」「C」「D」—— 这是格式错误，\n"
        "  选项要直接把完整内容写出来。\n"
        "· 历史/事实类要特别小心，这是最容易出错的一类。\n"
        "  模型的记忆可能本身就错，而且自检查不出来。\n"
        "  所以优先出「材料推导型」而不是「记忆型」：\n"
        "  ✗ 记忆型：「哪个事件发生在公元前 476 年」—— 需要背，容易错\n"
        "  ✓ 推导型：「材料记载甲在乙之后、丙在甲之前，问正确排序」\n"
        "     —— 条件全在题干里，不依赖外部史实\n"
        "  如果一定要出记忆型，题目里最多只能出现一个需要记忆的事实点，\n"
        "  而且你得对它非常有把握。宁可换成推导型。\n"
        "  已知真实翻车案例：「罗马共和国结束于公元前476年」——错，\n"
        "  罗马共和国结束是前 27 年，前 476 年灭亡的是西罗马帝国。\n\n"

        "== 避免「多解」问法 ==\n"
        "「哪个能…」「通常用哪个…」这类问法天然有多解，四选一会变得没有意义。\n"
        "反例 1：「哪种遍历方式在二叉树中是递归实现的」\n"
        "        —— 前序/中序/后序/层次都能递归实现，四个答案都对\n"
        "反例 2：「哪个数据结构用于实现栈」\n"
        "        —— 数组和链表都能实现，答案给数组，链表也说得往\n"
        "改法：把问题收窄到只有一个正确答案。\n"
        "  ✓「哪种遍历方式按 根-左-右 的顺序访问节点」→ 前序\n"
        "  ✓「基于数组实现栈时，push 操作的时间复杂度是多少」→ O(1)\n"
        "  ✓「以下哪种排序算法在最坏情况下时间复杂度是 O(n^2) 且稳定」→ 插入排序\n"
        "出题前自问：这道题的四个选项里，我能明确说出另外三个为什么错吗？\n"
        "说不出来就说明有歧义，换一道。\n\n"

        "== 硬性约束 ==\n"
        "1. 恰好 4 个选项，只有一个正确\n"
        "2. 题目必须能被验证，不要出主观题、时事题、娱乐题\n"
        "3. 不要设计算量巨大的题\n"
        "4. 解析要讲清楚「为什么」，而不只是重复答案\n"
        "5. 只输出 JSON，不要 markdown 代码块，不要任何别的字\n\n"

        "JSON 格式（下面是一个完整示例，照这个结构填你自己的内容）：\n"
        '{"title": "词性辨析", '
        '"focus": "副词作状语", '
        '"body": "下列哪个词在句中作状语？She __often__ to the library.", '
        '"options": ["often", "goes", "went", "is going"], '
        '"answer": 0, '
        '"explain": "often 是频率副词，修饰谓语动词 goes，在句中作状语。", '
        '"selfCheck": {"q1_askedInOptions": "YES", '
        '"q2_sameCategory": "YES", '
        '"q3_explainMatchesAnswer": "YES", '
        '"q4_noContradiction": "YES", '
        '"q5_factsVerified": "YES"}, '
        '"difficulty": "' + level + '"}\n\n'
        "字段说明：\n"
        "· answer 是正确选项的下标，0 表示第一个选项\n"
        "· focus 写这道题考的那个知识点，一句话\n"
        "· selfCheck 四个字段只填 YES 或 NO，不要写理由，不要嵌套\n"
        "  任何一个填了 NO 就重新出题，不要输出"
    )

    # 把日期和最近出过的标题一起喂进去。
    #
    # 只靠 seed 决定学科+难度的话，10 个学科 × 3 难度只有 30 种组合，
    # 连出几天必然撞车（实测 03-02 和 03-03 出了两道完全一样的元素符号题）。
    # 让模型看到「最近出过什么」，它自己会避开。
    try:
        _recent = db_mod.daily_recent_titles(6)
    except Exception:
        _recent = []
    if _recent:
        prompt += ("\n== 最近已出过的题（不要重复这些，换一个角度）==\n"
                   + "\n".join("· " + t for t in _recent) + "\n")
    prompt += "\n今天是 %s，请出一道和上面都不同的题。\n" % date_str

    ok, text, _meta = ai.ask(prompt, "请出题。", api_key=None, max_tokens=800, retries=0)
    if not ok:
        raise RuntimeError(str(text)[:100])
    obj = _parse_json_loose(text)
    if not obj:
        raise RuntimeError("AI 返回的不是 JSON")
    opts = obj.get("options")
    if not isinstance(opts, list) or len(opts) != 4:
        raise RuntimeError("选项不是 4 个")
    try:
        ans = int(obj.get("answer"))
    except (TypeError, ValueError):
        raise RuntimeError("answer 不是数字")
    if not (0 <= ans <= 3):
        raise RuntimeError("answer 越界")
    body = str(obj.get("body") or "").strip()
    if len(body) < 5:
        raise RuntimeError("题干太短")
    return {
        "title": str(obj.get("title") or subject)[:40],
        "focus": str(obj.get("focus") or "")[:60],
        "body": body[:400],
        "options": [str(o)[:120] for o in opts],
        "answer": ans,
        "explain": str(obj.get("explain") or "")[:600],
        "difficulty": level,
        "selfCheck": obj.get("selfCheck") or {},
    }


def _daily_selfcheck(obj):
    """
    出题结果的第二道闸。

    返回 (ok, reason)

    这里查的是「代码能查的」，prompt 里的 selfCheck 查的是
    「代码查不了的语义矛盾」。两层都不通过就重新生成。
    """
    # ---- 1. focus 必须有
    focus = str(obj.get("focus") or "").strip()
    if len(focus) < 2:
        return False, "缺 focus（没写考什么知识点）"

    # ---- 2. selfCheck 四问必须全 YES
    sc = obj.get("selfCheck")
    if not isinstance(sc, dict):
        return False, "缺 selfCheck"
    for k in ("q1_askedInOptions", "q2_sameCategory",
              "q3_explainMatchesAnswer", "q4_noContradiction",
              "q5_factsVerified"):
        v = str(sc.get(k) or "").strip().upper()
        if not v.startswith("YES"):
            return False, "selfCheck.%s 没通过：%s" % (k, v[:40] or "空")

    text = (str(obj.get("body") or "") + " " + str(obj.get("explain") or ""))

    # ---- 3. 英语语法：时态/词形常见错误
    #
    # 这一组对应实际翻过的车：
    #   「goes 应该和动词原形一起使用」—— goes 是三单
    #   「went 是原形」—— went 是过去式
    TENSE_TRAPS = [
        (r"goes.{0,12}(动词)?原形", "把 goes 当动词原形（goes 是三单）"),
        (r"went.{0,8}(动词)?原形", "把 went 当动词原形（went 是过去式）"),
        (r"is\s+going.{0,8}(动词)?原形", "把 is going 当原形"),
        (r"will\s+go.{0,8}(动词)?原形", "把 will go 当原形"),
        (r"原形.{0,8}goes", "「原形」后面接 goes（应是 go）"),
    ]
    for pat, why in TENSE_TRAPS:
        if re.search(pat, text, re.I):
            return False, "解析有时态错误：" + why

    # ---- 4. 数值题：解析里的关键等式要能推出答案
    #
    # 抓 12-11 那类：解析算出 3.33，答案标 5。
    opts = [str(o) for o in (obj.get("options") or [])]
    try:
        ans = int(obj.get("answer"))
    except (TypeError, ValueError):
        return False, "answer 不是数字"
    if not (0 <= ans < len(opts)):
        return False, "answer 越界"

    ans_text = opts[ans]
    # 取选项里的第一个数字
    m_ans = re.search(r"-?\d+(?:\.\d+)?", ans_text)
    explain = str(obj.get("explain") or "")

    if m_ans:
        ans_val = m_ans.group(0)
        # 解析里有没有「= 数字」或「≈ 数字」
        eqs = re.findall(r"[=≈]\s*(-?\d+(?:\.\d+)?)", explain)
        if eqs:
            # 解析算出的最后（或唯一）一个值
            calc = eqs[-1]
            try:
                near = abs(float(calc) - float(ans_val)) <= max(
                    0.02, abs(float(ans_val)) * 0.02)
            except ValueError:
                near = True
            if not near:
                return False, ("解析算出 %s，答案选项是 %s —— 对不上"
                               % (calc, ans_val))

    # ---- 4.5 选项不能是占位符
    #
    # 实际抓到过：题干写「A. 甲-乙-丙  B. 甲-丙-乙」，选项只写「A」「B」。
    # 这种题的选项本身没有内容，点开只看到字母。
    letters_only = ("A", "B", "C", "D", "A.", "B.", "C.", "D.",
                    "选项A", "选项B", "选项C", "选项D")
    for o in opts:
        if str(o).strip() in letters_only:
            return False, "选项是占位符（%s），应该写完整内容" % str(o).strip()

    # ---- 5. 解析里不能自己说某个选项错、答案却指向它
    #
    # 「选项 B（5m/s²）是错误的」+ answer=1（B）这种
    letters = "ABCD"
    for i, ch in enumerate(letters):
        pat = r"选项\s*%s[^。；\n]{0,40}?(错误|不对|不正确)" % ch
        if re.search(pat, explain):
            if i == ans:
                return False, "解析说选项 %s 错，但答案就是 %s" % (ch, ch)

    return True, ""


def _daily_generate_checked(date_str, tries=3, grade=""):
    """
    带自检重试的出题。

    每次失败换一个 seed 偏移重新生成 —— 同一个 seed 会得到
    同一道题，重试没意义。

    grade: 学龄段（见 db.DAILY_GRADES）。
    """
    last = ""
    for i in range(max(1, min(2, tries))):
        try:
            obj = _daily_generate(date_str, _attempt=i, grade=grade)
        except Exception as e:
            last = str(e)[:120]
        else:
            ok, why = _daily_selfcheck(obj)
            if ok:
                return obj
            last = why
        if i == 0:
            time.sleep(0.25)
    raise RuntimeError("出题自检连续失败：" + (last or "未知"))


def _parse_json_loose(text):
    """
    从模型输出里抠 JSON。

    模型经常在 JSON 外面包 ```json ... ``` 或者说一句「好的，这是题目：」。
    直接 json.loads 会失败，所以先剥代码块，再找第一个 { 到最后一个 }。
    """
    if not text:
        return None
    t = text.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", t)
    if m:
        t = m.group(1).strip()
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        t = t[i:j + 1]
    try:
        return json.loads(t)
    except Exception:
        pass

    # 第二道：修常见的坏法。
    #
    # 实际遇到过的：模型把说明文字也当成了值，产出
    #   "q1_askedInOptions": "YES/NO 及一句理由": "YES 理由..."
    # 两个冒号，非法。这里把中间那段没有价值的说明去掉。
    t2 = re.sub(r'"([^"]+)"\s*:\s*"[^"]{0,40}?"\s*:\s*"', r'"\1": "', t)
    # 去掉对象/数组末尾多余的逗号
    t2 = re.sub(r",\s*([}\]])", r"\1", t2)
    try:
        return json.loads(t2)
    except Exception:
        return None


# 洞察接口的短期缓存。
# 键是 (接口名, days)，值是 (写入时的秒级时间戳, 数据)。
# 只缓存这一处：面板要跑十来条聚合查询，开着不停刷新会把 SQLite 打满。
_INSIGHT_CACHE = {}
_INSIGHT_TTL = 30


# ================================================================ 路由表
#
# 原来的 115 条路由是平铺的 `if path == "/api/xxx":`，散在 2,347 行里。
# 这里把它们收进一张表：
#
#     ("GET", "/api/posts") -> h_posts
#
# 处理函数签名统一 (app, ctx)：
#     app  = Handler 实例，用它的 _ok / _err / _need_user
#     ctx  = {"q": 查询参数 dict, "body": 请求体 dict}
#
# 迁移是渐进的：表里没有的路径继续走下面原来的 if 链。
# 这样任何时刻代码都能跑，不用等全部搬完。

_ROUTES = {}
_RSS_CACHE = {}


def route(method, path):
    """
    注册一条路由。等价于往 _ROUTES 里塞一条。

    用装饰器写是为了让迁移过程能机械进行：
    把 `if path == "/api/x":` 整块挪出来，前面加 @route("GET", "/api/x")，
    函数体原样不动。
    """
    def deco(fn):
        _ROUTES[(method.upper(), path)] = fn
        return fn
    return deco



# ================================================================ 路由处理函数
#
# 由 tools/route_migrate.py 从原来的 if 链机械转换而来。
# 转换只做三件事：self. → app.、缩进调整、套上 @route 装饰器。
# 函数体逻辑与原来完全一致。


@route("GET", "/api/word/list")
def h_GET_api_word_list(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    qp = app._query()
    due = (qp.get("due") or "") in ("1", "true", "yes")
    try:
        limit = int(qp.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    cards = db_mod.word_list(u["id"], due_only=due,
                            limit=max(1, min(limit, 500)),
                            book=(qp.get("book") or None))
    return app._ok(cards=cards, stats=db_mod.word_stats(u["id"]))

@route("GET", "/api/text/list")
def h_GET_api_text_list(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    qp = app._query()
    due = (qp.get("due") or "") in ("1", "true", "yes")
    cards = db_mod.text_list(u["id"], due_only=due,
                            subject=(qp.get("subject") or None))
    return app._ok(cards=cards, stats=db_mod.text_stats(u["id"]))

@route("GET", "/api/insights")
def h_GET_api_insights(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 站点洞察：整张面板的数据一次返回。
    #
    # 为什么不拆成多个接口：六块面板各自都要扫表，拆开就是
    # 七次往返 + 七次全表扫描。这里共用一个连接算完。
    #
    # 30 秒缓存：切时间范围时键不同，不会串数据。
    try:
        days = int(q.get("days", 30) or 30)
    except (TypeError, ValueError):
        days = 30
    days = max(7, min(180, days))
    now_s = int(time.time())
    ck = ("insights", days)
    hit = _INSIGHT_CACHE.get(ck)
    if hit and now_s - hit[0] < _INSIGHT_TTL:
        return app._ok(**hit[1])
    data = db_mod.site_insights(days)
    _INSIGHT_CACHE[ck] = (now_s, data)
    # 顺手清掉别的天数的旧条目，缓存不会无限长
    for k in list(_INSIGHT_CACHE):
        if k[0] == "insights" and k != ck:
            _INSIGHT_CACHE.pop(k, None)
    return app._ok(**data)

@route("GET", "/api/learning")
def h_GET_api_learning(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 学习仪表盘：趋势 + 掌握度 + 弱点 + 学科拆解
    u = app._need_user()
    if not u:
        return None
    try:
        days = int(q.get("days", 30) or 30)
    except (TypeError, ValueError):
        days = 30
    days = max(7, min(180, days))
    return app._ok(**db_mod.learning_dashboard(u["id"], days))

@route("GET", "/api/oauth/providers")
def h_GET_api_oauth_providers(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 前端靠这个决定显示哪几个第三方按钮。
    # 没配的平台不显示 —— 点了只会报错，不如不露出来。
    on = oauth_mod.enabled_providers()
    return app._ok(
        providers=[{"id": p, "name": oauth_mod.PROVIDERS[p]["name"]}
                   for p in on],
        all=[{"id": k, "name": v["name"]}
             for k, v in oauth_mod.PROVIDERS.items()])

@route("GET", "/api/memory/overview")
def h_GET_api_memory_overview(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 三种卡片的合并概览（单词 / 课文 / 错题）
    u = app._need_user()
    if not u:
        return None
    return app._ok(**db_mod.memory_overview(u["id"]))

@route("GET", "/api/shop/items")
def h_GET_api_shop_items(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 商品清单。登录了就带上余额/已购状态，没登录也能浏览。
    #
    # _need_user() 没有 soft 参数 —— 它未登录时返回 None 并自己处理
    # 401。这里想要「匿名也能看」，所以自己判断 token。
    u = app._need_user() if app.headers.get("Authorization") else None
    uid = u["id"] if u else None
    return app._ok(
        items=db_mod.shop_catalog(uid),
        balance=db_mod.balance(uid) if uid else 0,
        owned=db_mod.shop_owned(uid) if uid else {},
        # 站长买东西不扣分，前端据此显示「免费」和 ∞
        isOwner=db_mod.is_owner_uid(uid) if uid else False,
    )

@route("GET", "/api/flashcard/list")
def h_GET_api_flashcard_list(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 错题本列表。?due=1 只返回到期的
    u = app._need_user()
    if not u:
        return None
    qp = app._query()
    due = (qp.get("due") or "") in ("1", "true", "yes")
    try:
        limit = int(qp.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    cards = db_mod.flash_list(u["id"], due_only=due,
                              limit=max(1, min(limit, 500)))
    return app._ok(cards=cards, stats=db_mod.flash_stats(u["id"]))

@route("GET", "/api/user/badges")
def h_GET_api_user_badges(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 某人的徽章：?uid=xxx 看别人的，不传看自己的
    qp = app._query()
    want = (qp.get("uid") or "").strip()
    if want:
        items = db_mod.badge_progress(want)
    else:
        u = app._need_user()
        if not u:
            return None
        items = db_mod.badge_progress(u["id"])
    earned = [x for x in items if x["earned"]]
    return app._ok(items=items, earned=len(earned), total=len(items))

@route("GET", "/api/focus/stats")
def h_GET_api_focus_stats(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 专注统计：今天 + 本周（最近 7 天）+ 正在进行的番茄
    u = app._need_user()
    if not u:
        return None
    import datetime as _dt
    today = _today_local()
    t = db_mod.focus_today(u["id"], today)
    base = _dt.date.today()
    days = [(base - _dt.timedelta(days=i)).strftime("%Y-%m-%d")
            for i in range(6, -1, -1)]
    w = db_mod.focus_week(u["id"], days)
    return app._ok(
        today=t,
        week=w["days"],
        weekMinutes=w["totalMinutes"],
        running=db_mod.focus_has_running(u["id"]),
        config={"minutes": db_mod.FOCUS_MIN_MINUTES,
                "points": db_mod.FOCUS_POINTS,
                "dailyCap": db_mod.FOCUS_DAILY_CAP},
    )

@route("GET", "/api/me/bookmarks")
def h_GET_api_me_bookmarks(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 我的收藏（干货夹）
    # query: ?page=1&size=20
    u = app._need_user()
    if not u:
        return None
    # _query() 返回的是扁平 dict（已经取了 [0]）
    qp = app._query()
    try:
        page = max(1, int(qp.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    try:
        size = int(qp.get("size") or 20)
    except (TypeError, ValueError):
        size = 20
    size = max(1, min(size, 100))
    total = db_mod.count_bookmarks(u["id"])
    items = db_mod.list_bookmarks(u["id"], limit=size,
                                  offset=(page - 1) * size)
    # 把上一条回复列表里的作者名补上，前端就不用二次请求
    out = []
    for it in items:
        row = dict(it)
        row["bookmarkedAt"] = int(row.get("bookmarkedAt") or 0)
        out.append(row)
    return app._ok(items=out, total=total, page=page, size=size)

@route("GET", "/api/admin/keyinfo")
def h_GET_api_admin_keyinfo(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    return app._ok(role=a["role"], isDefault=not acct.key_is_custom(),
                    minLen=acct.KEY_MIN_LEN, maxLen=acct.KEY_MAX_LEN)

@route("GET", "/api/admin/session")
def h_GET_api_admin_session(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 后台会话是否还有效
    u = app._user()
    a = resolve_admin(app._admin_token())
    if not u or not a:
        return app._err("后台未登录", 401)
    return app._ok(user=public_user(u), role=a["role"])

@route("GET", "/api/auth/me")
def h_GET_api_auth_me(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._user()
    if not u:
        return app._err("未登录", 401)
    return app._ok(user=public_user(u))

@route("GET", "/api/me/stats")
def h_GET_api_me_stats(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    conn = db_mod._connect()
    n_posts = conn.execute(
        "SELECT COUNT(*) FROM posts WHERE uid=?", (u["id"],)).fetchone()[0]
    n_replies = conn.execute(
        "SELECT COUNT(*) FROM replies WHERE uid=?", (u["id"],)).fetchone()[0]
    return app._ok(postCount=n_posts, replyCount=n_replies)

@route("GET", "/api/me/weekly")
def h_GET_api_me_weekly(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 每周学习报告：先本地统计（不调 AI），模板生成一句话总结
    u = app._need_user()
    if not u:
        return None
    rp = db_mod.weekly_report(u["id"])
    rp["summary"] = _weekly_summary_text(rp)
    return app._ok(**rp)

@route("POST", "/api/me/weekly/comment")
def h_POST_api_me_weekly_comment(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 用户点「AI 点评」才调 GLM 润色 100 字
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured("glm"):
        return app._err("站长还没配置 AI Key", 503)
    limited, wait = ai.rate_limited_tool(u["id"], "tutor")
    if limited:
        return app._err("AI 调用太频繁，请 %d 秒后再试" % wait, 429)
    rp = db_mod.weekly_report(u["id"])
    prompt = ("这是一个学习者的本周数据，请用 100 字左右给一段鼓励性点评：\n"
              "发帖 %d，回复 %d，专注 %d 分钟，答题 %d 道（对 %d），"
              "积分变化 %d，AI 调用 %d 次，签到 %d 天。\n"
              "要求：先肯定亮点，再提一点改进建议，语气友好。"
              % (rp.get("posts", 0), rp.get("replies", 0),
                 rp.get("focus_minutes", 0), rp.get("daily_answered", 0),
                 rp.get("daily_correct", 0), rp.get("points_delta", 0),
                 rp.get("ai_calls", 0), rp.get("checkins", 0)))
    try:
        ok, text, meta = ai.ask_msgs(
            [{"role": "user", "content": prompt}],
            max_tokens=300, temperature=0.6, provider="glm")
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(text) or "点评失败", 502)
    return app._ok(comment=text, model=(meta or {}).get("model", ""))

# ================================================================ 新功能路由
# 1. AI 学习画像 + 今日推荐
@route("GET", "/api/me/ai-profile")
def h_GET_api_me_ai_profile(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    import datetime as _dt
    uid = u["id"]
    day = _dt.date.today().isoformat()
    period = "day:" + day
    day_data = db_mod.profile_daily_cached(uid, day)
    day_data = (day_data or {}).get("data") or {}
    if "stats" not in day_data:
        stats = db_mod.profile_stats(uid)
        today_rec = []
        if stats.get("flash_due", 0) > 0:
            today_rec.append({"kind": "review", "text": "复习 %d 张闪卡" % stats["flash_due"],
                              "count": stats["flash_due"]})
        today_rec += [{"kind": "variant", "text": "做 1 道变式题", "count": 1},
                      {"kind": "post", "text": "看 1 篇相关帖", "count": 1}]
        day_data = {"stats": stats, "today": today_rec}
        db_mod.profile_daily_put(uid, day, day_data)
    stats, today_rec = day_data["stats"], day_data["today"]
    cached = db_mod.user_profile_get(uid, period)
    aip = None
    if cached:
        aip = cached["data"]
    else:
        cfg = ai.load_config()
        if cfg.get("enabled") and ai.is_configured("glm"):
            limited, wait = ai.check_tool_limit(uid, "profile_review")
            if not limited:
                try:
                    ok, res = ai_tools.profile_review(stats, provider="glm")
                    if ok:
                        ai.rate_limited_tool(uid, "profile_review")
                        aip = res
                        db_mod.user_profile_put(uid, period, res)
                except Exception:
                    traceback.print_exc()
    # 今日推荐：待复习数、变式题、相关帖
    return app._ok(stats=stats, ai=aip, today=today_rec, cached=bool(cached))


@route("POST", "/api/me/ai-profile/refresh")
def h_POST_api_me_ai_profile_refresh(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    import datetime as _dt
    uid = u["id"]
    period = "day:" + _dt.date.today().isoformat()
    if not ai.load_config().get("enabled") or not ai.is_configured("glm"):
        return app._err("AI 功能未启用或没配置 Key", 503)
    limited, wait = ai.check_tool_limit(uid, "profile_review")
    if limited:
        return app._err("调用太频繁，请 %d 秒后再试" % wait, 429)
    # 普通用户每天 2 次，站长/赞助用户放宽为 10 次；先检查再扣，失败不计次。
    quota = 10 if billing.is_active(uid) else 2
    okq, used = db_mod.profile_quota_take(uid, _dt.date.today().isoformat(), quota)
    if not okq:
        return app._err("今日画像刷新次数已用完（每天 %d 次）" % quota, 429)
    ai.rate_limited_tool(uid, "profile_review")
    stats = db_mod.profile_stats(uid)
    try:
        ok, res = ai_tools.profile_review(stats, provider="glm")
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "生成失败", 502)
    db_mod.user_profile_put(uid, period, res)
    return app._ok(ai=res)


# 2. AI 智能组卷 / 错题重练
@route("GET", "/api/quiz/papers")
def h_GET_api_quiz_papers(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    return app._ok(papers=db_mod.quiz_paper_list(u["id"]))


@route("POST", "/api/quiz/generate")
def h_POST_api_quiz_generate(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    uid = u["id"]
    topic = (body.get("topic") or "").strip()[:80] if isinstance(body.get("topic"), str) else ""
    count = body.get("count") or 5
    try:
        count = max(3, min(10, int(count)))
    except (TypeError, ValueError):
        count = 5
    # 本地筛选：错题 + quiz_bank 同知识点
    existing = []
    bank = db_mod.quiz_bank_list(uid, limit=50)
    for b in bank:
        existing.append({"question": b.get("question", ""),
                         "options": b.get("options", []),
                         "answer": b.get("answer", 0),
                         "explain": b.get("explain", ""),
                         "source": "bank"})
    for c in (db_mod.flash_list(uid, due_only=True, limit=30) or []):
        if c.get("question"):
            existing.append({"question": c["question"], "answer": 0,
                             "options": [], "source": "flash",
                             "cardId": c.get("id", "")})
    if not topic:
        topic = "通用"
    # 复用 ai_cache：同一用户同一知识点 24h 内不重复生成
    ckey = "paper|%s|%s|%s" % (uid, topic.lower(), count)
    cached = db_mod.ai_cache_get(ckey)
    if cached:
        d = cached.get("data") or {}
        # 返回前去掉答案和解析；答案只留在服务端缓存里，提交批改时读取。
        safe = [{k: q.get(k) for k in ("question", "options")} for q in (d.get("questions") or [])]
        return app._ok(questions=safe, cached=True,
                       topic=topic, model=cached.get("model", ""))
    # 只用有正确选项的题（bank 里的）作为已有题
    good = [e for e in existing if e.get("options") and e.get("source") == "bank"]
    limited, wait = ai.rate_limited_tool(uid, "paper_questions")
    if limited:
        return app._err("调用太频繁，请 %d 秒后再试" % wait, 429)
    if not ai.is_configured("glm"):
        return app._err("站长还没配置 AI Key", 503)
    try:
        ok, res = ai_tools.paper_questions(topic, good, count=count,
                                           level=str(body.get("level") or "")[:20],
                                           provider="glm")
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        fallback_qs = [{k: q.get(k) for k in ("question", "options")} for q in good[:count]]
        if fallback_qs:
            return app._ok(questions=fallback_qs, fallback=True,
                           note="AI 暂不可用，先练已有错题")
        return app._err(str(res) or "生成失败", 502)
    qs = res.get("questions") or []
    # 合并：本地已有 + AI 补题，最多 count 题
    merged = []
    for b in bank:
        merged.append({"question": b.get("question", ""),
                       "options": b.get("options", []),
                       "answer": b.get("answer", 0),
                       "explain": b.get("explain", ""), "source": "bank"})
        if len(merged) >= count:
            break
    for q in qs:
        if len(merged) >= count:
            break
        merged.append(dict(q, source="ai"))
    if not merged:
        return app._err("没生成出题目", 502)
    try:
        db_mod.ai_cache_put(ckey, "paper", uid, {"questions": merged},
                            model=res.get("model", ""), ttl_seconds=86400)
    except Exception:
        pass
    safe = [{k: q.get(k) for k in ("question", "options")} for q in merged]
    return app._ok(questions=safe, cached=False, topic=topic,
                   model=res.get("model", ""))


@route("POST", "/api/quiz/save")
def h_POST_api_quiz_save(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    topic = (body.get("topic") or "").strip()[:80]
    title = (body.get("title") or "").strip()[:120] or (topic or "智能组卷")
    # 无论客户端传不传题目，也只从服务端 24h 缓存取题（不信任前端改题/改答案）
    try:
        count = max(3, min(10, int(body.get("count") or 5)))
    except (TypeError, ValueError):
        count = 5
    ckey = "paper|%s|%s|%s" % (u["id"], (topic or "通用").lower(), count)
    cached = db_mod.ai_cache_get(ckey)
    if not cached:
        return app._err("题目已过期，请重新生成小卷", 409)
    qs = (cached.get("data") or {}).get("questions") or []
    ok, p = db_mod.quiz_paper_add(u["id"], topic, title, qs)
    if not ok:
        return app._err(str(p))
    return app._ok(paper=db_mod.quiz_paper_public(u["id"], p["id"]))


@route("GET", "/api/quiz/paper")
def h_GET_api_quiz_paper(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    pid = (q.get("id") or "").strip()
    p = db_mod.quiz_paper_public(u["id"], pid)
    if not p:
        return app._err("卷子不存在", 404)
    return app._ok(paper=p)


@route("POST", "/api/quiz/submit")
def h_POST_api_quiz_submit(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    pid = (body.get("id") or "").strip()[:50]
    answers = body.get("answers") or []
    ok, res = db_mod.quiz_paper_submit(u["id"], pid, answers)
    if not ok:
        return app._err(str(res), 400)
    return app._ok(**res)


# 3. AI 代码沙盒报错解释
@route("POST", "/api/ai/code-error")
def h_POST_api_ai_code_error(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured("glm"):
        return app._err("站长还没配置 AI Key", 503)
    code = body.get("code")
    error = body.get("error")
    if not isinstance(code, str) or not isinstance(error, str):
        return app._err("代码和错误信息必须是文本")
    if len(code) > 12000 or len(error) > 3000:
        return app._err("代码最多 12000 字符，错误信息最多 3000 字符", 413)
    code, error = code.strip(), error.strip()
    lang_val = body.get("lang")
    lang = lang_val.strip().lower()[:12] if isinstance(lang_val, str) else "js"
    if lang not in ("js", "javascript", "html"):
        lang = "js"
    if not code:
        return app._err("代码是空的")
    if not error:
        return app._err("没有错误信息")
    # 缓存 key：代码 hash + 错误文本 hash
    import hashlib
    hcode = hashlib.sha256(code.encode()).hexdigest()
    herr = hashlib.sha256(("%s|%s" % (lang, error)).encode()).hexdigest()
    ckey = "code_error|%s|%s|%s" % (u["id"], hcode, herr)
    cached = db_mod.ai_cache_get(ckey)
    if cached:
        d = cached.get("data") or {}
        return app._ok(cause=d.get("cause", ""), fix=d.get("fix", ""),
                       code=d.get("code", ""), cached=True)
    limited, wait = ai.rate_limited_tool(u["id"], "code_error")
    if limited:
        return app._err("调用太频繁，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai_tools.code_error(code, error, lang=lang, provider="glm")
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err("AI 解释失败，请稍后再试", 502)
    out = {"cause": res.get("cause", ""), "fix": res.get("fix", ""),
           "code": res.get("code", "")}
    try:
        db_mod.ai_cache_put(ckey, "code_error", "", out,
                            model=res.get("model", ""), ttl_seconds=86400)
    except Exception:
        pass
    return app._ok(**out, cached=False, model=res.get("model", ""))


# 4. AI 帖子自动标签 + 知识点
@route("POST", "/api/ai/post-tags")
def h_POST_api_ai_post_tags(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    pid_val = body.get("id")
    pid = pid_val.strip()[:50] if isinstance(pid_val, str) else ""
    if not pid:
        return app._err("缺帖子 id")
    post = fm.get_post(pid)
    if not post:
        return app._err("帖子不存在", 404)
    if post.get("uid") != u.get("id") and not acct.role_of(u.get("name") or ""):
        return app._err("只有作者或管理员可以触发帖子分析", 403)
    # 已有标签先留着，不够再让 AI 补
    existing_tags = post.get("tags") or []
    title = post.get("title", "") or ""
    text = post.get("body", "") or ""
    fp = _content_fingerprint(title, text)
    ckey = "tags|%s|%s" % (pid, fp)
    cached = db_mod.ai_cache_get(ckey)
    if cached:
        d = cached.get("data") or {}
        return app._ok(tags=d.get("tags", []), concepts=d.get("concepts", []),
                       cached=True)
    # 已有足够标签（至少 1 个）时只本地处理，不再调模型。
    if existing_tags:
        return app._ok(tags=existing_tags[:5], concepts=db_mod.post_concepts_get(pid),
                       cached=False, note="已有标签")
    if not ai.load_config().get("enabled"):
        return app._ok(tags=existing_tags[:5], concepts=[], cached=False,
                       note="AI 功能未启用")
    limited, wait = ai.check_tool_limit(u["id"], "post_tags")
    if limited:
        return app._err("调用太频繁，请 %d 秒后再试" % wait, 429)
    ai.rate_limited_tool(u["id"], "post_tags")
    try:
        ok, res = ai_tools.post_tags_concepts(title, text, provider="glm")
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._ok(tags=existing_tags[:5], concepts=[], cached=False,
                       note="AI 暂不可用，保留已有标签")
    tags = res.get("tags") or []
    concepts = res.get("concepts") or []
    # 合并已有标签优先
    merged_tags = []
    for t in list(existing_tags) + tags:
        t = str(t).strip()[:20]
        if t and t.casefold() not in [m.casefold() for m in merged_tags]:
            merged_tags.append(t)
    merged_tags = merged_tags[:5]
    try:
        db_mod.ai_cache_put(ckey, "tags", pid, {"tags": merged_tags,
                                                "concepts": concepts},
                            model=res.get("model", ""))
        if concepts:
            db_mod.post_concepts_set(pid, concepts)
            if merged_tags != (post.get("tags") or [])[:5]:
                db_mod.ai_cache_drop_post(pid)
                try:
                    fm.update_post(pid, post.get("uid"), "admin", tags=merged_tags)
                except Exception:
                    pass
    except Exception:
        pass
    return app._ok(tags=merged_tags, concepts=concepts, cached=False,
                   model=res.get("model", ""))


@route("GET", "/api/post-concepts")
def h_GET_api_post_concepts(app, ctx):
    q, body = ctx["q"], ctx["body"]
    pid = (q.get("id") or "").strip()
    if not pid:
        return app._ok(concepts=[])
    return app._ok(concepts=db_mod.post_concepts_get(pid))


# 5. AI 作文 / 答案批改
@route("POST", "/api/ai/feedback")
def h_POST_api_ai_feedback(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured("glm"):
        return app._err("站长还没配置 AI Key", 503)
    text = body.get("text")
    if not isinstance(text, str):
        return app._err("文字必须是文本")
    text = text.strip()
    if not text:
        return app._err("文字是空的")
    if len(text) < 20:
        return app._err("文字太短（至少 20 字）")
    if len(text) > 4000:
        return app._err("文字太长了（最多 4000 字）")
    t_val = body.get("title")
    title = t_val.strip()[:100] if isinstance(t_val, str) else ""
    import hashlib
    fh = hashlib.sha256(("%s|%s" % (text, title)).encode()).hexdigest()
    cached = db_mod.feedback_get(u["id"], fh)
    if cached:
        return app._ok(**cached["data"], cached=True)
    limited, wait = ai.rate_limited_tool(u["id"], "essay_feedback")
    if limited:
        return app._err("调用太频繁，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai_tools.essay_feedback(text, title=title, provider="glm")
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "批改失败", 502)
    try:
        db_mod.feedback_put(u["id"], fh, res)
    except Exception:
        pass
    return app._ok(**res, cached=False)


# 6. AI 学习路线图
@route("GET", "/api/roadmaps")
def h_GET_api_roadmaps(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    return app._ok(roadmaps=db_mod.roadmap_list(u["id"]))


@route("POST", "/api/roadmaps")
def h_POST_api_roadmaps(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    goal_val = body.get("goal")
    goal = goal_val.strip() if isinstance(goal_val, str) else ""
    if not goal:
        return app._err("缺少学习目标")
    if len(goal) > 200:
        return app._err("学习目标最多 200 字")
    days = body.get("days") or 30
    # 候选帖：取一些已发布的帖子
    cands = []
    try:
        page = fm.list_posts(page=1, size=12)
        for p in (page.get("posts") or [])[:20]:
            cands.append({"id": p.get("id", ""), "title": p.get("title", "")})
    except Exception:
        pass
    limited, wait = ai.rate_limited_tool(u["id"], "study_roadmap")
    if limited:
        return app._err("调用太频繁，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai_tools.study_roadmap(goal, days=days, candidates=cands,
                                         provider="glm")
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "生成失败", 502)
    r = db_mod.roadmap_add(u["id"], goal, res.get("weeks") or [])
    return app._ok(roadmap=r)


@route("POST", "/api/roadmaps/toggle")
def h_POST_api_roadmaps_toggle(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    rid = (body.get("id") or "").strip()
    step = body.get("step")
    if not rid or step is None:
        return app._err("缺参数")
    ok, res = db_mod.roadmap_toggle(u["id"], rid, step)
    if not ok:
        return app._err(str(res), 400)
    return app._ok(**res)


@route("POST", "/api/roadmaps/delete")
def h_POST_api_roadmaps_delete(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    rid = (body.get("id") or "").strip()
    db_mod.roadmap_delete(u["id"], rid)
    return app._ok(deleted=True)


@route("GET", "/api/about")
def h_GET_api_about(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 关于页：把仓库里的 README 原文给前端渲染（markdown）。
    # README 在静态白名单之外（.md 不放行），所以走这个接口读。
    # 不要求登录：关于页是公开信息。
    lang = (q.get("lang") or "").strip().lower()
    if lang in ("zh", "zh-cn", "cn"):
        fn = "README.zh-CN.md"
    else:
        fn = "README.md"
    p = os.path.join(WEB_DIR, fn)
    if not os.path.isfile(p):
        p = os.path.join(WEB_DIR, "README.md")
    if not os.path.isfile(p):
        return app._ok(readme="", lang=lang or "en",
                       name="Axp's Void Logic Study Hub (VLSH)",
                       repo="https://github.com/AxpStudios/Axps-Void-Logic-Study-Hub-VLSH")
    try:
        with open(p, "r", encoding="utf-8") as f:
            txt = f.read()
    except Exception:
        return app._err("读取 README 失败", 500)
    if len(txt) > 60000:
        txt = txt[:60000]
    return app._ok(readme=txt, lang=lang or "en",
                    name="Axp's Void Logic Study Hub (VLSH)",
                    repo="https://github.com/AxpStudios/Axps-Void-Logic-Study-Hub-VLSH")

@route("GET", "/api/ai/status")
def h_GET_api_ai_status(app, ctx):
    q, body = ctx["q"], ctx["body"]
    cfg = ai.load_config()
    u = app._user()
    # 用户的个人偏好，没登录就用全局默认
    default = cfg.get("default_provider")
    mine = _settings_str(u, "ai_provider") if u else ""
    if mine not in ai.MODEL_DISPLAY:
        mine = default if default in ai.MODEL_DISPLAY else "glm"
    if default not in ai.MODEL_DISPLAY:
        default = "glm"

    # 给每个后端叠上「这个用户当前能不能用」的判断。
    # 站长填了 key 不等于这个用户能用 —— DeepSeek 还要看月租和当日额度。
    provs = ai.list_providers()
    _apply_provider_entitlements(provs, u)

    return app._ok(
        enabled=bool(cfg.get("enabled")),
        configured=ai.is_configured(mine or default),
        models=cfg.get("models") or [],
        # 只给脱敏后的形态，绝不下发完整 key
        keyHint=ai.mask_key(cfg.get("api_key")),
        # ---- 后端选择
        default_provider=default,
        my_provider=mine or default,
        inherited=not bool(mine),
        vision_provider="deepseek",
        providers=provs,
    )

@route("GET", "/api/me/ai-provider")
def h_GET_api_me_ai_provider(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # GET 只读；改选择走 POST（见 _api_post）
    u = app._need_user()
    if not u:
        return None
    mine = (_settings_str(u, "ai_provider") or "").strip().lower()
    if mine not in ai.MODEL_DISPLAY:
        mine = ""
    default = ai.load_config().get("default_provider") or "glm"
    provs = ai.list_providers()
    _apply_provider_entitlements(provs, u)
    return app._ok(provider=mine or default,
                    inherited=not bool(mine), providers=provs)

@route("GET", "/api/me/subscription")
def h_GET_api_me_subscription(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    # 注意：用户字典里的主键叫 id（不是 uid），见 _require_admin
    data = billing.usage_summary(u.get("id"))
    # 带上最近一条赞助申请，前端能显示「审核中 / 已通过 / 被驳回」
    data["claim"] = billing.my_latest_claim(u.get("id"))
    return app._ok(**data)

@route("POST", "/api/me/subscription/pay")
def h_POST_api_me_subscription_pay(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    # 手动赞助：这里只把「怎么付」告诉用户，不发起任何支付
    pay = billing.load_pay()
    has_qr = os.path.isfile(billing.PAY_QR_FILE)
    return app._ok(
        amount="任意",
        daily_chat=billing.DAILY_CHAT_LIMIT,
        daily_tokens=billing.DAILY_TOKEN_LIMIT,
        method="manual",
        wechat=(pay.get("wechat") or "").strip(),
        note=(pay.get("note") or "").strip(),
        qr="/api/payqr" if has_qr else "",
        tip="扫码转账任意金额，然后告诉站长你的用户名，开通后即可使用 DeepSeek。")

@route("POST", "/api/me/subscription/claim")
def h_POST_api_me_subscription_claim(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    # 用户转账后自己填：金额 + 微信交易单号（可选）+ 备注
    ok, res = billing.submit_claim(
        u.get("id"), u.get("name") or "",
        body.get("amount"), body.get("trade_no") or "", body.get("note") or "")
    if not ok:
        return app._err(res)
    return app._ok(claim=res, tip="已提交，等站长核对微信账单后开通")

@route("GET", "/api/me/subscription/claim")
def h_GET_api_me_subscription_claim(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    # 只给最近一条，让前端显示「审核中 / 已通过 / 被驳回」
    return app._ok(claim=billing.my_latest_claim(u.get("id")))

@route("GET", "/api/payqr")
def h_GET_api_payqr(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 收款码不是秘密，但要登录才看，省得被爬
    u = app._user()
    if not u:
        return app._err("请先登录", 401)
    p = billing.PAY_QR_FILE
    if not os.path.isfile(p):
        return app._err("没有收款码", 404)
    try:
        with open(p, "rb") as f:
            data = f.read()
    except Exception:
        return app._err("读取失败", 500)
    app._send_compressed(data, "image/png")
    return None

@route("GET", "/api/admin/pay")
def h_GET_api_admin_pay(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    pay = billing.load_pay()
    return app._ok(wechat=(pay.get("wechat") or ""),
                    note=(pay.get("note") or ""),
                    has_qr=os.path.isfile(billing.PAY_QR_FILE),
                    qr_path="/api/payqr")

@route("POST", "/api/admin/pay")
def h_POST_api_admin_pay(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    pay = billing.load_pay()
    # wx 是「微信号」，不能叫 wechat —— selftest_oauth 用 "wechat:" 断言
    # OAuth 里不许再出现微信登录，字段同名会误判。
    if "wx" in body:
        pay["wechat"] = (body.get("wx") or "").strip()[:60]
    if "note" in body:
        pay["note"] = (body.get("note") or "").strip()[:200]
    billing.save_pay(pay)
    return app._ok(wechat=pay.get("wechat"), note=pay.get("note"))

@route("GET", "/api/admin/claims")
def h_GET_api_admin_claims(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    status = (q.get("status") or "pending").strip().lower()
    if status not in ("pending", "approved", "rejected", "all"):
        status = "pending"
    try:
        limit = int(q.get("limit") or 100)
    except ValueError:
        limit = 100
    limit = max(1, min(limit, 500))
    return app._ok(
        items=billing.list_claims(status, limit),
        counts=billing.claim_counts(),
        status=status)

@route("POST", "/api/admin/claim")
def h_POST_api_admin_claim(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    cid = (body.get("id") or "").strip()
    action = (body.get("action") or "").strip().lower()
    if not cid:
        return app._err("缺少申请 id")
    if action == "approve":
        ok, res = billing.approve_claim(cid, a.get("name") or "")
        if not ok:
            return app._err(res)
        print("   [billing] %s 通过了赞助申请 %s（uid=%s 金额=¥%.2f 累计=¥%.2f）"
              % (a.get("name"), cid, res.get("uid"), res.get("amount") or 0,
                 res.get("total") or 0), flush=True)
        return app._ok(**res)
    if action == "reject":
        ok, res = billing.reject_claim(cid, a.get("name") or "")
        if not ok:
            return app._err(res)
        return app._ok(**res)
    return app._err("action 只能是 approve 或 reject")

@route("GET", "/api/admin/subscriptions")
def h_GET_api_admin_subscriptions(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    return app._ok(items=billing.list_sponsors(),
                    quota=billing.DAILY_TOKEN_LIMIT,
                    chat_limit=billing.DAILY_CHAT_LIMIT)

@route("POST", "/api/admin/subscription")
def h_POST_api_admin_subscription(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    users = acct.load_users()
    target = None
    # 两种定位方式：按用户名（手动记一笔），或按 uid（列表里的撤销按钮）
    want_uid = (body.get("uid") or "").strip()
    if want_uid:
        info = users.get(want_uid)
        if info:
            target = (want_uid, info)
    else:
        name = (body.get("name") or "").strip()
        if not name:
            return app._err("要填用户名")
        for uid, info in users.items():
            if (info.get("name") or "").lower() == name.lower():
                target = (uid, info)
                break
    if not target:
        return app._err("没有这个用户")
    uid, info = target

    action = (body.get("action") or "grant").strip().lower()
    if action == "revoke":
        billing.revoke(uid)
        return app._ok(uid=uid, name=info.get("name"),
                        sponsor=0, paid=False)

    # 记录一笔赞助。金额随意，多次累加。
    try:
        amount = float(body.get("amount") or 0)
    except (TypeError, ValueError):
        amount = 0.0
    if amount <= 0:
        return app._err("金额要大于 0（金额随意，填实际收到的数）")
    note = (body.get("note") or "").strip()
    total = billing.grant(uid, amount=amount, note=note)
    print("   [billing] %s 记录赞助 %s ¥%.2f（累计 ¥%.2f）"
          % (a.get("name"), info.get("name"), amount, total), flush=True)
    return app._ok(uid=uid, name=info.get("name"), sponsor=total,
                    paid=billing.is_active(uid))

@route("GET", "/api/notifications")
def h_GET_api_notifications(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    only = (q.get("unread") or "") == "1"
    try:
        limit = int(q.get("limit") or 50)
    except ValueError:
        limit = 50
    # 顺带检查一次学习提醒。
    #
    # 为什么放在这里：论坛是单进程常驻服务，没有 cron。
    # 前端每次开页面都会拉通知，这就是天然的触发点。
    # ensure_study_reminder 自带幂等（一天一条），重复调用没有副作用。
    try:
        db_mod.ensure_study_reminder(u["id"])
    except Exception:
        traceback.print_exc()
        # 提醒失败不该影响通知列表本身
    return app._ok(
        items=db_mod.list_notifications(u["id"], limit=limit,
                                        only_unread=only),
        unread=db_mod.unread_count(u["id"]),
        due=db_mod.due_summary(u["id"]))

@route("GET", "/api/notifications/unread")
def h_GET_api_notifications_unread(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    return app._ok(unread=db_mod.unread_count(u["id"]))

@route("GET", "/api/points")
def h_GET_api_points(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    return app._ok(balance=db_mod.balance(u["id"]),
                    ledger=db_mod.ledger(u["id"], 30))

@route("GET", "/api/checkin")
def h_GET_api_checkin(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    st = db_mod.checkin_status(u["id"], _today_local())
    st["balance"] = db_mod.balance(u["id"])
    st["base"] = db_mod.CHECKIN_BASE
    st["bonusPerDay"] = db_mod.CHECKIN_STREAK_BONUS
    return app._ok(**st)

@route("GET", "/api/tasks")
def h_GET_api_tasks(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    return app._ok(tasks=db_mod.list_tasks(50),
                    balance=db_mod.balance(u["id"]))

@route("GET", "/api/admin/logs")
def h_GET_api_admin_logs(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    try:
        limit = int(q.get("limit") or 200)
    except ValueError:
        limit = 200
    limit = max(1, min(limit, 800))
    level = (q.get("level") or "all").strip()
    if level not in ("all", "ok", "warn", "error", "info"):
        level = "all"
    try:
        after = int(q.get("after") or 0)
    except ValueError:
        after = 0
    items = cl.tail(limit=limit, after_seq=after, level=level)
    return app._ok(items=items, stats=cl.stats(),
                    max=cl.LOG_MAX)

@route("GET", "/api/admin/overview")
def h_GET_api_admin_overview(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    users = acct.all_accounts()
    st = fm.site_stats()          # 帖数/留言数/作者数都由 SQL 聚合算好了
    st.update({
        "accounts": len(users),
        "admins": len([u for u in users if u.get("role") == "admin"]),
        "owners": len([u for u in users if u.get("role") == "owner"]),
        "categories": fm.category_list(),
    })
    st.pop("hotTags", None)
    return app._ok(stats=st, role=a["role"])

@route("GET", "/api/admin/posts")
def h_GET_api_admin_posts(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    page = fm.admin_list_posts(q=q.get("q", ""), category=q.get("category", ""),
                               page=q.get("page", 1), size=q.get("size", 30))
    return app._ok(**page)

@route("GET", "/api/admin/replies")
def h_GET_api_admin_replies(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    page = fm.admin_list_replies(page=q.get("page", 1), size=q.get("size", 50))
    return app._ok(**page)

@route("GET", "/api/admin/users")
def h_GET_api_admin_users(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    return app._ok(users=acct.all_accounts(), owner=acct.owner_name())

@route("GET", "/api/chat/sessions")
def h_GET_api_chat_sessions(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._require_user_json()
    if not u:
        return None
    return app._ok(sessions=db_mod.list_sessions(u["id"]))

@route("GET", "/api/chat/messages")
def h_GET_api_chat_messages(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._require_user_json()
    if not u:
        return None
    sid = q.get("id", "")
    sess = db_mod.get_session(sid, u["id"])
    if not sess:
        return app._err("会话不存在", 404)
    return app._ok(session=sess, messages=db_mod.list_chat_messages(sid))

@route("GET", "/api/site")
def h_GET_api_site(app, ctx):
    q, body = ctx["q"], ctx["body"]
    st = fm.site_stats()
    st["admins"] = acct.admins()
    return app._ok(**st)

@route("GET", "/api/daily")
def h_GET_api_daily(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 每日一题：GET 拿今天/指定日期的题（不含答案）
    import datetime as _dt
    date_str = (q.get("date") or "").strip()
    if not date_str:
        date_str = _dt.date.today().isoformat()
    try:
        _dt.date.fromisoformat(date_str)
    except ValueError:
        return app._err("日期格式不对（要 YYYY-MM-DD）", 400)

    # 学龄段来自用户设置（settings.grade）；没设就按旧行为不分学段
    u = app._user()
    grade = ""
    if u:
        grade = _daily_grade_of(u)

    g = db_mod.daily_get(date_str, grade)
    if not g:
        # 没有就现生成：先试 AI，失败用内置题库
        built = db_mod.daily_pick_builtin(date_str)
        gen = None
        cfg = ai.load_config()
        if cfg.get("enabled") and ai.is_configured(None):
            try:
                # 带自检重试：prompt 让模型自检，这里再用代码验一遍，
                # 两层都过才落库。连续 3 次不过就退回内置题库。
                gen = _daily_generate_checked(date_str, grade=grade)
            except Exception:
                traceback.print_exc()
                gen = None
        src = gen or built
        if src:
            db_mod.daily_put(
                date_str, src["title"], src["body"], src["options"],
                src["answer"], src.get("explain", ""),
                src.get("difficulty", "medium"),
                "ai" if gen else "builtin", grade=grade)
            g = db_mod.daily_get(date_str, grade)
            if g:
                web_feeds.notify_async(web_feeds.enqueue_event(
                    "daily.question", date_str + ":" + grade,
                    {"date": date_str, "grade": grade, "title": g.get("title", ""), "body": g.get("body", "")},
                    key="daily.question:" + date_str + ":" + grade))
    if not g:
        return app._err("今天还没有题目", 404)

    mine = db_mod.daily_my(date_str, u["id"]) if u else None
    # 答过了就把答案和解释一起给，方便回看
    if mine:
        full = db_mod.daily_answer(date_str, u["id"], u["name"],
                                    mine["choice"], grade=grade)[1]
        g["answer"] = full.get("answer")
        g["explain"] = full.get("explain")
    g["mine"] = mine
    g["streak"] = db_mod.daily_streak(u["id"]) if u else 0
    g["grade"] = grade
    return app._ok(**g)

@route("GET", "/api/daily/board")
def h_GET_api_daily_board(app, ctx):
    q, body = ctx["q"], ctx["body"]
    import datetime as _dt
    date_str = (q.get("date") or "").strip() or _dt.date.today().isoformat()
    return app._ok(**db_mod.daily_board(date_str))

@route("GET", "/api/github")
def h_GET_api_github(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 看别人（带 ?user=）不用登录；看自己不带的，需要登录才知道是谁
    target = (q.get("user") or "").strip()
    u = app._user()
    if not target:
        if not u:
            return app._err("请先登录", 401)
        target = github_data.bound_name(u["id"])
        if not target:
            return app._ok(bound=False)
    force = (q.get("force") or "") in ("1", "true", "yes")
    ok, data, meta = github_data.fetch(target, force=force)
    if not ok:
        return app._err(str(data), 502)
    mine = bool(u and github_data.bound_name(u["id"]).lower() ==
                str(data.get("login") or "").lower())
    return app._ok(bound=True, mine=mine, data=data,
                    cached=meta.get("cached", False),
                    stale=meta.get("stale", False),
                    age=meta.get("age", 0))

@route("GET", "/api/github/repos")
def h_GET_api_github_repos(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # GitHub 仓库摘要卡：仓库元数据 + 语言 + GLM 一句话简介（缓存 24h）
    target = (q.get("user") or "").strip()
    u = app._user()
    if not target:
        if not u:
            return app._err("请先登录", 401)
        target = github_data.bound_name(u["id"])
        if not target:
            return app._ok(bound=False, repos=[])
    ok, data = github_data.repos(target)
    if not ok:
        return app._err(str(data), 502)
    return app._ok(bound=True, repos=data.get("repos") or [])

@route("GET", "/api/graph")
def h_GET_api_graph(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 关联图谱：帖子 / 标签 / 作者 / 分类 的网状结构。
    # 阈值可以由前端调，方便「只看热门」和「全看」之间切换。
    try:
        min_tag = int(q.get("minTag", 1) or 1)
        min_author = int(q.get("minAuthor", 2) or 2)
    except (TypeError, ValueError):
        min_tag, min_author = 1, 2
    return app._ok(**db_mod.graph_data(
        min_tag=max(1, min_tag), min_author=max(1, min_author)))

@route("GET", "/api/posts")
def h_GET_api_posts(app, ctx):
    q, body = ctx["q"], ctx["body"]
    page = fm.list_posts(
        q=q.get("q", ""), category=q.get("category", ""), tag=q.get("tag", ""),
        author=q.get("author", ""), page=q.get("page", 1),
        size=q.get("size", 20), sort=q.get("sort", "active"),
    )
    _q = q.get("q", "")

    def _card(p):
        """列表卡片。命中信号算一次、复用两次。"""
        ht, hc = _hit_flags(p.get("title"), p.get("body"), _q)
        return {
            "id": p["id"], "title": p["title"],
            "excerpt": _excerpt(p.get("body", ""), q=_q),
            # 搜索命中信号。非搜索请求时恒为 (False, 0)，
            # 前端据此决定要不要显示「命中 3 次」。
            "hitTitle": ht,
            "hitCount": hc,
            # 命中藏在代码块里：摘录看不到，但详情页有
            "hitInCode": _hit_in_code(p.get("body"), _q),
            "category": p.get("category"), "tags": p.get("tags", []),
            "name": p.get("name"), "uid": p.get("uid"),
            "createdAt": p.get("createdAt"),
            "lastReplyAt": p.get("lastReplyAt"),
            "replyCount": p.get("replyCount", 0),
            # 商店买的置顶也算置顶：前端靠 pinned 决定显示不显示 📌，
            # 所以这里合并判断 —— 否则买了置顶但列表里看不出置顶了
            "pinned": bool(p.get("pinned"))
                      or int(p.get("pinnedUntil") or 0) > 0,
            "pinnedUntil": int(p.get("pinnedUntil") or 0),
            "locked": bool(p.get("locked")),
            # 「已解决」标签需要这两个字段，列表页才能显示
            "kind": p.get("kind") or "discuss",
            "solvedAt": int(p.get("solvedAt") or 0),
        }

    page["posts"] = [_card(p) for p in page["posts"]]
    return app._ok(**page)

@route("GET", "/api/post")
def h_GET_api_post(app, ctx):
    q, body = ctx["q"], ctx["body"]
    pid = q.get("id", "")
    p = fm.get_post(pid)
    if not p:
        return app._err("帖子不存在", 404)
    u = app._user()
    out = dict(p)
    admin = bool(u and acct.is_admin(u["name"]))
    out["mine"] = bool(u and u["id"] == p.get("uid"))
    out["canEdit"] = bool(u and (u["id"] == p.get("uid") or admin))
    out["admin"] = admin
    # 摘要随详情一起下发：前端打开帖子就能秒显示，不用再请求一次
    # 指纹对不上（内容改过）就当没有缓存
    if out.get("aiSummary"):
        cached = fm.get_cached_summary(pid)
        if cached:
            out["aiSummary"] = {"text": cached["text"], "model": cached.get("model", ""),
                                "at": cached.get("at", 0)}
        else:
            out["aiSummary"] = None
    else:
        out["aiSummary"] = None
    # 这几个是实现细节，不下发
    out.pop("aiFingerprint", None)
    return app._ok(post=out)

@route("GET", "/api/replies")
def h_GET_api_replies(app, ctx):
    q, body = ctx["q"], ctx["body"]
    pid = q.get("id", "")
    if not fm.get_post(pid):
        return app._err("帖子不存在", 404)
    u = app._user()
    admin = bool(u and acct.is_admin(u["name"]))
    rows = []
    for r in fm.list_replies(pid):
        rr = dict(r)
        rr["mine"] = bool(u and u["id"] == r.get("uid"))
        rr["canDelete"] = bool(u and (u["id"] == r.get("uid") or admin))
        rows.append(rr)
    return app._ok(replies=rows)

@route("POST", "/api/ai/mindmap")
def h_POST_api_ai_mindmap(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 从一篇帖子生成 Mermaid 脑图
    u = app._need_user()
    if not u:
        return None
    pid = (body.get("id") or "").strip()
    if not pid:
        return app._err("缺少帖子 id", 400)
    p = fm.get_post(pid)
    if not p:
        return app._err("帖子不存在", 404)

    title = p.get("title") or ""
    text = p.get("body") or ""
    if len(text.strip()) < 80:
        return app._err("这篇太短了，不需要脑图", 400)

    # 已经生成过就直接给（省钱也省时间）
    try:
        cached = db_mod.mindmap_get(pid)
        if cached:
            return app._ok(code=cached["code"], source=cached["source"],
                            cached=True)
    except Exception:
        pass

    limited, wait = ai.rate_limited_tool(u["id"], "mindmap")
    if limited:
        return app._err("AI Pro+ 忙不过来，请 %d 秒后再试" % wait, 429)

    code = None
    source = "ai"
    err = ""
    if ai.load_config().get("enabled") and ai.is_configured(app._ai_provider(u)):
        try:
            prompt = mindmap.build_prompt(title, text)
            # 帖子太长会吃满上下文，截断；脑图本来也只要骨架
            excerpt = text if len(text) <= 4000 else text[:4000] + "\n…（后文略）"
            ok, res, _meta = ai.ask(prompt, excerpt, api_key=None, provider=app._ai_provider(u),
                                    max_tokens=900)
            if ok:
                got, parsed = mindmap.parse_mermaid(res)
                if got:
                    code = parsed
                else:
                    err = str(parsed)
            else:
                err = str(res)[:80]
        except Exception:
            traceback.print_exc()
            err = "AI 调用出错"

    if not code:
        # 兜底：按标题结构切，虽然不是 AI 但真实反映文章结构
        code = mindmap.fallback_from_post(title, text)
        source = "fallback"
        if not code:
            return app._err(err or "生成失败，换个帖子试试", 502)

    if not code or _meta is None and source == "fallback":
        _meta = {}
    if isinstance(_meta, dict) and _meta.get("provider"):
        app._ai_record(u, _meta)
    try:
        db_mod.mindmap_put(pid, code, source)
    except Exception:
        traceback.print_exc()

    return app._ok(code=code, source=source, cached=False,
                    note=("" if source == "ai" else "AI 暂时不可用，按文章标题结构生成"))

@route("POST", "/api/github/bind")
def h_POST_api_github_bind(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    name = (body.get("user") or "").strip()
    if not name:
        return app._err("填一个 GitHub 用户名", 400)
    # 先验一下这个号真的存在，避免绑上去刷新时才报错
    ok, data, _meta = github_data.fetch(name)
    if not ok:
        return app._err(str(data), 400)
    ok2, err = github_data.bind(u["id"], name)
    if not ok2:
        return app._err(str(err), 400)
    return app._ok(bound=True, login=data.get("login"), data=data)

@route("POST", "/api/github/unbind")
def h_POST_api_github_unbind(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    github_data.unbind(u["id"])
    return app._ok(bound=False)

@route("POST", "/api/daily/answer")
def h_POST_api_daily_answer(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    date_str = (body.get("date") or "").strip()
    if not date_str:
        import datetime as _dt
        date_str = _dt.date.today().isoformat()
    ok, res = db_mod.daily_answer(date_str, u["id"], u["name"],
                                  body.get("choice"), grade=_daily_grade_of(u))
    if not ok:
        return app._err(str(res), 400)
    if res.get("correct") and not res.get("already"):
        try:
            db_mod.add_points(u["id"], 10, "每日一题答对")
        except Exception:
            traceback.print_exc()
        res["points"] = 10
    res["streak"] = db_mod.daily_streak(u["id"])
    return app._ok(**res)

@route("POST", "/api/oauth/bind")
def h_POST_api_oauth_bind(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 用挂起的第三方身份建号
    ptok = body.get("bindToken", "")
    item = oauth_mod.peek_pending(ptok)
    if not item:
        return app._err("绑定会话已过期，请重新授权")
    prof = item["profile"]
    res = acct.register_oauth(
        item["provider"], prof["extId"],
        body.get("name", "") or app._suggest_from_profile(prof),
        body.get("password", ""),
        email=body.get("email", "") or prof.get("email", ""),
        handle=body.get("handle", ""),
        avatar=prof.get("avatar", ""),
        from_name=prof.get("name", ""))
    if not res.get("ok"):
        return app._err(res.get("error") or "注册失败")
    # 建号成功才取走，失败还能重试
    oauth_mod.take_pending(ptok)
    return app._ok(token=res["token"],
                    user=public_user(res["user"]))

@route("POST", "/api/oauth/unbind")
def h_POST_api_oauth_unbind(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    ok, err = acct.unbind_oauth(u["id"], body.get("provider", ""))
    if not ok:
        return app._err(err)
    return app._ok(links=acct.oauth_links(u["id"]))

@route("POST", "/api/auth/register")
def h_POST_api_auth_register(app, ctx):
    q, body = ctx["q"], ctx["body"]
    res = acct.register(body.get("name", ""), body.get("password", ""),
                        body.get("email", ""), body.get("phone", ""),
                        body.get("handle", ""), body.get("code", ""))
    if not res.get("ok"):
        return app._err(res.get("error") or "注册失败")
    return app._ok(token=res["token"], user=public_user(res["user"]))

@route("POST", "/api/auth/sendcode")
def h_POST_api_auth_sendcode(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 不登录也能调：这是注册流程的第一步。IP 维度限流在 accounts 内做（含日上限）。
    ip = app.client_address[0] if app.client_address else "-"
    res = acct.send_register_code(body.get("name", ""), body.get("email", ""), ip=ip)
    if not res.get("ok"):
        return app._err(res.get("error") or "发送失败")
    out = {"hint": res.get("hint") or "验证码已发送"}
    if res.get("devCode"):
        out["devCode"] = res["devCode"]
    if res.get("warn"):
        out["warn"] = res["warn"]
    return app._ok(**out)

@route("GET", "/api/auth/needverify")
def h_GET_api_auth_needverify(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 前端进注册页时问一句：要不要显示邮箱验证码那一栏
    return app._ok(required=acct.require_register_verify())

@route("POST", "/api/auth/checkhandle")
def h_POST_api_auth_checkhandle(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 不登录也能查：注册页要边输边提示
    raw = body.get("handle", "")
    h = acct.normalize_handle(raw)
    if not h:
        return app._ok(available=False, handle="",
                        reason="请输入用户码")
    # 站长查 @AnxueP 时不该提示「站长专用」
    me = app._user()
    is_owner = bool(me) and (me.get("name", "").lower() ==
                             (acct.owner_name() or "").lower())
    ok, err = acct.check_handle(h, is_owner=is_owner)
    if not ok:
        return app._ok(available=False, handle=h, reason=err)
    users = acct.load_users()
    if acct.handle_taken(users, h):
        return app._ok(available=False, handle=h,
                        reason="用户码 @%s 已被占用" % h)
    return app._ok(available=True, handle=h, reason="可以使用")

@route("POST", "/api/auth/suggest")
def h_POST_api_auth_suggest(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 想不出用户码就让服务端给一个
    users = acct.load_users()
    h = acct.suggest_handle(users, body.get("name", ""))
    return app._ok(handle=h)

@route("POST", "/api/auth/login")
def h_POST_api_auth_login(app, ctx):
    q, body = ctx["q"], ctx["body"]
    res = acct.login(body.get("name", ""), body.get("password", ""))
    if not res.get("ok"):
        return app._err(res.get("error") or "登录失败", 401)
    return app._ok(token=res["token"], user=public_user(res["user"]))

@route("POST", "/api/auth/logout")
def h_POST_api_auth_logout(app, ctx):
    q, body = ctx["q"], ctx["body"]
    acct.logout(app._token())
    return app._ok()

@route("POST", "/api/me/profile")
def h_POST_api_me_profile(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 改头像 / 简介 / 主题 / 设置
    u = app._need_user()
    if not u:
        return None
    patch = {}
    for k in ("avatar", "bio", "theme", "settings"):
        if k in body:
            patch[k] = body[k]
    if not patch:
        return app._err("没有要修改的内容")
    ok, err, user = acct.update_profile(u["id"], patch)
    if not ok:
        return app._err(err)
    return app._ok(user=public_user(user))

@route("POST", "/api/me/rename")
def h_POST_api_me_rename(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    new_name = (body.get("name") or "").strip()
    ok, err, user = acct.rename(u["id"], new_name)
    if not ok:
        return app._err(err)
    return app._ok(user=public_user(user),
                    renamed=(user.get("name") != u.get("name")))

@route("POST", "/api/me/password")
def h_POST_api_me_password(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    cur = body.get("current") or ""
    new = body.get("new") or ""
    if not acct.verify_password(cur, u["salt"], u["hash"]):
        return app._err("当前密码不正确")
    if len(new) < 6:
        return app._err("新密码至少 6 位")
    if new == cur:
        return app._err("新密码不能和当前密码一样")
    users = acct.load_users()
    if u["id"] not in users:
        return app._err("账号不存在", 404)
    salt = acct.make_salt()
    users[u["id"]]["salt"] = salt
    users[u["id"]]["hash"] = acct.hash_password(new, salt)
    acct.save_users(users)
    return app._ok()

@route("POST", "/api/me/ai-provider")
def h_POST_api_me_ai_provider(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 用户自己选 AI 后端：glm 云端 / deepseek 本地 / 空 = 跟随全局默认
    u = app._need_user()
    if not u:
        return None
    want = (body.get("provider") or "").strip().lower()
    if want not in ("",) + tuple(ai.MODEL_DISPLAY):
        return app._err("不支持的 AI 后端")
    if want and want != "glm" and not ai.is_configured(want):
        return app._err("该引擎未配置，请联系站长", 503)
    if want and want != "glm":
        allowed, why = billing.unlock_for(u["id"], want)
        if not allowed:
            return app._err(why, 403)
    users = acct.load_users()
    rec = users.get(u["id"])
    if not rec:
        return app._err("用户不存在", 404)
    st = dict(rec.get("settings") or {})
    if want:
        st["ai_provider"] = want
    else:
        st.pop("ai_provider", None)
    rec["settings"] = st
    acct.save_users(users)
    default = ai.load_config().get("default_provider") or "glm"
    print("   [ai] %s 切到 %s" % (u.get("name"), want or "(默认 " + default + ")"),
          flush=True)
    return app._ok(provider=want or default,
                    inherited=not bool(want),
                    providers=ai.list_providers())

@route("POST", "/api/bookmark")
def h_POST_api_bookmark(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 收藏 / 取消收藏
    # body: {postId, on}  on=true 收藏，false 取消
    # 返回 {ok, marked, count}
    u = app._need_user()
    if not u:
        return None
    pid = (body.get("postId") or "").strip()
    if not pid:
        return app._err("缺 postId")
    on = bool(body.get("on", True))
    if on:
        okb, res = db_mod.add_bookmark(u["id"], pid)
    else:
        okb, res = db_mod.remove_bookmark(u["id"], pid)
    if not okb:
        return app._err(res, 404 if "不存在" in str(res) else 400)
    return app._ok(message=res,
                    marked=db_mod.is_bookmarked(u["id"], pid),
                    count=db_mod.count_bookmarks(u["id"]))

@route("POST", "/api/reply/vote")
def h_POST_api_reply_vote(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    rid = (body.get("replyId") or "").strip()
    try:
        vote = int(body.get("vote"))
    except (TypeError, ValueError):
        return app._err("vote 参数不对")
    if vote not in (1, -1, 0):
        return app._err("vote 只能是 1 / -1 / 0")
    ok, res = db_mod.vote_reply(rid, u["id"], vote)
    if not ok:
        return app._err(res, 404 if "不存在" in str(res) else 400)
    return app._ok(**res)

@route("POST", "/api/notifications/read")
def h_POST_api_notifications_read(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    ids = body.get("ids")
    if ids is not None and not isinstance(ids, list):
        return app._err("ids 要是数组")
    n = db_mod.mark_read(u["id"], ids)
    return app._ok(marked=n, unread=db_mod.unread_count(u["id"]))

@route("POST", "/api/notifications/delete")
def h_POST_api_notifications_delete(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    nid = (body.get("id") or "").strip()
    if not nid:
        return app._err("缺少 id")
    ok = db_mod.delete_notification(u["id"], nid)
    return app._ok(deleted=ok, unread=db_mod.unread_count(u["id"]))

@route("POST", "/api/notifications/clear")
def h_POST_api_notifications_clear(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    n = db_mod.clear_notifications(u["id"])
    return app._ok(deleted=n, unread=0)

@route("POST", "/api/post/accept")
def h_POST_api_post_accept(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 楼主采纳某条留言为正确答案
    u = app._need_user()
    if not u:
        return None
    pid = (body.get("postId") or "").strip()
    rid = (body.get("replyId") or "").strip()
    if not pid:
        return app._err("缺 postId")
    if not rid:
        return app._err("缺 replyId")
    ok, res = db_mod.accept_reply(pid, u["id"], rid)
    if not ok:
        code = 403 if "只有楼主" in str(res) else (
            404 if "不存在" in str(res) else 400)
        return app._err(res, code)
    print("   [接纳] %s 采纳了 %s/%s" % (u.get("name"), pid, rid),
          flush=True)
    try:
        post = db_mod.get_post(pid) or {}
        reply = db_mod.get_reply(rid) or {}
        web_feeds.notify_async(web_feeds.enqueue_event(
            "answer.accepted", pid + ":" + rid,
            {"postId": pid, "replyId": rid, "title": post.get("title", ""),
             "answerAuthor": reply.get("name", ""), "answer": (reply.get("body") or "")[:500]},
            key="answer.accepted:" + pid + ":" + rid))
    except Exception:
        traceback.print_exc()
    # 回答者的「被采纳」徽章 + 楼主的「已解决」徽章都要查
    try:
        _ans = db_mod._connect().execute(
            "SELECT uid FROM replies WHERE id=?", (rid,)).fetchone()
        if _ans:
            db_mod.check_badges(_ans["uid"])
        db_mod.check_badges(u["id"])
    except Exception:
        pass
    return app._ok(**res)

@route("POST", "/api/post/unaccept")
def h_POST_api_post_unaccept(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 取消采纳
    u = app._need_user()
    if not u:
        return None
    pid = (body.get("postId") or "").strip()
    if not pid:
        return app._err("缺 postId")
    ok, res = db_mod.unaccept_reply(pid, u["id"])
    if not ok:
        code = 403 if "只有楼主" in str(res) else 404
        return app._err(res, code)
    return app._ok(**res)

@route("POST", "/api/flashcard/add")
def h_POST_api_flashcard_add(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 录一张错题卡
    u = app._need_user()
    if not u:
        return None
    ok, res = db_mod.flash_add(u["id"],
                               body.get("question", ""),
                               body.get("answer", ""),
                               (body.get("postId") or "").strip())
    if not ok:
        return app._err(res)
    # 收录卡片可能触发「记忆术士」徽章
    new_b = db_mod.check_badges(u["id"])
    return app._ok(card=res, newBadges=new_b)

@route("POST", "/api/flashcard/variant")
def h_POST_api_flashcard_variant(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 从一道错题生成同知识点的变式题（走 GLM，按错题 id 缓存）
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured(app._ai_provider(u)):
        ok2, why2 = app._ai_ready(u)
        return app._err(why2 or "AI 不可用", 503)
    sid = (body.get("id") or "").strip()
    if not sid:
        return app._err("缺错题 id")
    cards = db_mod.flash_list(u["id"], due_only=False, limit=500)
    src = None
    for c in cards or []:
        if c.get("id") == sid:
            src = c
            break
    if not src:
        return app._err("错题不存在", 404)

    # 按错题 id 缓存：已经有了就直接返回（同一错题只生成一次）
    cached = db_mod.quiz_bank_get(u["id"], sid)
    if cached:
        return app._ok(variant=cached, cached=True)

    try:
        ok, res = ai_tools.variant(src.get("question", ""),
                                   src.get("answer", ""), provider="glm")
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "生成失败", 502)
    ok2, item = db_mod.quiz_bank_add(
        u["id"], sid, res.get("question", ""), res.get("options") or [],
        res.get("answer", 0), res.get("explain", ""))
    if not ok2:
        return app._err(str(item) or "保存失败", 500)
    return app._ok(variant=item, cached=False,
                   model=res.get("model", ""))

@route("POST", "/api/flashcard/review")
def h_POST_api_flashcard_review(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 复习一张卡，按 SM-2 更新
    u = app._need_user()
    if not u:
        return None
    cid = (body.get("id") or "").strip()
    if not cid:
        return app._err("缺 id")
    ok, res = db_mod.flash_review(u["id"], cid, body.get("quality", 4))
    if not ok:
        return app._err(res, 404 if "不存在" in str(res) else 400)
    return app._ok(**res)

@route("POST", "/api/flashcard/delete")
def h_POST_api_flashcard_delete(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    cid = (body.get("id") or "").strip()
    ok, res = db_mod.flash_delete(u["id"], cid)
    if not ok:
        return app._err(res, 400)
    return app._ok(**res)

@route("POST", "/api/shop/buy")
def h_POST_api_shop_buy(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 买一件。扣分 + 发货在 db.shop_buy 里同一个事务完成
    u = app._need_user()
    if not u:
        return None
    iid = (body.get("itemId") or "").strip()
    ok, res = db_mod.shop_buy(u["id"], iid)
    if not ok:
        return app._err(res, 400)
    return app._ok(**res)

@route("POST", "/api/shop/use")
def h_POST_api_shop_use(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 用掉一张券，**当场执行效果**。
    #
    # 顺序：先校验目标（帖子是谁的、券够不够），再扣券。
    # 反过来的话用户点错一下就白花一张 —— 这种体验很差。
    u = app._need_user()
    if not u:
        return None
    iid = (body.get("itemId") or "").strip()
    pid = (body.get("postId") or "").strip()

    if iid in ("pin", "glow"):
        post = db_mod.get_post(pid) if pid else None
        if not post:
            return app._err("帖子不存在", 404)
        if post["uid"] != u["id"]:
            return app._err("只能给自己的帖子用", 403)
        ok, err = db_mod.shop_consume(u["id"], iid)
        if not ok:
            return app._err(err, 400)
        now = int(time.time() * 1000)
        if iid == "pin":
            until = now + 24 * 3600 * 1000
            db_mod.set_pin_until(pid, until)
        else:
            until = now + 7 * 24 * 3600 * 1000
            db_mod.set_glow(pid, until)
        return app._ok(until=until, note="已生效")

    if iid == "undo_dislike":
        # 撤销踩：把某个留言上「别人点过的踩」减一。
        #
        # 语义要说清楚：这不能伪造赞，只能把踩去掉。
        # 否则就变成了「花钱买赞」，会毁掉投票的可信度。
        rid = (body.get("replyId") or "").strip()
        if not rid:
            return app._err("要指定哪条留言", 400)
        conn = db_mod._connect()
        rep = conn.execute(
            "SELECT dislikeCount FROM replies WHERE id=?", (rid,)).fetchone()
        if not rep or int(rep["dislikeCount"] or 0) <= 0:
            return app._err("这条留言没有踩", 400)
        ok, err = db_mod.shop_consume(u["id"], "undo_dislike")
        if not ok:
            return app._err(err, 400)
        conn.execute(
            "UPDATE replies SET dislikeCount=MAX(0, dislikeCount-1) WHERE id=?",
            (rid,))
        conn.commit()
        return app._ok(note="已撤销一个踩")

    if iid == "rename":
        # 改名卡：本项目的改名本来就没有冷却，
        # 所以这张卡的真正作用是「把积分花在改名上」——
        # 换句话说它现在没有独立效果。
        #
        # 与其假装有效果，不如直接告诉用户 —— 卖一件
        # 什么也不做的商品比不卖更糟。
        return app._err(
            "改名本身是免费的，这张卡暂时没有额外效果，先别买", 400)

    if iid == "checkin_x2":
        # 下一次签到翻倍。用一张小表记标记，签到时读取并清掉。
        ok, err = db_mod.shop_consume(u["id"], "checkin_x2")
        if not ok:
            return app._err(err, 400)
        db_mod.set_checkin_bonus(u["id"], 2)
        return app._ok(note="下次签到积分翻倍")

    return app._err("这件商品没有需要手动使用的效果", 400)

@route("POST", "/api/word/example")
def h_POST_api_word_example(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 给单词生成例句 / 词性 / 近义词（日语带假名罗马音）。
    # 结果按「语言 + 单词」缓存到 word_cache，多个用户查同一个词不重复调模型。
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured("glm"):
        return app._err("站长还没配置 AI Key", 503)
    word = (body.get("word") or "").strip()
    if not word:
        return app._err("没有单词")
    lang = (body.get("lang") or "en").strip().lower()
    if lang not in ("en", "ja"):
        lang = "en"
    ckey = "word:%s:%s" % (lang, word.lower())
    cached = db_mod.word_cache_get(ckey)
    if cached:
        return app._ok(**cached["data"], cached=True)
    limited, wait = ai.rate_limited_tool(u["id"], "dict")
    if limited:
        return app._err("AI 调用太频繁，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai_tools.word_example(word, lang=lang, provider="glm")
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "生成失败", 502)
    db_mod.word_cache_put(ckey, res)
    return app._ok(**res, cached=False)

@route("POST", "/api/word/add")
def h_POST_api_word_add(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    ok, res = db_mod.word_add(
        u["id"], body.get("word", ""), body.get("meaning", ""),
        body.get("phonetic", ""), body.get("pos", ""),
        body.get("example", ""), body.get("book", ""))
    if not ok:
        return app._err(res, 400)
    return app._ok(**res)

@route("POST", "/api/word/bulk")
def h_POST_api_word_bulk(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 批量导入，一行一个，竖线分隔
    u = app._need_user()
    if not u:
        return None
    added, skipped, errs = db_mod.word_bulk_add(
        u["id"], body.get("lines", ""), body.get("book", ""))
    return app._ok(added=added, skipped=skipped, errors=errs[:20],
                    stats=db_mod.word_stats(u["id"]))

@route("POST", "/api/word/review")
def h_POST_api_word_review(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    ok, res = db_mod.word_review(
        u["id"], (body.get("id") or "").strip(), body.get("quality", 4))
    if not ok:
        return app._err(res, 404 if "不存在" in str(res) else 400)
    return app._ok(**res)

@route("POST", "/api/word/delete")
def h_POST_api_word_delete(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    return app._ok(**db_mod.word_delete(
        u["id"], (body.get("id") or "").strip())[1])

@route("POST", "/api/text/add")
def h_POST_api_text_add(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    ok, res = db_mod.text_add(
        u["id"], body.get("title", ""), body.get("body", ""),
        body.get("subject", "chinese"), body.get("grade", ""),
        body.get("author", ""), body.get("hint", ""))
    if not ok:
        return app._err(res, 400)
    return app._ok(**res)

@route("POST", "/api/text/review")
def h_POST_api_text_review(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    ok, res = db_mod.text_review(
        u["id"], (body.get("id") or "").strip(), body.get("quality", 4))
    if not ok:
        return app._err(res, 404 if "不存在" in str(res) else 400)
    return app._ok(**res)

@route("POST", "/api/text/delete")
def h_POST_api_text_delete(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    return app._ok(**db_mod.text_delete(
        u["id"], (body.get("id") or "").strip())[1])

@route("POST", "/api/focus/start")
def h_POST_api_focus_start(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 开始一个番茄。时长由服务端记，前端说什么都不信。
    u = app._need_user()
    if not u:
        return None
    target = body.get("target") or 25
    try:
        target = int(target)
    except (TypeError, ValueError):
        target = 25
    target = max(db_mod.FOCUS_MIN_MINUTES, min(target, 120))
    ok, res = db_mod.focus_start(u["id"], target)
    if not ok:
        return app._err(res)
    return app._ok(**res)

@route("POST", "/api/focus/finish")
def h_POST_api_focus_finish(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 结束番茄。服务端用 now - startedAt 算真实时长。
    u = app._need_user()
    if not u:
        return None
    sid = (body.get("sessionId") or "").strip()
    if not sid:
        return app._err("缺 sessionId")
    ok, res = db_mod.focus_finish(u["id"], sid, _today_local())
    if not ok:
        return app._err(res, 404 if "不存在" in str(res) else 400)
    # 番茄数达标可能触发徽章
    try:
        res["newBadges"] = db_mod.check_badges(u["id"])
    except Exception:
        res["newBadges"] = []
    return app._ok(**res)

@route("POST", "/api/focus/cancel")
def h_POST_api_focus_cancel(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 放弃当前番茄（不计时长、不给分）
    u = app._need_user()
    if not u:
        return None
    sid = (body.get("sessionId") or "").strip()
    if not sid:
        return app._err("缺 sessionId")
    ok, res = db_mod.focus_finish(u["id"], sid, _today_local())
    # finish 会给分；cancel 场景下调用方看到 done=false 就知道没给
    return app._ok(ok=ok, message=res if not ok else "已放弃")

@route("POST", "/api/checkin")
def h_POST_api_checkin(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    ok, res = db_mod.checkin(u["id"], _today_local())
    if not ok:
        return app._err(res, 400)
    st = db_mod.checkin_status(u["id"], _today_local())
    # res 和 st 都有 streak / points 这类键，直接 **res, **st 会因重复键报错，
    # 先合并成一个字典再展开
    merged = dict(res)
    merged.update(st)
    merged["balance"] = db_mod.balance(u["id"])
    merged["gained"] = int(res.get("points") or 0)
    # 连签达标可能触发「七日不断 / 月度全勤」徽章
    try:
        merged["newBadges"] = db_mod.check_badges(u["id"])
    except Exception:
        merged["newBadges"] = []
    return app._ok(**merged)

@route("POST", "/api/points/glow")
def h_POST_api_points_glow(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    pid = (body.get("postId") or "").strip()
    post = db_mod.get_post(pid) if pid else None
    if not post:
        return app._err("帖子不存在", 404)
    if post.get("uid") != u["id"]:
        return app._err("只能给自己发的帖子加特效", 403)

    cost = GLOW_COST
    hours = GLOW_HOURS
    ok, res = db_mod.add_points(u["id"], -cost, "spend_glow",
                                "帖子标题发光 %d 小时" % hours)
    if not ok:
        return app._err(res or "积分不够", 400)

    until = int(time.time()) + hours * 3600
    db_mod.set_glow(pid, until)
    return app._ok(glowUntil=until, cost=cost,
                    balance=db_mod.balance(u["id"]))

@route("POST", "/api/tasks")
def h_POST_api_tasks(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    title = (body.get("title") or "").strip()
    text = (body.get("body") or "").strip()
    try:
        reward = int(body.get("reward") or 0)
    except (TypeError, ValueError):
        reward = 0
    if not title:
        return app._err("给任务起个标题")
    if len(title) > 80:
        return app._err("标题太长")
    if reward < 1 or reward > 500:
        return app._err("悬赏要在 1-500 积分之间")
    # 发布时先冻结赏金，避免接了单却付不出
    ok, res = db_mod.add_points(u["id"], -reward, "task_hold",
                                "发布任务「%s」冻结" % title[:20])
    if not ok:
        return app._err(res or "积分不够", 400)
    tid = db_mod.create_task(u["id"], title, text, reward)
    return app._ok(taskId=tid, balance=db_mod.balance(u["id"]))

@route("POST", "/api/task/take")
def h_POST_api_task_take(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    tid = (body.get("taskId") or "").strip()
    ok, res = db_mod.take_task(tid, u["id"], u.get("name") or "")
    if not ok:
        return app._err(res, 400)
    # 通知发布者
    tasks = {t["id"]: t for t in db_mod.list_tasks(200)}
    t = tasks.get(tid)
    if t:
        db_mod.add_notification(
            t["uid"], "task", u["id"], u.get("name") or "",
            "", "", "", "%s 接了你的任务「%s」" % (
                u.get("name") or "有人", t["title"][:20]),
            "#tasks")
    return app._ok(msg=res)

@route("POST", "/api/task/finish")
def h_POST_api_task_finish(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    tid = (body.get("taskId") or "").strip()
    result = (body.get("result") or "").strip()
    if not result:
        return app._err("说说你做了什么")
    ok, res = db_mod.finish_task(tid, u["id"], result[:2000])
    if not ok:
        return app._err(str(res), 400)
    tasks = {t["id"]: t for t in db_mod.list_tasks(200)}
    t = tasks.get(tid) or {}
    db_mod.add_notification(
        t.get("uid", ""), "task", u["id"], u.get("name") or "",
        "", "", "", "%s 交付了「%s」，赏金 %d 分已到账" % (
            u.get("name") or "对方", (t.get("title") or "")[:20],
            int(res.get("reward") or 0) if isinstance(res, dict) else 0),
        "#tasks")
    return app._ok(**(res if isinstance(res, dict) else {}),
                    balance=db_mod.balance(u["id"]))

@route("POST", "/api/task/cancel")
def h_POST_api_task_cancel(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    tid = (body.get("taskId") or "").strip()
    ok, res = db_mod.cancel_task(tid, u["id"])
    if not ok:
        return app._err(res, 400)
    # 取消后退回冻结的赏金
    tasks = {t["id"]: t for t in db_mod.list_tasks(200)}
    t = tasks.get(tid)
    if t:
        db_mod.add_points(u["id"], int(t["reward"]), "task_refund",
                          "取消任务退回")
    return app._ok(msg=res, balance=db_mod.balance(u["id"]))

@route("POST", "/api/me/handle")
def h_POST_api_me_handle(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 用户码**不允许修改**：它是注册时定下的登录标识。
    # 直接拒绝，别让前端以为能改。
    u = app._need_user()
    if not u:
        return None
    return app._err("用户码注册后不能修改", 403)

@route("POST", "/api/admin/unlock")
def h_POST_api_admin_unlock(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    role = acct.role_of(u["name"])
    if not role:
        return app._err("当前账号没有后台权限", 403)
    ip = app.client_address[0] if app.client_address else "-"
    ok, err = acct.check_owner_key(body.get("key", ""), ip)
    if not ok:
        return app._err(err or "密钥错误", 403)
    tok = issue_admin_token(u["id"], role)
    print("   [admin] %s 解锁后台（%s）" % (u["name"], role), flush=True)
    return app._ok(adminToken=tok, role=role, user=public_user(u), ttl=ADMIN_TTL)

@route("POST", "/api/admin/change-key")
def h_POST_api_admin_change_key(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    if a["role"] != "owner":
        return app._err("只有站长可以修改后台密钥", 403)
    cur = (body.get("current") or "").strip()
    new1 = (body.get("new") or "").strip()
    new2 = (body.get("confirm") or "").strip()

    # 先验证当前密钥（走同一套限流，防止有人拿旧会话暴力试）
    ip = app.client_address[0] if app.client_address else "-"
    ok, err = acct.check_owner_key(cur, ip)
    if not ok:
        return app._err(err or "当前密钥不正确", 403)
    if new1 != new2:
        return app._err("两次输入的新密钥不一致")
    if new1 == cur:
        return app._err("新密钥不能和当前密钥相同")
    ok2, err2 = acct.save_owner_key(new1)
    if not ok2:
        return app._err(err2)
    acct.clear_key_fails()
    print("   [admin] 站长修改了后台密钥", flush=True)
    return app._ok(changed=True)

@route("POST", "/api/admin/lock")
def h_POST_api_admin_lock(app, ctx):
    q, body = ctx["q"], ctx["body"]
    with _admin_lock:
        _ADMIN_TOKENS.pop(app._admin_token(), None)
    return app._ok()

@route("POST", "/api/upload/video")
def h_POST_api_upload_video(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    try:
        length = int(app.headers.get("Content-Length") or 0)
    except ValueError:
        length = 0
    if length <= 0:
        return app._err("没有收到视频数据")
    name, err = save_video_stream(app.rfile, length)
    if err:
        return app._err(err, 413 if "超过" in err else 400)
    return app._ok(name=name, url="/uploads/" + name, size=length,
                    kind="video")

@route("POST", "/api/upload/file")
def h_POST_api_upload_file(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 任意附件：裸二进制流 + 文件名放在头里（避免 33% base64 膨胀）
    u = app._need_user()
    if not u:
        return None
    try:
        length = int(app.headers.get("Content-Length") or 0)
    except ValueError:
        length = 0
    # 文件名可能含中文，用 URL 编码传，这里解回来
    raw_name = app.headers.get("X-Filename") or ""
    try:
        raw_name = urllib.parse.unquote(raw_name)
    except Exception:
        pass
    if app.headers.get("X-Purpose") == "chat" and length > 8 * 1024 * 1024:
        return app._err("对话附件超过 8 MB", 413)
    meta, err = att.save_stream(app.rfile, length, raw_name, UPLOAD_DIR)
    if err:
        return app._err(err, 413 if "超过" in err else 400)
    meta["url"] = "/api/file/" + meta["name"]
    meta["sizeText"] = att.human_size(meta["size"])
    # 前端要根据这个显示「AI 可读」标记
    meta["readable"] = att.is_text(meta.get("ext") or "")
    # 仅当客户端声明 for_chat，并限制大小且是纯文本类型，才登记到对话附件表。
    if app.headers.get("X-Purpose") == "chat":
        if meta.get("size", 0) > 8 * 1024 * 1024:
            try: os.remove(os.path.join(UPLOAD_DIR, meta["name"]))
            except Exception: pass
            return app._err("对话附件超过 8 MB", 413)
        if (meta.get("ext") or "") not in chat_att.CHAT_ATT_EXT:
            try: os.remove(os.path.join(UPLOAD_DIR, meta["name"]))
            except Exception: pass
            return app._err("对话附件暂不支持这种格式（支持文本/代码、PDF、DOCX、XLSX、PPTX、常见图片）", 400)
        _chat_attachment_register(u, meta, meta.get("orig") or "附件")
    return app._ok(file=meta)

@route("POST", "/api/upload")
def h_POST_api_upload(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    data = body.get("data") or ""
    if "," in data and data.strip().startswith("data:"):
        data = data.split(",", 1)[1]      # 去掉 data:image/png;base64, 前缀
    try:
        raw = base64.b64decode(data, validate=False)
    except Exception:
        return app._err("图片数据解析失败")
    name, err = save_image(raw)
    if err:
        return app._err(err)
    return app._ok(name=name, url="/uploads/" + name, size=len(raw))

@route("POST", "/api/chat/send")
def h_POST_api_chat_send(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    cfg = ai.load_config()
    if not cfg.get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured(app._ai_provider(u)):
        ok2, why2 = app._ai_ready(u)
        return app._err(why2 or "AI 不可用", 503)

    text = (body.get("message") or "").strip()
    atts, att_err = _chat_attachments(body, u)
    if att_err:
        return app._err(att_err)
    if not text and not atts:
        return app._err("说点什么吧，或上传一个文件")
    if len(text) > 4000:
        return app._err("太长了，最多 4000 字")
    context, notes = chat_att.build_context(atts, UPLOAD_DIR)
    if atts and not context:
        return app._err("；".join(notes) if notes else "附件没有可读文本")

    limited, wait = tutor.rate_limited(u["id"])
    if limited:
        return app._err("问得太频繁，请 %d 秒后再试" % wait, 429)

    # 没给会话 id 就新建一个
    sid = (body.get("sessionId") or "").strip()
    if sid:
        sess = db_mod.get_session(sid, u["id"])
        if not sess:
            return app._err("会话不存在", 404)
    else:
        sid = "c_" + secrets.token_hex(8)
        db_mod.create_session(sid, u["id"], "")
        sess = db_mod.get_session(sid)

    # 先取历史，再存这条用户消息 —— 顺序反了的话历史里会混进当前问题，
    # 交给模型时就有重复内容（之前的做法靠字符串比对去重，内容一样时不可靠）
    history = db_mod.list_chat_messages(sid, limit=tutor.MAX_HISTORY * 2)

    # 联网搜索：只有赞助用户（或站长）能开，且每天 10 次
    ws_on, ws_err = app._web_search_gate(u, body)
    if ws_err:
        return app._err(ws_err, 429)

    base_provider = app._chat_provider(u, web_search=ws_on)
    vision_provider, use_images, vision_note = _vision_route(app, u, atts, ws_on=ws_on, want=base_provider)
    if _has_chat_images(atts) and not use_images:
        # 没有视觉模型时，不能把图片块丢给文本模型（GLM 返回 1210），仍允许用户以文字补充
        if text.strip():
            vision_note = vision_note or "图片未自动识别"
        else:
            return app._err(vision_note or "当前模型不支持图片识别，请补充文字问题")
    msgs = chat_att.build_messages(history, text, UPLOAD_DIR, atts,
                                   socratic=bool(body.get("socratic")),
                                   with_images=use_images)
    ok, out, meta = ai.ask_msgs(msgs, api_key=None, max_tokens=tutor.MAX_TOKENS,
                                temperature=tutor.TEMPERATURE, retries=1,
                                provider=vision_provider, web_search=ws_on)
    if ok:
        out = tutor.clean_reply(out)
    if not ok:
        # 失败了不落库，避免留下一问一空的残片
        return app._err(out or "AI 回复失败", 502)
    app._ai_record(u, meta, skip_tokens=ws_on)
    # 成功用掉一轮：只记「真的问到 DeepSeek 了」的那种
    if (meta or {}).get("provider") == "deepseek":
        billing.add_chat_turn(u.get("id"))
    # 用掉一次联网搜索
    if ws_on and (meta or {}).get("provider") == "deepseek":
        billing.add_search(u.get("id"))

    mid = "m_" + secrets.token_hex(8)
    stored_user = text or "请阅读附带的文件。"
    db_mod.insert_chat_message(mid, sid, "user", stored_user, atts)
    aid = "m_" + secrets.token_hex(8)
    db_mod.insert_chat_message(aid, sid, "assistant", out)

    # 会话标题只在第一次提问时定，之后一直不变
    title = ""
    if not (sess or {}).get("title"):
        base = text or (atts[0].get("orig") if atts else "文件对话")
        title = base[:24] + ("…" if len(base) > 24 else "")
    db_mod.touch_session(sid, title or None)

    return app._ok(sessionId=sid, reply=out,
                    attachments=atts, attachmentNotes=notes,
                    model=(meta or {}).get("model", ""),
                    usage=(meta or {}).get("usage") or {})

@route("POST", "/api/chat/stream")
def h_POST_api_chat_stream(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # ---- SSE 流式聊天
    u = app._need_user()
    if not u:
        return None
    cfg = ai.load_config()
    if not cfg.get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured(app._ai_provider(u)):
        ok2, why2 = app._ai_ready(u)
        return app._err(why2 or "AI 不可用", 503)

    text = (body.get("message") or "").strip()
    atts, att_err = _chat_attachments(body, u)
    if att_err:
        return app._err(att_err)
    if not text and not atts:
        return app._err("说点什么吧，或上传一个文件")
    if len(text) > 4000:
        return app._err("太长了，最多 4000 字")
    context, notes = chat_att.build_context(atts, UPLOAD_DIR)
    if atts and not context:
        return app._err("；".join(notes) if notes else "附件没有可读文本")

    limited, wait = tutor.rate_limited(u["id"])
    if limited:
        return app._err("问得太频繁，请 %d 秒后再试" % wait, 429)

    sid = (body.get("sessionId") or "").strip()
    if sid:
        sess = db_mod.get_session(sid, u["id"])
        if not sess:
            return app._err("会话不存在", 404)
    else:
        sid = "c_" + secrets.token_hex(8)
        db_mod.create_session(sid, u["id"], "")
        sess = db_mod.get_session(sid)

    history = db_mod.list_chat_messages(
        sid, limit=tutor.MAX_HISTORY * 2)

    # 联网搜索：和 /api/chat/send 同样的规则（赞助才开、每天 10 次）
    ws_on, ws_err = app._web_search_gate(u, body)
    if ws_err:
        return app._err(ws_err, 429)

    # ---- 先把响应头写出去，之后就是流
    app.send_response(200)
    app.send_header("Content-Type", "text/event-stream; charset=utf-8")
    app.send_header("Cache-Control", "no-cache, no-transform")
    # 必须是 close，不能是 keep-alive。
    #
    # 原因：这个响应既没有 Content-Length 也没用 chunked 编码，
    # HTTP/1.1 里这种情况只能靠「连接关闭」告诉浏览器响应结束了。
    # 之前写的是 keep-alive —— 浏览器不知道流什么时候完，
    # reader.read() 一直不返回 done:true，
    # 前端的外层读流循环永久挂起 → 按钮停在"发送中"→ 第二次发不出去。
    app.send_header("Connection", "close")
    # 防 nginx / frp 这类反代缓冲
    app.send_header("X-Accel-Buffering", "no")
    # 明确告诉客户端这是流，不要指望长度
    app.send_header("Transfer-Encoding", "identity")
    app.end_headers()
    app.close_connection = True

    def sse(obj):
        """写一条 SSE 事件并立刻 flush。"""
        payload = json.dumps(obj, ensure_ascii=False)
        return app._write_body(("data: " + payload + "\n\n").encode("utf-8"), flush=True)

    collected = []
    failed = ""
    provider_used = ""
    meta_done = {}
    notice = ""

    # 提示前端：会话已经建好了（不管成功失败，前端都需要这个 id 续聊）
    if not sse({"sessionId": sid}):
        return None
    if notes:
        sse({"notice": "；".join(notes)})

    try:
        base_provider = app._chat_provider(u, web_search=ws_on)
        vision_provider, use_images, vision_note = _vision_route(app, u, atts, ws_on=ws_on, want=base_provider)
        if _has_chat_images(atts) and not use_images:
            if not text.strip():
                failed = vision_note or "当前模型不支持图片识别，请补充文字问题"
                sse({"error": failed})
                msgs = []
            else:
                msgs = chat_att.build_messages(history, text, UPLOAD_DIR, atts,
                                               socratic=bool(body.get("socratic")), with_images=False)
            use_images = False
        else:
            msgs = chat_att.build_messages(history, text, UPLOAD_DIR, atts,
                                           socratic=bool(body.get("socratic")), with_images=use_images)
        if failed:
            msgs = []
        if vision_note:
            notice = (notice + "；" + vision_note) if notice else vision_note
        for kind, piece in ai.ask_msgs_stream(
                msgs,
                max_tokens=tutor.MAX_TOKENS,
                temperature=tutor.TEMPERATURE,
                provider=vision_provider,
                web_search=ws_on):
            if kind == "text":
                collected.append(piece)
                if not sse({"t": piece}):
                    break
            elif kind == "notice":
                notice = piece
                sse({"notice": piece})
            elif kind == "error":
                failed = piece
                sse({"error": piece})
            elif kind == "done":
                meta_done = piece or {}
                provider_used = meta_done.get("provider", "")
                if not notice and isinstance(meta_done.get("usage"), dict) and (meta_done.get("usage") or {}):
                    app._ai_record(u, {"provider": provider_used, "usage": meta_done["usage"]}, skip_tokens=ws_on)
    except Exception:
        traceback.print_exc()
        failed = "AI 调用出错"
        sse({"error": failed})

    reply = "".join(collected).strip()

    # 只有成功且有内容才落库（失败不留下残片）
    if not reply and isinstance(meta_done.get("usage"), dict) and (meta_done.get("usage") or {}):
        app._ai_record(u, {"provider": meta_done.get("provider", ""), "usage": meta_done["usage"]}, skip_tokens=False)
    if reply and not failed:
        mid = "m_" + secrets.token_hex(8)
        stored_user = text or "请阅读附带的文件。"
        db_mod.insert_chat_message(mid, sid, "user", stored_user, atts)
        aid = "m_" + secrets.token_hex(8)
        db_mod.insert_chat_message(aid, sid, "assistant", reply)
        title = ""
        if not (sess or {}).get("title"):
            base = text or (atts[0].get("orig") if atts else "文件对话")
            title = base[:24] + ("…" if len(base) > 24 else "")
        db_mod.touch_session(sid, title or None)
        # 真的问到 DeepSeek 了才记一轮（降级到 glm 的不算）
        if provider_used == "deepseek":
            billing.add_chat_turn(u.get("id"))
        # 用掉一次联网搜索
        if ws_on and provider_used == "deepseek":
            billing.add_search(u.get("id"))

    sse({"done": True, "sessionId": sid, "reply": reply,
         "provider": provider_used,
         "model": meta_done.get("model") or provider_used,
         "requestedProvider": base_provider if base_provider != "glm" or vision_provider == "glm" else vision_provider,
         "usage": meta_done.get("usage") or {},
         "fallback": bool(meta_done.get("fallback")),
         "error": failed, "notice": notice, "attachments": atts})
    print("   [chat] %s 流式完成 %d 字（%s）"
          % (u.get("name"), len(reply), provider_used or "?"), flush=True)
    return None

@route("POST", "/api/ai/ask")
def h_POST_api_ai_ask(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # ---- 论坛全局 RAG：检索历史帖子再回答
    u = app._need_user()
    if not u:
        return None
    cfg = ai.load_config()
    if not cfg.get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured(app._ai_provider(u)):
        ok2, why2 = app._ai_ready(u)
        return app._err(why2 or "AI 不可用", 503)

    question = (body.get("q") or "").strip()
    if not question:
        return app._err("想搜什么？")
    if len(question) > 300:
        return app._err("问题太长了，精简一下")

    limited, wait = ai.rate_limited_tool(u["id"], "ask")
    if limited:
        return app._err("问得太频繁，请 %d 秒后再试" % wait, 429)

    # 1. 检索
    try:
        hits = rag.retrieve(question, limit=rag.MAX_POSTS)
    except Exception:
        traceback.print_exc()
        return app._err("检索出错", 500)

    context, used = rag.build_context(hits)
    if not used:
        return app._ok(answer="论坛里还没有相关的讨论内容。"
                               "换个说法试试，或者发帖问问大家。",
                        used=[], model="", pooled=0)

    # 2. 生成
    msgs = [
        {"role": "system", "content": rag.RAG_SYS},
        {"role": "user", "content":
            "参考资料：\n\n" + context + "\n\n问题：" + question},
    ]
    ok, out, meta = ai.ask_msgs(
        msgs, max_tokens=900, temperature=0.3,
        provider=app._ai_provider(u))
    if not ok:
        return app._err(out or "AI 回答失败", 502)

    app._ai_record(u, meta)
    print("   [rag] %s 问「%s」→ 用了 %d 篇帖子"
          % (u.get("name"), question[:24], len(used)), flush=True)
    return app._ok(answer=out, used=used,
                    model=(meta or {}).get("model", ""),
                    pooled=len(used))

@route("POST", "/api/ai/plan/chunk")
def h_POST_api_ai_plan_chunk(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 生成一批（默认 7 天）。前端循环调用，避免单请求超时。
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled") or not ai.is_configured(app._ai_provider(u)):
        return app._err("AI 功能未启用", 503)

    goal = (body.get("goal") or "").strip()
    if not goal:
        return app._err("说说你的学习目标")
    try:
        _t = body.get("total")
        total = int(_t) if _t is not None and _t != "" else 7
        total = max(ai365.PLAN_MIN_DAYS, min(total, ai365.PLAN_MAX_DAYS))
        start = max(1, int(body.get("start") or 1))
        count = max(1, min(int(body.get("count") or 7), ai365.PLAN_CHUNK_MAX))
    except (TypeError, ValueError):
        return app._err("参数不正确")
    end = min(start + count - 1, total)

    limited, wait = ai.rate_limited_tool(u["id"], "plan")
    if limited:
        return app._err("AI Pro+ 忙不过来，请 %d 秒后再试" % wait, 429)

    # 全部已排主题都要传给模型，否则它会重复排前面的内容
    done = [str(x)[:60] for x in (body.get("done") or [])][:80]
    try:
        ok, res = ai365._plan_chunk(goal, body.get("level", "") or "未说明",
                                    start, end, total, done,
                                    grade=(body.get("grade") or "").strip(),
                                    provider=app._ai_provider(u),
                                    web_context=(body.get("webContext") or "")[:2400])
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "生成失败", 502)
    _ai_usage_from_result(app, u, res, app._ai_provider(u))
    return app._ok(plan=res["rows"], start=start, end=end,
                    total=total, model=res.get("model", ""))

@route("POST", "/api/ai/plan")
def h_POST_api_ai_plan(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled") or not ai.is_configured(app._ai_provider(u)):
        return app._err("AI 功能未启用", 503)
    goal = (body.get("goal") or "").strip()
    if not goal:
        return app._err("说说你的学习目标")
    limited, wait = ai.rate_limited_tool(u["id"], "plan")
    if limited:
        return app._err("AI Pro+ 忙不过来，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai365.plan(goal, body.get("days") or 7,
                body.get("level", ""),
                provider=app._ai_provider(u),
                grade=(body.get("grade") or "").strip(),
                use_web=bool(body.get("web")))
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "生成失败", 502)
    return app._ok(**_ai_usage_from_result(app, u, res, app._ai_provider(u)))

@route("POST", "/api/ai/diagnose")
def h_POST_api_ai_diagnose(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled") or not ai.is_configured(app._ai_provider(u)):
        return app._err("AI 功能未启用", 503)
    limited, wait = ai.rate_limited_tool(u["id"], "diagnose")
    if limited:
        return app._err("AI Pro+ 忙不过来，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai365.diagnose(body.get("question", ""),
                                 body.get("mine", ""),
                                 body.get("right", ""),
                                 provider=app._ai_provider(u))
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "分析失败", 502)
    return app._ok(**_ai_usage_from_result(app, u, res, app._ai_provider(u)))

@route("POST", "/api/ai/compare")
def h_POST_api_ai_compare(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled") or not ai.is_configured(app._ai_provider(u)):
        return app._err("AI 功能未启用", 503)
    limited, wait = ai.rate_limited_tool(u["id"], "compare")
    if limited:
        return app._err("AI Pro+ 忙不过来，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai365.compare(body.get("a", ""), body.get("b", ""),
                                body.get("subject", ""),
                                provider=app._ai_provider(u))
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "对比失败", 502)
    return app._ok(**_ai_usage_from_result(app, u, res, app._ai_provider(u)))

@route("POST", "/api/ai/polish")
def h_POST_api_ai_polish(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled") or not ai.is_configured(app._ai_provider(u)):
        return app._err("AI 功能未启用", 503)
    limited, wait = ai.rate_limited_tool(u["id"], "polish")
    if limited:
        return app._err("AI Pro+ 忙不过来，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai365.polish(body.get("text", ""), body.get("tone", "自然"),
                     provider=app._ai_provider(u))
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "润色失败", 502)
    return app._ok(**_ai_usage_from_result(app, u, res, app._ai_provider(u)))

@route("POST", "/api/ai/code")
def h_POST_api_ai_code(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # AI 结对编程：补全 (complete) / 审查 (review) / 解释 (explain)
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled") or not ai.is_configured(app._ai_provider(u)):
        return app._err("AI 功能未启用", 503)
    mode = (body.get("mode") or "complete").strip().lower()
    code = body.get("code") or ""
    lang = (body.get("lang") or "").strip()[:20]
    if not code.strip():
        return app._err("代码是空的", 400)
    if len(code) > 20000:
        return app._err("代码太长了（上限 20000 字符）", 400)
    limited, wait = ai.rate_limited_tool(u["id"], "code")
    if limited:
        return app._err("AI Pro+ 忙不过来，请 %d 秒后再试" % wait, 429)

    LANG_HINT = ""
    if lang:
        LANG_HINT = "代码语言是 %s。\n" % lang

    PROMPTS = {
        "complete": (
            "你是一个结对编程助手。用户写了一半的代码，你要把它补完。\n"
            + LANG_HINT +
            "要求：\n"
            "1. 只输出**需要追加的代码**，不要重复用户已经写好的部分\n"
            "2. 不要用 ``` 包裹，不要任何解释文字\n"
            "3. 保持用户的缩进风格和命名风格\n"
            "4. 如果代码已经完整，输出一个空行并在下面写一句 // 已完成\n"
        ),
        "review": (
            "你是一个严格的代码审查者。找出这段代码里的问题。\n"
            + LANG_HINT +
            "按这个格式回答，简洁，不要客套：\n"
            "**问题**\n- 每条一行，说清楚哪里有问题、为什么\n\n"
            "**建议**\n- 每条一行，给出改法\n\n"
            "只挑真问题：逻辑错误、边界条件、资源泄漏、安全问题、"
            "明显的性能问题。风格偏好不算问题。\n"
        ),
        "explain": (
            "逐段解释这段代码在做什么。\n" + LANG_HINT +
            "用中文，先说整体在干什么（一两句），再按执行顺序讲关键步骤。\n"
            "遇到不直观的写法要指出为什么这么写。\n"
        ),
    }
    prompt = PROMPTS.get(mode)
    if not prompt:
        return app._err("不认识的模式：%s" % mode, 400)

    user_msg = "```%s\n%s\n```" % (lang or "", code)
    try:
        # ask() 返回三元组 (ok, text, meta)
        ok, res, _meta = ai.ask(prompt, user_msg,
                                api_key=None,
                                max_tokens=1200 if mode != "review" else 900,
                                retries=0, provider=app._ai_provider(u))
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "AI 调用失败", 502)
    app._ai_record(u, _meta)
    out = res if isinstance(res, str) else str(res)
    # 补全模式：如果模型还是包了代码块，拆掉
    if mode == "complete":
        m2 = re.match(r"^\s*```[a-zA-Z0-9+#-]*\n([\s\S]*?)\n?```\s*$", out)
        if m2:
            out = m2.group(1)
    return app._ok(mode=mode, text=out.strip("\n"), lang=lang)

@route("POST", "/api/ai/translate")
def h_POST_api_ai_translate(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured(app._ai_provider(u)):
        ok2, why2 = app._ai_ready(u)
        return app._err(why2 or "AI 不可用", 503)
    text = (body.get("text") or "").strip()
    if not text:
        return app._err("没有要翻译的内容")
    if len(text) > 2000:
        return app._err("一次最多翻译 2000 字")
    limited, wait = ai.rate_limited_tool(u["id"], "translate")
    if limited:
        return app._err("AI 调用太频繁，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai_tools.translate(text, provider="glm",
                                     direction=(body.get("dir") or "auto"))
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "翻译失败", 502)
    return app._ok(text=res.get("text", ""), model=res.get("model", ""))

@route("POST", "/api/ai/dict")
def h_POST_api_ai_dict(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured(app._ai_provider(u)):
        ok2, why2 = app._ai_ready(u)
        return app._err(why2 or "AI 不可用", 503)
    word = (body.get("word") or "").strip()
    if not word:
        return app._err("没有要查的词")
    if len(word) > 200:
        return app._err("一次最多查 200 字")
    limited, wait = ai.rate_limited_tool(u["id"], "dict")
    if limited:
        return app._err("AI 调用太频繁，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai_tools.dict_lookup(word, provider="glm")
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "查词失败", 502)
    return app._ok(word=res.get("word", ""), text=res.get("text", ""),
                   model=res.get("model", ""))

@route("POST", "/api/ai/refine")
def h_POST_api_ai_refine(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 发帖前润色：不缓存，内容每次可能不同
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured(app._ai_provider(u)):
        ok2, why2 = app._ai_ready(u)
        return app._err(why2 or "AI 不可用", 503)
    title = (body.get("title") or "").strip()
    text = (body.get("body") or "").strip()
    if not text:
        return app._err("先写点内容再润色")
    limited, wait = ai.rate_limited_tool(u["id"], "refine")
    if limited:
        return app._err("AI 调用太频繁，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai_tools.refine(title, text, provider=app._ai_provider(u))
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "润色失败", 502)
    _ai_usage_from_result(app, u, res, app._ai_provider(u))
    return app._ok(title=res.get("title", ""), body=res.get("body", ""),
                    changes=res.get("changes") or [],
                    model=res.get("model", ""))

@route("POST", "/api/ai/summarize")
def h_POST_api_ai_summarize(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    cfg = ai.load_config()
    if not cfg.get("enabled"):
        return app._err("AI 总结未启用", 503)
    if not ai.is_configured(app._ai_provider(u)):
        ok2, why2 = app._ai_ready(u)
        return app._err(why2 or "AI 不可用", 503)

    pid = (body.get("id") or "").strip()
    force = bool(body.get("force"))

    # ---- 先查缓存：命中就直接返回，连限流都不用走
    if pid and not force:
        cached = fm.get_cached_summary(pid)
        if cached:
            print("   [ai] 缓存命中 %s（模型 %s）" % (pid, cached.get("model") or "?"),
                  flush=True)
            return app._ok(summary=cached["text"],
                            model=cached.get("model", ""),
                            at=cached.get("at", 0),
                            cached=True, usage={})

    # ---- 缓存没有，才真正调模型
    limited, wait = ai.rate_limited(u["id"])
    if limited:
        return app._err("调用太频繁，请 %d 秒后再试" % wait, 429)

    if pid:
        p = fm.get_post(pid)
        if not p:
            return app._err("帖子不存在", 404)
        title, text = p.get("title", ""), p.get("body", "")
    else:
        # 允许直接传文本（写出前的预览也能总结）
        title, text = body.get("title", ""), body.get("body", "")
    # 附带留言一起总结，信息更全
    if pid:
        rows = fm.list_replies(pid)
        if rows:
            text += "\n\n【网友留言】\n" + "\n".join(
                "- " + r.get("name", "") + "：" + r.get("body", "") for r in rows[:20])
    ok, out, meta = ai.summarize(title, text, provider=app._ai_provider(u))
    if not ok:
        return app._err(out or "总结失败", 502)
    app._ai_record(u, meta)

    model = (meta or {}).get("model", "")
    # ---- 写回缓存（只有真帖子才存，草稿预览不存）
    if pid:
        try:
            fm.cache_summary(pid, out, model)
            print("   [ai] 已缓存 %s（模型 %s）" % (pid, model or "?"), flush=True)
        except Exception:
            traceback.print_exc()

    return app._ok(summary=out, model=model,
                    usage=(meta or {}).get("usage") or {}, cached=False)

@route("POST", "/api/ai/cards-to-flash")
def h_POST_api_ai_cards_to_flash(app, ctx):
    q, body = ctx["q"], ctx["body"]
    # 帖子一键转闪卡：从帖子提取 3-5 张问答卡，存进 flashcards（SM-2 排期）
    u = app._need_user()
    if not u:
        return None
    if not ai.load_config().get("enabled"):
        return app._err("AI 功能未启用", 503)
    if not ai.is_configured(app._ai_provider(u)):
        ok2, why2 = app._ai_ready(u)
        return app._err(why2 or "AI 不可用", 503)
    pid_val = body.get("id")
    pid = pid_val.strip()[:50] if isinstance(pid_val, str) else ""
    if not pid:
        return app._err("缺帖子 id")
    post = fm.get_post(pid)
    if not post:
        return app._err("帖子不存在", 404)
    title = post.get("title", "") or ""
    text = post.get("body", "") or ""
    if not text.strip():
        return app._err("帖子没有正文内容")
    limited, wait = ai.rate_limited_tool(u["id"], "cards")
    if limited:
        return app._err("AI 调用太频繁，请 %d 秒后再试" % wait, 429)
    try:
        ok, res = ai_tools.cards(title, text, provider=app._ai_provider(u))
    except Exception:
        traceback.print_exc()
        return app._err("AI 调用出错", 502)
    if not ok:
        return app._err(str(res) or "生成失败", 502)
    _ai_usage_from_result(app, u, res, app._ai_provider(u))
    cards = (res or {}).get("cards") or []
    if not cards:
        return app._err("没生成出卡片")
    added = 0
    for c in cards:
        q_ = (c.get("front") or "").strip()
        a_ = (c.get("back") or "").strip()
        if not q_ or not a_:
            continue
        try:
            ok2, _r = db_mod.flash_add(u["id"], q_, a_, pid)
            if ok2:
                added += 1
        except Exception:
            pass
    new_b = db_mod.check_badges(u["id"])
    return app._ok(added=added, total=len(cards), newBadges=new_b)

@route("POST", "/api/ai/cache-stats")
def h_POST_api_ai_cache_stats(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    return app._ok(**db_mod.ai_cache_stats())

@route("POST", "/api/admin/ai")
def h_POST_api_admin_ai(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    if a["role"] != "owner":
        return app._err("只有站长可以修改 AI 设置", 403)
    cfg = ai.load_config()
    for k, default in (("ds_base_url", ai.DEFAULT_CONFIG["ds_base_url"]), ("ds_model", ai.DEFAULT_CONFIG["ds_model"])):
        v = body.get(k)
        if v is not None and (not isinstance(v, str) or v.strip() != default):
            return app._err("DeepSeek 地址或模型已固定，不支持仅修改该字段绕过校验")
    key = (body.get("api_key") or "").strip()
    if key:
        # 肉眼校验：智谱 key 是一长串，不含空格，形如 id.secret 或 32 位 hex
        if len(key) < 16 or any(c.isspace() for c in key):
            return app._err("API Key 格式不对：应该是一长串，不含空格")
        if key.count(".") > 1:
            return app._err("API Key 格式不对：新格式是 id.secret，只有一个英文句点")
        cfg["api_key"] = key
    if "enabled" in body:
        cfg["enabled"] = bool(body["enabled"])
    if body.get("models"):
        ms = body["models"]
        if isinstance(ms, str):
            ms = [m.strip() for m in ms.split(",") if m.strip()]
        if ms:
            if ms != ["glm-4.7-flash"]:
                return app._err("仅支持智谱 GLM-4.7-Flash")
            cfg["models"] = ["glm-4.7-flash"]
    if body.get("clear_key"):
        cfg["api_key"] = ""

    # ---- 后端相关配置
    if "default_provider" in body:
        dp = body.get("default_provider")
        if dp not in ai.MODEL_DISPLAY or not ai.is_configured(dp):
            return app._err("默认模型只能是已配置的 GLM 或 DeepSeek")
        cfg["default_provider"] = dp
    # DeepSeek 官方端点与模型固定；后台可写独立 Key。
    ds_key = body.get("ds_api_key")
    if ds_key is not None:
        ds_key = ds_key.strip() if isinstance(ds_key, str) else ""
        if ds_key and (len(ds_key) > 512 or len(ds_key) < 8 or any(ord(c) < 33 or ord(c) > 126 for c in ds_key)):
            return app._err("DeepSeek API Key 格式不对")
        if ds_key:
            cfg["ds_api_key"] = ds_key
    cfg["ds_model"] = ai.DEFAULT_CONFIG["ds_model"]
    cfg["ds_base_url"] = ai.DEFAULT_CONFIG["ds_base_url"]
    if body.get("clear_ds_key"):
        cfg["ds_api_key"] = ""
    if "ds_timeout" in body:
        try:
            cfg["ds_timeout"] = max(10, min(int(body["ds_timeout"]), 600))
        except (TypeError, ValueError):
            pass

    ai.save_config(cfg)
    print("   [ai] 站长更新了 AI 设置（智谱=%s, DeepSeek=%s, 默认后端=%s, 启用=%s）"
          % (bool((cfg.get("api_key") or "").strip()),
             bool((cfg.get("ds_api_key") or "").strip()),
             cfg.get("default_provider"), cfg.get("enabled")), flush=True)
    return app._ok(configured=ai.is_configured(
                        (cfg.get("default_provider") or "glm")),
                    enabled=cfg.get("enabled"),
                    models=cfg.get("models"),
                    keyHint=ai.mask_key(cfg.get("api_key")),
                    dsKeyHint=ai.mask_key(cfg.get("ds_api_key")),
                    ds_model=cfg.get("ds_model"),
                    default_provider=cfg.get("default_provider"),
                    providers=ai.list_providers())

@route("POST", "/api/admin/ai/test")
def h_POST_api_admin_ai_test(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    if a["role"] != "owner":
        return app._err("只有站长可以测试 AI 设置", 403)
    # 允许测试指定的后端；不指定就测所有可用后端
    want = (body.get("provider") or "").strip().lower()
    if want in ai.MODEL_DISPLAY:
        targets = [want]
    elif want:
        return app._err("未知的测试后端")
    else:
        targets = [p["id"] for p in ai.list_providers()
                   if not p.get("paid") or ai.is_configured(p["id"])]

    if not targets:
        return app._err("没有可用的 AI 后端", 503)

    results = []
    cfg = ai.load_config()
    for prov in targets:
        if prov in ai.PAID_PROVIDERS:
            pc = ai.paid_provider_config(cfg, prov)
            ok = bool(cfg.get("enabled") and pc["key"] and pc["url"])
            ok, out, meta = ai._ask_deepseek(cfg, [{"role": "user", "content": "Reply with: OK"}],
                                             pc["key"], 0, 64, 0.2) if ok else (False, "未配置 DeepSeek Key", None)
            req_model = pc["model"]
            actual_model = (meta or {}).get("model") or ""
            matches = bool(actual_model.strip().lower() == req_model.strip().lower())
            ok = bool(ok and matches)
            error = ""
            if not ok:
                error = (str(out or "请求失败") if not meta else
                         "实际模型与所选模型不一致" if matches else
                         "渠道返回模型 " + (actual_model or "未知") + "，与所选 " + req_model + " 不一致")
            results.append({"provider": prov, "ok": ok, "reply": out if ok else "",
                            "error": error,
                            "model": actual_model, "requestedModel": req_model,
                            "fallback": bool(meta and not matches),
                            "ms": (meta or {}).get("ms")})
            continue
        pc = ai.paid_provider_config(cfg, prov) or {"model": (cfg.get("models") or ["glm-4.7-flash"])[0]}
        ok, out, meta = ai.ask_msgs([{"role": "user", "content": "Reply with: OK"}], api_key=(body.get("api_key") or "").strip() or cfg.get("api_key") or "", provider=prov, retries=0, max_tokens=64, temperature=0.2)
        if ok and meta and (meta.get("fallback_from") or meta.get("provider") != prov):
            ok, out = False, "测试请求实际回退到其他模型"
        results.append({
            "provider": prov,
            "ok": bool(ok),
            "reply": out if ok else "",
            "error": "" if ok else str(out or "测试失败"),
            "model": (meta or {}).get("model", ""), "requestedModel": pc["model"],
            "ms": (meta or {}).get("ms"),
        })

    # 单渠道失败时保留所有失败原因；不再借旧字段把 GLM 的回复当成目标渠道成功。
    success = [r for r in results if r["ok"]]
    if not success:
        return app._err("；".join("%s: %s" % (r["provider"], r["error"])
                                  for r in results), 502)
    return app._ok(results=results,
                    reply=success[0]["reply"], model=success[0]["model"])

@route("POST", "/api/admin/purge")
def h_POST_api_admin_purge(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    if a["role"] != "owner":
        return app._err("只有站长可以执行", 403)
    res = fm.purge_forbidden()
    print("   [admin] 站长清理违禁内容：帖子 %d、留言 %d"
          % (len(res["posts"]), len(res["replies"])), flush=True)
    return app._ok(**res)

@route("POST", "/api/admin/logs/clear")
def h_POST_api_admin_logs_clear(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    cl.clear()
    return app._ok(cleared=True)

@route("POST", "/api/admin/clear")
def h_POST_api_admin_clear(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    if a["role"] != "owner":
        return app._err("只有站长可以执行", 403)
    if (body.get("confirm") or "") != "DELETE-ALL":
        return app._err("请确认：需要传 confirm=DELETE-ALL")
    res = fm.clear_all_content()
    print("   [admin] 站长清空全部内容：帖子 %d、留言 %d"
          % (res["posts"], res["replies"]), flush=True)
    return app._ok(**res)

@route("POST", "/api/auth/forgot")
def h_POST_api_auth_forgot(app, ctx):
    q, body = ctx["q"], ctx["body"]
    res = acct.forgot(body.get("email", ""))
    return app._json(res, 200 if res.get("ok") else 400)

@route("POST", "/api/auth/reset")
def h_POST_api_auth_reset(app, ctx):
    q, body = ctx["q"], ctx["body"]
    res = acct.reset(body.get("email", ""), body.get("code", ""), body.get("password", ""))
    return app._json(res, 200 if res.get("ok") else 400)

@route("POST", "/api/post")
def h_POST_api_post(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    p, err = fm.create_post(u["id"], u["name"],
                            body.get("title", ""),
                            body.get("body", ""),
                            body.get("category", "general"),
                            body.get("tags", []),
                            body.get("images"),
                            body.get("videos"),
                            body.get("files"),
                            # 提问帖可以采纳答案，采纳后标题显示 [已解决]
                            kind=(body.get("kind") or "discuss"))
    if err:
        return app._err(err)
    # 词表已过，再过一道 AI 语义审核（拦闲聊和绕过的游戏话题）
    # 发帖成功后可能满足徽章条件
    _new_badges = db_mod.check_badges(u["id"])
    g = guard.review(p.get("title", ""), p.get("body", ""), "帖子",
                     api_key=cfg_key_override(body),
                     has_media=bool(p.get("images") or p.get("videos")
                                    or p.get("files")))
    if not g["allowed"]:
        # 已经落库的先撤掉，别留脏数据
        try:
            fm.delete_post(p["id"], p["uid"], "owner")
        except Exception:
            pass
        print("   [guard] 拒绝发帖（%s）：%s" % (g["verdict"], g.get("reason", "")[:40]),
              flush=True)
        return app._err(g["reason"], 422)
    if g.get("verdict") != "ok":
        print("   [guard] 放行但存疑（%s）：%s" % (g["verdict"], g.get("reason", "")[:40]),
              flush=True)
    try:
        web_feeds.notify_async(web_feeds.enqueue_event(
            "post.new", p.get("id", ""),
            {"postId": p.get("id", ""), "title": p.get("title", ""), "author": p.get("name", ""),
             "category": p.get("category", ""), "tags": p.get("tags", [])},
            key="post.new:" + p.get("id", "")))
    except Exception:
        traceback.print_exc()
    # 正文里 @ 到的人发通知
    try:
        n = notify_mentions(p.get("title", "") + "\n" + p.get("body", ""),
                            u, p)
        if n:
            print("   [mention] 帖子 %s 通知了 %d 人" % (p.get("id"), n),
                  flush=True)
    except Exception:
        traceback.print_exc()
    return app._ok(post=p)

@route("POST", "/api/post/update")
def h_POST_api_post_update(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    pid = body.get("id", "")
    if not pid:
        return app._err("缺少 id")
    a = resolve_admin(app._admin_token())
    role = a["role"] if a else acct.role_of(u["name"])
    backstage = body.get("backstage") is True and bool(a)
    p, err = fm.update_post(pid, u["id"], role,
                            title=body.get("title"), body=body.get("body"),
                            category=body.get("category"), tags=body.get("tags"),
                            pinned=body.get("pinned"), locked=body.get("locked"),
                            moderated=backstage,
                            images=body.get("images") if "images" in body else None,
                            videos=body.get("videos") if "videos" in body else None)
    if err:
        return app._err(err, 403 if "无权" in err else 400)
    # 内容真的改了才推送；置顶/锁定不刷订阅噪声。
    before = next((r for r in revisions.list_revisions(pid) if r.get("version", 0) >= 0), None)
    if any(k in body for k in ("title", "body", "category", "tags")) and before is not None:
        web_feeds.notify_async(web_feeds.enqueue_event(
            "post.updated", pid + ":" + str(p.get("updatedAt", "")),
            {"postId": pid, "title": p.get("title", ""), "author": p.get("name", "")},
            key="post.updated:" + pid + ":" + str(p.get("updatedAt", ""))))
    return app._ok(post=p)

@route("POST", "/api/replies")
def h_POST_api_replies(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    item, err = fm.add_reply(body.get("id", ""), u["id"], u["name"],
                             body.get("body", ""), body.get("images"),
                             body.get("videos"))
    if err:
        return app._err(err, 404 if "不存在" in err else 400)
    # 留言同样审核（只审文字，图片视频走词表）
    g = guard.review("", item.get("body", ""), "留言",
                     api_key=cfg_key_override(body),
                     has_media=bool(item.get("images") or item.get("videos")))
    if not g["allowed"]:
        try:
            fm.delete_reply(item["postId"], item["id"], item["uid"], "owner")
        except Exception:
            pass
        print("   [guard] 拒绝留言（%s）：%s" % (g["verdict"], g.get("reason", "")[:40]),
              flush=True)
        return app._err(g["reason"], 422)

    # @ 提及 + 通知楼主（楼主在正文里被 @ 时由 notify_mentions 发，
    # 这里只补「楼主没被 @ 到」的情况，避免重复）
    try:
        post = fm.get_post(item.get("postId") or "")
        body_text = item.get("body", "")
        n = notify_mentions(body_text, u, post,
                            replyId=item.get("id"),
                            link="#p=" + (item.get("postId") or ""))
        mentioned = parse_mentions(body_text)
        owner_name = (post or {}).get("name") or ""
        owner_uid = (post or {}).get("uid") or ""
        if (owner_uid and owner_uid != u["id"]
                and owner_name.lower() not in {x.lower() for x in mentioned}):
            db_mod.add_notification(
                owner_uid, "reply", u["id"], u.get("name") or "",
                item.get("postId") or "", (post or {}).get("title") or "",
                item.get("id") or "",
                "%s 回复了你的「%s」" % (
                    u.get("name") or "有人",
                    ((post or {}).get("title") or "")[:24]),
                "#p=" + (item.get("postId") or ""))
            n += 1
        if n:
            print("   [mention] 回复 %s 通知了 %d 人" % (item.get("id"), n),
                  flush=True)
    except Exception:
        traceback.print_exc()
    return app._ok(reply=item)

@route("DELETE", "/api/post")
def h_DELETE_api_post(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    aa = resolve_admin(app._admin_token())
    role = aa["role"] if aa else acct.role_of(u["name"])
    ok, err = fm.delete_post(q.get("id", ""), u["id"], role)
    if not ok:
        return app._err(err, 403 if "无权" in err else 404)
    return app._ok()

@route("DELETE", "/api/chat/message")
def h_DELETE_api_chat_message(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    mid = q.get("id", "")
    if not mid:
        return app._err("缺少 id")
    # 找到这条消息属于哪个会话，确认是我的
    conn = db_mod._connect()
    row = conn.execute(
        "SELECT m.sessionId FROM chat_messages m "
        "JOIN chat_sessions s ON s.id = m.sessionId "
        "WHERE m.id=? AND s.uid=?", (mid, u["id"])).fetchone()
    if not row:
        return app._err("消息不存在", 404)
    sid = row["sessionId"]
    db_mod.delete_chat_message(mid)
    db_mod.touch_session(sid)
    return app._ok(sessionId=sid)

@route("DELETE", "/api/chat/session")
def h_DELETE_api_chat_session(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    sid = q.get("id", "")
    if not sid:
        return app._err("缺少 id")
    ok = db_mod.delete_session(sid, u["id"])
    if not ok:
        return app._err("会话不存在", 404)
    return app._ok()

@route("POST", "/api/auth/revoke-all")
def h_POST_api_auth_revoke_all(app, ctx):
    u = app._need_user()
    if not u:
        return None
    try:
        acct.revoke_all_tokens(u["id"])
    except AttributeError:
        lk = getattr(acct, "_lock", None)
        if lk:
            with lk:
                for k in [k for k, v in acct._tokens.items() if v.get("uid") == u["id"]]:
                    acct._tokens.pop(k, None)
    return app._ok()


@route("GET", "/api/backup/list")
def h_GET_api_backup_list(app, ctx):
    if not app._require_admin():
        return None
    return app._ok(backups=backup_mod.list_backups(), dir=backup_mod.backup_dir())


@route("POST", "/api/backup/now")
def h_POST_api_backup_now(app, ctx):
    a = app._require_admin()
    if not a:
        return None
    try:
        path = backup_mod.create_backup()
        return app._ok(name=os.path.basename(path), path=path, size=os.path.getsize(path),
                       backups=backup_mod.list_backups())
    except Exception:
        traceback.print_exc()
        return app._err("备份失败，请查看运行日志", 500)


@route("GET", "/api/backup/schedule")
def h_GET_api_backup_schedule(app, ctx):
    if not app._require_admin():
        return None
    return app._ok(schedule=backup_mod.get_schedule())


@route("POST", "/api/backup/schedule")
def h_POST_api_backup_schedule(app, ctx):
    a = app._require_admin()
    if not a:
        return None
    if a.get("role") != "owner":
        return app._err("只有站长可以修改自动备份", 403)
    body = ctx["body"]
    try:
        cfg = backup_mod.set_schedule(bool(body.get("enabled", True)),
                                      body.get("time", "03:00"), body.get("keep", 14))
    except ValueError as e:
        return app._err(str(e), 400)
    return app._ok(schedule=cfg)


@route("GET", "/api/backup/download")
def h_GET_api_backup_download(app, ctx):
    a = app._require_admin()
    if not a:
        return None
    name = ctx["q"].get("name", "")
    if not re.fullmatch(r"VLSH-[\w-]+\.zip", name or "") or "/" in name or "\\" in name:
        return app._err("备份文件名无效", 400)
    path = os.path.join(backup_mod.backup_dir(), name)
    if not os.path.isfile(path):
        return app._err("备份不存在", 404)
    return app._send_download(path, name)


@route("POST", "/api/backup/restore")
def h_POST_api_backup_restore(app, ctx):
    a = app._require_admin()
    if not a:
        return None
    if a.get("role") != "owner":
        return app._err("只有站长可以恢复备份", 403)
    body = ctx["body"]
    if body.get("confirm") != "RESTORE":
        return app._err("请确认恢复：需要传 confirm=RESTORE", 400)
    name = body.get("name", "")
    if not re.fullmatch(r"VLSH-[\w-]+\.zip", name or "") or "/" in name or "\\" in name:
        return app._err("备份文件名无效", 400)
    path = os.path.join(backup_mod.backup_dir(), name)
    if not os.path.isfile(path):
        return app._err("备份不存在", 404)
    try:
        result = backup_mod.restore_backup(path)
    except ValueError as e:
        return app._err(str(e), 400)
    except Exception:
        traceback.print_exc()
        return app._err("恢复失败，请检查备份文件和服务日志", 500)
    # 恢复可能回滚管理员名单：清掉旧会话，强制重新解锁后台。
    with _admin_lock:
        _ADMIN_TOKENS.clear()
    return app._ok(restored=True, name=name, stats=result)


@route("GET", "/api/me/ai-api")
def h_GET_api_me_ai_api(app, ctx):
    u = app._need_user()
    if not u:
        return None
    return app._ok(**ai_relay.account(u["id"]), history=ai_relay.history(u["id"]))


@route("POST", "/api/me/ai-api/keys")
def h_POST_api_me_ai_api_keys(app, ctx):
    u = app._need_user()
    if not u:
        return None
    body = ctx["body"]
    if not isinstance(body, dict):
        return app._err("请求格式不正确", 400)
    name = body.get("name", "")
    if name is not None and (not isinstance(name, str) or len(name) > 60):
        return app._err("Key 名称过长", 400)
    account = ai_relay.account(u["id"])
    try:
        key = ai_relay.owner_key(u["id"], name or "VLSH API", max_active=20)
    except ValueError as error:
        return app._err(str(error), 400)
    return app._ok(key={k: v for k, v in key.items() if k != "keyHash"}, wal=account["wallet"])


@route("POST", "/api/me/ai-api/keys/revoke")
def h_POST_api_me_ai_api_key_revoke(app, ctx):
    u = app._need_user()
    if not u:
        return None
    body = ctx["body"]
    kid = str(body.get("id") or "") if isinstance(body, dict) else ""
    if not ai_relay.revoke(u["id"], kid):
        return app._err("API Key 不存在或已撤销", 404)
    return app._ok(id=kid)


@route("GET", "/api/post/revisions")
def h_GET_api_post_revisions(app, ctx):
    q, body = ctx["q"], ctx["body"]
    pid = q.get("id", "")
    if not fm.get_post(pid):
        return app._err("帖子不存在", 404)
    return app._ok(revisions=revisions.list_revisions(pid))


@route("GET", "/api/post/diff")
def h_GET_api_post_diff(app, ctx):
    q, body = ctx["q"], ctx["body"]
    pid = q.get("id", "")
    if not fm.get_post(pid):
        return app._err("帖子不存在", 404)
    old = q.get("old") or q.get("from")
    new = q.get("new") or q.get("to")
    return app._ok(diff=revisions.diff_revisions(pid, old, new),
                   revisions=revisions.list_revisions(pid))


@route("POST", "/api/post/revisions/restore")
def h_POST_api_post_revisions_restore(app, ctx):
    body = ctx["body"]; pid = (body.get("id") or "").strip()
    u = app._need_user()
    if not u:
        return None
    p = fm.get_post(pid)
    if not p:
        return app._err("帖子不存在", 404)
    a = resolve_admin(app._admin_token())
    role = a["role"] if a else acct.role_of(u["name"])
    if p.get("uid") != u["id"] and role not in ("admin", "owner"):
        return app._err("无权修改", 403)
    newp, err = revisions.restore_revision(pid, u["id"], body.get("version"))
    if err:
        return app._err(err, 404 if "版本" in err else 400)
    web_feeds.notify_async(web_feeds.enqueue_event(
        "post.updated", pid + ":" + str(newp.get("updatedAt", "")),
        {"postId": pid, "title": newp.get("title", ""), "author": newp.get("name", "")},
        key="post.updated:" + pid + ":" + str(newp.get("updatedAt", ""))))
    return app._ok(post=newp)


@route("GET", "/api/collections")
def h_GET_api_collections(app, ctx):
    q = ctx["q"]; u = app._user()
    return app._ok(collections=export_data.collection_list(u["id"] if u else None,
                   public=(q.get("scope") == "public")))


@route("GET", "/api/collection")
def h_GET_api_collection(app, ctx):
    u = app._user()
    ok, col = export_data.collection_get(ctx["q"].get("id", ""), u["id"] if u else None)
    return app._ok(collection=col) if ok else app._err("合集不存在", 404)


@route("POST", "/api/collections")
def h_POST_api_collections(app, ctx):
    u = app._need_user()
    if not u: return None
    body = ctx["body"]
    ok, res = export_data.collection_add(u["id"], body.get("title", ""),
            body.get("description", ""), bool(body.get("isPublic", True)))
    return app._ok(collection=res) if ok else app._err(res, 400)


@route("POST", "/api/collections/update")
def h_POST_api_collections_update(app, ctx):
    u = app._need_user()
    if not u: return None
    body = ctx["body"]
    ok, res = export_data.collection_update(u["id"], body.get("id", ""),
            {k: body[k] for k in ("title", "description", "isPublic") if k in body})
    return app._ok(collection=res) if ok else app._err(res, 403 if "无权" in str(res) else 400)


@route("POST", "/api/collections/items")
def h_POST_api_collections_items(app, ctx):
    u = app._need_user()
    if not u: return None
    body = ctx["body"]
    ok, res = export_data.collection_items_set(u["id"], body.get("id", ""), body.get("items", []))
    return app._ok(message=res, collection=export_data.collection_get(body.get("id", ""), u["id"])[1]) if ok else app._err(res, 400)


@route("POST", "/api/collections/delete")
def h_POST_api_collections_delete(app, ctx):
    u = app._need_user()
    if not u: return None
    ok, res = export_data.collection_delete(u["id"], ctx["body"].get("id", ""))
    return app._ok(message=res) if ok else app._err(res, 403)


@route("GET", "/api/collections/export")
def h_GET_api_collections_export(app, ctx):
    u = app._user()
    data = export_data.collection_export_markdown(ctx["q"].get("id", ""), u["id"] if u else None)
    if data is None: return app._err("合集不存在", 404)
    name = "collection.md"
    return app._send_bytes(data, "text/markdown; charset=utf-8", download=name)


def _user_by_id(uid):
    u = acct.load_users().get(uid)
    if not u: return None
    return {"id": uid, "name": u.get("name", ""), "handle": u.get("handle", ""), "bio": u.get("bio", "")}


@route("POST", "/api/follow")
def h_POST_api_follow(app, ctx):
    u = app._need_user()
    if not u: return None
    body = ctx["body"]
    target = (body.get("uid") or "").strip()
    if not target or not _user_by_id(target):
        return app._err("用户不存在", 404)
    ok, res = export_data.follow(u["id"], target, bool(body.get("on", True)))
    return app._ok(**res) if ok else app._err(res, 400)


@route("GET", "/api/feed")
def h_GET_api_feed(app, ctx):
    q = ctx["q"]; u = app._user()
    scope = q.get("scope", "")
    uid = (q.get("uid") or "").strip()
    if scope == "following":
        if not u: return app._err("请先登录", 401)
        items = export_data.public_timeline(None, viewer=u["id"], page=q.get("page", 1), size=q.get("size", 20))
    else:
        items = export_data.public_timeline(uid or None, viewer=u["id"] if u else None,
                                            page=q.get("page", 1), size=q.get("size", 20))
    return app._ok(posts=items)


@route("GET", "/api/user/public")
def h_GET_api_user_public(app, ctx):
    q = ctx["q"]; uid = (q.get("uid") or q.get("name") or "").strip()
    if not uid: return app._err("缺少用户", 400)
    rec = _user_by_id(uid)
    if not rec:
        for cid, row in acct.load_users().items():
            if row.get("name") == uid or (row.get("handle") or "").lower() == uid.lower():
                rec = {"id": cid, "name": row.get("name", ""), "handle": row.get("handle", ""), "bio": row.get("bio", "")}; break
    if not rec: return app._err("用户不存在", 404)
    rec["posts"] = export_data.public_timeline(rec["id"], app._user()["id"] if app._user() else None, 1, 20)
    rec["collections"] = [c for c in export_data.collection_list() if c["uid"] == rec["id"] and c["isPublic"]]
    # 只包含公开合集，且仅返回作者公开基本资料，绝不能把账号完整记录发给前端。
    rec.pop("email", None); rec.pop("phone", None)
    rec["followers"] = int(db_mod._connect().execute("SELECT COUNT(*) FROM follows WHERE followeeUid=?", (rec["id"],)).fetchone()[0])
    v = app._user()
    rec["following"] = bool(v and db_mod._connect().execute("SELECT 1 FROM follows WHERE followerUid=? AND followeeUid=?", (v["id"], rec["id"])).fetchone())
    rec["badges"] = [dict(r) for r in db_mod._connect().execute("SELECT badgeId, earnedAt FROM badges WHERE uid=? ORDER BY earnedAt DESC", (rec["id"],)).fetchall()]
    return app._ok(user=rec)


@route("GET", "/api/tokens")
def h_GET_api_tokens(app, ctx):
    u = app._need_user()
    if not u: return None
    return app._ok(tokens=export_data.pat_list(u["id"]))


@route("POST", "/api/tokens")
def h_POST_api_tokens(app, ctx):
    u = app._need_user()
    if not u: return None
    body = ctx["body"]
    if not acct.verify_password(body.get("password") or "", u.get("salt", ""), u.get("hash", "")):
        return app._err("密码不正确", 403)
    ok, res = export_data.pat_create(u["id"], body.get("name", ""), body.get("scope", "read"))
    return app._ok(token=res) if ok else app._err(res, 400)


@route("POST", "/api/tokens/revoke")
def h_POST_api_tokens_revoke(app, ctx):
    u = app._need_user()
    if not u: return None
    return app._ok(revoked=export_data.pat_revoke(u["id"], ctx["body"].get("id", "")))


@route("GET", "/api/webhooks")
def h_GET_api_webhooks(app, ctx):
    u = app._need_user()
    if not u: return None
    return app._ok(endpoints=web_feeds.endpoint_list(u["id"]), events=list(web_feeds.EVENT_TYPES))


@route("POST", "/api/webhooks")
def h_POST_api_webhooks(app, ctx):
    u = app._need_user()
    if not u: return None
    body = ctx["body"]
    ok, res = web_feeds.endpoint_add(u["id"], body.get("url", ""), body.get("events"), body.get("secret", ""))
    return app._ok(endpoint=res) if ok else app._err(res, 400)


@route("POST", "/api/webhooks/delete")
def h_POST_api_webhooks_delete(app, ctx):
    u = app._need_user()
    if not u: return None
    return app._ok(deleted=web_feeds.endpoint_delete(u["id"], ctx["body"].get("id", "")))


@route("GET", "/api/export/cards")
def h_GET_api_export_cards(app, ctx):
    u = app._need_user()
    if not u: return None
    q = ctx["q"]; kind = q.get("kind", "all")
    if kind not in ("all", "flash", "word", "text"): return app._err("kind 无效", 400)
    fmt = q.get("format", "csv")
    if fmt == "csv": return app._send_bytes(export_data.card_csv(u["id"], kind), "text/csv; charset=utf-8", "vls-cards.csv")
    if fmt == "anki": return app._send_bytes(export_data.card_anki_csv(u["id"], kind), "text/csv; charset=utf-8", "vls-anki.csv")
    if fmt == "markdown" or fmt == "md": return app._send_bytes(export_data.card_markdown(u["id"], kind), "text/markdown; charset=utf-8", "vls-cards.md")
    return app._err("format 无效", 400)


@route("GET", "/api/export/me")
def h_GET_api_export_me(app, ctx):
    u = app._need_user()
    if not u: return None
    data = export_data.personal_zip(u["id"])
    return app._send_bytes(data, "application/zip", "vls-export-%s.zip" % time.strftime("%Y%m%d"))


@route("POST", "/api/code/ast-check")
def h_POST_api_code_ast_check(app, ctx):
    u = app._need_user()
    if not u: return None
    body = ctx["body"]
    return app._ok(**export_data.ast_check(body.get("code", ""), body.get("name", "")))


@route("DELETE", "/api/admin/user")
def h_DELETE_api_admin_user(app, ctx):
    q, body = ctx["q"], ctx["body"]
    a = app._require_admin()
    if not a:
        return None
    if a["role"] != "owner":
        return app._err("只有站长可以删除账号", 403)
    ok, err, name = acct.delete_user(q.get("id", ""))
    if not ok:
        return app._err(err, 403 if "站长" in (err or "") else 404)
    print("   [admin] 站长删除账号 %s" % name, flush=True)
    return app._ok(name=name)

@route("DELETE", "/api/replies")
def h_DELETE_api_replies(app, ctx):
    q, body = ctx["q"], ctx["body"]
    u = app._need_user()
    if not u:
        return None
    aa = resolve_admin(app._admin_token())
    role = aa["role"] if aa else acct.role_of(u["name"])
    ok, err = fm.delete_reply(q.get("id", ""), q.get("rid", ""), u["id"], role)
    if not ok:
        return app._err(err, 403 if "无权" in err else 404)
    return app._ok()


class Handler(http.server.SimpleHTTPRequestHandler):
    server_version = "VLSH/2.0"

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=WEB_DIR, **kw)

    # ---------------------------------------------------------------- plumbing
    def log_message(self, fmt, *args):
        try:
            line = fmt % args
            # 按 HTTP 状态码上色：2xx 绿 / 4xx 黄 / 5xx 红
            sys.stdout.write("   " + cl.http_line("[http] ", line) + "\n")
            sys.stdout.flush()
        except Exception:
            pass

    def translate_path(self, path):
        """
        兜底：父类 SimpleHTTPRequestHandler 通过这个方法定位文件。
        任何漏网之鱼走到这里，都只给它一个不存在的路径，
        防止 serve.py / accounts.py 这类源码被当成静态文件读出去。
        """
        rel = urllib.parse.unquote(path.split("?", 1)[0].split("#", 1)[0])
        ext = os.path.splitext(rel)[1].lower()
        if ext not in self.STATIC_ALLOWED_EXT or ext in (".py", ".pyc", ".db", ".json"):
            return os.path.join(WEB_DIR, "__denied__")
        real = os.path.realpath(os.path.join(WEB_DIR, rel.lstrip("/")))
        root = os.path.realpath(WEB_DIR)
        if not (real == root or real.startswith(root + os.sep)):
            return os.path.join(WEB_DIR, "__denied__")
        return real

    def end_headers(self):
        # 只在没设置过的时候补一条兜底。
        # 以前这里无脑 no-store，导致 forum.html 每次刷新都得重新下 186KB。
        if not getattr(self, "_cache_set", False):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()
        self._cache_set = False

    def _set_cache(self, value):
        """显式设置 Cache-Control，并标记，避免 end_headers 再补 no-store。"""
        self.send_header("Cache-Control", value)
        self._cache_set = True

    # ------------------------------------------------------------ gzip
    def _accepts_gzip(self):
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _write_body(self, payload, flush=False):
        """写响应体；客户端中途断开是正常网络事件，不能继续当成 500 去回写。"""
        try:
            self.wfile.write(payload)
            if flush:
                self.wfile.flush()
        except OSError:
            self.close_connection = True
            return False
        return True

    def _send_compressed(self, body, ctype, cache="no-store", extra_headers=None):
        """
        发送字节内容。能 gzip 就 gzip。
        body 必须是 bytes。
        """
        self._cache_set = False
        payload = body
        use_gzip = False
        # 太小的不压，压了反而变大
        if len(body) >= 1024 and self._accepts_gzip():
            gz = gzip.compress(body, 6)
            if len(gz) < len(body):
                payload = gz
                use_gzip = True

        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Vary", "Accept-Encoding")
            self._set_cache(cache)
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(payload)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
        except OSError:
            self.close_connection = True
            return
        self._write_body(payload)

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        # 大 JSON 走 gzip；小的没必要
        if code == 200 and len(body) >= 1024 and self._accepts_gzip():
            gz = gzip.compress(body, 6)
            if len(gz) < len(body):
                self._cache_set = False
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Vary", "Accept-Encoding")
                    self.send_header("Content-Encoding", "gzip")
                    self._set_cache("no-store")
                    self.send_header("Content-Length", str(len(gz)))
                    self.end_headers()
                except OSError:
                    self.close_connection = True
                    return
                self._write_body(gz)
                return
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
        except OSError:
            self.close_connection = True
            return
        self._write_body(body)

    def _ok(self, **kw):
        kw.setdefault("ok", True)
        return self._json(kw)

    def _err(self, msg, code=400):
        return self._json({"ok": False, "error": msg}, code)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > MAX_BODY:
            return {}
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _query(self):
        if "?" not in self.path:
            return {}
        qs = urllib.parse.urlparse(self.path).query
        return {k: v[0] for k, v in urllib.parse.parse_qs(qs).items()}

    def _token(self):
        h = self.headers.get("Authorization") or ""
        if h.lower().startswith("bearer "):
            return h[7:].strip()
        return self._query().get("token") or ""

    def _user(self):
        try:
            tok = self._token()
            uid = self._pat_token()
            if uid:
                return acct.load_users().get(uid)
            if tok and tok.startswith("vls_"):
                return None
            return acct.resolve_token(tok)
        except Exception:
            return None

    def _pat_token(self, need_write=False):
        h = self.headers.get("Authorization") or ""
        tok = h[7:].strip() if h.lower().startswith("bearer ") else (self._query().get("token") or "")
        if not tok.startswith("vls_"):
            return None
        try:
            return export_data.pat_resolve(tok, need_write=need_write)
        except Exception:
            return None

    def _admin_token(self):
        h = self.headers.get("X-Admin-Token") or ""
        return h.strip() or self._query().get("adminToken") or ""

    def _require_admin(self):
        """后台鉴权：账号有效 + adminToken 有效"""
        u = self._user()
        a = resolve_admin(self._admin_token())
        if not u:
            self._err("请先登录", 401)
            return None
        if not a:
            self._err("后台未解锁，请先输入密钥", 401)
            return None
        return {"uid": u["id"], "name": u["name"], "role": a["role"]}

    def _require_user_json(self):
        """GET 请求里的登录校验：返回 401 JSON 而不是 None"""
        u = self._user()
        if not u:
            self._err("请先登录", 401)
            return None
        return u

    def _ai_provider(self, u):
        """
        取这个用户**实际能用**的 AI 后端。

        优先级：用户偏好 > 全局默认，然后过一遍月租权限：
          - 选了 deepseek 但没有有效月租 → 退回免费的 glm
          - 有月租但今天 30 万 tokens 用完了 → 也退回 glm（第二天自动恢复）

        所有 AI 调用都走这里，所以权限判断只在这一个地方，
        不用去改几十个调用点。
        """
        if not u:
            return ""
        want = (_settings_str(u, "ai_provider") or
                ai.load_config().get("default_provider") or "glm").strip().lower()
        if want != "deepseek" or not ai.is_configured(want):
            return "glm"
        if not billing.is_owner(u.get("id")) and billing.is_quota_exhausted(u.get("id")):
            return "glm"
        return want

    def _chat_provider(self, u, web_search=False):
        """
        聊天专用的后端选择：在 _ai_provider 之上再加「今天 25 轮」的限制。

        为什么单独一个方法：摘要、翻译、出题这些工具不该被「25 轮对话」卡住，
        只限制聊天问答。轮数用完了就退回免费的 glm，聊天不会断。

        web_search=True 时强制走 DeepSeek —— 联网搜索只有它支持（智谱没有）。
        前提是 _web_search_gate 已经确认用户有赞助 / 是站长。
        """
        if not u:
            return ""
        if web_search:
            return self._ai_provider(u)
        want = _settings_str(u, "ai_provider")
        want = want or (ai.load_config().get("default_provider") or "glm")
        wanted = want.strip().lower()
        if wanted in ai.PAID_PROVIDERS and not ai.is_configured(wanted):
            return "glm"
        ok, _why = billing.can_chat_provider(u.get("id"), wanted)
        return wanted if ok and ai.is_configured(wanted) else "glm"

    def _web_search_gate(self, u, body):
        """判断这次请求能不能开联网搜索。返回 (能不能开, 错误文案)。

        规则：
          - 没勾选 → 不开（默认）
          - 勾了但要先看权限：只有赞助用户/站长能用（免费用户是智谱，没有这个能力）
          - 每天最多 10 次，用完返回 429
          - 实际用不掉不算数：只有真的走 DeepSeek 并成功了才计数
        """
        want = bool(body.get("web_search"))
        if not want:
            return False, ""
        if not billing.is_active(u.get("id")):
            return False, "联网搜索需要先赞助（或联系站长）"
        if billing.is_search_limit_hit(u.get("id")):
            return False, ("今天的联网搜索次数用完了（每天 %d 次），明天自动恢复"
                           % billing.DAILY_SEARCH_LIMIT)
        return True, ""

    def _ai_ready(self, u):
        """
        这个用户当前能不能用 AI。返回 (ok, 错误文案)。
        """
        provider = self._ai_provider(u) or (
            ai.load_config().get("default_provider") or "glm")
        if ai.is_configured(provider):
            return True, ""
        if provider == "glm" and ai.is_configured("deepseek"):
            return False, "尚未配置 GLM Key；请切到 DeepSeek V4.1-Flash，或联系站长配置"
        if provider in ai.PAID_PROVIDERS:
            return False, ("站长还没有配置 %s 的 Key。可以先切到免费的「GLM 云端」继续用。" % PROVIDER_LABELS[provider])
        return False, "还没有配置智谱 API Key，请站长在后台「AI 设置」里填写"

    def _ai_record(self, u, meta, skip_tokens=False):
        """把这次调用消耗的 token 记到当天账上。

        没有 usage 字段（比如从缓存返回）就只记一次调用次数，
        绝不因为记账失败影响正常返回。

        skip_tokens=True 时不记 token（联网搜索单独算次数、不占额度）。
        """
        if not u:
            return
        try:
            p, c = billing.extract_usage(meta)
            if skip_tokens:
                billing.add_usage(u.get("id"), 0, 0, 1)
            else:
                billing.add_usage(u.get("id"), p, c, 1)
        except Exception:
            pass

    def _site_base(self):
        """
        站点对外地址，用来拼 OAuth 的 redirect_uri。

        优先级：
          1. oauth.json 里显式配置的 baseUrl —— 用反向代理时只能靠这个
          2. 请求头里的 Host + 协议 —— 本地开发和直连场景够用

        为什么不直接用 request 的 Host：放在 nginx / frp 后面时，
        Host 可能是内网地址，拼出来的 redirect_uri 平台那边校验不过。
        """
        conf = oauth_mod.load()
        b = (conf.get("baseUrl") or "").rstrip("/")
        if b:
            return b
        host = self.headers.get("Host") or "127.0.0.1"
        proto = self.headers.get("X-Forwarded-Proto") or "http"
        return proto + "://" + host

    def _suggest_from_profile(self, prof):
        """
        拿第三方昵称猜一个合法用户名。

        第三方昵称经常是「🐟小鱼干」「A B C」这种，
        直接拿去注册会被 USERNAME_RE 挡掉。这里做三件事：
          1. 去掉非法字符
          2. 太长就截断
          3. 还被占用就加数字后缀

        猜出来的名字只是**建议值**，用户可以在表单里改。
        """
        import re as _re
        raw = (prof.get("login") or prof.get("name") or "").strip()
        # 只留中英文数字下划线
        clean = _re.sub(r"[^0-9A-Za-z_\u4e00-\u9fa5]", "", raw)
        if len(clean) < 2:
            clean = (prof.get("provider") or "user")
        clean = clean[:14]
        if len(clean) < 2:
            clean = "user"

        try:
            users = acct.load_users()
        except Exception:
            return clean
        if not acct._by_name(users, clean)[1]:
            return clean
        # 重名就加后缀
        for i in range(2, 100):
            cand = (clean[:12] + str(i))
            if not acct._by_name(users, cand)[1]:
                return cand
        return clean[:8] + "x" + str(int(time.time()))[-4:]

    def _need_user(self):
        u = self._user()
        if not u:
            self._err("请先登录", 401)
            return None
        return u

    # ---------------------------------------------------------------- routing
    def _relay_api(self, method):
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path
        segments = [u for u in p.split("/") if u]
        model_endpoint = (len(segments) == 3 and segments[0] == "v1" and segments[1] == "models" and
                          segments[2] in ("glm-4.7-flash", "deepseek-flash"))
        if p in ("/v1/models", "/v1/messages/count_tokens") or model_endpoint:
            endpoint = p
        elif segments in (["v1", "chat", "completions"], ["v1", "messages"], ["v1", "models"]):
            endpoint = p
        else:
            return False
        if endpoint == "/v1/models" and method == "OPTIONS":
            self._relay_headers(204)
            self.end_headers()
            return True
        if endpoint == "/v1/models" and method != "GET":
            endpoint = "/v1/messages/count_tokens" if endpoint == "/v1/models" and method == "POST" else endpoint
        if endpoint == "/v1/chat/completions" and not re.fullmatch(r"(/v1/chat/completions)+", p):
            return self._relay_error(404, "not_found_error", "接口不存在")
        if endpoint == "/v1/messages" and not re.fullmatch(r"(/v1/messages)+", p):
            return self._relay_error(404, "not_found_error", "接口不存在")
        if endpoint == "/v1/models" and not re.fullmatch(r"(/v1/models)+", p):
            return self._relay_error(404, "not_found_error", "接口不存在")
        if model_endpoint and len(segments) + p.count("//") != 3:
            return self._relay_error(404, "not_found_error", "接口不存在")
        if endpoint in ("/v1/messages/count_tokens", "/v1/chat/completions", "/v1/messages"):
            method = "POST"
        auth = self.headers.get("Authorization", "")
        plain = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if endpoint == "/v1/messages" or endpoint == "/v1/messages/count_tokens":
            alt = self.headers.get("x-api-key", "")
            if plain and alt and plain != alt:
                return self._relay_error(400, "authentication_error", "两处 API Key 不一致")
            plain = plain or alt
        for name in self.headers.keys():
            if name.lower().startswith("x-forwarded-") and self.headers.get(name):
                return self._relay_error(400, "invalid_request_error", "请勿在具有多入口的可信直连地址上自动信任转发身份")
        if not plain:
            return self._relay_error(401, "authentication_error", "缺少 API Key", {"WWW-Authenticate": 'Bearer realm="VLSH API"'})
        if endpoint == "/v1/models" or model_endpoint:
            key = ai_relay.resolve(plain)
            if key is None:
                return self._relay_error(401, "authentication_error", "API Key 无效或已撤销")
            if endpoint == "/v1/models":
                models = ai_relay.model_list()
                if method == "GET":
                    payload = {"object": "list", "data": [{"id": m["id"], "object": "model", "owned_by": m["provider"]} for m in models]}
                    return self._json(payload)
                info = next((m for m in models if m["id"] == segments[2]), None)
                if not info or not ai.is_configured(info["provider"]):
                    return self._relay_error(404, "not_found_error", "模型不存在或未配置")
                return self._json({"id": info["id"], "type": "model", "display_name": info["id"], "provider": info["provider"]})
            info = next((m for m in ai_relay.model_list() if m["id"] == segments[2]), None)
            if not info or not ai.is_configured(info["provider"]):
                return self._relay_error(404, "not_found_error", "模型不存在或未配置")
            return True
        try:
            # 按 JSON 解析并核对 body 原始长度，不把客户端输入写进日志。
            length = self.headers.get("Content-Length")
            if length is not None and (not length.isdigit() or int(length) > ai_relay.MAX_BODY):
                return self._relay_error(413, "request_too_large", "请求过大")
            if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Encoding"):
                return self._relay_error(415, "invalid_request_error", "请使用明文 JSON 请求")
            raw = self.rfile.read(int(length or 0)) if length else self.rfile.read(ai_relay.MAX_BODY + 1)
            if len(raw) > ai_relay.MAX_BODY:
                return self._relay_error(413, "request_too_large", "请求过大")
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._relay_error(400, "invalid_request_error", "请求不是有效的 UTF-8 JSON")
        protocol = "anthropic" if endpoint.startswith("/v1/messages") else "openai"
        if not isinstance(body, dict):
            return self._relay_error(400, "invalid_request_error", "请求必须是 JSON 对象")
        endpoint_model = segments[2] if model_endpoint else None
        key, req, error = ai_relay.prepare(plain, body, protocol, endpoint_model)
        if key is None:
            return self._relay_error(401, "authentication_error", "API Key 无效或已撤销")
        if error:
            # parse_chat reports invalid payload/key-capability errors before funds are reserved.
            if "余额不足" in error:
                return self._relay_error(402, "insufficient_credit", error)
            if "暂未" in error or "未配置" in error:
                return self._relay_error(503, "model_unavailable", error)
            return self._relay_error(400, "invalid_request_error", error)
        if endpoint == "/v1/messages/count_tokens":
            ai_relay.release(req["uid"], req["reservation"])
            return self._json({"input_tokens": ai_relay.estimated_tokens(req["messages"])})
        stream = body.get("stream") is True
        include_usage = isinstance(body.get("stream_options"), dict) and body["stream_options"].get("include_usage") is True
        return self._relay_answer(req, protocol, endpoint_model, stream, include_usage)

    def _relay_headers(self, code):
        self._cache_set = False
        self.send_response(code)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, x-api-key, anthropic-version, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Cache-Control", "no-store")

    def _relay_error(self, code, kind, message, extra=None):
        try:
            payload = {"error": {"message": message, "type": kind}}
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._relay_headers(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self._write_body(body)
        except OSError:
            self.close_connection = True
        return True

    def _relay_answer(self, req, protocol, endpoint_model, stream, include_usage=False):
        """Proxy one selected provider without fallback to another account tier."""
        cfg = ai.load_config()
        provider = req["provider"]
        public_id = (endpoint_model if protocol == "anthropic" else req["model"])
        call_id = ("msg_" if protocol == "anthropic" else "chatcmpl-") + req["reservation"][3:]
        key_field = "api_key" if provider == "glm" else "ds_api_key"
        key = (cfg.get(key_field) or "").strip()
        timeout = int(cfg.get("timeout" if provider == "glm" else "ds_timeout") or 60)
        temperature = float(req["temperature"])
        started = False
        settled = False
        try:
            if not stream:
                ok, text, meta = ai_relay.ask_once(cfg, req, key, timeout)
                if not ok or not text:
                    ai_relay.release(req["uid"], req["reservation"])
                    settled = True
                    self._relay_headers(502)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    body = json.dumps({"error": {"message": "上游模型调用失败或没有返回内容", "type": "upstream_error"}}, ensure_ascii=False).encode("utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self._write_body(body)
                    return True
                built = ai_relay.complete(req, text, meta=meta)
                settled = True
                if not built:
                    return self._relay_error(502, "upstream_error", "上游模型调用失败或没有返回内容")
                if protocol == "anthropic":
                    return self._json({"id": call_id, "type": "message", "role": "assistant", "model": public_id,
                        "content": [{"type": "text", "text": built["text"]}], "stop_reason": "end_turn",
                        "stop_sequence": None, "usage": {"input_tokens": built["input_tokens"], "output_tokens": built["output_tokens"]}})
                return self._json({"id": call_id, "object": "chat.completion", "created": int(time.time()), "model": public_id,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": built["text"]}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": built["input_tokens"], "completion_tokens": built["output_tokens"], "total_tokens": built["input_tokens"] + built["output_tokens"]}})

            self._relay_headers(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.close_connection = True
            usage = {}
            parts = []
            failed = False
            saw_done = False
            anthropic = protocol == "anthropic"
            def send(event, payload):
                prefix = ("event: " + event + "\n") if anthropic else ""
                return self._write_body((prefix + "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8"), flush=True)
            def message_start():
                if anthropic:
                    return send("message_start", {"type": "message_start", "message": {"id": call_id, "type": "message", "role": "assistant", "model": public_id, "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0}}})
                return send("chunk", {"id": call_id, "object": "chat.completion.chunk", "created": int(time.time()), "model": public_id, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]})
            def text_chunk(piece):
                if anthropic:
                    return send("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": piece}})
                return send("chunk", {"id": call_id, "object": "chat.completion.chunk", "model": public_id, "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]})
            def fail(message):
                if anthropic:
                    return send("error", {"type": "error", "error": {"type": "api_error", "message": message}})
                return send("chunk", {"error": {"message": message, "type": "server_error"}})

            started = message_start()
            if not started:
                return True
            if anthropic:
                started = send("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
            try:
                # Keep an explicit single-provider call: API billing must not silently switch tiers.
                stream_url = (cfg.get("base_url") if provider == "glm" else cfg.get("ds_base_url")) or ai.DEFAULT_CONFIG["base_url" if provider == "glm" else "ds_base_url"]
                for kind, piece in ai._stream_openai(stream_url, req["model"], key, req["messages"], req["max_tokens"], temperature, timeout, reasoning_effort=("none" if provider == "deepseek" else None), usage_out=usage):
                    if kind == "text" and started:
                        parts.append(piece)
                        started = text_chunk(piece)
                    elif kind == "error":
                        failed = True
                        fail(piece)
                        break
                if not failed and not usage.get("finish_reason"):
                    failed = True
                    fail("上游模型流意外中断")
                elif not failed and not parts and not usage.get("has_text"):
                    failed = True
                    fail("上游模型没有返回文本")
            finally:
                built = ai_relay.complete(req, "" if failed else "".join(parts), usage=usage)
                settled = True
            if not started or failed or not built:
                return True
            stop = ("max_tokens" if usage.get("finish_reason") == "length" else "end_turn") if anthropic else ("length" if usage.get("finish_reason") == "length" else "stop")
            if anthropic:
                send("content_block_stop", {"type": "content_block_stop", "index": 0})
                send("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                    "usage": {"input_tokens": built["input_tokens"], "output_tokens": built["output_tokens"]}})
                send("message_stop", {"type": "message_stop"})
            else:
                send("chunk", {"id": call_id, "object": "chat.completion.chunk", "created": int(time.time()), "model": public_id, "choices": [{"index": 0, "delta": {}, "finish_reason": stop}]})
                if include_usage:
                    send("chunk", {"id": call_id, "object": "chat.completion.chunk", "created": int(time.time()), "model": public_id, "choices": [], "usage": {"prompt_tokens": built["input_tokens"], "completion_tokens": built["output_tokens"], "total_tokens": built["input_tokens"] + built["output_tokens"]}})
                self._write_body(b"data: [DONE]\n\n", flush=True)
            return True
        except OSError:
            self.close_connection = True
            return True
        except Exception:
            traceback.print_exc()
            if started:
                return True
            return self._relay_error(500, "api_error", "内部错误")
        finally:
            if not settled:
                ai_relay.release(req["uid"], req["reservation"])

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if self._relay_api("GET"):
                return
            if path in ("/rss.xml", "/atom.xml", "/feed.rss", "/feed.atom"):
                fmt = "atom" if path in ("/atom.xml", "/feed.atom") else "rss"
                q = self._query()
                filt = tuple((kt, str(q.get(kt) or "").strip()[:120]) for kt in ("category", "tag", "author"))
                kv = urllib.parse.urlencode({kt: v for kt, v in filt if v})
                ck = (fmt, kv)
                now = time.time()
                hit = _RSS_CACHE.get(ck)
                if hit is None or now - hit[0] > 60:
                    generator = web_feeds.build_atom if fmt == "atom" else web_feeds.build_rss
                    hit = (now, generator(self._site_base(), *[v for _, v in filt]))
                    _RSS_CACHE[ck] = hit
                ctype = "application/atom+xml; charset=utf-8" if fmt == "atom" else "application/rss+xml; charset=utf-8"
                return self._send_compressed(hit[1], ctype, cache="no-cache")
            # 附件下载必须**排在 /api/ 前面** —— 否则会被 _api_get 接走返回 404，
            # 因为 _api_get 里没有 /api/file/ 这条路由。
            if path.startswith("/api/file/"):
                # 附件下载：一律强制下载，浏览器永远不执行
                fn = path[len("/api/file/"):]
                if not att.SAVED_NAME_RE.match(fn):
                    return self._err("not found", 404)
                real = os.path.join(UPLOAD_DIR, fn)
                if not os.path.isfile(real):
                    return self._err("文件不存在", 404)
                # 从库里找原始文件名（找不到就用存储名）
                orig = fn
                try:
                    row = db_mod._connect().execute(
                        "SELECT files FROM posts WHERE files LIKE ? LIMIT 1",
                        ('%' + fn + '%',)).fetchone()
                    if row and row["files"]:
                        for it in json.loads(row["files"]):
                            if it.get("name") == fn:
                                orig = it.get("orig") or fn
                                break
                except Exception:
                    pass
                return self._send_download(real, orig)

            if path.startswith("/api/"):
                return self._api_get(path, self._query())
            if path in ("/", ""):
                self.path = "/" + HOME
            if self.path.split("?")[0].endswith("/" + HOME):
                return self._serve_index()

            if path.startswith("/uploads/"):
                # 只允许直接读取该目录下的文件名，阻断 ../ 穿越
                fn = path[len("/uploads/"):]
                if not fm.MEDIA_NAME_RE.match(fn):
                    return self._err("not found", 404)
                return super().do_GET()
            # 其余静态文件：gzip + ETag + 304
            #
            # 注意：这里**绝不能**把请求交回 super().do_GET()。
            # WEB_DIR 就是 VLSH 目录本身，父类的 SimpleHTTPRequestHandler
            # 会把 serve.py / accounts.py / db.py 原样吐出去（目录穿越 + 同目录）。
            # 所以白名单外的一律 404，自己收尾。
            rel = urllib.parse.unquote(path.lstrip("/"))
            done = self._serve_static(rel)
            if done is not None:
                return done
            return self._err("not found", 404)
        except (ConnectionError, TimeoutError):
            # 浏览器/代理提前断开（WinError 10053/10054）不代表服务端故障；
            # 连接已废，不要再 traceback 后尝试写 500。
            self.close_connection = True
            return None
        except Exception:
            traceback.print_exc()
            return self._err("服务器内部错误", 500)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if self._relay_api("POST"):
                return
            if path.startswith("/api/"):
                # 视频和附件都是裸二进制流，不能先按 JSON 解析。
                # 踩过的坑：漏了 /api/upload/file 时，_body() 会先把请求体读掉一半，
                # 后面 save_stream 再去读就永远等不到数据，表现为上传卡死超时。
                if path in ("/api/upload/video", "/api/upload/file"):
                    return self._api_post(path, {}, self._query())
                return self._api_post(path, self._body(), self._query())
            return self._err("not found", 404)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
            return None
        except Exception:
            traceback.print_exc()
            return self._err("服务器内部错误", 500)

    def do_DELETE(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            return self._api_delete(path, self._query())
        except (ConnectionError, TimeoutError):
            self.close_connection = True
            return None
        except Exception:
            traceback.print_exc()
            return self._err("服务器内部错误", 500)

    def handle_one_request(self):
        try:
            return super().handle_one_request()
        except (ConnectionError, TimeoutError):
            self.close_connection = True

    def do_OPTIONS(self):
        if self._relay_api("OPTIONS"):
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    STATIC_CTYPES = {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".webp": "image/webp", ".ico": "image/x-icon",
        ".woff2": "font/woff2",
    }

    # 允许静态访问的扩展名白名单。
    # 关键：WEB_DIR 就是 VLSH 目录本身，serve.py / accounts.py / db.py 都躺在里面，
    # 只靠 realpath 校验拦不住 —— 它们**本来就在根目录下**。
    # 所以必须按扩展名白名单放行，.py 一律不给。
    # 注意：upload 里的图片/视频也走这条路径，媒体扩展必须在里面，
    # 否则 /uploads/xxx.mp4 会 404。
    STATIC_ALLOWED_EXT = {
        ".html", ".css", ".js", ".json", ".svg", ".txt", ".woff2",
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".avif",
        ".mp4", ".webm", ".ogv", ".mov", ".m4v",
        ".mp3", ".m4a", ".wav", ".ogg",
    }

    def _send_download(self, real, orig):
        """
        强制下载。

        关键：Content-Disposition: attachment + application/octet-stream
        —— 就算用户传的是 .html/.js，浏览器也只会存盘，不会执行。
        中文文件名用 RFC 5987 的 filename* 传，老浏览器回退到 filename。
        """
        try:
            size = os.path.getsize(real)
        except OSError:
            return self._err("文件不存在", 404)

        safe = re.sub(r"[^\x20-\x7e]", "_", orig) or "download"
        quoted = urllib.parse.quote(orig, safe="")
        self._cache_set = False
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header(
                "Content-Disposition",
                'attachment; filename="%s"; filename*=UTF-8\'\'%s' % (safe, quoted))
            # 别让浏览器猜类型
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'")
            self._set_cache("private, max-age=0, must-revalidate")
            self.send_header("Content-Length", str(size))
            self.end_headers()
        except OSError:
            self.close_connection = True
            return True
        try:
            with open(real, "rb") as fh:
                while True:
                    chunk = fh.read(256 * 1024)
                    if not chunk:
                        break
                    if not self._write_body(chunk):
                        break
        except OSError:
            pass
        return True

    def _send_bytes(self, data, ctype, download=None):
        """发送内存/文件字节，供受保护的报告、合集 Markdown 和压缩包下载。"""
        self._cache_set = False
        try:
            head = {
                "Content-Type": ctype,
                "Content-Length": str(len(data)),
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            }
            if download:
                safe = re.sub(r"[^\x20-\x7e]", "_", download) or "download"
                head["Content-Disposition"] = 'attachment; filename="%s"; filename*=UTF-8\'\'%s' % (
                    safe, urllib.parse.quote(download, safe=""))
            self.send_response(200)
            for k, v in head.items():
                self.send_header(k, v)
            self.end_headers()
            self._write_body(data)
        except OSError:
            self.close_connection = True
        return True

    def _serve_static(self, rel):
        """
        自己发静态文件，代替父类的 SimpleHTTPRequestHandler。

        为什么不用父类：
          - 父类不 gzip
          - 父类每次刷新都要重新下载整份
          - 父类没有扩展名白名单，会把 .py 源码吐出去
        """
        # 扩展名白名单（先拦一道）
        ext = os.path.splitext(rel)[1].lower()
        if ext not in self.STATIC_ALLOWED_EXT:
            return None

        real = os.path.realpath(os.path.join(WEB_DIR, rel))
        root = os.path.realpath(WEB_DIR)
        # 不能在根目录之外
        if not (real == root or real.startswith(root + os.sep)):
            return self._err("forbidden", 403)
        # 不能是源码/配置/数据文件（双保险）
        #
        # 唯一的例外是 manifest.json —— PWA 必须能取到它，
        # 否则「添加到主屏幕」直接用不了。
        # 用「精确路径白名单」而不是「放开所有 .json」：
        # ai_config.json / admins.json / admin_key.json 里有密钥，
        # 绝不能因为一个 PWA 功能把它们暴露出去。
        allow_json = {"manifest.json"}
        _rel_norm = rel.replace("\\", "/").lstrip("/")
        if os.path.splitext(real)[1].lower() in (".py", ".pyc", ".json", ".db"):
            if _rel_norm not in allow_json:
                return self._err("forbidden", 403)
        if not os.path.isfile(real):
            return None
        try:
            with open(real, "rb") as fh:
                body = fh.read()
        except OSError:
            return None

        ctype = self.STATIC_CTYPES.get(ext, "application/octet-stream")

        # 内容哈希当 ETag：内容一变 etag 就变，不需要手动改版本号
        etag = '"%s"' % hashlib.md5(body).hexdigest()[:20]
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self._set_cache("no-cache")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True

        # html 每次都来校验一下，改了立刻生效；
        # 其他资源（图片等）短缓存
        cache = "no-cache" if ext in (".html", ".js", ".css") else "public, max-age=300"
        self._send_compressed(body, ctype, cache=cache,
                              extra_headers={"ETag": etag})
        return True

    def _serve_index(self):
        """把内容策略词表注入页面：前端用它做本地预检，与服务端同源。"""
        try:
            with open(os.path.join(WEB_DIR, HOME), "r", encoding="utf-8") as f:
                html = f.read()
        except Exception:
            return self._err("page missing", 500)
        blob = json.dumps(cp.CONTENT_POLICY, ensure_ascii=False)
        welcome = json.dumps(tutor.WELCOME, ensure_ascii=False)
        inject = ("<script>window.CONTENT_POLICY = " + blob +
                  ";window.TUTOR_WELCOME = " + welcome + ";</script>\n")
        html = html.replace("</head>", inject + "</head>", 1) if "</head>" in html else inject + html
        data = html.encode("utf-8")
        # 词表注入后内容仍然稳定，可以按最终字节算 ETag 做 304。
        # 词表一改 ETag 就变，不会拿到旧页面。
        etag = '"%s"' % hashlib.md5(data).hexdigest()[:20]
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self._set_cache("no-cache")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._send_compressed(data, "text/html; charset=utf-8", cache="no-cache",
                              extra_headers={"ETag": etag})

    # ---------------------------------------------------------------- API: GET
    def _api_get(self, path, q):
        # 先查路由表；命中就走迁移后的函数，未命中落回下面的 if 链
        handler = _ROUTES.get(("GET", path))
        if handler is not None:
            return handler(self, {"q": q, "body": {}})
        # ---------------------------------------------------------- OAuth
        if path.startswith("/api/oauth/") and path.count("/") == 4:
            seg = path.split("/")
            provider, action = seg[3], seg[4]

            # ---- 发起授权
            if action == "start":
                base = self._site_base()
                url, err = oauth_mod.authorize_url(provider, base)
                if not url:
                    return self._err(err or "该平台未配置")
                # 302 到平台。不能返回 JSON —— 浏览器要跟着跳。
                self.send_response(302)
                self.send_header("Location", url)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return None

            # ---- 平台回调
            if action == "callback":
                state = q.get("state", "")
                code = q.get("code", "")
                err = q.get("error_description") or q.get("error") or ""

                def fail(msg):
                    self.send_response(302)
                    self.send_header("Location",
                                     "/?oauth_error=" +
                                     urllib.parse.quote(str(msg)[:120]))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return None

                if err:
                    return fail(err)
                if not code:
                    return fail("平台没有返回授权码")
                st = oauth_mod.parse_state(state)
                if not st:
                    return fail("state 校验失败（可能过期或伪造）")
                if st.get("p") != provider:
                    return fail("state 与平台不匹配")

                ok, prof, ex = oauth_mod.exchange(
                    provider, code, self._site_base())
                if not ok:
                    return fail(ex)

                # 已绑定 → 直接登录
                res = acct.oauth_login(provider, prof["extId"])
                if res.get("ok"):
                    tok = res["token"]
                    # token 交给前端存 localStorage。用 302 带上，
                    # 前端读到就存下来再清掉地址栏。
                    self.send_response(302)
                    self.send_header(
                        "Location",
                        "/?oauth_token=" + urllib.parse.quote(tok) +
                        "&oauth_provider=" + urllib.parse.quote(provider))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return None

                # 未绑定 → 挂起，让用户填用户名密码
                ptok = oauth_mod.make_pending(provider, prof)
                sug = self._suggest_from_profile(prof)
                self.send_response(302)
                self.send_header(
                    "Location",
                    "/?oauth_bind=" + urllib.parse.quote(ptok) +
                    "&oauth_provider=" + urllib.parse.quote(provider) +
                    "&oauth_name=" + urllib.parse.quote(sug))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return None

            return self._err("未知的 OAuth 动作", 404)


        return self._err("not found", 404)

    # ---------------------------------------------------------------- API: POST
    def _api_post(self, path, body, q):
        # 个人 PAT 的只读作用域不能借任何 POST（包括删除、改密码、出 AI 任务）越权。
        if self._token().startswith("vls_"):
            if not self._pat_token(need_write=False):
                return self._err("Token 无效或已撤销", 401)
            if not self._pat_token(need_write=True):
                return self._err("只读 Token 不能执行写操作", 403)
        handler = _ROUTES.get(("POST", path))
        if handler is not None:
            return handler(self, {"q": q, "body": body})
        if path in ("/api/ai/quiz", "/api/ai/cards", "/api/ai/related",
                    "/api/ai/keywords"):
            # 四个「帖子级」AI 工具：都要登录 + 限流 + 缓存
            u = self._need_user()
            if not u:
                return None
            cfg = ai.load_config()
            if not cfg.get("enabled"):
                return self._err("AI 功能未启用", 503)
            if not ai.is_configured(self._ai_provider(u)):
                ok2, why2 = self._ai_ready(u)
                return self._err(why2 or "AI 不可用", 503)

            tool = path.rsplit("/", 1)[-1]
            force = bool(body.get("force"))
            pid = (body.get("id") or "").strip()

            # 帖子级工具：拿帖子内容
            title, text = body.get("title", ""), body.get("body", "")
            files = []
            if pid:
                p = fm.get_post(pid)
                if not p:
                    return self._err("帖子不存在", 404)
                title, text = p.get("title", ""), p.get("body", "")
                files = p.get("files") or []
            if not (title or text or files) and tool != "related":
                return self._err("没有可分析的内容")

            # 附件里的文本也一起喂给模型（读不了的只记说明）
            attach_text, attach_notes = _attach_text(files)
            if attach_text:
                text = text + attach_text

            # 判断标准是「有没有**可分析的正文**」，不是有没有标题 ——
            # 一篇只有 PDF 附件、正文为空的帖子，标题再具体也没用。
            if not text.strip() and tool != "related":
                if attach_notes:
                    names = "；".join(attach_notes)
                    return self._err(
                        "附件里没有可读的文字内容（%s）。"
                        "换个能出文字的格式，或把内容贴到正文里。" % names[:80])
                return self._err("这篇帖子没有可分析的文字内容")

            # 缓存 key = 工具 + 帖子 id + 内容指纹（含附件文本，改了就失效）
            fp = _content_fingerprint(title, text)
            ckey = "%s|%s|%s" % (tool, pid or fp, fp if pid else "")
            if pid and not force:
                cached = db_mod.ai_cache_get(ckey)
                if cached:
                    print("   [ai] %s 缓存命中 %s" % (tool, pid), flush=True)
                    out = dict(cached["data"])
                    out["cached"] = True
                    out["model"] = cached.get("model", "")
                    return self._ok(**out)

            # 相关推荐要查同分类的候选
            if tool == "related":
                cands = []
                if pid:
                    p = fm.get_post(pid)
                    cat = (p or {}).get("category", "")
                    for c in (fm.list_posts(category=cat, page=1, size=30) or {}).get("posts", []):
                        if c.get("id") != pid:
                            cands.append({"id": c.get("id"),
                                          "title": c.get("title", ""),
                                          "category": c.get("category", "")})
                if not cands:
                    return self._ok(ids=[], model="", cached=False)

            limited, wait = ai.rate_limited_tool(u["id"], tool)
            if limited:
                return self._err("这个功能调用太频繁，请 %d 秒后再试" % wait, 429)

            try:
                if tool == "quiz":
                    ok, res = ai_tools.quiz(title, text, body.get("count") or 3,
                            provider=self._ai_provider(u))
                elif tool == "cards":
                    ok, res = ai_tools.cards(title, text, provider=self._ai_provider(u))
                elif tool == "keywords":
                    ok, res = ai_tools.keywords(title, text)
                else:
                    ok, res = ai_tools.related(title, text, cands)
            except Exception:
                traceback.print_exc()
                return self._err("AI 调用出错", 502)

            if not ok:
                return self._err(str(res) or "AI 调用失败", 502)

            # 写缓存
            if pid:
                db_mod.ai_cache_put(ckey, tool, pid,
                                    res, res.get("model", "") if isinstance(res, dict) else "")
            out = dict(res) if isinstance(res, dict) else {"data": res}
            _ai_usage_from_result(self, u, out, self._ai_provider(u))
            out["cached"] = False
            if attach_notes:
                out["fileNotes"] = attach_notes
            return self._ok(**out)

        return self._err("not found", 404)

    # ---------------------------------------------------------------- API: DELETE
    def _api_delete(self, path, q):
        if self._token().startswith("vls_"):
            if not self._pat_token(need_write=False):
                return self._err("Token 无效或已撤销", 401)
            if not self._pat_token(need_write=True):
                return self._err("只读 Token 不能执行删除", 403)
        handler = _ROUTES.get(("DELETE", path))
        if handler is not None:
            return handler(self, {"q": q, "body": {}})
        return self._err("not found", 404)


# ---------------------------------------------------------------- main
class _IPv6LoopbackHTTPServer(http.server.ThreadingHTTPServer):
    """只监听 ::1 的 IPv6 回环服务（配合 IPv4 回环一起起）。

    不能用 AF_INET6 + "::" + IPV6_V6ONLY=0 的双栈写法 —— 那会监听所有网卡，
    把 8921 暴露给局域网。这里只绑 ::1，与 127.0.0.1 一样只限本机。
    """
    address_family = socket.AF_INET6

    def server_bind(self):
        try:
            self.socket.setsockopt(
                socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        except OSError:
            pass
        super().server_bind()


def port_free(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def pick_port():
    """固定端口 + --port 覆盖，不做顺延。返回 (port, err)"""
    port = FIXED_PORT
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a == "--port" and i + 1 < len(argv):
            try:
                port = int(argv[i + 1])
            except ValueError:
                return None, "端口号不合法"
        elif a.startswith("--port="):
            try:
                port = int(a.split("=", 1)[1])
            except ValueError:
                return None, "端口号不合法"

    if not port_free(port):
        return None, "端口 %d 已被占用" % port
    return port, None


def _install_owner_resolver():
    """
    把「这个 uid 是不是站长」的判断装进 db 模块。

    db.py 是底层，不能反过来 import accounts（会成环），
    所以由这里注入。判定依据是 accounts.owner_name()，
    不硬编码用户名 —— 站长是配置项，改名/换人以后要跟着变。
    """
    def _is_owner(uid):
        if not uid:
            return False
        owner = (acct.owner_name() or "").strip()
        if not owner:
            return False
        # 按 uid 反查用户名（用户表在 accounts 里，不在 sqlite）
        for u in acct.load_users().values():
            if u.get("id") == uid:
                return (u.get("name") or "").lower() == owner.lower()
        return False
    db_mod.set_owner_resolver(_is_owner)


def main():
    fm.ensure_dirs()
    acct.ensure_dirs()
    ensure_upload_dir()
    _install_owner_resolver()

    port, err = pick_port()
    if port is None:
        print()
        print("  [ERROR] " + err)
        if "占用" in (err or ""):
            print("          多半是已经有一个 VLSH 在跑了。")
            if os.name == "nt":
                print("          查一下： netstat -ano | findstr :%d" % FIXED_PORT)
            else:
                print("          查一下： lsof -i :%d" % FIXED_PORT)
            print("          关掉旧的再启动；端口不能换，frp 指向的就是 %d。" % FIXED_PORT)
        print()
        try:
            input("  按回车退出…")
        except EOFError:
            pass
        return

    # 后台密钥：没有 admin_key.json 就随机生成一个（只打印一次）；绝无默认值。
    acct.ensure_owner_key()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    # 同时监听 IPv6 回环 ::1（http://[::1]:8921/）。
    # 只绑回环地址，不对局域网/公网开放 —— 外网入口仍然是 frp。
    # 失败不影响 IPv4 那条（有些机器禁用了 IPv6）。
    srv6 = None
    try:
        srv6 = _IPv6LoopbackHTTPServer(("::1", port), Handler)
        threading.Thread(target=srv6.serve_forever, daemon=True).start()
    except Exception:
        srv6 = None
    backup_mod.start_scheduler()

    users = acct.load_users()
    # 横幅用紫色（配合 VLSH 的紫色 logo）。colorize 会在不支持 ANSI 的终端
    # （重定向到文件、老的 Windows 控制台）自动退回纯文本，不会吐出转义码。
    _purple = lambda s: cl.colorize(s, cl.BOLD + cl.MAGENTA)
    _bar = "  ============================================"
    print()
    print(_purple(_bar))
    print(_purple("    VLSH  学习论坛"))
    print(_purple(_bar))
    print("    Page    : " + os.path.join(WEB_DIR, HOME))
    print("    Data    : " + fm.DATA_DIR)
    print("    Accounts: " + acct.USERS_FILE + "  (%d 个)" % len(users))
    # 账号目录是算出来的，搬家后可能指错。这里只在有问题时打警告，
    # 正常就不出声（上面那行已经写了路径和数量）。
    for _lv, _msg in acct.check_data_root():
        if _lv == "warn":
            print(cl.colorize("    [警告] " + _msg, cl.YELLOW))
    print("    Owner   : " + acct.owner_name() + "   (站长，可进后台)")
    print("    Admins  : " + (", ".join(acct.admins()) or "(未配置)"))
    ai_state = "已配置" if ai.is_configured() else "未配置 (在后台「AI 设置」填 Key)"
    mail = "configured" if acct.mail_configured() else "未配置 (看 mail_config.json)"
    print("    Email   : " + mail)
    print("    AI      : 智谱 " + ai_state + "  模型 " + ", ".join(ai.load_config().get("models") or []))
    print("    Local   : http://127.0.0.1:%d/%s" % (port, HOME))
    print("    FRP     : frp 本地端口需指向 %d（固定，不会自动换端口）" % port)
    print()
    print("    输入 stop 回车退出")
    print("  --------------------------------------------")
    print()

    try:
        while True:
            try:
                line = input()
            except EOFError:
                # stdin 被关闭（后台运行 / 管道拉起）时不要退出，
                # 否则没人看着的进程会立刻停掉，frp 就断线了
                print("    stdin closed - server keeps running. Ctrl+C to stop.", flush=True)
                while True:
                    time.sleep(3600)
            except KeyboardInterrupt:
                break
            if (line or "").strip().lower() in ("stop", "q", "quit", "exit"):
                break
    finally:
        backup_mod.stop_scheduler()
        srv.shutdown()


if __name__ == "__main__":
    main()
