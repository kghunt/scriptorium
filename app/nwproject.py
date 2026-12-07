"""Read and write novelWriter projects (file format 1.5/1.6).

The web app works directly on the same files the novelWriter desktop app
uses, so both can be used on one project (just not at the same moment).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, date

ROOT_CLASSES = ["NOVEL", "PLOT", "CHARACTER", "WORLD", "TIMELINE", "OBJECT",
                "ENTITY", "CUSTOM", "ARCHIVE", "TRASH"]
CLASS_LABELS = {"NOVEL": "Novel", "PLOT": "Plot", "CHARACTER": "Characters",
                "WORLD": "Locations", "TIMELINE": "Timeline", "OBJECT": "Objects",
                "ENTITY": "Organisations", "CUSTOM": "Custom",
                "ARCHIVE": "Archive", "TRASH": "Trash"}
# keyword -> root class it points at
KEYWORDS = {"@pov": "CHARACTER", "@focus": "CHARACTER", "@char": "CHARACTER",
            "@plot": "PLOT", "@time": "TIMELINE", "@location": "WORLD",
            "@object": "OBJECT", "@entity": "ENTITY", "@custom": "CUSTOM",
            "@story": "PLOT", "@mention": None}
SIDE_FILE = "scriptorium.json"  # our extra data, kept in the project's meta folder

_RE_WHEN = re.compile(r"^%\s*story\.when\s*:\s*(.*)$", re.I)
_RE_TARGET = re.compile(r"^%\s*target\s*:\s*\D*?([\d,]+)", re.I)
_RE_TODO = re.compile(r"^%\s*todo\s*:?\s*(.*)$", re.I)
_RE_SYN = re.compile(r"^%\s*(synopsis|short)\s*:\s*(.*)$", re.I)


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def atomic_write(path: str, data: str) -> None:
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp_", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def count_text(body: str) -> dict:
    """Approximate novelWriter's counts: comments, keywords and markup are ignored."""
    words = chars = paras = 0
    in_para = False
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("%") or line.startswith("@"):
            if in_para and not line:
                in_para = False
            continue
        line = re.sub(r"^#+!?\s*", "", line)
        line = re.sub(r"\[[^\]]*:[^\]]*\]|\[br\]|\[vspace[^\]]*\]", " ", line)
        line = re.sub(r"[*_~=]{1,2}|<<|>>", "", line)
        tokens = [t for t in re.split(r"\s+|—|–", line) if re.search(r"\w", t)]
        words += len(tokens)
        chars += len(line)
        if not in_para:
            paras += 1
            in_para = True
    return {"words": words, "chars": chars, "paras": paras}


class ReadOnlyError(Exception):
    pass


