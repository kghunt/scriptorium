// Scriptorium: status labels, story dates, comments, snapshots, split and merge, drag and drop,
// plot grid, story-order timeline, writing statistics, beta reader links and import.
// Loaded after app.js and shares its globals (S, $, $$, api, esc, fmt, ...).

// ------------------------------------------------------------- helpers
const LABEL_COLORS = { default: "#e8e4da", faded: "#8a867c", red: "#e06c6c", orange: "#e39a4f", yellow: "#e3c75a",
  green: "#7fbf6a", cyan: "#5fc4c4", blue: "#6a9be0", purple: "#b48ce0", base: "#55585e" };
const labelColor = c => LABEL_COLORS[c] || (/^#[0-9a-f]{6}$/i.test(c || "") ? c : LABEL_COLORS.faded);
function labelFor(n) {
  const novel = (findNode(n.root)?.class || n.class) === "NOVEL";
  const kind = novel ? "status" : "importance";
  const list = S.project.statusLabels?.[kind] || [];
  const key = novel ? n.status : n.importance;
  return { kind, key, list, label: list.find(l => l.key === key) };
}
const manuscriptDocs = () => (S.index.order || []).map(h => S.index.docs[h])
  .filter(d => d && d.class === "NOVEL" && d.layout === "DOCUMENT" && findNode(d.handle)?.active !== false);
const ago = iso => {
  const t = new Date(iso), s = (Date.now() - t) / 1000;
  if (s < 90) return "just now"; if (s < 3600) return Math.round(s / 60) + " min ago";
  if (s < 86400) return Math.round(s / 3600) + " h ago";
  return t.toLocaleDateString(undefined, { day: "numeric", month: "short", year: t.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
};
// Reload the open document from the NAS after a change made there, keeping the cursor and scroll.
async function reloadDocKeepPos() {
  if (!S.doc) return;
  const a = ed.selectionStart, b = ed.selectionEnd, top = ed.scrollTop;
  const d = await api("GET", "/api/docs/" + S.doc.handle);
  S.doc.text = d.text; S.doc.hash = d.hash; ed.value = d.text; S.dirty = false;
  ed.setSelectionRange(Math.min(a, d.text.length), Math.min(b, d.text.length)); ed.scrollTop = top;
  renderHl(); updateCount();
}
async function textDialog(title, label, value = "", okText = "OK", rows = 5) {
  $("#dlgOk").textContent = okText;
  const d = await ask(title, `<label class="tdl">${label}<textarea id="dlgTa" rows="${rows}">${esc(value)}</textarea></label>`, "#dlgTa");
  $("#dlgOk").textContent = "OK";
  return d ? $("#dlgTa").value.trim() : null;
}

// ------------------------------------------------------------- status labels in the tree and outline
const _renderTree = renderTree;
renderTree = function () {
  _renderTree();
  $$("#tree .node").forEach(el => {
    const n = findNode(el.dataset.h); if (!n || n.type !== "FILE") return;
    const { label } = labelFor(n); if (!label) return;
    const dot = document.createElement("span");
    dot.className = "sdot"; dot.style.background = labelColor(label.color); dot.title = label.name;
    el.querySelector(".nm").before(dot);
  });
};
const _renderOutline = renderOutline;
renderOutline = async function () {
  await _renderOutline();
  $$("#outline [data-open]").forEach(el => {
    const n = findNode(el.dataset.open); if (!n || n.type !== "FILE") return;
    const { label } = labelFor(n); if (!label) return;
    const host = el.classList.contains("olcard") ? el.querySelector("h4") : el.closest("td");
    if (!host || host.querySelector(".sdot")) return;
    host.insertAdjacentHTML("afterbegin", `<span class="sdot" title="${esc(label.name)}" style="background:${labelColor(label.color)}"></span>`);
  });
  makeDraggable($("#outline"), ".olcard", {
    handle: el => el.dataset.open, canInto: () => false,
    onDrop: (h, t, where) => dropNear(h, t, where),
  });
};

// ------------------------------------------------------------- document panel (status, story date, comments, snapshots)
const _renderInfo = renderInfo;
renderInfo = function () {
  _renderInfo();
  const has = !!S.doc;
  $("#docPanel").hidden = !has;
  if (!has) return;
  const n = findNode(S.doc.handle); if (!n) return;
  const { list, key, kind } = labelFor(n);
  $("#iStatusH").textContent = kind === "status" ? "Status" : "Importance";
  $("#iStatus").innerHTML = list.map(l => `<option value="${l.key}" ${l.key === key ? "selected" : ""}>${esc(l.name)}</option>`).join("");
  $("#iStatusDot").style.background = labelColor(list.find(l => l.key === key)?.color);
  const d = S.index.docs[S.doc.handle];
  if (document.activeElement !== $("#iWhen")) $("#iWhen").value = d?.when || "";
  renderCommentList(); renderSnapList();
};
$("#iStatus").onchange = () => guard(async () => {
  const h = S.doc.handle, key = $("#iStatus").value;
  await api("PATCH", "/api/items/" + h, { status: key });
  const n = findNode(h), { kind } = labelFor(n);
  if (kind === "status") n.status = key; else n.importance = key;
  renderTree(); renderInfo();
});
async function saveWhen() {
  if (!S.doc) return;
  const v = $("#iWhen").value.trim(), d = S.index.docs[S.doc.handle];
  if ((d?.when || "") === v) return;
  if (S.dirty) await save();
  await api("PUT", `/api/docs/${S.doc.handle}/when`, { when: v });
  await reloadDocKeepPos(); S.index = await api("GET", "/api/index"); toast(v ? "Story date saved" : "Story date removed");
}
$("#iWhen").addEventListener("change", () => guard(saveWhen));
$("#iWhen").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); $("#iWhen").blur(); } });
$("#infoBtn").onclick = () => document.body.classList.toggle("info-open");
$("#infoClose").onclick = $("#infoShade").onclick = () => document.body.classList.remove("info-open");

const _openDoc = openDoc;
openDoc = async function (h, line) {
  S.docComments = []; S.snaps = []; S.cmCur = null; $("#cmTip").hidden = true;
  await _openDoc(h, line);
  loadDocExtras(h);
};
async function loadDocExtras(h) {
  try {
    const [c, s] = await Promise.all([api("GET", "/api/comments?handle=" + h), api("GET", "/api/snapshots/" + h)]);
    if (S.doc?.handle !== h) return;
    S.docComments = c.comments; S.snaps = s.snapshots;
  } catch { S.docComments = S.docComments || []; S.snaps = S.snaps || []; }
  renderCm(); renderCommentList(); renderSnapList();
}

