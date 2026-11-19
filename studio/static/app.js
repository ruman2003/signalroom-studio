const icons = {
  grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  signal:
    '<circle cx="12" cy="13" r="2"/><path d="M7 8a7 7 0 0 0 0 10m10-10a7 7 0 0 1 0 10M4 5a11 11 0 0 0 0 16M20 5a11 11 0 0 1 0 16"/>',
  clips:
    '<rect x="3" y="6" width="16" height="15" rx="2"/><path d="m6 6 2-3h12a2 2 0 0 1 2 2v11M9 10l5 3-5 3z"/>',
  send: '<path d="m21 3-7 18-3-8-8-3zM11 13 21 3"/>',
  chart: '<path d="M3 3v17h18M7 16v-4m5 4V7m5 9v-6"/>',
  settings:
    '<path d="M3 7h7m4 0h7M3 17h3m4 0h11"/><circle cx="12" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
  pulse: '<path d="M2 12h5l3-7 4 14 3-7h5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  upload: '<path d="M12 16V3m-5 5 5-5 5 5M4 16v4h16v-4"/>',
  play: '<path d="m7 4 13 8-13 8z"/>',
  chev: '<path d="m9 5 7 7-7 7"/>',
  arrow: '<path d="M4 12h15m-5-5 5 5-5 5"/>',
  film: '<rect x="3" y="5" width="18" height="15" rx="2"/><path d="M3 10h18M7 5l3 5m3-5 3 5"/>',
  cpu: '<rect x="5" y="5" width="14" height="14" rx="2"/><path d="M9 2v3m6-3v3m-6 14v3m6-3v3M2 9h3m14 0h3M2 15h3m14 0h3"/><rect x="9" y="9" width="6" height="6" rx="1"/>',
  check: '<path d="m4 12 5 5L20 6"/>',
  menu: '<path d="M3 5h18M3 12h18M3 19h18"/>',
  close: '<path d="m5 5 14 14M19 5 5 19"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 6v6l5 2"/>',
  folder: '<path d="M3 7V5h6l2 2h10v13H3z"/>',
  eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="2"/>',
  bell: '<path d="M4 17h16l-2-3V9a6 6 0 0 0-12 0v5zM9 20a4 4 0 0 0 6 0"/>',
  lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
  inbox: '<path d="M3 14l3-9h12l3 9v5H3zM3 14h5l2 2h4l2-2h5"/>',
};

const $ = (s) => document.querySelector(s);
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (k) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        k
      ],
  );
const ic = (k) =>
  `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${icons[k] || icons.film}</svg>`;
let data,
  view = "home",
  filter = "",
  query = "",
  timer,
  loading = false;
const pages = {
  home: ["Control room", "grid"],
  sources: ["Live sources", "signal"],
  review: ["Clip library", "clips"],
  discovery: ["World discovery", "pulse"],
  montage: ["Launch montages", "film"],
  schedule: ["Posting schedule", "send"],
  outbox: ["Publishing", "send"],
  analytics: ["Analytics", "chart"],
  activity: ["Activity log", "pulse"],
  settings: ["Settings", "settings"],
};
const names = {
  REVIEW: "Awaiting review",
  APPROVED: "Approved",
  QUEUED: "Queued",
  PROCESSING: "Processing",
  PARKED: "Parked",
  FAILED: "Failed",
  REJECTED: "Rejected",
  VERIFIED: "Verified",
};
const badge = (s) =>
  `<span class="badge ${esc(String(s).toLowerCase())}">${esc(names[s] || s)}</span>`;
const btn = (label, action, icon, style = "") =>
  `<button class="btn ${style}" data-do="${action}">${icon ? ic(icon) : ""}${esc(label)}</button>`;
const head = (title, section, action = "") =>
  `<div class="pageHead"><div><div class="eyebrow"><i></i>${esc(section)}</div><h1>${esc(title)}</h1></div>${action}</div>`;
const empty = (title, msg) =>
  `<div class="empty"><b>${esc(title)}</b>${esc(msg)}</div>`;
const secs = (t) => (t == null ? "—" : (t / 1000).toFixed(1) + "s");
const age = (ts) => {
  const s = Math.max(0, data.now - ts);
  return s < 60
    ? "Just now"
    : s < 3600
      ? Math.floor(s / 60) + "m ago"
      : s < 86400
        ? Math.floor(s / 3600) + "h ago"
        : new Date(ts * 1000).toLocaleDateString();
};
const panel = (title, icon, body, more = "") =>
  `<section class="panel"><div class="panelHead"><h2 class="bigicon">${ic(icon)}${esc(title)}</h2>${more}</div>${body}</section>`;
