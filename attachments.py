# -*- coding: utf-8 -*-
r"""
VLSH - 帖子附件

任意文件上传，但**不是真的任意**：
  - 允许的扩展名白名单（文档、压缩包、表格、代码、图片、音视频……）
  - 危险可执行类型一律拒绝
  - 单个文件上限 ATTACH_MAX
  - 落盘用随机名，原名只存元数据

文本类文件会解出内容给 AI 读，二进制只报个类型。
"""
import os
import re
import secrets
import time

# ---------------------------------------------------------------- 限额
ATTACH_MAX = 25 * 1024 * 1024       # 单个附件 25MB
MAX_FILES = 6                       # 每帖最多 6 个
AI_TEXT_MAX = 200_000               # 给 AI 的字符上限（一份文件）
AI_TEXT_TOTAL = 400_000             # 所有文本文件合计上限

# ---------------------------------------------------------------- 白名单
# 允许上传的扩展名。注意：这里只影响「能不能存」，不影响 AI 能不能读。
#
# 重要安全设计：附件**全部以 .bin 落盘**，原始扩展名只存在元数据里。
# 原因：.html / .js / .svg 这些如果按原扩展名存进 uploads/，
# 浏览器会把它们当脚本或页面执行 → 存储型 XSS。
# 存成 .bin 后，服务端下载接口统一带
#   Content-Disposition: attachment; filename="原名"
#   Content-Type: application/octet-stream
# 浏览器只会下载，永远不会执行。
ALLOWED_EXT = {
    # 文档
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".odt", ".ods", ".odp", ".rtf",
    # 纯文本 / 标记
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".xml", ".html", ".htm",
    ".tex", ".bib", ".ris",
    # 代码（只读，不执行）
    ".c", ".h", ".cpp", ".hpp", ".cc", ".java", ".py", ".js", ".ts",
    ".jsx", ".tsx", ".go", ".rs", ".rb", ".php", ".pl", ".lua",
    ".sql", ".r", ".m", ".swift", ".kt", ".scala", ".sh", ".bat", ".ps1",
    # 压缩包
    ".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz",
    # 图片 / 音视频（和现有上传并存，附件形式也支持）
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico",
    ".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac",
    ".mp4", ".webm", ".mov", ".m4v", ".ogv", ".mkv",
    # 电子书 / 数据
    ".epub", ".mobi", ".djvu", ".srt", ".vtt",
    ".parquet", ".feather", ".h5", ".hdf5", ".nc", ".mat", ".sav",
    ".ipynb", ".rmd", ".qmd",
}

# 绝对不允许的：可执行 / 会被系统直接跑起来的东西
DENIED_EXT = {
    ".exe", ".msi", ".dll", ".scr", ".com", ".pif", ".cpl", ".sys",
    ".vbs", ".vbe", ".jse", ".wsf", ".wsh", ".hta",
    ".jar", ".apk", ".ipa", ".app", ".dmg", ".pkg", ".deb", ".rpm",
    ".command", ".reg", ".lnk", ".url", ".psm1", ".psd1",
    ".pyc", ".pyo", ".class", ".o", ".obj", ".so", ".dylib", ".lib",
}
# 注意 .js / .sh / .bat / .ps1 在 ALLOWED_EXT 里（代码文件常见），
# 但它们**永远不会被执行**——服务端只按文本读，前端只按文本显示。
# 而 .js 同时出现在 DENIED_EXT 里会造成冲突，所以这里以 DENIED 优先：
# 判断顺序见 is_allowed()。

# ---------------------------------------------------------------- 可直接读的文本
TEXT_EXT = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".xml", ".tex", ".bib",
    ".c", ".h", ".cpp", ".hpp", ".cc", ".java", ".py", ".go", ".rs",
    ".rb", ".php", ".pl", ".lua", ".sql", ".r", ".m", ".swift", ".kt",
    ".scala", ".sh", ".bat", ".ps1", ".html", ".htm", ".srt", ".vtt",
    ".ipynb", ".rmd", ".qmd",
}
TEXT_MIME = {
    ".txt": "text/plain", ".md": "text/markdown", ".csv": "text/csv",
    ".json": "application/json", ".yaml": "application/yaml",
    ".yml": "application/yaml", ".xml": "application/xml",
    ".html": "text/html", ".srt": "text/plain", ".vtt": "text/vtt",
}

MIME_BY_EXT = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".zip": "application/zip", ".7z": "application/x-7z-compressed",
    ".rar": "application/vnd.rar", ".tar": "application/x-tar",
    ".gz": "application/gzip", ".tgz": "application/gzip",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".svg": "image/svg+xml", ".ico": "image/x-icon",
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".wav": "audio/wav",
    ".ogg": "audio/ogg", ".flac": "audio/flac", ".aac": "audio/aac",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mkv": "video/x-matroska", ".ogv": "video/ogg",
    ".epub": "application/epub+zip", ".mobi": "application/x-mobipocket-ebook",
}

# 落盘文件名：随机 24 位 hex + 扩展名
SAVED_NAME_RE = re.compile(r"^[a-f0-9]{24}\.[a-z0-9]{1,8}$")


# ---------------------------------------------------------------- 校验
def split_ext(filename):
    """取扩展名（小写，带点）。没有扩展名返回空串。"""
    base = os.path.basename((filename or "").strip())
    ext = os.path.splitext(base)[1].lower()
    # .tar.gz 这种双后缀按最后一个算，够用
    return ext if re.match(r"^\.[a-z0-9]{1,8}$", ext) else ""


