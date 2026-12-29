// Where the media is: Plex, Jellyfin, Emby or plain folders. Used by the setup wizard and by Settings, so both
// look and read the same. Anything but Plex is experimental, and every place says so.

const MEDIA_KINDS = [
  { kind: "plex", name: "Plex", line: "Sign in with your Plex account. Factrack reads your libraries and adds facts as a subtitle track." },
  { kind: "jellyfin", name: "Jellyfin", line: "Sign in with a code (Quick Connect) or your Jellyfin user name and password." },
  { kind: "emby", name: "Emby", line: "Sign in with your Emby user name and password." },
  { kind: "files", name: "Just folders of video files", line: "No media server. Factrack works out each title from its file and folder names, and any player (Infuse, VLC, Kodi) shows the facts." },
];
const EXPERIMENTAL = `<span class="pill exp" title="Works, but newer and less tested than Plex. Tell us what breaks.">Experimental</span>`;
const mediaName = k => k === "files" ? "Media folders" : (MEDIA_KINDS.find(m => m.kind === k) || {}).name || k;

// ---- the four choices ----
function mediaChoices(el, { taken = [], onPick }) {
  el.innerHTML = MEDIA_KINDS.filter(m => !taken.includes(m.kind)).map(m => `
    <label class="choice"><input type="radio" name="media-kind" value="${m.kind}">
      <div><b>${esc(m.name)} ${m.kind === "plex" ? `<span class="pill rec">Recommended</span>` : EXPERIMENTAL}</b>
      <span>${esc(m.line)}</span></div></label>`).join("");
  $all("input[name=media-kind]", el).forEach(r => r.onchange = () => onPick(r.value));
}

// ---- connecting: one panel per kind; onDone() once it's connected (or the folders are saved) ----
function mediaConnect(el, kind, { onDone }) {
  if (kind === "plex") return plexConnect(el, onDone);
  if (kind === "files") return foldersConnect(el, onDone);
  return serverConnect(el, kind, onDone);
}

function plexConnect(el, onDone) {
  el.innerHTML = `<div class="stack">
    <button class="btn primary" data-x="signin">Sign in with Plex</button>
    <div class="hint">Opens Plex in a new tab. Factrack only uses this to read your libraries and refresh titles.</div>
    <details data-enter="[data-x=manual]"><summary class="hint" style="cursor:pointer">Use a server URL and token instead</summary>
      <div class="stack" style="margin-top:12px">
        <div><label>Server URL</label><input type="url" autocapitalize="off" autocorrect="off" spellcheck="false" data-x="url" placeholder="http://192.168.1.10:32400"></div>
        <div><label>Plex token</label><input type="password" data-x="token"></div>
        <button class="btn" data-x="manual">Connect</button></div></details>
    <div data-x="servers" class="stack" hidden><label>Pick your server</label><div data-x="list" class="stack"></div>
      <button class="btn primary" data-x="use">Use this server</button></div>
    <div class="msg" data-x="msg" hidden></div></div>`;
  const x = n => $(`[data-x=${n}]`, el), msg = (t, k) => show(x("msg"), t, k);
  x("signin").onclick = async () => {
    const win = window.open("about:blank", "_blank");
    try {
      const pin = await api("/api/ui/plex/pin", { method: "POST" });
      if (win) win.location = pin.auth_url; else window.open(pin.auth_url, "_blank");
      msg("Waiting for you to sign in to Plex in the other tab…");
      for (let i = 0; i < 120; i++) {
        await new Promise(r => setTimeout(r, 2000));
        if (!el.isConnected) { if (win) win.close(); return; }
        const res = await api(`/api/ui/plex/pin/${pin.id}`);
        if (res.done) { if (win && !win.closed) win.close(); return servers(res.servers); }
      }
      msg("Sign-in timed out. Try again.", "bad");
    } catch (e) { if (win) win.close(); msg(e.message, "bad"); }
  };
  function servers(list) {
    if (!list.length) return msg("Signed in, but this Plex account has no servers.", "bad");
    msg(""); x("servers").hidden = false;
    x("list").innerHTML = list.map((s, i) => `<label class="choice"><input type="radio" name="plex-srv" value="${i}" ${i ? "" : "checked"}>
      <div><b>${esc(s.name)}</b><span>${esc(s.connections[0] || "")}</span></div></label>`).join("");
    x("use").onclick = async () => {
      const s = list[+$("input[name=plex-srv]:checked", el).value];
      x("use").disabled = true; msg("Connecting…");
      try { const r = await api("/api/ui/plex/connect", { method: "POST", body: { name: s.name, urls: s.connections } });
        msg(`Connected to ${r.name}.`, "ok"); onDone({ kind: "plex", name: r.name, replaced: r.replaced || [] });
      } catch (e) { msg(e.message, "bad"); } finally { x("use").disabled = false; }
    };
  }
  x("manual").onclick = async () => {
    try { const r = await api("/api/ui/plex/connect", { method: "POST", body: { url: x("url").value, token: x("token").value } });
      msg(`Connected to ${r.name} (Plex ${r.version}).`, "ok"); onDone({ kind: "plex", name: r.name, replaced: r.replaced || [] });
    } catch (e) { msg(e.message, "bad"); }
  };
}