const more = (label, action) =>
  `<button class="link" data-do="${action}">${esc(label)} ${ic("arrow")}</button>`;
const kv = (label, value) =>
  `<div class="kv"><span>${esc(label)}</span><b>${esc(value)}</b></div>`;
const sourceName = (id) =>
  data.sources.find((s) => s.id === id)?.name || "Source";
const jobsFor = (state) => data.jobs.filter((j) => j.state === state);
function toast(msg) {
  $("#toast").textContent = msg;
  $("#toast").classList.add("show");
  clearTimeout(timer);
  timer = setTimeout(() => $("#toast").classList.remove("show"), 4200);
}
async function api(path, body) {
  const options = { credentials: "same-origin" };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "x-studio-action": "owner" };
    if (body instanceof FormData) {
      options.body = body;
    } else {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
  }
  const r = await fetch("/api/" + path, options);
  const d = await r.json();
  if (!r.ok)
    throw Error(
      Array.isArray(d.detail)
        ? d.detail.map((e) => e.msg).join(", ")
        : d.detail || "Request failed",
    );
  return d;
}
function nav() {
  for (const [selector, keys] of [
    ["#primary", ["home", "sources", "discovery", "review", "montage", "outbox"]],
    ["#secondary", ["schedule", "analytics", "activity", "settings"]],
  ]) {
    $(selector).innerHTML = keys
      .map(
        (k) =>
          `<button data-nav="${k}" class="${k === view ? "active" : ""}" ${k === view ? 'aria-current="page"' : ""}>${ic(pages[k][1])}${pages[k][0]}${k === "review" && data.counts.REVIEW ? `<span class="count">${data.counts.REVIEW}</span>` : ""}</button>`,
      )
      .join("");
  }
  $("#crumb").innerHTML = `Workspace ${ic("chev")} <b>${pages[view][0]}</b>`;
  $("#mode").textContent = data.mode.toLowerCase().replaceAll("_", " ");
  const alive = data.runtime.render && data.now - data.runtime.render.ts < 100;
  $("#engine").textContent = alive
    ? "Render worker online"
    : "Waiting for worker";
  $(".sidebarFoot").classList.toggle("up", !!alive);
}
function row(j) {
  return `<button class="clipRow" data-do="job:${j.id}">${j.has_poster ? `<img class="thumb" alt="" src="/api/jobs/${j.id}/media/poster">` : `<span class="thumb symbol">${ic("film")}</span>`}<span class="grow"><b>${esc(j.title)}</b><small class="meta">${esc(sourceName(j.source_id))} · ${j.has_video ? secs(j.duration_ms) : age(j.created)}</small></span>${badge(j.state)}</button>`;
}
function activity(events) {
  return (
    events
      .map(
        (e) =>
          `<div class="eventRow"><span class="tileIcon ${e.kind.includes("Draft") ? "t1" : "t3"}">${ic(e.kind.includes("Draft") ? "clips" : e.kind.includes("Source") ? "signal" : "pulse")}</span><div class="grow"><b>${esc(e.kind)}</b><span class="meta">${esc(e.detail)}</span></div><time>${age(e.ts)}</time></div>`,
      )
      .join("") ||
    empty(
      "No activity yet",
      "Studio events appear here as footage moves through the pipeline.",
    )
  );
}
function liveRows() {
  const value = data.runtime.capture?.value;
  return Array.isArray(value) && data.now - data.runtime.capture.ts < 30
    ? value
    : [];
}
function home() {
  const live = liveRows().filter((r) => r.state === "CAPTURING").length;
  const cards = [
    ["Live sources", live, `of ${data.capacity} configured slots`, "signal"],
    [
      "Review queue",
      data.counts.REVIEW || 0,
      "Drafts awaiting a decision",
      "clips",
    ],
    [
      "Processing",
      (data.counts.QUEUED || 0) + (data.counts.PROCESSING || 0),
      "Queued or rendering",
      "cpu",
    ],
    [
      "Approved clips",
      data.counts.APPROVED || 0,
      "Owner-reviewed edits",
      "check",
    ],
  ];
  const demoJob = data.jobs.find((j) => j.source_id === "night-run");
  return (
    head(
      "Control room",
      "Studio overview",
      btn("Import footage", "import", "plus", "primary"),
    ) +
    `<section class="hero"><div><span class="heroTag">${ic("film")} FIXTURE SPOTLIGHT</span><h2>Night Run</h2><p>Driving sequence <span aria-hidden="true">/</span> Original studio fixture</p><div class="heroFoot">${btn(demoJob?.has_video ? "Review clip" : "Open fixture", demoJob ? "job:" + demoJob.id : "demo", "play", "light")}<span class="meta">16s source &nbsp;·&nbsp; Vertical edit</span></div></div><span class="slate">16:9 → 9:16</span></section>` +
    `<div class="stats">${cards.map(([name, n, note, icon], i) => `<div class="stat"><div class="metricHead"><span class="tileIcon t${i}">${ic(icon)}</span>${name}</div><strong>${n}</strong><small>${note}</small></div>`).join("")}</div>
 <div class="cols">${panel("Recent clips", "clips", data.jobs.slice(0, 4).map(row).join("") || empty("Your clip library is empty", "Import footage or open the Night Run fixture."), more("Library", "nav:review"))}${panel("Studio activity", "pulse", activity(data.activity.slice(0, 3)), more("View log", "nav:activity"))}</div>
 <div class="sectionHead"><h2>Source monitor</h2>${more("Manage sources", "nav:sources")}</div>${sourceCards(data.sources.filter((s) => s.kind === "live"))}`
  );
}
function sourceCards(sources) {
  if (!sources.length)
    return `<section class="panel"><div class="sourceRow"><div class="tileIcon">${ic("signal")}</div><div class="grow"><b>No live feeds connected</b><span class="meta">Register a creator grant to start recording.</span></div>${btn("Add source", "source", "plus", "ghost")}</div></section>`;
  return `<div class="sourceGrid">${sources
    .map((s) => {
      const state = liveRows().find((r) => r.source_id === s.id);
      return `<article class="sourceCard panel"><span class="tileIcon ${s.kind === "live" ? "" : "t3"}">${ic(s.kind === "live" ? "signal" : "film")}</span><h3>${esc(s.name)}</h3><div class="meta">${esc(s.game || s.kind)} · ${esc(s.kind)}</div>${kv("Permission", s.permitted ? "Granted" : s.revoked ? "Revoked" : "Expired")}${kv("Capture", state?.state || (s.active ? "Starting" : "Inactive"))}${kv("Analysis", data.jobs.some((j) => j.source_id === s.id && j.state === "PROCESSING") ? "Processing" : "Idle")}${kv("Priority", s.priority === 2 ? "High" : "Normal")}<div class="actions">${s.kind === "live" && !s.revoked ? btn(s.active ? "Pause" : "Start", `sourceAction:${s.id}:${s.active ? "pause" : "start"}`, "signal", "ghost") : ""}${!s.revoked && s.kind !== "fixture" ? btn("Manage", "grant:" + s.id, "settings", "ghost") : ""}</div></article>`;
    })
    .join("")}</div>`;
}
function sources() {
  return (
    head(
      "Live sources",
      "Capture desk",
      btn("Add source", "source", "plus", "primary"),
    ) +
    `<div class="tabs"><button class="sel" data-do="selected">Selected sources</button><button data-do="discover">Trending candidates</button></div>` +
    sourceCards(data.sources)
  );
}
function review() {
  return (
    head(
      "Clip library",
      "Editorial",
      btn("Import footage", "import", "plus", "primary"),
    ) +
    `<div class="toolbar"><input id="search" aria-label="Search clips" placeholder="Search clips…" value="${esc(query)}"><select id="filter" aria-label="Filter status"><option value="">All statuses</option>${Object.entries(
      names,
    )
      .map(
        ([k, v]) =>
          `<option value="${k}" ${filter === k ? "selected" : ""}>${v}</option>`,
      )
      .join(
        "",
      )}</select></div><section class="panel" id="list">${libraryRows()}</section>`
  );
}
function libraryRows() {
  return (
    data.jobs
      .filter(
        (j) =>
          (!filter || filter === j.state) &&
          j.title.toLowerCase().includes(query.toLowerCase()),
      )
      .map(row)
      .join("") ||
    empty("No matching clips", "Try another filter or import footage.")
  );
}
function outbox() {
  return (
    head(
      "Publishing",
      "Destinations",
      data.runtime.publish_switch?.value === false
        ? btn("Resume publishing", "resume", "send", "ghost")
        : btn("Pause publishing", "pause", "lock", "ghost"),
    ) +
    `<div class="settingsGrid">${["youtube", "instagram"].map((p) => panel(p === "youtube" ? "YouTube Shorts" : "Instagram Reels", "send", `<div class="panelBody">${kv("Credentials", data.destinations[p] ? "Configured · unverified" : "Needs authorization")}${kv("Posting mode", data.mode.replaceAll("_", " ").toLowerCase())}</div>`)).join("")}</div><div class="sectionHead"><h2>Publication queue</h2></div><section class="panel">${data.intents.map((i) => `<div class="sourceRow"><span class="grow"><b>${esc(data.jobs.find((j) => j.id === i.job_id)?.title || i.job_id)}</b><span class="meta">${esc(i.platform)} · ${esc(i.account_id)}</span></span>${badge(i.state)}${i.remote_id ? `<span class="meta">ID ${esc(i.remote_id)} · ${esc(i.proof?.visibility || i.visibility)}</span>` : ""}${i.reason ? `<small class="meta">${esc(i.reason)}</small>` : ""}${["NEEDS_AUTH", "BLOCKED", "RECONCILE"].includes(i.state) ? btn("Recheck", "retry:" + i.id, "clock", "ghost") : ""}</div>`).join("") || empty("No publication intents", "Approved clips with destination rights can be scheduled from their review panel.")}</section>`
  );
}
function analytics() {
  return (
    head("Analytics", "Audience intelligence") +
    panel(
      "Metric snapshots",
      "chart",
      data.metrics.length
        ? data.metrics
            .map(
              (m) =>
                `<div class="panelBody"><b>${esc(new Date(m.ts * 1000).toLocaleString())}</b><pre>${esc(JSON.stringify(m.data, null, 2))}</pre></div>`,
            )
            .join("")
        : empty(
            "Awaiting verified posts",
            "Platform metrics appear after a destination confirms a remote media ID.",
          ),
    )
  );
}
function settings() {
  return (
    head(
      "Settings",
      "Studio management",
      btn("Capture settings", "limits", "settings", "ghost"),
    ) +
    `<div class="settingsGrid">${panel("Operating profile", "settings", `<div class="panelBody">${kv("Environment", data.local ? "Local pilot" : "Cloud host")}${kv("Approval mode", data.mode)}${kv("Live capture limit", data.capacity)}${kv("Paid inference", data.paid_inference_configured ? "Budget and source grants apply" : "Disabled")}${kv("Editorial supervisor", "Owner review required")}</div>`)}${panel("Worker health", "pulse", `<div class="panelBody">${["capture", "distribution", "render"].map((k) => kv(k[0].toUpperCase() + k.slice(1), data.runtime[k] ? age(data.runtime[k].ts) : "Waiting")).join("")}${kv("Free media storage", data.runtime.render?.value.free_bytes ? (data.runtime.render.value.free_bytes / 1e9).toFixed(1) + " GB" : "Unknown")}</div>`)}</div><div class="sectionHead"><h2>Specialist responsibilities</h2></div><section class="panel"><ol class="roleList">${data.roles.map((r, i) => `<li><button class="link" data-do="role:A${String(i + 1).padStart(2, "0")}">${esc(r)} ${ic("arrow")}</button></li>`).join("")}</ol></section>`
  );
}
function draw() {
  nav();
  document.title = pages[view][0] + " · Signalroom";
  if (["discovery", "montage", "schedule"].includes(view)) {
    const moduleName = view;
    $("#main").innerHTML = head(pages[view][0], "Studio workspace") + '<div id="workspacePanel" aria-live="polite"></div>';
    const node = $("#workspacePanel");
    import("./" + moduleName + ".js").then(module => module.mount(node)).catch(e => {node.textContent = e.message;});
    return;
  }
  $("#main").innerHTML = {
    home,
    sources,
    review,
    outbox,
    analytics,
    activity: () =>
      head("Activity log", "Studio history") +
      panel("Recent events", "pulse", activity(data.activity)),
    settings,
  }[view]();
}
async function refresh(render = true) {
  data = await api("overview");
  if (render) draw();
}
function navigate(k) {
  if (!pages[k]) return;
  view = k;
  location.hash = k;
  document.body.classList.remove("open");
  draw();
  window.scrollTo(0, 0);
}
function modal(title, content, wide = false) {
  const d = $("#dialog");
  d.classList.toggle("wide", wide);
  $("#dialogBody").innerHTML =
    `<div class="modalHead"><h2>${esc(title)}</h2><button data-do="close" aria-label="Close dialog" class="iconBtn">${ic("close")}</button></div><div class="modalInner">${content}<p role="alert" id="formError" class="err"></p></div>`;
  if (!d.open) d.showModal();
}
function formError(e) {
  if ($("#dialog").open && $("#formError"))
    $("#formError").textContent = e.message;
  else toast(e.message);
}
function form(id, content, label) {
  return `<form id="${id}" class="formGrid">${content}<div class="actions end"><button type="button" class="btn ghost" data-do="close">Cancel</button><button class="btn primary" type="submit">${esc(label)}</button></div></form>`;
}
function sourceForm(kind = "live", back = "") {
  modal(
    "Register source",
    form(
      "sourceForm",
      `<input type="hidden" name="back" value="${esc(back)}"><label>Creator or source name<input name="name" required maxlength="100" placeholder="Creator name"></label><div class="two"><label>Source type<select name="kind" id="kindSel">${["live", "upload", "url"].map((k) => `<option value="${k}" ${kind === k ? "selected" : ""}>${{ live: "Live feed", upload: "File upload", url: "Authorized URL" }[k]}</option>`).join("")}</select></label><label>Game<input name="game" maxlength="100" placeholder="Game title"></label></div><label id="locatorWrap" ${kind === "upload" ? "hidden" : ""}>Source location<input name="locator" placeholder="HTTPS media URL or spool"></label><label>Permission record<textarea name="rights_note" required minlength="5" maxlength="800" placeholder="Record the grant reference and permitted use"></textarea></label><label>Grant expires on<input name="expiry" type="date" required></label><label>Permitted destinations</label><label class="check"><input type="checkbox" name="destination" value="youtube"> YouTube</label><label class="check"><input type="checkbox" name="destination" value="instagram"> Instagram</label><label class="check"><input type="checkbox" required> I hold permission to process this source.</label>`,
      "Register source",
    ),
  );
}
function importForm(kind = "upload") {
  const allowed = data.sources.filter((s) => s.kind === kind && s.permitted);
  modal(
    "Import footage",
    `<div class="tabs"><button data-do="import:upload" class="${kind === "upload" ? "sel" : ""}">Upload file</button><button data-do="import:url" class="${kind === "url" ? "sel" : ""}">Authorized URL</button></div>` +
      (allowed.length
        ? form(
            "ingestForm",
            `<input type="hidden" name="kind" value="${kind}"><label>Authorized source<select name="source_id">${allowed.map((s) => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join("")}</select></label><label>Clip title<input name="title" required maxlength="120" placeholder="Describe the footage"></label>${kind === "upload" ? '<label>Video file<input type="file" name="file" accept="video/*" required></label>' : '<p class="help">The worker downloads the URL recorded in this source’s grant.</p>'}<label class="check"><input type="checkbox" required> This footage is covered by the selected grant.</label>`,
            "Queue footage",
          )
        : empty(
            "Register a source first",
            "Link footage to its creator and permission record before importing.",
          )) +
      `<div class="actions">${btn("Register " + (kind === "upload" ? "upload source" : "authorized URL"), "addFor:" + kind, "plus", "ghost")}</div>`,
  );
}
async function showJob(id) {
  const j = await api("jobs/" + id),
    e = j.result.evidence || {},
    sig = e.signals?.timeline || [];
  const base = `/api/jobs/${j.id}/media/`;
  const rev = `<form id="reviewForm" data-id="${j.id}" data-version="${j.version}" class="formGrid"><label>Review note<textarea name="reason" required minlength="3" maxlength="600" placeholder="Record the action, framing and audio checks"></textarea></label><div class="actions">${j.state === "REVIEW" ? '<button class="btn primary" name="decision" value="approve">Approve draft</button>' : ""}<button class="btn ghost" name="decision" value="reject">Reject</button>${btn("Adjust edit", "edit:" + id, "settings", "ghost").replace("<button ", "<button type='button' ")}</div></form>`;
  modal(
    j.title,
    `<div class="players"><div><h3>Original source</h3><video controls preload="metadata" src="${base}source#t=${(j.start_ms || 0) / 1000}"></video></div><div><h3>Vertical edit</h3>${j.has_video ? `<video controls preload="metadata" poster="${base}poster" src="${base}video"></video>` : empty("No render yet", j.reason || j.state)}</div></div><div class="reviewMeta">${badge(j.state)}<span class="meta">${esc(j.source.name)} · ${secs(j.start_ms)} – ${secs(j.end_ms)} · ${j.hard_qc_passed ? "Passed media QC" : "QC pending"}</span>${j.has_video ? `<a href="${base}video" download="signalroom-clip.mp4" class="link">Download edit ${ic("arrow")}</a>${e.captions?.cues?.length ? `<a href="${base}captions" download="captions.srt" class="link">Captions</a>` : ""}` : ""}</div>${
      sig.length
        ? `<h3>Event signal</h3><div class="barTrack" role="img" aria-label="Measured source motion and sound change">${sig
            .slice(0, 120)
            .map(
              (s) =>
                `<i style="height:${Math.min(100, Math.max(4, (Number(s.motion) || 0) * 260 + (Number(s.sound_transient) || 0) * 100))}%"></i>`,
            )
            .join(
              "",
            )}</div><p class="detailText">Source time · Peak ${secs(e.story?.peak_ms)} · ${esc(e.spatial?.layout || "")}</p>`
        : ""
    }${e.copy ? `<details><summary>Hooks and destination copy</summary><p class="detailText">${esc(e.copy.caption)} ${esc((e.copy.hashtags || []).join(" "))}</p><ul class="detailText">${(e.copy.hooks || []).map((h) => `<li>${esc(h)}</li>`).join("")}</ul></details>` : ""}${j.reason ? `<p class="detailText">${esc(j.reason)}</p>` : ""}${["REVIEW", "PARKED", "FAILED", "REJECTED", "APPROVED"].includes(j.state) ? rev : ""}${j.state === "APPROVED" ? btn("Schedule publication", "publish:" + id, "send", "primary") : ""}<details><summary>Inspect editorial decisions and QC evidence</summary><pre>${esc(JSON.stringify(e, null, 2))}</pre></details>`,
    true,
  );
}
async function editForm(id) {
  const j = await api("jobs/" + id);
  modal(
    "Adjust edit",
    form(
      "editForm",
      `<input type="hidden" name="id" value="${j.id}"><input type="hidden" name="version" value="${j.version}"><label>Title or hook<input name="title" value="${esc(j.title)}" required></label><div class="two"><label>Start (ms)<input type="number" name="start_ms" min="0" value="${j.start_ms ?? ""}"></label><label>End (ms)<input type="number" name="end_ms" min="1" value="${j.end_ms ?? ""}"></label></div><label>Vertical layout<select name="layout"><option value="dual_view">Tracked action + full HUD</option><option value="fit">Full source with background</option></select></label><label>Creator camera above gameplay (optional)<input name="facecam" placeholder="x, y, width, height (0–1)" value="${esc(j.options.facecam_region ? ['x','y','w','h'].map(k=>j.options.facecam_region[k]).join(', ') : '')}"></label><label>Timed captions (JSON, optional)<textarea name="captions" placeholder='[{"start_ms":1000,"end_ms":2000,"text":"…"}]'>${esc(JSON.stringify(j.options.caption_cues ?? []))}</textarea></label><label class="check"><input type="checkbox" name="burn" ${j.options.burn_captions ? "checked" : ""}> Burn captions in a reserved band</label><label class="check"><input type="checkbox" name="slow" ${j.options.slow_motion ? "checked" : ""}> Slow a supported high-frame-rate visual beat</label>`,
      "Render revision",
    ),
  );
}
function publishForm(id) {
  const j = data.jobs.find((j) => j.id === id);
  modal(
    "Schedule publication",
    form(
      "publishForm",
      `<input name="id" type="hidden" value="${j.id}"><input name="version" type="hidden" value="${j.version}"><label>Destination<select name="platform"><option value="youtube">YouTube</option><option value="instagram">Instagram</option></select></label><label>Visibility<select name="visibility"><option>private</option><option>public</option></select></label><label>Schedule (local time, optional)<input type="datetime-local" name="at"></label><p class="help">Studio mode is ${esc(data.mode)}. The worker checks the current grant, account and render before sending.</p>`,
      "Queue publication",
    ),
  );
}
async function action(raw) {
  const [a, id, op] = raw.split(":");
  if (a === "limits") {
    const cfg = data.capture_settings;
    return modal(
      "Capture settings",
      form(
        "limitsForm",
        `<label>Concurrent sources<input type="number" min="1" max="${cfg.ceiling}" name="slots" required value="${cfg.slots}"></label><label>Rolling buffer (minutes)<input type="number" min="1" max="120" name="buffer_minutes" required value="${cfg.buffer_minutes}"></label><p class="help">Changes apply to the running recorder. Pending windows stay protected.</p>`,
        "Save settings",
      ),
    );
  }
  if (a === "nav") return navigate(id);
  if (a === "close") return $("#dialog").close();
  if (a === "job") return showJob(id);
  if (a === "edit") return editForm(id);
  if (a === "publish") return publishForm(id);
  if (a === "source" || a === "addFor")
    return sourceForm(id || "live", a === "addFor" ? id : "");
  if (a === "import") return importForm(id || "upload");
  if (a === "role") {
    const records = await api("specialists/" + id);
    return modal(
      id + " · " + data.roles[Number(id.slice(1)) - 1],
      records.length
        ? `<pre>${esc(JSON.stringify(records, null, 2))}</pre>`
        : empty(
            "No evidence recorded yet",
            "This responsibility has no completed artifacts in this studio.",
          ),
      true,
    );
  }
  if (a === "selected") return draw();
  if (a === "discover")
    return modal(
      "Trending candidates",
      form(
        "discoverForm",
        `<label>Twitch game ID<input name="game" inputmode="numeric" pattern="[0-9]+" required></label><p class="help">Discovery requires a Twitch app grant. Candidates need recording permission before capture.</p><div id="discovered"></div>`,
        "Search Twitch",
      ),
    );
  if (a === "grant") {
    const s = data.sources.find((x) => x.id === id);
    return modal(
      s.name,
      `<p class="detailText">${esc(s.rights_note)}</p>${kv("Expires", new Date(s.grant_until * 1000).toLocaleDateString())}${kv("Destinations", s.destinations.join(", ") || "Internal review")}<div class="actions">${btn("Change priority", "sourceAction:" + id + ":prioritize", "settings", "ghost")}${btn("Revoke permission", "revoke:" + id, "lock", "danger")}</div>`,
    );
  }
  if (a === "revoke")
    return modal(
      "Revoke permission",
      `<p>Stop capture and block publication for ${esc(sourceName(id))}?</p><div class="actions">${btn("Cancel", "close", null, "ghost")}${btn("Revoke grant", "sourceAction:" + id + ":revoke", "lock", "danger")}</div>`,
    );
  if (a === "sourceAction") {
    await api("sources/" + id, { action: op });
    $("#dialog").close();
    await refresh();
    return toast("Source updated");
  }
  if (a === "pause")
    return modal(
      "Pause all publication",
      `<p>New destination actions will require the owner to re-enable publishing.</p>${btn("Pause publishing", "confirmPause", "lock", "danger")}`,
    );
  if (a === "resume") {
    await api("publishing/resume", {});
    await refresh();
    return toast("Publication gate reopened");
  }
  if (a === "retry") {
    await api("publishing/" + id + "/retry", {});
    await refresh();
    return toast("Destination recheck queued");
  }
  if (a === "confirmPause") {
    await api("publishing/pause", {});
    $("#dialog").close();
    await refresh();
    return toast("Publishing paused");
  }
  if (a === "demo") {
    const d = await api("demo", {});
    await refresh();
    return showJob(d.id);
  }
}
document.addEventListener("click", async (ev) => {
  const n = ev.target.closest("[data-nav]"),
    b = ev.target.closest("[data-do]");
  if (n) return navigate(n.dataset.nav);
  if (!b) return;
  if (b.type === "submit" && b.closest("form")) ev.preventDefault();
  try {
    await action(b.dataset.do);
  } catch (e) {
    formError(e);
  }
});
document.addEventListener("change", (ev) => {
  if (ev.target.id === "kindSel")
    $("#locatorWrap").hidden = ev.target.value === "upload";
  if (ev.target.id === "filter") {
    filter = ev.target.value;
    $("#list").innerHTML = libraryRows();
  }
});
document.addEventListener("input", (ev) => {
  if (ev.target.id === "search") {
    query = ev.target.value;
    $("#list").innerHTML = libraryRows();
  }
});
document.addEventListener("submit", async (ev) => {
  if (ev.target.closest("#workspacePanel")) return;
  ev.preventDefault();
  const f = ev.target,
    fd = new FormData(f),
    v = Object.fromEntries(fd),
    b = ev.submitter;
  if (b) b.disabled = true;
  let message = "";
  try {
    if (f.id === "login") {
      await api("session", { token: v.token });
      $("#dialog").close();
      return refresh();
    }
    if (f.id === "discoverForm") {
      const res = await api("discovery?game_id=" + encodeURIComponent(v.game));
      $("#discovered").innerHTML = res.length
        ? res
            .map(
              (r) =>
                `<div class="kv">${esc(r.user_login || r.title)} · Awaiting rights</div>`,
            )
            .join("")
        : empty("No candidates", "No live matches were returned.");
      return;
    }
    if (f.id === "limitsForm") {
      await api("settings/capture", {
        slots: Number(v.slots),
        buffer_minutes: Number(v.buffer_minutes),
      });
      message = "Capture settings saved";
    }
    if (f.id === "sourceForm") {
      await api("sources", {
        name: v.name,
        kind: v.kind,
        game: v.game || "",
        locator: v.locator || "",
        rights_note: v.rights_note,
        grant_until: Math.floor(
          new Date(v.expiry + "T23:59:59").getTime() / 1000,
        ),
        destinations: fd.getAll("destination"),
      });
      await refresh();
      if (v.back) return importForm(v.back);
      message = "Source registered";
    }
    if (f.id === "ingestForm") {
      if (v.kind === "upload") {
        fd.delete("kind");
        await api("upload", fd);
      } else
        await api("import-url", { source_id: v.source_id, title: v.title });
      message = "Footage queued";
    }
    if (f.id === "reviewForm") {
      await api("jobs/" + f.dataset.id + "/review", {
        action: b.value,
        version: Number(f.dataset.version),
        reason: v.reason,
      });
      message = "Review recorded";
    }
    if (f.id === "editForm") {
      const body = {
        action: "regenerate",
        version: Number(v.version),
        title: v.title,
        layout: v.layout,
        burn_captions: v.burn === "on",
        slow_motion: v.slow === "on",
      };
      for (const k of ["start_ms", "end_ms"])
        if (v[k] !== "") body[k] = Number(v[k]);
      const box = v.facecam.trim().split(",").map(Number);
      if (v.facecam.trim() && (box.length!==4 || box.some(n=>!Number.isFinite(n)))) throw Error("Specify four normalized facecam coordinates.");
      body.facecam_region = v.facecam.trim() ? {x:box[0],y:box[1],w:box[2],h:box[3]} : null;
      if (v.captions.trim()) body.caption_cues = JSON.parse(v.captions);
      await api("jobs/" + v.id + "/review", body);
      message = "Revision queued";
    }
    if (f.id === "publishForm") {
      await api("jobs/" + v.id + "/publish", {
        platform: v.platform,
        visibility: v.visibility,
        schedule_at: v.at ? Math.floor(new Date(v.at).getTime() / 1000) : 0,
        version: Number(v.version),
      });
      message = "Publication queued";
    }
    $("#dialog").close();
    await refresh();
    toast(message);
  } catch (e) {
    formError(e);
  } finally {
    if (b) b.disabled = false;
  }
});
$("#menu").innerHTML = ic("menu");
$("#activity").innerHTML = ic("bell");
$("#activity").onclick = () => navigate("activity");
$("#menu").onclick = () => document.body.classList.toggle("open");
document.addEventListener("pointerdown", (e) => {
  if (
    document.body.classList.contains("open") &&
    !e.target.closest("#sidebar,#menu")
  ) {
    document.body.classList.remove("open");
    e.preventDefault();
  }
});
window.addEventListener("hashchange", () => {
  const k = location.hash.slice(1);
  if (pages[k] && k !== view && data) navigate(k);
});
async function start() {
  const k = location.hash.slice(1);
  if (pages[k]) view = k;
  try {
    const s = await api("session");
    if (!s.signed_in && s.local) await api("session", { token: "loopback" });
    else if (!s.signed_in) throw Error("Sign in");
    await refresh();
  } catch {
    modal(
      "Sign in to Signalroom",
      form(
        "login",
        '<label>Owner access token<input name="token" type="password" autocomplete="current-password" required></label>',
        "Sign in",
      ),
    );
  }
}
start();
setInterval(async () => {
  if (
    !data ||
    loading ||
    document.hidden ||
    ["discovery", "montage", "schedule"].includes(view) ||
    $("#dialog").open ||
    ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)
  )
    return;
  loading = true;
  try {
    await refresh();
  } catch (e) {
    toast(e.message);
  } finally {
    loading = false;
  }
}, 10000);
