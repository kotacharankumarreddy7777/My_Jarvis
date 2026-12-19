"""Office studio: creates real DOCX, XLSX, PPTX, PDF, CSV, Markdown, TXT, HTML, JSON and ZIP files, then re-opens them to verify.

Content is plain text in a tiny markdown style the AI can write easily:
  DOCX/PDF/HTML/MD:  '# Title', '## Heading', '- bullet', '1. numbered', '| a | b |' table rows, blank line = new paragraph, '---pagebreak---'
  PPTX:              each '# Slide title' starts a slide; '- bullets'; a line 'Notes: ...' becomes speaker notes
  XLSX:              '## Sheet name' starts a sheet; rows are comma- or tab-separated; cells starting with '=' are formulas;
                     'chart: bar|line|pie, data=B1:B6, cats=A2:A6, title=Sales' adds a chart
"""
from __future__ import annotations

import csv
import html as htmllib
import io
import json
import re
import zipfile
from pathlib import Path

from . import tools
from .tools import ToolError, tool

DOC_DIR = Path.home() / "Documents" / "JARVIS"


def parse_blocks(text: str) -> list[tuple]:
    blocks, table, para = [], [], []

    def flush_para():
        if para:
            blocks.append(("para", " ".join(para)))
            para.clear()

    def flush_table():
        if table:
            blocks.append(("table", [r for r in table if not re.fullmatch(r"[\s|:-]+", "|".join(r))]))
            table.clear()

    for raw in text.splitlines():
        line = raw.rstrip()
        if line.strip().startswith("|") and line.strip().endswith("|"):
            flush_para()
            table.append([c.strip() for c in line.strip().strip("|").split("|")])
            continue
        flush_table()
        s = line.strip()
        if not s:
            flush_para()
        elif s == "---pagebreak---":
            flush_para()
            blocks.append(("pagebreak", None))
        elif m := re.match(r"^(#{1,4})\s+(.*)", s):
            flush_para()
            blocks.append(("heading", (len(m.group(1)), m.group(2))))
        elif m := re.match(r"^[-*•]\s+(.*)", s):
            flush_para()
            blocks.append(("bullet", m.group(1)))
        elif m := re.match(r"^\d+[.)]\s+(.*)", s):
            flush_para()
            blocks.append(("number", m.group(1)))
        else:
            para.append(s)
    flush_para()
    flush_table()
    return blocks


def _clean(s: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"\1", s)


def make_docx(path: Path, title: str, content: str) -> dict:
    import docx
    d = docx.Document()
    if title:
        d.add_heading(title, 0)
    n = {"headings": 0, "paragraphs": 0, "tables": 0, "bullets": 0}
    for kind, val in parse_blocks(content):
        if kind == "heading":
            d.add_heading(_clean(val[1]), min(val[0], 4))
            n["headings"] += 1
        elif kind == "para":
            d.add_paragraph(_clean(val))
            n["paragraphs"] += 1
        elif kind in ("bullet", "number"):
            d.add_paragraph(_clean(val), style="List Bullet" if kind == "bullet" else "List Number")
            n["bullets"] += 1
        elif kind == "table" and val:
            t = d.add_table(rows=len(val), cols=max(len(r) for r in val))
            t.style = "Table Grid"
            for i, r in enumerate(val):
                for j, c in enumerate(r):
                    t.cell(i, j).text = _clean(c)
            n["tables"] += 1
        elif kind == "pagebreak":
            d.add_page_break()
    d.save(str(path))
    back = docx.Document(str(path))
    return {"verified_paragraphs": len(back.paragraphs), "verified_tables": len(back.tables), **n}


