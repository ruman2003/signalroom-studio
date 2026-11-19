const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const label = s => s.replaceAll("_"," ");
const roles = ["countdown","first_gameplay","discovery","reaction","footage","soundtrack"];
const choices = values => values.map(v => `<option value="${esc(v)}">${esc(label(v))}</option>`).join("");

async function api(path = "", body) {
  const opts = body === undefined ? {} : {method:"POST",headers:{"Content-Type":"application/json","x-studio-action":"owner"},body:JSON.stringify(body)};
  const res = await fetch("/api/montages"+path, opts);
  const data = await res.json();
  if (!res.ok) throw Error(Array.isArray(data.detail) ? data.detail.map(x=>x.msg).join(", ") : data.detail || "Request failed.");
  return data;
}

export async function mount(container) {
  const catalog = await api();
  if (!container.isConnected) return;
  const {assets,events,items} = catalog;
  container.innerHTML = `
    <div class="sectionHead"><h2>Compilation desk</h2><button class="btn ghost" data-reload>Refresh</button></div>
    <div class="settingsGrid"><section class="panel"><div class="panelBody"><h3>Build a compilation</h3>
      <form data-build class="formGrid">
      <label>Title<input name="title" required maxlength="100" placeholder="Name this compilation"></label>
      <label>Editorial order<select name="mode"><option value="chronology">Verified chronology</option><option value="launch_recap">Four-phase launch recap</option></select></label>
      <fieldset><legend>Licensed excerpts</legend>${events.filter(e=>e.proof.role!=="soundtrack").map(e=>`<label><input type="checkbox" name="event" value="${esc(e.id)}"> ${esc(e.proof.credit)} · ${esc(label(e.proof.role))} · ${e.proof.start_ms/1000}–${e.proof.end_ms/1000}s</label>`).join("") || "<p>Register licensed excerpts below.</p>"}</fieldset>
      <label>Soundtrack<select name="music"><option value="">Use permitted source audio</option>${events.filter(e=>e.proof.role==="soundtrack").map(e=>`<option value="${esc(e.id)}">${esc(e.proof.credit)}</option>`).join("")}</select></label>
      <div class="actions"><button class="btn primary">Queue selected excerpts</button><button class="btn ghost" name="auto" value="1">Choose launch phases automatically</button></div></form></div></section>
      <section class="panel"><div class="panelBody"><h3>Compilation queue</h3>${items.map(i=>`<button class="clipRow" data-open="${esc(i.id)}"><span class="grow"><b>${esc(i.title)}</b><small class="meta">${esc(label(i.mode))}</small></span><span>${esc(i.state)}</span></button>`).join("") || "<p>No compilations queued.</p>"}
      <div data-preview></div></div></section></div>
    <details class="panel"><summary class="panelBody">Register a licensed excerpt</summary><div class="panelBody">
    <form class="formGrid" data-excerpt><label>Source recording<select required name="job_id">${assets.map(j=>`<option value="${esc(j.id)}">${esc(j.source)} · ${esc(j.title)}</option>`).join("")}</select></label>
    <a data-source target="_blank" rel="noopener">Inspect original recording</a>
    <label>Editorial role<select name="role">${choices(roles)}</select></label>
    <label>On-screen creator or music credit<input name="credit" maxlength="30" required></label>
    <label>Start in recording (seconds)<input type="number" step="0.1" min="0" name="start" required></label>
    <label>End in recording (seconds)<input type="number" step="0.1" min="0.1" name="end" required></label>
    <label>Original recording start (UTC)<input name="clock" type="datetime-local" step=".001" required></label>
    <label>Clock uncertainty (milliseconds)<input type="number" min="0" max="10000" name="uncertainty" required></label>
    <label>Clock evidence<input name="clock_evidence" minlength="8" maxlength="400" required placeholder="Creator timecode, source log or other verified clock"></label>
    <label>Release region<select name="region"><option value="OTHER">Other / unspecified</option><option value="INDIA">India</option><option value="NZ_MAINLAND">Mainland New Zealand</option></select></label>
    <label>What the excerpt shows<textarea name="observed" minlength="8" maxlength="500" required></textarea></label>
    <label>License or permission reference<input name="rights_reference" minlength="8" maxlength="400" required></label>
    <label>Permitted use<select name="permission"><option value="compilation_video">Compilation picture only</option><option value="compilation_video_and_audio">Compilation picture and original audio</option><option value="music_sync">Music synchronization and compilation export</option></select></label>
    <label><input name="audio" type="checkbox"> Include original audio</label><button class="btn primary">Register excerpt</button></form></div></details>
    <details class="panel"><summary class="panelBody">Permissions and regional references</summary><div class="panelBody">
    <p>Mainland New Zealand · 18 November 2026, 11:00 UTC / 16:30 IST<br>India · 18 November 2026, 18:30 UTC / 19 November, 00:00 IST</p><a href="${esc(catalog.reference)}" target="_blank" rel="noopener">Rockstar regional release notice</a>
    ${events.map(e=>`<p>${esc(e.proof.credit)} · ${esc(label(e.proof.role))} <button class="btn ghost" data-withdraw="${esc(e.id)}">Withdraw excerpt permission</button></p>`).join("")}
    </div></details><p role="alert" class="err" data-error></p>`;
  const error = container.querySelector("[data-error]");
  async function action(fn) { try {error.textContent="";await fn();} catch(e){error.textContent=e.message;} }
  function reload(){return mount(container);}
  const ex = container.querySelector("[data-excerpt]");
  const sourceLink = () => {
    const link=container.querySelector("[data-source]");
    link.hidden=!ex.job_id.value;
    link.href="/api/jobs/"+encodeURIComponent(ex.job_id.value)+"/media/source";
  };
  ex.job_id.onchange=sourceLink;sourceLink();
  ex.onsubmit = e => { e.preventDefault();action(async()=>{
    const f=new FormData(ex);
    await api("/events",{job_id:f.get("job_id"),role:f.get("role"),credit:f.get("credit"),start_ms:Math.round(Number(f.get("start"))*1000),end_ms:Math.round(Number(f.get("end"))*1000),
      asset_utc_ms:Date.parse(f.get("clock")+"Z"),uncertainty_ms:Number(f.get("uncertainty")),region:f.get("region"),clock_evidence:f.get("clock_evidence"),
      observed:f.get("observed"),rights_reference:f.get("rights_reference"),permission:f.get("permission"),use_original_audio:f.has("audio")});await reload();
  });};
  container.querySelector("[data-build]").onsubmit=e=>{e.preventDefault(); const auto=e.submitter?.name==="auto";
    action(async()=>{const f=new FormData(e.target);
    await (auto ? api("/auto",{title:f.get("title")}) : api("",{title:f.get("title"),mode:f.get("mode"),events:f.getAll("event"),music:f.get("music")}));await reload();});};
  container.querySelector("[data-reload]").onclick=()=>action(reload);
  for(const b of container.querySelectorAll("[data-withdraw]")) b.onclick=()=>action(async()=>{
    if(confirm("Withdraw permission for this excerpt and block any compilation containing it?")) {await api("/events/"+b.dataset.withdraw+"/revoke",{});await reload();}
  });
  for(const b of container.querySelectorAll("[data-open]")) b.onclick=()=>action(async()=>{
    const id=b.dataset.open, m=await api("/"+id), p=container.querySelector("[data-preview]");
    p.innerHTML=`<h3>${esc(m.title)}</h3><p>${esc(m.note)}</p>${["REVIEW","APPROVED"].includes(m.state)?`<video controls playsinline preload="metadata" style="width:100%;max-height:540px" src="/api/montages/${esc(id)}/media"></video>`:""}
      ${(m.evidence.timeline||[]).map(t=>`<details><summary>${esc(t.credit)} · ${esc(label(t.role))}</summary><p>${esc(new Date(t.utc_start_ms).toISOString())} ±${t.uncertainty_ms} ms<br>${esc(t.clock_evidence)}</p><p>${esc(t.observed)}</p><p>Permission · ${esc(t.rights_reference)}</p><a href="/api/jobs/${encodeURIComponent(t.job_id)}/media/source#t=${t.asset_start_ms/1000},${t.asset_end_ms/1000}" target="_blank" rel="noopener">Inspect source excerpt</a></details>`).join("")}
      ${m.state==="APPROVED"?`<a class="btn primary" href="/api/montages/${esc(id)}/media?download=true">Download approved montage</a>`:""}
      ${["REVIEW","REJECTED","PARKED"].includes(m.state)?`<form class="formGrid" data-review><label>Owner review note<textarea required minlength="5" maxlength="600" name="note"></textarea></label><div class="actions">${m.state==="REVIEW"?'<button class="btn primary" value="approve">Approve export</button><button class="btn ghost" value="reject">Reject</button>':'<button class="btn primary" value="rerender">Requeue</button>'}</div></form>`:""}`;
    const r=p.querySelector("[data-review]");
    if(r) r.onsubmit=e=>{e.preventDefault();action(async()=>{await api("/"+id+"/review",{action:e.submitter.value,version:m.version,note:r.note.value});await reload();});};
  });
}