function serverConnect(el, kind, onDone) {
  const name = mediaName(kind);
  el.innerHTML = `<div class="stack">
    <div class="msg">${esc(name)} support is experimental: it works, but it's newer and less tested than Plex.</div>
    <div><label>${esc(name)} address</label><div class="row" data-enter="[data-x=check]"><input type="url" autocapitalize="off" autocorrect="off" spellcheck="false" class="grow" data-x="url" placeholder="http://192.168.1.10:8096">
      <button class="btn" data-x="check">Connect</button></div>
      <div class="hint">The address you open ${esc(name)} at in a browser, with its port (usually 8096).</div></div>
    <div class="msg" data-x="msg" hidden></div>
    <div data-x="qc" class="stack" hidden>
      <div class="qcode" data-x="code"></div>
      <div class="hint">In any ${esc(name)} app where you're signed in, open your profile, then <b>Quick Connect</b>, and type this code.
        This page carries on by itself once you have.</div>
      <a href="#" class="hint" data-x="usepw">Use a user name and password instead</a></div>
    <div data-x="pw" class="stack" data-enter="[data-x=signin]" hidden>
      <div class="grid2"><div><label>User name</label><input type="text" data-x="user" autocomplete="username"></div>
        <div><label>Password</label><input type="password" data-x="pass" autocomplete="current-password"></div></div>
      <button class="btn primary" data-x="signin">Sign in</button>
      <div class="hint">Sent only to your ${esc(name)} server. Factrack keeps the sign-in it gives back, never your password.</div></div>
    </div>`;
  const x = n => $(`[data-x=${n}]`, el), msg = (t, k) => show(x("msg"), t, k);
  let polling = 0;
  const done = r => { polling++; msg(`Connected to ${r.name || name}${r.user ? " as " + r.user : ""}.`, "ok"); onDone({ kind, name: r.name, replaced: r.replaced || [] }); };
  x("usepw").onclick = e => { e.preventDefault(); polling++; x("qc").hidden = true; x("pw").hidden = false; };
  x("check").onclick = async () => {
    const url = x("url").value.trim();
    msg("Looking for " + name + "…"); x("qc").hidden = x("pw").hidden = true;
    try {
      const info = await api(`/api/ui/${kind}/check`, { method: "POST", body: { url } });
      if (!info.same_kind) msg(`That address is ${info.product === "jellyfin" ? "Jellyfin" : "Emby"}, not ${name}. Go back and pick ${info.product === "jellyfin" ? "Jellyfin" : "Emby"}.`, "bad");
      else msg(`Found ${info.name} (${name} ${info.version || ""}).`, "ok");
      if (!info.same_kind) return;
      if (!info.quick_connect) { x("pw").hidden = false; return; }
      const qc = await api(`/api/ui/${kind}/quickconnect`, { method: "POST", body: { url } });
      x("code").textContent = qc.code; x("qc").hidden = false;
      const mine = ++polling;
      for (let i = 0; i < 150 && mine === polling; i++) {
        await new Promise(r => setTimeout(r, 2000));
        if (mine !== polling || !el.isConnected) return;
        const r = await api(`/api/ui/${kind}/quickconnect/check`, { method: "POST", body: { secret: qc.secret } });
        if (r.done) return done(r);
      }
      if (mine === polling) msg("The code expired. Press Connect for a new one.", "bad");
    } catch (e) { msg(e.message, "bad"); }
  };
  x("signin").onclick = async () => {
    try { done(await api(`/api/ui/${kind}/signin`, { method: "POST", body: { url: x("url").value.trim(),
      username: x("user").value, password: x("pass").value } })); }
    catch (e) { msg(e.message, "bad"); }
  };
}

