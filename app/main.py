"""Scriptorium: a web front end for novelWriter projects."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from datetime import date, datetime, timedelta

import gamify
import threading
import time
from push import Push

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backup import Backups
from nwproject import CLASS_LABELS, Project, ReadOnlyError

from contextvars import ContextVar

import projects as projlib
import export as exporter
import importer
import json
import secrets
from nwproject import atomic_write, count_text

# One top-level folder holds all your projects. (PROJECT_DIR is still accepted for older setups.)
PROJECTS_DIR = os.environ.get("PROJECTS_DIR", "/projects")
if not os.path.isdir(PROJECTS_DIR) and os.path.isdir(os.environ.get("PROJECT_DIR", "/project")):
    PROJECTS_DIR = os.environ.get("PROJECT_DIR", "/project")
BACKUP_DIR = os.environ.get("BACKUP_DIR", "/backups")
PASSWORD = os.environ.get("APP_PASSWORD", "")
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(PROJECTS_DIR, ".scriptorium")  # app-wide data: push keys and devices

CURRENT: ContextVar[str | None] = ContextVar("project", default=None)
_projects: dict[str, Project] = {}
_backups: dict[str, Backups] = {}


def project_list() -> list[dict]:
    return projlib.discover(PROJECTS_DIR)


def current_meta() -> dict:
    """The project this request is about (from the X-Project header or ?p=), or the first one."""
    lst = project_list()
    if not lst:
        # 404, not 503: this is a normal first-run state, not the server being down
        raise HTTPException(404, f"No novelWriter projects found in {PROJECTS_DIR}. Create one on the "
                                 "Projects page, or check the folder in docker-compose.yml.")
    pid = CURRENT.get()
    for p in lst:
        if p["id"] == pid:
            return p
    return lst[0]


def P() -> Project:
    meta = current_meta()
    pr = _projects.get(meta["id"])
    if pr is None or pr.path != meta["path"]:
        pr = _projects[meta["id"]] = Project(meta["path"])
    return pr


def PID() -> str:
    return current_meta()["id"]


def B() -> Backups:
    meta = current_meta()
    b = _backups.get(meta["id"])
    if b is None:
        name = re.sub(r"[^\w.-]+", "_", meta["rel"] or meta["name"]).strip("_") or "project"
        remote = os.environ.get("RCLONE_REMOTE")
        b = _backups[meta["id"]] = Backups(meta["path"], os.path.join(BACKUP_DIR, name),
                                          (remote.rstrip("/") + "/" + name) if remote else None,
                                          keep=int(os.environ.get("BACKUP_KEEP", "30")),
                                          at=os.environ.get("BACKUP_TIME", "02:00"))
        b.on_fail = lambda msg, pid=meta["id"]: _in_project(pid, lambda: notify("Backup failed", msg[:180], "backupFailed", "#settings"))
    return b


def _in_project(pid: str, fn):
    tok = CURRENT.set(pid)
    try:
        return fn()
    finally:
        CURRENT.reset(tok)


def _backup_loop():
    done_for = None
    while True:
        now = datetime.now()
        if now.strftime("%H:%M") == os.environ.get("BACKUP_TIME", "02:00") and done_for != now.date():
            done_for = now.date()
            for meta in project_list():
                try:
                    _in_project(meta["id"], lambda: B().run())
                except Exception:  # noqa: BLE001
                    pass
        time.sleep(20)


threading.Thread(target=_backup_loop, daemon=True).start()
PUSH = Push(DATA_DIR)


def project_settings() -> dict:
    s = P().side().get("settings", {})
    return {"gamify": s.get("gamify", True), "notify": s.get("notify", True)}


def notify_settings() -> dict:
    from push import DEFAULTS
    return DEFAULTS | P().side().get("notifySettings", {})


def once(key: str) -> bool:
    resets = P().side().get("resets", 0)          # after a reset, achievements can be announced again
    return PUSH.once(f"{PID()}:{resets}:{key}" if resets else f"{PID()}:{key}")


def notify(title: str, body: str, kind: str | None = None, view: str = "") -> dict:
    """Send a notification about the current project, if its settings allow it."""
    ps = project_settings()
    if not ps["notify"]:
        return {"sent": 0, "skipped": "notifications off for this project"}
    if kind and not notify_settings().get(kind, True):
        return {"sent": 0, "skipped": "turned off"}
    if kind in ("goalReached", "achievements", "levelUp") and not ps["gamify"]:
        return {"sent": 0, "skipped": "gamification off"}
    if len(project_list()) > 1:
        title = f"{current_meta()['name']}: {title}"
    return PUSH.send(title, body, url=f"/?p={PID()}{view}")


app = FastAPI(title="Scriptorium", docs_url=None, redoc_url=None)


# ------------------------------------------------------------------ password (optional)
def _token() -> str:
    return hmac.new(PASSWORD.encode(), b"scriptorium", hashlib.sha256).hexdigest()


@app.middleware("http")
async def which_project(request: Request, call_next):
    tok = CURRENT.set(request.headers.get("x-project") or request.query_params.get("p"))
    try:
        return await call_next(request)
    finally:
        CURRENT.reset(tok)


@app.middleware("http")
async def auth(request: Request, call_next):
    if PASSWORD and not request.url.path.startswith("/r/") and request.url.path not in ("/login", "/manifest.webmanifest", "/sw.js") and not request.url.path.startswith("/static/icon") and not request.url.path.startswith("/static/apple") and request.cookies.get("sc_auth") != _token():
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Not logged in"}, status_code=401)
        return RedirectResponse("/login")
    return await call_next(request)


LOGIN_PAGE = """<!doctype html><meta name=viewport content="width=device-width">
<title>Scriptorium</title><body style="font-family:system-ui;display:grid;place-items:center;height:90vh;background:#1d1f23;color:#eee">
<form method=post style="display:grid;gap:10px"><h2>Scriptorium</h2>
<input type=password name=password placeholder=Password autofocus style="padding:8px">
<button style="padding:8px">Log in</button>{msg}</form>"""


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return LOGIN_PAGE.format(msg="")


@app.post("/login")
async def login(request: Request):
    form = (await request.body()).decode()
    pw = dict(p.split("=", 1) for p in form.split("&") if "=" in p).get("password", "")
    from urllib.parse import unquote_plus
    if PASSWORD and hmac.compare_digest(unquote_plus(pw), PASSWORD):
        r = RedirectResponse("/", status_code=303)
        r.set_cookie("sc_auth", _token(), httponly=True, samesite="lax", max_age=60 * 60 * 24 * 90)
        return r
    return HTMLResponse(LOGIN_PAGE.format(msg="<p>Wrong password</p>"), status_code=401)


@app.exception_handler(ReadOnlyError)
async def ro_handler(_, exc):
    return JSONResponse({"detail": str(exc)}, status_code=423)


def folder_problem(path: str) -> str | None:
    """None if the app can write to `path`, otherwise a plain explanation of how to fix it."""
    import tempfile
    try:
        fd, tmp = tempfile.mkstemp(dir=path, prefix=".tmp_check_")
        os.close(fd); os.unlink(tmp)
        return None
    except FileNotFoundError:
        return (f"The folder {path} doesn't exist inside the container. Check the volume for it in "
                "docker-compose.yml points at a folder that exists on the NAS.")
    except OSError:
        pass
    uid, gid = (os.getuid(), os.getgid()) if hasattr(os, "getuid") else ("?", "?")
    try:
        st = os.stat(path)
        owner = f"user {st.st_uid}, group {st.st_gid}, permissions {oct(st.st_mode)[-3:]}"
        fix = (f'Set PUID: "{st.st_uid}" and PGID: "{st.st_gid}" in docker-compose.yml and redeploy, '
               "so Scriptorium runs as the folder's owner.") if st.st_uid != 0 else \
              "The folder belongs to root; restarting the container lets Scriptorium take it over."
    except OSError:
        owner, fix = "unknown", "Check PUID and PGID in docker-compose.yml."
    return (f"Scriptorium can't write to {path}. It runs as user {uid}, group {gid}, but the folder is owned by "
            f"{owner}. {fix}")


@app.exception_handler(PermissionError)
async def perm_handler(_, exc):
    where = getattr(exc, "filename", "") or PROJECTS_DIR
    folder = where if os.path.isdir(where) else os.path.dirname(where)
    msg = folder_problem(folder) or folder_problem(PROJECTS_DIR)
    return JSONResponse({"detail": msg or f"Permission denied writing {where}. Check PUID/PGID in docker-compose.yml "
                         "match the owner of your projects folder."}, status_code=500)


@app.exception_handler(Exception)
async def any_handler(_, exc):
    return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=500)


@app.exception_handler(KeyError)
async def key_handler(_, exc):
    return JSONResponse({"detail": f"Not found: {exc}"}, status_code=404)


# ------------------------------------------------------------------ project & tree
@app.get("/api/project")
def get_project():
    info = P().info()
    info["tree"] = P().tree()
    info["labels"] = CLASS_LABELS
    info["statusLabels"] = P().labels()
    info["novelWords"] = P().novel_words()
    info["id"] = PID()
    info["settings"] = project_settings()
    return info


class NewItem(BaseModel):
    parent: str
    name: str
    kind: str = "FILE"
    layout: str | None = None


@app.post("/api/items")
def new_item(x: NewItem):
    if x.kind not in ("FILE", "FOLDER"):
        raise HTTPException(400, "kind must be FILE or FOLDER")
    return {"handle": P().create(x.parent, x.name.strip() or "Untitled", x.kind, x.layout)}


class ItemEdit(BaseModel):
    name: str | None = None
    parent: str | None = None
    direction: str | None = None
    index: int | None = None
    status: str | None = None


@app.patch("/api/items/{handle}")
def edit_item(handle: str, x: ItemEdit):
    try:
        if x.name is not None:
            P().rename(handle, x.name.strip() or "Untitled")
        if x.index is not None and x.parent:
            P().place(handle, x.parent, x.index)
        elif x.parent or x.direction:
            P().move(handle, parent=x.parent, direction=x.direction)
        if x.status:
            P().set_status(handle, x.status)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@app.delete("/api/items/{handle}")
def delete_item(handle: str):
    try:
        P().trash(handle)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


# ------------------------------------------------------------------ export
@app.get("/api/export")
def export_manuscript(fmt: str = "docx", docs: str = "", number: int = 1):
    """The manuscript (or the chosen chapters) as one Word, PDF, Markdown or text file."""
    if fmt not in exporter.FORMATS:
        raise HTTPException(400, "Format must be docx, pdf, epub, md or txt")
    p = P()
    info = p.info()
    wanted = {h for h in docs.split(",") if h}
    texts, picked = [], 0
    for _cls, n in p.ordered_files("NOVEL"):
        if n.get("layout") != "DOCUMENT" or n.get("active") is False:
            continue
        inc = not wanted or n["handle"] in wanted
        picked += inc
        texts.append((p.read_doc(n["handle"])[1], inc))
    if not picked:
        raise HTTPException(400, "Nothing to export: tick at least one chapter")
    data = exporter.build(fmt, texts, info.get("name") or "Manuscript", info.get("author") or "", bool(number),
                          uid=p.project_uuid(), lang=p.language())
    mime, ext = exporter.FORMATS[fmt]
    name = (info.get("name") or "Manuscript") + ("" if not wanted or picked == len(texts) else " (excerpt)")
    safe = re.sub(r"[^A-Za-z0-9 ._()-]", "", name).strip() or "Manuscript"
    from urllib.parse import quote
    return Response(data, media_type=mime, headers={
        "Content-Disposition": f"attachment; filename=\"{safe}.{ext}\"; filename*=UTF-8''{quote(name)}.{ext}",
        "Cache-Control": "no-store"})


# ------------------------------------------------------------------ search and replace
def _pattern(q: str, case: bool, word: bool):
    if not q:
        raise HTTPException(400, "Type something to search for")
    body = re.escape(q)
    if word:
        body = rf"(?<!\w){body}(?!\w)"
    return re.compile(body, 0 if case else re.IGNORECASE)


def _search_docs(scope: str):
    p = P()
    for cls, n in p.ordered_files():
        if cls in ("TRASH", "ARCHIVE"):
            continue
        if scope == "novel" and cls != "NOVEL":
            continue
        yield cls, n


@app.get("/api/search")
def search(q: str, case: int = 0, word: int = 0, scope: str = "all"):
    """Every match in the project, grouped by document, in tree order."""
    rx = _pattern(q, bool(case), bool(word))
    p = P()
    results, total, LIMIT = [], 0, 2000
    for cls, n in _search_docs(scope):
        body = p.read_doc(n["handle"])[1]
        hits = []
        for ln, line in enumerate(body.split("\n"), 1):
            for m in rx.finditer(line):
                total += 1
                if total > LIMIT:
                    break
                a, b = m.start(), m.end()
                hits.append({"line": ln, "col": a, "len": b - a,
                             "before": line[max(0, a - 50):a], "match": line[a:b],
                             "after": line[b:b + 70], "cut": a > 50})
        if hits:
            results.append({"handle": n["handle"], "name": n["name"], "class": cls,
                            "layout": n.get("layout"), "hits": hits})
    return {"results": results, "total": min(total, LIMIT), "more": total > LIMIT}


class ReplaceBody(BaseModel):
    q: str
    repl: str = ""
    case: bool = False
    word: bool = False
    handles: list[str]


@app.post("/api/replace")
def replace_all(x: ReplaceBody):
    """Replace every match in the chosen documents."""
    rx = _pattern(x.q, x.case, x.word)
    p = P()
    docs = reps = 0
    changed = []
    with p.lock:
        for h in x.handles:
            body = p.read_doc(h)[1]
            new, n = rx.subn(lambda m: x.repl, body)
            if n:
                take_snapshot(h, f"Before replacing “{x.q[:40]}” across the book", auto=True)
                p.write_doc(h, new)
                docs += 1; reps += n
                changed.append({"handle": h, "hash": _hash(new)})
    try:
        _push_events()
    except Exception:
        pass
    return {"docs": docs, "replacements": reps, "changed": changed, "novelWords": p.novel_words()}


class RenameTag(BaseModel):
    old: str
    new: str


_REF = re.compile(r"^(@\w+)(\s*:\s*)(.*)$")


@app.post("/api/rename-tag")
def rename_tag(x: RenameTag):
    """Point every @pov/@char/@plot… reference at a tag's new name."""
    old, new = x.old.strip(), x.new.strip()
    if not old or not new or old.lower() == new.lower() and old == new:
        return {"docs": 0, "refs": 0, "changed": []}
    p = P()
    docs = refs = 0
    changed = []
    with p.lock:
        for _cls, n in p.ordered_files():
            body = p.read_doc(n["handle"])[1]
            out, hit = [], 0
            for line in body.split("\n"):
                m = _REF.match(line)
                if m and m.group(1).lower() != "@tag":
                    vals = m.group(3).split(",")
                    for i, v in enumerate(vals):
                        name, bar, rest = v.strip().partition("|")
                        if name.strip().lower() == old.lower():
                            lead = v[:len(v) - len(v.lstrip())]
                            vals[i] = lead + new + (bar + rest if bar else "")
                            hit += 1
                    line = m.group(1) + m.group(2) + ",".join(vals)
                out.append(line)
            if hit:
                new_body = "\n".join(out)
                take_snapshot(n["handle"], f"Before renaming @{old} to @{new}", auto=True)
                p.write_doc(n["handle"], new_body)
                docs += 1; refs += hit
                changed.append({"handle": n["handle"], "hash": _hash(new_body)})
    return {"docs": docs, "refs": refs, "changed": changed}


