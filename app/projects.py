"""Finding and creating novelWriter projects under one top-level folder."""
from __future__ import annotations

import base64
import os
import re
import secrets
import time
import uuid
from datetime import datetime
from xml.sax.saxutils import escape

SKIP = {"#recycle", "@eaDir", "content", "meta", ".scriptorium", "Backups", "backups", "lost+found"}


def pid_for(rel: str) -> str:
    return base64.urlsafe_b64encode(rel.encode()).decode().rstrip("=") or "root"


def rel_for(pid: str) -> str:
    if pid == "root":
        return ""
    return base64.urlsafe_b64decode(pid + "=" * (-len(pid) % 4)).decode()


def project_name(nwx_path: str) -> str:
    try:
        with open(nwx_path, encoding="utf-8") as fh:
            head = fh.read(4000)
        m = re.search(r"<name>(.*?)</name>", head, re.S)
        if m:
            return m.group(1).strip()
    except OSError:
        pass
    return os.path.basename(os.path.dirname(nwx_path))


_cache = {"t": 0.0, "root": None, "list": []}


def discover(root: str, max_depth: int = 3, ttl: float = 5.0) -> list[dict]:
    """Every folder under root (up to max_depth deep) that holds a novelWriter project."""
    now = time.monotonic()
    if _cache["root"] == root and now - _cache["t"] < ttl:
        return _cache["list"]
    found = []
    if os.path.isdir(root):
        base_depth = root.rstrip("/").count("/")
        for cur, dirs, files in os.walk(root):
            depth = cur.rstrip("/").count("/") - base_depth
            dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
            if "nwProject.nwx" in files:
                rel = os.path.relpath(cur, root)
                rel = "" if rel == "." else rel
                found.append({"id": pid_for(rel), "rel": rel, "path": cur,
                              "name": project_name(os.path.join(cur, "nwProject.nwx")),
                              "modified": os.path.getmtime(os.path.join(cur, "nwProject.nwx"))})
                dirs[:] = []  # don't look for projects inside a project
            if depth >= max_depth:
                dirs[:] = []
    found.sort(key=lambda p: p["name"].lower())
    _cache.update(t=now, root=root, list=found)
    return found


def forget():
    _cache["t"] = 0.0


def _h() -> str:
    return secrets.token_hex(7)[:13]


def create(root: str, name: str, author: str = "", target: int = 0) -> str:
    """Create an empty novelWriter project in root/<name>. Returns its folder."""
    safe = re.sub(r'[\\/:*?"<>|]+', "", name).strip().strip(".") or "Untitled"
    path = os.path.join(root, safe)
    if os.path.exists(os.path.join(path, "nwProject.nwx")):
        raise FileExistsError(f"There's already a project called {safe}")
    os.makedirs(os.path.join(path, "content"), exist_ok=True)
    os.makedirs(os.path.join(path, "meta"), exist_ok=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    st, im = "s000001", "i000001"
    roots = [("NOVEL", "Novel"), ("PLOT", "Plot"), ("CHARACTER", "Characters"), ("WORLD", "Locations"),
             ("TIMELINE", "Timeline"), ("ARCHIVE", "Archive"), ("TRASH", "Trash")]
    handles = {cls: _h() for cls, _ in roots}
    title_h, ch_h = _h(), _h()
    items = []
    for i, (cls, label) in enumerate(roots):
        h = handles[cls]
        items.append(f'    <item handle="{h}" parent="None" root="{h}" order="{i}" type="ROOT" class="{cls}">\n'
                     f'      <meta expanded="{"yes" if cls == "NOVEL" else "no"}" />\n'
                     f'      <name status="{st}" import="{im}">{label}</name>\n    </item>')
    nv = handles["NOVEL"]
    docs = {
        title_h: ("Title Page", f"#! {escape(name)}\n\n>> **By {escape(author or 'Author Name')}** <<\n\n>> Word Count: [field:textWords] <<\n", "H1"),
        ch_h: ("Chapter One", "## Chapter One\n\n%Synopsis: \n\n", "H2"),
    }
    for i, (h, (label, _, head)) in enumerate(docs.items()):
        items.append(f'    <item handle="{h}" parent="{nv}" root="{nv}" order="{i}" type="FILE" class="NOVEL" layout="DOCUMENT">\n'
                     f'      <meta expanded="no" heading="{head}" charCount="0" wordCount="0" paraCount="0" cursorPos="0" />\n'
                     f'      <name status="{st}" import="{im}" active="yes">{escape(label)}</name>\n    </item>')
    nwx = f"""<?xml version='1.0' encoding='utf-8'?>
<novelWriterXML appVersion="26.2.3" hexVersion="0x260203f0" fileVersion="1.6" fileRevision="0" timeStamp="{now}">
  <project id="{uuid.uuid4()}" saveCount="0" autoCount="0" editTime="0">
    <name>{escape(name)}</name>
    <author>{escape(author)}</author>
  </project>
  <settings>
    <doBackup>yes</doBackup>
    <language>en_GB</language>
    <spellChecking auto="no">en_GB</spellChecking>
    <projectTarget date="None" last="0" mode="words">{int(target or 0)}</projectTarget>
    <dailyTarget auto="no" last="0" date="None">0</dailyTarget>
    <targetSkipRoots />
    <lastHandle>
      <entry key="editor">{ch_h}</entry>
      <entry key="viewer">None</entry>
      <entry key="novel">{nv}</entry>
      <entry key="outline">None</entry>
    </lastHandle>
    <autoReplace />
    <status>
      <entry key="{st}" count="2" color="faded" shape="STAR">New</entry>
      <entry key="s000002" count="0" color="red" shape="TRIANGLE">Note</entry>
      <entry key="s000003" count="0" color="yellow" shape="CIRCLE_T">Draft</entry>
      <entry key="s000004" count="0" color="green" shape="STAR">Finished</entry>
    </status>
    <importance>
      <entry key="{im}" count="0" color="purple" shape="SQUARE">New</entry>
      <entry key="i000002" count="0" color="purple" shape="BLOCK_2">Minor</entry>
      <entry key="i000003" count="0" color="purple" shape="BLOCK_3">Major</entry>
      <entry key="i000004" count="0" color="purple" shape="BLOCK_4">Main</entry>
    </importance>
  </settings>
  <content items="{len(items)}" novelWords="0" notesWords="0" novelChars="0" notesChars="0">
{chr(10).join(items)}
  </content>
</novelWriterXML>
"""
    import hashlib
    for h, (label, body, _) in docs.items():
        hdr = (f'+++\nname = "{label}"\nparent = "{nv}"\nhandle = "{h}"\nclass = "NOVEL"\nlayout = "DOCUMENT"\n'
               f'textHash = "{hashlib.sha1(body.encode()).hexdigest()}"\ncreatedDate = "{now}"\nupdatedDate = "{now}"\n+++\n')
        with open(os.path.join(path, "content", f"{h}.md"), "w", encoding="utf-8") as fh:
            fh.write(hdr + body)
    with open(os.path.join(path, "nwProject.nwx"), "w", encoding="utf-8") as fh:
        fh.write(nwx)
    forget()
    return path
