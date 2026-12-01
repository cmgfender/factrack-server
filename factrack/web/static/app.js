async function api(path, opts = {}) {
  const o = { headers: {}, ...opts };
  if (o.body && typeof o.body !== "string") { o.body = JSON.stringify(o.body); o.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, o);
  let data = null;
  try { data = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error((data && data.detail) || `${r.status} ${r.statusText}`);
  return data;
}
function $(sel, el = document) { return el.querySelector(sel); }
function $all(sel, el = document) { return [...el.querySelectorAll(sel)]; }
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
function show(el, text, kind = "") { el.className = "msg " + kind; el.textContent = text; el.hidden = !text; }
function fmt(ms) { const s = Math.max(0, Math.round(ms / 1000)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0"); }
function parseTime(t) { const p = String(t).trim().split(":").map(Number); if (p.some(isNaN)) return null;
  return p.reduce((a, v) => a * 60 + v, 0) * 1000; }
const STATUS = { new: "Not started", queued: "Queued", working: "Working", ready: "Ready", review: "Ready to review", missing: "No track yet",
  empty: "No notes", "no-subs": "No subtitles", "no-sources": "No sources", error: "Error", skipped: "Skipped" };
function pill(status) { status = status || "new"; return `<span class="pill ${esc(status)}">${esc(STATUS[status] || status)}</span>`; }