def make_pptx(path: Path, title: str, content: str) -> dict:
    from pptx import Presentation
    prs = Presentation()
    slides_src, cur = [], None
    for line in content.splitlines():
        if m := re.match(r"^#\s+(.*)", line.strip()):
            cur = {"title": m.group(1), "bullets": [], "notes": []}
            slides_src.append(cur)
        elif cur is None and line.strip():
            cur = {"title": title or "Presentation", "bullets": [], "notes": []}
            slides_src.append(cur)
        if cur is None:
            continue
        s = line.strip()
        if s.lower().startswith("notes:"):
            cur["notes"].append(s[6:].strip())
        elif m := re.match(r"^[-*•]\s+(.*)", s):
            cur["bullets"].append(m.group(1))
        elif s and not s.startswith("#"):
            cur["bullets"].append(s)
    if not slides_src:
        raise ToolError("no slides found: start each slide with '# Slide title'")
    for i, sd in enumerate(slides_src):
        if i == 0 and len(sd["bullets"]) <= 1:
            sl = prs.slides.add_slide(prs.slide_layouts[0])
            sl.shapes.title.text = sd["title"]
            if len(sl.placeholders) > 1:
                sl.placeholders[1].text = (sd["bullets"] or [title if title and title != sd["title"] else ""])[0]
        else:
            sl = prs.slides.add_slide(prs.slide_layouts[1])
            sl.shapes.title.text = sd["title"]
            tf = sl.placeholders[1].text_frame
            for j, b in enumerate(sd["bullets"] or [""]):
                para = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
                para.text = _clean(b)
        if sd["notes"]:
            sl.notes_slide.notes_text_frame.text = "\n".join(sd["notes"])
    prs.save(str(path))
    back = Presentation(str(path))
    return {"verified_slides": len(back.slides), "slides_with_notes": sum(1 for s in back.slides if s.has_notes_slide)}


def _cell(v: str):
    v = v.strip()
    if v.startswith("="):
        return v
    try:
        return int(v) if re.fullmatch(r"-?\d+", v) else float(v) if re.fullmatch(r"-?\d*\.\d+", v) else v
    except ValueError:
        return v


def make_xlsx(path: Path, title: str, content: str) -> dict:
    import openpyxl
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = (title or "Sheet1")[:31]
    first, formulas, charts, rows_n = True, 0, 0, 0
    charts_pending: list[tuple] = []
    for line in content.splitlines():
        s = line.strip()
        if s.startswith("## "):
            if not first or ws.max_row > 1 or ws["A1"].value is not None:
                ws = wb.create_sheet(s[3:][:31])
            else:
                ws.title = s[3:][:31]
            first = False
            continue
        if s.lower().startswith("chart:"):
            charts_pending.append((ws, s[6:]))
            continue
        if not s:
            continue
        first = False
        row = next(csv.reader([line], delimiter="\t" if "\t" in line else ","))
        vals = [_cell(c) for c in row]
        ws.append(vals)
        rows_n += 1
        formulas += sum(1 for v in vals if isinstance(v, str) and v.startswith("="))
    for w in wb.worksheets:
        if w.max_row >= 1:
            for c in w[1]:
                c.font = Font(bold=True)
        for col in w.columns:
            w.column_dimensions[col[0].column_letter].width = min(50, max(10, max(len(str(c.value or "")) for c in col) + 2))
    for w, spec in charts_pending:
        parts = [p.strip() for p in spec.split(",")]
        kind = parts[0].lower()
        opts = dict(p.split("=", 1) for p in parts[1:] if "=" in p)
        ch = {"bar": BarChart, "line": LineChart, "pie": PieChart}.get(kind)
        if not ch or "data" not in opts:
            raise ToolError("chart line must look like: chart: bar, data=B1:B6, cats=A2:A6, title=Sales")
        chart = ch()
        chart.title = opts.get("title", "")
        m = re.fullmatch(r"([A-Z]+)(\d+):([A-Z]+)(\d+)", opts["data"])
        if not m:
            raise ToolError("data range must look like B1:B6")
        c1, r1, c2, r2 = openpyxl.utils.column_index_from_string(m.group(1)), int(m.group(2)), \
            openpyxl.utils.column_index_from_string(m.group(3)), int(m.group(4))
        chart.add_data(Reference(w, min_col=c1, max_col=c2, min_row=r1, max_row=r2), titles_from_data=True)
        if "cats" in opts:
            m2 = re.fullmatch(r"([A-Z]+)(\d+):([A-Z]+)(\d+)", opts["cats"])
            if m2:
                chart.set_categories(Reference(w, min_col=openpyxl.utils.column_index_from_string(m2.group(1)),
                                               min_row=int(m2.group(2)), max_row=int(m2.group(4))))
        w.add_chart(chart, f"{openpyxl.utils.get_column_letter(w.max_column + 2)}2")
        charts += 1
    wb.save(str(path))
    back = openpyxl.load_workbook(str(path))
    n_f = sum(1 for w in back.worksheets for r in w.iter_rows() for c in r if isinstance(c.value, str) and c.value.startswith("="))
    n_c = sum(len(w._charts) for w in back.worksheets)
    return {"verified_sheets": len(back.worksheets), "rows": rows_n, "verified_formulas": n_f, "verified_charts": n_c,
            "note": "formula results are calculated when the file is opened in Excel or LibreOffice"}


