"""Scriptorium: a web front end for novelWriter projects."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from datetime import date, datetime

import gamify

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backup import Backups
from nwproject import CLASS_LABELS, Project, ReadOnlyError

PROJECT_DIR = os.environ.get("PROJECT_DIR", "/project")
BACKUP_DIR = os.environ.get("BACKUP_DIR", "/backups")
PASSWORD = os.environ.get("APP_PASSWORD", "")
HERE = os.path.dirname(os.path.abspath(__file__))

_project = None


def P() -> Project:
    """The project, loaded on first use. If it isn't there yet, explain instead of crashing."""
    global _project
    if _project is None:
        try:
            _project = Project(PROJECT_DIR)
        except FileNotFoundError:
            raise HTTPException(503, f"No novelWriter project found in {PROJECT_DIR}. Check the project "
                                     "folder in docker-compose.yml points at the folder that contains "
                                     "nwProject.nwx. This page will keep checking.") from None
    return _project


backups = Backups(PROJECT_DIR, BACKUP_DIR, os.environ.get("RCLONE_REMOTE"),
                  keep=int(os.environ.get("BACKUP_KEEP", "30")),
                  at=os.environ.get("BACKUP_TIME", "02:00"))
backups.start_scheduler()

app = FastAPI(title="Scriptorium", docs_url=None, redoc_url=None)


# ------------------------------------------------------------------ password (optional)
def _token() -> str:
    return hmac.new(PASSWORD.encode(), b"scriptorium", hashlib.sha256).hexdigest()


@app.middleware("http")
async def auth(request: Request, call_next):
    if PASSWORD and request.url.path not in ("/login",) and request.cookies.get("sc_auth") != _token():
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


# ------------------------------------------------------------------ documents
@app.get("/api/docs/{handle}")
def get_doc(handle: str):
    meta, body = P().read_doc(handle)
    idx = P().index()["docs"].get(handle, {})
    return {"handle": handle, "meta": meta, "text": body, "info": idx,
            "readOnly": P().desktop_open}


class DocBody(BaseModel):
    text: str


@app.put("/api/docs/{handle}")
def put_doc(handle: str, x: DocBody):
    counts = P().write_doc(handle, x.text)
    return {"counts": counts, "novelWords": P().novel_words()}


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
             chaptersDone=done)
    return g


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
    g["newAchievements"] = _new_achievements(g)
    return g


@app.get("/api/status")
def status():
    """Small summary for the header: today against goal, streak, level."""
    g = _progress()
    return {k: g[k] for k in ("today", "week", "month", "targets", "streak", "level", "nudge", "total",
                              "projectTarget")} | {"newAchievements": _new_achievements(g)}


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
        raise HTTPException(400, "No sprint running")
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
    return {"state": backups.state, "remote": backups.remote, "at": backups.at,
            "keep": backups.keep, "snapshots": backups.snapshots()[:50]}


@app.post("/api/backup")
def backup_now():
    backups.run()
    return backup_status()


@app.get("/api/backup/{name}")
def download_snapshot(name: str):
    if not re.fullmatch(r"[\w.\-]+\.zip", name):
        raise HTTPException(400, "bad name")
    p = os.path.join(BACKUP_DIR, name)
    if not os.path.exists(p):
        raise HTTPException(404, "not found")
    return FileResponse(p, filename=name)


# ------------------------------------------------------------------ front end
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")


@app.get("/")
def index_page():
    return FileResponse(os.path.join(HERE, "static", "index.html"))


@app.get("/healthz")
def health():
    return {"ok": True}
