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
function parseTime(t) {  // 1:23:45, 83:45, 83m, 1h23m, 1h 23m 45s
  const s = String(t).trim().toLowerCase();
  const u = s.match(/^(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+(?:\.\d+)?)\s*s)?$/);
  if (u && (u[1] || u[2] || u[3])) return Math.round(((+u[1] || 0) * 3600 + (+u[2] || 0) * 60 + (+u[3] || 0)) * 1000);
  const p = s.split(":").map(Number); if (!s || p.length > 3 || p.some(isNaN)) return null;
  return Math.round(p.reduce((a, v) => a * 60 + v, 0) * 1000); }
const STATUS = { new: "Not started", queued: "Queued", working: "Working", ready: "Ready", review: "Ready to review", missing: "No track yet",
  empty: "No notes", "no-subs": "No subtitles", "no-sources": "No sources", error: "Error", skipped: "Skipped" };
function pill(status) { status = status || "new"; return `<span class="pill ${esc(status)}">${esc(STATUS[status] || status)}</span>`; }

// Plex can't give a sidecar subtitle file its own title: every app names the track after its language code.
// So say, in each app's words, which track is which.
const TRACK_LABELS = { zxx: "No linguistic content", mis: "Uncoded language", und: "Unknown" };
function trackLabel(code) {
  code = String(code || "").trim().toLowerCase();
  if (TRACK_LABELS[code]) return TRACK_LABELS[code];
  try { const n = new Intl.DisplayNames(["en"], { type: "language" }).of(code); if (n && n.toLowerCase() !== code) return n; } catch (e) {}
  return code || "?";
}
function trackHelp(lang, combinedLang, combinedOn) {
  const row = (code, what) => `<li><b>${esc(trackLabel(code))}</b> <span class="code">${esc(String(code).toUpperCase())}</span>: ${what}</li>`;
  const combined = combinedOn && combinedLang && combinedLang !== lang;
  return `<b>Watching in Plex, Jellyfin, Emby, Infuse and other apps.</b> Open the subtitles menu and pick the extra track:
    <ul>${row(lang, "trivia only")}${combined ? row(combinedLang, "the dialogue with trivia mixed in, so you don't have to choose") : ""}</ul>
    <span class="hint">The Plex app shows the name (e.g. "${esc(trackLabel(lang))} (SRT External)"), Plezy shows just the code
    (${esc(String(lang).toUpperCase())}${combined ? " and " + esc(String(combinedLang).toUpperCase()) : ""}), and some apps say Unknown.
    Why: Plex can't give a subtitle file its own name, so it names the track after its language code. Factrack uses codes
    that aren't real languages so its tracks never replace your real subtitles. Not in the menu? In Plex, open the
    title's ⋯ menu and choose Refresh Metadata, and make sure the library has "Use local assets" on.</span>`;
}
function renderTrackHelp(root = document) {
  $all(".trackhelp", root).forEach(el => {
    el.innerHTML = trackHelp(el.dataset.lang, el.dataset.combinedLang, el.dataset.combined === "true");
  });
}
document.addEventListener("DOMContentLoaded", () => renderTrackHelp());

// SPEC 5: an AI-written note that no person has checked carries this label and warning.
const UNCHECKED_LABEL = "AI, not checked";
const UNCHECKED_WARNING = "Written by AI and not yet checked by a person, so it may not be accurate. Check its proof.";
function unchecked(n) { return (typeof n.origin === "string" ? n.origin : "ai") !== "human" && n.reviewed !== true; }