function foldersConnect(el, onDone) {
  el.innerHTML = `<div class="stack">
    <div class="msg">Plain folders are experimental: they work, but they're newer and less tested than Plex.</div>
    <div class="hint">Pick the folders that hold your movies and shows. Factrack finds each title from its file and folder
      names (<code>Heat (1995)/Heat.mkv</code>, <code>Show/Season 1/Show - S01E02.mkv</code>), any <code>.nfo</code> files,
      and a search by name. Ids in the name, like <code>{imdb-tt0113277}</code>, are surest. You can fix any match on its title page.</div>
    <div class="folderpick"><div class="row"><b class="grow" data-x="here">Folders</b><button class="btn small ghost" data-x="up" hidden>Up</button>
      <button class="btn small" data-x="add" hidden>Add this folder</button></div>
      <div data-x="list" class="stack"></div></div>
    <div><label>Folders to read</label><div data-x="picked" class="row" style="flex-wrap:wrap;gap:8px"></div></div>
    <button class="btn primary" data-x="save">Use these folders</button>
    <div class="msg" data-x="msg" hidden></div></div>`;
  const x = n => $(`[data-x=${n}]`, el), msg = (t, k) => show(x("msg"), t, k);
  let picked = [], here = null, only = null, request = 0;
  const panel = el.firstElementChild;
  async function load() {
    x("save").disabled = true;
    msg("Loading folders…");
    try {
      const settings = await api("/api/ui/settings");
      if (!el.contains(panel)) return;
      picked = [...(settings.media_folders || [])];
      chips(); msg(""); x("save").disabled = false;
      open("");
    } catch (e) {
      if (!el.contains(panel)) return;
      msg(e.message, "bad");
      x("list").innerHTML = '<button class="btn small" data-x="retry">Retry</button>';
      x("retry").onclick = load;
    }
  }
  function chips() {
    const all = here || only;  // what Use these folders takes when nothing was added
    x("picked").innerHTML = picked.map((f, i) => `<span class="chip"><code>${esc(f)}</code> <a href="#" data-rm="${i}" aria-label="Remove">✕</a></span>`).join("")
      || `<span class="hint">${all ? `<code>${esc(all)}</code> and everything in it. To read only some of its folders,
          open them above and press Add this folder.` : "None yet. Open a folder above and press Add this folder."}</span>`;
    $all("[data-rm]", el).forEach(a => a.onclick = e => { e.preventDefault(); picked.splice(+a.dataset.rm, 1); chips(); });
  }
  async function open(path) {
    const id = ++request;
    try {
      const r = await api("/api/ui/folders/browse?path=" + encodeURIComponent(path || ""));
      if (!el.contains(panel) || id !== request) return;
      msg("");
      only = !r.path && r.folders.length === 1 ? r.folders[0].path : null;
      here = r.path; x("here").textContent = r.path || "Folders"; x("up").hidden = !r.path; x("add").hidden = !r.path;
      x("up").onclick = () => open(r.parent || "");
      x("list").innerHTML = r.folders.map(f => `<a href="#" class="folder" data-open="${esc(f.path)}">📁 ${esc(f.name)}</a>`).join("")
        + (r.path && r.videos ? `<div class="hint">${r.videos} video file${r.videos === 1 ? "" : "s"} here.</div>` : "")
        + (!r.path && !r.folders.length ? `<div class="hint">No media mounted. Map your media share to /media in the container
            (for example <code>-v /mnt/user/media:/media</code>), then come back.</div>` : "");
      $all("[data-open]", el).forEach(a => a.onclick = e => { e.preventDefault(); open(a.dataset.open); });
      chips();
    } catch (e) {
      if (!el.contains(panel) || id !== request) return;
      msg(e.message, "bad");
      x("list").innerHTML = '<button class="btn small" data-x="retry">Retry</button>';
      x("retry").onclick = () => open(path);
    }
  }
  x("add").onclick = () => { if (here && !picked.includes(here)) picked.push(here); chips(); };
  x("save").onclick = async () => {
    // Nothing added, but only one folder can be meant: the one that's open, or the only one there is.
    if (!picked.length && (here || only)) { picked.push(here || only); chips(); }
    if (!picked.length) return msg("Open a folder above and press Add this folder.", "bad");
    x("save").disabled = true; msg("Reading the folders…");
    try {
      const r = await api("/api/ui/folders", { method: "POST", body: { folders: picked } });
      msg(`Found ${r.videos} title${r.videos === 1 ? "" : "s"}. ${r.matched} matched by name already`
        + (r.looking_up ? `; looking up ${r.looking_up} more by name now.` : "."), "ok");
      onDone({ kind: "files", name: "Media folders", ...r });
    } catch (e) { if (el.contains(panel)) msg(e.message, "bad"); }
    finally { if (el.contains(panel)) x("save").disabled = false; }
  };
  load();
}