def clean_orig(filename):
    """
    净化原始文件名：只保留最后一段，去掉路径分隔符和控制字符。
    只用于显示，不用于落盘。
    """
    base = os.path.basename((filename or "").replace("\\", "/").strip())
    base = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "", base)
    base = base.strip(" .")
    if not base:
        base = "未命名文件"
    return base[:120]


def is_allowed(filename):
    """返回 (ok, ext, error)"""
    ext = split_ext(filename)
    if not ext:
        return False, "", "文件没有扩展名，不知道是什么类型"
    if ext in DENIED_EXT:
        return False, ext, "为了安全，%s 这类可执行文件不能上传" % ext
    if ext not in ALLOWED_EXT:
        return False, ext, "%s 类型不在支持范围内" % ext
    return True, ext, None


def is_text(ext):
    return ext in TEXT_EXT


def mime_of(ext):
    return MIME_BY_EXT.get(ext) or TEXT_MIME.get(ext) or "application/octet-stream"


def human_size(n):
    try:
        n = int(n or 0)
    except Exception:
        return "0 B"
    for unit, size in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= size:
            return "%.1f %s" % (n / size, unit)
    return "%d B" % n


# ---------------------------------------------------------------- 落盘
def _discard(path):
    """删临时文件，删不掉也不该影响主流程。"""
    try:
        os.remove(path)
    except OSError:
        pass


def save_stream(rfile, length, filename, upload_dir):
    """
    流式写盘。返回 (meta_dict, error)。

    和视频一样多读会阻塞，所以每次只读 min(256KB, 剩余)。

    重要：每一条失败分支都必须删掉临时文件。
    之前有 3 条提前 return 没删（空文件 / 上传中断 / 可执行程序嗅探），
    结果 uploads 目录里堆了一堆 .attach-xxx 残留。
    """
    ok, ext, err = is_allowed(filename)
    if not ok:
        return None, err
    try:
        length = int(length or 0)
    except Exception:
        length = 0
    if length <= 0:
        return None, "没有收到文件内容"
    if length > ATTACH_MAX:
        return None, "文件超过 %s" % human_size(ATTACH_MAX)

    os.makedirs(upload_dir, exist_ok=True)
    # 一律 .bin 落盘：原扩展名只存在元数据里，浏览器永远不会执行它
    name = secrets.token_hex(12) + ".bin"
    tmp = os.path.join(upload_dir, ".attach-" + secrets.token_hex(8))
    written = 0
    head = b""
    try:
        with open(tmp, "wb") as fh:
            while written < length:
                want = min(256 * 1024, length - written)
                chunk = rfile.read(want)
                if not chunk:
                    break
                if len(head) < 262:
                    head += chunk[:262 - len(head)]
                fh.write(chunk)
                written += len(chunk)
                if written > ATTACH_MAX:
                    raise ValueError("too big")
        if written == 0:
            _discard(tmp)
            return None, "文件是空的"
        if written != length:
            _discard(tmp)
            return None, "上传中断（收到 %d / %d 字节）" % (written, length)

        # 危险内容嗅探：Windows PE / ELF / Mach-O 无论扩展名是什么都拒
        if head[:2] == b"MZ" or head[:4] == b"\x7fELF" or \
                head[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe"):
            _discard(tmp)
            return None, "这个文件是可执行程序，不能上传"

        os.replace(tmp, os.path.join(upload_dir, name))
    except ValueError:
        _discard(tmp)
        return None, "文件超过 %s" % human_size(ATTACH_MAX)
    except Exception:
        _discard(tmp)
        return None, "保存失败"

    return {
        "name": name,
        "orig": clean_orig(filename),
        "ext": ext,
        "size": written,
        "mime": mime_of(ext),
    }, None


# ---------------------------------------------------------------- 清理残留
def sweep_temp(upload_dir, max_age=3600):
    """
    删掉 uploads 里超龄的 .attach-* 临时文件。

    正常情况下 save_stream 会自己清，但进程被强杀之类的情况
    会留下孤儿。服务启动时扫一次。
    """
    import time as _time
    removed = 0
    try:
        now = _time.time()
        for fn in os.listdir(upload_dir):
            if not fn.startswith(".attach-"):
                continue
            path = os.path.join(upload_dir, fn)
            try:
                if now - os.path.getmtime(path) > max_age:
                    os.remove(path)
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed


# ---------------------------------------------------------------- 给 AI 读
def read_text(path, ext, limit=AI_TEXT_MAX):
    """
    读文本文件。返回 (ok, text, note)。

    - 编码依次尝试 utf-8 / utf-8-sig / gbk
    - 超长截断并说明
    - 明显是二进制（含大量 \\x00）就当读不了
    """
    if not is_text(ext):
        return False, "", "不是文本文件"
    try:
        with open(path, "rb") as fh:
            raw = fh.read(limit * 4 + 8192)
    except OSError:
        return False, "", "读不到文件"

    if b"\x00" in raw[:4096]:
        return False, "", "文件里含二进制内容，读不了"

    text = None
    for enc in ("utf-8", "utf-8-sig", "gbk", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return False, "", "编码认不出来"

    note = ""
    if len(text) > limit:
        text = text[:limit]
        note = "（文件很长，只读了前 %d 字）" % limit
    return True, text, note


def doc_reader_hint(ext):
    """对 PDF / Office 这类暂时读不了的，给一句人话。"""
    if ext in (".pdf",):
        return "PDF 暂不支持提取文字"
    if ext in (".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"):
        return "Office 文档暂不支持提取文字"
    if ext in (".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz"):
        return "压缩包，先解压再上传里面的文本文件"
    if ext in (".epub", ".mobi", ".djvu"):
        return "电子书，暂不支持提取文字"
    return "这个格式读不出文字"
