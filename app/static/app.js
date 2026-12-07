"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = n => (n ?? 0).toLocaleString();

const S = { pid: new URLSearchParams(location.search).get("p") || localStorage.getItem("sc_pid") || null, project: null, index: null, sel: null, doc: null, dirty: false, saving: false, collapsed: new Set(JSON.parse(localStorage.getItem("sc_collapsed") || "[]")), view: "write" };
const ICONS = { NOVEL:"📖", PLOT:"🧭", CHARACTER:"👤", WORLD:"🗺️", TIMELINE:"⏳", OBJECT:"🔑", ENTITY:"🏛️", CUSTOM:"✳️", ARCHIVE:"🗄️", TRASH:"🗑️" };

// ------------------------------------------------------------- offline store
// Everything the app has read is kept in IndexedDB so it can be shown without a connection,
// and saves made offline wait in an "outbox" until the NAS can be reached again.
const DB = (() => {
  let dbp;
  const open = () => dbp ||= new Promise((res, rej) => {
    const r = indexedDB.open("scriptorium", 1);
    r.onupgradeneeded = () => { r.result.createObjectStore("cache"); r.result.createObjectStore("outbox"); };
    r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error);
  });
  const tx = async (store, mode, fn) => {
    const db = await open();
    return new Promise((res, rej) => {
      const t = db.transaction(store, mode); const q = fn(t.objectStore(store));
      t.oncomplete = () => res(q?.result); t.onerror = () => rej(t.error);
    });
  };
  const safe = p => p.catch(() => undefined);
  return {
    get: (st, k) => safe(tx(st, "readonly", o => o.get(k))),
    put: (st, k, v) => safe(tx(st, "readwrite", o => o.put(v, k))),
    putMany: (st, entries) => safe(tx(st, "readwrite", o => { for (const [k, v] of entries) o.put(v, k); })),
    del: (st, k) => safe(tx(st, "readwrite", o => o.delete(k))),
    all: async st => (await safe(tx(st, "readonly", o => o.getAll()))) || [],
  };
})();
const cacheKey = (path, pid = S.pid) => (pid || "") + "|" + path;
const outKey = (h, pid = S.pid) => (pid || "") + "|" + h;
const NO_CACHE = /^\/api\/(status|sprints|push|backup|offline-pack)/;
const DOWN = [502, 503, 504];

async function api(method, path, body) {
  const headers = body ? {"Content-Type":"application/json"} : {};
  if (S.pid) headers["X-Project"] = S.pid;
  let r;
  try { r = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined }); }
  catch { return offlineFallback(method, path); }
  if (DOWN.includes(r.status)) return offlineFallback(method, path);
  setOffline(false);
  if (r.status === 401) { location.href = "/login"; throw new Error("login"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  if (method === "GET" && !NO_CACHE.test(path)) {
    DB.put("cache", cacheKey(path, path === "/api/project" ? data.id : S.pid), data);
  }
  return data;
}
async function offlineFallback(method, path) {
  setOffline(true);
  if (method === "GET" && !NO_CACHE.test(path)) {
    const hit = await DB.get("cache", cacheKey(path));
    if (hit) return hit;
    throw new Error("You're offline, and this hasn't been saved on this device yet.");
  }
  throw new Error("You're offline. This needs a connection to the NAS.");
}

function setOffline(v) {
  const was = S.offline; S.offline = v;
  document.body.classList.toggle("offline", !!v);
  if (was && !v) syncOutbox();
  if (was !== v) updateOfflineBanner();
}
async function updateOfflineBanner() {
  const n = (await DB.all("outbox")).length, b = $("#offBanner");
  const ch = n === 1 ? "1 chapter" : `${n} chapters`;
  $("#hudOff").hidden = !S.offline;
  $("#hudOff").textContent = n ? `Offline · ${n} waiting` : "Offline";
  if (S.offline) b.innerHTML = `<b>Offline: can't reach the NAS.</b> <span>Your writing is saved on this device and syncs when you're back. Word counts and goals update after it syncs.${n ? ` ${ch} waiting.` : ""}</span>`;
  else if (n) b.textContent = `Back online: syncing ${ch} edited offline…`;
  b.hidden = !S.offline && !n; b.classList.toggle("sync", !S.offline);
}

// Download every document in the project so it can all be opened offline.
async function prefetchProject() {
  const pid = S.pid; if (!pid || S.offline) return;
  const last = +localStorage.getItem("sc_pack_" + pid) || 0;
  if (Date.now() - last < 5 * 60000) return;
  try {
    const r = await fetch("/api/offline-pack", { headers: { "X-Project": pid } });
    if (!r.ok) return;
    const { docs } = await r.json();
    await DB.putMany("cache", Object.entries(docs).map(([h, d]) => [cacheKey("/api/docs/" + h, pid), d]));
    localStorage.setItem("sc_pack_" + pid, Date.now());
    for (const v of ["/api/outline", "/api/characters", "/api/timeline", "/api/todos", "/api/goals", "/api/projects"]) await api("GET", v).catch(() => {});
  } catch {}
}

// Send saves made offline. If a chapter changed on the NAS in the meantime,
// the server keeps both: the offline version becomes a separate note beside it.
async function syncOutbox() {
  if (S.syncing) return; S.syncing = true;
  const synced = [], conflicts = [], failed = [];
  try {
    for (const it of await DB.all("outbox")) {
      if (it.pid === S.pid && S.doc?.handle === it.handle && S.dirty) continue; // the editor's own save covers it
      let r;
      try { r = await fetch("/api/docs/" + it.handle, { method: "PUT", headers: { "Content-Type": "application/json", "X-Project": it.pid }, body: JSON.stringify({ text: it.text, base: it.base, offline: true, pasted: it.pasted || 0 }) }); }
      catch { setOffline(true); break; }
      if (DOWN.includes(r.status)) { setOffline(true); break; }
      setOffline(false);
      const d = await r.json().catch(() => ({}));
      if (!r.ok) { failed.push(`${it.name}: ${d.detail || r.statusText}`); continue; }
      await DB.del("outbox", outKey(it.handle, it.pid));
      synced.push(it);
      if (d.conflict) conflicts.push(`"${it.name}" was changed on the NAS while you were offline, so your offline version was saved next to it as "${d.copyName}".`);
      else await DB.put("cache", cacheKey("/api/docs/" + it.handle, it.pid), { ...(await DB.get("cache", cacheKey("/api/docs/" + it.handle, it.pid)) || {}), handle: it.handle, text: it.text, hash: d.hash });
      if (it.pid === S.pid && S.doc?.handle === it.handle && !S.dirty) {
        if (d.conflict) await openDoc(it.handle); else S.doc.hash = d.hash;
      }
    }
  } finally { S.syncing = false; }
  updateOfflineBanner();
  if (synced.length && S.project) { await load().catch(() => {}); toast(`Synced ${synced.length} offline edit${synced.length > 1 ? "s" : ""}`); }
  if (conflicts.length) alert(conflicts.join("\n\n") + "\n\nNothing was lost. Compare the two and keep what you want.");
  if (failed.length) $("#offBanner").textContent = "Couldn't sync yet: " + failed.join("; "), $("#offBanner").hidden = false;
}
window.addEventListener("online", () => syncOutbox());
document.addEventListener("visibilitychange", () => { if (!document.hidden) syncOutbox(); });
setInterval(async () => { if ((await DB.all("outbox")).length) syncOutbox(); }, 20000);
function toast(msg) { $("#saveState").textContent = msg; }

// ------------------------------------------------------------- dialogs
function ask(title, html, focusSel) {
  return new Promise(res => {
    const d = $("#dlg"); $("#dlgTitle").textContent = title; $("#dlgBody").innerHTML = html;
    d.onclose = () => res(d.returnValue === "ok" ? d : null);
    d.showModal(); const f = focusSel && $(focusSel, d); if (f) { f.focus(); f.select?.(); }
  });
}
async function askText(title, value = "") {
  const d = await ask(title, `<input id="dlgIn" value="${esc(value)}">`, "#dlgIn");
  return d ? $("#dlgIn").value.trim() : null;
}

// ------------------------------------------------------------- load
async function load() {
  S.project = await api("GET", "/api/project");
  S.pid = S.project.id; localStorage.setItem("sc_pid", S.pid);
  S.index = await api("GET", "/api/index");
  $("#projName").textContent = S.project.name + " ▾";
  document.body.classList.toggle("nogame", !S.project.settings.gamify);
  document.title = S.project.name + " · Scriptorium";
  $("#roBanner").hidden = !S.project.readOnly;
  $("#wpBanner").hidden = !S.project.writeProblem; $("#wpBanner").textContent = S.project.writeProblem || "";
  $("#editor").readOnly = S.project.readOnly;
  renderProgress(S.project.novelWords);
  renderTree();
  if (S.view !== "write") showView(S.view);
}
function renderProgress(words) {
  const t = S.project.projectTarget;
  $("#progFill").style.width = t ? Math.min(100, words / t * 100) + "%" : "0";
  $("#progText").textContent = t ? `${fmt(words)} / ${fmt(t)} words` : `${fmt(words)} words`;
}

// ------------------------------------------------------------- tree
function findNode(h, nodes = S.project.tree) {
  for (const n of nodes) { if (n.handle === h) return n; const f = findNode(h, n.children); if (f) return f; }
  return null;
}
function rootOf(h) { const n = findNode(h); return n && findNode(n.root); }
function renderTree() {
  const out = [];
  const walk = (nodes, d, cls) => nodes.forEach(n => {
    const c = cls || n.class, hasKids = n.children.length > 0, col = S.collapsed.has(n.handle);
    const words = n.type === "FILE" ? (S.index.docs[n.handle]?.words ?? n.words) : "";
    const icon = n.type === "ROOT" ? ICONS[n.class] : n.type === "FOLDER" ? "📁" : (n.layout === "DOCUMENT" ? "📄" : "📝");
    out.push(`<div class="node ${n.type === "ROOT" ? "root" : ""} ${S.sel === n.handle ? "sel" : ""} ${n.active === false ? "inactive" : ""}" style="--d:${d}" data-h="${n.handle}">
      <span class="tw">${hasKids ? (col ? "▶" : "▼") : ""}</span><span class="ic">${icon}</span><span class="nm">${esc(n.name)}</span><span class="wc">${words ? fmt(words) : ""}</span></div>`);
    if (!col) walk(n.children, d + 1, c);
  });
  walk(S.project.tree, 0);
  $("#tree").innerHTML = out.join("");
}
$("#tree").addEventListener("click", e => {
  const el = e.target.closest(".node"); if (!el) return;
  const h = el.dataset.h, n = findNode(h);
  if (e.target.classList.contains("tw") || (n.type !== "FILE" && S.sel === h)) {
    S.collapsed.has(h) ? S.collapsed.delete(h) : S.collapsed.add(h);
    localStorage.setItem("sc_collapsed", JSON.stringify([...S.collapsed]));
  }
  select(h);
});
async function select(h, line) {
  const n = findNode(h); if (!n) return;
  if (S.dirty) await save();
  S.sel = h; renderTree();
  if (n.type === "FILE") { showView("write"); await openDoc(h, line); if (narrow()) setSide(false); }
}
function folderOptions(exclude) {
  const out = [];
  const walk = (nodes, d) => nodes.forEach(n => {
    if (n.handle === exclude) return;
    if (n.type !== "FILE") out.push(`<option value="${n.handle}">${"  ".repeat(d)}${esc(n.name)}</option>`);
    walk(n.children, d + 1);
  });
  walk(S.project.tree, 0); return out.join("");
}
function targetFolder() {
  const n = S.sel && findNode(S.sel);
  if (!n) return S.project.tree[0].handle;
  return n.type === "FILE" ? n.parent : n.handle;
}
async function guard(fn) { try { await fn(); } catch (e) { alert(e.message); } }
$("#tNewDoc").onclick = () => guard(async () => {
  const parent = targetFolder(); const root = rootOf(parent) || findNode(parent);
  const d = await ask("New document", `<input id="dlgIn" placeholder="Name">${root?.class === "NOVEL" ? `<label style="display:block;margin-top:8px"><input type="checkbox" id="dlgNote"> Make it a note (not part of the manuscript)</label>` : ""}`, "#dlgIn");
  if (!d || !$("#dlgIn").value.trim()) return;
  const layout = $("#dlgNote")?.checked ? "NOTE" : null;
  const r = await api("POST", "/api/items", { parent, name: $("#dlgIn").value.trim(), kind: "FILE", layout });
  await load(); select(r.handle);
});
$("#tNewFolder").onclick = () => guard(async () => {
  const name = await askText("New folder"); if (!name) return;
  const r = await api("POST", "/api/items", { parent: targetFolder(), name, kind: "FOLDER" });
  await load(); select(r.handle);
});
$("#tRename").onclick = () => guard(async () => {
  const n = S.sel && findNode(S.sel); if (!n) return;
  const name = await askText("Rename", n.name); if (!name) return;
  await api("PATCH", "/api/items/" + n.handle, { name }); await load();
  if (S.doc?.handle === n.handle) $("#docTitle").value = name;
});
$("#tUp").onclick = () => guard(async () => { if (S.sel) { await api("PATCH", "/api/items/" + S.sel, { direction: "up" }); await load(); } });
$("#tDown").onclick = () => guard(async () => { if (S.sel) { await api("PATCH", "/api/items/" + S.sel, { direction: "down" }); await load(); } });
$("#tMove").onclick = () => guard(async () => {
  if (!S.sel) return;
  const d = await ask("Move to folder", `<select id="dlgSel">${folderOptions(S.sel)}</select>`, "#dlgSel"); if (!d) return;
  await api("PATCH", "/api/items/" + S.sel, { parent: $("#dlgSel").value }); await load();
});
$("#tTrash").onclick = () => guard(async () => {
  const n = S.sel && findNode(S.sel); if (!n) return;
  if (!confirm(`Move "${n.name}" to Trash?`)) return;
  await api("DELETE", "/api/items/" + n.handle);
  if (S.doc?.handle === n.handle) closeDoc();
  await load();
});
$("#tExport").onclick = () => exportDialog();
const narrow = () => matchMedia("(max-width:900px)").matches;

// ------------------------------------------------------------- reader
async function viewDocs(handles, label) {
  if (S.dirty) await save();
  const num = JSON.parse(localStorage.getItem("sc_export") || '{"number":true}').number !== false;
  let r;
  try { r = await api("GET", "/api/preview?" + new URLSearchParams({ docs: handles.join(","), number: num ? 1 : 0 })); }
  catch (e) { return alert(e.message); }
  $("#rdTitle").textContent = label || r.title || "";
  $("#rdBody").innerHTML = r.html || "<p class='muted'>Nothing to show yet.</p>";
  S.readerDoc = handles.length === 1 ? handles[0] : r.first;
  $("#rdEdit").hidden = !S.readerDoc;
  document.body.classList.toggle("rd-light", localStorage.getItem("sc_reader") === "light");
  $("#reader").hidden = false; $("#reader").scrollTop = 0;
}
$("#rdClose").onclick = () => { $("#reader").hidden = true; };
$("#rdEdit").onclick = () => { $("#reader").hidden = true; if (S.readerDoc) select(S.readerDoc); };
$("#rdTheme").onclick = () => {
  const light = !document.body.classList.contains("rd-light");
  document.body.classList.toggle("rd-light", light); localStorage.setItem("sc_reader", light ? "light" : "dark");
};
document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("#reader").hidden) $("#reader").hidden = true; });