// ---- libraries of a Plex, Jellyfin or Emby server, with where this container sees their folders ----
async function mediaLibraries(el, kind) {
  let LIBS;
  try { LIBS = await api(`/api/ui/${kind}/libraries`); } catch (e) {
    el.innerHTML = `<div class="msg bad">${esc(e.message)}</div>`; return null; }
  const name = mediaName(kind);
  if (!LIBS.length) { el.innerHTML = `<div class="hint">No movie or TV libraries on this ${esc(name)} server.</div>`; return null; }
  // First time: tick everything, except a TV library whose folder isn't there to read.
  const any = LIBS.some(l => l.selected), label = { movie: "Movies", show: "TV", mixed: "Movies and TV" };
  el.innerHTML = LIBS.map((l, i) => `<div class="choice" style="display:block">
    <label class="row" style="margin:0"><input type="checkbox" data-lib="${i}" ${l.selected || (!any && (l.type !== "show" || l.paths.some(p => p.ok))) ? "checked" : ""}>
      <b>${esc(l.title)}</b> <span class="pill">${label[l.type] || esc(l.type)}</span></label>
    ${l.paths.map((p, j) => `<div class="pathrow"><code>${esc(p.plex)}</code><span>→</span>
      <input type="text" data-path="${i}-${j}" value="${esc(p.local || "")}" placeholder="Folder in this container, e.g. /media/movies">
      <span class="status-dot ${p.ok ? "ok" : ""}" title="${p.ok ? "Found" : "Not found"}"></span></div>${p.ok ? ""
      : `<div class="hint pathnote">Factrack can't see this folder yet, so nothing in it gets facts. Type where it is, or map it into the container.</div>`}`).join("")}
  </div>`).join("") + `<div class="hint">Left: where ${esc(name)} keeps the files. Right: the same folder as Factrack sees it.
    Green means found. In Docker, map your media share to /media.${kind !== "plex" && !LIBS.some(l => l.paths.length)
      ? ` ${esc(name)} only tells admins where its folders are: sign in as an admin to have them filled in.` : ""}</div>`;
  $all("[data-path]", el).forEach(inp => inp.addEventListener("input", () => {
    const note = inp.closest(".pathrow").nextElementSibling;
    if (note && note.classList.contains("pathnote")) note.hidden = !!inp.value.trim(); }));
  return async () => {
    const keys = [], paths = [];
    $all("[data-lib]", el).forEach(cb => { if (cb.checked) keys.push(LIBS[+cb.dataset.lib].key); });
    $all("[data-path]", el).forEach(inp => { const [i, j] = inp.dataset.path.split("-").map(Number);
      if (keys.includes(LIBS[i].key)) paths.push({ plex: LIBS[i].paths[j].plex, local: inp.value.trim() }); });
    if (!keys.length) throw new Error("Pick at least one library.");
    return api(`/api/ui/${kind}/libraries`, { method: "POST", body: { keys, paths, connection: LIBS[0].connection } });
  };
}
