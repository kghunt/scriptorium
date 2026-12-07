"""Turn a Word (.docx), Markdown (.md) or plain text (.txt) file into novelWriter documents.

Headings become novelWriter headings (the top level used becomes ## chapters, the next ### scenes,
and with three levels the top one becomes # parts). Without heading styles, short lines like
"Chapter 3", "Prologue" or "Part Two" are taken as chapter headings. Bold and italic are kept.
Scene breaks (*** or * * * or #) become ### scene headings.
"""
from __future__ import annotations

import io
import re

_CHAPTER = re.compile(r"^(chapter|prologue|epilogue|interlude|part)\b[\w\s:.,'’—–-]{0,70}$", re.I)
_BREAK = re.compile(r"^\s*(\*\s*\*\s*\*|#|~+|-{3,}|\*{3,}|_{3,}|•\s*•\s*•)\s*$")


def _text(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _marks(levels: list[int]) -> dict[int, str]:
    """Map the heading levels used in the file to novelWriter heading marks."""
    used = sorted(set(levels))
    if len(used) >= 3:
        names = ["#", "##", "###", "####"]
    else:
        names = ["##", "###", "####"]
    return {lv: names[min(i, len(names) - 1)] for i, lv in enumerate(used)}


# ------------------------------------------------------------------ readers -> (kind, level, text)
def _docx(data: bytes) -> list[tuple]:
    from docx import Document
    doc = Document(io.BytesIO(data))
    out = []
    for p in doc.paragraphs:
        style = (p.style.name if p.style is not None else "") or ""
        text = ""
        for r in p.runs:
            t = r.text
            if not t:
                continue
            lead, core, trail = re.match(r"^(\s*)(.*?)(\s*)$", t, re.S).groups()
            if core:
                if r.bold and r.italic:
                    core = f"**_{core}_**"
                elif r.bold:
                    core = f"**{core}**"
                elif r.italic:
                    core = f"_{core}_"
                if r.font.strike:
                    core = f"~~{core}~~"
            text += lead + core + trail
        text = text.replace("**  **", " ").replace("****", "").replace("__", "")
        plain = p.text.strip()
        if style.lower() == "title":
            out.append(("title", 0, plain))
        elif m := re.match(r"heading\s*(\d)", style, re.I):
            out.append(("head", int(m.group(1)), plain))
        elif not plain:
            out.append(("blank", 0, ""))
        elif _BREAK.match(plain):
            out.append(("break", 0, ""))
        else:
            out.append(("para", 0, text.strip()))
    return out


def _markdown(src: str) -> list[tuple]:
    out, para = [], []

    def flush():
        if para:
            out.append(("para", 0, " ".join(x.strip() for x in para)))
            para.clear()

    for line in src.splitlines():
        if m := re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line):
            flush(); out.append(("head", len(m.group(1)), m.group(2)))
        elif _BREAK.match(line):
            flush(); out.append(("break", 0, ""))
        elif not line.strip():
            flush(); out.append(("blank", 0, ""))
        else:
            para.append(line)
    flush()
    conv = []
    for kind, lv, t in out:
        if kind == "para":
            t = re.sub(r"__(.+?)__", r"**\1**", t)
            t = re.sub(r"(?<![*\w])\*(?!\*)(.+?)(?<!\*)\*(?![*\w])", r"_\1_", t)
            t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)          # links: keep the text
        conv.append((kind, lv, t))
    return conv


def _plain(src: str) -> list[tuple]:
    lines = src.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    has_blank = any(not l.strip() for l in lines)
    out, para = [], []

    def flush():
        if para:
            out.append(("para", 0, " ".join(x.strip() for x in para)))
            para.clear()

    for line in lines:
        s = line.strip()
        if not s:
            flush(); out.append(("blank", 0, "")); continue
        if _BREAK.match(s):
            flush(); out.append(("break", 0, "")); continue
        para.append(s)
        if not has_blank:          # one paragraph per line
            flush()
    flush()
    return out


# ------------------------------------------------------------------ assemble
def read(data: bytes, ext: str, stem: str, split: bool = True) -> list[tuple[str, str]]:
    if ext == ".docx":
        items = _docx(data)
    elif ext in (".md", ".markdown"):
        items = _markdown(_text(data))
    elif ext in (".txt", ".text"):
        items = _plain(_text(data))
    else:
        raise ValueError("Scriptorium can import Word (.docx), Markdown (.md) and plain text (.txt) files")

    # no heading styles: short "Chapter 3" / "Prologue" lines become chapters
    if not any(k == "head" for k, _, _ in items):
        items = [("head", 1, t) if k == "para" and _CHAPTER.match(t.replace("**", "").replace("_", "").strip())
                 else (k, lv, t) for k, lv, t in items]
    marks = _marks([lv for k, lv, _ in items if k == "head"])
    top = min(marks.values(), key=len) if marks else "##"
    chapter_mark = "##" if "##" in marks.values() else top

    docs: list[list[str]] = [[]]
    names: list[str] = [stem]
    for kind, lv, t in items:
        if kind == "title":
            line = f"#! {t}"
        elif kind == "head":
            mark = marks[lv]
            t = t.replace("**", "").strip()
            if split and mark in ("#", chapter_mark):
                if any(x.strip() for x in docs[-1]):
                    docs.append([]); names.append(t)
                else:
                    names[-1] = t
            unnumbered = mark == "##" and re.match(r"^(prologue|epilogue|interlude|foreword|afterword)\b", t, re.I)
            line = f"{mark}{'!' if unnumbered else ''} {t}"
        elif kind == "break":
            line = "###"
        elif kind == "blank":
            continue
        else:
            line = t
        docs[-1].append(line)
    result = []
    for name, lines in zip(names, docs):
        body = "\n\n".join(lines).strip()
        if body:
            result.append((name.strip()[:120] or stem, body + "\n"))
    if not result:
        raise ValueError("That file doesn't seem to contain any text")
    return result