// ------------------------------------------------------------- comments on the text
// A third layer behind the text marks the commented passages. Comments are found again by their
// quoted text and a little context, so they survive edits elsewhere in the chapter. Readers quote the
// text as it reads (no ** or _), so matching ignores those marks and differences in spacing.
function normMap(text) {
  let s = "", ws = false; const map = [];
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === "*" || ch === "_" || ch === "~") continue;
    if (/\s/.test(ch)) { if (ws) continue; ws = true; s += " "; map.push(i); continue; }
    ws = false; s += ch; map.push(i);
  }
  return { s, map };
}
const normStr = t => normMap(t || "").s.trim();
function anchorOf(c, text, nm) {
  if (!c.quote) return null;
  const pre = normStr(c.prefix).slice(-24), suf = normStr(c.suffix).slice(0, 24);
  let best = null, bestScore = -1;
  const score = (hay, a, b) => (pre && normStr(hay.slice(Math.max(0, a - 120), a)).endsWith(pre) ? 2 : 0) + (suf && normStr(hay.slice(b, b + 120)).startsWith(suf) ? 2 : 0);
  let i = text.indexOf(c.quote);
  while (i >= 0) { const sc = score(text, i, i + c.quote.length); if (sc > bestScore) { bestScore = sc; best = [i, i + c.quote.length]; } i = text.indexOf(c.quote, i + 1); }
  if (best) return best;
  const q = normStr(c.quote); if (!q) return null;
  i = nm.s.indexOf(q);
  while (i >= 0) {
    const a = nm.map[i], b = nm.map[i + q.length - 1] + 1, sc = score(text, a, b);
    if (sc > bestScore) { bestScore = sc; best = [a, b]; }
    i = nm.s.indexOf(q, i + 1);
  }
  return best;
}
function renderCm() {
  const layer = $("#edCm");
  const list = (S.docComments || []).filter(c => !c.resolved && c.quote);
  if (!S.doc || !list.length) { layer.innerHTML = ""; S.cmRanges = []; return; }
  const v = ed.value, nm = normMap(v);
  const ranges = list.map(c => { const r = anchorOf(c, v, nm); return r && { a: r[0], b: r[1], c }; }).filter(Boolean).sort((x, y) => x.a - y.a);
  S.cmRanges = ranges;
  let out = "", last = 0;
  for (const r of ranges) {
    if (r.a < last) continue;
    out += esc(v.slice(last, r.a)) + `<mark class="cmk${r.c.source === "reader" ? " rdr" : ""}${S.cmCur === r.c.id ? " cur" : ""}">${esc(v.slice(r.a, r.b))}</mark>`;
    last = r.b;
  }
  layer.innerHTML = out + esc(v.slice(last)) + "\n​";
  layer.scrollTop = ed.scrollTop;
}
const _renderHl = renderHl;
renderHl = function () { _renderHl(); renderCm(); };
ed.addEventListener("scroll", () => { $("#edCm").scrollTop = ed.scrollTop; });
ed.addEventListener("input", () => { if (S.docComments?.length) renderCm(); });

function commentAtCaret() {
  const p = ed.selectionStart;
  return (S.cmRanges || []).find(r => p >= r.a && p <= r.b)?.c || null;
}
function showTip() {
  const c = commentAtCaret();
  if (!c) { $("#cmTip").hidden = true; if (S.cmCur) { S.cmCur = null; renderCm(); } return; }
  if (S.cmCur !== c.id) { S.cmCur = c.id; renderCm(); }
  $("#cmTip").innerHTML = `<span class="who">${esc(c.author)}${c.source === "reader" && c.shareName ? ` <span class="muted">(${esc(c.shareName)})</span>` : ""}:</span> <span class="txt">${esc(c.body)}</span>
    <button data-cres="${c.id}" title="Mark as dealt with">✓</button><button data-cclose title="Hide">✕</button>`;
  $("#cmTip").hidden = false;
}
["click", "keyup", "select"].forEach(ev => ed.addEventListener(ev, () => { if (S.cmRanges?.length || !$("#cmTip").hidden) showTip(); }));
$("#cmTip").addEventListener("mousedown", e => e.preventDefault());
$("#cmTip").addEventListener("click", e => {
  if (e.target.dataset.cres) resolveComment(e.target.dataset.cres, true);
  if (e.target.hasAttribute("data-cclose")) $("#cmTip").hidden = true;
});

function renderCommentList() {
  const box = $("#iComments"); if (!box) return;
  const all = S.docComments || [];
  const open = all.filter(c => !c.resolved), done = all.filter(c => c.resolved);
  const item = c => `<div class="cmt ${c.source === "reader" ? "rdr" : ""}" data-cid="${c.id}">
      ${c.quote ? `<div class="q">“${esc(c.quote.length > 120 ? c.quote.slice(0, 120) + "…" : c.quote)}”</div>` : `<div class="q muted">On the whole chapter</div>`}
      <div class="b">${esc(c.body)}</div>
      <div class="meta">${esc(c.author)}${c.shareName ? ` · ${esc(c.shareName)}` : ""} · ${ago(c.time)}
        <a data-cres="${c.id}" data-v="${c.resolved ? 0 : 1}">${c.resolved ? "Reopen" : "✓ Done"}</a><a data-cdel="${c.id}">Delete</a></div></div>`;
  box.innerHTML = (open.map(item).join("") || `<p class="muted">No comments. Select some text and tap 💬 to add one.</p>`) +
    (done.length ? `<details><summary>Done (${done.length})</summary>${done.map(item).join("")}</details>` : "");
  box.classList.remove("muted");
}
$("#iComments").addEventListener("click", e => {
  const res = e.target.closest("[data-cres]"), del = e.target.closest("[data-cdel]");
  if (res) return resolveComment(res.dataset.cres, res.dataset.v === "1");
  if (del) return guard(async () => {
    if (!confirm("Delete this comment?")) return;
    await api("DELETE", "/api/comments/" + del.dataset.cdel);
    S.docComments = S.docComments.filter(c => c.id !== del.dataset.cdel); renderCm(); renderCommentList();
  });
  const el = e.target.closest(".cmt"); if (!el) return;
  const r = (S.cmRanges || []).find(r => r.c.id === el.dataset.cid);
  if (r) { goToRange(r.a, r.b); S.cmCur = r.c.id; renderCm(); showTip(); document.body.classList.remove("info-open"); }
});
function goToRange(a, b) {
  ed.focus(); ed.setSelectionRange(a, b);
  const before = ed.value.slice(0, a).split("\n").length;
  requestAnimationFrame(() => {
    const m = $("#edCm mark.cur") || $("#edHl mark.cur");
    ed.scrollTop = m ? Math.max(0, m.offsetTop - ed.clientHeight / 3) : Math.max(0, (before - 6) * 30);
  });
}
async function resolveComment(id, v) {
  await guard(async () => {
    await api("PATCH", "/api/comments/" + id, { resolved: v });
    const c = (S.docComments || []).find(c => c.id === id); if (c) c.resolved = v;
    $("#cmTip").hidden = true; renderCm(); renderCommentList();
  });
}
async function addComment() {
  if (!S.doc) return;
  const a = ed.selectionStart, b = ed.selectionEnd, v = ed.value;
  const quote = v.slice(a, b).slice(0, 1000);
  const body = await textDialog(quote ? "Comment on the selected text" : "Comment on this chapter",
    quote ? `<blockquote class="dq">“${esc(quote.length > 200 ? quote.slice(0, 200) + "…" : quote)}”</blockquote>` : "<span class='muted'>Tip: select some text first to comment on just that.</span>", "", "Add comment");
  if (!body) return;
  await guard(async () => {
    if (S.dirty) await save();
    const c = await api("POST", "/api/comments", { handle: S.doc.handle, quote, prefix: v.slice(Math.max(0, a - 60), a), suffix: v.slice(b, b + 60), body });
    S.docComments.push(c); renderCm(); renderCommentList(); toast("Comment added");
  });
}
$("#fmtComment").onclick = addComment;
$("#iAddCm").onclick = addComment;
$("#fmtComment").addEventListener("mousedown", e => e.preventDefault());

