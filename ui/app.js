"use strict";

const $ = (s, el = document) => el.querySelector(s);
const state = {
  source: "ytm",
  results: [], resultsFor: "", note: null, error: null, sel: 0,
  searching: false, pendingAdd: false, seq: 0,
  armed: null,            // id of an "in library" result waiting for a second press to download again
  jobs: new Map(), knownDone: new Set(), firstPoll: true,
  sync: null, syncFilter: "new", syncSel: new Set(),
  playlists: null, plSel: new Set(), plStatus: new Map(), plBusy: false,
  dupes: null, keep: new Map(),
};

/* ---------------- helpers ---------------- */

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== "list") el[k] = v;
    else el.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k != null && k !== false) el.append(k.nodeType ? k : String(k));
  return el;
}
const icon = (name) => {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const u = document.createElementNS("http://www.w3.org/2000/svg", "use");
  u.setAttribute("href", `#i-${name}`);
  s.setAttribute("aria-hidden", "true");
  s.append(u);
  return s;
};
const fmtDur = (d) => (d ? `${Math.floor(d / 60)}:${String(Math.floor(d % 60)).padStart(2, "0")}` : "");
const stem = (f) => (f || "").replace(/^.*\//, "").replace(/\.[^.]+$/, "");
const isLink = (q) => /^(https?:\/\/|www\.|youtu|music\.youtube|open\.spotify)/i.test(q.trim());

function ago(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 60) return "now";
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  if (s < 86400 * 30) return `${Math.floor(s / 86400)}d`;
  return new Date(ts * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({ error: `Server error (${r.status})` }));
  if (!r.ok || data.error) throw new Error(data.error || `Server error (${r.status})`);
  return data;
}

let toastTimer;
function toast(msg) {
  let t = $(".toast");
  if (!t) document.body.append((t = h("div", { class: "toast", role: "status" })));
  t.replaceChildren(icon("check"), msg);
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 3200);
}

/* ---------------- tabs ---------------- */

function showTab(name) {
  for (const t of ["search", "sync", "dupes"]) {
    $(`#tab-${t}`).setAttribute("aria-selected", String(t === name));
    $(`#view-${t}`).hidden = t !== name;
  }
  if (name === "search") q.focus();
  if (name === "dupes" && !state.dupes) scanDupes();
}
$("#tab-search").onclick = () => showTab("search");
$("#tab-sync").onclick = () => showTab("sync");
$("#tab-dupes").onclick = () => showTab("dupes");

/* ---------------- search ---------------- */

const q = $("#q");
let debounce;

document.querySelectorAll(".segmented button").forEach((b) => {
  b.onclick = () => {
    state.source = b.dataset.source;
    document.querySelectorAll(".segmented button").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
    if (q.value.trim()) runSearch(q.value);
    q.focus();
  };
});

q.addEventListener("input", () => {
  clearTimeout(debounce);
  state.armed = null;
  const v = q.value.trim();
  if (!v) { state.results = []; state.resultsFor = ""; state.error = null; state.note = null; renderResults(); return; }
  if (isLink(v) || v.length < 2) return;           // links run on Enter; one letter is too vague
  debounce = setTimeout(() => runSearch(v), 280);
});

q.addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    if (!state.results.length) return;
    e.preventDefault();
    const n = state.results.length;
    state.sel = (state.sel + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
    state.armed = null;
    renderResults();
    $(`.row[aria-selected="true"]`)?.scrollIntoView({ block: "nearest" });
  } else if (e.key === "Enter") {
    e.preventDefault();
    const v = q.value.trim();
    if (!v) return;
    if (state.resultsFor === v && state.results.length && !state.searching) activate(state.results[state.sel]);
    else { state.pendingAdd = true; clearTimeout(debounce); runSearch(v); }
  } else if (e.key === "Escape") {
    q.value = ""; q.dispatchEvent(new Event("input"));
  }
});
$("#search-form").onsubmit = (e) => e.preventDefault();