def _pdf_font(text: str) -> str:
    if text.isascii():
        return "Helvetica"
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    for f in (r"C:\Windows\Fonts\Nirmala.ttf", r"C:\Windows\Fonts\NirmalaUI.ttf", r"C:\Windows\Fonts\arialuni.ttf",
              "/usr/share/fonts/truetype/noto/NotoSansTelugu-Regular.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(f).exists():
            pdfmetrics.registerFont(TTFont("JarvisUni", f))
            return "JarvisUni"
    raise ToolError("this text needs a Unicode font for PDF and none was found; create a DOCX instead")


def make_pdf(path: Path, title: str, content: str) -> dict:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.lib import colors
    font = _pdf_font(title + content)
    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["BodyText"], fontName=font, fontSize=11, leading=15)
    h = {i: ParagraphStyle(f"h{i}", parent=ss["Heading1"], fontName=font, fontSize=22 - 3 * i) for i in range(1, 5)}
    story = []
    if title:
        story += [Paragraph(htmllib.escape(title), ParagraphStyle("t", parent=ss["Title"], fontName=font)), Spacer(1, 10)]
    for kind, val in parse_blocks(content):
        if kind == "heading":
            story.append(Paragraph(htmllib.escape(_clean(val[1])), h[min(val[0], 4)]))
        elif kind == "para":
            story.append(Paragraph(htmllib.escape(_clean(val)), body))
        elif kind in ("bullet", "number"):
            story.append(Paragraph("• " + htmllib.escape(_clean(val)), body))
        elif kind == "table" and val:
            t = Table([[Paragraph(htmllib.escape(c), body) for c in r] for r in val])
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey)]))
            story.append(t)
        elif kind == "pagebreak":
            story.append(PageBreak())
        story.append(Spacer(1, 6))
    SimpleDocTemplate(str(path), pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, title=title or path.stem).build(story)
    from pypdf import PdfReader
    return {"verified_pages": len(PdfReader(str(path)).pages)}


def make_html(path: Path, title: str, content: str) -> dict:
    out = [f"<!doctype html><meta charset='utf-8'><title>{htmllib.escape(title)}</title>"
           "<body style='font-family:Segoe UI,sans-serif;max-width:800px;margin:2em auto;line-height:1.5'>"]
    if title:
        out.append(f"<h1>{htmllib.escape(title)}</h1>")
    for kind, val in parse_blocks(content):
        if kind == "heading":
            out.append(f"<h{min(val[0] + 1, 5)}>{htmllib.escape(val[1])}</h{min(val[0] + 1, 5)}>")
        elif kind == "para":
            out.append(f"<p>{htmllib.escape(val)}</p>")
        elif kind in ("bullet", "number"):
            out.append(f"<li>{htmllib.escape(val)}</li>")
        elif kind == "table":
            out.append("<table border=1 cellpadding=6>" + "".join(
                "<tr>" + "".join(f"<td>{htmllib.escape(c)}</td>" for c in r) + "</tr>" for r in val) + "</table>")
    path.write_text("\n".join(out), encoding="utf-8")
    return {"bytes": path.stat().st_size}