// all open comments, on the To-dos page
const _renderTodos = renderTodos;
renderTodos = async function () {
  await _renderTodos();
  const r = await api("GET", "/api/comments");
  const open = r.comments.filter(c => !c.resolved);
  const by = {}; open.forEach(c => (by[c.handle] ||= []).push(c));
  $("#todoComments").innerHTML = open.length ? Object.entries(by).map(([h, cs]) => `<div class="sdoc"><div class="sdocname"><a data-open="${h}">${esc(findNode(h)?.name || "(deleted document)")}</a> <span class="muted">${cs.length}</span></div>
    ${cs.map(c => `<div class="shit" data-gocm="${c.id}" data-h="${h}"><span class="sln">${c.source === "reader" ? "📖" : "💬"}</span><span class="stx"><b>${esc(c.author)}</b>${c.shareName ? ` <span class="muted">(${esc(c.shareName)})</span>` : ""}: ${esc(c.body)}${c.quote ? `<br><span class="muted">on “${esc(c.quote.slice(0, 90))}${c.quote.length > 90 ? "…" : ""}”</span>` : ""}</span></div>`).join("")}</div>`).join("")
    : `<p class="muted">No open comments.</p>`;
};
document.addEventListener("click", async e => {
  const g = e.target.closest("[data-gocm]"); if (!g) return;
  await select(g.dataset.h);
  const wait = () => new Promise(r => setTimeout(r, 400)); await wait();
  const r = (S.cmRanges || []).find(r => r.c.id === g.dataset.gocm);
  if (r) { S.cmCur = r.c.id; goToRange(r.a, r.b); renderCm(); showTip(); }
  else if (!narrow()) toast("That comment's text has changed; it's listed in the panel on the right");
});

// ------------------------------------------------------------- snapshots
function renderSnapList() {
  const box = $("#iSnaps"); if (!box) return;
  const list = S.snaps || [];
  box.classList.remove("muted");
  box.innerHTML = list.length ? list.slice(0, 30).map(s => `<div class="snap" data-sid="${s.id}">
      <div><b>${esc(s.label || "Snapshot")}</b>${s.auto ? ` <span class="muted">(auto)</span>` : ""}</div>
      <div class="meta">${ago(s.time)} · ${fmt(s.words)} words <a data-scmp="${s.id}">Compare</a><a data-srest="${s.id}">Restore</a><a data-sdel="${s.id}">✕</a></div></div>`).join("")
    : `<p class="muted">None yet. Take one before a big rewrite.</p>`;
}
$("#iSnap").onclick = () => guard(async () => {
  if (!S.doc) return;
  const label = await askText("Name this snapshot", "Before rewrite " + new Date().toLocaleDateString(undefined, { day: "numeric", month: "short" }));
  if (label === null) return;
  if (S.dirty) await save();
  await api("POST", "/api/snapshots/" + S.doc.handle, { label });
  S.snaps = (await api("GET", "/api/snapshots/" + S.doc.handle)).snapshots; renderSnapList(); toast("Snapshot saved");
});
$("#iSnaps").addEventListener("click", e => {
  const c = e.target.closest("[data-scmp]"), r = e.target.closest("[data-srest]"), d = e.target.closest("[data-sdel]");
  if (c) compareSnapshot(c.dataset.scmp);
  if (r) restoreSnapshot(r.dataset.srest);
  if (d) guard(async () => {
    if (!confirm("Delete this snapshot?")) return;
    await api("DELETE", `/api/snapshots/${S.doc.handle}/${d.dataset.sdel}`);
    S.snaps = S.snaps.filter(s => s.id !== d.dataset.sdel); renderSnapList();
  });
});
async function restoreSnapshot(sid) {
  const s = S.snaps.find(x => x.id === sid);
  if (!confirm(`Replace this chapter with the version “${s?.label || "snapshot"}” from ${ago(s.time)}?\n\nThe current text is kept as a snapshot first, so you can switch back.`)) return;
  await guard(async () => {
    if (S.dirty) await save();
    await api("POST", `/api/snapshots/${S.doc.handle}/${sid}/restore`);
    $("#cmpView").hidden = true;
    await reloadDocKeepPos(); await load();
    S.snaps = (await api("GET", "/api/snapshots/" + S.doc.handle)).snapshots; renderSnapList(); renderInfo(); toast("Restored");
  });
}
async function compareSnapshot(sid) {
  if (S.dirty) await save();
  S.cmp = { sid };
  $("#cmpSel").innerHTML = S.snaps.map(s => `<option value="${s.id}" ${s.id === sid ? "selected" : ""}>${esc(s.label || "Snapshot")} · ${ago(s.time)}</option>`).join("");
  $("#cmpTitle").textContent = findNode(S.doc.handle)?.name || "";
  $("#cmpView").hidden = false;
  await drawCompare();
}
async function drawCompare() {
  const sid = $("#cmpSel").value; S.cmp.sid = sid;
  const old = (await api("GET", `/api/snapshots/${S.doc.handle}/${sid}`)).text, cur = ed.value;
  const dmp = new diff_match_patch(); dmp.Diff_Timeout = 2;
  const diffs = dmp.diff_main(old, cur); dmp.diff_cleanupSemantic(diffs);
  let added = 0, removed = 0;
  const wc = t => (t.match(/[\p{L}\p{N}’']+/gu) || []).length;
  const html = diffs.map(([op, t]) => {
    if (op === 0) return esc(t);
    if (op === 1) { added += wc(t); return `<ins>${esc(t)}</ins>`; }
    removed += wc(t); return `<del>${esc(t)}</del>`;
  }).join("");
  $("#cmpSum").innerHTML = diffs.length === 1 && diffs[0][0] === 0 ? "No differences" : [added ? `<ins>+${fmt(added)} words</ins>` : "", removed ? `<del>−${fmt(removed)} words</del>` : "", !added && !removed ? "Only spacing or punctuation changed" : ""].join(" ");
  $("#cmpBody").innerHTML = html;
  $("#cmpView").scrollTop = 0; S.cmp.i = -1;
}
$("#cmpSel").onchange = () => guard(drawCompare);
$("#cmpClose").onclick = () => { $("#cmpView").hidden = true; };
$("#cmpRestore").onclick = () => restoreSnapshot(S.cmp.sid);
$("#cmpNext").onclick = () => {
  const ch = $$("#cmpBody ins, #cmpBody del"); if (!ch.length) return;
  S.cmp.i = (S.cmp.i + 1) % ch.length;
  ch[S.cmp.i].scrollIntoView({ block: "center", behavior: "smooth" });
  ch.forEach((x, i) => x.classList.toggle("on", i === S.cmp.i));
};
document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("#cmpView").hidden) $("#cmpView").hidden = true; });