document.addEventListener("keydown", (e) => {
  const typing = /INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName);
  if (e.key === "/" && !typing) { e.preventDefault(); showTab("search"); q.select(); }
});

async function runSearch(v) {
  const seq = ++state.seq;
  state.searching = true;
  $("#spin").hidden = false;
  if (state.resultsFor !== v && !state.results.length) renderSkeleton();
  try {
    const data = await api(`/api/search?q=${encodeURIComponent(v)}&source=${state.source}`);
    if (seq !== state.seq) return;                  // a newer search superseded this one
    state.results = data.items; state.note = data.note; state.error = null;
    state.resultsFor = v; state.sel = 0; state.armed = null;
    if (state.pendingAdd && state.results[0]?.status === "new") activate(state.results[0]);
  } catch (err) {
    if (seq !== state.seq) return;
    state.results = []; state.error = err.message; state.resultsFor = v;
  } finally {
    if (seq === state.seq) {
      state.searching = false; state.pendingAdd = false;
      $("#spin").hidden = true;
      renderResults();
    }
  }
}

function activate(item) {
  if (!item) return;
  if (item.status === "queued") return;
  if (item.status === "have" && state.armed !== item.id) { state.armed = item.id; renderResults(); return; }
  add(item, item.status === "have");
}

async function add(item, force = false) {
  state.armed = null;
  item.status = "queued";
  renderResults();
  try {
    const job = await api("/api/add", { item, force });
    upsertJob(job);
    q.select();                                     // the next request just overtypes this one
  } catch (err) {
    item.status = "new";
    state.error = err.message;
    renderResults();
  }
}

function renderSkeleton() {
  const list = h("ol", { class: "list", "aria-label": "Loading results" });
  for (let i = 0; i < 5; i++) {
    list.append(h("li", { class: "row skel" }, h("div", { class: "cover" }),
      h("div", { class: "meta" }, h("div", { class: "bar", style: `width:${40 + (i * 13) % 35}%` }), h("div", { class: "bar", style: `width:${22 + (i * 7) % 20}%` }))));
  }
  $("#results").replaceChildren(list);
}