class Project:
    def __init__(self, path: str):
        self.path = path
        self.nwx_path = os.path.join(path, "nwProject.nwx")
        self.content_dir = os.path.join(path, "content")
        self.meta_dir = os.path.join(path, "meta")
        self.lock = threading.RLock()
        self._tree = None
        self._nwx_mtime = None
        self._index_cache = None
        if not os.path.isfile(self.nwx_path):
            raise FileNotFoundError(f"No novelWriter project found at {path}")

    # ---------------------------------------------------------------- state
    @property
    def desktop_open(self) -> bool:
        return os.path.exists(os.path.join(self.path, "nwProject.lock"))

    def _check_writable(self):
        if self.desktop_open:
            raise ReadOnlyError(
                "The project is open in the novelWriter desktop app. "
                "Close it there to edit here.")

    def _load(self):
        mtime = os.path.getmtime(self.nwx_path)
        if self._tree is None or mtime != self._nwx_mtime:
            self._tree = ET.parse(self.nwx_path)
            self._nwx_mtime = mtime
            self._index_cache = None
        return self._tree.getroot()

    def _save_nwx(self):
        root = self._tree.getroot()
        root.set("timeStamp", now_str())
        proj = root.find("project")
        if proj is not None:
            proj.set("saveCount", str(int(proj.get("saveCount", "0")) + 1))
        # totals
        nw = nn = nc = ncc = 0
        for it in root.find("content").findall("item"):
            if it.get("type") != "FILE":
                continue
            m = it.find("meta")
            w = int(m.get("wordCount", "0")) if m is not None else 0
            c = int(m.get("charCount", "0")) if m is not None else 0
            if it.get("layout") == "DOCUMENT" and self._root_class(it) == "NOVEL":
                nw += w; nc += c
            else:
                nn += w; ncc += c
        cont = root.find("content")
        self._sort_items(cont)
        cont.set("items", str(len(cont.findall("item"))))
        cont.set("novelWords", str(nw)); cont.set("notesWords", str(nn))
        cont.set("novelChars", str(nc)); cont.set("notesChars", str(ncc))
        ET.indent(self._tree, space="  ")
        xml = ET.tostring(root, encoding="unicode")
        atomic_write(self.nwx_path, "<?xml version='1.0' encoding='utf-8'?>\n" + xml + "\n")
        self._nwx_mtime = os.path.getmtime(self.nwx_path)
        self._index_cache = None
        self._write_toc()
        # Make the desktop app rebuild its own index next time it opens the project.
        try:
            os.remove(os.path.join(self.meta_dir, "index.json"))
        except FileNotFoundError:
            pass

    def _write_toc(self):
        lines = ["", "Table of Contents", "=================", "",
                 "File Name                 Class      Layout    Document Label",
                 "-------------------------------------------------------------"]
        for it in self._items():
            if it.get("type") == "FILE":
                lines.append(f"content/{it.get('handle')}.md  {it.get('class'):<10} "
                             f"{it.get('layout'):<9} {it.find('name').text or ''}")
        atomic_write(os.path.join(self.path, "ToC.txt"), "\n".join(lines) + "\n")

    # ---------------------------------------------------------------- items
    def _items(self):
        return self._load().find("content").findall("item")

    def _item(self, handle):
        for it in self._items():
            if it.get("handle") == handle:
                return it
        raise KeyError(handle)

    @staticmethod
    def _sort_items(cont):
        """Write items parents-first, each folder's children in order. novelWriter builds its
        tree from this sequence (it doesn't sort by the order attribute), so moves only show
        up there if the file itself is in tree order."""
        items = cont.findall("item")
        kids = {}
        for it in items:
            p = it.get("parent")
            kids.setdefault(None if p in (None, "None") else p, []).append(it)
        for lst in kids.values():
            lst.sort(key=lambda i: int(i.get("order", "0") or 0))
        out, seen = [], set()

        def walk(parent):
            for n, it in enumerate(kids.get(parent, [])):
                if id(it) in seen:
                    continue
                seen.add(id(it)); it.set("order", str(n)); out.append(it)
                walk(it.get("handle"))
        walk(None)
        out += [it for it in items if id(it) not in seen]       # anything orphaned stays, at the end
        for it in items:
            cont.remove(it)
        for it in out:
            cont.append(it)

    def _root_class(self, it):
        r = it.get("root")
        for x in self._tree.getroot().find("content").findall("item"):
            if x.get("handle") == r:
                return x.get("class")
        return it.get("class")

    def _item_dict(self, it):
        m = it.find("meta")
        n = it.find("name")
        return {
            "handle": it.get("handle"), "parent": None if it.get("parent") == "None" else it.get("parent"),
            "root": it.get("root"), "order": int(it.get("order", "0")), "type": it.get("type"),
            "class": it.get("class"), "layout": it.get("layout"),
            "name": n.text if n is not None else "",
            "active": (n.get("active") == "yes") if n is not None else True,
            "status": n.get("status") if n is not None else None,
            "importance": n.get("import") if n is not None else None,
            "words": int(m.get("wordCount", "0")) if m is not None and m.get("wordCount") else 0,
            "expanded": (m.get("expanded") == "yes") if m is not None else False,
        }

    def write_problem(self) -> str | None:
        """None if the app can write to the project, otherwise what's wrong."""
        for d in (self.path, self.content_dir, self.meta_dir):
            try:
                os.makedirs(d, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp_check_")
                os.close(fd)
                os.unlink(tmp)
            except OSError as e:
                uid = os.getuid() if hasattr(os, "getuid") else "?"
                return (f"Scriptorium can't save to {d} ({e.strerror}). It runs as user {uid}: set PUID and PGID "
                        "in docker-compose.yml to the owner of the project folder, then restart.")
        return None

    def info(self) -> dict:
        with self.lock:
            root = self._load()
            proj = root.find("project")
            s = root.find("settings")
            pt = s.find("projectTarget") if s is not None else None
            dt = s.find("dailyTarget") if s is not None else None
            return {
                "name": (proj.findtext("name") or "Untitled"),
                "author": (proj.findtext("author") or ""),
                "projectTarget": int(pt.text or 0) if pt is not None and (pt.text or "0").isdigit() else 0,
                "dailyTarget": int(dt.text or 0) if dt is not None and (dt.text or "0").isdigit() else 0,
                "readOnly": self.desktop_open,
                "writeProblem": self.write_problem(),
            }

    def tree(self) -> list:
        with self.lock:
            items = [self._item_dict(i) for i in self._items()]
        by_parent = {}
        for d in items:
            by_parent.setdefault(d["parent"], []).append(d)
        for lst in by_parent.values():
            lst.sort(key=lambda d: d["order"])

        def build(d):
            d = dict(d)
            d["children"] = [build(c) for c in by_parent.get(d["handle"], [])]
            return d
        return [build(r) for r in by_parent.get(None, [])]

    def ordered_files(self, root_class=None) -> list:
        """Files in tree order, optionally only under roots of one class."""
        out = []

        def walk(nodes, rc):
            for n in nodes:
                cls = rc or n["class"]
                if n["type"] == "FILE":
                    out.append((cls, n))
                walk(n["children"], cls)
        for r in self.tree():
            if root_class is None or r["class"] == root_class:
                walk(r["children"], r["class"])
        return out

    # ---------------------------------------------------------------- docs
    def _doc_path(self, handle):
        if not re.fullmatch(r"[0-9a-f]{13}", handle):
            raise KeyError(handle)
        return os.path.join(self.content_dir, f"{handle}.md")

    def read_doc(self, handle) -> tuple[dict, str]:
        p = self._doc_path(handle)
        if not os.path.exists(p):
            return {}, ""
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        meta = {}
        if text.startswith("+++\n"):
            _, hdr, body = text.split("+++\n", 2)
            for line in hdr.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    meta[k.strip()] = v.strip().strip('"')
        else:
            body = text
        return meta, body

    def write_doc(self, handle, body: str) -> dict:
        with self.lock:
            self._check_writable()
            it = self._item(handle)
            self.record_progress()  # sets today's starting count before this edit
            meta, old = self.read_doc(handle)
            if not body.endswith("\n"):
                body += "\n"
            header = {
                "name": it.find("name").text or "",
                "parent": it.get("parent"), "handle": handle,
                "class": it.get("class"), "layout": it.get("layout") or "NOTE",
                "textHash": hashlib.sha1(body.encode("utf-8")).hexdigest(),
                "createdDate": meta.get("createdDate", now_str()),
                "updatedDate": now_str(),
            }
            hdr = "+++\n" + "".join(f'{k} = "{v}"\n' for k, v in header.items()) + "+++\n"
            atomic_write(self._doc_path(handle), hdr + body)
            counts = count_text(body)
            m = it.find("meta")
            if m is None:
                m = ET.SubElement(it, "meta")
            m.set("charCount", str(counts["chars"]))
            m.set("wordCount", str(counts["words"]))
            m.set("paraCount", str(counts["paras"]))
            heading = re.search(r"^(#{1,4})", body, re.M)
            m.set("heading", f"H{len(heading.group(1))}" if heading else "H0")
            self._save_nwx()
            self.record_progress()
            return counts

    # ---------------------------------------------------------------- tree edits
    def _new_handle(self):
        existing = {i.get("handle") for i in self._items()}
        while True:
            h = secrets.token_hex(7)[:13]
            if h not in existing:
                return h

    def _children(self, parent):
        return sorted([i for i in self._items() if i.get("parent") == parent],
                      key=lambda i: int(i.get("order", "0")))

    def _renumber(self, parent):
        for n, c in enumerate(self._children(parent)):
            c.set("order", str(n))

    def _status_keys(self):
        s = self._load().find("settings")
        st = s.find("status").find("entry").get("key") if s.find("status") is not None else "s000000"
        im = s.find("importance").find("entry").get("key") if s.find("importance") is not None else "i000000"
        return st, im

    def create(self, parent, name, kind="FILE", layout=None, body=None) -> str:
        with self.lock:
            self._check_writable()
            p = self._item(parent)
            root_handle = p.get("root")
            cls = self._item(root_handle).get("class")
            h = self._new_handle()
            order = len(self._children(parent))
            attrs = {"handle": h, "parent": parent, "root": root_handle, "order": str(order),
                     "type": kind, "class": cls}
            if kind == "FILE":
                layout = layout or ("DOCUMENT" if cls in ("NOVEL", "ARCHIVE") else "NOTE")
                attrs["layout"] = layout
            el = ET.SubElement(self._load().find("content"), "item", attrs)
            st, im = self._status_keys()
            if kind == "FILE":
                ET.SubElement(el, "meta", {"expanded": "no", "heading": "H0", "charCount": "0",
                                           "wordCount": "0", "paraCount": "0", "cursorPos": "0"})
            else:
                ET.SubElement(el, "meta", {"expanded": "yes"})
            n = ET.SubElement(el, "name", {"status": st, "import": im})
            if kind == "FILE":
                n.set("active", "yes")
            n.text = name
            self._save_nwx()
            if kind == "FILE":
                if body is None:
                    if layout == "DOCUMENT":
                        body = f"## {name}\n\n%Synopsis: \n\n"
                    else:
                        body = f"# {name}\n\n"
                self.write_doc(h, body)
            return h

    def project_uuid(self) -> str:
        with self.lock:
            proj = self._load().find("project")
            return (proj.get("id") if proj is not None else None) or "00000000-0000-4000-8000-000000000000"

    def language(self) -> str:
        with self.lock:
            s = self._load().find("settings")
            lang = (s.findtext("language") if s is not None else "") or "en"
            return lang.replace("_", "-") if lang != "None" else "en"

    # ---------------------------------------------------------------- labels
    def labels(self) -> dict:
        """novelWriter's status (manuscript) and importance (notes) labels."""
        with self.lock:
            s = self._load().find("settings")
            out = {}
            for kind in ("status", "importance"):
                el = s.find(kind) if s is not None else None
                out[kind] = [{"key": e.get("key"), "name": e.text or "", "color": e.get("color") or "faded",
                              "shape": e.get("shape") or "CIRCLE"} for e in (el.findall("entry") if el is not None else [])]
            return out

    def set_labels(self, kind: str, entries: list[dict]):
        """Replace the list of labels. Items using a removed label move to the first one."""
        if kind not in ("status", "importance"):
            raise ValueError("kind must be status or importance")
        with self.lock:
            self._check_writable()
            s = self._load().find("settings")
            el = s.find(kind)
            if el is None:
                el = ET.SubElement(s, kind)
            old = {e.get("key"): e for e in el.findall("entry")}
            for e in list(el):
                el.remove(e)
            keep = []
            prefix = "s" if kind == "status" else "i"
            for x in entries:
                name = (x.get("name") or "").strip()
                if not name:
                    continue
                key = x.get("key") if x.get("key") in old else prefix + secrets.token_hex(3)
                prev = old.get(key)
                e = ET.SubElement(el, "entry", {
                    "key": key, "count": prev.get("count", "0") if prev is not None else "0",
                    "color": x.get("color") or (prev.get("color") if prev is not None else "faded"),
                    "shape": x.get("shape") or (prev.get("shape") if prev is not None else "CIRCLE")})
                e.text = name
                keep.append(key)
            if not keep:
                raise ValueError("Keep at least one label")
            attr = "status" if kind == "status" else "import"
            for it in self._items():
                n = it.find("name")
                if n is not None and n.get(attr) not in keep:
                    n.set(attr, keep[0])
            self._save_nwx()

    def set_status(self, handle, key):
        """Manuscript items use a status label, notes an importance label (as in novelWriter)."""
        with self.lock:
            self._check_writable()
            it = self._item(handle)
            kind = "status" if self._root_class(it) == "NOVEL" else "importance"
            keys = [x["key"] for x in self.labels()[kind]]
            if key not in keys:
                raise ValueError("Unknown label")
            it.find("name").set("status" if kind == "status" else "import", key)
            self._save_nwx()

    # ---------------------------------------------------------------- placing
    def place(self, handle, parent, index: int):
        """Put an item at position `index` among `parent`'s children (drag and drop)."""
        with self.lock:
            self._check_writable()
            it = self._item(handle)
            if it.get("type") == "ROOT":
                raise ValueError("Root folders can't be moved")
            p = self._item(parent)
            cur = p
            while cur is not None:
                if cur.get("handle") == handle:
                    raise ValueError("Can't move a folder into itself")
                ph = cur.get("parent")
                cur = self._item(ph) if ph and ph != "None" else None
            old_parent = it.get("parent")
            sibs = [c for c in self._children(parent) if c is not it]
            index = max(0, min(int(index), len(sibs)))
            sibs.insert(index, it)
            it.set("parent", parent)
            self._reroot(it, p.get("root"))
            for n, c in enumerate(sibs):
                c.set("order", str(n))
            if old_parent != parent:
                self._renumber(old_parent)
            self._save_nwx()

    def position(self, handle) -> tuple[str, int]:
        it = self._item(handle)
        sibs = self._children(it.get("parent"))
        return it.get("parent"), sibs.index(it)

    # ---------------------------------------------------------------- editing lines
    def set_meta_line(self, handle, pattern: str, line: str | None):
        """Replace the first line matching `pattern` with `line` (None removes it), or add
        it after the heading, synopsis and @ lines at the top of the document."""
        _, body = self.read_doc(handle)
        lines = body.split("\n")
        rx = re.compile(pattern, re.I)
        for i, l in enumerate(lines):
            if rx.match(l.strip()):
                if line is None:
                    del lines[i]
                    if i < len(lines) and not lines[i].strip() and (i == 0 or not lines[i - 1].strip()):
                        del lines[i]
                else:
                    lines[i] = line
                return self.write_doc(handle, "\n".join(lines))
        if line is None:
            return None
        at, heading = 0, False
        for i, l in enumerate(lines[:40]):
            t = l.strip()
            if t.startswith("#"):
                if heading:
                    break                       # a scene heading: the top of the document has ended
                heading = True; at = i + 1
            elif t.startswith("@") or re.match(r"^%\s*(synopsis|short|story\.|target)", t, re.I):
                at = i + 1
            elif t:
                break
        new = [line]
        prev = lines[at - 1].strip() if at else ""
        if prev and not prev.startswith(("@", "%")):
            new.insert(0, "")                                   # blank line after a heading
        nxt = lines[at].strip() if at < len(lines) else ""
        if nxt and not nxt.startswith(("@", "%")):
            new.append("")                                      # and before the story text
        lines[at:at] = new
        return self.write_doc(handle, "\n".join(lines))

    def toggle_ref(self, handle, keyword: str, tag: str, on: bool) -> bool:
        """Add or remove `tag` from a document's `@keyword:` line."""
        _, body = self.read_doc(handle)
        lines = body.split("\n")
        kw = keyword.lower()
        for i, l in enumerate(lines):
            m = re.match(r"^(@\w+)\s*:(.*)$", l.strip())
            if m and m.group(1).lower() == kw:
                vals = [v.strip() for v in m.group(2).split(",") if v.strip()]
                names = [v.split("|")[0].strip().lower() for v in vals]
                if on and tag.lower() not in names:
                    vals.append(tag)
                elif not on:
                    vals = [v for v, n in zip(vals, names) if n != tag.lower()]
                if vals:
                    lines[i] = f"{m.group(1)}: {', '.join(vals)}"
                else:
                    del lines[i]
                self.write_doc(handle, "\n".join(lines))
                return True
        if not on:
            return False
        at = None
        for i, l in enumerate(lines[:60]):
            if l.strip().startswith("@"):
                at = i + 1
        if at is None:
            for i, l in enumerate(lines[:10]):
                t = l.strip()
                if t.startswith("#") or re.match(r"^%\s*(synopsis|short)", t, re.I):
                    at = i + 1
            lines[at or 0:at or 0] = ["", f"{keyword}: {tag}"] if at else [f"{keyword}: {tag}", ""]
        else:
            lines.insert(at, f"{keyword}: {tag}")
        self.write_doc(handle, "\n".join(lines))
        return True

    def rename(self, handle, name):
        with self.lock:
            self._check_writable()
            it = self._item(handle)
            it.find("name").text = name
            self._save_nwx()
            if it.get("type") == "FILE":
                _, body = self.read_doc(handle)
                self.write_doc(handle, body)

    def move(self, handle, parent=None, direction=None):
        with self.lock:
            self._check_writable()
            it = self._item(handle)
            if it.get("type") == "ROOT":
                raise ValueError("Root folders can't be moved")
            if parent and parent != it.get("parent"):
                # don't move into itself
                p = self._item(parent)
                cur = p
                while cur is not None:
                    if cur.get("handle") == handle:
                        raise ValueError("Can't move an item into itself")
                    ph = cur.get("parent")
                    cur = self._item(ph) if ph and ph != "None" else None
                old_parent = it.get("parent")
                it.set("parent", parent)
                it.set("order", str(len(self._children(parent)) + 1000))
                new_root = p.get("root")
                self._reroot(it, new_root)
                self._renumber(old_parent)
                self._renumber(parent)
            if direction in ("up", "down"):
                sibs = self._children(it.get("parent"))
                i = sibs.index(it)
                j = i - 1 if direction == "up" else i + 1
                if 0 <= j < len(sibs):
                    sibs[i], sibs[j] = sibs[j], sibs[i]
                    for n, c in enumerate(sibs):
                        c.set("order", str(n))
            self._save_nwx()

    def _reroot(self, it, new_root):
        it.set("root", new_root)
        for c in self._children(it.get("handle")):
            self._reroot(c, new_root)

    def trash(self, handle):
        trash = next((i for i in self._items() if i.get("type") == "ROOT" and i.get("class") == "TRASH"), None)
        if trash is None:
            raise ValueError("Project has no Trash folder")
        self.move(handle, parent=trash.get("handle"))

    def set_targets(self, project_target=None, daily_target=None):
        with self.lock:
            self._check_writable()
            s = self._load().find("settings")
            if project_target is not None:
                pt = s.find("projectTarget")
                if pt is None:
                    pt = ET.SubElement(s, "projectTarget", {"date": "None", "last": "0", "mode": "words"})
                pt.text = str(int(project_target))
            if daily_target is not None:
                dt = s.find("dailyTarget")
                if dt is None:
                    dt = ET.SubElement(s, "dailyTarget", {"auto": "no", "last": "0", "date": "None"})
                dt.text = str(int(daily_target))
            self._save_nwx()

    # ---------------------------------------------------------------- index
    def index(self) -> dict:
        """Parse every document: headings, synopsis, tags, references, todos, targets."""
        with self.lock:
            self._load()
            if self._index_cache is not None:
                return self._index_cache
            files = self.ordered_files()
            docs, tags = {}, {}
            for cls, n in files:
                if cls == "TRASH":
                    continue
                _, body = self.read_doc(n["handle"])
                d = {"handle": n["handle"], "name": n["name"], "class": cls,
                     "layout": n["layout"], "words": count_text(body)["words"], "title": n["name"],
                     "level": None, "synopsis": "", "refs": {}, "tags": [], "todos": [],
                     "target": None, "when": "", "status": n.get("status"), "importance": n.get("importance")}
                for ln, raw in enumerate(body.splitlines()):
                    line = raw.strip()
                    if line.startswith("#") and d["level"] is None:
                        mh = re.match(r"^(#{1,4})!?\s*(.*)$", line)
                        d["level"] = 0 if line.startswith("#!") else len(mh.group(1))
                        d["title"] = mh.group(2).strip() or n["name"]
                    elif line.startswith("@"):
                        k, _, v = line.partition(":")
                        k = k.strip().lower()
                        vals = [x.strip() for x in v.split(",") if x.strip()]
                        if k == "@tag" and vals:
                            tag = vals[0].split("|")[0].strip()
                            d["tags"].append(tag)
                            tags[tag.lower()] = {"tag": tag, "handle": n["handle"], "name": n["name"], "class": cls}
                        elif k in KEYWORDS:
                            d["refs"].setdefault(k, []).extend(vals)
                    elif line.startswith("%"):
                        if (m := _RE_SYN.match(line)) and not d["synopsis"]:
                            d["synopsis"] = m.group(2).strip()
                        elif m := _RE_TODO.match(line):
                            d["todos"].append({"text": m.group(1).strip(), "line": ln + 1})
                        elif m := _RE_TARGET.match(line):
                            d["target"] = int(m.group(1).replace(",", ""))
                        elif (m := _RE_WHEN.match(line)) and not d["when"]:
                            d["when"] = m.group(1).strip()
                docs[n["handle"]] = d
            # back-references: which documents mention each tag
            used = {}
            for d in docs.values():
                for k, vals in d["refs"].items():
                    for v in vals:
                        used.setdefault(v.lower(), []).append({"handle": d["handle"], "name": d["name"], "keyword": k})
            for t in tags.values():
                t["usedIn"] = used.get(t["tag"].lower(), [])
            self._index_cache = {"docs": docs, "tags": tags,
                                 "order": [n["handle"] for c, n in files if c != "TRASH"]}
            return self._index_cache

    def novel_words(self) -> int:
        idx = self.index()
        return sum(d["words"] for d in idx["docs"].values()
                   if d["class"] == "NOVEL" and d["layout"] == "DOCUMENT")

    # ---------------------------------------------------------------- side data
    def _side_path(self):
        os.makedirs(self.meta_dir, exist_ok=True)
        return os.path.join(self.meta_dir, SIDE_FILE)

    def side(self) -> dict:
        p = self._side_path()
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    return json.load(fh)
            except (OSError, ValueError):
                pass
        return {"todos": [], "history": {}, "deadline": None}

    def save_side(self, data: dict):
        with self.lock:
            atomic_write(self._side_path(), json.dumps(data, indent=2))

    def record_progress(self, exclude: int = 0):
        """Today's word count is end - start - excluded. `exclude` is for words that arrived
        without being written today: pasted or imported text."""
        with self.lock:
            data = self.side()
            total = self.novel_words()
            today = date.today().isoformat()
            h = data.setdefault("history", {})
            if today not in h:
                prev = [v["end"] for k, v in sorted(h.items()) if k < today]
                h[today] = {"start": prev[-1] if prev else total, "end": total}
            h[today]["end"] = total
            if exclude > 0:
                h[today]["excluded"] = h[today].get("excluded", 0) + exclude
                if data.get("activeSprint"):
                    data["activeSprint"]["pasted"] = data["activeSprint"].get("pasted", 0) + exclude
            self.save_side(data)