// ------------------------------------------------------------- split and merge
$("#iSplit").onclick = () => guard(async () => {
  if (!S.doc || ed.readOnly) return;
  const pos = ed.selectionStart, v = ed.value;
  if (pos <= 0 || pos >= v.length || !v.slice(pos).trim()) return alert("Put the cursor where the new document should start, then tap Split.");
  const after = v.slice(pos).replace(/^[^\S\n]*\n?/, "");
  const head = after.trimStart().match(/^#{1,4}!?\s*(.+)$/m);
  const name = await askText("Name of the new document (everything after the cursor)", head && after.trimStart().startsWith("#") ? head[1].trim() : (findNode(S.doc.handle)?.name || "") + " (2)");
  if (!name) return;
  if (S.dirty) await save();
  const r = await api("POST", `/api/docs/${S.doc.handle}/split`, { before: v.slice(0, pos), after, name });
  await load(); await reloadDocKeepPos();
  toast(`Split: the rest is now “${r.name}”`);
});
$("#iMerge").onclick = () => guard(async () => {
  if (!S.doc || ed.readOnly) return;
  const n = findNode(S.doc.handle), par = findNode(n.parent);
  const sibs = par.children, nxt = sibs.slice(sibs.indexOf(n) + 1).find(x => x.type === "FILE");
  if (!nxt) return alert("There's no document after this one in the same folder.");
  if (!confirm(`Add “${nxt.name}” to the end of this document?\n\n“${nxt.name}” moves to the Trash afterwards. Both are kept as snapshots first.`)) return;
  if (S.dirty) await save();
  await api("POST", `/api/docs/${S.doc.handle}/merge-next`);
  await load(); await reloadDocKeepPos(); toast(`Merged “${nxt.name}” into this document`);
});

// ------------------------------------------------------------- drag and drop (mouse and touch)
// Mouse: just drag. Touch: press and hold for a moment, then drag.
function makeDraggable(container, rowSel, opt) {
  if (!container || container._dnd) return; container._dnd = true;
  let st = null, ghost = null, over = null, where = null, timer = null, scrollRaf = null, lastY = 0;
  const clear = () => { $$(".drop-before,.drop-after,.drop-into", container).forEach(x => x.classList.remove("drop-before", "drop-after", "drop-into")); };
  const end = () => {
    clearTimeout(timer); cancelAnimationFrame(scrollRaf); clear(); ghost?.remove(); ghost = null;
    document.body.classList.remove("dragging"); st?.el.classList.remove("drag-src"); st = null; over = null;
  };
  const begin = () => {
    st.active = true; navigator.vibrate?.(12);
    const r = st.el.getBoundingClientRect();
    ghost = st.el.cloneNode(true); ghost.className += " drag-ghost";
    Object.assign(ghost.style, { width: r.width + "px", left: r.left + "px", top: r.top + "px" });
    document.body.appendChild(ghost); document.body.classList.add("dragging"); st.el.classList.add("drag-src");
    st.dx = st.x - r.left; st.dy = st.y - r.top;
    const auto = () => {
      const cr = container.getBoundingClientRect(), sc = container.scrollHeight > container.clientHeight ? container : document.scrollingElement;
      if (lastY < cr.top + 40) sc.scrollTop -= 10; else if (lastY > Math.min(cr.bottom, innerHeight) - 40) sc.scrollTop += 10;
      scrollRaf = requestAnimationFrame(auto);
    };
    scrollRaf = requestAnimationFrame(auto);
  };
  container.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    const el = e.target.closest(rowSel); if (!el || !container.contains(el)) return;
    const h = opt.handle(el); if (!h || opt.canDrag?.(h) === false) return;
    st = { el, h, x: e.clientX, y: e.clientY, touch: e.pointerType !== "mouse", active: false };
    if (st.touch) timer = setTimeout(() => st && begin(), 380);
  });
  window.addEventListener("pointermove", e => {
    if (!st) return;
    const moved = Math.hypot(e.clientX - st.x, e.clientY - st.y);
    if (!st.active) {
      if (st.touch) { if (moved > 8) { clearTimeout(timer); st = null; } return; }
      if (moved < 6) return;
      begin();
    }
    lastY = e.clientY;
    ghost.style.left = (e.clientX - st.dx) + "px"; ghost.style.top = (e.clientY - st.dy) + "px";
    const t = document.elementFromPoint(e.clientX, e.clientY)?.closest(rowSel);
    clear(); over = null; where = null;
    if (!t || !container.contains(t)) return;
    const th = opt.handle(t);
    if (th === st.h || opt.isInside?.(th, st.h)) return;
    const r = t.getBoundingClientRect(), wide = r.width > container.clientWidth * 0.7;
    const rel = wide ? (e.clientY - r.top) / r.height : (e.clientX - r.left) / r.width;
    where = opt.canInto(th) && rel > 0.28 && rel < 0.72 ? "into" : rel < 0.5 ? "before" : "after";
    over = th; t.classList.add("drop-" + where);
  });
  window.addEventListener("touchmove", e => { if (st?.active) e.preventDefault(); }, { passive: false });
  window.addEventListener("pointerup", () => {
    if (!st) return;
    const was = st.active, h = st.h, t = over, w = where;
    end();
    if (!was) return;
    window.addEventListener("click", ev => { ev.stopPropagation(); ev.preventDefault(); }, { capture: true, once: true });
    setTimeout(() => window.dispatchEvent(new Event("click")), 0);   // removes the click blocker if no click follows
    if (t && w) guard(() => opt.onDrop(h, t, w));
  });
  window.addEventListener("pointercancel", end);
  container.addEventListener("contextmenu", e => { if (st) e.preventDefault(); });
}
function isInside(h, ancestor) {
  let n = findNode(h);
  while (n && n.parent) { if (n.parent === ancestor) return true; n = findNode(n.parent); }
  return false;
}
async function dropNear(h, targetH, where) {
  const t = findNode(targetH); if (!t) return;
  let parent, index;
  if (where === "into" || t.type === "ROOT") { parent = t.handle; index = t.children.filter(c => c.handle !== h).length; }
  else if (where === "after" && t.type !== "FILE" && t.children.length && !S.collapsed.has(t.handle)) { parent = t.handle; index = 0; }
  else {
    parent = t.parent;
    const sibs = findNode(parent).children.filter(c => c.handle !== h);
    index = sibs.findIndex(c => c.handle === targetH) + (where === "after" ? 1 : 0);
  }
  if (S.dirty) await save();
  await api("PATCH", "/api/items/" + h, { parent, index });
  await load();
  if (S.view === "outline") renderOutline();
}
makeDraggable($("#tree"), ".node", {
  handle: el => el.dataset.h,
  canDrag: h => findNode(h)?.type !== "ROOT",
  canInto: h => findNode(h)?.type !== "FILE",
  isInside,
  onDrop: dropNear,
});