# ------------------------------------------------------------------ resetting progress
@app.post("/api/progress/reset")
def reset_progress():
    """Start words-per-day, streaks, XP, levels, achievements and sprint history afresh from now.
    The book itself isn't touched."""
    p = P()
    with p.lock:
        total = p.novel_words()
        chapters = _chapters_done(p)
        data = p.side()
        today = date.today().isoformat()
        data["history"] = {today: {"start": total, "end": total}}
        data["sprints"] = []
        data.pop("activeSprint", None)
        data["seenAchievements"] = []
        data["chapterDates"] = {}
        data["baseline"] = {"words": total, "chapters": chapters, "date": today}
        data["resets"] = data.get("resets", 0) + 1
        p.save_side(data)
    return {"ok": True, "baseline": data["baseline"]}


# ------------------------------------------------------------------ labels, placing, story dates, tags
class LabelList(BaseModel):
    kind: str
    entries: list[dict]


@app.put("/api/labels")
def put_labels(x: LabelList):
    try:
        P().set_labels(x.kind, x.entries)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return P().labels()


class WhenBody(BaseModel):
    when: str = ""


@app.put("/api/docs/{handle}/when")
def set_when(handle: str, x: WhenBody):
    w = re.sub(r"\s+", " ", x.when).strip()
    P().set_meta_line(handle, r"^%\s*story\.when\s*:", f"%Story.When: {w}" if w else None)
    _, body = P().read_doc(handle)
    return {"hash": _hash(body)}