// ------------------------------------------------------------- export
async function exportDialog() {
  if (S.offline) return alert("Exporting needs a connection to the NAS.");
  if (S.dirty) await save();
  const rows = [];
  const walk = (nodes, d) => nodes.forEach(n => {
    if (n.type === "FILE") {
      if (n.layout === "DOCUMENT" && n.active !== false)
        rows.push(`<label class="exdoc" style="--d:${d}"><input type="checkbox" value="${n.handle}" checked> ${esc(n.name)}</label>`);
    } else rows.push(`<div class="exfolder" style="--d:${d}">${esc(n.name)}</div>`);
    walk(n.children, d + 1);
  });
  S.project.tree.filter(r => r.class === "NOVEL").forEach(r => walk(r.children, 0));
  const pref = JSON.parse(localStorage.getItem("sc_export") || '{"fmt":"docx","number":true}');
  $("#dlgOk").textContent = "Export";
  const d = await ask("Export", `
    <div class="exform">
      <label>Format <select id="exFmt">${[["docx", "Word (.docx)"], ["pdf", "PDF"], ["epub", "EPUB (e-readers, Kindle)"], ["md", "Markdown (.md)"], ["txt", "Plain text (.txt)"]]
        .map(([v, l]) => `<option value="${v}" ${pref.fmt === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      <label class="exchk"><input type="checkbox" id="exNum" ${pref.number ? "checked" : ""}> Number chapters (Chapter 1, Chapter 2…)</label>
      <div class="row exsel"><span>Chapters to include</span><button type="button" id="exView">👁 View</button><button type="button" id="exAll">All</button><button type="button" id="exNone">None</button></div>
      <div class="exlist">${rows.join("") || "<p class='muted'>No manuscript documents yet.</p>"}</div>
      <p class="muted exhint">Synopses, tags, comments and notes are left out. Each chapter starts on a new page.</p>
    </div>`);
  $("#dlgOk").textContent = "OK";
  if (!d) return;
  const fmtSel = $("#exFmt").value, number = $("#exNum").checked;
  const all = $$(".exlist input"), on = all.filter(c => c.checked).map(c => c.value);
  localStorage.setItem("sc_export", JSON.stringify({ fmt: fmtSel, number }));
  if (!on.length) return alert("Tick at least one chapter to export.");
  const q = new URLSearchParams({ fmt: fmtSel, number: number ? 1 : 0, docs: on.length === all.length ? "" : on.join(",") });
  toast("Exporting…");
  try {
    const r = await fetch("/api/export?" + q, { headers: { "X-Project": S.pid } });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    const cd = r.headers.get("Content-Disposition") || "";
    const m = cd.match(/filename\*=UTF-8''([^;]+)/) || cd.match(/filename="([^"]+)"/);
    const name = m ? decodeURIComponent(m[1]) : "manuscript." + fmtSel;
    const url = URL.createObjectURL(await r.blob());
    const a = document.createElement("a"); a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    toast("Exported " + name);
  } catch (e) { toast(""); alert("Export failed: " + (e.message === "Failed to fetch" ? "can't reach the NAS." : e.message)); }
}
document.addEventListener("click", e => {
  if (e.target.id === "exView") {
    const on = $$(".exlist input").filter(c => c.checked).map(c => c.value);
    if (!on.length) return alert("Tick at least one chapter to view.");
    localStorage.setItem("sc_export", JSON.stringify({ fmt: $("#exFmt").value, number: $("#exNum").checked }));
    $("#dlgOk").textContent = "OK"; $("#dlg").close("cancel");
    viewDocs(on, on.length === $$(".exlist input").length ? null : `${on.length} chapter${on.length > 1 ? "s" : ""}`);
    return;
  }
  if (e.target.id === "exAll" || e.target.id === "exNone") $$(".exlist input").forEach(c => c.checked = e.target.id === "exAll");
});

// Phones: when the on-screen keyboard opens, shrink the app to the visible area,
// and move the formatting bar to sit just above the keyboard.
function keyboardAware() {
  const vv = window.visualViewport; if (!vv) return;
  let full = Math.max(innerHeight, vv.height);
  const fit = () => {
    if (!narrow()) { document.body.classList.remove("vv", "kb"); return; }
    full = Math.max(full, innerHeight);
    document.body.classList.add("vv");
    document.documentElement.style.setProperty("--vvh", vv.height + "px");
    document.documentElement.style.setProperty("--vvtop", vv.offsetTop + "px");
    const kb = vv.height < full * 0.78 && document.activeElement === ed;
    document.body.classList.toggle("kb", kb);
    if (kb) requestAnimationFrame(() => { hl.scrollTop = ed.scrollTop; });
  };
  vv.addEventListener("resize", fit); vv.addEventListener("scroll", fit);
  addEventListener("orientationchange", () => { full = 0; setTimeout(fit, 300); });
  ed.addEventListener("focus", () => setTimeout(fit, 350));
  ed.addEventListener("blur", () => setTimeout(fit, 100));
  fit();
}
function setSide(open) {
  $("#side").classList.toggle("hide", !open);
  document.body.classList.toggle("side-open", open && narrow());
}
$("#menuBtn").onclick = () => setSide($("#side").classList.contains("hide"));
$("#sideClose").onclick = () => setSide(false);
$("#sideShade").onclick = () => setSide(false);
if (narrow()) setSide(false);

// ------------------------------------------------------------- editor
const ed = $("#editor");
function closeDoc() { S.doc = null; ed.value = ""; ed.disabled = true; $("#docTitle").value = ""; renderInfo(); renderHl?.(); }
async function openDoc(h, line) {
  const d = await api("GET", "/api/docs/" + h);
  const pending = await DB.get("outbox", outKey(h));
  if (pending) { d.text = pending.text; d.hash = pending.base; }
  S.doc = d; S.dirty = false;
  $("#docTitle").value = findNode(h)?.name || "";
  ed.disabled = false; ed.value = d.text; ed.readOnly = d.readOnly;
  toast(d.readOnly ? "Read-only" : pending ? "Edited offline, waiting to sync" : "");
  if (line) {
    const pos = d.text.split("\n").slice(0, line - 1).join("\n").length + 1;
    ed.focus(); ed.setSelectionRange(pos, pos);
    ed.scrollTop = Math.max(0, (line - 5) * 30);
  } else { ed.scrollTop = 0; }
  renderHl();
  S.docBase = countWords(d.text); S.novelBase = S.liveWords ?? S.project.novelWords;
  renderInfo(); updateCount();
}
// ------------------------------------------------------------- markup highlighting
// A coloured copy of the text sits behind the (transparent) text box, so typing,
// spell-check and mobile keyboards keep working as normal. Nothing changes width,
// so the caret always lines up.
const hl = $("#edHl"), edWrap = $("#edWrap");
function hlInline(s) {
  return s
    .replace(/(\*\*)(?=\S)(.+?)(?<=\S)(\*\*)/g, '<span class="mk">$1</span><span class="b">$2</span><span class="mk">$3</span>')
    .replace(/(^|[^\w*])(_)(?=\S)([^_\n]+?)(?<=\S)(_)(?!\w)/g, '$1<span class="mk">$2</span><span class="i">$3</span><span class="mk">$4</span>')
    .replace(/(~~)(?=\S)(.+?)(?<=\S)(~~)/g, '<span class="mk">$1</span><span class="s">$2</span><span class="mk">$3</span>')
    .replace(/(\[(?:\/?[bisu]|br|newpage|new page|vspace(?::\d+)?|field:[^\]]*|footnote:[^\]]*)\])/gi, '<span class="code">$1</span>')
    .replace(/^(&gt;&gt;)|(&lt;&lt;)$/g, m => `<span class="mk">${m}</span>`);
}
function hlLine(raw) {
  const s = esc(raw);
  let m;
  if ((m = s.match(/^(#{1,4}!?)(\s.*|)$/))) return `<span class="hd"><span class="mk">${m[1]}</span>${m[2]}</span>`;
  if ((m = s.match(/^(%\s*(?:synopsis|short)\s*:)(.*)$/i))) return `<span class="syn"><span class="k">${m[1]}</span>${m[2]}</span>`;
  if ((m = s.match(/^(%\s*todo\s*:?)(.*)$/i))) return `<span class="xtodo"><span class="k">${m[1]}</span>${m[2]}</span>`;
  if (s.startsWith("%")) return `<span class="cm">${s}</span>`;
  if ((m = s.match(/^(@\w+)(\s*:)(.*)$/))) {
    const isTag = m[1].toLowerCase() === "@tag";
    const vals = m[3].split(",").map(v => {
      const name = v.trim().split("|")[0].trim();
      const miss = !isTag && name && S.index && !S.index.tags[name.toLowerCase()];
      return name ? v.replace(esc(name), `<span class="t${miss ? " miss" : ""}">${esc(name)}</span>`) : v;
    }).join(",");
    return `<span class="kw"><span class="k">${m[1]}</span>${m[2]}${vals}</span>`;
  }
  return hlInline(s);
}
let hlFrame;
function renderHl() {
  cancelAnimationFrame(hlFrame);
  hlFrame = requestAnimationFrame(() => {
    if (F.open && F.rx) {
      // while finding: plain text with the matches marked (same widths, so they sit under the words)
      const v = ed.value; let out = "", last = 0;
      F.matches.forEach((m, i) => {
        out += esc(v.slice(last, m[0])) + `<mark${i === F.cur ? ' class="cur"' : ""}>${esc(v.slice(m[0], m[1]))}</mark>`;
        last = m[1];
      });
      hl.innerHTML = out + esc(v.slice(last)) + "\n​";
    } else {
      hl.innerHTML = ed.value.split("\n").map(hlLine).join("\n") + "\n​";
    }
    hl.scrollTop = ed.scrollTop;
  });
}
ed.addEventListener("scroll", () => { hl.scrollTop = ed.scrollTop; });
new ResizeObserver(() => { hl.scrollTop = ed.scrollTop; }).observe(ed);
function setHl(on) {
  edWrap.classList.toggle("hl", on); $("#hlBtn").classList.toggle("on", on);
  localStorage.setItem("sc_hl", on ? "1" : "0"); if (on) renderHl();
}
setHl(localStorage.getItem("sc_hl") !== "0");
keyboardAware();

// ------------------------------------------------------------- find and replace (this chapter)
const F = { open: false, rx: null, matches: [], cur: -1 };
function findRegex(q, cas, word) {
  if (!q) return null;
  let src = q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  if (word) src = `(?<![\\p{L}\\p{N}_])${src}(?![\\p{L}\\p{N}_])`;
  return new RegExp(src, "gu" + (cas ? "" : "i"));
}
function findCompute(keepFrom) {
  F.rx = findRegex($("#fQ").value, $("#fCase").classList.contains("on"), $("#fWord").classList.contains("on"));
  F.matches = [];
  if (F.rx) for (const m of ed.value.matchAll(F.rx)) { if (!m[0].length) break; F.matches.push([m.index, m.index + m[0].length]); }
  const from = keepFrom ?? ed.selectionStart;
  F.cur = F.matches.length ? Math.max(0, F.matches.findIndex(m => m[0] >= from)) : -1;
  if (F.cur < 0 && F.matches.length) F.cur = 0;
  findShow(false);
}
function findShow(scroll = true) {
  const n = F.matches.length, q = $("#fQ").value;
  $("#fCount").textContent = !q ? "" : n ? `${F.cur + 1} of ${n}` : "No matches";
  $("#fCount").classList.toggle("none", !!q && !n);
  edWrap.classList.toggle("finding", F.open && !!F.rx);
  renderHl();
  if (scroll && F.cur >= 0) requestAnimationFrame(() => requestAnimationFrame(() => {
    const m = hl.querySelector("mark.cur"); if (!m) return;
    const top = m.offsetTop - ed.clientHeight / 3;
    if (m.offsetTop < ed.scrollTop + 20 || m.offsetTop > ed.scrollTop + ed.clientHeight - 60) ed.scrollTop = Math.max(0, top);
    const [a, b] = F.matches[F.cur]; ed.setSelectionRange(a, b);
  }));
}
function findStep(d) {
  if (!F.matches.length) return;
  F.cur = (F.cur + d + F.matches.length) % F.matches.length; findShow();
}
function findOpen(withReplace, q) {
  if (!S.doc) return;
  F.open = true; $("#findBar").hidden = false;
  if (withReplace != null) { $("#fRepRow").hidden = !withReplace; $("#fRepTog").classList.toggle("on", withReplace); }
  const sel = ed.value.slice(ed.selectionStart, ed.selectionEnd);
  if (q != null) $("#fQ").value = q; else if (sel && !sel.includes("\n") && sel.length < 80) $("#fQ").value = sel;
  findCompute(); $("#fQ").focus(); $("#fQ").select();
  if (F.cur >= 0) findShow();
}
function findClose() {
  F.open = false; $("#findBar").hidden = true; edWrap.classList.remove("finding"); renderHl();
  const m = F.matches[F.cur]; ed.focus(); if (m) ed.setSelectionRange(m[0], m[1]);
}
function findReplaceOne() {
  if (ed.readOnly || F.cur < 0) return;
  const [a, b] = F.matches[F.cur], r = $("#fR").value;
  edit(a, b, r, a + r.length);
  findCompute(a + r.length); findShow(); $("#fR").focus();
}
function findReplaceAll() {
  if (ed.readOnly || !F.matches.length) return;
  const n = F.matches.length, r = $("#fR").value;
  const text = ed.value.replace(F.rx, () => r);
  edit(0, ed.value.length, text, 0);        // one step, so Ctrl+Z undoes it
  findCompute(0); toast(`Replaced ${n}`); $("#fR").focus();
}
$("#findBtn").onclick = () => F.open ? findClose() : findOpen();
$("#fClose").onclick = findClose;
$("#fNext").onclick = () => findStep(1);
$("#fPrev").onclick = () => findStep(-1);
$("#fRep").onclick = findReplaceOne;
$("#fAll").onclick = findReplaceAll;
$("#fBook").onclick = () => { $("#sQ").value = $("#fQ").value; $("#sR").value = $("#fR").value;
  $("#sCase").checked = $("#fCase").classList.contains("on"); $("#sWord").checked = $("#fWord").classList.contains("on");
  showView("search").then(() => { if ($("#sQ").value) runSearch(); }); };
$$("#findBar .tog").forEach(b => b.onclick = () => {
  b.classList.toggle("on");
  if (b.id === "fRepTog") { $("#fRepRow").hidden = !b.classList.contains("on"); if (!$("#fRepRow").hidden) $("#fR").focus(); }
  else findCompute(F.matches[F.cur]?.[0]);
});
$("#findBar").addEventListener("mousedown", e => { if (e.target.closest("button")) e.preventDefault(); });
$("#fQ").addEventListener("input", () => findCompute(F.matches[F.cur]?.[0] ?? ed.selectionStart));
$("#findBar").addEventListener("keydown", e => {
  if (e.key === "Escape") { e.preventDefault(); findClose(); }
  else if (e.key === "Enter" && e.target.id === "fQ") { e.preventDefault(); findStep(e.shiftKey ? -1 : 1); }
  else if (e.key === "Enter" && e.target.id === "fR") { e.preventDefault(); (e.ctrlKey || e.metaKey) ? findReplaceAll() : findReplaceOne(); }
});
ed.addEventListener("input", () => { if (F.open) findCompute(F.matches[F.cur]?.[0]); });
document.addEventListener("keydown", e => {
  if (!(e.ctrlKey || e.metaKey) || e.altKey || S.view !== "write" || !S.doc) return;
  const k = e.key.toLowerCase();
  if (k === "f" && !e.shiftKey) { e.preventDefault(); findOpen(); }
  else if (k === "h") { e.preventDefault(); findOpen(true); }
  else if (k === "f" && e.shiftKey) { e.preventDefault(); $("#fBook").onclick(); }
});

// ------------------------------------------------------------- search the whole book
async function runSearch() {
  const q = $("#sQ").value; if (!q) { $("#sResults").innerHTML = ""; return; }
  if (S.dirty) await save();
  const p = new URLSearchParams({ q, case: $("#sCase").checked ? 1 : 0, word: $("#sWord").checked ? 1 : 0, scope: $("#sScope").value });
  let r;
  try { r = await api("GET", "/api/search?" + p); }
  catch (e) { $("#sResults").innerHTML = `<p class="muted">${esc(S.offline ? "Searching the whole book needs a connection to the NAS. Find in a chapter (🔍) still works offline." : e.message)}</p>`; return; }
  S.search = { q, r, opts: { case: $("#sCase").checked, word: $("#sWord").checked } };
  $("#sRep").disabled = !r.total;
  if (!r.total) { $("#sResults").innerHTML = `<p class="muted">No matches for “${esc(q)}”.</p>`; return; }
  $("#sResults").innerHTML = `<p class="muted">${fmt(r.total)}${r.more ? "+" : ""} match${r.total > 1 ? "es" : ""} in ${r.results.length} document${r.results.length > 1 ? "s" : ""}</p>` +
    r.results.map(d => `<div class="sdoc"><div class="sdocname"><a data-open="${d.handle}">${esc(d.name)}</a> <span class="muted">${d.hits.length}${d.layout === "NOTE" ? " · note" : ""}</span></div>` +
      d.hits.map(h => `<div class="shit" data-h="${d.handle}" data-line="${h.line}" data-col="${h.col}" data-len="${h.len}"><span class="sln">${h.line}</span><span class="stx">${h.cut ? "…" : ""}${esc(h.before)}<mark>${esc(h.match)}</mark>${esc(h.after)}</span></div>`).join("") + `</div>`).join("");
}
$("#sGo").onclick = runSearch;
$("#sQ").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); runSearch(); } });
["#sCase", "#sWord", "#sScope"].forEach(id => $(id).addEventListener("change", () => $("#sQ").value && runSearch()));
$("#sResults").addEventListener("click", async e => {
  const hit = e.target.closest(".shit");
  if (!hit) return;
  const { h, line, col, len } = hit.dataset;
  await select(h, +line);
  const start = ed.value.split("\n").slice(0, line - 1).join("\n").length + (line > 1 ? 1 : 0) + +col;
  $("#fCase").classList.toggle("on", S.search.opts.case); $("#fWord").classList.toggle("on", S.search.opts.word);
  const rep = $("#sR").value; if (rep) $("#fR").value = rep;
  ed.setSelectionRange(start, start + +len);
  findOpen(!!rep, S.search.q); findCompute(start); findShow();
});
$("#sRep").onclick = async () => {
  const s = S.search; if (!s) return;
  const repl = $("#sR").value;
  const rows = s.r.results.map(d => `<label class="exdoc"><input type="checkbox" value="${d.handle}" checked> ${esc(d.name)} <span class="muted">(${d.hits.length})</span></label>`).join("");
  $("#dlgOk").textContent = "Replace";
  const ok = await ask("Replace across the book", `<div class="exform">
    <p>Replace every “<b>${esc(s.q)}</b>” with “<b>${esc(repl)}</b>”${repl ? "" : " (nothing, so the matches are deleted)"} in:</p>
    <div class="exlist">${rows}</div>
    <p class="muted exhint">This changes the files on the NAS straight away. Each chapter keeps working with novelWriter. To undo, search for the new text and replace it back.</p></div>`);
  $("#dlgOk").textContent = "OK";
  if (!ok) return;
  const handles = $$("#dlgBody .exlist input").filter(c => c.checked).map(c => c.value);
  if (!handles.length) return;
  try {
    if (S.dirty) await save();
    const r = await api("POST", "/api/replace", { q: s.q, repl, case: s.opts.case, word: s.opts.word, handles });
    toast(`Replaced ${r.replacements} in ${r.docs} document${r.docs === 1 ? "" : "s"}`);
    for (const c of r.changed) DB.del("cache", cacheKey("/api/docs/" + c.handle));
    if (S.doc && r.changed.some(c => c.handle === S.doc.handle)) await openDoc(S.doc.handle);
    await load(); runSearch();
  } catch (e) { alert("Replace failed: " + e.message); }
};

// ------------------------------------------------------------- formatting toolbar
function edit(start, end, text, selStart, selEnd) {
  // replace a range in a way the browser's undo (Ctrl+Z) remembers
  ed.focus(); ed.setSelectionRange(start, end);
  if (!document.execCommand || !document.execCommand("insertText", false, text)) {
    ed.setRangeText(text, start, end, "end"); ed.dispatchEvent(new Event("input"));
  }
  if (selStart != null) ed.setSelectionRange(selStart, selEnd ?? selStart);
}
function wrap(mark) {
  const a = ed.selectionStart, b = ed.selectionEnd, v = ed.value, sel = v.slice(a, b), n = mark.length;
  if (sel.startsWith(mark) && sel.endsWith(mark) && sel.length >= 2 * n)           // selection includes the marks: remove
    return edit(a, b, sel.slice(n, -n), a, b - 2 * n);
  if (v.slice(a - n, a) === mark && v.slice(b, b + n) === mark)                     // marks just outside: remove
    return edit(a - n, b + n, sel, a - n, b - n);
  edit(a, b, mark + sel + mark, a + n, b + n);
}
function lineBounds(pos) {
  const v = ed.value, s = v.lastIndexOf("\n", pos - 1) + 1, e = v.indexOf("\n", pos);
  return [s, e < 0 ? v.length : e];
}
const PREFIX = /^(#{1,4}!?\s*|%\s*(?:synopsis|short)\s*:\s*|%\s*todo\s*:?\s*|%\s*)/i;
function setLinePrefix(prefix) {
  const [s, e] = lineBounds(ed.selectionStart), line = ed.value.slice(s, e);
  const cur = (line.match(PREFIX) || [""])[0], body = line.slice(cur.length);
  const next = cur.trim().toLowerCase() === prefix.trim().toLowerCase() ? "" : prefix;   // same again = remove
  edit(s, e, next + body, s + next.length + body.length);
}
function insertLine(text, cursorOffset) {
  const [s, e] = lineBounds(ed.selectionStart), line = ed.value.slice(s, e);
  if (!line.trim()) return edit(s, e, text, s + (cursorOffset ?? text.length));
  edit(e, e, "\n" + text, e + 1 + (cursorOffset ?? text.length));
}
const FMT = {
  bold: () => wrap("**"), italic: () => wrap("_"), strike: () => wrap("~~"),
  h1: () => setLinePrefix("# "), h2: () => setLinePrefix("## "), h3: () => setLinePrefix("### "), h2u: () => setLinePrefix("##! "),
  synopsis: () => { const m = ed.value.match(/^%\s*synopsis\s*:.*$/im); if (m) { const i = ed.value.indexOf(m[0]) + m[0].length; ed.focus(); ed.setSelectionRange(i, i); } else insertLine("%Synopsis: "); },
  todo: () => insertLine("%TODO: "),
  comment: () => setLinePrefix("% "),
  target: () => { const m = ed.value.match(/^%\s*target\s*:.*$/im); if (m) { const i = ed.value.indexOf(m[0]); ed.focus(); ed.setSelectionRange(i, i + m[0].length); } else insertLine("% Target: 3600 words", 10); },
  tag: () => openTagMenu(),
  hl: () => setHl(!edWrap.classList.contains("hl")),
};
$("#fmtBar").addEventListener("mousedown", e => { if (e.target.closest("button")) e.preventDefault(); }); // keep the selection
$("#fmtBar").addEventListener("click", e => {
  const b = e.target.closest("[data-fmt]"); if (!b) return;
  if (b.dataset.fmt !== "hl" && (!S.doc || ed.readOnly)) return;
  FMT[b.dataset.fmt]();
});
ed.addEventListener("keydown", e => {
  if (!(e.ctrlKey || e.metaKey) || ed.readOnly) return;
  const k = e.key.toLowerCase();
  const map = e.altKey ? { "1": "h1", "2": "h2", "3": "h3" } : { b: "bold", i: "italic", d: "strike", "/": "comment" };
  const f = map[k]; if (f) { e.preventDefault(); FMT[f](); }
});

// tag picker: pick a keyword, then one of your tags; adds to that keyword's line or makes a new one
const KW = [["@pov", "POV", "CHARACTER"], ["@focus", "Focus", "CHARACTER"], ["@char", "Characters", "CHARACTER"], ["@plot", "Plot", "PLOT"],
            ["@location", "Location", "WORLD"], ["@object", "Object", "OBJECT"], ["@time", "Timeline", "TIMELINE"], ["@entity", "Organisation", "ENTITY"]];
function openTagMenu() {
  const m = $("#tagMenu"), tags = Object.values(S.index.tags);
  const isNote = S.index.docs[S.doc.handle]?.layout === "NOTE";
  m.innerHTML = (isNote ? `<h5>This note</h5><span class="chip" data-kw="@tag" data-t="">@tag: (name this note)</span>` : "") +
    KW.map(([kw, label, cls]) => { const ts = tags.filter(t => t.class === cls); return ts.length ? `<h5>${label} <span class="muted">${kw}</span></h5>${ts.map(t => `<span class="chip" data-kw="${kw}" data-t="${esc(t.tag)}">${esc(t.tag)}</span>`).join("")}` : ""; }).join("") ||
    `<p class="muted" style="padding:6px">No tags yet. Give a character or plot note a line like <code>@tag: Name</code>.</p>`;
  const r = $("#fmtBar [data-fmt=tag]").getBoundingClientRect();
  m.style.left = Math.max(8, Math.min(r.left, innerWidth - 260)) + "px"; m.style.top = (r.bottom + 6) + "px";
  m.hidden = false;
}
document.addEventListener("click", e => {
  const m = $("#tagMenu"); if (m.hidden) return;
  const c = e.target.closest("#tagMenu [data-kw]");
  if (c) { addTag(c.dataset.kw, c.dataset.t); m.hidden = true; return; }
  if (!e.target.closest("#tagMenu") && !e.target.closest("[data-fmt=tag]")) m.hidden = true;
});
function addTag(kw, tag) {
  const re = new RegExp("^" + kw + "\\s*:(.*)$", "im"), v = ed.value, found = v.match(re);
  if (found && tag) {
    const vals = found[1].split(",").map(x => x.trim()).filter(Boolean);
    if (vals.some(x => x.toLowerCase() === tag.toLowerCase())) return;
    const i = v.indexOf(found[0]);
    const line = `${kw}: ${[...vals, tag].join(", ")}`;
    return edit(i, i + found[0].length, line, i + line.length);
  }
  // new keyword line: after the last existing @ line, else after the synopsis/heading at the top
  const lines = v.split("\n"); let at = -1;
  lines.forEach((l, n) => { if (/^@\w+\s*:/.test(l)) at = n; });
  if (at < 0) lines.forEach((l, n) => { if (at < 0 && n < 8 && /^(#|%\s*synopsis)/i.test(l)) at = n; });
  if (at < 0) at = 0;
  const pos = lines.slice(0, at + 1).join("\n").length;
  const text = `\n${kw}: ${tag}`;
  edit(pos, pos, text, pos + text.length);
}

let saveTimer;
ed.addEventListener("input", () => {
  if (!S.doc) return;
  S.dirty = true; toast("Unsaved…"); updateCount(); if (edWrap.classList.contains("hl")) renderHl();
  clearTimeout(saveTimer); saveTimer = setTimeout(save, 1500);
});
document.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); save(); }
  if (e.key === "Escape" && document.body.classList.contains("focus")) document.body.classList.remove("focus");
});
window.addEventListener("beforeunload", e => { if (S.dirty) { save(); e.preventDefault(); } });
async function save() {
  if (!S.doc || !S.dirty || S.saving) return;
  S.saving = true; clearTimeout(saveTimer);
  const text = ed.value, h = S.doc.handle, base = S.doc.hash;
  try {
    const pasted = S.pasted || 0; S.pasted = 0;
    let r;
    try { r = await api("PUT", "/api/docs/" + h, { text, base, pasted }); }
    catch (e) { S.pasted += pasted; throw e; }
    await DB.del("outbox", outKey(h));
    if (r.conflict) {
      S.dirty = false;
      alert(`"${findNode(h)?.name}" was changed somewhere else (another device or the desktop app) since you opened it.\n\nYour version was saved next to it as "${r.copyName}". Nothing was lost; it's open now so you can carry on.`);
      await load(); await select(r.copy); updateOfflineBanner();
      return;
    }
    if (S.doc?.handle === h) S.doc.hash = r.hash;
    DB.put("cache", cacheKey("/api/docs/" + h), { ...S.doc, text, hash: r.hash });
    if (S.doc?.handle === h && ed.value === text) S.dirty = false;
    toast("Saved " + new Date().toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"}));
    renderProgress(r.novelWords); S.liveWords = r.novelWords;
    if (S.doc?.handle === h) { S.docBase = countWords(text); S.novelBase = r.novelWords; }
    S.index = await api("GET", "/api/index");
    refreshHud();
    renderTree(); renderInfo();
  } catch (e) {
    if (S.offline) {
      const prev = await DB.get("outbox", outKey(h));
      await DB.put("outbox", outKey(h), { pid: S.pid, handle: h, name: findNode(h)?.name || "Untitled", text, base: prev ? prev.base : base, time: Date.now(), pasted: (prev?.pasted || 0) + (S.pasted || 0) });
      S.pasted = 0;
      if (S.doc?.handle === h && ed.value === text) S.dirty = false;
      toast("Saved locally " + new Date().toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"}));
      updateOfflineBanner();
    } else toast("Not saved: " + e.message);
  }
  finally { S.saving = false; if (S.dirty) saveTimer = setTimeout(save, 1500); }
}
// Text pasted in from elsewhere isn't writing, so it's left out of today's count. Moving your own
// text around (cut or copy here, then paste) still counts as normal.
ed.addEventListener("cut", () => { S.clip = ed.value.slice(ed.selectionStart, ed.selectionEnd); });
ed.addEventListener("copy", () => { S.clip = ed.value.slice(ed.selectionStart, ed.selectionEnd); });
ed.addEventListener("paste", e => {
  const t = e.clipboardData?.getData("text/plain") || "";
  if (!t.trim() || (S.clip && t.trim() === S.clip.trim())) return;
  const n = countWords(t);
  if (n >= 15) { S.pasted = (S.pasted || 0) + n; if (S.sprint) S.sprint.pasted = (S.sprint.pasted || 0) + n; }
});

function countWords(t) {
  let n = 0;
  for (let line of t.split("\n")) {
    line = line.trim();
    if (!line || line.startsWith("%") || line.startsWith("@")) continue;
    line = line.replace(/^#+!?\s*/, "").replace(/\[[^\]]*\]/g, " ").replace(/[*_~=]{1,2}|<<|>>/g, "");
    n += line.split(/\s+|—|–/).filter(w => /\w/.test(w)).length;
  }
  return n;
}
function updateCount() {
  const w = S.doc ? countWords(ed.value) : 0;
  if (S.doc && S.docBase != null) S.liveWords = S.novelBase + w - S.docBase;
  $("#docWords").textContent = S.doc ? `${fmt(w)} words` : "";
  const m = ed.value.match(/^%\s*target\s*:\s*\D*?([\d,]+)/im);
  const t = m ? parseInt(m[1].replace(/,/g, "")) : null;
  $("#docTarget").textContent = t ? `target ${fmt(t)} (${Math.round(w / t * 100)}%)` : "";
  $("#iTargetFill").style.width = t ? Math.min(100, w / t * 100) + "%" : "0";
  $("#iTarget").textContent = t ? `${fmt(w)} of ${fmt(t)} words` : "No target. Add a line like: % Target: 3600 words";
}
$("#viewBtn").onclick = () => { if (S.doc) viewDocs([S.doc.handle], findNode(S.doc.handle)?.name); };
$("#focusBtn").onclick = () => document.body.classList.toggle("focus");

// ------------------------------------------------------------- info panel
function tagChip(name, kw) {
  const t = S.index.tags[name.toLowerCase()];
  return `<span class="chip ${t ? "" : "miss"}" ${t ? `data-open="${t.handle}"` : `title="No note has @tag: ${esc(name)}"`}>${kw ? `<span class="k">${esc(kw.slice(1))}</span>` : ""}${esc(name)}</span>`;
}
function renderInfo() {
  const d = S.doc && S.index.docs[S.doc.handle];
  $("#iSyn").textContent = d?.synopsis || "—";
  $("#iRefs").innerHTML = d && Object.keys(d.refs).length ? Object.entries(d.refs).map(([k, vs]) => vs.map(v => tagChip(v, k)).join("")).join("") : "—";
  const used = d ? d.tags.flatMap(t => (S.index.tags[t.toLowerCase()]?.usedIn || [])) : [];
  $("#iUsed").innerHTML = used.length ? used.map(u => `<div><a data-open="${u.handle}">${esc(u.name)}</a> <span class="muted">${esc(u.keyword.slice(1))}</span></div>`).join("") : (d?.tags.length ? "Not referenced yet" : "—");
  $("#iTodos").innerHTML = d?.todos.length ? d.todos.map(t => `<div><a data-open="${d.handle}" data-line="${t.line}">${esc(t.text || "(blank)")}</a></div>`).join("") : "—";
  const groups = {};
  Object.values(S.index.tags).forEach(t => (groups[t.class] ||= []).push(t));
  $("#iTags").innerHTML = Object.entries(groups).map(([c, ts]) => `<div style="margin-bottom:6px"><span class="muted">${esc(S.project.labels[c] || c)}:</span> ${ts.map(t => `<span class="chip" data-insert="${esc(t.tag)}">${esc(t.tag)}</span>`).join("")}</div>`).join("") || "<span class='muted'>No tags yet. Add @tag: Name to a character or plot note.</span>";
}
document.addEventListener("click", e => {
  const o = e.target.closest("[data-open]");
  if (o) { e.preventDefault(); select(o.dataset.open, o.dataset.line ? +o.dataset.line : undefined); return; }
  const ins = e.target.closest("[data-insert]");
  if (ins && S.doc && !ed.readOnly) {
    const s = ed.selectionStart, v = ed.value, txt = ins.dataset.insert;
    ed.value = v.slice(0, s) + txt + v.slice(ed.selectionEnd);
    ed.focus(); ed.setSelectionRange(s + txt.length, s + txt.length);
    ed.dispatchEvent(new Event("input"));
  }
});

// ------------------------------------------------------------- views
$$("#tabs button").forEach(b => b.onclick = () => showView(b.dataset.view));
async function showView(v) {
  if (S.dirty) await save();
  S.view = v;
  $$("#tabs button").forEach(b => b.classList.toggle("on", b.dataset.view === v));
  $$(".view").forEach(s => s.classList.toggle("on", s.id === "view-" + v));
  $("#info").style.display = v === "write" ? "" : "none";
  if (location.hash.slice(1) !== v) history.replaceState(null, "", v === "write" ? location.pathname : "#" + v);
  if (v === "search") setTimeout(() => $("#sQ").focus(), 50);
  const fn = { outline: renderOutline, characters: renderChars, timeline: renderTimeline, todos: renderTodos, goals: renderGoals, sprint: renderSprint, settings: renderSettings, projects: renderProjects }[v];
  if (fn) guard(fn);
}

async function renderOutline() {
  const rows = await api("GET", "/api/outline");
  const asTable = localStorage.getItem("sc_outline") === "table" && !narrow();
  const toggle = `<div class="row" style="justify-content:flex-end;gap:8px;margin:-6px 0 10px"><button class="olExport">⤓ Export…</button>${narrow() ? "" : `<button id="olToggle">${asTable ? "Card view" : "Table view"}</button>`}</div>`;
  const words = r => `${fmt(r.words)}${r.target ? ` / ${fmt(r.target)}` : ""} words`;
  const bar = r => r.target ? `<div class="bar"><div style="width:${pct(r.words, r.target)}%"></div></div>` : "";
  if (asTable) {
    $("#outline").innerHTML = toggle + `<table><tr><th>Chapter</th><th>Synopsis</th><th>POV</th><th>Words</th><th>To-dos</th></tr>${rows.map(r => {
      if (r.level === 1) return `<tr class="lvl1"><td colspan="5"><a data-open="${r.handle}">${esc(r.title)}</a></td></tr>`;
      return `<tr><td><a data-open="${r.handle}">${esc(r.name)}</a></td><td class="syn">${esc(r.synopsis) || "<span class='muted'>—</span>"}</td>
        <td>${(r.refs["@pov"] || []).map(p => tagChip(p)).join("")}</td><td>${words(r)}${bar(r)}</td><td>${r.todos || ""}</td></tr>`;
    }).join("")}</table>`;
  } else {
    // group chapters under their part headings, as cards like the Characters page
    const groups = []; let cur = { title: null, items: [] };
    rows.forEach(r => { if (r.level === 1) { if (cur.title || cur.items.length) groups.push(cur); cur = { title: r.title, handle: r.handle, items: [] }; } else cur.items.push(r); });
    groups.push(cur);
    $("#outline").innerHTML = toggle + groups.filter(g => g.title || g.items.length).map(g => `
      ${g.title ? `<h3 class="olpart"><a data-open="${g.handle}">${esc(g.title)}</a> <span class="muted">· ${g.items.length} chapters · ${fmt(g.items.reduce((a, r) => a + r.words, 0))} words</span></h3>` : ""}
      <div class="cards">${g.items.map(r => `<div class="card olcard" data-open="${r.handle}">
        <h4>${esc(r.title || r.name)}</h4>
        <div class="tag">${[...(r.refs["@pov"] || []).map(p => "POV " + esc(p)), ...(r.refs["@time"] || []).map(esc)].join(" · ") || "&nbsp;"}</div>
        <p>${esc(r.synopsis) || "<span class='muted'>No synopsis yet</span>"}</p>
        <div class="olfoot"><span>${words(r)}</span>${r.todos ? `<span>☑ ${r.todos} to-do${r.todos > 1 ? "s" : ""}</span>` : ""}</div>${bar(r)}
      </div>`).join("")}</div>`).join("");
  }
  $$(".olExport").forEach(b => b.onclick = exportDialog);
  $("#olToggle") && ($("#olToggle").onclick = () => { localStorage.setItem("sc_outline", asTable ? "cards" : "table"); renderOutline(); });
}

const CHAR_FIELDS = ["Summary", "Role", "Appearance", "Personality", "Backstory", "Motivation", "Arc", "Relationships", "Notes"];
async function renderChars() {
  const cs = await api("GET", "/api/characters");
  S.chars = cs;
  $("#chars").innerHTML = `<div class="cards">${cs.map((c, i) => `<div class="card" data-ci="${i}"><h4>${esc(c.name)}</h4><div class="tag">${c.tag ? "@" + esc(c.tag) : "no tag"} · in ${c.appearsIn.length} chapters</div><p>${esc(c.sections.Summary || c.sections.Role || "")}</p></div>`).join("")}</div>` || "<p class='muted'>No character notes yet.</p>";
  $$(".card", $("#chars")).forEach(el => el.onclick = () => editChar(S.chars[+el.dataset.ci]));
}
function editChar(c) {
  const fields = [...new Set([...CHAR_FIELDS, ...Object.keys(c.sections)])];
  $("#chars").innerHTML = `<div class="charform">
    <div class="row"><button id="cBack">← All characters</button><button id="cSave">Save</button><button id="cOpen">Open as text</button><span id="cMsg" class="muted"></span></div>
    <div class="row"><label style="flex:2">Name<input id="cName" value="${esc(c.name)}"></label><label style="flex:1">Tag (used in @pov/@char)<input id="cTag" value="${esc(c.tag)}"></label></div>
    ${fields.map(f => `<label>${esc(f)}<textarea data-f="${esc(f)}">${esc(c.sections[f] || "")}</textarea></label>`).join("")}
    <div><h3>Appears in</h3>${c.appearsIn.map(u => `<a data-open="${u.handle}">${esc(u.name)}</a> <span class="muted">${esc(u.keyword.slice(1))}</span>`).join(" · ") || "<span class='muted'>Not referenced yet</span>"}</div></div>`;
  $("#cBack").onclick = renderChars;
  $("#cOpen").onclick = () => select(c.handle);
  $("#cSave").onclick = () => guard(async () => {
    const name = $("#cName").value.trim() || "Unnamed", tag = $("#cTag").value.trim().replace(/\s+/g, "");
    let md = `# ${name}\n\n${tag ? `@tag: ${tag}\n\n` : ""}`;
    $$("textarea[data-f]").forEach(t => {
      const v = t.value.trim(); if (!v) return;
      md += t.dataset.f === "Summary" ? v + "\n\n" : `## ${t.dataset.f}\n\n${v}\n\n`;
    });
    await api("PUT", "/api/docs/" + c.handle, { text: md });
    const oldName = findNode(c.handle)?.name;
    if (oldName !== name) await api("PATCH", "/api/items/" + c.handle, { name });
    let msg = "Saved";
    if (c.tag && tag && c.tag !== tag) {
      // the tag changed: move every @pov/@char… reference over to it
      const r = await api("POST", "/api/rename-tag", { old: c.tag, new: tag });
      for (const x of r.changed) DB.del("cache", cacheKey("/api/docs/" + x.handle));
      if (S.doc && r.changed.some(x => x.handle === S.doc.handle) && !S.dirty) await openDoc(S.doc.handle);
      if (r.refs) msg = `Saved. Updated ${r.refs} reference${r.refs > 1 ? "s" : ""} in ${r.docs} document${r.docs > 1 ? "s" : ""} from @${c.tag} to @${tag}.`;
    }
    await load(); $("#cMsg").textContent = msg;
    c.name = name; c.tag = tag;
    if (oldName && oldName !== name && confirm(`Also change “${oldName}” to “${name}” in your story text?\n\nYou'll see every match in the book first, and choose which chapters to change.`)) {
      $("#sQ").value = oldName; $("#sR").value = name; $("#sCase").checked = true; $("#sWord").checked = true; $("#sScope").value = "all";
      await showView("search"); runSearch();
    }
  });
}
$("#newChar").onclick = () => guard(async () => {
  const root = S.project.tree.find(r => r.class === "CHARACTER"); if (!root) return alert("No Characters folder");
  const name = await askText("New character name"); if (!name) return;
  const tag = name.replace(/[^\w]/g, "");
  await api("POST", "/api/items", { parent: root.handle, name, kind: "FILE" });
  await load(); const cs = await api("GET", "/api/characters");
  const c = cs.find(x => x.name === name); if (c) { c.tag = c.tag || tag; editChar(c); }
});

async function renderTimeline() {
  const t = await api("GET", "/api/timeline");
  $("#timeline").innerHTML = (t.lanes.length ? `<div class="lanes">${t.lanes.map(l => `<div class="lane"><h4><a data-open="${l.handle}">${esc(l.name)}</a></h4><div class="desc">@${esc(l.tag)} · ${esc(l.description)}</div>
     ${l.chapters.map(c => `<div class="ev" data-open="${c.handle}"><b>${esc(c.title)}</b>${c.pov ? ` <span class="muted">· ${esc(c.pov)}</span>` : ""}<div>${esc(c.synopsis)}</div></div>`).join("") || "<div class='muted'>No chapters tagged yet</div>"}</div>`).join("")}</div>`
    : `<p class="muted">Add notes to the Timeline folder with <code>@tag: Year1</code>, then tag chapters with <code>@time: Year1</code>.</p>`)
    + (t.unplaced.length ? `<h3>Not on the timeline yet</h3>${t.unplaced.map(u => `<span class="chip" data-open="${u.handle}">${esc(u.title)}</span>`).join("")}` : "");
}

async function renderTodos() {
  const t = await api("GET", "/api/todos");
  const docs = [];
  const walk = ns => ns.forEach(n => { if (n.type === "FILE" && n.class !== "TRASH") docs.push(n); walk(n.children); });
  walk(S.project.tree);
  $("#todoDoc").innerHTML = `<option value="">(no document)</option>` + docs.map(d => `<option value="${d.handle}">${esc(d.name)}</option>`).join("");
  const name = h => findNode(h)?.name;
  const open = t.list.filter(x => !x.done), done = t.list.filter(x => x.done);
  $("#todoList").innerHTML = [...open, ...done].map(x => `<div class="todo ${x.done ? "done" : ""}"><input type="checkbox" data-tid="${x.id}" ${x.done ? "checked" : ""}><span class="tt">${esc(x.text)}</span>${x.handle && name(x.handle) ? `<a data-open="${x.handle}">${esc(name(x.handle))}</a>` : ""}<button data-del="${x.id}">✕</button></div>`).join("") || "<p class='muted'>Nothing on the list.</p>";
  $("#todoDocs").innerHTML = t.inDocs.map(x => `<div class="todo"><span class="tt">${esc(x.text || "(blank)")}</span><a data-open="${x.handle}" data-line="${x.line}">${esc(x.doc)}, line ${x.line}</a></div>`).join("") || "<p class='muted'>None. Type <code>%TODO: fix this</code> on its own line in any document.</p>";
  $$("[data-tid]").forEach(c => c.onchange = () => guard(async () => { await api("PATCH", "/api/todos/" + c.dataset.tid, { done: c.checked }); renderTodos(); }));
  $$("[data-del]").forEach(b => b.onclick = () => guard(async () => { await api("DELETE", "/api/todos/" + b.dataset.del); renderTodos(); }));
}
$("#todoForm").onsubmit = e => { e.preventDefault(); guard(async () => {
  const text = $("#todoText").value.trim(); if (!text) return;
  await api("POST", "/api/todos", { text, handle: $("#todoDoc").value || null });
  $("#todoText").value = ""; renderTodos();
}); };

// ------------------------------------------------------------- goals & gamification
const pct = (a, b) => b ? Math.min(100, Math.round(a / b * 100)) : 0;
function bigRing(p, done) {
  const c = 2 * Math.PI * 15.5, off = c * (1 - p / 100);
  return `<div class="big"><svg viewBox="0 0 36 36"><circle cx="18" cy="18" r="15.5" stroke="var(--panel2)"/><circle cx="18" cy="18" r="15.5" stroke="${done ? "var(--accent2)" : "var(--accent)"}" stroke-linecap="round" stroke-dasharray="${c}" stroke-dashoffset="${off}"/></svg></div>`;
}
function goalCard(label, words, target) {
  const p = pct(words, target), done = target && words >= target;
  return `<div class="gcard ${done ? "done" : ""}">${bigRing(target ? p : 0, done)}<div><div class="n">${fmt(words)}</div>
    <div class="l">${label}${target ? ` · goal ${fmt(target)}` : " · no goal set"}</div>
    <div class="l">${target ? (done ? "✔ goal reached" : `${fmt(target - words)} to go (${p}%)`) : ""}</div></div></div>`;
}
async function renderGoals() {
  const g = await api("GET", "/api/goals");
  celebrate(g.newAchievements);
  updateHud(g);
  const L = g.level, maxHeat = Math.max(1, ...g.heatmap.map(h => h.words));
  const lvl = w => !w ? "" : w < maxHeat * .25 ? "l1" : w < maxHeat * .5 ? "l2" : w < maxHeat * .75 ? "l3" : "l4";
  const earned = g.achievements.filter(a => a.earned), locked = g.achievements.filter(a => !a.earned);
  $("#goals").innerHTML = `
    ${S.offline ? `<div class="offnote">You're offline, so these are the figures from the last time Scriptorium reached the NAS. Words written offline count once they sync.</div>` : ""}
    ${g.nudge && g.gamify ? `<div class="nudge">${esc(g.nudge)}</div>` : ""}
    <div class="goalcards">
      ${goalCard("today", g.today, g.targets.daily)}
      ${goalCard("this week", g.week, g.targets.weekly)}
      ${goalCard("this month", g.month, g.targets.monthly)}
      ${goalCard("whole novel", g.total, g.projectTarget)}
    </div>
    ${g.gamify ? `<div class="levelbox"><div class="row" style="justify-content:space-between"><span class="t">Level ${L.level} · ${esc(L.title)}</span>
      <span class="muted">${fmt(L.xp)} XP · ${fmt(L.nextLevel - L.xp)} to level ${L.level + 1}</span></div>
      <div class="bar"><div style="width:${L.progress}%"></div></div>
      <div class="muted" style="font-size:12px">1 XP per word · +100 daily goal · +300 weekly goal · +1,000 monthly goal · +50 per sprint</div></div>` : ""}
    <div class="stats">
      ${g.gamify ? `<div class="stat"><div class="n">🔥 ${g.streak}</div><div class="l">day streak${g.targets.daily ? " (days you hit your goal)" : ""}</div></div>
      <div class="stat"><div class="n">${g.bestStreak}</div><div class="l">best streak</div></div>` : ""}
      <div class="stat"><div class="n">${fmt(g.bestDay.words)}</div><div class="l">best day${g.bestDay.date ? ` · ${g.bestDay.date}` : ""}</div></div>
      ${estimateCards(g)}
      <div class="stat"><div class="n">${g.chaptersDone}</div><div class="l">chapters at their target</div></div>
    </div>
    <h3>Last 6 months</h3><div class="heat">${g.heatmap.map(h => `<i class="${lvl(h.words)}" title="${h.date}: ${fmt(h.words)} words"></i>`).join("")}</div>
    ${g.gamify ? `<h3>Achievements · ${earned.length} of ${g.achievements.length}</h3>
    <div class="ach">${[...earned, ...locked].map(a => `<div class="badge ${a.earned ? "" : "locked"}"><span class="ic">${a.icon}</span><div><b>${esc(a.name)}</b><small>${esc(a.description)}${a.earned ? ` · ${a.earned}` : ""}</small></div></div>`).join("")}</div>` : ""}
    <h3>Targets</h3>
    <form class="goalform" id="goalForm">
      <label>Daily (words)<input type="number" id="gDay" value="${g.targets.daily || ""}" min="0" step="50"></label>
      <label>Weekly (words)<input type="number" id="gWeek" value="${g.targets.weekly || ""}" min="0" step="250"></label>
      <label>Monthly (words)<input type="number" id="gMonth" value="${g.targets.monthly || ""}" min="0" step="1000"></label>
      <label>Whole novel (words)<input type="number" id="gProj" value="${g.projectTarget || ""}" min="0" step="1000"></label>
      <label>Deadline (optional)<input type="date" id="gDead" value="${g.deadline || ""}" title="Leave empty and Scriptorium estimates one from your targets"></label>
      <button>Save targets</button></form>
    <p class="muted">Give a chapter its own target with a line like <code>% Target: 3600 words</code>.</p>
    <h3>Start afresh</h3>
    <p class="muted">Text you paste in or import doesn't count as words written. If your counts are off anyway (for example from before this was added), you can reset them. This clears words per day, streaks, XP, level, achievements and past sprints for this project. Your book and your targets aren't touched.</p>
    <button id="gReset">Reset progress…</button>`;
  $("#gReset").onclick = () => guard(async () => {
    if (!confirm("Reset all progress for this project?\n\nWords per day, streaks, XP, level, achievements and sprint history start again from now. Your writing and targets stay as they are.\n\nThis can't be undone.")) return;
    await api("POST", "/api/progress/reset");
    S.project = await api("GET", "/api/project"); renderProgress(S.project.novelWords); renderGoals(); refreshHud?.();
    toast("Progress reset. Counting from now.");
  });
  $("#goalForm").onsubmit = e => { e.preventDefault(); guard(async () => {
    await api("PUT", "/api/goals", { dailyTarget: +$("#gDay").value || 0, weeklyTarget: +$("#gWeek").value || 0,
      monthlyTarget: +$("#gMonth").value || 0, projectTarget: +$("#gProj").value || 0, deadline: $("#gDead").value || "" });
    S.project = await api("GET", "/api/project"); renderProgress(S.project.novelWords); renderGoals();
  }); };
}

function niceDate(iso) { return new Date(iso + "T12:00").toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" }); }
function estimateCards(g) {
  const e = g.estimate, out = [];
  if (g.deadline && g.neededPerDay != null) {
    const ok = e?.planRate ? e.planRate >= g.neededPerDay : null;
    out.push(`<div class="stat"><div class="n">${fmt(g.neededPerDay)}</div><div class="l">words a day to finish by ${niceDate(g.deadline)}${ok === null ? "" : ok ? " · your targets cover it ✔" : " · above your targets"}</div></div>`);
  }
  if (e?.planDate) out.push(`<div class="stat"><div class="n" style="font-size:20px">${niceDate(e.planDate)}</div><div class="l">estimated finish if you hit your targets (${fmt(e.planRate)} words a day, ${fmt(e.wordsLeft)} to go)</div></div>`);
  if (e?.recentDate) out.push(`<div class="stat"><div class="n" style="font-size:20px">${niceDate(e.recentDate)}</div><div class="l">at your pace over the last 2 weeks (${fmt(e.recentRate)} a day)</div></div>`);
  if (!out.length) out.push(`<div class="stat"><div class="n">—</div><div class="l">set daily, weekly or monthly targets and a novel size to see your finish date</div></div>`);
  return out.join("");
}

// header status
function updateHud(g) {
  S.status = g;
  const dg = g.targets.daily, p = pct(g.today, dg);
  $("#hudStreak").textContent = `🔥 ${g.streak}`;
  $("#hudStreak").classList.toggle("cold", !g.streak);
  $("#hudTodayTxt").textContent = dg ? `${fmt(g.today)} / ${fmt(dg)}` : `${fmt(g.today)} today`;
  const ring = $("#hudRing"); ring.style.strokeDashoffset = 97.4 * (1 - (dg ? p : 0) / 100);
  ring.classList.toggle("done", dg && g.today >= dg);
  $("#hudLevel").textContent = `Lv ${g.level.level} · ${g.level.title}`;
  $("#hudLevel").title = `${fmt(g.level.xp)} XP, ${g.level.progress}% to the next level`;
  $("#hudToday").title = g.nudge || "Words today";
  if (S.lastToday != null && dg && S.lastToday < dg && g.today >= dg)
    celebrate([{ icon: "🎯", name: "Daily goal reached!", description: `${fmt(g.today)} words today. Nice.` }]);
  if (g.gamify !== false && S.lastLevel != null && g.level.level > S.lastLevel)
    celebrate([{ icon: "⭐", name: `Level ${g.level.level}: ${g.level.title}`, description: "You levelled up." }]);
  S.lastToday = g.today; S.lastLevel = g.level.level;
}
async function refreshHud() { try { const s = await api("GET", "/api/status"); updateHud(s); celebrate(s.newAchievements); } catch {} }
$$("#hudStreak,#hudToday,#hudLevel").forEach(el => el.onclick = () => showView("goals"));
$("#hudSprint").onclick = () => showView("sprint");

function celebrate(list) {
  if (S.project && S.project.settings && !S.project.settings.gamify) return;
  (list || []).forEach((a, i) => setTimeout(() => {
    const t = document.createElement("div"); t.className = "toast";
    t.innerHTML = `<span class="ic">${a.icon}</span><div><b>${esc(a.name)}</b><span class="muted">${esc(a.description)}</span></div>`;
    $("#toasts").appendChild(t); setTimeout(() => t.remove(), 6000);
    confetti();
  }, i * 900));
}
function confetti() {
  const colours = ["#d9a55b", "#7fb0a0", "#e6e3dc", "#d77a6a", "#9db3e0"];
  for (let i = 0; i < 70; i++) {
    const c = document.createElement("div"); c.className = "confetti";
    c.style.left = Math.random() * 100 + "vw"; c.style.background = colours[i % colours.length];
    c.style.animationDuration = 1.8 + Math.random() * 1.8 + "s"; c.style.animationDelay = Math.random() * .4 + "s";
    document.body.appendChild(c); setTimeout(() => c.remove(), 4200);
  }
}

// ------------------------------------------------------------- sprints
let sprintTick;
async function renderSprint() {
  const g = S.status || await api("GET", "/api/status");
  const full = await api("GET", "/api/goals");
  const a = full.activeSprint;
  if (a) {
    const end = new Date(a.started).getTime() + a.minutes * 60000;
    $("#sprint").innerHTML = `<div class="sprintbox"><div class="clock" id="sClock"></div>
      <p style="text-align:center"><span id="sWords">0</span> words${a.goal ? ` of ${fmt(a.goal)}` : ""} · ${a.minutes}-minute sprint</p>
      <div class="bar"><div id="sBar"></div></div>
      <div class="row" style="justify-content:center;margin-top:16px"><button id="sWrite">Back to writing</button><button id="sFinish">Finish now</button><button id="sCancel">Cancel</button></div></div>`;
    $("#sWrite").onclick = () => showView("write");
    $("#sFinish").onclick = () => guard(finishSprint);
    $("#sCancel").onclick = () => guard(async () => { await api("DELETE", "/api/sprints"); S.sprint = null; tickSprint(); renderSprint(); });
    S.sprint = { ...a, end };
    tickSprint();
  } else {
    S.sprint = null;
    $("#sprint").innerHTML = `<div class="sprintbox"><p>Pick a time and a word goal, then write without stopping until the clock runs out. Every finished sprint is worth 50 XP.</p>
      <h3>Minutes</h3><div class="presets" id="sMins">${[10, 15, 25, 45, 60].map(m => `<button data-m="${m}" class="${m === 25 ? "on" : ""}">${m}</button>`).join("")}</div>
      <h3>Word goal</h3><div class="presets" id="sGoals">${[0, 250, 500, 750, 1000].map(w => `<button data-w="${w}" class="${w === 500 ? "on" : ""}">${w ? fmt(w) : "None"}</button>`).join("")}</div>
      <button id="sStart" style="margin-top:14px;font-size:16px;padding:10px 22px">Start sprint</button></div>
      <h3>Recent sprints</h3>${full.sprints.length ? `<table><tr><th>When</th><th>Minutes</th><th>Words</th><th>Goal</th></tr>${full.sprints.map(s => `<tr><td>${s.finished.replace("T", " ").slice(0, 16)}</td><td>${s.minutes}</td><td>${fmt(s.words)}</td><td>${s.goal ? (s.won ? "✔ " : "✗ ") + fmt(s.goal) : "—"}</td></tr>`).join("")}</table>` : "<p class='muted'>None yet.</p>"}`;
    $$("#sMins button,#sGoals button").forEach(b => b.onclick = () => { $$("button", b.parentElement).forEach(x => x.classList.remove("on")); b.classList.add("on"); });
    $("#sStart").onclick = () => guard(async () => {
      const minutes = +$("#sMins .on").dataset.m, goal = +$("#sGoals .on").dataset.w;
      await api("POST", "/api/sprints", { minutes, goal });
      await renderSprint(); showView("write");
    });
  }
}
async function finishSprint() {
  const r = await api("POST", "/api/sprints/finish");
  S.sprint = null; tickSprint();
  const s = r.sprint;
  if (!s) { refreshHud(); return; }
  if (r.alreadyFinished) { refreshHud(); if (S.view === "sprint") renderSprint(); return; }
  celebrate([{ icon: s.won ? "🏅" : "⏱️", name: s.won ? "Sprint won!" : "Sprint finished", description: `${fmt(s.words)} words in ${s.minutes} minutes${s.goal ? ` (goal ${fmt(s.goal)})` : ""}. +50 XP` }, ...(r.newAchievements || [])]);
  refreshHud(); if (S.view === "sprint") renderSprint();
}
function tickSprint() {
  clearInterval(sprintTick);
  const hud = $("#hudSprint");
  if (!S.sprint) { hud.hidden = true; return; }
  const step = async () => {
    const left = Math.max(0, S.sprint.end - Date.now());
    const mm = String(Math.floor(left / 60000)).padStart(2, "0"), ss = String(Math.floor(left / 1000) % 60).padStart(2, "0");
    hud.hidden = false; hud.textContent = `⏱ ${mm}:${ss}`;
    if ($("#sClock")) $("#sClock").textContent = `${mm}:${ss}`;
    const words = Math.max(0, (S.liveWords ?? S.project.novelWords) - S.sprint.startWords - (S.sprint.pasted || 0));
    if ($("#sWords")) { $("#sWords").textContent = fmt(words); $("#sBar").style.width = pct(words, S.sprint.goal) + "%"; }
    if (left <= 0) { clearInterval(sprintTick); if (S.dirty) await save(); guard(finishSprint); }
  };
  step(); sprintTick = setInterval(step, 1000);
}
async function resumeSprint() {
  if (S.offline) return;
  try { const g = await api("GET", "/api/goals"); if (g.activeSprint) { S.sprint = { ...g.activeSprint, end: new Date(g.activeSprint.started).getTime() + g.activeSprint.minutes * 60000 }; tickSprint(); } } catch {}
}

async function renderSettings() { await Promise.all([renderProjectSettings(), renderNotify(), renderBackup()]); }

async function renderProjectSettings() {
  const s = S.project.settings;
  $("#projSettings").innerHTML = `<div class="nopts">
    <label><input type="checkbox" id="psGame" ${s.gamify ? "checked" : ""}> Game features for this project: streaks, XP, levels, achievements and celebrations</label>
    <label><input type="checkbox" id="psNotify" ${s.notify ? "checked" : ""}> Send notifications about this project</label>
    <p class="muted">Targets, goals and notification choices below are saved separately for each project.</p></div>`;
  const save = () => guard(async () => {
    S.project.settings = await api("PUT", "/api/project-settings", { gamify: $("#psGame").checked, notify: $("#psNotify").checked });
    document.body.classList.toggle("nogame", !S.project.settings.gamify); refreshHud(); renderNotify();
  });
  $("#psGame").onchange = save; $("#psNotify").onchange = save;
}

// ------------------------------------------------------------- projects
async function renderProjects() {
  const r = await api("GET", "/api/projects");
  const first = !r.projects.length;
  document.body.classList.toggle("firstrun", first);
  $("#view-projects h2").textContent = first ? "Welcome to Scriptorium" : "Projects";
  $("#projects").innerHTML = (first ? `<div class="welcome">
      <p>There are no projects yet. Give your book a title below and Scriptorium will set it up, with folders for the manuscript, characters, plot, locations and a timeline.</p>
      ${r.rootProblem ? `<p class="warnbox">${esc(r.rootProblem)}</p>` : ""}
      <p class="muted">Already writing in novelWriter? Copy your project folder (the one containing <code>nwProject.nwx</code>) into the projects folder you set in <code>docker-compose.yml</code> (it's <code>${esc(r.root)}</code> inside the container), then reload this page.</p>
    </div>` : "") + `<div class="cards">${r.projects.map(p => p.error ? `<div class="card"><h4>${esc(p.name)}</h4><p>${esc(p.error)}</p></div>` : `
    <div class="card proj ${p.id === S.pid ? "cur" : ""}" data-pid="${p.id}"><h4>${esc(p.name)}</h4>
      <div class="tag">${esc(p.folder)}${p.id === S.pid ? " · open now" : ""}</div>
      <p>${fmt(p.words)} words${p.target ? ` of ${fmt(p.target)}` : ""} · ${fmt(p.today)} today</p>
      ${p.target ? `<div class="bar" style="margin-top:8px"><div style="width:${pct(p.words, p.target)}%"></div></div>` : ""}
      <p class="muted" style="font-size:12px">Edited ${esc(p.modified)}${p.settings.gamify ? "" : " · game features off"}${p.settings.notify ? "" : " · notifications off"}${p.readOnly ? " · open in desktop app" : ""}</p></div>`).join("")}</div>
    <h3>${first ? "Create your first project" : "New project"}</h3>
    <form class="goalform" id="newProj"><label>Title<input id="npName" required placeholder="My next novel"></label>
      <label>Author<input id="npAuthor" value="${esc(S.project?.author || "")}" placeholder="Your name"></label>
      <label>Target (words)<input type="number" id="npTarget" min="0" step="1000" placeholder="80000"></label>
      <button>Create project</button></form>
    <p class="muted">Projects live in ${esc(r.root)} inside the container (your projects folder from docker-compose.yml). Any novelWriter project you put in there shows up here, and new ones open in the novelWriter desktop app too.</p>`;
  $$(".proj").forEach(el => el.onclick = () => switchProject(el.dataset.pid));
  $("#newProj").onsubmit = e => { e.preventDefault(); guard(async () => {
    const x = await api("POST", "/api/projects", { name: $("#npName").value, author: $("#npAuthor").value, target: +$("#npTarget").value || 0 });
    if (first) { localStorage.setItem("sc_pid", x.id); location.href = location.pathname + "?p=" + x.id; return; }
    switchProject(x.id);
  }); };
}
async function switchProject(pid) {
  if (S.dirty) await save();
  S.pid = pid; localStorage.setItem("sc_pid", pid);
  S.doc = null; S.sel = null; S.lastToday = S.lastLevel = null; S.sprint = null; tickSprint();
  closeDoc(); history.replaceState(null, "", location.pathname + "?p=" + pid);
  await load(); refreshHud(); resumeSprint(); showView("write");
}
$("#projName").onclick = () => showView("projects");

// ------------------------------------------------------------- push notifications
const b64ToBytes = s => { const p = "=".repeat((4 - s.length % 4) % 4); const r = atob((s + p).replace(/-/g, "+").replace(/_/g, "/")); return Uint8Array.from(r, c => c.charCodeAt(0)); };
const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const standalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone;
function deviceName() {
  const u = navigator.userAgent;
  if (/iPhone/.test(u)) return "iPhone"; if (/iPad/.test(u) || isIOS) return "iPad";
  if (/Android/.test(u)) return /Mobile/.test(u) ? "Android phone" : "Android tablet";
  if (/Mac/.test(u)) return "Mac"; if (/Windows/.test(u)) return "Windows PC"; if (/Linux/.test(u)) return "Linux PC";
  return "Device";
}
async function swReg() { if (!("serviceWorker" in navigator)) return null; return navigator.serviceWorker.register("/sw.js", { scope: "/" }); }
async function currentSub() { const r = await swReg(); return r && r.pushManager ? r.pushManager.getSubscription() : null; }
// Ask for permission (must run from a tap), subscribe this device and register it with the server.
async function enablePush(sendTest) {
  const perm = Notification.permission === "granted" ? "granted" : await Notification.requestPermission();
  if (perm !== "granted") return false;
  const reg = await swReg(); await navigator.serviceWorker.ready;
  const { key } = await api("GET", "/api/push/key");
  let sub = await reg.pushManager.getSubscription();
  if (sub && sub.options?.applicationServerKey) {
    const cur = btoa(String.fromCharCode(...new Uint8Array(sub.options.applicationServerKey))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    if (cur !== key) { await sub.unsubscribe(); sub = null; }
  }
  if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(key) });
  await api("POST", "/api/push/subscribe", { subscription: sub.toJSON(), name: deviceName() });
  if (sendTest) await api("POST", "/api/push/test");
  return true;
}

// On opening the app: quietly re-register if allowed already, or offer a one-tap prompt.
async function pushPrompt() {
  const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const snoozed = +(localStorage.getItem("sc_push_snooze") || 0) > Date.now();
  const show = (html, onYes) => {
    const el = document.createElement("div"); el.className = "pushask"; el.innerHTML = html;
    document.body.appendChild(el);
    $(".pa-no", el).onclick = () => { localStorage.setItem("sc_push_snooze", Date.now() + 14 * 864e5); el.remove(); };
    if (onYes) $(".pa-yes", el).onclick = () => guard(async () => { el.remove(); if (await enablePush(true)) celebrate([{ icon: "🔔", name: "Notifications on", description: "You'll get reminders on this device." }]); });
  };
  if (!window.isSecureContext) return;
  if (isIOS && !standalone) {
    if (!snoozed) show(`<b>Get writing reminders on this ${isIOS && /iPad/.test(navigator.userAgent) ? "iPad" : "iPhone"}</b><span>Tap <b>Share</b> → <b>Add to Home Screen</b>, then open Scriptorium from the new icon.</span><div class="row"><button class="pa-no">Not now</button></div>`);
    return;
  }
  if (!supported || Notification.permission === "denied") return;
  if (Notification.permission === "granted") { enablePush(false).catch(() => {}); return; }
  if (!snoozed) show(`<b>Turn on writing reminders?</b><span>Get a nudge when you're behind, a warning before your streak ends, and news when you hit a goal.</span><div class="row"><button class="pa-yes">Turn on</button><button class="pa-no">Not now</button></div>`, true);
}

async function renderNotify() {
  const box = $("#notify");
  const info = await api("GET", "/api/push"), s = info.settings;
  const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const sub = supported ? await currentSub() : null;
  const here = sub && info.devices.some(d => d.endpoint === sub.endpoint);
  let status;
  if (!window.isSecureContext) status = `<p class="nudge">Notifications need the secure address. Open Scriptorium at <b>https://…ts.net</b> instead of http.</p>`;
  else if (isIOS && !standalone) status = `<p class="nudge">On iPhone and iPad, add Scriptorium to your Home Screen first: tap <b>Share</b> → <b>Add to Home Screen</b>, open it from the new icon, then come back here.</p>`;
  else if (!supported) status = `<p class="nudge">This browser doesn't support notifications.</p>`;
  else if (Notification.permission === "denied") status = `<p class="nudge">Notifications are blocked for Scriptorium in this browser's settings. Allow them there, then reload.</p>`;
  else status = here ? `<p>✔ This device (${esc(deviceName())}) gets notifications. <button id="nOff">Turn off here</button> <button id="nTest">Send a test</button></p>`
                     : `<p><button id="nOn" style="font-size:15px;padding:8px 16px">Turn on notifications for this device</button></p>`;
  const t = (k, label) => `<label><input type="checkbox" data-k="${k}" ${s[k] ? "checked" : ""}> ${label}</label>`;
  const tm = (k) => `<input type="time" data-k="${k}" value="${esc(s[k])}">`;
  box.innerHTML = `${status}
    <h3>Devices</h3>${info.devices.length ? info.devices.map(d => `<div class="todo"><span class="tt">${esc(d.name)}${sub && d.endpoint === sub.endpoint ? " (this one)" : ""} <span class="muted">· added ${esc(d.added || "")}</span></span><button data-ep="${esc(d.endpoint)}">Remove</button></div>`).join("") : "<p class='muted'>None yet.</p>"}
    <h3>What to send</h3>
    <div class="nopts">
      <div class="row">${t("reminder", "Reminder if I'm behind today, at")} ${tm("reminderTime")}</div>
      <div class="row">${t("streakWarning", "Warning before my streak ends, at")} ${tm("streakTime")}</div>
      <div class="row">${t("weekly", "Weekly summary on")} <select data-k="weeklyDay">${["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"].map((d, i) => `<option value="${i}" ${+s.weeklyDay === i ? "selected" : ""}>${d}</option>`).join("")}</select> at ${tm("weeklyTime")}</div>
      ${t("goalReached", "Daily, weekly and monthly goal reached")}
      ${t("achievements", "New achievements")}
      ${t("levelUp", "Level ups")}
      ${t("sprintEnd", "Sprint finished (even if the app is closed)")}
      ${t("backupFailed", "Backup failed")}
    </div><p class="muted" id="nMsg"></p>`;
  $$("[data-k]", box).forEach(el => el.onchange = () => guard(async () => {
    const v = el.type === "checkbox" ? el.checked : el.tagName === "SELECT" ? +el.value : el.value;
    await api("PUT", "/api/push", { [el.dataset.k]: v }); $("#nMsg").textContent = "Saved";
  }));
  $$("[data-ep]", box).forEach(b => b.onclick = () => guard(async () => {
    await api("POST", "/api/push/unsubscribe", { endpoint: b.dataset.ep });
    if (sub && sub.endpoint === b.dataset.ep) await sub.unsubscribe();
    renderNotify();
  }));
  $("#nOn") && ($("#nOn").onclick = () => guard(async () => { await enablePush(true); renderNotify(); }));
  $("#nOff") && ($("#nOff").onclick = () => guard(async () => { await api("POST", "/api/push/unsubscribe", { endpoint: sub.endpoint }); await sub.unsubscribe(); renderNotify(); }));
  $("#nTest") && ($("#nTest").onclick = () => guard(async () => { const r = await api("POST", "/api/push/test"); $("#nMsg").textContent = r.errors?.length ? "Problem: " + r.errors.join("; ") : `Sent to ${r.sent} device(s).`; }));
}

async function renderBackup() {
  const b = await api("GET", "/api/backup");
  const st = b.state;
  $("#backup").innerHTML = `<div class="stats">
    <div class="stat"><div class="n" style="font-size:18px">${st.last || "Never"}</div><div class="l">last backup ${st.ok === false ? "· <span style='color:var(--danger)'>failed</span>" : ""}</div></div>
    <div class="stat"><div class="n" style="font-size:18px">${esc(b.at)}</div><div class="l">daily automatic backup</div></div>
    <div class="stat"><div class="n" style="font-size:18px">${b.remote ? esc(b.remote) : "Not set up"}</div><div class="l">off-site copy (rclone)</div></div></div>
    <p>${esc(st.message)}</p><button id="bNow" ${st.running ? "disabled" : ""}>Back up now</button>
    <h3>Snapshots on the NAS (newest first, keeping ${b.keep})</h3>
    <table><tr><th>File</th><th>Time</th><th>Size</th></tr>${b.snapshots.map(s => `<tr><td><a href="/api/backup/${encodeURIComponent(s.file)}">${esc(s.file)}</a></td><td>${s.time}</td><td>${Math.round(s.bytes / 1024)} KB</td></tr>`).join("") || "<tr><td colspan=3 class=muted>None yet</td></tr>"}</table>`;
  $("#bNow").onclick = () => guard(async () => { $("#bNow").disabled = true; $("#bNow").textContent = "Backing up…"; await api("POST", "/api/backup"); renderBackup(); });
}

// keep read-only state fresh (desktop app opened/closed)
setInterval(async () => {
  try { const p = await api("GET", "/api/project"); if (p.readOnly !== S.project.readOnly) { await load(); if (S.doc && !S.dirty) openDoc(S.doc.handle); } } catch {}
}, 15000);

function start() {
  swReg().catch(() => {});
  navigator.storage?.persist?.().catch(() => {});
  load().catch(async e => {
    if (e === "handled") throw e;
    if (!/No novelWriter projects/.test(e.message)) throw e;
    S.project = { settings: { gamify: true, notify: true }, author: "" };
    $("#projName").textContent = "Scriptorium ▾"; showView("projects");
    return Promise.reject("handled");
  }).then(() => { S.liveWords = S.project.novelWords; refreshHud(); resumeSprint(); swReg().catch(() => {}); setTimeout(() => pushPrompt().catch(() => {}), 2500); updateOfflineBanner(); syncOutbox().then(() => setTimeout(prefetchProject, 3000)); const h = location.hash.slice(1); if (h && document.getElementById("view-" + h)) showView(h); }).catch(e => {
    if (e === "handled") return;
    document.body.innerHTML = `<div style="padding:40px;max-width:640px;font-family:system-ui"><h2>Waiting for the project</h2><p>${esc(e.message)}</p><p style="color:#999">Retrying every 10 seconds…</p></div>`;
    setTimeout(() => location.reload(), 10000);
  });
}
start();