// ------------------------------------------------------------- plot grid
const PG_MODES = [["PLOT", "Plotlines", "@plot"], ["CHARACTER", "Characters", "@char"], ["WORLD", "Locations", "@location"],
  ["OBJECT", "Objects", "@object"], ["ENTITY", "Organisations", "@entity"], ["TIMELINE", "Timeline", "@time"]];
async function renderPlot() {
  S.index = await api("GET", "/api/index");
  const mode = localStorage.getItem("sc_pgmode") || "PLOT";
  const [cls, label, kw] = PG_MODES.find(m => m[0] === mode) || PG_MODES[0];
  const tags = Object.values(S.index.tags).filter(t => t.class === cls).sort((a, b) => a.tag.localeCompare(b.tag));
  const docs = manuscriptDocs();
  const refsOf = d => {
    const out = {};
    Object.entries(d.refs || {}).forEach(([k, vs]) => vs.forEach(v => { const t = v.split("|")[0].trim().toLowerCase(); (out[t] ||= []).push(k); }));
    return out;
  };
  const counts = {};
  const rows = docs.map(d => {
    if (d.level === 0) return "";
    if (d.level === 1) return `<tr class="pgpart"><th scope="row"><a data-open="${d.handle}">${esc(d.title)}</a></th><td colspan="${tags.length || 1}"></td></tr>`;
    const r = refsOf(d);
    return `<tr><th scope="row"><a data-open="${d.handle}">${esc(d.name)}</a></th>${tags.map(t => {
      const ks = r[t.tag.toLowerCase()] || [], on = ks.length > 0;
      if (on) counts[t.tag] = (counts[t.tag] || 0) + 1;
      const pov = ks.includes("@pov"), focus = ks.includes("@focus");
      const txt = pov ? "POV" : focus ? "F" : on ? "●" : "";
      const tip = `${d.name} · ${t.tag}: ${on ? ks.map(k => k.slice(1)).join(", ") : "not in this chapter"}. Tap to ${on && !pov ? "remove" : "add"}.`;
      return `<td class="pgc ${on ? "on" : ""}" data-h="${d.handle}" data-t="${esc(t.tag)}" data-on="${on ? 1 : 0}" data-pov="${pov || focus ? 1 : 0}" title="${esc(tip)}">${txt}</td>`;
    }).join("") || "<td></td>"}</tr>`;
  }).join("");
  $("#plot").innerHTML = `<div class="row pgbar">${PG_MODES.map(m => `<button class="${m[0] === cls ? "on" : ""}" data-pgm="${m[0]}">${m[1]}</button>`).join("")}
      <span class="sp"></span><button id="pgNew">+ New ${label.toLowerCase().replace(/s$/, "")}</button></div>
    ${tags.length ? `<div class="pgwrap"><table class="pg"><thead><tr><th></th>${tags.map(t => `<th scope="col"><a data-open="${t.handle}" title="${esc(t.name)}">${esc(t.tag)}</a><small>${counts[t.tag] || 0}</small></th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>
      <p class="muted pghint">Tap a square to add or remove a ${label.toLowerCase().replace(/s$/, "")} in that chapter (it edits the chapter's <code>${kw}</code> line). ${cls === "CHARACTER" ? "POV and F (focus) come from the <code>@pov</code> and <code>@focus</code> lines; change those in the chapter. " : ""}Tap a name to open it.</p>`
    : `<p class="muted">No ${label.toLowerCase()} yet. Add one with the button above, or give a note in that folder a line like <code>@tag: Name</code>.</p>`}`;
}
document.addEventListener("click", e => {
  const m = e.target.closest("[data-pgm]");
  if (m) { localStorage.setItem("sc_pgmode", m.dataset.pgm); return guard(renderPlot); }
  if (e.target.id === "pgNew") return guard(async () => {
    const mode = localStorage.getItem("sc_pgmode") || "PLOT";
    const root = S.project.tree.find(r => r.class === mode); if (!root) return alert("This project has no folder for that yet.");
    const name = await askText("Name"); if (!name) return;
    const tag = name.replace(/[^\p{L}\p{N}_]/gu, "");
    const r = await api("POST", "/api/items", { parent: root.handle, name, kind: "FILE" });
    await api("PUT", "/api/docs/" + r.handle, { text: `# ${name}\n\n@tag: ${tag}\n\n` });
    await load(); renderPlot();
  });
  const c = e.target.closest(".pgc");
  if (c) {
    if (c.dataset.pov === "1") return toast("POV and focus are set on the chapter's @pov / @focus lines");
    const mode = localStorage.getItem("sc_pgmode") || "PLOT", kw = (PG_MODES.find(m => m[0] === mode) || PG_MODES[0])[2];
    guard(async () => {
      if (S.dirty && S.doc?.handle === c.dataset.h) await save();
      c.classList.toggle("on"); c.textContent = c.dataset.on === "1" ? "" : "●";
      await api("POST", `/api/docs/${c.dataset.h}/ref`, { keyword: kw, tag: c.dataset.t, on: c.dataset.on !== "1" });
      if (S.doc?.handle === c.dataset.h) await reloadDocKeepPos();
      await renderPlot();
    });
  }
});

