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
    return PUSH.once(f"{PID()}:{key}")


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
    if PASSWORD and request.url.path not in ("/login", "/manifest.webmanifest", "/sw.js") and not request.url.path.startswith("/static/icon") and not request.url.path.startswith("/static/apple") and request.cookies.get("sc_auth") != _token():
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


@app.exception_handler(PermissionError)
async def perm_handler(_, exc):
    uid = os.getuid() if hasattr(os, "getuid") else "?"
    return JSONResponse({"detail": f"Permission denied writing {getattr(exc, 'filename', '') or 'a file'}. "
                         f"The app runs as user {uid}; check PUID/PGID in docker-compose.yml match the owner "
                         "of the project folder."}, status_code=500)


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


@app.patch("/api/items/{handle}")
def edit_item(handle: str, x: ItemEdit):
    try:
        if x.name is not None:
            P().rename(handle, x.name.strip() or "Untitled")
        if x.parent or x.direction:
            P().move(handle, parent=x.parent, direction=x.direction)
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
        raise HTTPException(400, "Format must be docx, pdf, md or txt")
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
    data = exporter.build(fmt, texts, info.get("name") or "Manuscript", info.get("author") or "", bool(number))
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
                p.write_doc(n["handle"], new_body)
                docs += 1; refs += hit
                changed.append({"handle": n["handle"], "hash": _hash(new_body)})
    return {"docs": docs, "refs": refs, "changed": changed}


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
    done = _chapters_done(p)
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
    s["words"] = max(0, P().novel_words() - s["startWords"])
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
    return {"root": PROJECTS_DIR, "projects": out}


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
    for f in ("app.js", "style.css"):
        v = int(os.path.getmtime(os.path.join(static, f)))
        html = html.replace(f"/static/{f}", f"/static/{f}?v={v}")
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/healthz")
def health():
    return {"ok": True}
