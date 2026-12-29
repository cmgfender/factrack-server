// window.BASE is the sub-path the pages are served under behind a reverse proxy (FACTRACK_BASE_PATH), or "".
const BASE = window.BASE || "";
// This page is open on the computer Factrack runs on. Another device, or another container, can't use this address.
const ONLY_HERE = /^(localhost|127\.|\[::1\])/.test(location.hostname);
const onlyHere = (who, use) => `This page is open as ${location.hostname}, which ${who} can't reach. Use this computer's network address
  ${use}, like <code>http://192.168.1.10${location.port ? ":" + location.port : ""}</code>.`;
async function api(path, opts = {}) {
  const o = { headers: {}, ...opts };
  if (o.body && typeof o.body !== "string" && !o.raw) { o.body = JSON.stringify(o.body); o.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path.startsWith("/") ? (window.BASE || "") + path : path, o);
  let data = null;
  try { data = await r.json(); } catch (e) {
    // An interrupted success must reach the page's retry logic, too.
    if (r.ok && r.status !== 204) throw new Error("The server response was incomplete. Please try again.");
  }
  if (!r.ok) {
    const error = new Error((data && data.detail) || `${r.status} ${r.statusText}`);
    error.status = r.status;
    throw error;
  }
  return data;
}
function $(sel, el = document) { return el.querySelector(sel); }
function $all(sel, el = document) { return [...el.querySelectorAll(sel)]; }
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }
// A list is drawn again while a job runs, or when a box in it is ticked. The keyboard goes back to the control it was on.
const spot = el => el.tagName + JSON.stringify(el.dataset) + (el.getAttribute("href") || el.id);
function keepFocus(draw) {
  const at = document.activeElement, was = at && at !== document.body && spot(at);
  draw();
  if (was && !at.isConnected) $all(at.tagName).find(el => spot(el) === was)?.focus({ preventScroll: true });
}
// And a click is lost when what's under it is drawn again between the press and the release: `await pressed` first.
let pressed = null, letGo = () => {};
addEventListener("pointerdown", () => { pressed = new Promise(ok => { letGo = ok; setTimeout(ok, 3000); }); }, true);
for (const type of ["pointerup", "pointercancel"]) addEventListener(type, () => setTimeout(letGo), true);
// The bar at the top can wrap on a phone. It is measured, so that what a link or the keyboard goes to stays clear of it.
addEventListener("DOMContentLoaded", () => {
  const bar = $(".top");
  new ResizeObserver(() => document.documentElement.style.setProperty("--header-gap", Math.ceil(bar.offsetHeight + 14) + "px")).observe(bar, { box: "border-box" });
});
// Enter in a box presses the button it belongs to: data-enter names it, on whatever holds them both.
addEventListener("keydown", e => {
  const box = e.key === "Enter" && !e.isComposing && !e.repeat && e.target.matches?.("input:not([type=checkbox], [type=radio], [type=file], [readonly])")
    && !e.target.form && e.target.closest("[data-enter]");
  if (!box) return;
  const button = $(box.dataset.enter, box) || $(box.dataset.enter);
  if (button && button.offsetParent && !button.disabled) { e.preventDefault(); button.click(); }
});
// "Show" beside a new password: nobody can check dots, and a slip there locks the owner out.
addEventListener("DOMContentLoaded", () => $all("input[data-peek]").forEach(box => {
  const button = document.createElement("button"), row = document.createElement("div");
  button.type = "button"; button.className = "btn"; button.textContent = "Show"; button.setAttribute("aria-label", "Show password");
  row.className = "row"; box.classList.add("grow"); box.replaceWith(row); row.append(box, button);
  button.onclick = () => {
    const hidden = box.type === "text";
    box.type = hidden ? "password" : "text"; button.textContent = hidden ? "Show" : "Hide";
    button.setAttribute("aria-label", hidden ? "Show password" : "Hide password");
  };
}));
// A Copy button beside an address too long to see or select on a phone. Plain http has no clipboard, so there's a second way.
function copyButton(box) {
  const button = document.createElement("button"), row = document.createElement("div");
  button.type = "button"; button.className = "btn"; button.textContent = "Copy";
  button.setAttribute("aria-label", `Copy ${box.getAttribute("aria-label") || ""}`.trim());
  row.className = "row"; box.classList.add("grow"); box.replaceWith(row); row.append(box, button);
  button.onclick = async () => {
    let done = false;
    try { await navigator.clipboard.writeText(box.value); done = true; }
    catch (e) { box.select(); box.setSelectionRange(0, box.value.length); done = document.execCommand("copy"); }
    button.textContent = done ? "Copied" : "Selected";
    setTimeout(() => { button.textContent = "Copy"; }, 2000);
  };
}
function show(el, text, kind = "") { el.className = "msg " + kind; el.textContent = text; el.hidden = !text; }
function fmt(ms) { const s = Math.max(0, Math.round(ms / 1000)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0"); }
function parseTime(t) {  // 1:23:45, 83:45, 83m, 1h23m, 1h 23m 45s
  const s = String(t).trim().toLowerCase();
  const u = s.match(/^(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+(?:\.\d+)?)\s*s)?$/);
  if (u && (u[1] || u[2] || u[3])) return Math.round(((+u[1] || 0) * 3600 + (+u[2] || 0) * 60 + (+u[3] || 0)) * 1000);
  if (!/^\d+(?::[0-5]?\d){0,2}(?:[.,]\d+)?$/.test(s)) return null;
  const p = s.replace(",", ".").split(":").map(Number);
  return Math.round(p.reduce((a, v) => a * 60 + v, 0) * 1000); }
const STATUS = { new: "Not started", queued: "Queued", working: "Working", ready: "Ready", review: "Ready to review", missing: "No facts yet",
  empty: "No facts", "no-subs": "No subtitles", "no-sources": "No sources", error: "Error", skipped: "Skipped", unmatched: "Not matched",
  looking: "Looking up" };
function pill(status) { status = status || "new"; return `<span class="pill ${esc(status)}">${esc(STATUS[status] || status)}</span>`; }

// A title's poster, or a plain tile when there is none. Lists are drawn again often: remember which pictures came and
// which didn't, so nothing flickers or is asked for twice.
const POSTERS = { seen: new Set(), gone: new Set() };
function posterImg(it) {
  if (!it.poster) return "";
  const src = `${BASE}/api/ui/items/${encodeURIComponent(it.rating_key)}/poster?v=${encodeURIComponent(it.poster)}`;
  if (POSTERS.gone.has(src)) return "";
  const seen = POSTERS.seen.has(src);
  return `<img data-poster src="${esc(src)}" alt="" ${seen ? 'class="in"' : 'loading="lazy" decoding="async"'}>`;
}
const poster = (it, cls = "") => `<span class="poster ${cls}" aria-hidden="true">${posterImg(it)}</span>`;
for (const type of ["load", "error"]) document.addEventListener(type, e => {
  const img = e.target;
  if (!img.matches?.("img[data-poster]")) return;
  POSTERS[type === "load" ? "seen" : "gone"].add(img.getAttribute("src"));
  if (type === "load") img.classList.add("in"); else img.remove();
}, true);

// Plex can't give a sidecar subtitle file its own title: every app names the track after its language code.
// So say, in each app's words, which track is which.
const TRACK_LABELS = { zxx: "No linguistic content", mis: "Uncoded language", und: "Unknown" };
function trackLabel(code) {
  code = String(code || "").trim().toLowerCase();
  if (TRACK_LABELS[code]) return TRACK_LABELS[code];
  try { const n = new Intl.DisplayNames(["en"], { type: "language" }).of(code); if (n && n.toLowerCase() !== code) return n; } catch (e) {}
  return code || "?";
}
// Where facts appear and how to turn them on, in the same words on every page. WATCH comes from base.html.
const PLAYERS = { plex: "Plex", jellyfin: "Jellyfin", emby: "Emby" };
const playerName = () => PLAYERS[window.WATCH?.kind] || "your player";
function watchTracks(w = window.WATCH) {
  const both = w.combined && w.combinedLang && w.combinedLang !== w.lang;
  // Jellyfin shows the name Factrack gives the file, and Emby shows it (with the code) under "(SRT)"; Plex can't
  if (w.kind === "jellyfin") return { facts: "Factrack", both: both ? "Subtitles + Factrack" : "" };
  if (w.kind === "emby") return { facts: `Factrack.${w.lang}`, both: both ? `Subtitles+Factrack.${w.combinedLang}` : "" };
  return { facts: trackLabel(w.lang), both: both ? trackLabel(w.combinedLang) : "" };
}
// One sentence for places with no room for the steps.
function watchLine(title = "it") {
  return `Play ${title} in ${playerName()}, open the subtitles menu and pick “${watchTracks().facts}”.`;
}
// A sketch of the subtitles menu, so the odd track name is recognised when it turns up.
function trackMenu(w = window.WATCH) {
  const t = watchTracks(w), tail = !w.kind || w.kind === "plex" ? " (SRT External)" : "";
  const row = (name, what) => `<li class="pick"><b>${w.kind === "emby" ? "(SRT) " : ""}${esc(name)}${tail}</b><span>${what}</span></li>`;
  return `<div class="trackmenu"><div class="cap">Subtitles</div><ul><li>Off</li><li>English</li>
    ${row(t.facts, "facts only")}${t.both ? row(t.both, "facts and the dialogue") : ""}</ul></div>`;
}
function trackHelp(w = window.WATCH) {
  const app = esc(playerName()), t = watchTracks(w), codes = [w.lang, t.both && w.combinedLang].filter(Boolean).map(c => esc(String(c).toUpperCase()));
  return `<div class="watchhow"><ol>
      <li><b>Play the title in ${app}</b> as you always do, on a TV, phone or computer.</li>
      <li><b>Open the subtitles menu</b> while it plays.</li>
      <li><b>Pick “${esc(t.facts)}”.</b> ${w.kind === "jellyfin" ? "That’s the facts. It may be on already." : w.kind === "emby" ? "It’s the small line under “(SRT)”." : "That’s Factrack."}${t.both ? ` Want normal subtitles too? Pick “${esc(t.both)}” instead.` : ""}</li>
      <li><b>Keep watching.</b> Facts pop up where subtitles do${String(w.prefix || "").trim() ? `, starting with ${esc(w.prefix.trim())}` : ""}. There can be several minutes between them.</li>
    </ol>${trackMenu(w)}</div>
    <details class="watchmore"><summary>Can’t find it in the menu?</summary><ul>
      ${w.kind === "emby" ? "<li>If two Emby tracks say “(SRT)”, try each at the first fact time. The combined track also shows dialogue. Emby 4.8 may call trivia “No linguistic content”.</li>"
        : `<li>Some apps show only the code (${codes.join(" or ")}) or the word Unknown.</li>`}
      <li>The title must say <b>Ready</b> in the Factrack Library.</li>
      ${!w.kind || w.kind === "plex" ? "<li>In Plex, open the title’s ⋯ menu, choose Refresh Metadata, then reopen the video. Check that the subtitle file is beside the copy you play.</li>"
        : w.kind === "files" ? "<li>Close the video and open it again, so the player sees the new subtitle file.</li>"
        : `<li>In ${app}, open the title’s ⋯ menu and choose Refresh metadata.</li>`}
      ${w.kind === "jellyfin" || w.kind === "emby" ? "" : `<li>Why the odd name? Players name a subtitle file after its language. Factrack uses codes that aren’t real languages, so it never replaces your own subtitles.</li>`}
    </ul></details>
    ${w.kind === "jellyfin" ? `<details class="watchmore"><summary>Facts always on, or never on by themselves</summary><ul>
      <li>Jellyfin decides this for each person, in their own <b>Settings › Subtitles</b>. Unless you change it there, it turns on a subtitle file by itself when it finds one.</li>
      ${w.lang === "zxx" ? "<li><b>Always on</b> (Jellyfin 12 or newer): set Preferred subtitle language to “No linguistic content”.</li>" : ""}
      <li><b>Never by themselves</b>: set Subtitle mode to “Only Forced”. You can still pick Factrack while you watch.</li>
    </ul></details>` : ""}`;
}
function renderTrackHelp(root = document) {
  $all(".trackhelp", root).forEach(el => {
    const d = el.dataset;  // setup and Settings preview codes that aren't saved yet
    el.innerHTML = trackHelp({ ...window.WATCH, ...(d.lang ? { lang: d.lang, combinedLang: d.combinedLang, combined: d.combined === "true" } : {}),
      ...(d.prefix !== undefined ? { prefix: d.prefix } : {}) });
  });
}
document.addEventListener("DOMContentLoaded", () => renderTrackHelp());

// SPEC 5: an AI-written note that no person has checked carries this label and warning.
const UNCHECKED_LABEL = "AI, not checked";
const UNCHECKED_WARNING = "Written by AI and not yet checked by a person, so it may not be accurate. Check its proof.";
function unchecked(n) { return (typeof n.origin === "string" ? n.origin : "ai") !== "human" && n.reviewed !== true; }

// ---- Quality tiers (SPEC 3.8). A repository grades its titles; this page only shows what it says. ----
const TIER_NAME = { bronze: "Bronze", silver: "Silver", gold: "Gold", platinum: "Platinum" };
const TIER_NEXT = { bronze: "silver", silver: "gold", gold: "platinum" };
const TIER_MEANS = {
  bronze: "Every fact has proof, but people haven't checked enough of them yet.",
  silver: "People have checked facts across the whole title.",
  gold: "A ranked set of checked facts with strong proof, spread through the whole title.",
  platinum: "Every fact checked, plenty of them, timing confirmed against real subtitles, signed off by a reviewer, and liked by the people who rated it.",
};
function medal(tier, what = "Community facts") {
  if (!TIER_NAME[tier]) return "";
  const label = `${what}: ${TIER_NAME[tier]}`;
  return `<span class="medal ${tier}" role="img" aria-label="${esc(label)}" title="${esc(label)}"></span>`;
}
// Settings and setup: pick a backup file and put it back.
function restoreButton(button, input, msg) {
  button.onclick = () => input.click();
  input.onchange = async () => {
    const file = input.files[0];
    input.value = "";
    if (!file || !confirm(`Restore “${file.name}”? It replaces this server's settings, facts and history. What is here now is kept as before-restore.zip in Factrack's settings folder.`)) return;
    button.disabled = true; show(msg, "Restoring…");
    try {
      const r = await api("/api/ui/restore-backup", { method: "POST", body: file, headers: { "Content-Type": "application/zip" }, raw: true });
      show(msg, r.message + " Reloading…", "ok");
      setTimeout(() => { location.href = BASE + (r.setup_complete && r.connected ? "/" : r.setup_complete ? "/settings#media" : "/setup"); }, 1500);
    } catch (e) {
      show(msg, e.status === 413 && !/Factrack/.test(e.message) ? "Your reverse proxy refused the file because of its size. Raise its limit (in nginx: client_max_body_size 100m;), or open Factrack at its home-network address and restore it there." : e.message, "bad");
      button.disabled = false;
    }
  };
}

// Only manual requests can fall back to the configured provider.
function allowProvider(provider, title) {
  if (!provider || provider === "none") return true;
  const cost = provider === "ollama" ? "This runs on your own server." : "This may use paid credits.";
  return confirm(`Get facts for “${title}”? If the community has none, your AI can write them. ${cost} A manual request bypasses your daily limit.`);
}

// A listing is evidence of community coverage, independent of this copy's subtitle status.
function communityLine(it, catalog) {
  const hits = catalog?.matches[it.track_key];
  if (!hits?.length) return "";
  return '<div class="community-line">' + hits.map(hit => {
    const repo = catalog.sources[hit.source], count = hit.notes;
    return `<span>${medal(hit.tier, repo.name)}${esc(repo.name)}` +
      (count ? ` · ${count} fact${count === 1 ? "" : "s"}` : " · Community match") +
      (repo.state === "cached" ? " (saved list)" : "") + "</span>";
  }).join("") + "</div>";
}
function hms(ms) { const s = Math.floor((ms || 0) / 1000); return `${Math.floor(s / 3600)}:${String(Math.floor(s / 60) % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; }
function pct(x) { return `${Math.round((x || 0) * 100)}%`; }
function explainNeed(n) {
  const mins = ms => Math.round((ms || 0) / 60000);
  switch (n.need) {
    case "notes": return "No facts in this language yet.";
    case "coverage": return `Checked facts in ${pct(n.have)} ${n.window_ms > 0 ? `of its ${mins(n.window_ms)}-minute stretches` : "of the title"}${n.spoilers === false ? " (spoilers aside)" : ""}; needs ${pct(n.want)}.`
      + (n.gap ? ` The longest stretch without one is ${hms(n.gap[0])} to ${hms(n.gap[1])}.` : "");
    case "runtime": return "The title's running time isn't recorded yet.";
    case "master": return "No ranked set of best facts yet.";
    case "master-coverage": return `The ranked facts cover ${pct(n.have)} of 5-minute stretches; needs ${pct(n.want)}.`;
    case "gap": return `No fact from ${hms(n.from_ms)} to ${hms(n.to_ms)}${n.spoilers === false ? " with spoilers hidden" : ""}${n.longest_ms > 0 ? `; at most ${mins(n.longest_ms)} minutes.` : "."}`;
    case "proof": return `${Object.keys(n.notes || {}).length} ranked facts need stronger proof (a permanent link, the original source, every number in the quote).`;
    case "repeats": return `The ranked set says the same fact twice (${(n.notes || []).length}).`;
    case "check": return `${(n.notes || []).length} facts still need a person to check them.`;
    case "facts": return `${n.have} checked facts; needs ${n.want}.`;
    case "timing": return "Fact times haven't been confirmed against real subtitles yet.";
    case "timing-runtime": return "The subtitles checked don't match the running time.";
    case "signoff": return "A reviewer hasn't watched it through and signed it off yet.";
    case "voted-down": return `${(n.notes || []).length} facts were voted down.`;
    case "people": return `${n.have} people have rated it; needs ${n.want}.`;
    case "liked": return `${pct(n.have)} of the people who rated it liked it; needs ${pct(n.want)}.`;
    default: return n.need || "";
  }
}
// One repository's tier for a title, as a small expandable line: the medal, then what it means and what's next.
function qualityLine(repo, lang) {
  const q = (repo.quality || {})[lang] || Object.values(repo.quality || {})[0];
  if (!q || !TIER_NAME[q.tier]) return "";
  const next = TIER_NEXT[q.tier], needs = (q.next || []).map(explainNeed).filter(Boolean);
  const help = (repo.url || "").includes("cmgfender/factrack") ? "https://github.com/cmgfender/factrack/blob/main/CONTRIBUTING.md#quality-tiers-bronze-silver-gold-platinum" : "";
  return `<details class="quality"><summary>${medal(q.tier, repo.name)}<span>${esc(repo.name)} facts: <b>${TIER_NAME[q.tier]}</b></span></summary>
    <div class="q-body"><p style="margin:0">${esc(TIER_MEANS[q.tier])}</p>
    ${next && needs.length ? `<p style="margin:8px 0 0">To reach ${TIER_NAME[next]}:</p><ul>${needs.map(t => `<li>${esc(t)}</li>`).join("")}</ul>` : ""}
    ${q.tier === "platinum" ? `<p class="hint" style="margin:8px 0 0">The top tier.</p>` : ""}
    ${help ? `<p class="hint" style="margin:8px 0 0"><a href="${help}" target="_blank" rel="noopener">How tiers work, and how to help</a></p>` : ""}</div></details>`;
}