// ------------------------------------------------------------- timeline: in story order
const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
function parseWhen(s) {
  if (!s) return null;
  const t = s.toLowerCase(); let m;
  if ((m = t.match(/^\s*(\d{4})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?/))) return { key: +m[1] * 1e6 + (+(m[2] || 0)) * 1e4 + (+(m[3] || 0)), iso: m[3] ? new Date(+m[1], +m[2] - 1, +m[3]) : null };
  let y = null;
  if ((m = t.match(/\byear\s*(\d+)/))) y = +m[1];
  else if ((m = t.match(/\b(1[5-9]\d\d|2\d\d\d)\b/))) y = +m[1];
  const mi = MONTHS.findIndex(x => new RegExp("\\b" + x).test(t)), mo = mi + 1;
  let d = 0;
  if ((m = t.match(/\bday\s*(\d+)/))) d = +m[1];
  else if (mo && (m = t.match(/\b(\d{1,2})(?:st|nd|rd|th)?\b/)) && +m[1] !== y) d = +m[1];
  if (y === null && !mo && !d) return null;
  return { key: (y || 0) * 1e6 + mo * 1e4 + d, iso: null };
}
const _renderTimeline = renderTimeline;
renderTimeline = async function () {
  const mode = localStorage.getItem("sc_tlmode") || "tags";
  const bar = `<div class="row pgbar"><button data-tlm="tags" class="${mode === "tags" ? "on" : ""}">By timeline notes</button><button data-tlm="story" class="${mode === "story" ? "on" : ""}">In story order</button></div>`;
  if (mode === "tags") { await _renderTimeline(); $("#timeline").insertAdjacentHTML("afterbegin", bar); return; }
  S.index = await api("GET", "/api/index");
  const docs = manuscriptDocs().filter(d => d.level !== 0 && d.level !== 1);
  docs.forEach((d, i) => { d._n = i + 1; d._w = parseWhen(d.when); });
  let maxKey = -Infinity;
  docs.forEach(d => { if (d._w) { d._back = d._w.key < maxKey; maxKey = Math.max(maxKey, d._w.key); } });
  const dated = docs.filter(d => d._w).sort((a, b) => a._w.key - b._w.key || a._n - b._n), undated = docs.filter(d => !d._w);
  const row = (d, prev) => {
    let gap = "";
    if (prev?._w?.iso && d._w?.iso) { const days = Math.round((d._w.iso - prev._w.iso) / 864e5); if (days > 0) gap = `<div class="tlgap">${days === 1 ? "next day" : days < 60 ? `${days} days later` : `${Math.round(days / 30.4)} months later`}</div>`; }
    return `${gap}<div class="tlrow"><span class="tln" title="Position in the book">#${d._n}</span>
      <a data-open="${d.handle}" class="tlname">${esc(d.name)}</a>${d._back ? `<span class="tlback" title="Happens before a chapter that comes earlier in the book">↩ earlier than a previous chapter</span>` : ""}
      <input class="tlwhen" data-h="${d.handle}" value="${esc(d.when || "")}" placeholder="When? e.g. 2029-03-14 or Year 2, March">
      <div class="muted tlsyn">${esc(d.synopsis || "")}</div></div>`;
  };
  $("#timeline").innerHTML = bar + `<p class="muted">Give each chapter a date in the story to see the events in the order they happen, with flashbacks flagged.
      Any form works: <code>2029-03-14</code>, <code>March 2030</code>, <code>Year 2, Day 40</code>. It's saved in the chapter as <code>%Story.When:</code>, which novelWriter's Story view shows too.</p>
    <div class="tl">${dated.map((d, i) => row(d, dated[i - 1])).join("") || "<p class='muted'>No chapters have a story date yet.</p>"}</div>
    ${undated.length ? `<h3>No story date yet</h3><div class="tl">${undated.map(d => row(d)).join("")}</div>` : ""}`;
};
document.addEventListener("click", e => { const m = e.target.closest("[data-tlm]"); if (m) { localStorage.setItem("sc_tlmode", m.dataset.tlm); guard(renderTimeline); } });
document.addEventListener("change", e => {
  const i = e.target.closest(".tlwhen"); if (!i) return;
  guard(async () => {
    if (S.dirty && S.doc?.handle === i.dataset.h) await save();
    await api("PUT", `/api/docs/${i.dataset.h}/when`, { when: i.value });
    if (S.doc?.handle === i.dataset.h) await reloadDocKeepPos();
    await renderTimeline();
  });
});
document.addEventListener("keydown", e => { if (e.key === "Enter" && e.target.classList?.contains("tlwhen")) e.target.blur(); });