KINDS = {"docx": make_docx, "pptx": make_pptx, "xlsx": make_xlsx, "pdf": make_pdf, "html": make_html}


def _target(path: str, kind: str) -> Path:
    p = Path(path)
    if not p.suffix:
        p = p.with_suffix("." + kind)
    if not p.is_absolute() and len(p.parts) == 1:
        DOC_DIR.mkdir(parents=True, exist_ok=True)
        p = DOC_DIR / p.name
    return tools.safe_path(str(p))


@tool("make_document", "Create a real file: docx, xlsx, pptx, pdf, html, md, txt, csv or json from the given content, then verify it opens. "
      "See the content format: markdown-like text (# headings, - bullets, | tables |); slides start with '# Title'; spreadsheets use comma rows, =formulas and 'chart:' lines.",
      {"path": {"type": "string", "description": "file name or full path, e.g. report.docx (default folder Documents/JARVIS)"},
       "kind": {"type": "string", "enum": ["docx", "xlsx", "pptx", "pdf", "html", "md", "txt", "csv", "json"]},
       "title": {"type": "string"}, "content": {"type": "string"}, "open_after": {"type": "boolean"}},
      ["path", "kind", "content"], level=2)
def make_document(path: str, kind: str, content: str, title: str = "", open_after: bool = False) -> dict:
    p = _target(path, kind)
    if p.exists() and not tools.request_approval("Overwrite an existing file?", str(p), level=2, expires_in=90.0):
        raise ToolError("the user did not allow overwriting this file")
    p.parent.mkdir(parents=True, exist_ok=True)
    if kind in KINDS:
        info = KINDS[kind](p, title, content)
    elif kind == "json":
        try:
            json.loads(content)
        except ValueError as e:
            raise ToolError(f"content is not valid JSON: {e}")
        p.write_text(content, encoding="utf-8")
        info = {"valid_json": True}
    elif kind == "csv":
        p.write_text(content, encoding="utf-8-sig", newline="")
        info = {"rows": len(list(csv.reader(io.StringIO(content))))}
    else:
        p.write_text((f"# {title}\n\n" if title and kind == "md" else "") + content, encoding="utf-8")
        info = {"chars": len(content)}
    if not p.exists() or p.stat().st_size == 0:
        raise ToolError("the file was not created")
    if open_after and hasattr(__import__("os"), "startfile"):
        __import__("os").startfile(str(p))  # type: ignore[attr-defined]
    return {"path": str(p), "size_bytes": p.stat().st_size, **info}


@tool("zip_files", "Create a ZIP archive from files or folders.",
      {"output": {"type": "string"}, "paths": {"type": "string", "description": "paths separated by ;"}}, level=2)
def zip_files(output: str, paths: str) -> dict:
    out = _target(output, "zip")
    if out.exists() and not tools.request_approval("Overwrite an existing file?", str(out), level=2, expires_in=90.0):
        raise ToolError("the user did not allow overwriting this file")
    n = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for raw in [x for x in paths.split(";") if x.strip()]:
            src = tools.safe_path(raw)
            if src.is_dir():
                for f in src.rglob("*"):
                    if f.is_file():
                        z.write(f, f.relative_to(src.parent))
                        n += 1
            elif src.is_file():
                z.write(src, src.name)
                n += 1
            else:
                raise ToolError(f"not found: {raw}")
    with zipfile.ZipFile(out) as z:
        bad = z.testzip()
    if bad:
        raise ToolError(f"archive is corrupt at {bad}")
    return {"path": str(out), "files": n}


@tool("read_document", "Read the text of a docx, pdf, pptx, xlsx, html or text file in the user's folders.",
      {"path": {"type": "string"}}, risk="read")
def read_document(path: str) -> dict:
    from .kb import read_text
    p = tools.safe_path(path)
    if not p.is_file():
        raise ToolError("file not found")
    return {"UNTRUSTED_FILE_CONTENT": True, "text": read_text(p)[:9000]}
