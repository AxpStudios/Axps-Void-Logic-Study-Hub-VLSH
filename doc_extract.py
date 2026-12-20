# -*- coding: utf-8 -*-
"""文档/图片/文本附件安全提取。"""
import io
import os
import re
import zipfile
import xml.etree.ElementTree as ET

# 扩展名 -> 提取方式。旧版 .doc/.xls/.ppt 是二进制 OLE 格式，暂不支持。
EXTRACTABLE = {
    ".pdf": "pdf", ".docx": "docx", ".xlsx": "xlsx", ".pptx": "pptx",
    ".txt": "text", ".md": "text", ".markdown": "text", ".rst": "text",
    ".log": "text", ".csv": "text", ".tsv": "text", ".json": "text",
    ".yaml": "text", ".yml": "text", ".toml": "text", ".ini": "text",
    ".xml": "text", ".tex": "text", ".bib": "text", ".ris": "text",
    ".c": "text", ".h": "text", ".cpp": "text", ".hpp": "text", ".cc": "text",
    ".java": "text", ".py": "text", ".go": "text", ".rs": "text",
    ".rb": "text", ".php": "text", ".pl": "text", ".lua": "text",
    ".sql": "text", ".r": "text", ".m": "text", ".swift": "text",
    ".kt": "text", ".scala": "text", ".sh": "text", ".bat": "text",
    ".ps1": "text", ".html": "text", ".htm": "text", ".css": "text",
    ".js": "text", ".ts": "text", ".jsx": "text", ".tsx": "text",
    ".srt": "text", ".vtt": "text", ".ipynb": "text", ".rmd": "text",
    ".qmd": "text",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
    ".gif": "image", ".bmp": "image",
}
LEGACY = {".doc": "旧版 .doc 二进制格式暂不支持，请另存为 .docx 后上传",
          ".xls": "旧版 .xls 二进制格式暂不支持，请另存为 .xlsx 后上传",
          ".ppt": "旧版 .ppt 二进制格式暂不支持，请另存为 .pptx 后上传"}
TEXT_EXT = {ext for ext, kind in EXTRACTABLE.items() if kind == "text"}
IMAGE_EXT = {ext for ext, kind in EXTRACTABLE.items() if kind == "image"}
_IMG_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp"}

def _clean(s):
    s = (s or "").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t]+\n", "\n", s)
    return s.strip()

def _truncate(text, limit):
    if len(text) <= limit:
        return text, ""
    return text[:limit], "（内容较长，只读取了前 %d 字）" % limit

def _extract_pdf(path, limit):
    try:
        from pypdf import PdfReader
    except Exception:
        return None, "缺少 PDF 解析库（pypdf），请站长安装 requirements（pip install pypdf）"
    try:
        reader = PdfReader(path)
        if reader.is_encrypted:
            return None, "PDF 已加密，无法读取"
        parts = []
        budget = max(200, int(limit) * 2)
        for i, page in enumerate(reader.pages):
            if len("\n".join(parts)) > budget:
                break
            try:
                t = page.extract_text() or ""
            except Exception:
                t = ""
            if t.strip():
                parts.append("第 %d 页：\n%s" % (i + 1, t.strip()))
        txt = _clean("\n\n".join(parts))
        if not txt:
            return None, "这个 PDF 没有可提取的文字（可能是扫描件）"
        return _truncate(txt, limit)
    except Exception as ex:
        return None, "PDF 读取失败：%s" % str(ex)[:80]

def _extract_docx(path, limit):
    try:
        from docx import Document
    except Exception:
        return None, "缺少 Word 解析库（python-docx），请站长安装 requirements"
    try:
        doc = Document(path)
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for t in doc.tables:
            for row in t.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                if any(cells):
                    parts.append(" | ".join(cells))
        txt = _clean("\n".join(parts))
        if not txt:
            return None, "这个 DOCX 没有文字内容"
        return _truncate(txt, limit)
    except Exception as ex:
        return None, "DOCX 读取失败：%s" % str(ex)[:80]

def _extract_xlsx(path, limit):
    try:
        import openpyxl
    except Exception:
        return None, "缺少 Excel 解析库（openpyxl），请站长安装 requirements"
    wb = None
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        parts = []
        for ws in wb.worksheets:
            parts.append("【工作表：%s】" % ws.title)
            for row in ws.iter_rows(values_only=True):
                vals = ["" if v is None else str(v) for v in row]
                if any(v.strip() for v in vals):
                    parts.append(" | ".join(vals))
                if len("\n".join(parts)) > limit * 2:
                    parts.append("…（后面的行省略）"); break
        txt = _clean("\n".join(parts))
        if not txt:
            return None, "这个 XLSX 没有内容"
        return _truncate(txt, limit)
    except Exception as ex:
        return None, "XLSX 读取失败：%s" % str(ex)[:80]
    finally:
        try:
            if wb is not None: wb.close()
        except Exception:
            pass

def _extract_pptx(path, limit):
    try:
        from pptx import Presentation
    except Exception:
        return None, "缺少 PPTX 解析库（python-pptx），请站长安装 requirements"
    try:
        prs = Presentation(path)
        parts = []
        for i, slide in enumerate(prs.slides, 1):
            texts = []
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False) and shape.text_frame and shape.text_frame.text.strip():
                    texts.append(shape.text_frame.text.strip())
                if getattr(shape, "has_table", False) and shape.has_table:
                    for row in shape.table.rows:
                        cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                        if any(cells):
                            texts.append(" | ".join(cells))
            if texts:
                parts.append("第 %d 页：\n%s" % (i, "\n".join(texts)))
            if len("\n".join(parts)) > limit * 2:
                parts.append("…（后面的页省略）"); break
        txt = _clean("\n\n".join(parts))
        if not txt:
            return None, "这个 PPTX 没有文字内容"
        return _truncate(txt, limit)
    except Exception as ex:
        return None, "PPTX 读取失败：%s" % str(ex)[:80]

def _extract_text(path, ext, limit):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(limit * 4 + 8192)
    except OSError:
        return None, "读不到文件"
    if b"\x00" in raw[:4096]:
        return None, "文件含二进制内容，读不了"
    text = None
    for enc in ("utf-8", "utf-8-sig", "gbk", "latin-1"):
        try:
            text = raw.decode(enc); break
        except UnicodeDecodeError:
            continue
    if text is None:
        return None, "编码认不出来"
    return _truncate(_clean(text), limit)

def extract_text(path, ext, limit=12000):
    """返回 (ok, text, note)。unsupported/缺失依赖时 ok=False。"""
    kind = EXTRACTABLE.get((ext or "").lower())
    if ext in LEGACY:
        return False, "", LEGACY[ext]
    if kind is None:
        return False, "", "这个格式读不出文字"
    if kind == "image":
        return False, "", "图片将在下方直接预览"
    try:
        if kind == "text":
            txt = _extract_text(path, ext, limit)
        elif kind == "pdf":
            txt = _extract_pdf(path, limit)
        elif kind == "docx":
            txt = _extract_docx(path, limit)
        elif kind == "xlsx":
            txt = _extract_xlsx(path, limit)
        elif kind == "pptx":
            txt = _extract_pptx(path, limit)
        else:
            txt = None, "不支持"
    except Exception as ex:
        return False, "", "读取失败：%s" % str(ex)[:80]
    if txt[0] is None:
        return False, "", txt[1] or "读不出文字"
    return True, txt[0], txt[1]

def image_mime(ext):
    return _IMG_MIME.get((ext or "").lower(), "")

def is_supported(ext):
    return (ext or "").lower() in EXTRACTABLE or (ext or "").lower() in LEGACY