// ------------------------------------------------------------- writing statistics
async function renderStats() {
  const scope = $("#stScope")?.value || "";
  const r = await api("GET", "/api/stats" + (scope ? "?docs=" + scope : ""));
  const docs = manuscriptDocs().filter(d => d.level !== 0 && d.level !== 1);
  const tile = (v, l, tip) => `<div class="tile" title="${esc(tip || "")}"><b>${v}</b><span>${l}</span></div>`;
  const maxW = Math.max(1, ...r.chapters.map(c => c.words));
  const avgW = r.chapters.length ? r.total / r.chapters.length : 0;
  const spreadLabels = ["1–5", "6–10", "11–15", "16–20", "21–30", "31+"], maxS = Math.max(1, ...r.sentenceSpread);
  $("#stats").innerHTML = `<div class="row pgbar"><label>Show <select id="stScope"><option value="">The whole manuscript</option>${docs.map(d => `<option value="${d.handle}" ${d.handle === scope ? "selected" : ""}>${esc(d.name)}</option>`).join("")}</select></label></div>
    <div class="tiles">
      ${tile(fmt(r.total), "words")}
      ${tile(r.readingMinutes >= 60 ? `${Math.floor(r.readingMinutes / 60)} h ${r.readingMinutes % 60} min` : r.readingMinutes < 1 ? "< 1 min" : `${r.readingMinutes} min`, "to read", "At 250 words a minute")}
      ${tile(r.avgSentence, "words per sentence", `${fmt(r.sentences)} sentences; the longest has ${r.longestSentence} words`)}
      ${tile(r.dialogue + "%", "dialogue", "Share of words inside quotation marks")}
      ${tile(fmt(r.uniqueWords), "different words")}
      ${tile(r.lyPer1000, "-ly words per 1,000", `${fmt(r.lyWords)} words ending in -ly (quickly, softly…)`)}
    </div>
    ${!scope && r.chapters.length > 1 ? `<h3>Chapter lengths</h3>
    <div class="hbars" role="table" aria-label="Words per chapter">${r.chapters.map(c => `<div class="hb" role="row" title="${esc(c.name)}: ${fmt(c.words)} words · ${c.avgSentence} words per sentence · ${c.dialogue}% dialogue">
      <a data-open="${c.handle}" role="cell" class="hbl">${esc(c.name)}</a><span class="hbt" role="cell"><span class="hbf" style="width:${(c.words / maxW * 100).toFixed(1)}%"></span><span class="hbavg" style="left:${(avgW / maxW * 100).toFixed(1)}%"></span></span><span class="hbv" role="cell">${fmt(c.words)}</span></div>`).join("")}</div>
    <p class="muted small">The thin line marks the average chapter, ${fmt(Math.round(avgW))} words.</p>` : ""}
    <h3>Sentence lengths</h3>
    <div class="vbars" role="table" aria-label="Sentences by length">${r.sentenceSpread.map((n, i) => `<div class="vb" role="row" title="${fmt(n)} sentences of ${spreadLabels[i]} words"><span class="vbv" role="cell">${fmt(n)}</span><span class="vbt"><span class="vbf" style="height:${(n / maxS * 100).toFixed(1)}%"></span></span><span class="vbl" role="cell">${spreadLabels[i]}</span></div>`).join("")}</div>
    <p class="muted small">Number of sentences by how many words they have. A mix of short and long reads well.</p>
    <h3>Most used words</h3>
    <div class="wchips">${r.topWords.map(([w, n]) => `<span class="chip" data-stw="${esc(w)}" title="Find “${esc(w)}”">${esc(w)} <b>${n}</b></span>`).join("") || "<span class='muted'>Not enough text yet.</span>"}</div>
    <p class="muted small">Common words like “the” and “said” are left out. Tap a word to find it.</p>
    <h3>Repeated phrases</h3>
    <div class="phr">${r.phrases.map(([p, n]) => `<div data-stw="${esc(p)}" title="Find this phrase"><span>“${esc(p)}”</span><b>${n}×</b></div>`).join("") || "<p class='muted'>No phrase of three words or more is repeated three times or more.</p>"}</div>`;
  $("#stScope").onchange = () => guard(renderStats);
}
document.addEventListener("click", e => {
  const w = e.target.closest("[data-stw]"); if (!w) return;
  $("#sQ").value = w.dataset.stw; $("#sR").value = ""; $("#sCase").checked = false; $("#sWord").checked = true; $("#sScope").value = "novel";
  showView("search").then(runSearch);
});

// ------------------------------------------------------------- beta reader links
async function renderShares() {
  const r = await api("GET", "/api/shares");
  S.shareBase = r.base;
  const docs = manuscriptDocs();
  const desc = s => s.docs?.length ? `${s.docs.length} of ${docs.length} documents` : "The whole manuscript";
  $("#shares").innerHTML = `<p class="muted">A link lets someone read chosen chapters in their browser, without an account and without being able to change anything. They can select text to leave comments, which appear in your chapters and on the To-dos page. Links always show your latest text.</p>
    ${r.shares.length ? r.shares.map(s => `<div class="shr ${s.active && !s.expired ? "" : "off"}" data-tok="${s.token}">
      <div class="shrh"><b>${esc(s.name)}</b> <span class="muted">${desc(s)}${s.comments ? " · comments on" : ""} · ${s.expires ? (s.expired ? "expired " : "until ") + new Date(s.expires).toLocaleDateString() : "no end date"}</span></div>
      <div class="shrurl"><input readonly value="${esc(s.url)}"><button data-shcopy>Copy</button>${navigator.share ? "<button data-shshare>Share…</button>" : ""}</div>
      <div class="muted small">${s.views ? `Opened ${s.views} time${s.views > 1 ? "s" : ""}, last ${ago(s.lastView)}` : "Not opened yet"} · ${s.commentCount} comment${s.commentCount === 1 ? "" : "s"}
        · <a data-shtog>${s.active ? "Switch off" : "Switch on"}</a> · <a data-shedit>Chapters…</a> · <a data-shdel>Delete</a></div></div>`).join("") : ""}
    <button id="shNew" class="primary">+ New reader link</button>
    <details class="shsetup" ${r.shares.length ? "" : "open"}><summary>Making links work outside your Tailscale network</summary>
      <p>Your Scriptorium is private to your Tailscale devices. Reader links use <b>Tailscale Funnel</b> to make only the reading pages (addresses starting <code>/r/</code>) public, on port 8443. The rest of Scriptorium stays private.</p>
      <ol><li>In the Tailscale admin console, open <b>Access controls</b> and allow Funnel for this device. Tailscale shows a one-click button for this the first time you need it.</li>
        <li>Add the port 8443 section from the README to the <code>serve.json</code> file in Scriptorium's <code>tailscale</code> folder, then restart the container.</li>
        <li>Links look like <code>${esc(r.base)}/r/…</code>. To use a different address, set <code>SHARE_URL</code> in <code>docker-compose.yml</code>.</li></ol></details>`;
}
async function shareDialog(existing) {
  const docs = manuscriptDocs(), chosen = new Set(existing?.docs || []);
  const rows = docs.map(d => `<label class="exdoc" style="--d:${d.level === 1 || d.level === 0 ? 0 : 1}"><input type="checkbox" value="${d.handle}" ${!existing || !chosen.size || chosen.has(d.handle) ? "checked" : ""}> ${esc(d.name)}</label>`).join("");
  $("#dlgOk").textContent = existing ? "Save" : "Create link";
  const ok = await ask(existing ? "Chapters for this link" : "New reader link", `<div class="exform">
    ${existing ? "" : `<label>Who is it for?<input id="shName" placeholder="e.g. Beta readers, Mum, Writing group"></label>`}
    <div class="row exsel"><span>Chapters they can read</span><button type="button" id="exAll">All</button><button type="button" id="exNone">None</button></div>
    <div class="exlist">${rows}</div>
    ${existing ? "" : `<label>Link stops working<select id="shDays"><option value="0">Never (until you switch it off)</option><option value="7">After a week</option><option value="30" selected>After a month</option><option value="90">After 3 months</option></select></label>
    <label class="exchk"><input type="checkbox" id="shCm" checked> Let them leave comments</label>`}</div>`, existing ? null : "#shName");
  $("#dlgOk").textContent = "OK";
  if (!ok) return;
  const all = $$("#dlgBody .exlist input"), on = all.filter(c => c.checked).map(c => c.value);
  if (!on.length) return alert("Tick at least one chapter.");
  const docsSel = on.length === all.length ? [] : on;
  if (existing) await api("PATCH", "/api/shares/" + existing.token, { docs: docsSel });
  else {
    const s = await api("POST", "/api/shares", { name: $("#shName").value || "Readers", docs: docsSel, days: +$("#shDays").value, comments: $("#shCm").checked, number: true });
    try { await navigator.clipboard.writeText(s.url); toast("Link created and copied"); } catch { toast("Link created"); }
  }
  if (S.view === "settings") renderShares(); else showView("settings").then(() => $("#shares").scrollIntoView());
}
document.addEventListener("click", e => {
  if (e.target.id === "shNew" || e.target.id === "tShare") return guard(() => shareDialog());
  const box = e.target.closest(".shr"); if (!box) return;
  const tok = box.dataset.tok, url = box.querySelector("input").value;
  guard(async () => {
    if (e.target.hasAttribute("data-shcopy")) { await navigator.clipboard.writeText(url); toast("Link copied"); }
    if (e.target.hasAttribute("data-shshare")) await navigator.share({ title: S.project.name, url }).catch(() => {});
    if (e.target.hasAttribute("data-shtog")) { await api("PATCH", "/api/shares/" + tok, { active: box.classList.contains("off") }); renderShares(); }
    if (e.target.hasAttribute("data-shdel") && confirm("Delete this link? Anyone who has it won't be able to read any more. Their comments are kept.")) { await api("DELETE", "/api/shares/" + tok); renderShares(); }
    if (e.target.hasAttribute("data-shedit")) { const r = await api("GET", "/api/shares"); await shareDialog(r.shares.find(s => s.token === tok)); }
  });
});