class RefBody(BaseModel):
    keyword: str
    tag: str
    on: bool


@app.post("/api/docs/{handle}/ref")
def toggle_ref(handle: str, x: RefBody):
    if not re.match(r"^@\w+$", x.keyword):
        raise HTTPException(400, "Bad keyword")
    P().toggle_ref(handle, x.keyword, x.tag.strip(), x.on)
    _, body = P().read_doc(handle)
    return {"hash": _hash(body)}


# ------------------------------------------------------------------ snapshots
def _snap_dir(handle: str) -> str:
    if not re.match(r"^[0-9a-f]{13}$", handle):
        raise HTTPException(400, "Bad document")
    return os.path.join(P().path, ".scriptorium", "snapshots", handle)


def _snap_index(handle: str) -> list:
    f = os.path.join(_snap_dir(handle), "index.json")
    try:
        with open(f, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return []


def _snap_save_index(handle: str, items: list):
    d = _snap_dir(handle)
    os.makedirs(d, exist_ok=True)
    atomic_write(os.path.join(d, "index.json"), json.dumps(items, indent=1))


def take_snapshot(handle: str, label: str, auto: bool = False) -> dict:
    """Keep a copy of a document as it is now. Automatic ones are trimmed to the last 20."""
    p = P()
    _, body = p.read_doc(handle)
    items = _snap_index(handle)
    if items and items[0].get("hash") == _hash(body) and auto:
        return items[0]                       # nothing changed since the last one
    sid = datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    d = _snap_dir(handle)
    os.makedirs(d, exist_ok=True)
    atomic_write(os.path.join(d, sid + ".md"), body)
    item = {"id": sid, "time": datetime.now().isoformat(timespec="seconds"), "label": label.strip()[:120],
            "words": count_text(body)["words"], "auto": auto, "hash": _hash(body)}
    items.insert(0, item)
    autos = [i for i in items if i.get("auto")]
    for old in autos[20:]:
        items.remove(old)
        try:
            os.remove(os.path.join(d, old["id"] + ".md"))
        except OSError:
            pass
    _snap_save_index(handle, items)
    return item


@app.get("/api/snapshots/{handle}")
def list_snapshots(handle: str):
    return {"snapshots": _snap_index(handle)}


class SnapBody(BaseModel):
    label: str = ""


@app.post("/api/snapshots/{handle}")
def new_snapshot(handle: str, x: SnapBody):
    return take_snapshot(handle, x.label or "Snapshot")


def _snap_file(handle: str, sid: str) -> str:
    if not re.match(r"^[\w-]+$", sid):
        raise HTTPException(400, "Bad snapshot")
    f = os.path.join(_snap_dir(handle), sid + ".md")
    if not os.path.exists(f):
        raise HTTPException(404, "That snapshot no longer exists")
    return f


@app.get("/api/snapshots/{handle}/{sid}")
def get_snapshot(handle: str, sid: str):
    with open(_snap_file(handle, sid), encoding="utf-8") as fh:
        return {"text": fh.read()}


@app.post("/api/snapshots/{handle}/{sid}/restore")
def restore_snapshot(handle: str, sid: str):
    with open(_snap_file(handle, sid), encoding="utf-8") as fh:
        text = fh.read()
    p = P()
    with p.lock:
        take_snapshot(handle, "Before restoring an earlier version", auto=True)
        p.write_doc(handle, text)
    return {"text": text, "hash": _hash(text)}


@app.delete("/api/snapshots/{handle}/{sid}")
def delete_snapshot(handle: str, sid: str):
    f = _snap_file(handle, sid)
    os.remove(f)
    _snap_save_index(handle, [i for i in _snap_index(handle) if i["id"] != sid])
    return {"ok": True}


class SnapLabel(BaseModel):
    label: str


@app.patch("/api/snapshots/{handle}/{sid}")
def label_snapshot(handle: str, sid: str, x: SnapLabel):
    items = _snap_index(handle)
    for i in items:
        if i["id"] == sid:
            i["label"] = x.label.strip()[:120]
            i["auto"] = False
    _snap_save_index(handle, items)
    return {"ok": True}


# ------------------------------------------------------------------ comments
def _comments(p: Project | None = None) -> list:
    return (p or P()).side().get("comments", [])


def _save_comments(items: list, p: Project | None = None):
    p = p or P()
    with p.lock:
        side = p.side()
        side["comments"] = items
        p.save_side(side)


@app.get("/api/comments")
def list_comments(handle: str = ""):
    cs = _comments()
    return {"comments": [c for c in cs if not handle or c["handle"] == handle]}


class CommentBody(BaseModel):
    handle: str
    quote: str = ""
    prefix: str = ""
    suffix: str = ""
    body: str
    reply_to: str | None = None


def _new_comment(x: CommentBody, author: str, source: str, share: str | None = None) -> dict:
    return {"id": secrets.token_hex(5), "handle": x.handle, "quote": x.quote[:1000],
            "prefix": x.prefix[-60:], "suffix": x.suffix[:60], "body": x.body.strip()[:4000],
            "author": author.strip()[:60], "source": source, "share": share, "replyTo": x.reply_to,
            "time": datetime.now().isoformat(timespec="seconds"), "resolved": False}


@app.post("/api/comments")
def add_comment(x: CommentBody):
    if not x.body.strip():
        raise HTTPException(400, "Write something first")
    c = _new_comment(x, "You", "me")
    cs = _comments(); cs.append(c); _save_comments(cs)
    return c


class CommentEdit(BaseModel):
    body: str | None = None
    resolved: bool | None = None


@app.patch("/api/comments/{cid}")
def edit_comment(cid: str, x: CommentEdit):
    cs = _comments()
    for c in cs:
        if c["id"] == cid:
            if x.body is not None:
                c["body"] = x.body.strip()[:4000]
            if x.resolved is not None:
                c["resolved"] = x.resolved
    _save_comments(cs)
    return {"ok": True}


@app.delete("/api/comments/{cid}")
def delete_comment(cid: str):
    _save_comments([c for c in _comments() if c["id"] != cid and c.get("replyTo") != cid])
    return {"ok": True}


# ------------------------------------------------------------------ writing statistics
_STOP = set("""a about above after again against all am an and any are as at be because been before being below
between both but by can could did do does doing down during each few for from further had has have having he her
here hers herself him himself his how i if in into is it its itself just me more most my myself no nor not now of
off on once only or other our ours ourselves out over own same she should so some such than that the their theirs
them themselves then there these they this those through to too under until up very was we were what when where
which while who whom why will with would you your yours yourself yourselves don't didn't wasn't isn't couldn't
won't wouldn't can't i'm it's he's she's that's there's they're we're you're i'd he'd she'd they'd i'll he'll
she'll they'll we'll you'll i've you've we've they've let's said like one back got get going went come came""".split())
_WORD = re.compile(r"[A-Za-zÀ-ɏ]+(?:['’][A-Za-z]+)?")
_SENT = re.compile(r"[^.!?…]+[.!?…]+[\"'”’)]*|[^.!?…]+$")


def _prose(body: str) -> list[str]:
    """Paragraphs of story text, without headings, comments and tags."""
    blocks = exporter.parse([body], number=False)
    return [" ".join(exporter.plain(l) for l in b.lines) for b in blocks if b.kind == "para"]


@app.get("/api/stats")
def stats(docs: str = ""):
    p = P()
    wanted = {h for h in docs.split(",") if h}
    chapters, allwords, sent_lens, dialogue = [], [], [], 0
    lower_words = []
    for cls, n in p.ordered_files("NOVEL"):
        if n.get("layout") != "DOCUMENT" or n.get("active") is False:
            continue
        if wanted and n["handle"] not in wanted:
            continue
        body = p.read_doc(n["handle"])[1]
        if re.search(r"^#!\s", body, re.M) and not wanted:
            continue                                   # the title page isn't prose
        paras = _prose(body)
        words = [w for para in paras for w in _WORD.findall(para)]
        sents = [s for para in paras for s in _SENT.findall(para) if _WORD.search(s)]
        dl = sum(len(_WORD.findall(q)) for para in paras for q in re.findall(r"[“\"]([^”\"]+)[”\"]", para))
        chapters.append({"handle": n["handle"], "name": n["name"], "words": len(words),
                         "sentences": len(sents),
                         "avgSentence": round(len(words) / len(sents), 1) if sents else 0,
                         "dialogue": round(100 * dl / len(words)) if words else 0})
        allwords += words
        sent_lens += [len(_WORD.findall(s)) for s in sents]
        dialogue += dl
        lower_words.append([w.lower().replace("’", "'") for w in words])
    flat = [w for ws in lower_words for w in ws]
    freq = {}
    for w in flat:
        if w not in _STOP and len(w) > 2:
            freq[w] = freq.get(w, 0) + 1
    top = sorted(freq.items(), key=lambda kv: -kv[1])[:40]
    phrases = {}
    for ws in lower_words:
        for nlen in (3, 4, 5):
            for i in range(len(ws) - nlen + 1):
                g = ws[i:i + nlen]
                if all(x in _STOP for x in g):
                    continue
                k = " ".join(g)
                phrases[k] = phrases.get(k, 0) + 1
    reps = [(k, v) for k, v in phrases.items() if v >= 3]
    reps.sort(key=lambda kv: (-kv[1] * len(kv[0].split()), kv[0]))
    shown = []
    def grams(t):
        w = t.split()
        return {" ".join(w[i:i + 3]) for i in range(len(w) - 2)}
    for k, v in reps:                                  # skip phrases overlapping one already listed
        if any(grams(k) & grams(s2) and v <= sv for s2, sv in shown):
            continue
        shown.append((k, v))
        if len(shown) >= 25:
            break
    ly = sum(1 for w in flat if w.endswith("ly") and len(w) > 4 and w not in ("only", "early", "family", "reply", "likely", "holy", "ugly", "daily", "rally"))
    total = len(allwords)
    buckets = [0] * 6                                    # sentence length spread: 1-5, 6-10, 11-15, 16-20, 21-30, 31+
    for L in sent_lens:
        buckets[0 if L <= 5 else 1 if L <= 10 else 2 if L <= 15 else 3 if L <= 20 else 4 if L <= 30 else 5] += 1
    return {"chapters": chapters, "total": total,
            "uniqueWords": len(set(flat)),
            "sentences": len(sent_lens),
            "avgSentence": round(total / len(sent_lens), 1) if sent_lens else 0,
            "longestSentence": max(sent_lens) if sent_lens else 0,
            "sentenceSpread": buckets,
            "dialogue": round(100 * dialogue / total) if total else 0,
            "lyWords": ly, "lyPer1000": round(1000 * ly / total, 1) if total else 0,
            "readingMinutes": round(total / 250),
            "topWords": top, "phrases": shown}


# ------------------------------------------------------------------ split and merge
class SplitBody(BaseModel):
    before: str
    after: str
    name: str = ""


@app.post("/api/docs/{handle}/split")
def split_doc(handle: str, x: SplitBody):
    p = P()
    with p.lock:
        p._check_writable()
        take_snapshot(handle, "Before splitting", auto=True)
        it = p._item(handle)
        old_name = it.find("name").text or "Untitled"
        m = re.search(r"^#{1,4}!?\s*(.+)$", x.after.lstrip(), re.M)
        first_line = x.after.lstrip().split("\n", 1)[0]
        name = x.name.strip() or (m.group(1).strip() if m and first_line.startswith("#") else f"{old_name} (2)")
        p.write_doc(handle, x.before.rstrip() + "\n")
        parent, idx = p.position(handle)
        new = p.create(parent, name, "FILE", it.get("layout"), body=x.after.lstrip("\n"))
        p.place(new, parent, idx + 1)
    return {"handle": new, "name": name}


@app.post("/api/docs/{handle}/merge-next")
def merge_next(handle: str):
    p = P()
    with p.lock:
        p._check_writable()
        parent, idx = p.position(handle)
        sibs = p._children(parent)
        nxt = next((s for s in sibs[idx + 1:] if s.get("type") == "FILE"), None)
        if nxt is None:
            raise HTTPException(400, "There's no document after this one in the same folder")
        nh = nxt.get("handle")
        take_snapshot(handle, "Before merging", auto=True)
        take_snapshot(nh, "Before merging into the previous document", auto=True)
        a = p.read_doc(handle)[1].rstrip()
        b = p.read_doc(nh)[1].strip()
        p.write_doc(handle, a + "\n\n" + b + "\n")
        name = nxt.find("name").text
        p.trash(nh)
    return {"merged": nh, "name": name}


# ------------------------------------------------------------------ import
@app.post("/api/import")
async def import_file(request: Request, parent: str, filename: str, split: int = 1):
    data = await request.body()
    if len(data) > 30 * 1024 * 1024:
        raise HTTPException(400, "That file is over 30 MB")
    ext = os.path.splitext(filename.lower())[1]
    try:
        chapters = importer.read(data, ext, os.path.splitext(os.path.basename(filename))[0], bool(split))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    p = P()
    made = []
    with p.lock:
        before = p.novel_words()
        for name, body in chapters:
            made.append({"handle": p.create(parent, name, "FILE", None, body=body), "name": name})
        p.record_progress(exclude=max(0, p.novel_words() - before))   # imported words aren't today's writing
    return {"created": made}


# ------------------------------------------------------------------ beta reader links
# Links live in one file for all projects, so a link can find its project.
SHARES_FILE = os.path.join(DATA_DIR, "shares.json")
SHARE_URL = os.environ.get("SHARE_URL", "").rstrip("/")
_share_lock = threading.Lock()


def _shares() -> list:
    try:
        with open(SHARES_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return []


def _save_shares(items: list):
    os.makedirs(DATA_DIR, exist_ok=True)
    atomic_write(SHARES_FILE, json.dumps(items, indent=1))


def _share_base(request: Request) -> str:
    if SHARE_URL:
        return SHARE_URL
    host = request.url.hostname or "localhost"
    return f"https://{host}:8443"


def _share_out(s: dict, request: Request) -> dict:
    d = dict(s)
    d["url"] = f"{_share_base(request)}/r/{s['token']}"
    d["expired"] = bool(s.get("expires") and s["expires"] < date.today().isoformat())
    d["commentCount"] = sum(1 for c in _comments() if c.get("share") == s["token"])
    return d


@app.get("/api/shares")
def list_shares(request: Request):
    pid = PID()
    return {"shares": [_share_out(s, request) for s in _shares() if s["project"] == pid],
            "base": _share_base(request), "configured": bool(SHARE_URL)}


class ShareBody(BaseModel):
    name: str
    docs: list[str] = []
    days: int = 0
    comments: bool = True
    number: bool = True


@app.post("/api/shares")
def new_share(x: ShareBody, request: Request):
    s = {"token": secrets.token_urlsafe(18), "project": PID(), "name": x.name.strip()[:80] or "Beta readers",
         "docs": x.docs, "comments": x.comments, "number": x.number, "active": True,
         "created": datetime.now().isoformat(timespec="seconds"),
         "expires": (date.today() + timedelta(days=x.days)).isoformat() if x.days > 0 else None,
         "views": 0, "lastView": None}
    with _share_lock:
        items = _shares(); items.append(s); _save_shares(items)
    return _share_out(s, request)


class ShareEdit(BaseModel):
    active: bool | None = None
    name: str | None = None
    docs: list[str] | None = None
    comments: bool | None = None


@app.patch("/api/shares/{token}")
def edit_share(token: str, x: ShareEdit, request: Request):
    with _share_lock:
        items = _shares()
        for s in items:
            if s["token"] == token and s["project"] == PID():
                for k in ("active", "name", "docs", "comments"):
                    if getattr(x, k) is not None:
                        s[k] = getattr(x, k)
                _save_shares(items)
                return _share_out(s, request)
    raise HTTPException(404, "No such link")


@app.delete("/api/shares/{token}")
def delete_share(token: str):
    with _share_lock:
        _save_shares([s for s in _shares() if not (s["token"] == token and s["project"] == PID())])
    return {"ok": True}


def _share_for(token: str) -> tuple[dict, Project]:
    s = next((s for s in _shares() if s["token"] == token), None)
    if not s or not s.get("active") or (s.get("expires") and s["expires"] < date.today().isoformat()):
        raise HTTPException(404, "This link has expired or been switched off.")
    meta = next((m for m in project_list() if m["id"] == s["project"]), None)
    if not meta:
        raise HTTPException(404, "This book is no longer available.")
    pr = _projects.get(meta["id"])
    if pr is None or pr.path != meta["path"]:
        pr = _projects[meta["id"]] = Project(meta["path"])
    return s, pr


READER_PAGE = """<!doctype html><html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>{title}</title><style>
:root{{--bg:#1d1f23;--fg:#e8e4da;--mut:#9a958a;--line:#34373d;--panel:#26292e;--acc:#d9a55b}}
body.light{{--bg:#f4efe4;--fg:#22201c;--mut:#7a7266;--line:#d6ccb8;--panel:#e9e2d3}}
*{{box-sizing:border-box}}html,body{{margin:0;background:var(--bg);color:var(--fg)}}
body{{font-family:Georgia,"Iowan Old Style","Times New Roman",serif}}
header{{position:sticky;top:0;display:flex;gap:8px;align-items:center;padding:8px 12px;background:var(--panel);border-bottom:1px solid var(--line);font-family:system-ui,sans-serif;font-size:14px;z-index:2}}
header b{{flex:1;font-family:Georgia,serif;font-size:16px;font-weight:normal;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
header select,header button{{background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:4px 8px;font:inherit;max-width:40vw}}
article{{max-width:36em;margin:0 auto;padding:28px 22px 120px;font-size:19px;line-height:1.65}}
p{{margin:0;text-indent:1.4em;text-align:justify;hyphens:auto;-webkit-hyphens:auto}}
p.first,p.center,p.right{{text-indent:0}}p.center{{text-align:center}}p.right{{text-align:right}}
.rd-sep{{text-align:center;text-indent:0;margin:1.2em 0;color:var(--mut)}}
h1,h2{{font-weight:normal;text-align:center}}
.rd-title{{font-size:2.2em;margin:1.5em 0 1em}}.rd-part{{font-size:1.6em;margin:3em 0 2em}}
.rd-chapter{{font-size:1.5em;margin:2.5em 0 1.4em}}
.rd-chapter small{{display:block;font-size:.55em;letter-spacing:.12em;text-transform:uppercase;color:var(--mut);margin-bottom:.4em}}
section{{scroll-margin-top:60px}}
.endnote{{font-family:system-ui,sans-serif;font-size:14px;text-align:center;margin:2.2em 0 1em}}
.endnote button,#cmBtn{{background:var(--acc);color:#1b1300;border:none;border-radius:20px;padding:8px 16px;font:600 14px system-ui,sans-serif;cursor:pointer}}
#cmBtn{{position:absolute;display:none;z-index:5;box-shadow:0 4px 14px #0006}}
dialog{{border:1px solid var(--line);border-radius:12px;background:var(--panel);color:var(--fg);font-family:system-ui,sans-serif;width:min(460px,92vw)}}
dialog blockquote{{margin:0 0 10px;padding:6px 10px;border-left:3px solid var(--acc);color:var(--mut);font-style:italic;max-height:6em;overflow:auto}}
dialog input,dialog textarea{{width:100%;background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:8px;font:15px system-ui,sans-serif;margin:4px 0 10px}}
dialog textarea{{min-height:110px}}dialog .row{{display:flex;gap:8px;justify-content:flex-end}}
dialog button{{border:1px solid var(--line);background:var(--bg);color:var(--fg);border-radius:8px;padding:7px 14px;font:inherit}}
dialog button.go{{background:var(--acc);color:#1b1300;border:none;font-weight:600}}
#toast{{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:var(--panel);border:1px solid var(--line);padding:9px 16px;border-radius:20px;font:14px system-ui,sans-serif;display:none}}
.intro{{font-family:system-ui,sans-serif;font-size:14px;color:var(--mut);border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin-bottom:1em;line-height:1.5}}
</style></head><body>
<header><b>{title}</b><select id="toc" aria-label="Chapters">{toc}</select><button id="theme" title="Light or dark page">Aa</button></header>
<article>{intro}{body}</article>
<button id="cmBtn">💬 Comment</button>
<dialog id="dlg"><form method="dialog"><h3 style="margin:.2em 0 .6em">Comment</h3><blockquote id="dq"></blockquote>
<label>Your name<input id="dn" maxlength="60" required></label>
<label>Comment<textarea id="db" maxlength="4000" required></textarea></label>
<div class="row"><button value="cancel" formnovalidate>Cancel</button><button value="ok" class="go">Send</button></div></form></dialog>
<div id="toast"></div>
<script>
const $=s=>document.querySelector(s), canComment={can};
try{{if(localStorage.getItem("rd_light")==="1")document.body.classList.add("light")}}catch(e){{}}
$("#theme").onclick=()=>{{const l=document.body.classList.toggle("light");try{{localStorage.setItem("rd_light",l?"1":"0")}}catch(e){{}}}};
$("#toc").onchange=e=>document.getElementById(e.target.value)?.scrollIntoView();
function toast(t){{const el=$("#toast");el.textContent=t;el.style.display="block";setTimeout(()=>el.style.display="none",3500)}}
let pending=null;
function ctx(sec,range){{
  const pre=document.createRange();pre.setStart(sec,0);pre.setEnd(range.startContainer,range.startOffset);
  const post=document.createRange();post.setStart(range.endContainer,range.endOffset);post.setEnd(sec,sec.childNodes.length);
  return [pre.toString().slice(-60),post.toString().slice(0,60)];
}}
function selInfo(){{
  const s=getSelection();if(!s.rangeCount||s.isCollapsed)return null;
  const r=s.getRangeAt(0),sec=r.commonAncestorContainer.nodeType===1?r.commonAncestorContainer.closest("section"):r.commonAncestorContainer.parentElement.closest("section");
  const q=s.toString().trim();if(!sec||!q)return null;
  const [prefix,suffix]=ctx(sec,r);return {{handle:sec.dataset.h,quote:q,prefix,suffix,rect:r.getBoundingClientRect()}};
}}
if(canComment){{
  document.addEventListener("selectionchange",()=>{{const i=selInfo(),b=$("#cmBtn");
    if(!i){{b.style.display="none";return}} pending=i;b.style.display="block";
    b.style.top=(scrollY+i.rect.bottom+10)+"px";b.style.left=Math.max(8,Math.min(innerWidth-150,i.rect.left))+"px";}});
  $("#cmBtn").addEventListener("mousedown",e=>e.preventDefault());
  $("#cmBtn").onclick=()=>open(pending);
  document.querySelectorAll(".endnote button").forEach(b=>b.onclick=()=>open({{handle:b.dataset.h,quote:"",prefix:"",suffix:""}}));
}}
function open(i){{if(!i)return;pending=i;$("#dq").textContent=i.quote?"“"+i.quote+"”":"About this chapter in general";
  try{{$("#dn").value=localStorage.getItem("rd_name")||""}}catch(e){{}} $("#db").value="";$("#dlg").showModal();($("#dn").value?$("#db"):$("#dn")).focus()}}
$("#dlg").addEventListener("close",async()=>{{if($("#dlg").returnValue!=="ok"||!pending)return;
  const body=$("#db").value.trim(),author=$("#dn").value.trim();if(!body)return;
  try{{localStorage.setItem("rd_name",author)}}catch(e){{}}
  const r=await fetch(location.pathname+"/comment",{{method:"POST",headers:{{"Content-Type":"application/json"}},
    body:JSON.stringify({{handle:pending.handle,quote:pending.quote,prefix:pending.prefix,suffix:pending.suffix,body,author}})}});
  toast(r.ok?"Thanks, your comment was sent":"Sorry, that didn't send. Please try again.");
  getSelection().removeAllRanges();$("#cmBtn").style.display="none";}});
</script></body></html>"""


@app.get("/r/{token}", response_class=HTMLResponse)
def reader_page(token: str):
    from html import escape as hesc
    try:
        s, p = _share_for(token)
    except HTTPException as e:
        return HTMLResponse(f"<!doctype html><meta name=viewport content='width=device-width'><body style='font-family:system-ui;padding:40px;background:#1d1f23;color:#eee'><h2>Not available</h2><p>{hesc(e.detail)}</p>", status_code=404)
    wanted = set(s.get("docs") or [])
    texts, handles = [], []
    for _cls, n in p.ordered_files("NOVEL"):
        if n.get("layout") != "DOCUMENT" or n.get("active") is False:
            continue
        texts.append((p.read_doc(n["handle"])[1], not wanted or n["handle"] in wanted))
        handles.append(n["handle"])
    blocks = exporter.parse(texts, s.get("number", True))
    secs, toc = [], []
    for di, h in enumerate(handles):
        bl = [b for b in blocks if b.doc == di]
        if not bl:
            continue
        sid = f"c{len(secs) + 1}"
        head = next((b for b in bl if b.kind in ("chapter", "part", "title")), None)
        label = ((head.label + ": " if head.label else "") + exporter.plain(head.text)) if head else f"Section {len(secs) + 1}"
        toc.append(f'<option value="{sid}">{hesc(label)}</option>')
        end = (f'<div class="endnote"><button data-h="{h}">💬 Comment on this chapter</button></div>' if s.get("comments") else "")
        secs.append(f'<section id="{sid}" data-h="{h}">{exporter.to_html(bl)}{end}</section>')
    with _share_lock:
        items = _shares()
        for x in items:
            if x["token"] == token:
                x["views"] = x.get("views", 0) + 1
                x["lastView"] = datetime.now().isoformat(timespec="minutes")
        _save_shares(items)
    info = p.info()
    intro = ('<div class="intro">Select any words to leave a comment on them, or use the button at the end of each chapter. '
             'Your comments go straight to the author.</div>') if s.get("comments") else ""
    page = READER_PAGE.format(lang=hesc(p.language()), title=hesc(info.get("name") or "Draft"),
                              toc="".join(toc), body="".join(secs) or "<p>Nothing to read yet.</p>",
                              intro=intro, can="true" if s.get("comments") else "false")
    return HTMLResponse(page, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex",
                                       "Referrer-Policy": "no-referrer"})


class ReaderComment(BaseModel):
    handle: str
    quote: str = ""
    prefix: str = ""
    suffix: str = ""
    body: str
    author: str = ""


@app.post("/r/{token}/comment")
def reader_comment(token: str, x: ReaderComment):
    s, p = _share_for(token)
    if not s.get("comments"):
        raise HTTPException(403, "Comments are off for this link")
    if not x.body.strip():
        raise HTTPException(400, "Empty comment")
    allowed = set(s.get("docs") or []) or {n["handle"] for _c, n in p.ordered_files("NOVEL")}
    if x.handle not in allowed:
        raise HTTPException(400, "Unknown chapter")
    cs = _comments(p)
    if sum(1 for c in cs if c.get("share") == token) >= 500:
        raise HTTPException(429, "This link has reached its comment limit")
    c = _new_comment(CommentBody(handle=x.handle, quote=x.quote, prefix=x.prefix, suffix=x.suffix, body=x.body),
                     x.author or "Reader", "reader", token)
    c["shareName"] = s.get("name")
    cs.append(c); _save_comments(cs, p)
    try:
        PUSH.send(f"New comment from {c['author']}", c["body"][:120],
                  url="/?p=" + s["project"] + "#comments", tag="comment-" + c["id"])
    except Exception:
        pass
    return {"ok": True}


@app.get("/api/preview")
def preview(docs: str = "", number: int = 1):
    """Chapters laid out as they'd read in the book, for the in-app reader."""
    p = P()
    wanted = {h for h in docs.split(",") if h}
    texts, first, seen = [], None, set()
    for _cls, n in p.ordered_files("NOVEL"):
        if n.get("layout") != "DOCUMENT" or n.get("active") is False:
            continue
        inc = not wanted or n["handle"] in wanted
        first = first or (n["handle"] if inc else None)
        seen.add(n["handle"])
        texts.append((p.read_doc(n["handle"])[1], inc))
    # notes and documents outside the manuscript: shown on their own, after the chapters
    for h in wanted - seen:
        texts.append((p.read_doc(h)[1], True))
        first = first or h
    blocks = exporter.parse(texts, bool(number))
    return {"html": exporter.to_html(blocks), "title": p.info().get("name"), "first": first}


# ------------------------------------------------------------------ documents
@app.get("/api/docs/{handle}")
def get_doc(handle: str):
    meta, body = P().read_doc(handle)
    idx = P().index()["docs"].get(handle, {})
    return {"handle": handle, "meta": meta, "text": body, "info": idx,
            "hash": _hash(body), "readOnly": P().desktop_open}


def _hash(body: str) -> str:
    if not body.endswith("\n"):
        body += "\n"
    return hashlib.sha1(body.encode("utf-8")).hexdigest()


@app.get("/api/offline-pack")
def offline_pack():
    """Every document in the project, so a phone or laptop can keep working without a connection."""
    p = P()
    docs = {}
    idx = p.index()["docs"]
    for _cls, n in p.ordered_files():
        h = n["handle"]
        meta, body = p.read_doc(h)
        docs[h] = {"handle": h, "meta": meta, "text": body, "info": idx.get(h, {}),
                   "hash": _hash(body), "readOnly": p.desktop_open}
    return {"docs": docs}


class DocBody(BaseModel):
    text: str
    base: str | None = None      # hash of the version this edit started from
    offline: bool = False        # the edit was made without a connection
    pasted: int = 0              # words pasted in since the last save: not counted as writing


@app.put("/api/docs/{handle}")
def put_doc(handle: str, x: DocBody):
    p = P()
    with p.lock:
        _, current = p.read_doc(handle)
        if x.base and _hash(current) != x.base and _hash(current) != _hash(x.text):
            # Changed somewhere else since this edit started: keep both versions.
            it = p._item(handle)
            name = (it.find("name").text or "Untitled")
            when = datetime.now().strftime("%d %b %H:%M")
            label = "offline edit" if x.offline else "other device"
            copy = p.create(it.get("parent"), f"{name} ({label} {when})", "FILE", "NOTE")
            p.write_doc(copy, x.text)
            return {"conflict": True, "copy": copy, "copyName": f"{name} ({label} {when})",
                    "hash": _hash(current), "novelWords": p.novel_words()}
        counts = p.write_doc(handle, x.text)
        if x.pasted > 0:
            p.record_progress(exclude=min(x.pasted, counts["words"]))
    try:
        _push_events()
    except Exception:  # noqa: BLE001  never let a notification problem block a save
        pass
    return {"counts": counts, "hash": _hash(x.text), "novelWords": P().novel_words()}


def _push_events():
    """Notify other devices about a goal reached, a new level or a new achievement."""
    g = _progress()
    today = date.today().isoformat()
    for period, key in (("daily", "today"), ("weekly", "week"), ("monthly", "month")):
        t = g["targets"].get(period)
        if t and g[key] >= t:
            stamp = today if period == "daily" else (date.today().strftime("%G-W%V") if period == "weekly" else today[:7])
            if once(f"goal-{period}-{stamp}"):
                label = {"daily": "Daily", "weekly": "Weekly", "monthly": "Monthly"}[period]
                notify(f"{label} goal reached 🎯", f"{g[key]:,} words. Nicely done.", "goalReached", "#goals")
    lv = g["level"]
    if once(f"level-{lv['level']}") and lv["level"] > 1:
        notify(f"Level {lv['level']}: {lv['title']} ⭐", f"{lv['xp']:,} XP so far.", "levelUp", "#goals")
    for a in g["achievements"]:
        if a["earned"] and once(f"ach-{a['id']}") and a["earned"] == today:
            notify(f"{a['icon']} {a['name']}", a["description"], "achievements", "#goals")


# ------------------------------------------------------------------ index views
@app.get("/api/index")
def get_index():
    return P().index()


@app.get("/api/outline")
def outline():
    idx = P().index()
    rows = []
    for h in idx["order"]:
        d = idx["docs"][h]
        if d["class"] != "NOVEL" or d["layout"] != "DOCUMENT" or d["level"] == 0:
            continue
        rows.append({k: d[k] for k in ("handle", "name", "title", "level", "synopsis", "words", "target", "refs")}
                    | {"todos": len(d["todos"])})
    return rows


@app.get("/api/characters")
def characters():
    idx = P().index()
    out = []
    for h in idx["order"]:
        d = idx["docs"][h]
        if d["class"] != "CHARACTER":
            continue
        _, body = P().read_doc(h)
        tag = d["tags"][0] if d["tags"] else ""
        used = idx["tags"].get(tag.lower(), {}).get("usedIn", []) if tag else []
        out.append({"handle": h, "name": d["title"], "tag": tag, "sections": parse_sections(body),
                    "appearsIn": used})
    return out


def parse_sections(body: str) -> dict:
    sections, cur = {"Summary": []}, "Summary"
    for line in body.splitlines():
        s = line.strip()
        if re.match(r"^#\s", s) or s.lower().startswith("@tag"):
            continue
        m = re.match(r"^##\s+(.*)$", s)
        if m:
            cur = m.group(1).strip()
            sections.setdefault(cur, [])
            continue
        sections.setdefault(cur, []).append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


@app.get("/api/timeline")
def timeline():
    idx = P().index()
    lanes = []
    placed = set()
    for h in idx["order"]:
        d = idx["docs"][h]
        if d["class"] != "TIMELINE" or not d["tags"]:
            continue
        tag = d["tags"][0]
        _, body = P().read_doc(h)
        desc = " ".join(l.strip() for l in body.splitlines()
                        if l.strip() and not l.strip().startswith(("#", "@", "%")))
        chapters = []
        for hh in idx["order"]:
            dd = idx["docs"][hh]
            if dd["class"] == "NOVEL" and any(v.lower() == tag.lower() for v in dd["refs"].get("@time", [])):
                chapters.append({"handle": hh, "title": dd["title"], "synopsis": dd["synopsis"],
                                 "pov": ", ".join(dd["refs"].get("@pov", []))})
                placed.add(hh)
        lanes.append({"handle": h, "name": d["title"], "tag": tag, "description": desc, "chapters": chapters})
    unplaced = [{"handle": h, "title": idx["docs"][h]["title"]} for h in idx["order"]
                if idx["docs"][h]["class"] == "NOVEL" and idx["docs"][h]["layout"] == "DOCUMENT"
                and idx["docs"][h]["level"] in (2, 3) and h not in placed]
    return {"lanes": lanes, "unplaced": unplaced}


# ------------------------------------------------------------------ to-dos
@app.get("/api/todos")
def todos():
    idx = P().index()
    in_docs = [{"handle": h, "doc": idx["docs"][h]["name"], **t}
               for h in idx["order"] for t in idx["docs"][h]["todos"]]
    return {"list": P().side().get("todos", []), "inDocs": in_docs}


class Todo(BaseModel):
    text: str | None = None
    done: bool | None = None
    handle: str | None = None


@app.post("/api/todos")
def add_todo(x: Todo):
    data = P().side()
    lst = data.setdefault("todos", [])
    nid = max([t["id"] for t in lst] + [0]) + 1
    lst.append({"id": nid, "text": (x.text or "").strip(), "done": False, "handle": x.handle,
                "created": date.today().isoformat()})
    P().save_side(data)
    return lst[-1]


@app.patch("/api/todos/{tid}")
def edit_todo(tid: int, x: Todo):
    data = P().side()
    for t in data.get("todos", []):
        if t["id"] == tid:
            if x.text is not None:
                t["text"] = x.text
            if x.done is not None:
                t["done"] = x.done
            if x.handle is not None:
                t["handle"] = x.handle or None
    P().save_side(data)
    return {"ok": True}


@app.delete("/api/todos/{tid}")
def del_todo(tid: int):
    data = P().side()
    data["todos"] = [t for t in data.get("todos", []) if t["id"] != tid]
    P().save_side(data)
    return {"ok": True}


# ------------------------------------------------------------------ goals, progress & gamification
def _chapters_done(p) -> int:
    idx = p.index()
    return sum(1 for d in idx["docs"].values()
               if d["class"] == "NOVEL" and d.get("target") and d["words"] >= d["target"])


def _progress() -> dict:
    p = P()
    info = p.info()
    data = p.side()
    total = p.novel_words()
    done = max(0, _chapters_done(p) - data.get("baseline", {}).get("chapters", 0))
    cd = data.setdefault("chapterDates", {})
    changed = False
    for n in range(1, done + 1):
        if str(n) not in cd:
            cd[str(n)] = date.today().isoformat(); changed = True
    if changed:
        p.save_side(data)
    t = data.get("targets", {})
    targets = {"daily": info["dailyTarget"] or t.get("daily", 0),
               "weekly": t.get("weekly", 0), "monthly": t.get("monthly", 0)}
    g = gamify.compute(data, total, targets, done)
    deadline = data.get("deadline")
    per_day = None
    if deadline and info["projectTarget"]:
        left = (date.fromisoformat(deadline) - date.today()).days
        if left > 0:
            per_day = max(0, -(-(info["projectTarget"] - total) // left))
    g.update(projectTarget=info["projectTarget"], deadline=deadline, neededPerDay=per_day,
             chaptersDone=done, estimate=_estimate(total, info["projectTarget"], targets, data))
    return g


def _estimate(total: int, target: int, targets: dict, data: dict) -> dict | None:
    """When you'd finish if you hit your targets, and at your recent pace."""
    if not target or total >= target:
        return None
    left = target - total
    rates = [r for r in (targets.get("daily") or 0, (targets.get("weekly") or 0) / 7,
                         (targets.get("monthly") or 0) / 30.44) if r]
    out = {"wordsLeft": left}
    if rates:
        rate = max(rates)
        days = -(-left // int(rate)) if rate >= 1 else None
        if days:
            out.update(planRate=round(rate), planDate=(date.today() + timedelta(days=days)).isoformat(), planDays=days)
    words = gamify.daily_words(data.get("history", {}))
    recent = [words.get(date.today() - timedelta(days=i), 0) for i in range(1, 15)]
    avg = sum(recent) / 14
    if avg >= 1:
        days = -(-left // int(avg)) if avg >= 1 else None
        out.update(recentRate=round(avg), recentDate=(date.today() + timedelta(days=days)).isoformat())
    return out


def _new_achievements(g: dict) -> list:
    """Achievements not announced yet; marks them as announced."""
    p = P()
    data = p.side()
    seen = set(data.get("seenAchievements", []))
    fresh = [a for a in g["achievements"] if a["earned"] and a["id"] not in seen]
    if fresh:
        data["seenAchievements"] = sorted(seen | {a["id"] for a in fresh})
        p.save_side(data)
    return fresh


@app.get("/api/goals")
def goals():
    g = _progress()
    g["gamify"] = project_settings()["gamify"]
    g["newAchievements"] = _new_achievements(g) if g["gamify"] else []
    return g


@app.get("/api/status")
def status():
    """Small summary for the header: today against goal, streak, level."""
    g = _progress()
    ps = project_settings()
    return {k: g[k] for k in ("today", "week", "month", "targets", "streak", "level", "nudge", "total",
                              "projectTarget")} | {"newAchievements": _new_achievements(g) if ps["gamify"] else [],
                                                   "gamify": ps["gamify"], "project": current_meta()["name"]}


class Goals(BaseModel):
    projectTarget: int | None = None
    dailyTarget: int | None = None
    weeklyTarget: int | None = None
    monthlyTarget: int | None = None
    deadline: str | None = None


@app.put("/api/goals")
def set_goals(x: Goals):
    P().set_targets(x.projectTarget, x.dailyTarget)
    data = P().side()
    t = data.setdefault("targets", {})
    if x.dailyTarget is not None:
        t["daily"] = x.dailyTarget
    if x.weeklyTarget is not None:
        t["weekly"] = x.weeklyTarget
    if x.monthlyTarget is not None:
        t["monthly"] = x.monthlyTarget
    if x.deadline is not None:
        data["deadline"] = x.deadline or None
    P().save_side(data)
    return goals()


class Sprint(BaseModel):
    minutes: int = 25
    goal: int = 0


@app.post("/api/sprints")
def start_sprint(x: Sprint):
    data = P().side()
    data["activeSprint"] = {"started": datetime.now().isoformat(timespec="seconds"),
                            "minutes": max(1, min(180, x.minutes)), "goal": max(0, x.goal),
                            "startWords": P().novel_words()}
    P().save_side(data)
    return data["activeSprint"]


@app.post("/api/sprints/finish")
def finish_sprint():
    data = P().side()
    s = data.pop("activeSprint", None)
    if not s:
        last = (data.get("sprints") or [None])[-1]
        return {"sprint": last, "newAchievements": [], "alreadyFinished": True}
    s["finished"] = datetime.now().isoformat(timespec="seconds")
    s["words"] = max(0, P().novel_words() - s["startWords"] - s.get("pasted", 0))
    s["won"] = bool(s["goal"]) and s["words"] >= s["goal"]
    data.setdefault("sprints", []).append(s)
    P().save_side(data)
    g = _progress()
    return {"sprint": s, "newAchievements": _new_achievements(g)}


@app.delete("/api/sprints")
def cancel_sprint():
    data = P().side()
    data.pop("activeSprint", None)
    P().save_side(data)
    return {"ok": True}


# ------------------------------------------------------------------ backups
@app.get("/api/backup")
def backup_status():
    b = B()
    return {"state": b.state, "remote": b.remote, "at": b.at, "keep": b.keep, "snapshots": b.snapshots()[:50]}


@app.post("/api/backup")
def backup_now():
    B().run()
    return backup_status()


@app.get("/api/backup/{name}")
def download_snapshot(name: str):
    if not re.fullmatch(r"[\w.\-]+\.zip", name):
        raise HTTPException(400, "bad name")
    p = os.path.join(B().backup_dir, name)
    if not os.path.exists(p):
        raise HTTPException(404, "not found")
    return FileResponse(p, filename=name)


# ------------------------------------------------------------------ projects
@app.get("/api/projects")
def list_projects():
    out = []
    for meta in project_list():
        def summary():
            p = P()
            info = p.info()
            side = p.side()
            hist = side.get("history", {})
            today = hist.get(date.today().isoformat())
            return {"id": meta["id"], "name": meta["name"], "folder": meta["rel"] or ".",
                    "words": p.novel_words(), "target": info["projectTarget"],
                    "today": max(0, today["end"] - today["start"]) if today else 0,
                    "modified": datetime.fromtimestamp(meta["modified"]).strftime("%Y-%m-%d %H:%M"),
                    "settings": project_settings(), "readOnly": info["readOnly"]}
        try:
            out.append(_in_project(meta["id"], summary))
        except Exception as e:  # noqa: BLE001
            out.append({"id": meta["id"], "name": meta["name"], "folder": meta["rel"], "error": str(e)})
    return {"root": PROJECTS_DIR, "projects": out, "rootProblem": folder_problem(PROJECTS_DIR)}


class NewProject(BaseModel):
    name: str
    author: str = ""
    target: int = 0


@app.post("/api/projects")
def new_project(x: NewProject):
    if not x.name.strip():
        raise HTTPException(400, "Give the project a name")
    try:
        path = projlib.create(PROJECTS_DIR, x.name.strip(), x.author.strip(), x.target)
    except FileExistsError as e:
        raise HTTPException(400, str(e)) from None
    rel = os.path.relpath(path, PROJECTS_DIR)
    return {"id": projlib.pid_for("" if rel == "." else rel)}


class ProjectSettings(BaseModel):
    gamify: bool | None = None
    notify: bool | None = None


@app.put("/api/project-settings")
def set_project_settings(x: ProjectSettings):
    data = P().side()
    s = data.setdefault("settings", {})
    if x.gamify is not None:
        s["gamify"] = x.gamify
    if x.notify is not None:
        s["notify"] = x.notify
    P().save_side(data)
    return project_settings()


# ------------------------------------------------------------------ push notifications
@app.get("/api/push/key")
def push_key():
    return {"key": PUSH.public_key()}


class PushSub(BaseModel):
    subscription: dict
    name: str = "Device"


@app.post("/api/push/subscribe")
def push_subscribe(x: PushSub, request: Request):
    origin = request.headers.get("origin") or f"{request.url.scheme}://{request.url.netloc}"
    PUSH.subscribe(x.subscription, x.name, origin)
    return {"devices": PUSH.devices()}


class Endpoint(BaseModel):
    endpoint: str


@app.post("/api/push/unsubscribe")
def push_unsubscribe(x: Endpoint):
    PUSH.unsubscribe(x.endpoint)
    return {"devices": PUSH.devices()}


@app.get("/api/push")
def push_info():
    return {"settings": notify_settings(), "project": project_settings(), "devices": PUSH.devices()}


@app.put("/api/push")
def push_settings(s: dict):
    from push import DEFAULTS
    data = P().side()
    cur = DEFAULTS | data.get("notifySettings", {})
    cur.update({k: v for k, v in s.items() if k in DEFAULTS})
    data["notifySettings"] = cur
    P().save_side(data)
    return push_info()


@app.post("/api/push/test")
def push_test():
    r = PUSH.send("Scriptorium", "Notifications are working. Now go and write something. ✒️", url="/")
    if not r.get("sent") and not r.get("errors"):
        raise HTTPException(400, "No devices are set up for notifications yet.")
    return r


def _push_loop():
    """Reminders, streak warnings, weekly summary and sprint endings."""
    while True:
        try:
            _push_tick()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(20)


def _push_tick():
    if not PUSH.devices():
        return
    for meta in project_list():
        try:
            _in_project(meta["id"], _project_tick)
        except Exception:  # noqa: BLE001
            pass


def _project_tick():
    s = notify_settings()
    now = datetime.now()
    hm, today = now.strftime("%H:%M"), now.date().isoformat()
    data = P().side()
    a = data.get("activeSprint")
    if a:
        end = datetime.fromisoformat(a["started"]) + timedelta(minutes=a["minutes"])
        if now >= end and once(f"sprint-{a['started']}"):
            words = max(0, P().novel_words() - a["startWords"])
            notify("Sprint over ⏱️", f"{words:,} words in {a['minutes']} minutes"
                   + (f" (goal {a['goal']:,})" if a.get("goal") else "") + ".", "sprintEnd", "#sprint")
        if now >= end + timedelta(minutes=2):
            finish_sprint()
    if hm not in (s["reminderTime"], s["streakTime"], s["weeklyTime"]):
        return
    g = _progress()
    dg = g["targets"]["daily"]
    behind = (g["today"] < dg) if dg else g["today"] == 0
    gam = project_settings()["gamify"]
    if s["reminder"] and hm == s["reminderTime"] and behind and once(f"remind-{today}"):
        body = (f"{dg - g['today']:,} words to go today." if dg else "You haven't written anything today yet.")
        notify("Time to write ✒️", body + (f" Your streak is {g['streak']} days." if g["streak"] and gam else ""),
               "reminder")
    if gam and s["streakWarning"] and hm == s["streakTime"] and behind and g["streak"] and once(f"streak-{today}"):
        notify(f"🔥 Your {g['streak']}-day streak ends at midnight",
               (f"{dg - g['today']:,} words keeps it alive." if dg else "A few words keeps it alive."), "streakWarning")
    if s["weekly"] and hm == s["weeklyTime"] and now.weekday() == int(s["weeklyDay"]) and once(f"week-{today}"):
        wt = g["targets"]["weekly"]
        notify("Your writing week 📅",
               f"{g['week']:,} words this week" + (f" (goal {wt:,})" if wt else "")
               + (f". Streak {g['streak']} days. Level {g['level']['level']}, {g['level']['title']}." if gam else "."),
               "weekly", "#goals")


threading.Thread(target=_push_loop, daemon=True).start()


@app.get("/sw.js")
def service_worker():
    return FileResponse(os.path.join(HERE, "static", "sw.js"), media_type="text/javascript",
                        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(os.path.join(HERE, "static", "manifest.webmanifest"), media_type="application/manifest+json")


# ------------------------------------------------------------------ front end
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")


@app.get("/")
def index_page():
    """The page, with version numbers on the script and styles so browsers never use stale copies."""
    static = os.path.join(HERE, "static")
    html = open(os.path.join(static, "index.html"), encoding="utf-8").read()
    for f in ("app.js", "style.css", "features.js", "diff_match_patch.js"):
        v = int(os.path.getmtime(os.path.join(static, f)))
        html = html.replace(f"/static/{f}", f"/static/{f}?v={v}")
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/healthz")
def health():
    return {"ok": True}
