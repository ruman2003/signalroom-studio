const fmt = ms => (ms / 1000).toFixed(1) + " s";
const date = ms => new Date(ms).toLocaleString();
const el = (name, text, cls) => {
  const node = document.createElement(name);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
async function api(route, body) {
  const options = body === undefined ? {} : {method:"POST", headers:{"Content-Type":"application/json","x-studio-action":"owner"}, body:JSON.stringify(body)};
  const res = await fetch("/api/"+route, options);
  const data = await res.json();
  if (!res.ok) throw Error(typeof data.detail==="string" ? data.detail : "Check the form fields.");
  return data;
}
export async function mount(root, offset=0) {
  const [d, yt] = await Promise.all([api("discovery-index?offset="+offset),api("youtube-watch")]);
  if (!root.isConnected) return;
  root.replaceChildren();
  const alert = el("p","","err"); alert.setAttribute("role","status"); root.append(alert);
  function section(title) {
    const box = el("section",undefined,"panel panelBody"); box.append(el("h2",title)); root.append(box); return box;
  }
  function action(box,name,fn) {
    const b=el("button",name,"btn"); b.type="button"; b.onclick=async()=>{
      b.disabled=true;
      try { await fn(); } catch(e) { alert.textContent=e.message; alert.scrollIntoView({block:"nearest"}); } finally {b.disabled=false;}
    }; box.append(b); return b;
  }
  function select(box,label,items) {
    const wrap=el("label",label), node=el("select");
    for (const [value,text] of items) {const opt=el("option",text); opt.value=value; node.append(opt);}
    wrap.append(node); box.append(wrap); return node;
  }
  const rerun=()=>mount(root,offset);
  const coverage=section("Coverage by source");
  for (const r of d.coverage) coverage.append(el("p",r.name+" · "+fmt(r.indexed_ms)+" indexed of "+fmt(r.retained_ms)+" retained · "+r.windows+" windows"));
  for (const r of d.capture) coverage.append(el("p","Recorder "+r.source_id+" · first receipt "+date(r.first_received*1000)+" · last "+date(r.last_received*1000)+" · "+r.gaps+" discontinuities · "+r.undelivered+" pending · "+(r.received_bytes*86400/Math.max(1,r.captured_ms/1000)/1e9).toFixed(2)+" GB/day at the measured input rate"));
  for (const r of d.transitions) coverage.append(el("small",r.source_id+" · "+r.state+" · "+date(r.effective_ms)));
  if (!d.coverage.length) coverage.append(el("p","Coverage appears after the first permitted window is indexed."));
  action(coverage,"Refresh",rerun);
  const list=section("Event timeline");
  if (!d.events.length) list.append(el("p","No event candidates on this page."));
  for (const r of d.events) {
    const item=el("details"); item.append(el("summary",r.name+" · "+fmt(r.offset_ms+r.peak_ms)+" · "+r.category.replaceAll("_"," ")+" · "+(r.reviewed||r.status)));
    const e=r.evidence; item.append(el("p",e.summary),el("small","Similar frames in "+r.monitored_sources_in_cluster+" monitored source(s)"));
    const link=el("a","Play original at "+fmt(r.peak_ms),"link"); link.href="/api/jobs/"+encodeURIComponent(r.job_id)+"/media/source#t="+Math.max(0,r.peak_ms/1000-2); link.target="_blank"; link.rel="noopener"; item.append(link);
    item.append(el("pre",JSON.stringify(e.evidence,null,2)));
    const note=el("input");note.placeholder="Evidence and reason"; note.setAttribute("aria-label","Review reason"); item.append(note);
    for (const decision of ["CONFIRMED","DISMISSED","UNCERTAIN"]) action(item,decision.toLowerCase(),async()=>{await api("discovery-index/candidates/"+r.id,{decision,note:note.value}); await rerun();});
    action(item,"Queue clip",async()=>{const x=await api("discovery-index/candidates/"+r.id+"/draft",{});alert.textContent="Draft queued in the clip library · "+x.id;});
    list.append(item);
  }
  if (offset) action(list,"Previous page",()=>mount(root,Math.max(0,offset-50)));
  if(d.events.length===50||d.assets.length===50) action(list,"Next page",()=>mount(root,offset+50));
  const marks=section("Mark a missed moment");
  if(d.assets.length) {
    const asset=select(marks,"Retained original",d.assets.map(a=>[a.id,a.title+" · "+fmt(a.duration_ms)]));
    const category=select(marks,"Event category",d.categories.map(k=>[k,k.replaceAll("_"," ")]));
    const time=el("input"); time.type="number";time.min="0";time.placeholder="Milliseconds from start of asset";time.setAttribute("aria-label","Source time in milliseconds");
    const observation=el("input");observation.placeholder="What is visible or audible?";observation.setAttribute("aria-label","Source observation");marks.append(time,observation);
    action(marks,"Save mark",async()=>{if(time.value==="")throw Error("Enter a source time.");await api("discovery-index/marks",{asset_id:asset.value,category:category.value,peak_ms:Number(time.value),observation:observation.value});await rerun();});
  }
  for (const m of d.marks) {const row=el("p",m.disposition+" · "+fmt(m.peak_ms)+" · "+m.observation+" "); marks.append(row); if(!m.draft_id) action(row,"Create draft",async()=>{await api("discovery-index/marks/"+m.id+"/draft",{});await rerun();});}
  for(const p of d.pending){const row=el("p",p.title+" · "+(p.state||"Awaiting index")+" "); marks.append(row);action(row,"Index original",async()=>{await api("discovery-index/backfill/"+p.id,{});await rerun();});}
  const watch=section("YouTube live and completed streams");
  if(yt.radar){
    watch.append(el("p","Ranked discovery · refreshed "+date(yt.radar.checked_at*1000)));
    for(const v of yt.radar.videos.slice(0,30)){
      const row=el("p"), link=el("a",v.creator+" · "+v.title,"link");
      link.href="https://www.youtube.com/watch?v="+encodeURIComponent(v.id);link.target="_blank";link.rel="noopener";row.append(link);
      const ranks=Object.entries(v.chart_ranks||{}).map(([region,rank])=>region.toUpperCase()+" #"+rank);
      row.append(el("small",[...ranks,v.subscribers!=null?v.subscribers+" subscribers":"",v.views_per_hour!=null?v.views_per_hour+" views/hour":"",v.views!=null?v.views+" views":""].filter(Boolean).join(" · ")));watch.append(row);
    }
  }
  watch.append(el("p",yt.configured ? yt.scans.map(s=>s.kind+" · "+s.status).join(" / ")||"First scan pending" : "Add YOUTUBE_DATA_API_KEY on the server to enable recurring broadcast discovery."));
  for (const v of yt.videos){
    const row=el("div"); watch.append(row);
    const link=el("a",v.creator+" · "+v.title,"link");link.href="https://www.youtube.com/watch?v="+encodeURIComponent(v.video_id);link.target="_blank";link.rel="noopener"; row.append(link,el("small",(v.ended?"Ended "+date(v.ended):"Live")+" · "+v.views+" reported views"));
    if(v.state) row.append(el("p",v.state));
    if(v.ended && yt.sources.length && (!v.state||v.state==="FAILED")) {
      const choice=select(row,"Licensed original for this broadcast",yt.sources.map(s=>[s.id,s.name]));
      const label=el("label","I verified this source is the permitted recording of this specific broadcast.");const confirm=el("input");confirm.type="checkbox";label.prepend(confirm);row.append(label);
      action(row,"Queue licensed archive",async()=>{await api("youtube-watch/"+v.video_id+"/archive",{source_id:choice.value,confirmed_original:confirm.checked});await rerun();});
    }
  }
}

