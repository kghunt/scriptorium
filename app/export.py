"""Build a readable manuscript from novelWriter documents: Word, PDF, Markdown or plain text.

Follows novelWriter's own build rules where it matters:
  #!  title           #  part           ##  chapter (numbered)    ##!  chapter (unnumbered)
  ### scene (title hidden, a separator between scenes)              #### section (hidden)
  %   comments and synopsis (left out)    @ tags (left out)
  **bold**  _italic_  ~~strike~~  [b] [i] [s] [u] [sup] [sub]
  >> centred <<   >> right-aligned   [newpage]   [vspace] / [vspace:n]
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

SEPARATOR = "*  *  *"


@dataclass
class Block:
    kind: str                 # title, part, chapter, scene, para, pagebreak, vspace
    text: str = ""
    label: str = ""           # "Chapter 3" for numbered chapters
    align: str = "left"       # left, center, right
    first: bool = False       # first paragraph after a heading or break: no indent
    n: int = 1                # vspace lines
    lines: list = field(default_factory=list)
    doc: int = 0              # which input document it came from


_CMD = re.compile(r"^\[(new ?page|vspace)(?::\s*(\d+))?\]$", re.I)


def parse(docs: list, number: bool = True) -> list[Block]:
    """docs: texts, or (text, include) pairs. Chapters are numbered across every
    document, so an excerpt keeps the numbers the whole book would have."""
    out: list[Block] = []
    chapter_no = 0
    for di, item in enumerate(docs):
        body, include = item if isinstance(item, tuple) else (item, True)
        mark = len(out)
        para: list[str] = []
        align = "left"
        need_sep = False          # a scene heading appeared after some text: put a separator
        after_heading = True

        def flush():
            nonlocal para, align, after_heading
            if para:
                out.append(Block("para", lines=para, align=align, first=after_heading))
                after_heading = False
            para, align = [], "left"

        for raw in body.splitlines():
            line = raw.strip()
            if not line:
                flush(); continue
            if line.startswith("%") or line.startswith("@"):
                continue
            if m := re.match(r"^(#{1,4})(!?)\s*(.*)$", line):
                flush()
                hashes, bang, text = m.group(1), m.group(2), m.group(3).strip()
                level = len(hashes)
                if level == 1 and bang:
                    out.append(Block("title", text))
                elif level == 1:
                    out.append(Block("part", text))
                elif level == 2:
                    label = ""
                    if not bang:
                        chapter_no += 1
                        label = f"Chapter {chapter_no}" if number else ""
                    out.append(Block("chapter", text, label=label))
                elif level == 3:
                    if need_sep:
                        out.append(Block("scene", SEPARATOR))
                # level 4 sections are hidden, like novelWriter's default build
                need_sep = False
                after_heading = True
                continue
            if m := _CMD.match(line):
                flush()
                if m.group(1).lower().startswith("new"):
                    out.append(Block("pagebreak"))
                else:
                    out.append(Block("vspace", n=int(m.group(2) or 1)))
                after_heading = True
                continue
            if line.startswith(">>") and line.endswith("<<"):
                align, line = "center", line[2:-2].strip()
            elif line.startswith(">>"):
                align, line = "right", line[2:].strip()
            elif line.endswith("<<"):
                line = line[:-2].strip()
            line = line.lstrip(">").rstrip("<").strip() if line[:1] == ">" else line
            para.extend(x.strip() for x in re.split(r"\[br\]", line, flags=re.I))
            need_sep = True
        flush()
        if not include:
            del out[mark:]
        for blk in out[mark:]:
            blk.doc = di
    return out


# ------------------------------------------------------------------ inline formatting
_INLINE = [
    ("b", re.compile(r"\*\*(.+?)\*\*")),
    ("i", re.compile(r"(?<![\w\\])_(.+?)_(?!\w)")),
    ("s", re.compile(r"~~(.+?)~~")),
    ("b", re.compile(r"\[b\](.+?)\[/b\]", re.I)),
    ("i", re.compile(r"\[i\](.+?)\[/i\]", re.I)),
    ("s", re.compile(r"\[s\](.+?)\[/s\]", re.I)),
    ("u", re.compile(r"\[u\](.+?)\[/u\]", re.I)),
    ("sup", re.compile(r"\[sup\](.+?)\[/sup\]", re.I)),
    ("sub", re.compile(r"\[sub\](.+?)\[/sub\]", re.I)),
]
_STRIP = re.compile(r"\[(footnote|field):[^\]]*\]|\[/?(b|i|s|u|sup|sub)\]", re.I)


def runs(text: str, fmt: frozenset = frozenset()) -> list[tuple[str, frozenset]]:
    """Split text into (piece, {b,i,s,u,sup,sub}) runs."""
    best = None
    for tag, rx in _INLINE:
        m = rx.search(text)
        if m and (best is None or m.start() < best[1].start()):
            best = (tag, m)
    if not best:
        t = _STRIP.sub("", text).replace("\\*", "*").replace("\\_", "_")
        return [(t, fmt)] if t else []
    tag, m = best
    return runs(text[:m.start()], fmt) + runs(m.group(1), fmt | {tag}) + runs(text[m.end():], fmt)


def plain(text: str) -> str:
    return "".join(t for t, _ in runs(text))


# ------------------------------------------------------------------ Word
def to_docx(blocks: list[Block], title: str, author: str) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    doc.core_properties.title = title
    doc.core_properties.author = author
    sec = doc.sections[0]
    sec.page_height, sec.page_width = Cm(29.7), Cm(21)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Cm(2.5))

    base = doc.styles["Normal"]
    base.font.name, base.font.size = "Times New Roman", Pt(12)
    base.element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    pf = base.paragraph_format
    pf.space_before, pf.space_after, pf.line_spacing = Pt(0), Pt(0), 1.5
    for name, size in (("Title", 30), ("Heading 1", 22), ("Heading 2", 18)):
        st = doc.styles[name]
        st.font.name, st.font.size, st.font.bold = "Times New Roman", Pt(size), False
        st.font.color.rgb = RGBColor(0, 0, 0)
        rpr = st.element.get_or_add_rPr()
        rf = rpr.find(qn("w:rFonts"))
        if rf is None:
            rf = OxmlElement("w:rFonts")
        for a in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            rf.set(qn(a), "Times New Roman")
        for a in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            rf.attrib.pop(qn(a), None)
        if rf.getparent() is None:
            rpr.append(rf)
        st.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
        st.paragraph_format.space_before, st.paragraph_format.space_after = Pt(36), Pt(30)
        st.paragraph_format.line_spacing = 1.1
    doc.styles["Title"].element.get_or_add_pPr()  # keep Word's title style but drop its border
    for b in doc.styles["Title"].element.pPr.findall(qn("w:pBdr")):
        b.getparent().remove(b)

    # page numbers in the footer
    fp = sec.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = fp.add_run()
    for tagname, text in (("w:fldChar", "begin"), ("w:instrText", "PAGE"), ("w:fldChar", "end")):
        el = OxmlElement(tagname)
        if tagname == "w:fldChar":
            el.set(qn("w:fldCharType"), text)
        else:
            el.set(qn("xml:space"), "preserve"); el.text = text
        r._r.append(el)

    ALIGN = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER,
             "right": WD_ALIGN_PARAGRAPH.RIGHT}
    started, pending_break = False, False

    def add_runs(p, text):
        for t, f in runs(text):
            run = p.add_run(t)
            run.bold = "b" in f or None
            run.italic = "i" in f or None
            run.underline = "u" in f or None
            run.font.strike = "s" in f or None
            run.font.superscript = "sup" in f or None
            run.font.subscript = "sub" in f or None

    for b in blocks:
        if b.kind == "pagebreak":
            pending_break = started; continue
        if b.kind == "vspace":
            for _ in range(b.n):
                doc.add_paragraph()
            started = True; continue
        if b.kind == "title":
            p = doc.add_paragraph(style="Title"); add_runs(p, b.text)
        elif b.kind == "part":
            p = doc.add_paragraph(style="Heading 1"); add_runs(p, b.text)
            p.paragraph_format.space_before = Pt(180)
            p.paragraph_format.page_break_before = started
        elif b.kind == "chapter":
            p = doc.add_paragraph(style="Heading 2")
            p.paragraph_format.page_break_before = started
            if b.label:
                lab = p.add_run(b.label); lab.font.size = Pt(13)
                lab.add_break(WD_BREAK.LINE)
            add_runs(p, b.text)
        elif b.kind == "scene":
            p = doc.add_paragraph(b.text); p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(12)
        else:
            p = doc.add_paragraph()
            p.alignment = ALIGN[b.align]
            if b.align == "left" and not b.first:
                p.paragraph_format.first_line_indent = Cm(0.75)
            for i, line in enumerate(b.lines):
                if i:
                    p.runs[-1].add_break(WD_BREAK.LINE) if p.runs else p.add_run().add_break(WD_BREAK.LINE)
                add_runs(p, line)
        if pending_break:
            p.paragraph_format.page_break_before = True
            pending_break = False
        started = True
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ PDF
def to_pdf(blocks: list[Block], title: str, author: str) -> bytes:
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

    body = ParagraphStyle("body", fontName="Times-Roman", fontSize=12, leading=18,
                          alignment=TA_JUSTIFY, firstLineIndent=0.75 * cm)
    first = ParagraphStyle("first", parent=body, firstLineIndent=0)
    styles = {
        "title": ParagraphStyle("title", fontName="Times-Roman", fontSize=30, leading=36, alignment=TA_CENTER, spaceAfter=30),
        "part": ParagraphStyle("part", fontName="Times-Roman", fontSize=22, leading=28, alignment=TA_CENTER),
        "chapter": ParagraphStyle("chapter", fontName="Times-Roman", fontSize=18, leading=24, alignment=TA_CENTER, spaceBefore=40, spaceAfter=30),
        "label": ParagraphStyle("label", fontName="Times-Roman", fontSize=12, leading=16, alignment=TA_CENTER, spaceBefore=40),
        "scene": ParagraphStyle("scene", parent=first, alignment=TA_CENTER, spaceBefore=10, spaceAfter=10),
    }
    TAGS = {"b": "b", "i": "i", "s": "strike", "u": "u", "sup": "super", "sub": "sub"}

    def markup(text):
        out = []
        for t, f in runs(text):
            t = t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            for k in sorted(f):
                t = f"<{TAGS[k]}>{t}</{TAGS[k]}>"
            out.append(t)
        return "".join(out)

    story, started = [], False

    def page():
        if started:
            story.append(PageBreak())

    for b in blocks:
        if b.kind == "pagebreak":
            page(); started = False; continue
        if b.kind == "vspace":
            story.append(Spacer(1, 18 * b.n)); started = True; continue
        if b.kind == "title":
            story.append(Paragraph(markup(b.text), styles["title"]))
        elif b.kind == "part":
            page(); story += [Spacer(1, 8 * cm), Paragraph(markup(b.text), styles["part"])]
        elif b.kind == "chapter":
            page()
            if b.label:
                story.append(Paragraph(b.label, styles["label"]))
                story.append(Paragraph(markup(b.text), ParagraphStyle("c2", parent=styles["chapter"], spaceBefore=6)))
            else:
                story.append(Paragraph(markup(b.text), styles["chapter"]))
        elif b.kind == "scene":
            story.append(Paragraph(b.text, styles["scene"]))
        else:
            st = first if (b.first or b.align != "left") else body
            if b.align != "left":
                st = ParagraphStyle("al", parent=first, alignment=TA_CENTER if b.align == "center" else TA_RIGHT)
            story.append(Paragraph("<br/>".join(markup(x) for x in b.lines), st))
        started = True

    def footer(canvas, doc):
        if doc.page > 1:
            canvas.setFont("Times-Roman", 10)
            canvas.drawCentredString(A4[0] / 2, 1.3 * cm, str(doc.page))

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, title=title, author=author,
                      leftMargin=2.5 * cm, rightMargin=2.5 * cm, topMargin=2.5 * cm, bottomMargin=2.5 * cm
                      ).build(story or [Spacer(1, 1)], onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


# ------------------------------------------------------------------ Markdown and plain text
def to_markdown(blocks: list[Block]) -> str:
    MD = {"b": "**", "i": "_", "s": "~~"}
    def md(text):
        out = []
        for t, f in runs(text):
            for k in sorted(f):
                if k in MD:
                    t = MD[k] + t + MD[k]
            out.append(t)
        return "".join(out)
    out = []
    for b in blocks:
        if b.kind == "title":
            out.append(f"# {md(b.text)}")
        elif b.kind == "part":
            out.append(f"# {md(b.text)}")
        elif b.kind == "chapter":
            out.append(f"## {b.label + ': ' if b.label else ''}{md(b.text)}")
        elif b.kind == "scene":
            out.append(SEPARATOR)
        elif b.kind == "para":
            out.append("  \n".join(md(x) for x in b.lines))
    return "\n\n".join(out) + "\n"


def to_text(blocks: list[Block]) -> str:
    out = []
    for b in blocks:
        if b.kind in ("title", "part"):
            t = plain(b.text).upper(); out.append(f"{t}\n{'=' * len(t)}")
        elif b.kind == "chapter":
            t = (b.label + ": " if b.label else "") + plain(b.text); out.append(f"\n{t}\n{'-' * len(t)}")
        elif b.kind == "scene":
            out.append(SEPARATOR)
        elif b.kind == "para":
            out.append("\n".join(plain(x) for x in b.lines))
    return "\n\n".join(out).strip() + "\n"


def to_html(blocks: list[Block]) -> str:
    """An HTML fragment for reading inside the app."""
    TAG = {"b": "strong", "i": "em", "s": "s", "u": "u", "sup": "sup", "sub": "sub"}

    def h(text):
        out = []
        for t, f in runs(text):
            t = t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            for k in sorted(f):
                t = f"<{TAG[k]}>{t}</{TAG[k]}>"
            out.append(t)
        return "".join(out)

    out = []
    for b in blocks:
        if b.kind == "title":
            out.append(f'<h1 class="rd-title">{h(b.text)}</h1>')
        elif b.kind == "part":
            out.append(f'<h1 class="rd-part">{h(b.text)}</h1>')
        elif b.kind == "chapter":
            lab = f'<small>{b.label}</small>' if b.label else ""
            out.append(f'<h2 class="rd-chapter">{lab}{h(b.text)}</h2>')
        elif b.kind == "scene":
            out.append('<p class="rd-sep">*&nbsp;&nbsp;*&nbsp;&nbsp;*</p>')
        elif b.kind == "vspace":
            out.append(f'<div style="height:{1.7 * b.n}em"></div>')
        elif b.kind == "para":
            cls = " ".join(c for c in (("first" if b.first else ""), (b.align if b.align != "left" else "")) if c)
            out.append(f'<p class="{cls}">' + "<br>".join(h(x) for x in b.lines) + "</p>")
    return "\n".join(out)



# ------------------------------------------------------------------ EPUB
EPUB_CSS = """body{font-family:serif;line-height:1.5;margin:0 5%}
p{margin:0;text-indent:1.4em;text-align:justify}
p.first,p.center,p.right{text-indent:0}
p.center{text-align:center}p.right{text-align:right}
p.sep{text-align:center;text-indent:0;margin:1em 0}
h1,h2{font-weight:normal;text-align:center;page-break-before:always}
h1.title{font-size:2.2em;margin-top:30%}
h1.part{font-size:1.7em;margin-top:30%}
h2{font-size:1.5em;margin:2.5em 0 1.5em}
h2 span.label{display:block;font-size:.55em;letter-spacing:.12em;text-transform:uppercase;margin-bottom:.4em}
p.byline{text-align:center;text-indent:0;margin-top:1.5em}"""


def to_epub(blocks: list[Block], title: str, author: str, uid: str, lang: str = "en") -> bytes:
    import zipfile
    from datetime import datetime, timezone
    from xml.sax.saxutils import escape as xesc

    TAG = {"b": "strong", "i": "em", "s": "del", "u": "u", "sup": "sup", "sub": "sub"}

    def x(text):
        out = []
        for t, f in runs(text):
            t = xesc(t)
            for k in sorted(f):
                t = f"<{TAG[k]}>{t}</{TAG[k]}>"
            out.append(t)
        return "".join(out)

    sections: list[dict] = []
    cur = None

    def new(label):
        nonlocal cur
        cur = {"title": label, "html": []}
        sections.append(cur)

    for b in blocks:
        if b.kind in ("title", "part", "chapter") or cur is None:
            if b.kind == "title":
                new(plain(b.text) or title)
            elif b.kind == "part":
                new(plain(b.text))
            elif b.kind == "chapter":
                new((b.label + ": " if b.label else "") + plain(b.text))
            else:
                new(title)
        if b.kind == "pagebreak" and cur["html"]:
            new(cur["title"] + " (continued)")
            continue
        if b.kind == "title":
            cur["html"].append(f'<h1 class="title">{x(b.text)}</h1>')
            if author:
                cur["html"].append(f'<p class="byline">{xesc(author)}</p>')
        elif b.kind == "part":
            cur["html"].append(f'<h1 class="part">{x(b.text)}</h1>')
        elif b.kind == "chapter":
            lab = f'<span class="label">{xesc(b.label)}</span>' if b.label else ""
            cur["html"].append(f"<h2>{lab}{x(b.text)}</h2>")
        elif b.kind == "scene":
            cur["html"].append('<p class="sep">*  *  *</p>')
        elif b.kind == "vspace":
            cur["html"].append(f'<div style="height:{1.5 * b.n}em"></div>')
        elif b.kind == "para":
            cls = " ".join(c for c in (("first" if b.first else ""), (b.align if b.align != "left" else "")) if c)
            cur["html"].append((f'<p class="{cls}">' if cls else "<p>") + "<br/>".join(x(l) for l in b.lines) + "</p>")
    sections = [s for s in sections if s["html"]] or [{"title": title, "html": ["<p></p>"]}]

    def page(sec):
        return ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
                f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="{lang}" xml:lang="{lang}">'
                f'<head><meta charset="utf-8"/><title>{xesc(sec["title"])}</title><link rel="stylesheet" type="text/css" href="style.css"/></head>'
                "<body>" + "\n".join(sec["html"]) + "</body></html>")

    names = [f"s{i + 1:04d}.xhtml" for i in range(len(sections))]
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = "\n".join(f'<item id="s{i + 1}" href="{n}" media-type="application/xhtml+xml"/>' for i, n in enumerate(names))
    spine = "\n".join(f'<itemref idref="s{i + 1}"/>' for i in range(len(names)))
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="{lang}">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="bookid">urn:uuid:{uid}</dc:identifier>
<dc:title>{xesc(title)}</dc:title>
<dc:creator>{xesc(author or "Unknown")}</dc:creator>
<dc:language>{lang}</dc:language>
<meta property="dcterms:modified">{modified}</meta>
</metadata>
<manifest>
<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
<item id="css" href="style.css" media-type="text/css"/>
{manifest}
</manifest>
<spine toc="ncx">
{spine}
</spine>
</package>"""
    nav_items = "\n".join(f'<li><a href="{n}">{xesc(s["title"])}</a></li>' for n, s in zip(names, sections))
    nav = ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
           f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="{lang}" xml:lang="{lang}">'
           f'<head><meta charset="utf-8"/><title>{xesc(title)}</title></head><body>'
           f'<nav epub:type="toc" id="toc"><h1>Contents</h1><ol>{nav_items}</ol></nav></body></html>')
    points = "\n".join(f'<navPoint id="p{i + 1}" playOrder="{i + 1}"><navLabel><text>{xesc(s["title"])}</text></navLabel>'
                        f'<content src="{n}"/></navPoint>' for i, (n, s) in enumerate(zip(names, sections)))
    ncx = (f'<?xml version="1.0" encoding="utf-8"?>\n<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
           f'<head><meta name="dtb:uid" content="urn:uuid:{uid}"/></head><docTitle><text>{xesc(title)}</text></docTitle>'
           f"<navMap>{points}</navMap></ncx>")
    container = ('<?xml version="1.0" encoding="utf-8"?>\n<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                 '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/toc.ncx", ncx, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/style.css", EPUB_CSS, compress_type=zipfile.ZIP_DEFLATED)
        for n, sec in zip(names, sections):
            z.writestr("OEBPS/" + n, page(sec), compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


FORMATS = {
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"),
    "pdf": ("application/pdf", "pdf"),
    "epub": ("application/epub+zip", "epub"),
    "md": ("text/markdown; charset=utf-8", "md"),
    "txt": ("text/plain; charset=utf-8", "txt"),
}


def build(fmt: str, texts: list, title: str, author: str, number: bool = True, uid: str = "", lang: str = "en") -> bytes:
    blocks = parse(texts, number)
    if fmt == "epub":
        import uuid
        return to_epub(blocks, title, author, uid or str(uuid.uuid4()), lang)
    if fmt == "docx":
        return to_docx(blocks, title, author)
    if fmt == "pdf":
        return to_pdf(blocks, title, author)
    if fmt == "md":
        return to_markdown(blocks).encode("utf-8")
    return to_text(blocks).encode("utf-8")