function resultRow(item, i, { checkable = false } = {}) {
  const row = $("#t-row").content.firstElementChild.cloneNode(true);
  const img = $(".cover", row);
  img.src = item.thumb;
  img.onerror = () => { img.removeAttribute("src"); };
  $(".t", row).textContent = item.title;
  if (item.explicit) $(".title", row).append(h("span", { class: "explicit", title: "Explicit" }, "E"));
  $(".sub", row).textContent = [item.artist, item.album].filter(Boolean).join(" · ") || "Unknown artist";
  $(".dur", row).textContent = fmtDur(item.duration);

  const note = $(".note", row);
  if (item.status === "clash") {
    const c = item.clashes[0];
    note.classList.add("show", "clash");
    note.append(icon("alert"), "Same name in your library: ",
      h("span", { class: "file" }, `${stem(c.file)}${c.artist ? " — " + c.artist : ""}${item.clashes.length > 1 ? ` (+${item.clashes.length - 1} more)` : ""}`));
  } else if (item.status === "have") {
    note.classList.add("show", "have");
    note.append(icon("check"), "In your library as ", h("span", { class: "file" }, item.file.replace(/^.*\//, "")));
  }

  const actions = $(".actions", row);
  if (checkable) return { row, actions };
  if (item.status === "new") {
    actions.append(h("button", { class: "btn btn--primary", onclick: () => add(item) }, icon("plus"), "Add"));
  } else if (item.status === "clash") {
    actions.append(h("button", { class: "btn btn--warn", title: `Saves as “${item.title} - ${(item.artist || "").split(",")[0]}”`, onclick: () => add(item) }, icon("plus"), "Add", h("span", { class: "lbl-long" }, " as new")));
  } else if (item.status === "have") {
    actions.append(h("button", { class: "icon-btn", title: "Show in Finder", "aria-label": "Show in Finder", onclick: () => api("/api/reveal", { file: item.file }) }, icon("folder")));
    if (state.armed === item.id) {
      actions.append(h("button", { class: "btn btn--warn", onclick: () => add(item, true) }, "Download again?"));
    } else {
      actions.append(h("button", { class: "btn btn--quiet", onclick: () => { state.armed = item.id; renderResults(); } }, "Get again"));
    }
  } else if (item.status === "queued") {
    actions.append(h("span", { class: "chip chip--queued" }, icon("down"), "In queue"));
  }

  row.id = `r-${i}`;
  row.setAttribute("aria-selected", String(i === state.sel));
  row.addEventListener("mousedown", (e) => { if (!e.target.closest("button")) { state.sel = i; renderResults(); q.focus(); } });
  row.addEventListener("dblclick", (e) => { if (!e.target.closest("button")) activate(item); });
  return { row, actions };
}

function renderResults() {
  const box = $("#results");
  const v = q.value.trim();
  if (state.error) {
    box.replaceChildren(h("div", { class: "error", role: "alert" }, icon("alert"),
      h("div", {}, h("strong", {}, "Search didn’t work. "), state.error),
      h("button", { class: "btn", onclick: () => runSearch(v) }, "Try again")));
    return;
  }
  if (!v) { box.replaceChildren(emptyState()); return; }
  if (!state.results.length) {
    if (state.searching) return;
    if (state.resultsFor === v) {
      box.replaceChildren(...(state.note ? [h("p", { class: "notice" }, icon("link"), state.note)] : []),
        h("div", { class: "empty" }, h("h3", {}, `Nothing found for “${v}”`),
          h("p", {}, state.source === "ytm"
            ? "Check the spelling, or switch to YouTube above. Remixes and edits are often only there."
            : "Check the spelling, or try the artist name with the song.")));
    } else if (isLink(v)) {
      box.replaceChildren(h("p", { class: "notice" }, icon("link"), "Press Enter to add this link."));
    }
    return;
  }
  const list = h("ol", { class: "list", role: "listbox", "aria-label": "Results" });
  state.results.forEach((item, i) => list.append(resultRow(item, i).row));
  box.replaceChildren(...(state.note ? [h("p", { class: "notice" }, icon("link"), state.note)] : []), list);
  q.setAttribute("aria-activedescendant", `r-${state.sel}`);
}

function emptyState() {
  return h("div", { class: "empty" },
    h("h3", {}, "What should play next?"),
    h("p", {}, "Type a song and press Enter to add the top match, or paste a YouTube, YouTube Music or Spotify link. Songs land in your music folder, where djay picks them up. It analyses BPM and key the moment you load a song onto a deck."),
    h("dl", {},
      h("dt", {}, h("kbd", {}, "↵")), h("dd", {}, "Add the highlighted song. Its title is copied, so in djay press ⌘F then ⌘V."),
      h("dt", {}, h("kbd", {}, "↑"), h("kbd", {}, "↓")), h("dd", {}, "Pick a different version: same title, different artist, remix."),
      h("dt", {}, h("span", { class: "chip chip--clash" }, "Same name")), h("dd", {}, "You already have a different song with this title. Adding saves it as “Title - Artist”."),
      h("dt", {}, h("span", { class: "chip chip--have" }, "In library")), h("dd", {}, "You already have this one. Press Enter twice to download it again anyway."),
    ));
}

/* ---------------- downloads rail ---------------- */

function jobStatus(j) {
  switch (j.state) {
    case "queued": return [null, "Waiting…"];
    case "downloading": return [null, `Downloading ${Math.round(j.progress)}%`];
    case "converting": return [null, "Converting to MP3…"];
    case "done": return ["check", j.folder ? `Ready in djay · ${j.folder}` : "Ready in djay · title copied"];
    case "linked": return ["check", `Shared into ${j.folder} (already had it)`];
    case "have": return ["check", "Already in library"];
    case "failed": return ["alert", j.error || "Failed"];
  }
  return [null, j.state];
}

function jobEl(j) {
  const el = h("li", { class: "job", id: `job-${j.id}` },
    h("img", { class: "cover", alt: "", src: j.thumb, referrerPolicy: "no-referrer" }),
    h("div", { class: "meta" }, h("div", { class: "title" }, h("span", { class: "t" })), h("div", { class: "status" })),
    h("div", { class: "job-actions" }),
    h("div", { class: "progress", "aria-hidden": "true" }, h("i")));
  return el;
}

function upsertJob(j) {
  const prev = state.jobs.get(j.id);
  state.jobs.set(j.id, j);
  let el = document.getElementById(`job-${j.id}`);
  if (!el) { el = jobEl(j); $("#jobs").prepend(el); }
  el.className = `job ${j.state}`;
  $(".t", el).textContent = j.file ? stem(j.file) : j.title;
  $(".t", el).title = j.artist || "";
  const [ic, text] = jobStatus(j);
  $(".status", el).replaceChildren(...(ic ? [icon(ic)] : []), h("span", {}, text));
  $(".status", el).title = text;
  $(".progress i", el).style.transform = `scaleX(${(j.state === "queued" ? 0 : j.progress) / 100})`;

  const acts = $(".job-actions", el);
  if (["done", "have", "linked"].includes(j.state)) {
    acts.replaceChildren(
      h("button", { class: "icon-btn", title: "Copy title (for djay search)", "aria-label": "Copy title", onclick: () => { api("/api/copy", { text: stem(j.file) }); toast(`Copied “${stem(j.file)}”`); } }, icon("copy")),
      h("button", { class: "icon-btn", title: "Show in Finder", "aria-label": "Show in Finder", onclick: () => api("/api/reveal", { file: j.file }) }, icon("folder")));
  } else if (j.state === "failed") {
    acts.replaceChildren(h("button", { class: "icon-btn", title: "Try again", "aria-label": "Try again", onclick: () => api("/api/retry", { id: j.id }).then(upsertJob) }, icon("refresh")));
  } else acts.replaceChildren();

  const finished = j.state === "done";
  if (finished && !state.knownDone.has(j.id)) {
    state.knownDone.add(j.id);
    if (!state.firstPoll && prev && prev.state !== "done" && !j.folder) {
      el.classList.add("landed");
      toast(`“${stem(j.file)}” is ready. Title copied: ⌘F ⌘V in djay`);
    }
  }
  // when a download settles, every visible result re-checks itself against the library
  if (prev && prev.state !== j.state && ["done", "have", "linked", "failed"].includes(j.state)) refreshStatuses();
}

let refreshTimer;
function refreshStatuses() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(async () => {
    const items = state.results;
    if (!items.length) return;
    try {
      const r = await api("/api/status", { items: items.map(({ id, title, artist }) => ({ id, title, artist })) });
      const byId = new Map(r.items.map((x) => [x.id, x]));
      for (const it of items) {
        const s = byId.get(it.id);
        if (!s) continue;
        delete it.file; delete it.clashes;
        Object.assign(it, s);
      }
      if (items === state.results) renderResults();
    } catch { /* the next poll tries again */ }
  }, 150);
}

function renderRecent(list) {
  $("#recent").replaceChildren(...list.map((r) =>
    h("li", {},
      h("button", { title: "Copy title (for djay search)", onclick: () => { api("/api/copy", { text: r.title }); toast(`Copied “${r.title}”`); } },
        h("span", { class: "r-title" }, r.title, r.artist ? h("span", {}, ` · ${[...new Set(r.artist.split(/,\s*/))].join(", ")}`) : null)),
      h("time", { class: "tnum" }, r.mtime ? ago(r.mtime) : ""))));
}

let pollTimer;
async function poll() {
  clearTimeout(pollTimer);
  let active = false;
  try {
    const s = await api("/api/state");
    $("#libcount").textContent = `${s.count.toLocaleString()} songs in ${s.library}`;
    const ids = new Set(s.jobs.map((j) => j.id));
    for (const id of state.jobs.keys()) if (!ids.has(id)) { state.jobs.delete(id); document.getElementById(`job-${id}`)?.remove(); }
    for (const j of [...s.jobs].reverse()) upsertJob(j);
    active = s.jobs.some((j) => ["queued", "downloading", "converting"].includes(j.state));
    const n = s.jobs.filter((j) => ["queued", "downloading", "converting"].includes(j.state)).length;
    $("#active-count").textContent = n ? String(n) : "";
    $("#clear").hidden = !s.jobs.some((j) => ["done", "have", "linked", "failed"].includes(j.state));
    renderRecent(s.recent);
    state.firstPoll = false;
    document.title = n ? `Song Adder (${n})` : "Song Adder";
  } catch {
    $("#libcount").textContent = "Server stopped. Reopen Song Adder";
  }
  pollTimer = setTimeout(poll, active ? 600 : 2500);
}

$("#clear").onclick = async () => { await api("/api/clear", {}); poll(); };
$("#reindex").onclick = async (e) => {
  const b = e.currentTarget;
  b.disabled = true; b.classList.add("spinning");
  try { const r = await api("/api/reindex", {}); toast(`Library rescanned: ${r.count.toLocaleString()} songs`); poll(); }
  catch (err) { toast(err.message); }
  finally { b.disabled = false; b.classList.remove("spinning"); }
};

/* ---------------- playlists ---------------- */

const CHIPS = {
  new: ["chip--new", "New"], have: ["chip--have", "Have it · will share"], infolder: ["chip--have", "In folder"],
  clash: ["chip--clash", "Same name"], queued: ["chip--queued", "In queue"],
};
const linksBox = $("#pl-links");
linksBox.value = localStorage.getItem("playlistLinks") || "";

function parseLinks(text) {
  const seen = new Set();
  return text.split(/\s+/).map((l) => l.trim()).filter((l) => {
    const m = l.match(/[?&]list=([\w-]+)/);
    if (!m || seen.has(m[1])) return false;
    seen.add(m[1]);
    return true;
  });
}

$("#pl-form").onsubmit = async (e) => {
  e.preventDefault();
  const links = parseLinks(linksBox.value);
  if (!links.length) {
    $("#pl-list").replaceChildren(h("div", { class: "error", role: "alert" }, icon("alert"),
      h("div", {}, "No playlist links found. A playlist link contains “list=”, e.g. https://music.youtube.com/playlist?list=…")));
    return;
  }
  localStorage.setItem("playlistLinks", links.join("\n"));
  linksBox.value = links.join("\n");
  state.playlists = links.map((url) => ({ id: url, url, title: url, folder: null, check: null }));
  state.plSel = new Set(links);
  state.plStatus = new Map();
  state.plBusy = true;
  $("#pl-check").disabled = true;
  renderPlaylists();
  for (const p of state.playlists) {
    state.plStatus.set(p.id, { text: "Reading playlist…" });
    renderPlaylists();
    try {
      const c = await api("/api/sync/check", { url: p.url });
      Object.assign(p, { title: c.title, folder: c.folder, check: c });
      state.plStatus.delete(p.id);
    } catch (err) {
      state.plSel.delete(p.id);
      state.plStatus.set(p.id, { text: !err.message.startsWith("Liked") && /does not exist|private/i.test(err.message)
        ? "Private or deleted. In YouTube Music set the playlist to Unlisted, then copy its link again." : err.message, error: true });
    }
    renderPlaylists();
  }
  state.plBusy = false;
  $("#pl-check").disabled = false;
  renderPlaylists();
};

function checkSummary(c) {
  const n = { new: 0, have: 0, clash: 0, infolder: 0, queued: 0 };
  c.items.forEach((i) => (n[i.status] = (n[i.status] || 0) + 1));
  return [`${c.items.length} songs`, n.new && `${n.new} new`, n.have && `${n.have} you have`,
    n.clash && `${n.clash} same name`, (n.infolder + n.queued) && `${n.infolder + n.queued} in folder`].filter(Boolean).join(" · ");
}

function renderPlaylists() {
  if (!state.playlists?.length) { $("#pl-list").replaceChildren(); return; }
  const list = h("ol", { class: "list" });
  for (const p of state.playlists) {
    const ok = !!p.check;
    const cb = h("input", { type: "checkbox", checked: state.plSel.has(p.id), disabled: state.plBusy || !ok, "aria-label": `Sync ${p.title}` });
    cb.onchange = () => { cb.checked ? state.plSel.add(p.id) : state.plSel.delete(p.id); renderPlaylists(); };
    const st = state.plStatus.get(p.id);
    const sub = st ? h("span", { class: st.error ? "pl-err" : "pl-ok" }, st.text)
      : ok ? `${checkSummary(p.check)} · folder “${p.folder}”` : "";
    list.append(h("li", { class: "row row--pl", onclick: (e) => { if (ok && !state.plBusy && !e.target.closest("button, input")) { cb.checked = !cb.checked; cb.onchange(); } } },
      cb,
      h("div", { class: "pl-icon" }, icon("note")),
      h("div", { class: "meta" }, h("div", { class: "title" }, h("span", { class: "t" }, p.title)), h("div", { class: "sub" }, sub)),
      h("div", { class: "actions" }, ok ? h("button", { class: "btn btn--quiet", disabled: state.plBusy, onclick: () => openPlaylist(p.url, p.folder) }, "Review songs") : null)));
  }
  const n = state.plSel.size;
  $("#pl-list").replaceChildren(list, h("div", { class: "sync-foot" },
    h("span", { class: "grow tnum" }, state.plBusy ? "Working… you can keep searching meanwhile."
      : n ? `${n} selected. Songs you have get shared in; new ones download, 3 at a time. Same-name songs wait for you in Review songs.`
        : "Select playlists to sync."),
    h("button", { class: "btn btn--primary btn--lg", disabled: !n || state.plBusy, onclick: syncPlaylists }, icon("down"),
      `Sync ${n || ""} ${n === 1 ? "playlist" : "playlists"}`.replace("  ", " "))));
}

async function syncPlaylists() {
  state.plBusy = true;
  const todo = state.playlists.filter((p) => state.plSel.has(p.id) && p.check);
  renderPlaylists();
  for (const p of todo) {
    state.plStatus.set(p.id, { text: "Adding…" });
    renderPlaylists();
    try {
      const c = p.check;
      const download = c.items.filter((i) => i.status === "new");
      const link = c.items.filter((i) => i.status === "have");
      const clash = c.items.filter((i) => i.status === "clash").length;
      const r = await api("/api/playlist/sync", { folder: c.folder, download, link });
      r.jobs.forEach(upsertJob);
      download.forEach((i) => (i.status = "queued"));
      link.forEach((i) => (i.status = "infolder"));
      state.plSel.delete(p.id);
      state.plStatus.set(p.id, { text: [r.linked && `${r.linked} shared in`, download.length && `${download.length} downloading`,
        clash && `${clash} same-name to review`].filter(Boolean).join(" · ") || "Already complete" });
    } catch (err) {
      state.plStatus.set(p.id, { text: err.message, error: true });
    }
    renderPlaylists();
  }
  state.plBusy = false;
  renderPlaylists();
  poll();
}

const backButton = () => h("button", {
  class: "btn btn--quiet back",
  onclick: () => { $("#sync-out").hidden = true; $("#pl-home").hidden = false; if (state.playlists) renderPlaylists(); },
}, "← All playlists");

async function openPlaylist(url, folder) {
  const out = $("#sync-out");
  $("#pl-home").hidden = true;
  out.hidden = false;
  out.replaceChildren(backButton(), h("p", { class: "notice" }, h("span", { class: "spinner", style: "position:static" }), "Reading the playlist… big ones take up to a minute."));
  try {
    state.sync = await api("/api/sync/check", { url, folder });
    state.syncSel = new Set(state.sync.items.filter((i) => i.status === "new" || i.status === "have").map((i) => i.id));
    state.syncFilter = "todo";
    renderSync();
  } catch (err) {
    out.replaceChildren(backButton(), h("div", { class: "error", role: "alert" }, icon("alert"), h("div", {}, h("strong", {}, "Couldn’t read that playlist. "), err.message)));
  }
}

function renderSync() {
  const s = state.sync;
  const counts = { new: 0, have: 0, clash: 0, infolder: 0, queued: 0 };
  s.items.forEach((i) => (counts[i.status] = (counts[i.status] || 0) + 1));
  const groups = { todo: ["new", "have", "clash"], new: ["new"], have: ["have"], clash: ["clash"], infolder: ["infolder", "queued"], all: null };
  const shown = s.items.filter((i) => !groups[state.syncFilter] || groups[state.syncFilter].includes(i.status));
  const filter = (key, label, n) => h("button", {
    class: "filter", "aria-pressed": String(state.syncFilter === key),
    onclick: () => { state.syncFilter = key; renderSync(); },
  }, `${label} ${n}`);

  const list = h("ol", { class: "list" });
  for (const item of shown) {
    const { row, actions } = resultRow(item, -1, { checkable: true });
    row.classList.add("row--check");
    row.removeAttribute("role");
    const can = ["new", "clash", "have"].includes(item.status);
    const cb = h("input", { type: "checkbox", checked: state.syncSel.has(item.id), disabled: !can, "aria-label": `Add ${item.title} to the folder` });
    cb.onchange = () => { cb.checked ? state.syncSel.add(item.id) : state.syncSel.delete(item.id); renderSyncFoot(); };
    row.prepend(cb);
    row.onclick = (e) => { if (can && e.target !== cb) { cb.checked = !cb.checked; cb.onchange(); } };
    const chip = CHIPS[item.status] || CHIPS.new;
    actions.replaceChildren(h("span", { class: `chip ${chip[0]}` }, chip[1]));
    list.append(row);
  }
  $("#sync-out").replaceChildren(
    backButton(),
    h("div", { class: "sync-head" }, h("h3", {}, s.title),
      h("span", { class: "sync-stats tnum" }, `${s.items.length} songs · saves into the folder “${s.folder}”`)),
    h("div", { class: "filters" }, filter("todo", "To do", counts.new + counts.have + counts.clash), filter("new", "New", counts.new),
      filter("have", "Have it", counts.have), filter("clash", "Same name", counts.clash),
      filter("infolder", "In folder", counts.infolder + counts.queued), filter("all", "All", s.items.length)),
    shown.length ? list : h("div", { class: "empty" }, h("p", {}, state.syncFilter === "todo"
      ? "This folder is complete: every song in the playlist is in it." : "No songs in this group.")),
    h("div", { class: "sync-foot", id: "sync-foot" }));
  renderSyncFoot();
}

function renderSyncFoot() {
  const sel = state.sync.items.filter((i) => state.syncSel.has(i.id));
  const dl = sel.filter((i) => i.status !== "have").length;
  const ln = sel.length - dl;
  $("#sync-foot")?.replaceChildren(
    h("span", { class: "grow tnum" }, sel.length
      ? [dl && `${dl} to download`, ln && `${ln} shared from your library (no extra space)`].filter(Boolean).join(" · ")
      : "Select songs to add to the folder."),
    h("button", { class: "btn btn--primary btn--lg", disabled: !sel.length, onclick: syncDownload }, icon("down"),
      `Add ${sel.length || ""} to folder`.replace("  ", " ")));
}

async function syncDownload() {
  const s = state.sync;
  const sel = s.items.filter((i) => state.syncSel.has(i.id));
  try {
    const r = await api("/api/playlist/sync", { folder: s.folder, download: sel.filter((i) => i.status !== "have"), link: sel.filter((i) => i.status === "have") });
    r.jobs.forEach(upsertJob);
    sel.forEach((i) => (i.status = i.status === "have" ? "infolder" : "queued"));
    state.syncSel.clear();
    renderSync();
    toast([r.linked && `${r.linked} shared in`, r.jobs.length && `${r.jobs.length} downloading`].filter(Boolean).join(" · ") + ` → ${s.folder}`);
    poll();
  } catch (err) { toast(err.message); }
}

/* ---------------- duplicates ---------------- */

async function scanDupes() {
  $("#dupes-out").replaceChildren(h("p", { class: "notice" }, h("span", { class: "spinner", style: "position:static" }), "Looking for songs saved twice…"));
  try {
    state.dupes = (await api("/api/duplicates", {})).groups;
    state.keep = new Map(state.dupes.map((g, i) => [i, g[0].file]));
    renderDupes();
  } catch (err) {
    $("#dupes-out").replaceChildren(h("div", { class: "error", role: "alert" }, icon("alert"), h("div", {}, err.message)));
  }
}
$("#dupes-scan").onclick = scanDupes;

function renderDupes() {
  const groups = state.dupes;
  $("#dupe-count").textContent = groups.length ? String(groups.length) : "";
  if (!groups.length) {
    $("#dupes-out").replaceChildren(h("div", { class: "empty" }, h("h3", {}, "No duplicates"), h("p", {}, "Every song in your library is saved once.")));
    return;
  }
  const extras = [];
  const boxes = groups.map((g, gi) => {
    const keep = state.keep.get(gi);
    return h("div", { class: "dupe" }, ...g.map((f) => {
      const isKeep = f.file === keep;
      if (!isKeep) extras.push(f.file);
      return h("label", { class: `dupe-row ${isKeep ? "keep" : "drop"}` },
        h("input", { type: "radio", name: `g${gi}`, checked: isKeep, onchange: () => { state.keep.set(gi, f.file); renderDupes(); } }),
        h("div", { class: "meta" },
          h("div", { class: "title" }, h("span", { class: "t" }, f.file)),
          h("div", { class: "sub tnum" }, [f.artist, fmtDur(f.dur), f.br && `${f.br} kbps`, !f.id && "no YouTube source"].filter(Boolean).join(" · "))),
        h("span", { class: `chip ${isKeep ? "chip--have" : "chip--drop"}` }, isKeep ? "Keep" : "To Trash"));
    }));
  });
  $("#dupes-out").replaceChildren(...boxes, h("div", { class: "sync-foot" },
    h("span", { class: "grow tnum" }, `${groups.length} ${groups.length === 1 ? "song" : "songs"} saved more than once. Pick the copy to keep in each.`),
    h("button", {
      class: "btn btn--lg btn--danger",
      onclick: async (e) => {
        const b = e.currentTarget;
        b.disabled = true;
        try {
          const r = await api("/api/duplicates/trash", { files: extras });
          toast(`${r.trashed} extra ${r.trashed === 1 ? "copy" : "copies"} moved to the Trash`);
          await scanDupes();
          poll();
        } catch (err) { toast(err.message); b.disabled = false; }
      },
    }, `Move ${extras.length} extra ${extras.length === 1 ? "copy" : "copies"} to Trash`)));
}

/* ---------------- go ---------------- */
renderResults();
poll();
api("/api/duplicates", {}).then((r) => { $("#dupe-count").textContent = r.groups.length ? String(r.groups.length) : ""; }).catch(() => {});