// ------------------------------------------------------------- status label editor (Settings)
function renderLabels() {
  const L = S.project.statusLabels, colors = Object.keys(LABEL_COLORS).filter(c => c !== "base" && c !== "default");
  const block = (kind, title, help) => `<div class="lbl" data-kind="${kind}"><h3>${title}</h3><p class="muted small">${help}</p>
    ${(L[kind] || []).map(l => `<div class="lblrow" data-key="${l.key}"><span class="sdot" style="background:${labelColor(l.color)}"></span>
      <select class="lc">${colors.map(c => `<option value="${c}" ${c === l.color ? "selected" : ""}>${c}</option>`).join("")}${colors.includes(l.color) ? "" : `<option value="${esc(l.color)}" selected>${esc(l.color)}</option>`}</select>
      <input class="ln" value="${esc(l.name)}"><button class="icon" data-lrm title="Remove">✕</button></div>`).join("")}
    <div class="row"><button data-ladd>+ Add</button><button data-lsave class="primary">Save</button></div></div>`;
  $("#labels").innerHTML = block("status", "Manuscript status", "For chapters and scenes, e.g. Outline, First draft, Revised, Done.") +
    block("importance", "Note importance", "For character, plot and other notes.");
}
document.addEventListener("click", e => {
  const box = e.target.closest(".lbl"); if (!box) return;
  if (e.target.hasAttribute("data-lrm")) e.target.closest(".lblrow").remove();
  if (e.target.hasAttribute("data-ladd")) {
    box.querySelector(".row").insertAdjacentHTML("beforebegin", `<div class="lblrow" data-key=""><span class="sdot"></span><select class="lc">${Object.keys(LABEL_COLORS).filter(c => c !== "base" && c !== "default").map(c => `<option>${c}</option>`).join("")}</select><input class="ln" placeholder="Label name"><button class="icon" data-lrm>✕</button></div>`);
    box.querySelector(".lblrow:last-of-type .ln")?.focus();
  }
  if (e.target.hasAttribute("data-lsave")) guard(async () => {
    const entries = $$(".lblrow", box).map(r => ({ key: r.dataset.key || null, name: $(".ln", r).value, color: $(".lc", r).value }));
    S.project.statusLabels = await api("PUT", "/api/labels", { kind: box.dataset.kind, entries });
    await load(); renderLabels(); toast("Labels saved");
  });
});
document.addEventListener("change", e => { if (e.target.classList?.contains("lc")) e.target.parentElement.querySelector(".sdot").style.background = labelColor(e.target.value); });
const _renderSettings = renderSettings;
renderSettings = async function () { renderLabels(); await Promise.all([_renderSettings(), renderShares().catch(err => { $("#shares").textContent = err.message; })]); };

// ------------------------------------------------------------- import
$("#tImport").onclick = () => guard(async () => {
  const novel = S.project.tree.find(r => r.class === "NOVEL");
  const sel = S.sel && findNode(S.sel), target = sel ? (sel.type === "FILE" ? sel.parent : sel.handle) : novel?.handle;
  $("#dlgOk").textContent = "Import";
  const asking = ask("Import a file", `<div class="exform">
    <label>File (Word .docx, Markdown .md or text .txt)<input type="file" id="impFile" accept=".docx,.md,.markdown,.txt,.text"></label>
    <label>Put it in<select id="impTo">${folderOptions()}</select></label>
    <label class="exchk"><input type="checkbox" id="impSplit" checked> Make a separate document for each chapter (split at chapter headings)</label>
    <p class="muted exhint">Headings, bold and italic are kept. In a file without heading styles, lines like “Chapter 3” or “Prologue” are used as chapter headings.</p></div>`);
  if (target) $("#impTo").value = target;
  const ok = await asking;
  $("#dlgOk").textContent = "OK";
  if (!ok) return;
  const f = $("#impFile").files[0]; if (!f) return alert("Choose a file first.");
  const to = $("#impTo").value;
  toast("Importing…");
  const q = new URLSearchParams({ parent: to, filename: f.name, split: $("#impSplit").checked ? 1 : 0 });
  const r = await fetch("/api/import?" + q, { method: "POST", headers: { "X-Project": S.pid, "Content-Type": "application/octet-stream" }, body: await f.arrayBuffer() });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.detail || r.statusText);
  await load();
  if (d.created?.length) await select(d.created[0].handle);
  toast(`Imported ${d.created.length} document${d.created.length === 1 ? "" : "s"}`);
});

// ------------------------------------------------------------- views and links
const _showView = showView;
showView = async function (v) {
  await _showView(v);
  if (v === "plot") guard(renderPlot);
  if (v === "stats") guard(renderStats);
  if (v !== "write") document.body.classList.remove("info-open");
};
if (location.hash === "#comments") setTimeout(() => showView("todos").then(() => $("#todoComments")?.scrollIntoView()), 1500);
