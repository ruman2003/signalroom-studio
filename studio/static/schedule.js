const escapeHTML = value => String(value ?? "").replace(/[&<>"']/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
const labels = {
  GUARDED_MODE_DISABLED:"Guarded delivery is disabled in the runtime.",
  PUBLIC_POSTS_DISABLED:"Public delivery is disabled.",
  NEEDS_AUTH:"The destination needs an authorized account.",
  REAL_ACCOUNT_TEST_REQUIRED:"A verified real-account test is required.",
  OUTCOME_RECONCILIATION_REQUIRED:"Resolve the uncertain destination receipt.",
  PUBLISHING_PAUSED:"The publishing switch is paused.",
  MATCHING_BLIND_CALIBRATION_REQUIRED:"Import a passing blind benchmark for this release.",
  INDEPENDENT_REVIEWER_UNAVAILABLE:"Configure the independent reviewer.",
};
async function request(path, body) {
  const options = body === undefined ? {} : {method:"POST", headers:{"Content-Type":"application/json","x-studio-action":"owner"},body:JSON.stringify(body)};
  const response = await fetch("/api/scheduling/"+path, options);
  const data = await response.json();
  if (!response.ok) throw Error(Array.isArray(data.detail)?data.detail.map(x=>x.msg).join(", "):data.detail||"The schedule could not be updated.");
  return data;
}
export async function mount(container) {
  let platform="youtube", visibility="private", generation=0;
  async function draw(message="") {
    const run=++generation, data=await request(platform+"?visibility="+visibility);
    if (run!==generation || !container.isConnected) return;
    const esc=escapeHTML, pref=data.preferences, policy=data.active_policy;
    const options=(items, value) => items.map(([v,text])=>`<option value="${esc(v)}" ${v===value?"selected":""}>${esc(text)}</option>`).join("");
    const hourOptions=(end,value)=>options(Array.from({length:end?25:24},(_,i)=>[i,String(i).padStart(2,"0")+":00"]),value);
    const date=ts=>new Intl.DateTimeFormat(undefined,{timeZone:pref.timezone,weekday:"short",month:"short",day:"numeric",hour:"numeric",minute:"2-digit",timeZoneName:"short"}).format(ts*1000);
    const proposals=data.recommendations.map((item,index)=>`<div class="sourceRow"><span class="grow"><b>${esc(item.title)}</b>
      <span class="meta">${esc(date(item.slot))} · ${esc(item.source)} · ${esc(item.category.replaceAll("_"," "))}</span>
      <span class="meta">${item.history_n?`${esc(item.history_n)} comparable posts · median ${esc(item.median_24h_views)} views at 24 hours`:"Earliest available local slot"} · ${esc(item.recent_same_category)} recent bookings in this category</span></span>
      ${item.state==="APPROVED"?`<button type="button" class="btn ghost" data-book="${index}" ${data.account_id?"":"disabled"}>Book ${esc(visibility)} slot</button>`:'<span class="badge review">Awaiting review</span>'}</div>`).join("");
    container.innerHTML=`<div class="panel panelBody"><div class="two"><label>Destination<select data-platform>${options([["youtube","YouTube Shorts"],["instagram","Instagram Reels"]],platform)}</select></label>
      <label>Visibility<select data-visibility>${options(platform==="youtube"?[["private","Private"],["public","Public"]]:[["public","Public"]],visibility)}</select></label></div></div>
      <div class="sectionHead"><h2>Recommended slots</h2><button class="btn ghost" type="button" data-reload>Refresh</button></div>
      <section class="panel">${proposals||'<div class="empty"><b>No eligible clips</b>Review a licensed clip with permission for this destination.</div>'}</section>
      <details class="panel"><summary>Posting window · ${esc(pref.timezone)}</summary><form data-window class="panelBody">
      <label>Timezone<input name="timezone" required value="${esc(pref.timezone)}" maxlength="100"></label>
      <div class="two"><label>Window opens<select name="start">${hourOptions(false,pref.start_hour)}</select></label><label>Window closes<select name="end">${hourOptions(true,pref.end_hour)}</select></label></div>
      <label>Minimum gap in minutes<input name="gap" type="number" min="5" max="1440" required value="${pref.minimum_gap}"></label><button class="btn primary">Save window</button></form></details>
      <details class="panel"><summary>Guarded delivery · ${policy?"Policy enrolled":"Off"}</summary><div class="panelBody">
      ${policy?`<p>Policy ${esc(policy.id)} · ${esc(policy.visibility)} · expires ${esc(date(policy.expires))}</p><button class="btn danger" type="button" data-disable>Disable this policy</button>`:""}
      ${data.blockers.length?`<ul>${data.blockers.map(k=>`<li>${esc(labels[k]||k)}</li>`).join("")}</ul>`:""}
      <form data-benchmark><label>Blind benchmark folder<input name="bundle" required placeholder="Folder under benchmarks/" pattern="[A-Za-z0-9_-]{1,80}"></label>
      <label class="check"><input type="checkbox" name="attest" required> I confirm this corpus uses licensed footage and independent human ratings.</label><button class="btn ghost">Verify benchmark</button></form>
      ${data.blockers.length?"":`<form data-enable><label>Benchmark<select name="benchmark" required>${data.benchmarks.map(b=>`<option value="${esc(b.id)}">${esc(b.details.bundle)} · ${esc(b.details.events)} held-out clips</option>`).join("")}</select></label>
      <fieldset><legend>Permitted sources</legend>${data.sources.map(s=>`<label class="check"><input type="checkbox" name="source" value="${esc(s.id)}">${esc(s.name)}</label>`).join("")}</fieldset>
      <label>Policy duration in days<input type="number" name="days" required min="1" max="90" value="7"></label>
      <label>Authorization note<input name="note" minlength="3" maxlength="600" required></label>
      <label>Type “${esc(data.confirmation)}” to authorize<input name="confirm" autocomplete="off" required></label><button class="btn primary">Enable ${esc(visibility)} delivery</button></form>`}
      </div></details><p role="status" data-message>${esc(message)}</p>`;
    const find=s=>container.querySelector(s);
    const runAction=async fn=>{try{await fn();}catch(err){find("[data-message]").textContent=err.message;}};
    find("[data-platform]").onchange=e=>{platform=e.target.value;visibility=platform==="instagram"?"public":"private";runAction(draw);};
    find("[data-visibility]").onchange=e=>{visibility=e.target.value;runAction(draw);};
    find("[data-reload]").onclick=()=>runAction(draw);
    for(const b of container.querySelectorAll("[data-book]")) b.onclick=()=>runAction(async()=>{const r=data.recommendations[Number(b.dataset.book)];
      await request(platform+"/book",{job_id:r.job_id,version:r.version,slot:r.slot,visibility});await draw("Slot booked.");});
    find("[data-window]").onsubmit=e=>{e.preventDefault();const f=new FormData(e.target);runAction(async()=>{await request(platform+"/window",{
      timezone:f.get("timezone"),start_hour:Number(f.get("start")),end_hour:Number(f.get("end")),minimum_gap:Number(f.get("gap")),version:pref.version});await draw("Posting window saved.");});};
    find("[data-benchmark]").onsubmit=e=>{e.preventDefault();const f=new FormData(e.target);runAction(async()=>{await request(platform+"/benchmark",{
      bundle:f.get("bundle"),owner_attestation:f.has("attest")});await draw("Benchmark imported.");});};
    if(find("[data-enable]"))find("[data-enable]").onsubmit=e=>{e.preventDefault();const f=new FormData(e.target);runAction(async()=>{await request(platform+"/enable",{
      source_ids:f.getAll("source"),visibility,expires:Math.floor(Date.now()/1000)+Number(f.get("days"))*86400,benchmark_id:f.get("benchmark"),
      confirmation:f.get("confirm"),note:f.get("note"),expected_policy:policy?.id||null});await draw("Guarded policy enrolled.");});};
    if(find("[data-disable]"))find("[data-disable]").onclick=()=>runAction(async()=>{await request(platform+"/disable",{policy_id:policy.id});await draw("Policy disabled.");});
  }
  await draw();
}
