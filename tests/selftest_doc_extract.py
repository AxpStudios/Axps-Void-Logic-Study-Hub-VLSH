# -*- coding: utf-8 -*-
import io,os,tempfile,sys
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)));sys.path.insert(0,ROOT)
import doc_extract as dx
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
FAILS=[]
def check(name,cond,extra=""):
 print(("PASS " if cond else "FAIL ")+name+(("  "+str(extra)) if not cond else ""))
 if not cond:FAILS.append(name)
d=tempfile.mkdtemp(prefix="extract_")
try:
 p=os.path.join(d,"a.docx");doc=Document();doc.add_paragraph("二次函数导数是 2x");tb=doc.add_table(rows=1,cols=2);tb.cell(0,0).text="顶点";tb.cell(0,1).text="(0,0)";doc.save(p)
 ok,txt,note=dx.extract_text(p,".docx",4000);check("docx paragraphs+tables",ok and "二次函数" in txt and "顶点" in txt,txt)
 p=os.path.join(d,"a.xlsx");wb=Workbook();ws=wb.active;ws.title="成绩";ws.append(["姓名","分数"]);ws.append(["小明",95]);wb.save(p)
 ok,txt,note=dx.extract_text(p,".xlsx",4000);check("xlsx cells",ok and "成绩" in txt and "小明" in txt and "95" in txt,txt)
 p=os.path.join(d,"a.pptx");prs=Presentation();sl=prs.slides.add_slide(prs.slide_layouts[5]);sl.shapes.title.text="光合作用";prs.save(p)
 ok,txt,note=dx.extract_text(p,".pptx",4000);check("pptx slide text",ok and "光合作用" in txt,txt)
 p=os.path.join(d,"a.pdf");import pypdf
 w=pypdf.PdfWriter();w.add_blank_page(width=200,height=200)
 b=io.BytesIO();w.write(b)
 open(p,"wb").write(b.getvalue());ok,txt,note=dx.extract_text(p,".pdf",4000);check("blank pdf reports no text",not ok,note)
 # simple text PDF (hand-built minimal PDF)
 raw=b"%PDF-1.4\n"
 objs=[b"<< /Type /Catalog /Pages 2 0 R >>",b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",b"<< /Length 42 >>\nstream\nBT /F1 18 Tf 40 80 Td (Hello PDF) Tj ET\nendstream",b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
 for i,o in enumerate(objs,1): raw+=("%d 0 obj\n"%i).encode()+o+b"\nendobj\n"
 xref_off=len(raw);xref=b"xref\n0 6\n0000000000 65535 f \n"
 for i in range(1,6):xref+=("%010d 00000 n \n"%raw.index(("%d 0 obj\n"%i).encode())).encode()
 pdf=raw+xref+b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n"+str(xref_off).encode()+b"\n%%EOF\n"
 p=os.path.join(d,"text.pdf");open(p,"wb").write(pdf);ok,txt,note=dx.extract_text(p,".pdf",4000);check("pdf text extraction",ok and "Hello PDF" in txt,txt)
 p=os.path.join(d,"code.py");open(p,"w",encoding="utf-8").write("def hello():\n    return 'hi'\n")
 ok,txt,note=dx.extract_text(p,".py",4000);check("python code",ok and "def hello" in txt,txt)
 p=os.path.join(d,"img.png");open(p,"wb").write(b"\x89PNG\r\n\x1a\n");ok,txt,note=dx.extract_text(p,".png",4000);check("image defers preview",not ok and "预览" in note,note)
 p=os.path.join(d,"old.doc");open(p,"wb").write(b"x");ok,txt,note=dx.extract_text(p,".doc",4000);check("legacy doc guidance",not ok and ".docx" in note,note)
finally:
 import shutil;shutil.rmtree(d,ignore_errors=True)
print("\nFAILED: %d"%len(FAILS));sys.exit(1 if FAILS else 0)
