// Source for app.js. Edit this, then: cd tests && npm run build
//
// MEA Bench — the front end for Orchestration-MEA.
// Written for people who run experiments, not software: every label says what
// happens in plain words, and the technical knobs live behind "Advanced".
//
// RULE: every hook sits above App's early returns (see docs/FIELD-NOTES.md §8).
const {useState,useEffect,useCallback,useRef,useMemo,createContext,useContext} = React;

/* ── Icons ─────────────────────────────────────────────────────────────── */
const I=({d,s=16,f="none",w=1.8})=>(
  <svg width={s} height={s} viewBox="0 0 24 24" fill={f} stroke="currentColor" strokeWidth={w}
       strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{d}</svg>);
const Play =p=><I {...p} f="currentColor" d={<polygon points="7 4 20 12 7 20"/>}/>;
const Pause=p=><I {...p} d={<><line x1="9" y1="5" x2="9" y2="19"/><line x1="15" y1="5" x2="15" y2="19"/></>}/>;
const Stop =p=><I {...p} f="currentColor" d={<rect x="6" y="6" width="12" height="12" rx="2"/>}/>;
const Check=p=><I {...p} d={<polyline points="20 6 9 17 4 12"/>}/>;
const X    =p=><I {...p} d={<><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></>}/>;
const Chev =p=><I {...p} d={<polyline points="9 18 15 12 9 6"/>}/>;
const Doc  =p=><I {...p} d={<><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><polyline points="14 3 14 8 19 8"/><line x1="9" y1="13" x2="15" y2="13"/><line x1="9" y1="17" x2="13" y2="17"/></>}/>;
const Grid =p=><I {...p} d={<><circle cx="6" cy="6" r="2"/><circle cx="12" cy="6" r="2"/><circle cx="18" cy="6" r="2"/><circle cx="6" cy="12" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="18" cy="12" r="2"/></>}/>;
const Lines=p=><I {...p} d={<><line x1="4" y1="6" x2="20" y2="6"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="18" x2="14" y2="18"/></>}/>;
const Again=p=><I {...p} d={<><polyline points="1 4 1 10 7 10"/><path d="M3.5 15a9 9 0 1 0 2.1-9.4L1 10"/></>}/>;
const Folder=p=><I {...p} d={<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>}/>;
const Alert=p=><I {...p} d={<><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><line x1="12" y1="9" x2="12" y2="13.5"/><line x1="12" y1="17.2" x2="12.01" y2="17.2"/></>}/>;
const Info =p=><I {...p} d={<><circle cx="12" cy="12" r="9.5"/><line x1="12" y1="16.5" x2="12" y2="11.5"/><line x1="12" y1="7.8" x2="12.01" y2="7.8"/></>}/>;
const Ext  =p=><I {...p} d={<><path d="M14 4h6v6"/><line x1="20" y1="4" x2="11" y2="13"/><path d="M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/></>}/>;
// The first-look report covers every date of a project: stacked layers, and an arrow that opens it.
const Layers=p=><I {...p} d={<><polygon points="12 3 21 7.5 12 12 3 7.5 12 3"/><polyline points="3 12 12 16.5 21 12"/><polyline points="3 16.5 12 21 21 16.5"/></>}/>;
const ArrowUR=p=><span className="arrow"><I {...p} d={<><line x1="7" y1="17" x2="17" y2="7"/><polyline points="8 7 17 7 17 16"/></>}/></span>;

// Light (default) or dark screen. Follows the computer until someone picks one;
// the pick is remembered in this browser only.
function ThemeSwitch(){
  const sys=()=>{try{return matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light";}catch(e){return"light";}};
  const [mode,setMode]=useState(()=>document.documentElement.dataset.theme||sys());
  const flip=()=>{const m=mode==="dark"?"light":"dark";setMode(m);document.documentElement.dataset.theme=m;
    try{localStorage.setItem("mea-theme",m);}catch(e){}};
  return <button className="btn ghost sm" onClick={flip} aria-label={`Switch to ${mode==="dark"?"light":"dark"} screen`}>
    {mode==="dark"?"Light screen":"Dark screen"}</button>;
}

/* ── API ───────────────────────────────────────────────────────────────── */
async function api(path,opts){
  if(location.protocol==="file:")
    throw new Error("Open this page through the server (http://localhost:8000), not as a file.");
  let r;
  try{ r=await fetch(path,{headers:{"Content-Type":"application/json"},...opts}); }
  catch(e){ throw new Error("The analysis server is not answering. It may be restarting — try again in a minute."); }
  const b=await r.json().catch(()=>({}));
  // Signed out (or the session ended): back to the sign-in form.
  if(r.status===401&&path!=="/api/login"){window.dispatchEvent(new Event("mea-signed-out"));
    throw new Error("Please sign in again.");}
  if(!r.ok){const d=b.detail;
    throw new Error(d?.errors?d.errors.join("\n"):(typeof d==="string"?d:`Request failed (${r.status})`));}
  return b;
}

/* ── Plain-language helpers ────────────────────────────────────────────── */
const MONTHS=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
// MaxWell date folders are YYMMDD.
const prettyDate=code=>{const m=/^(\d{2})(\d{2})(\d{2})$/.exec(code||"");
  if(!m) return {big:code,year:""};
  const mo=+m[2]-1; return mo>=0&&mo<12?{big:`${+m[3]} ${MONTHS[mo]}`,year:`20${m[1]}`}:{big:code,year:""};};
const projectOf=folder=>{const p=(folder||"").replace(/\/+$/,"").split("/");return p[p.length-2]||"";};
const prettyProject=s=>(s||"").replace(/_/g," ");
const ordinal=n=>n+(n%100>=11&&n%100<=13?"th":["th","st","nd","rd"][n%10]||"th");
const ago=iso=>{if(!iso)return"";const t=new Date(iso);if(isNaN(t))return"";
  const s=Math.max(0,(Date.now()-t)/1e3);
  return s<60?"just now":s<3600?`${s/60|0} min ago`:s<86400?`${s/3600|0} h ago`:`${s/86400|0} days ago`;};
const dur=s=>{if(s==null)return"";if(s<60)return`${Math.round(s)} s`;const m=s/60|0;
  return m<60?`${m} min`:`${m/60|0} h ${m%60} min`;};
// The page's own version (index.html stamps it on this script), to tell when
// the server has a newer one: an open tab keeps running the page it loaded.
const PAGE_VERSION=(()=>{try{return new URL(document.currentScript.src).searchParams.get("v");}catch(e){return null;}})();

// One status word per job, in the operator's language.
const JOB={
  running:   {say:"Analysing",          k:"run"},
  dispatched:{say:"In line",            k:"queue"},
  queued:    {say:"In line",            k:"queue"},
  waiting:   {say:"Waiting for copy",   k:"wait"},
  detected:  {say:"Found (test mode)",  k:"wait"},
  interrupted:{say:"Paused — will resume",k:"wait"},
  held:      {say:"On hold",            k:"wait"},
  preempted: {say:"Paused for someone's date",k:"wait"},
  done:      {say:"Done",               k:"ok"},
  failed:    {say:"Needs attention",    k:"bad"},
};
const jobInfo=st=>JOB[st]||{say:st||"Not started",k:"wait"};

// A date folder's overall state, from its Network and Activity-scan jobs.
function folderState(jobs){
  const sts=jobs.map(j=>j.status);
  if(sts.includes("running"))return"running";
  if(sts.some(s=>s==="dispatched"||s==="queued"))return"dispatched";
  if(sts.includes("failed"))return"failed";
  if(sts.length&&sts.every(s=>s==="done"))return"done";
  if(sts.includes("interrupted"))return"interrupted";
  if(sts.includes("preempted"))return"preempted";
  if(sts.includes("held"))return"held";
  return sts[0]||"waiting";
}

// What the pipeline's notes mean, said simply.
function plainNote(job){
  const d=job.detail||"", e=job.error||"";
  let m=/(\d+) of (\d+) well subprocess\(es\) failed/.exec(d);
  if(m) return {t:`${m[2]-m[1]} of ${m[2]} wells finished · ${m[1]} had problems`,k:"warn"};
  if(job.status==="held")return{t:"Taken off the queue — press Resume to analyse it",k:""};
  if(job.status==="preempted")return{t:"A Master Sheet date, paused to make room for someone's date. It carries on by itself, keeping the wells it finished.",k:""};
  if(job.status==="failed"){
    if(/cancelled/i.test(e))return{t:"Stopped by hand — press “Analyse again” to redo it.",k:"bad"};
    if(/graphics card .*ran out of memory/i.test(e))return{t:"The graphics card ran out of memory. Open Details before retrying.",k:"bad"};
    if(/GPU is not usable/i.test(e))return{t:"The graphics card was not available.",k:"bad"};
    if(/could not be copied from local scratch/i.test(e))return{t:"Results could not be copied back from the fast disk.",k:"bad"};
    return {t:(e.split("\n")[0]||"Something went wrong — open the log.").slice(0,160),k:"bad"};
  }
  if(/settling \((\d+)s remaining\)/.test(d)){const s=+/settling \((\d+)s/.exec(d)[1];
    return {t:`Copy looks finished — confirming for ${Math.ceil(s/60)} more min`,k:""};}
  if(/waiting for MaxWell 'finished' marker/i.test(d))return{t:"Waiting for the recording to be marked finished",k:""};
  if(/queued — waiting/i.test(d)){const n=job.line_position;
    return{t:n===1?"Next in line for a free slot":n?`${ordinal(n)} in line for a free slot`:"Waiting for a free slot",k:""};}
  m=/^running (.+?) · last log output (.+)$/.exec(d);
  if(m)return{t:`Running for ${m[1].replace(/(\d+)h/,"$1 h ").replace(/(\d+)m/,"$1 min")} · last activity ${m[2].replace(/(\d+)m ago/,"$1 min ago").replace(/(\d+)s ago/,"$1 s ago")}`,k:""};
  m=/^waiting in the cluster queue(?: \((.+)\))?/.exec(d);
  if(m)return{t:"Waiting for a free computer in the lab cluster"+(m[1]&&!/^(Priority|None)$/.test(m[1])?` (${m[1]==="Resources"?"all busy":m[1]})`:""),k:""};
  if(/^sending to the cluster/.test(d))return{t:"Sending to the lab cluster…",k:""};
  if(/^copying (earlier )?results (from|for) the cluster/.test(d))return{t:/earlier/.test(d)?"Copying earlier results for the cluster…":"Copying results back from the cluster…",k:""};
  if(/^analysing on /.test(d))return{t:"Analysing on "+d.slice(13),k:""};
  if(/staged on local disk/i.test(d))return{t:"Working on the fast local disk",k:""};
  if(/copying results/i.test(d))return{t:"Copying results back…",k:""};
  return d?{t:d.slice(0,160),k:""}:null;
}

function plainWellError(r,note){
  const e=String(r.error||note?.fail||"");
  if(/stream_id well\d+ is not in/.test(e))return"Not in this recording file — nothing to analyse.";
  if(/MEA-BENCH well\d+: empty recording|file_size_bytes/.test(e))return"Empty recording — it holds no signal, so there is nothing to analyse.";
  if(/'si_file' referenced before assignment/.test(e))return"Already analysed in an earlier run; those results are kept.";
  if(/n_samples=\d+ should be >= n_clusters/.test(e))return"Almost no activity in this well.";
  if(/out of memory/i.test(e))return"Ran out of memory.";
  if(r.status!=="complete"&&!e)return"Stopped without an error message.";
  return (e.split("\n").find(Boolean)||"Unknown problem").slice(0,180);
}

// What the driver log says about each well: failures and silent wells are
// only recorded there, not in the checkpoint files. Key: chip|recording|well.
function parseWellNotes(lines){
  const notes={};let cur=null;
  for(const l of lines){
    let m=/Processing : (\S+) recording : \S+ well_id : (well\d+)/.exec(l);
    if(m){const p=m[1].split("/");cur=`${p[p.length-4]}|${p[p.length-2]}|${m[2]}`;continue;}
    if(!cur)continue;
    m=/CRITICAL FAILURE in (well\d+): (.*)/.exec(l);
    if(m&&cur.endsWith("|"+m[1])){notes[cur]={...notes[cur],fail:m[2].trim()};continue;}
    if(/Detected 0 total spikes|returned error: no_spikes/.test(l))notes[cur]={...notes[cur],silent:true};
    if(/MEA-BENCH well\d+: empty recording|file\.seek\(file_size_bytes - 1\)/.test(l))notes[cur]={...notes[cur],empty:true};
  }
  return notes;
}
// Wells in an empty recording are not started, so they have no checkpoint
// row; without one they would be missing from the plates and the counts.
function withEmptyWells(rows,notes){
  const have=new Set((rows||[]).map(r=>`${r.chip_id}|${r.run_id}|${r.well}`));
  const extra=Object.keys(notes).filter(k=>notes[k].empty&&!have.has(k)).map(k=>{
    const [chip_id,run_id,well]=k.split("|");return{chip_id,run_id,well,status:"skipped"};});
  return extra.length?[...(rows||[]),...extra]:rows;
}
// complete | silent | absent | nosignal | failed | running
function wellClass(r,note,finished){
  if(r.status==="complete")return note?.silent?"silent":"complete";
  if(note?.fail&&/stream_id well\d+ is not in/.test(note.fail))return"absent";
  if(note?.empty)return"nosignal";
  if(note?.silent)return"silent";
  if(r.status==="failed"||note?.fail||finished)return"failed";
  return"running";
}
function wellCounts(data,finished){
  const c={complete:0,silent:0,absent:0,nosignal:0,failed:0,running:0};
  (data?.wells||[]).forEach(r=>{c[wellClass(r,data.notes?.[`${r.chip_id}|${r.run_id}|${r.well}`],finished)]++;});
  return c;
}

// Log lines worth reading: drop progress bars, keep the story.
function cleanLog(lines){
  return lines.filter(l=>l&&!/\d+%\|/.test(l)&&!/it\/s\]/.test(l)&&!/^\s*write_binary_recording\s*$/.test(l)
    &&!/^engine=process/.test(l)&&!/libcompression\.so/.test(l)&&!/UserWarning|warnings\.warn\(/.test(l));
}
const logKind=l=>/ERROR|CRITICAL|Traceback|Error:|FAILED/.test(l)?"err":/WARNING/.test(l)?"warn"
  :/Processing Complete|completed in|Checkpoint Saved: REPORTS_COMPLETE/.test(l)?"ok":"";

/* ── Small components ─────────────────────────────────────────────────── */
function Switch({checked,onChange,label,hint,id,disabled}){
  return (
    <div className="sw-row">
      <button type="button" role="switch" aria-checked={!!checked} id={id} disabled={disabled}
              className="sw" onClick={()=>!disabled&&onChange(!checked)}/>
      <label htmlFor={id} style={{cursor:disabled?"not-allowed":"pointer"}}>
        <div className="sw-l">{label}</div>
        {hint&&<div className="sw-h">{hint}</div>}
      </label>
    </div>);
}

function Code({text}){
  const [c,setC]=useState(false);
  return (
    <pre className="code">{text}
      <button className="cp" onClick={()=>navigator.clipboard?.writeText(text)
        .then(()=>{setC(true);setTimeout(()=>setC(false),1500);})}>{c?"Copied":"Copy"}</button>
    </pre>);
}

function Callout({kind="",icon,children}){
  return <div className={"callout "+kind}><span className="ic">{icon||<Info s={17}/>}</span><div>{children}</div></div>;
}

function Toasts({items,close}){
  return (
    <div className="toasts" role="status" aria-live="polite">
      {items.map(t=>(
        <div key={t.id} className={"toast"+(t.k==="error"?" err":"")}>
          <span style={{flex:"none",marginTop:2}}>{t.k==="error"?<Alert s={16}/>:<Check s={16}/>}</span>
          <div style={{flex:1,minWidth:0}}>
            <div className="toast-t">{t.t}</div>{t.m&&<div className="toast-m">{t.m}</div>}
          </div>
          <button className="btn ghost sm" style={{color:"inherit"}} onClick={()=>close(t.id)} aria-label="Dismiss"><X s={13}/></button>
        </div>))}
    </div>);
}

function Confirm({ask,onClose}){
  if(!ask) return null;
  return (<>
    <div className="scrim m" onClick={()=>onClose(false)}/>
    <div className="modal" role="dialog" aria-modal="true" aria-labelledby="cf-t">
      <h3 id="cf-t">{ask.title}</h3>
      <div className="hint" style={{whiteSpace:"pre-wrap"}}>{ask.body}</div>
      <div className="acts">
        <button className="btn ghost" onClick={()=>onClose(false)}>Cancel</button>
        {ask.alt&&<button className="btn" onClick={()=>onClose("alt")}>{ask.alt}</button>}
        <button className={"btn "+(ask.danger?"red":"ink")} autoFocus onClick={()=>onClose(true)}>{ask.ok||"Continue"}</button>
      </div>
    </div></>);
}

// The last folder looked at, so changing page or reloading does not mean
// typing the whole path again. Kept only in this browser.
const remember=(k,v)=>{try{v?localStorage.setItem(k,v):localStorage.removeItem(k);}catch(e){}};
const recall=k=>{try{return localStorage.getItem(k)||"";}catch(e){return"";}};

function Browser({initial,onPick,onClose}){
  const [d,setD]=useState(null),[p,setP]=useState(initial||recall("mea-browse")),[e,setE]=useState("");
  const [busy,setBusy]=useState(false);
  const seq=useRef(0);
  const load=useCallback(async q=>{
    const n=++seq.current;setBusy(true);setE("");
    try{const r=await api("/api/browse",{method:"POST",body:JSON.stringify({path:q,budget:1.5})});
        if(n!==seq.current)return;   // a later click won
        setD(r);setP(r.path);remember("mea-browse",r.path);}
    catch(x){if(n===seq.current)setE(x.message);}
    finally{if(n===seq.current)setBusy(false);}},[]);
  useEffect(()=>{load(initial||recall("mea-browse"));},[load,initial]);
  return (
    <div className="br">
      <div className="br-p">
        <input className="inp mono" value={p} onChange={ev=>setP(ev.target.value)}
               onKeyDown={ev=>ev.key==="Enter"&&load(p)} aria-label="Folder path"
               title="Type part of a path and press Go: each folder name is completed when only one folder starts with it"/>
        <button className="btn sm" onClick={()=>load(p)}>Go</button>
        <button className="btn ink sm" disabled={busy} onClick={()=>{onPick(p);onClose();}}>Use this folder</button>
      </div>
      {e&&<div style={{padding:"10px 14px",color:"var(--red)",fontSize:13.5}}>{e}</div>}
      {!e&&d?.note&&<div className="hint" style={{padding:"10px 14px"}}>{d.note}</div>}
      {busy&&<div className="hint" style={{padding:"10px 14px",display:"flex",gap:8,alignItems:"center"}}>
        <span className="spin"/> Reading the folder…</div>}
      <div className="br-l" style={busy?{opacity:.5}:null}>
        {d?.parent&&<div className="br-i" onClick={()=>load(d.parent)}><Folder s={15}/><span className="n">.. (up one level)</span></div>}
        {d?.entries?.length===0&&<div className="hint" style={{padding:14}}>No folders inside.</div>}
        {d?.entries?.map(x=>(
          <div key={x.path} className="br-i" onClick={()=>load(x.path)} onDoubleClick={()=>{onPick(x.path);onClose();}}>
            <Folder s={15}/><span className="n">{x.name}</span>
            {x.is_run&&<span className="hint-s">{x.recordings} recording{x.recordings===1?"":"s"}</span>}
          </div>))}
      </div>
    </div>);
}

/* ── Wells: a plate map per chip ──────────────────────────────────────── */
function Plates({data,finished}){
  if(!data) return <div className="hint" style={{paddingTop:10,display:"flex",gap:10,alignItems:"center"}}>
    <span className="spin"/> Reading well results… While analyses are running the results disk is busy,
    so this can take a minute or two. You can keep using the page.</div>;
  if(data.error) return <div className="hint" style={{paddingTop:10,color:"var(--red)"}}>{data.error}</div>;
  const rows=data.wells||[];
  if(!rows.length) return <div className="hint" style={{paddingTop:10}}>
    No wells have started yet. They appear here as the analysis reaches them.</div>;
  const note=r=>data.notes?.[`${r.chip_id}|${r.run_id}|${r.well}`];
  const chips={};
  rows.forEach(r=>{const k=`${r.chip_id||"?"}·${r.run_id||""}`;(chips[k]=chips[k]||{chip:r.chip_id,run:r.run_id,wells:{}}).wells[r.well]=r;});
  const c=wellCounts(data,finished);
  const probs=rows.filter(r=>wellClass(r,note(r),finished)==="failed");
  const tips={complete:"finished",silent:"finished, but no spikes were detected",
    absent:"not in this recording file — nothing to analyse",
    nosignal:"empty recording — it holds no signal, so there is nothing to analyse",running:"in progress"};
  let i=0;
  return (<>
    <div className="legend">
      <span><b>{c.complete}</b>&nbsp;finished</span>
      {c.silent>0&&<span><b>{c.silent}</b>&nbsp;no activity</span>}
      {c.absent>0&&<span><b>{c.absent}</b>&nbsp;not in the recording file</span>}
      {c.nosignal>0&&<span><b>{c.nosignal}</b>&nbsp;empty recording</span>}
      {c.running>0&&<span><b>{c.running}</b>&nbsp;in progress</span>}
      {c.failed>0&&<span style={{color:"var(--red)"}}><b>{c.failed}</b>&nbsp;problem{c.failed===1?"":"s"}</span>}
    </div>
    <div className="legend" style={{marginTop:6}}>
      <span><i className="well-k complete"/>finished</span><span><i className="well-k silent"/>no activity</span>
      {!finished&&<span><i className="well-k running"/>in progress</span>}
      <span><i className="well-k failed"/>problem</span><span><i className="well-k absent"/>not in the recording file</span>
      {c.nosignal>0&&<span><i className="well-k nosignal"/>empty recording</span>}
      <span><i className="well-k none"/>not recorded</span>
    </div>
    <div className="plates">
      {Object.values(chips).map(ch=>{
        const ids=Object.keys(ch.wells).map(w=>+w.replace(/\D/g,""));
        const n=Math.max(6,Math.ceil((Math.max(...ids)+1)/6)*6);
        return (
          <div className="plate" key={ch.chip+ch.run}>
            <div className="plate-h">Chip <b>{ch.chip||"?"}</b><span className="hint-s">recording {ch.run}</span></div>
            <div className="wells">
              {Array.from({length:n},(_,k)=>{
                const r=ch.wells[`well${String(k).padStart(3,"0")}`];
                const cls=r?wellClass(r,note(r),finished):"none";
                const tip=!r?`Well ${k+1}: not recorded in this run`
                  :cls==="failed"?`Well ${k+1}: ${plainWellError(r,note(r))}`
                  :cls==="running"?`Well ${k+1}: ${r.stage_name||"in progress"}`:`Well ${k+1}: ${tips[cls]}`;
                return <div key={k} className={"well "+cls} style={{"--i":i++}} title={tip}>{k+1}</div>;
              })}
            </div>
          </div>);})}
    </div>
    {probs.length>0&&<div className="probs">
      {probs.map((r,j)=><div className="prob" key={j}><span className="w">{r.chip_id} · well {+r.well.replace(/\D/g,"")+1}</span>
        <span>{plainWellError(r,note(r))}</span></div>)}
    </div>}
  </>);
}

/* ── Log drawer ───────────────────────────────────────────────────────── */
function LogDrawer({log,onClose,live}){
  const [raw,setRaw]=useState(false);
  const ref=useRef(null);
  const lines=raw?log.lines:cleanLog(log.lines);
  useEffect(()=>{if(ref.current)ref.current.scrollTop=ref.current.scrollHeight;},[log.lines,raw]);
  useEffect(()=>{const k=e=>e.key==="Escape"&&onClose();addEventListener("keydown",k);return()=>removeEventListener("keydown",k);},[onClose]);
  return (<>
    <div className="scrim" onClick={onClose}/>
    <aside className="drawer" role="dialog" aria-label="Log">
      <div className="dr-h">
        <div style={{flex:1,minWidth:0}}>
          <div className="dr-t">{log.title}</div>
          <div className="hint">{live?<><span className="dot run" style={{display:"inline-block",marginRight:7}}/>Updating live</>:"Last 600 lines"}
            {" · "}{lines.length} shown</div>
        </div>
        <button className="btn sm" onClick={()=>setRaw(r=>!r)}>{raw?"Hide progress noise":"Show everything"}</button>
        <button className="btn ghost sm" onClick={onClose} aria-label="Close"><X s={15}/></button>
      </div>
      <div className="dr-b" ref={ref}>
        {log.error&&<div className="lg err">{log.error}</div>}
        {!log.lines.length&&!log.error&&<div className="lg">Loading…</div>}
        {lines.map((l,i)=><div key={i} className={"lg "+logKind(l)}>{l}</div>)}
      </div>
    </aside></>);
}

/* ── Progress tab ─────────────────────────────────────────────────────── */
// Not finished, and not already on hold: what "Hold" and "Reset queue" act on.
const HOLDABLE=["dispatched","queued","running","interrupted","waiting"];

function Line({f,report,wells,open,onWells,onLog,onAgain,onHold,onResume,onPriority,i,showProject}){
  const st=folderState(f.jobs), ji=jobInfo(st);
  const dt=prettyDate(f.date);
  const net=f.jobs.find(j=>j.job==="network"), scan=f.jobs.find(j=>j.job==="activity");
  const nf=f.jobs.find(j=>j.job==="nextflow"), cp=f.jobs.find(j=>j.job==="custom"), ax=f.jobs.find(j=>j.job==="axon");
  const so=f.jobs.filter(j=>isSorter(j.job));
  const well=nf||cp||ax||so.find(j=>j.status==="failed"||j.status==="running")||so[0];             // a lane run one cluster job per well
  const note=well?plainNote(well):net?plainNote(net):null;
  const busy=st==="running";
  const waiting=f.jobs.filter(j=>j.line_position);
  const prio=f.jobs.some(j=>j.priority&&["dispatched","queued","running"].includes(j.status));
  const sum=net&&wells?.summary;
  const netDone=net&&(net.status==="done"||net.status==="failed");
  const wc=netDone&&wells?.wells&&wells.notes?wellCounts(wells,true):null;
  const refined=wc&&{t:[`${wc.complete} wells finished`,wc.silent&&`${wc.silent} with no activity`,
    wc.absent&&`${wc.absent} not in the recording file`,wc.nosignal&&`${wc.nosignal} in an empty recording`,
    wc.failed&&`${wc.failed} with problems`].filter(Boolean).join(" · "),
    k:wc.failed?"bad":""};
  return (<>
    <div className="line rise" style={{"--i":i}}>
      <div>
        <div className={"d-big"+(dt.year?"":" name")}>{dt.big}</div>
        {dt.year&&<div className="d-code">{dt.year} · {f.date}</div>}
        {showProject&&<div className="d-proj">{prettyProject(f.project)}</div>}
      </div>
      <div className="mid">
        <div className="say">
          <span className={"stamp "+ji.k}>{ji.say}</span>
          {prio&&<span className="stamp prio">priority</span>}
          {busy&&net?.worker&&<span className="note-l">on {net.worker}</span>}
          {busy&&sum?.wells>0&&<span className="note-l">{sum.complete} wells finished so far</span>}
          {(refined||note)&&<span className={"note-l "+(refined||note).k}>{(refined||note).t}</span>}
        </div>
        {startedBy(net||scan||well)&&<div className="hint-s who">{startedBy(net||scan||well)}
          {net&&scan&&scan.started_by&&scan.started_by!==net.started_by?` · activity scan ${startedBy(scan)}`:""}</div>}
        <div className="lanes">
          {!well&&<strong>MEA Orchestration</strong>}
          {[["Network",net],["Activity scan",scan],["Nextflow",nf],[pipelineName("custom",null,cp?.recipe),cp],["Axonal tracking",ax],
            ...so.map(j=>[jobName(j.job),j])]
            .filter(x=>x[1]).map(([n,j])=>{
            const x=jobInfo(j.status);
            return <span className="lane" key={n}><i className={"dot "+(x.k==="ok"?"ok":x.k==="bad"?"bad":x.k==="run"?"run":x.k==="queue"?"queue":"wait")}/>
              {n} <span className="lk">{x.say.toLowerCase()}{j.status==="done"&&j.duration_s?` · took ${dur(j.duration_s)}`:""}</span></span>;})}
        </div>
        {busy&&<div className="flow"><i/></div>}
      </div>
      <div className="acts">
        {report&&!well&&<a className="btn ink sm" href={`/api/reports/view?path=${encodeURIComponent(report.path)}`}
                    target="_blank" rel="noopener"><Doc s={14}/> Report</a>}
        {report&&!well&&<FirstLookLink project={f.project}/>}
        {net&&<button className="btn sm" aria-expanded={open} onClick={()=>onWells(f)}><Grid s={14}/> Wells</button>}
        {(net?.log||scan?.log||well?.log)&&<button className="btn sm" onClick={()=>onLog(f,so.length?well:null)}><Lines s={14}/> Log</button>}
        {(net?.run_id||scan?.run_id||well?.run_id)&&<button className="btn sm" title="Steps, wells, outputs and settings of this run"
          onClick={()=>goRun(net?.run_id||scan?.run_id||well?.run_id)}><Chev s={14}/> Details</button>}
        {f.jobs.some(j=>HOLDABLE.includes(j.status))&&<button className="btn sm"
          title={busy?"Stop this date and keep it for later":"Take this date off the queue and keep it for later"}
          onClick={()=>onHold(f)}><Pause s={14}/> Hold</button>}
        {waiting.length>0&&onPriority&&<button className="btn sm"
          title={prio?"Back to the regular line, behind the priority dates":"Analyse before every regular date still waiting"}
          onClick={()=>onPriority(f,!prio)}>{prio?"Make regular":"Make priority"}</button>}
        {f.jobs.some(j=>j.status==="held")&&<button className="btn sm" title="Put this date back in the queue"
          onClick={()=>onResume(f)}><Play s={11}/> Resume</button>}
        <button className="btn ghost sm" disabled={busy||st==="dispatched"} title={"Analyse again with "+pipelineName(laneOf(f),f)} aria-label="Analyse again" onClick={()=>onAgain(f)}><Again s={14}/></button>
      </div>
    </div>
    {open&&<div className="plate-wrap"><Plates data={wells} finished={!!netDone}/></div>}
  </>);
}

// Where a date waits: sent to the cluster's own queue first, then by its
// place in this server's line.
const placeInLine=f=>Math.min(...f.jobs.map(j=>j.status==="queued"?0:(j.line_position||999)));

const same=(a,b)=>(a||"").toLowerCase()===(b||"").toLowerCase();

// One card per computer, saying what it analyses now, so a glance shows
// whether every computer is busy: the lab cluster's computers, or this one
// when the bench runs analyses itself. Activity scans run where the bench runs.
function Computers({folders,cfg,host,limits,wells,waiting,onLog}){
  const slurm=cfg.executor==="slurm";
  const running=folders.flatMap(f=>f.jobs.filter(j=>j.status==="running").map(j=>({f,j})));
  const net=running.filter(x=>x.j.job==="network"), scans=running.filter(x=>x.j.job==="activity");
  running.filter(x=>x.j.job==="nextflow"||x.j.job==="axon"||isSorter(x.j.job)).forEach(({f,j})=>{
    Object.entries(j.nf_units||{}).forEach(([unit,u])=>{
      if(u.status==="running")net.push({f,j:{...j,path:unit,worker:u.node||u.sent_to,started_at:u.started_at}});
    });
  });
  let cards;
  if(slurm){
    const names=(cfg.slurm_nodes||[]).map(n=>n.node).filter(Boolean);
    net.forEach(({j})=>{if(j.worker&&!names.some(n=>same(n,j.worker)))names.push(j.worker);});
    cards=names.map(n=>({name:n,here:same(n,host),net:net.filter(x=>same(x.j.worker,n)),slots:1,node:true}));
    // Running, but the cluster has not said where yet.
    const unplaced=net.filter(x=>!x.j.worker);
    if(unplaced.length)cards.push({name:"Lab cluster",note:"computer not known yet",net:unplaced,slots:unplaced.length});
  }else cards=[{name:host||"This computer",here:true,net,slots:Math.max(1,limits?.network||1)}];
  if(scans.length&&!cards.some(c=>c.here))cards.push({name:host||"This computer",here:true,net:[],slots:0});
  const nodes=cards.filter(c=>c.node), busy=nodes.filter(c=>c.net.length).length, total=nodes.length;
  const label=f=>{const dt=prettyDate(f.date);return`${dt.big}${dt.year?" "+dt.year:""}`;};
  return (<div className="sec">
    <div className="sec-h"><div className="sec-t">On each computer</div>
      <div className="sec-d">{slurm?`${busy} of ${total} computer${total===1?"":"s"} busy`
                                   :`${net.length} of ${cards[0].slots} Network slot${cards[0].slots===1?"":"s"} in use`}</div></div>
    <div className="machs">
      {cards.map(c=>{const free=Math.max(0,c.slots-c.net.length);return(
        <div className={"mach"+(c.net.length?" busy":"")} key={c.name}>
          <div className="mach-h"><span className={"dot "+(c.net.length||!c.slots?"run":"wait")}/>
            <span className="mach-n">{c.name}</span>
            {c.here&&<span className="hint-s">this computer</span>}{c.note&&<span className="hint-s">{c.note}</span>}</div>
          {c.net.map(({f,j})=>{const s=j.job==="network"&&wells[f.folder]?.summary;return(
            <div className="mach-j" key={j.path}>
              <div className="mach-d">{label(f)}</div>
              <div className="hint-s">{isSorter(j.job)?jobName(j.job):pipelineName(laneOf(f),f)}</div>
              <div className="mach-p">{prettyProject(f.project)}</div>
              <div className="hint-s">{j.backfill?"Master Sheet":j.started_by?`started by ${j.started_by}`:""}
                {j.started_at?` · running ${dur((Date.now()-Date.parse(j.started_at))/1e3)}`:""}</div>
              {s?.wells>0&&<div className="hint-s">{s.complete} of {s.wells} wells finished so far</div>}
              {j.log&&<button className="btn ghost sm" onClick={()=>onLog(f,j)}><Lines s={13}/> Log</button>}
            </div>);})}
          {free>0&&<div className="mach-free">{c.slots>1?`${free} slot${free===1?"":"s"} free`:"Free"}
            <span className="hint-s">{waiting==="turn"?" · the next date starts when the running one is finished"
              :waiting?" · the next date starts in a moment":" · nothing is waiting"}</span></div>}
          {c.here&&scans.length>0&&<div className="hint-s mach-s">Activity scan{scans.length===1?"":"s"} here: {
            scans.map(({f})=>`${label(f)} ${prettyProject(f.project)}`).join(" · ")}</div>}
        </div>);})}
    </div>
  </div>);
}

function Progress({folders,reports,wells,openW,onWells,onLog,onAgain,onHold,onResume,onPriority,feed,goAdd,cfg,host,limits}){
  // What runs now and what is next are shown on top, so no one has to look
  // for them; a date goes back to its project's place once it has finished.
  // Keep the tally by date, with separate controls for each pipeline.
  const ownRow=j=>j==="nextflow"||j==="axon"?j:isSorter(j)||j==="sorters"?"sorters":"";
  folders=folders.flatMap(f=>["","nextflow","axon","sorters"].map(row=>({...f,jobs:f.jobs.filter(j=>ownRow(j.job)===row)}))
    .filter(row=>row.jobs.length));
  const dateCount=rows=>new Set(rows.map(f=>f.folder)).size;
  const now=folders.filter(f=>folderState(f.jobs)==="running");
  const next=folders.filter(f=>folderState(f.jobs)==="dispatched").sort((a,b)=>placeInLine(a)-placeInLine(b));
  // Nextflow, axonal tracking and each spike sorter take one date at a time, however many computers are free.
  const turn=f=>ownRow(laneOf(f))&&now.some(x=>ownRow(laneOf(x))===ownRow(laneOf(f)));
  const byProj={};
  folders.filter(f=>!now.includes(f)&&!next.includes(f))
         .forEach(f=>{(byProj[f.project]=byProj[f.project]||[]).push(f);});
  if(!folders.length) return (
    <div className="ledger rise"><div className="empty">
      <div className="empty-t">Nothing in the notebook yet</div>
      <div className="empty-d">Choose recording dates to analyse and they will appear here, one line per pipeline for each date.</div>
      <div style={{marginTop:18}}><button className="btn ink" onClick={goAdd}><Play s={12}/> Add recordings</button></div>
    </div></div>);
  let i=0;
  const row=f=><Line key={f.folder+laneOf(f)} f={f} i={i++} report={reports[`${f.project}/${f.date}`]}
                     wells={wells[f.folder]} open={laneOf(f)==="standard"&&!!openW[f.folder]} showProject
                     onWells={onWells} onLog={onLog} onAgain={onAgain}
                     onHold={onHold} onResume={onResume} onPriority={onPriority}/>;
  return (<>
    {cfg&&<Computers folders={folders} cfg={cfg} host={host} limits={limits} wells={wells}
                     waiting={next.length>0&&(next.every(turn)?"turn":true)} onLog={onLog}/>}
    <div className="sec now-sec">
      <div className="sec-h"><div className="sec-t">Running now</div>
        <div className="sec-d">{now.length?`${dateCount(now)} date${dateCount(now)===1?"":"s"} being analysed`
                                          :"Nothing is being analysed right now"}</div></div>
      {now.length>0&&<div className="ledger now">{now.map(row)}</div>}
    </div>
    {next.length>0&&<div className="sec">
      <div className="sec-h"><div className="sec-t">Next in line</div>
        <div className="sec-d">{dateCount(next)} date{dateCount(next)===1?"":"s"} waiting, first in line at the top</div></div>
      <div className="ledger">{next.map(row)}</div>
    </div>}
    {Object.entries(byProj).map(([p,fs])=>(
      <div className="sec" key={p}>
        <div className="ledger">
          <div className="proj"><span className="proj-n">{prettyProject(p)}</span>
            <span className="proj-c">{fs.length} run{fs.length===1?"":"s"} · {fs.filter(f=>folderState(f.jobs)==="done").length} done</span></div>
          {fs.map(f=><Line key={f.folder+laneOf(f)} f={f} i={i++} report={reports[`${p}/${f.date}`]}
                           wells={wells[f.folder]} open={laneOf(f)==="standard"&&!!openW[f.folder]}
                           onWells={onWells} onLog={onLog} onAgain={onAgain}
                           onHold={onHold} onResume={onResume} onPriority={onPriority}/>)}
        </div>
      </div>))}
    {feed.some(l=>!/^=+$|Open this in your browser|do not open index\.html|^Work dir:/.test(l.message))&&<div className="sec">
      <div className="sec-h"><div className="sec-t">Today’s entries</div><div className="sec-d">What the system has been doing, newest first</div></div>
      <div className="card"><div className="card-b feed">
        {feed.filter(l=>!/^=+$|Open this in your browser|do not open index\.html|^Work dir:/.test(l.message))
             .slice(-14).reverse().map(l=>(
          <div className={"feed-i"+(l.level==="ERROR"?" err":"")} key={l.seq}>
            <span className="feed-t">{l.time.slice(0,5)}</span><span className="feed-m">{l.message}</span></div>))}
      </div></div>
    </div>}
  </>);
}

/* ── Add recordings tab ───────────────────────────────────────────────── */
// A custom pipeline is named by its recipe: the date's own (f) or the one picked.
const pipelineName=(lane,f,recipe)=>lane==="custom"?`Custom pipeline “${(recipe||f?.jobs?.find(j=>j.recipe)?.recipe)?.name||"?"}”`:
  ({standard:"MEA Orchestration",nextflow:"Nextflow",both:"MEA Orchestration + Nextflow",axon:"Axonal tracking",
    kilosort:"Spike sorting with Kilosort",lupin:"Spike sorting with Lupin",sorters:"Spike sorting with Kilosort and Lupin"})[lane];
const SORTER={kilosort:"Kilosort",lupin:"Lupin"}, isSorter=j=>j in SORTER;
const laneOf=f=>f.jobs.length&&f.jobs.every(j=>j.job==="custom")?"custom":["nextflow","axon"].includes(f.jobs[0]?.job)?f.jobs[0].job:
  f.jobs.length&&f.jobs.every(j=>isSorter(j.job))?(f.jobs.length>1?"sorters":f.jobs[0].job):"standard";
// How the neurons are found for dates picked by hand: "standard" is the Settings' own way.
const sortChoices=cfg=>cfg.driver_options?.skip_spikesorting===false
  ?[["standard","Kilosort","Standard, as set in Settings"],["lupin","Lupin","Results in their own folder"],
    ["sorters","Both, to compare","Side by side, in their own folder"]]
  :[["standard","Spike detection only","As set in Settings"],["kilosort","Kilosort","The lab’s usual sorter"],
    ["lupin","Lupin","Kept more neurons in the lab’s tests"],["sorters","Both, to compare","Side by side, well by well"]];
function AddRecordings({projects,cfg,toast,ask,onQueued,initialLane,goPipelines}){
  const watched=(projects||[]).filter(p=>p.exists!==false);
  const first=(watched.find(p=>!p.paused)||watched[0])?.path||"";
  const [dir,setDir]=useState(()=>recall("mea-add-dir")||first);
  const [entries,setEntries]=useState(null);
  const [info,setInfo]=useState({});
  const [sel,setSel]=useState({});
  const [again,setAgain]=useState(false);
  const [prio,setPrio]=useState(false);
  // "standard", "nextflow", "both", "axon", "kilosort", "lupin", "sorters", or
  // "recipe:<id>" for a saved custom pipeline.
  const [pick,setPick]=useState(()=>initialLane?.startsWith("recipe:")?(cfg.custom_enabled?initialLane:"standard")
    :initialLane==="axon"?(cfg.axon_enabled?"axon":"standard")
    :isSorter(initialLane)||initialLane==="sorters"?(cfg.sorting_enabled?initialLane:"standard"):cfg.nextflow_enabled?initialLane:"standard");
  const lane=pick.startsWith("recipe:")?"custom":pick, recipeId=lane==="custom"?pick.slice(7):null;
  const nfOn=!!cfg?.nextflow_enabled, nfBad=(cfg?.nextflow_problems||[]).join(" ");
  const cpOn=!!cfg?.custom_enabled, cpBad=(cfg?.custom_problems||[]).join(" ");
  const axOn=!!cfg?.axon_enabled, axBad=(cfg?.axon_problems||[]).join(" ");
  const soOn=!!cfg?.sorting_enabled, soBad=(cfg?.sorting_problems||[]).join(" ");
  const sorts=isSorter(lane)||lane==="sorters";
  const [saved,setSaved]=useState([]);
  useEffect(()=>{if(cpOn)api("/api/recipes").then(d=>setSaved(d.recipes||[])).catch(()=>{});},[cpOn]);
  const recipe=saved.find(r=>r.id===recipeId);
  const [busy,setBusy]=useState(false);
  const [browse,setBrowse]=useState(false);
  const [checking,setChecking]=useState(false);

  const [unchecked,setUnchecked]=useState(0);
  const currentFolder=useRef(0);
  const load=useCallback(async path=>{
    const request=++currentFolder.current;
    setEntries(null);setSel({});setUnchecked(0);setAgain(false);
    try{
      const r=await api("/api/browse",{method:"POST",body:JSON.stringify({path,budget:20})});
      if(request!==currentFolder.current)return;
      setDir(r.path);remember("mea-add-dir",r.path);
      setEntries((r.entries||[]).filter(x=>x.is_run));setUnchecked(r.unchecked||0);
    }catch(e){if(request===currentFolder.current){setEntries([]);toast("Could not read that folder",e.message,"error");}}
  },[toast]);
  // Switching pipelines rechecks the dates without browsing the project again.
  useEffect(()=>{
    setInfo({});setAgain(false);
    if(!entries?.length){setChecking(false);return;}
    let cancelled=false;
    setChecking(true);
    if(lane==="custom"&&!recipe){setChecking(false);return;}
    api("/api/queue/inspect",{method:"POST",body:JSON.stringify({folders:entries.map(x=>x.path),lane,recipe_id:recipeId})})
      .then(ins=>{
        if(cancelled)return;
        const rows=ins.folders||[];
        setInfo(Object.fromEntries(rows.map(f=>[f.path,f])));
        setSel(prev=>{const next={...prev};rows.forEach(f=>{if(!f.jobs?.length)delete next[f.path];});return next;});
      })
      .catch(e=>{if(!cancelled)toast("Could not check earlier results",e.message,"error");})
      .finally(()=>{if(!cancelled)setChecking(false);});
    return()=>{cancelled=true;};
  },[entries,lane,recipeId,!!recipe,toast]);
  // Open where this person last looked, else the first watched project.
  const started=useRef(false);
  useEffect(()=>{const at=recall("mea-add-dir")||first;
    if(at&&!started.current){started.current=true;load(at);}},[first,load]);

  // "Analysed" only when every analysis for the date is finished and its
  // results are still there (whoever ran it).
  const done=p=>{const j=info[p]?.jobs||[];return j.length>0&&j.every(x=>x.analysed);};
  const partly=p=>!done(p)&&(info[p]?.jobs||[]).some(x=>x.analysed);
  const busyBy=p=>(info[p]?.jobs||[]).find(x=>x.in_flight);
  const gone=p=>(info[p]?.jobs||[]).some(x=>x.previous&&!x.previous.output_exists);
  const byWhom=p=>[...new Set((info[p]?.jobs||[]).filter(x=>x.analysed&&x.previous.by).map(x=>x.previous.by))].join(", ");
  const prevLines=p=>(info[p]?.jobs||[]).filter(x=>x.analysed).map(x=>{const v=x.previous;
    return `${x.job?jobName(x.job):x.label}: analysed${v.by?` by ${v.by}`:""}${v.finished?` on ${whenStarted(v.finished)}`:""}. Results: ${v.output}`;});
  const chosen=Object.keys(sel).filter(k=>sel[k]);
  const chosenDone=chosen.filter(done).length;
  const eligible=p=>!info[p]||info[p].jobs?.length>0;
  const fresh=(entries||[]).filter(x=>eligible(x.path)&&!done(x.path)&&x.finished!==false);
  const unavailable=lane==="custom"?(!cpOn||!!cpBad||!recipe):lane==="axon"?(!axOn||!!axBad):sorts?(!soOn||!!soBad):lane!=="standard"&&(!nfOn||!!nfBad);

  const go=async()=>{
    if(unavailable||checking||busy)return;
    if(chosenDone&&again&&!(await ask({title:"Analyse again?",ok:"Analyse again",
      body:`${chosenDone} of these dates were already analysed. ${lane==="nextflow"?"Nextflow keeps finished wells.":
        lane==="custom"?"Wells with complete results of this pipeline are kept.":
        lane==="axon"?"Axonal tracking keeps finished wells.":sorts?"Wells that are already sorted are kept.":"This can replace MEA Orchestration results."}\n\n`+
        chosen.filter(done).map(p=>`${prettyDate(p.split("/").pop()).big} ${prettyDate(p.split("/").pop()).year}\n`+
          prevLines(p).map(l=>"  • "+l).join("\n")).join("\n\n")})))return;
    setBusy(true);
    try{
      const r=await api("/api/queue",{method:"POST",body:JSON.stringify({folders:chosen,rerun:again,priority:prio,
        lane,recipe_id:recipeId})});
      const n=new Set(r.queued.map(q=>q.path)).size;
      const sk=r.skipped||[];
      const nf=r.queued.some(q=>q.job==="nextflow"), own=r.queued.some(q=>q.job!=="nextflow");
      toast(`${n} date${n===1?"":"s"} added`+(prio?" as priority":"")+
        " for "+(lane==="custom"?pipelineName("custom",null,recipe):lane==="axon"||sorts?pipelineName(lane).replace(/^S/,"s"):pipelineName(nf?(own?"both":"nextflow"):"standard")),(prio?"They go ahead of every regular date still waiting. ":"They will be analysed in order. ")+"Follow them under Progress."+
        (sk.length?`\n\nNot added:\n`+sk.map(x=>`${x.path.split("/").pop()} ${x.job?jobName(x.job):""} — ${x.reason}`).join("\n"):""));
      setSel({});setPrio(false);onQueued();
    }catch(e){toast("Nothing was added",e.message,"error");}
    finally{setBusy(false);}
  };

  return (<div className="rise">
    <div className="sec-h"><div className="sec-t">Add recordings</div>
      <div className="sec-d">Choose a project and tick the recording dates you want to analyse.</div></div>
    <div className="pipeline-choice">
      {nfOn||cpOn||axOn?<label title={nfBad||"Choose how to analyse the selected dates"}>Pipeline
        <select className="sel" aria-label="Pipeline" value={sorts?"standard":pick} disabled={busy}
          onChange={e=>{if(e.target.value==="build"){goPipelines();return;}setPick(e.target.value);setAgain(false);}}>
          <option value="standard">MEA Orchestration</option>
          {nfOn&&<option value="nextflow" disabled={!!nfBad}>Nextflow</option>}
          {nfOn&&<option value="both" disabled={!!nfBad}>Both pipelines</option>}
          {axOn&&<option value="axon" disabled={!!axBad}>Axonal tracking</option>}
          {cpOn&&<optgroup label="Custom pipelines">
            {saved.map(r=><option key={r.id} value={"recipe:"+r.id} disabled={!!cpBad}>{r.name}</option>)}
            {recipeId&&!recipe&&<option value={pick}>Loading…</option>}
            <option value="build">Build a new pipeline…</option></optgroup>}
        </select></label>:<b>MEA Orchestration</b>}
      <span className="hint">{sorts?"Sort the spikes of Network recordings into neurons. The activity scan is not run.":lane==="standard"?"Network analysis and activity scans follow the lab settings.":
        lane==="nextflow"?"Sort spikes in Network recordings with KiloSort. Allow several hours per well.":
        lane==="custom"?(recipe?`${recipe.summary}. One cluster job per well; results in their own folder.`:""):
        lane==="axon"?"Follow each neuron’s axon in AxonTracking recordings. Allow up to two hours per well.":
        "MEA Orchestration and Nextflow save their results separately. Nextflow needs a Network recording."}</span>
      {nfOn&&nfBad&&lane!=="custom"&&lane!=="axon"&&!sorts&&<span role="status">Nextflow is unavailable. {nfBad}</span>}
      {axOn&&axBad&&<span role="status">Axonal tracking is unavailable. {axBad}</span>}
      {lane==="custom"&&cpBad&&<span role="status">Custom pipelines are unavailable. {cpBad}</span>}
      {soOn&&(lane==="standard"||sorts)&&<div className="sortpick" role="radiogroup" aria-label="Spike sorting">
        <span className="sortpick-l">Spike sorting</span>
        {sortChoices(cfg).map(([k,l,h])=><label key={k} className={"sortopt"+(pick===k?" on":"")}>
          <input type="radio" name="sorter" value={k} checked={pick===k} disabled={busy||(k!=="standard"&&!!soBad)}
            onChange={()=>{setPick(k);setAgain(false);}}/>
          <span><b>{l}</b><small>{h}</small></span></label>)}
        {soBad&&<span role="status">The choice of sorter is unavailable. {soBad}</span>}</div>}
    </div>
    <div className="card" style={{marginBottom:18}}><div className="card-b" style={{display:"flex",gap:12,alignItems:"center",flexWrap:"wrap"}}>
      <Folder s={18}/><div style={{flex:"1 1 220px",minWidth:0}}>
        <div className="hint-s">Looking in</div>
        <div className="mono" style={{wordBreak:"break-all"}}>{dir||"— add a project to watch under Settings, or look somewhere else"}</div></div>
      {watched.length>1&&<select className="sel" aria-label="Watched project" style={{maxWidth:"min(280px,100%)"}}
        value={watched.some(p=>p.path===dir)?dir:""} onChange={e=>e.target.value&&load(e.target.value)}>
        {!watched.some(p=>p.path===dir)&&<option value="">Another folder</option>}
        {watched.map(p=><option key={p.path} value={p.path}>{prettyProject(p.name)}</option>)}</select>}
      <button className="btn sm" onClick={()=>setBrowse(b=>!b)}>{browse?"Close":"Look somewhere else"}</button>
      <button className="btn sm" onClick={()=>load(dir)}>Refresh</button>
      {browse&&<div style={{flexBasis:"100%"}}><Browser initial={dir} onClose={()=>setBrowse(false)} onPick={p=>load(p)}/></div>}
    </div></div>

    {entries===null&&!dir
      ? <div className="empty"><div className="empty-t">Choose a project to see its recording dates.</div></div>
      :entries===null
      ? <div className="tiles">{[0,1,2,3,4,5].map(k=><div key={k} className="skel" style={{height:96}}/>)}</div>
      : entries.length===0
        ? <Callout kind="amber" icon={<Alert s={17}/>}>No recording dates were found in this folder{unchecked?
            ` (${unchecked} folder${unchecked===1?" was":"s were"} too big to check)`:""}. Choose the folder that
            <b> contains</b> the date folders (like <span className="mono">260818</span>).</Callout>
        : <>
            <div style={{display:"flex",gap:8,marginBottom:12,flexWrap:"wrap"}}>
              {checking&&<span className="hint" style={{display:"flex",gap:8,alignItems:"center"}}>
                <span className="spin"/> Checking which dates were already analysed…</span>}
              {unchecked>0&&<span className="hint">{unchecked} folder{unchecked===1?" was":"s were"} too big to check and {unchecked===1?"is":"are"} not shown.</span>}
              <button className="btn sm" disabled={checking||!fresh.length}
                      onClick={()=>setSel(Object.fromEntries(fresh.map(x=>[x.path,true])))}>Select all new ({fresh.length})</button>
              {chosen.length>0&&<button className="btn ghost sm" onClick={()=>setSel({})}>Clear selection</button>}
            </div>
            <div className="tiles">
              {entries.map((x,k)=>{
                const dt=prettyDate(x.name), on=!!sel[x.path], dn=done(x.path), fl=busyBy(x.path)?.in_flight;
                const jobs=(info[x.path]?.jobs||[]).map(j=>j.job?jobName(j.job):j.label).join(" + ");
                const who=dn?byWhom(x.path):"";
                return (
                  <label key={x.path} className="tile" data-on={on} data-done={dn} style={{"--i":k}}>
                    <input type="checkbox" checked={on} disabled={!eligible(x.path)} onChange={()=>setSel(v=>({...v,[x.path]:!v[x.path]}))}/>
                    {fl?<span className="t-tag copy">{fl.status==="running"?"analysing":"in queue"}</span>
                      :dn?<span className="t-tag done">analysed</span>:partly(x.path)?<span className="t-tag copy">partly done</span>
                      :x.finished===false?<span className="t-tag copy">copying</span>:null}
                    <div className="t-date">{dt.big}</div>
                    <div className="t-code">{dt.year} · {x.name}</div>
                    <div className="t-what">{jobs||(lane!=="standard"&&info[x.path]?`No ${lane==="axon"?"AxonTracking":"Network"} recording`:info[x.path]?.note)||" "}</div>
                    {fl&&fl.by&&<div className="t-who">started by {fl.by}</div>}
                    {!fl&&who&&<div className="t-who">by {who}</div>}
                    {!fl&&!dn&&gone(x.path)&&<div className="t-who">earlier results were deleted</div>}
                    <span className="t-tick">{on&&<Check s={13} w={3}/>}</span>
                  </label>);})}
            </div>
          </>}

    {chosen.length>0&&<div className="sticky">
      <div style={{flex:1,minWidth:200}}>
        <b>{chosen.length} date{chosen.length===1?"":"s"} selected</b>
        {chosenDone>0&&<div className="dup">
          <div className="dup-t"><Info s={14}/> {chosenDone===1?"This date was":`${chosenDone} of these dates were`} already analysed — the results exist:</div>
          {chosen.filter(done).map(p=><div key={p} className="dup-i">
            <b>{prettyDate(p.split("/").pop()).big} {prettyDate(p.split("/").pop()).year}</b>
            {prevLines(p).map((l,i)=><div key={i} className="mono-s">{l}</div>)}</div>)}
          <label style={{display:"flex",gap:8,alignItems:"center",marginTop:6,fontSize:13,cursor:"pointer"}}>
            <input type="checkbox" checked={again} onChange={e=>setAgain(e.target.checked)}/>
            {lane==="nextflow"||lane==="custom"||lane==="axon"||sorts?"Check for missing wells again. Finished wells are kept.":"Run MEA Orchestration again for completed dates"}</label></div>}
      </div>
      <b>{pipelineName(lane,null,recipe)}</b>
      <label className="prio-pick" title="Priority dates are analysed before every regular date still waiting. Nothing already running is stopped.">
        <input type="checkbox" checked={prio} onChange={e=>setPrio(e.target.checked)}/> Priority — before the dates already waiting</label>
      <button className="btn lite" disabled={busy||checking||unavailable||chosen.some(p=>!eligible(p))} onClick={go}>
        {busy?<span className="spin"/>:<Play s={12}/>} Analyse {chosen.length} date{chosen.length===1?"":"s"}</button>
    </div>}
  </div>);
}

/* ── Pipelines tab: custom pipelines from both pipelines' steps ───────── */
const PIPE={standard:"MEA Orchestration",nextflow:"Nextflow"};
// One chip per step, coloured by the pipeline that does it.
function StepChain({steps,catalog}){
  return <div className="chain" role="list">{(catalog||[]).map(s=>{
    const o=s.options.find(x=>x.id===steps?.[s.key]);
    return <span key={s.key} role="listitem" className={"link "+(o?.pipeline||"skip")} title={`${s.title}: ${o?o.label:"?"}`}>
      <span className="link-k">{s.title}</span><span className="link-v">{o?.pipeline?PIPE[o.pipeline]:"Skipped"}</span></span>;})}</div>;
}
function StepSetting({spec,value,onChange}){
  const v=value===undefined?spec.default:value, id="st-"+spec.key;
  if(spec.type==="bool")return <Switch id={id} checked={!!v} onChange={onChange} label={spec.label} hint={spec.hint}/>;
  return <div className="f"><label className="f-l" htmlFor={id}>{spec.label}</label>
    {spec.type==="choice"
      ?<select id={id} className="sel" value={v??""} onChange={e=>onChange(e.target.value)}>
        {spec.choices.map(([k,l])=><option key={k} value={k}>{l}{k===spec.default?" (default)":""}</option>)}</select>
      :<input id={id} className="inp tnum" type="number" min={spec.min} max={spec.max} step="1000"
              placeholder={spec.default==null?"Automatic":String(spec.default)} value={v??""}
              onChange={e=>onChange(e.target.value===""?(spec.default==null?null:""):Number(e.target.value))}/>}
    {spec.hint&&<span className="hint-s">{spec.hint}</span>}</div>;
}
const IMPORT_WORD={prepared:"cleaned recording",sorted:"sorting",analyzed:"tidied units",reported:"reports"};
const NEXTFLOW_MADE=["nwb","prepared","sorted","analyzed","reported"];
// The plan's phases in order: who runs which steps, and what Nextflow takes over.
const planLine=p=>!p?"":[p.convert&&"Nextflow converts each well to NWB",
  ...(p.phases||[]).map(ph=>ph.do==="nextflow"?`Nextflow runs ${p.all_stages?"every stage":ph.stages.join(", ")}`
    :ph.do==="import"?`Nextflow takes MEA Orchestration’s ${ph.kinds.map(k=>IMPORT_WORD[k]).join(", ")}`
    :Object.keys(ph.steps).join()==="prepare"?"MEA Orchestration reads each well"
    :`MEA Orchestration runs ${Object.keys(ph.steps).join(", ")}`+(NEXTFLOW_MADE.includes(ph.from)?" on what Nextflow handed over":""))
  ].filter(Boolean).join(", then ")+".";
function PipelineBuilder({start,catalog,defaults,toast,onSaved,onCancel}){
  const [name,setName]=useState(start?.name||"");
  const [steps,setSteps]=useState(()=>({...defaults,...(start?.steps||{})}));
  const [settings,setSettings]=useState(()=>start?.settings||{});
  const [check,setCheck]=useState(null);
  const [busy,setBusy]=useState(false);
  useEffect(()=>{let gone=false;
    api("/api/recipes/check",{method:"POST",body:JSON.stringify({steps})})
      .then(r=>{if(!gone)setCheck(r);}).catch(e=>{if(!gone)toast("Could not check the pipeline",e.message,"error");});
    return()=>{gone=true;};},[steps,toast]);
  const rows=check?.steps||catalog;
  const ok=!!check&&!check.problems.length&&!!name.trim();
  const setVal=(block,k,v)=>setSettings(s=>({...s,[block]:{...(s[block]||{}),[k]:v}}));
  const save=async()=>{setBusy(true);
    try{const r=await api(start?.id?`/api/recipes/${start.id}`:"/api/recipes",
        {method:start?.id?"PUT":"POST",body:JSON.stringify({name,steps,settings})});
      toast("Pipeline saved",`${r.recipe.name}: ${r.recipe.summary}`);onSaved(r.recipe);}
    catch(e){toast("Not saved",e.message,"error");}finally{setBusy(false);}};
  return <div className="card"><div className="card-b">
    <div className="f" style={{maxWidth:420}}><label className="f-l" htmlFor="pl-name">Name</label>
      <input id="pl-name" className="inp" value={name} maxLength={60} placeholder="e.g. Nextflow sorting, standard bursts"
             onChange={e=>setName(e.target.value)}/></div>
    <ol className="steps">{rows.map((s,i)=>{
      const chosen=s.options.find(o=>o.id===steps[s.key]);
      const block=`${s.key}.${steps[s.key]}`;
      const blocked=s.options.filter(o=>!o.ok&&o.why&&!o.why.startsWith("Change "));
      return <li key={s.key} className="step" data-ok={s.ok}>
        <div className="step-h"><span className="step-n">{i+1}</span><span className="step-t">{s.title}</span></div>
        <div className="seg" role="radiogroup" aria-label={s.title}>
          {s.options.map(o=><button key={o.id} type="button" role="radio" aria-checked={steps[s.key]===o.id}
              className={"seg-o "+(o.pipeline||"skip")} disabled={!o.ok&&steps[s.key]!==o.id}
              title={o.ok?o.about:o.why} onClick={()=>setSteps(x=>({...x,[s.key]:o.id}))}>
            <span className="seg-p">{o.pipeline?PIPE[o.pipeline]:"Skip"}</span>
            <span className="seg-l">{o.label}{o.gpu?" · GPU":""}</span></button>)}
        </div>
        {chosen&&(s.ok?<div className="hint-s">{chosen.about}</div>:<div className="step-why" role="alert">{s.why}</div>)}
        {s.ok&&blocked.length>0&&<div className="hint-s step-not">{blocked.map(o=>`${o.label}: ${o.why}`).join(" ")}</div>}
        {s.ok&&chosen?.settings?.length>0&&<details className="adv step-adv">
          <summary><span className="chev"><Chev s={13}/></span>Advanced settings</summary>
          <div className="row2" style={{marginTop:8}}>{chosen.settings.map(sp=>
            <StepSetting key={sp.key} spec={sp} value={settings[block]?.[sp.key]} onChange={v=>setVal(block,sp.key,v)}/>)}</div>
        </details>}
      </li>;})}</ol>
    {check&&(check.problems.length?<Callout kind="amber" icon={<Alert s={17}/>}>This pipeline cannot run yet. {check.problems[0]}</Callout>
      :<Callout kind="green" icon={<Check s={17}/>}>{planLine(check.plan)} One cluster job per well on labtower1 or labtower2
        {check.plan.gpu?", with its graphics card":""}. Results go to their own folder, never into MEA Orchestration’s or Nextflow’s.</Callout>)}
    {start?.id&&<p className="hint-s">Dates already added keep the steps they were added with; results of the earlier version stay in their own folder.</p>}
    <div style={{display:"flex",gap:10,marginTop:14,flexWrap:"wrap"}}>
      <button className="btn ink" disabled={!ok||busy} onClick={save}>{busy?<span className="spin"/>:<Check s={14}/>} Save pipeline</button>
      <button className="btn ghost" onClick={onCancel}>Cancel</button>
      {!name.trim()&&<span className="hint" style={{alignSelf:"center"}}>Give it a name to save it.</span>}
    </div>
  </div></div>;
}
function Pipelines({cfg,toast,ask,goAdd}){
  const [data,setData]=useState(null);
  const [edit,setEdit]=useState(null);       // null: the list; {}: a new pipeline; a recipe: changing it
  const load=useCallback(()=>api("/api/recipes").then(setData)
    .catch(e=>toast("Could not load the pipelines",e.message,"error")),[toast]);
  useEffect(()=>{load();},[load]);
  const remove=async r=>{
    if(!(await ask({title:`Remove “${r.name}”?`,danger:true,ok:"Remove",
      body:"It is taken off the list. Results it already made stay where they are, and dates already added with it carry on."})))return;
    try{await api(`/api/recipes/${r.id}`,{method:"DELETE"});toast("Pipeline removed",r.name);load();}
    catch(e){toast("Not removed",e.message,"error");}};
  const off=!cfg.custom_enabled, bad=(cfg.custom_problems||[]).join(" ");
  return <div className="rise">
    <div className="sec-h"><div className="sec-t">Pipelines</div>
      <div className="sec-d">Build a pipeline from MEA Orchestration’s and Nextflow’s steps, save it, and pick it under Add recordings.</div></div>
    {off?<div style={{marginBottom:14}}><Callout kind="amber" icon={<Alert s={17}/>}>Custom pipelines are switched off. Turn them on under Settings → Where analyses run.</Callout></div>
      :bad&&<div style={{marginBottom:14}}><Callout kind="amber" icon={<Alert s={17}/>}>{bad}</Callout></div>}
    {!data?<div className="skel" style={{height:180}}/>
      :edit?<PipelineBuilder start={edit} catalog={data.steps} defaults={data.default_steps} toast={toast}
                             onSaved={()=>{setEdit(null);load();}} onCancel={()=>setEdit(null)}/>
      :<>
        <button className="btn ink" style={{marginBottom:14}} onClick={()=>setEdit({})}>New pipeline</button>
        {!data.import_ready&&<p className="hint-s" style={{marginTop:0}}>For now Nextflow’s steps come first and MEA Orchestration’s after them:
          Nextflow cannot take MEA Orchestration’s results until the Nextflow pipeline has an import step.</p>}
        {data.recipes.length===0?<div className="empty"><div className="empty-t">No pipelines saved yet.</div>
            <div className="empty-d">Start one with New pipeline.</div></div>
          :<div className="pipes">{data.recipes.map(r=><div key={r.id} className="card"><div className="card-b">
            <div className="pipes-h"><b>{r.name}</b>
              <span className="hint-s">by {r.updated_by||r.created_by||"someone"} · {whenStarted(r.updated_at)}</span></div>
            <StepChain steps={r.steps} catalog={data.steps}/>
            <div className="hint-s" style={{margin:"8px 0 12px"}}>Results folder <span className="mono">{r.folder}</span></div>
            <div className="acts" style={{justifyContent:"flex-start"}}>
              <button className="btn sm ink" disabled={off} onClick={()=>goAdd("recipe:"+r.id)}><Play s={11}/> Use for dates</button>
              <button className="btn sm" onClick={()=>setEdit(r)}>Change</button>
              <button className="btn sm" onClick={()=>setEdit({name:`${r.name} (copy)`,steps:r.steps,settings:r.settings})}>Copy</button>
              <button className="btn sm ghost" onClick={()=>remove(r)}>Remove</button>
            </div></div></div>)}</div>}
      </>}
  </div>;
}

/* ── Reports tab ────────────────────────────────────────────────────── */
// The first-look report covers the whole project; it is rebuilt after each export.
function FirstLookLine({r,enabled,onBuild}){
  const st=r?.state, busy=st==="queued"||st==="running";
  const what=!r?"Not built yet. It is built after the next export.":
    st==="running"?`Building, started ${ago(r.started)}`:
    st==="queued"?"Waiting in line":
    st==="done"?`Built ${ago(r.finished)}${r.seconds!=null?` in ${dur(r.seconds)}`:""}`:
    st==="off"?"Not built: first-look reports were switched off":
    (r.error||"Not built");
  return (<div className="line">
    <div><div className="d-big name">First look</div><div className="d-code">whole project · every date</div></div>
    <div className="hint" style={st==="failed"?{color:"var(--red)"}:null}>{busy&&<span className="spin"/>} {what}</div>
    <div className="acts">
      {r?.url&&<a className="btn tint sm" target="_blank" rel="noopener" href={r.url}><Layers s={14}/> Open first look <ArrowUR s={12}/></a>}
      {enabled&&<button className="btn sm" disabled={busy} onClick={onBuild}><Play s={11}/> {st==="done"?"Rebuild":"Build now"}</button>}
    </div></div>);
}

function AiReport({cfg,reports,toast}){
  const [text,setText]=useState(cfg.ai_requirements||"");
  const [saved,setSaved]=useState(cfg.ai_requirements||"");
  const [auto,setAuto]=useState(cfg.auto_handoff!==false);
  const [busy,setBusy]=useState(false);
  const [last,setLast]=useState(null);
  const building=last?.state==="running";
  // Reports are made in the background (about a minute per date): follow along.
  useEffect(()=>{
    let t=null,stop=false;
    const poll=()=>api("/api/handoff").then(d=>{if(stop)return;
      if(d?.state&&d.state!=="idle")setLast(d);
      if(d?.state==="running")t=setTimeout(poll,2500);}).catch(()=>{});
    poll();return()=>{stop=true;clearTimeout(t);};
  },[busy]);
  const [fl,setFl]=useState(null);
  const [flForm,setFlForm]=useState(null);
  const loadFl=()=>api("/api/first-look").then(d=>{setFl(d);
    setFlForm(f=>f||{enabled:d.enabled,dir:d.dir,config:d.config,python:d.python});return d;}).catch(()=>null);
  useEffect(()=>{
    let t=null,stop=false;
    const poll=()=>loadFl().then(d=>{if(stop)return;
      const busy=(d?.projects||[]).some(x=>x.state==="queued"||x.state==="running");
      t=setTimeout(poll,busy?4000:30000);});
    poll();return()=>{stop=true;clearTimeout(t);};
  },[]);
  const flBy={};(fl?.projects||[]).forEach(x=>{flBy[x.project]=x;});
  const buildFl=async p=>{
    try{await api("/api/first-look/run",{method:"POST",body:JSON.stringify({project:p})});loadFl();
        toast("First-look report",`${prettyProject(p)||p} is in line. It takes about 10 minutes.`);}
    catch(e){toast("Could not start it",e.message,"error");}
  };
  const saveFl=async()=>{
    try{const d=await api("/api/first-look/settings",{method:"POST",body:JSON.stringify(flForm)});setFl(d);
        toast("Saved",d.enabled?"The first-look report is built after each export.":"First-look reports are off.");}
    catch(e){toast("Not saved",e.message,"error");}
  };
  const save=async(a=auto)=>{
    try{await api("/api/requirements",{method:"POST",body:JSON.stringify({text,auto_handoff:a})});
        setSaved(text);toast("Saved","Every new report will follow these instructions.");return true;}
    catch(e){toast("Not saved",e.message,"error");return false;}
  };
  const prepare=async()=>{
    setBusy(true);
    try{if(text!==saved&&!(await save()))return;
        await api("/api/handoff",{method:"POST",body:JSON.stringify({folders:[]})});}
    catch(e){toast("Could not make the report",e.message,"error");}
    finally{setBusy(false);}
  };
  const list=Object.values(reports);
  const byP={};list.forEach(r=>{(byP[r.project]=byP[r.project]||[]).push(r);});
  return (<div className="rise">
    <div className="sec">
      <div className="sec-h"><div className="sec-t">Finished reports</div>
        <div className="sec-d">MEA Orchestration reports open in a new tab. Find Nextflow results under Progress → Details.</div></div>
      {list.length===0
        ? <div className="card"><div className="empty"><div className="empty-t">No reports yet</div>
            <div className="empty-d">{auto?"A report is made automatically when analysed dates finish. You can also make them below.":
              "Switch on automatic reports below, or press “Make reports” to make them now."}</div></div></div>
        : Object.entries(byP).map(([p,rs])=>(
          <div className="ledger" key={p} style={{marginBottom:16}}>
            <div className="proj"><span className="proj-n">{prettyProject(p)||"Reports"}</span><span className="proj-c">{rs.length} report{rs.length===1?"":"s"}</span></div>
            {rs.map((r,k)=>{const dt=prettyDate(r.label);return(
              <div className="line rise" key={r.path} style={{"--i":k}}>
                <div><div className={"d-big"+(dt.year?"":" name")}>{dt.big}</div>{dt.year&&<div className="d-code">{dt.year} · {r.label}</div>}</div>
                <div className="hint">Written {ago(r.built)}</div>
                <div className="acts"><a className="btn ink sm" target="_blank" rel="noopener"
                  href={`/api/reports/view?path=${encodeURIComponent(r.path)}`}><Ext s={14}/> Open report</a></div>
              </div>);})}
            {(fl?.enabled||flBy[p])&&<FirstLookLine r={flBy[p]} enabled={fl?.enabled} onBuild={()=>buildFl(p)}/>}
          </div>))}
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">What reports should cover</div>
        <div className="sec-d">Write it the way you would brief a colleague. Applies to every new report.</div></div>
      <div className="card"><div className="card-b">
        <textarea className="inp" rows={8} value={text} onChange={e=>setText(e.target.value)}
          placeholder={"For example:\n• Compare burst rate between the two lines at each age\n• Leave out wells that failed quality control\n• One figure per measurement"}/>
        <div style={{display:"flex",gap:10,marginTop:12,flexWrap:"wrap",alignItems:"center"}}>
          <button className="btn ink" disabled={text===saved} onClick={()=>save()}>{text===saved?"Saved":"Save instructions"}</button>
          <span className="hint-s">Anything you leave out follows the lab’s standard report.</span>
        </div>
        <details className="adv">
          <summary><span className="chev"><Chev s={14}/></span>Making reports</summary>
          <Switch id="ai-auto" checked={auto} onChange={v=>{setAuto(v);save(v);}}
                  label="Make the report automatically when dates finish"
                  hint="Builds the lab's standard report for each finished date — Network analysis, Activity scan, or both, whichever was run — and lists it above."/>
          <div className="hint" style={{margin:"6px 0 12px"}}>Every report folder also holds a short note for Claude. To have Claude
            add what your instructions above ask for and explain the results, run the command shown when a report is ready.</div>
          <button className="btn" disabled={busy||building} onClick={prepare}>{busy||building?<span className="spin"/>:<Doc s={14}/>} Make reports for every finished date</button>
          {building&&<div className="hint" style={{marginTop:10}}>Making the report{last.projects?.length>1?"s":""}… about a minute per date. You can leave this page.</div>}
          {last?.state==="done"&&last.prompt&&<div style={{marginTop:12}}>
            <Callout kind="green" icon={<Check s={17}/>}>Report ready — {last.network_wells} wells, {last.activity_runs} scans
              {last.packages?.length>1?` in ${last.packages.length} projects`:""}. It is listed above.
              For Claude, in a terminal on the analysis computer, run:</Callout>
            <div style={{marginTop:8}}><Code text={last.instruction}/></div>
            {last.errors?.length>0&&<div style={{marginTop:8}}><Callout kind="amber" icon={<Alert s={17}/>}>{last.errors.join(" · ")}</Callout></div>}</div>}
          {last?.state==="error"&&<div style={{marginTop:12}}><Callout kind="red" icon={<Alert s={17}/>}>{last.error}</Callout></div>}
          {flForm&&<div style={{marginTop:18,paddingTop:14,borderTop:"1px solid var(--line)"}}>
            <Switch id="fl-on" checked={!!flForm.enabled} onChange={v=>setFlForm({...flForm,enabled:v})}
                    label="Build the first-look report after each export"
                    hint="The lab’s report for a whole project (MEA_Bench_Reports), built on this computer one project at a time, about 10 minutes each. It reads the exports and the raw data, and writes only to its own reports folder."/>
            {[["dir","MEA_Bench_Reports folder (holds run.sh)","/mnt/Vol20tb1/user_workspaces/hitesh/MEA_Bench_Reports"],
              ["config","Its configuration file","/mnt/Vol20tb1/user_workspaces/hitesh/MEA_Bench_Reports/tower.env"],
              ["python","Its Python (REPORT_PYTHON)","/mnt/Vol20tb1/user_workspaces/hitesh/mea-report-venv/bin/python"]].map(([k,l,ph])=>(
              <div className="f" key={k}><label className="f-l" htmlFor={"fl-"+k}>{l}</label>
                <input id={"fl-"+k} className="inp mono" value={flForm[k]||""} placeholder={ph}
                       onChange={e=>setFlForm({...flForm,[k]:e.target.value})}/></div>))}
            <button className="btn" onClick={saveFl}>Save first-look settings</button>
            {fl?.reports_root&&<div className="hint" style={{marginTop:8}}>Reports are written to <span className="mono">{fl.reports_root}</span>.</div>}
            {fl?.enabled&&fl.problems?.length>0&&<div style={{marginTop:8}}><Callout kind="amber" icon={<Alert s={17}/>}>{fl.problems.join(" ")}</Callout></div>}
          </div>}
        </details>
      </div></div>
    </div>
  </div>);
}

/* ── Watched projects ─────────────────────────────────────────────────── */
// A project's dates by what is happening to them.
const projCounts=c=>{c=c||{};const n=(...k)=>k.reduce((a,x)=>a+(c[x]||0),0);
  return {wait:n("waiting","interrupted","held","preempted","detected"),line:n("dispatched","queued"),
          run:n("running"),done:n("done"),bad:n("failed")};};

function ProjectRow({p,watching,user,acts,busy,onPause,onRemove}){
  const c=projCounts(p.counts);
  const st=p.exists===false?["Folder missing","bad"]:p.paused?["Paused","wait"]:watching?["Watching","ok"]:["Not watching yet","queue"];
  return (
    <div className="wp" data-paused={!!p.paused}>
      <div style={{minWidth:0}}>
        <div className="wp-n"><span className="proj-n">{prettyProject(p.name)}</span><span className={"stamp "+st[1]}>{st[0]}</span></div>
        <div className="mono hint-s wp-p">{p.path}</div>
        <div className="hint-s">{p.added_by?`added by ${p.added_by}${p.added_by_email===user?.email?" (you)":""}${p.added_at?` · ${whenStarted(p.added_at)}`:""}`
          :"added before projects were listed by person"}
          {p.last_checked&&!p.paused?` · checked ${ago(p.last_checked)}`:""}</div>
        <div className="wp-c">
          <span>{p.dates_found==null?(p.paused?"":"listing its dates…"):<><b>{p.dates_found}</b> date{p.dates_found===1?"":"s"} found</>}</span>
          {c.wait>0&&<span><b>{c.wait}</b> waiting</span>}
          {c.line>0&&<span><b>{c.line}</b> in line</span>}
          {c.run>0&&<span><b>{c.run}</b> analysing</span>}
          {c.done>0&&<span><b>{c.done}</b> done</span>}
          {c.bad>0&&<span style={{color:"var(--red)"}}><b>{c.bad}</b> need{c.bad===1?"s":""} attention</span>}
        </div>
      </div>
      {acts&&<div className="acts">
        {p.paused
          ? <button className="btn sm" disabled={busy} onClick={()=>onPause(p,false)}><Play s={11}/> Resume</button>
          : <button className="btn sm" disabled={busy} onClick={()=>onPause(p,true)}><Pause s={14}/> Pause</button>}
        <button className="btn ghost sm" disabled={busy} onClick={()=>onRemove(p)}><X s={13}/> Remove</button>
      </div>}
    </div>);
}

function WatchedProjects({projects,user,toast,ask,onChange,watching}){
  const [path,setPathNow]=useState(()=>recall("mea-watch-path"));
  const setPath=v=>{setPathNow(v);remember("mea-watch-path",v);};
  const [br,setBr]=useState(false);
  const [chk,setChk]=useState(null);
  const [busy,setBusy]=useState(false);
  const list=projects||[];
  const check=async p=>{p=(p??path).trim();if(!p)return;setPath(p);setBusy(true);
    try{const r=await api("/api/projects/check",{method:"POST",body:JSON.stringify({path:p})});
        if(r.path&&r.path!==p)setPath(r.path);   // the server completed a partly typed path
        setChk(r);}
    catch(e){setChk({ok:false,say:e.message,suggestions:[],problems:[]});}
    finally{setBusy(false);}};
  const add=async p=>{setBusy(true);
    try{await api("/api/projects/add",{method:"POST",body:JSON.stringify({path:p})});
      toast(`Watching ${prettyProject(p.replace(/\/+$/,"").split("/").pop())}`,
        watching?"Its new dates join the queue once they finish copying.":"Press “Watch for new” at the top to start watching.");
      setPath("");setChk(null);setBr(false);onChange();}
    catch(e){toast("Not added",e.message,"error");}
    finally{setBusy(false);}};
  // Someone else's project: say whose it is before changing it.
  const whose=p=>p.added_by&&p.added_by_email!==user?.email?`${p.added_by} added this project. `:"";
  const pause=async(p,v)=>{
    if(v&&!(await ask({title:`Pause ${prettyProject(p.name)}?`,ok:"Pause watching it",
      body:whose(p)+"New dates in it will not be picked up until it is resumed. Dates already in line or "+
        "analysing carry on, and finished results are not touched."})))return;
    setBusy(true);
    try{await api("/api/projects/pause",{method:"POST",body:JSON.stringify({path:p.path,paused:v})});
      toast(v?"Paused":"Watching again",prettyProject(p.name));onChange();}
    catch(e){toast("That didn’t work",e.message,"error");}
    finally{setBusy(false);}};
  const remove=async p=>{
    if(!(await ask({title:`Stop watching ${prettyProject(p.name)}?`,danger:!!whose(p),ok:"Remove from the list",
      body:whose(p)+"It is taken off the list and its new dates are no longer picked up. Nothing is deleted: "+
        "its recordings, results and history stay as they are, and it can be added again. "+
        "Dates already in line or analysing carry on."})))return;
    setBusy(true);
    try{await api("/api/projects/remove",{method:"POST",body:JSON.stringify({path:p.path})});
      toast("Removed from the list",prettyProject(p.name));onChange();}
    catch(e){toast("That didn’t work",e.message,"error");}
    finally{setBusy(false);}};
  const name=s=>prettyProject((s||"").replace(/\/+$/,"").split("/").pop());
  return (
    <div className="sec">
      <div className="sec-h"><div className="sec-t">Watched projects</div>
        <div className="sec-d">New dates in these folders are analysed automatically, one at a time, in the order they finish copying.
          Anyone can add a project; each date is credited to whoever added its project.</div></div>
      <div className="ledger" style={{marginBottom:12}}>
        {list.length===0
          ?<div className="empty"><div className="empty-t">No projects are being watched</div>
            <div className="empty-d">Add the project folder that holds the recording dates, below.</div></div>
          :list.map(p=><ProjectRow key={p.path} p={p} watching={watching} user={user} acts busy={busy} onPause={pause} onRemove={remove}/>)}
      </div>
      <div className="card"><div className="card-b">
        <div className="f" style={{marginBottom:0}}><label className="f-l" htmlFor="wp-in">Watch another project</label>
          <div className="f-row">
            <input id="wp-in" className="inp mono" placeholder="/mnt/…/BenShalomLab/<project>/<project>" value={path}
                   onChange={e=>{setPath(e.target.value);setChk(null);}} onKeyDown={e=>e.key==="Enter"&&check()}/>
            <button className="btn" onClick={()=>setBr(b=>!b)}><Folder s={15}/> Choose</button>
            <button className="btn ink" disabled={busy||!path.trim()} onClick={()=>check()}>{busy?<span className="spin"/>:null} Check</button></div>
          <span className="hint-s">The project folder whose folders are the recording dates (like 260929). It is only ever read, never changed.</span>
          {br&&<Browser initial={path} onClose={()=>setBr(false)} onPick={p=>check(p)}/>}
        </div>
        {chk&&<div style={{marginTop:14}}>
          <Callout kind={chk.ok?(chk.kind==="other"?"amber":"green"):"amber"} icon={chk.ok?<Check s={17}/>:<Alert s={17}/>}>
            {chk.say}{(chk.problems||[]).map((x,i)=><div key={i} style={{marginTop:4}}>{x}</div>)}</Callout>
          {chk.ok&&<div style={{marginTop:10}}><button className="btn ink" disabled={busy} onClick={()=>add(chk.path)}>
            <Play s={12}/> Watch {name(chk.path)}</button></div>}
          {!chk.ok&&(chk.suggestions||[]).length>0&&<div className="sugg">
            {chk.suggestions.map(s=><div key={s} className="sugg-i">
              <div style={{minWidth:0}}><b>{name(s)}</b><div className="mono-s">{s}</div></div>
              <div style={{display:"flex",gap:8}}>
                {list.some(p=>p.path===s)?<span className="hint-s">already watched</span>
                  :<button className="btn sm ink" disabled={busy} onClick={()=>add(s)}><Play s={11}/> Watch this one</button>}</div>
            </div>)}</div>}
        </div>}
      </div></div>
    </div>);
}

/* ── Where analyses run: this computer or the lab's Slurm cluster ───── */
// The lab's three computers as set up on 2026-11-13 (each one's own paths).
const LAB_NODES=[
  {node:"benshalom-labtower1",python:"/mnt/Vol20tb1/user_workspaces/hitesh/MEA-Analysis/.venv/bin/python3",
   mea_repo:"/mnt/Vol20tb1/user_workspaces/hitesh/MEA-Analysis",nas:"/mnt/benshalom-nas"},
  {node:"benshalom-labtower2",python:"/mnt/Vol20tb1/hitesh/MEA-Analysis/.venv/bin/python3",
   mea_repo:"/mnt/Vol20tb1/hitesh/MEA-Analysis",nas:"/mnt/benshalom-nas"},
  {node:"BenShalomLabServer",python:"/mnt/harddrive-2/mea-bench/MEA-Analysis/.venv/bin/python3",
   mea_repo:"/mnt/harddrive-2/mea-bench/MEA-Analysis",nas:"/mnt/ben-shalom_nas"},
];

function ClusterSettings({cfg,setT,shared,toast,sorting}){
  const [chk,setChk]=useState(null);
  const on=cfg.executor==="slurm";
  const nodes=cfg.slurm_nodes||[];
  const setNode=(i,k,v)=>setT("slurm_nodes",nodes.map((n,j)=>j===i?{...n,[k]:v}:n));
  const check=async()=>{setChk({checking:true});
    try{setChk(await api("/api/cluster/check",{method:"POST",body:JSON.stringify({slurm_nodes:nodes,slurm_nas_here:cfg.slurm_nas_here||""})}));}
    catch(e){setChk({ok:false,server:[{what:"Check",ok:false,say:e.message}],nodes:[]});}};
  const num=(k,label,hint,min,max,step=1)=><div className="f"><label className="f-l" htmlFor={"cl-"+k}>{label}</label>
    <input id={"cl-"+k} className="inp tnum" type="number" min={min} max={max} step={step} value={cfg[k]??""} disabled={shared&&k==="slurm_max_jobs"}
           onChange={e=>setT(k,e.target.value===""?"":Number(e.target.value))}/>{hint&&<span className="hint-s">{hint}</span>}</div>;
  const Steps=({steps})=><ul className="hsteps">{steps.map((x,i)=>
    <li key={i} className={x.ok?"ok":"bad"}><span className="hs-i">{x.ok?<Check s={15}/>:<Alert s={15}/>}</span>
      <div><b>{x.what}</b>{x.say?` — ${x.say}`:""}</div></li>)}</ul>;
  return (
    <div className="sec">
      <div className="sec-h"><div className="sec-t">Where analyses run</div>
        <div className="sec-d">Network analyses can run on this computer, or on the lab’s cluster: the three lab computers share one
          queue, and each date runs on whichever is free. Activity scans always run here.</div></div>
      <div className="card"><div className="card-b">
        <div className="seg" role="radiogroup" aria-label="Where analyses run" style={{marginBottom:on?14:0}}>
          {[["local","This computer"],["slurm","The lab cluster"]].map(([v,l])=>
            <label key={v} className={"seg-o"+((cfg.executor||"local")===v?" on":"")}>
              <input type="radio" name="executor" value={v} checked={(cfg.executor||"local")===v} disabled={shared||(v==="slurm"&&!cfg.cluster_ready&&!on)}
                     onChange={()=>setT("executor",v)}/>{l}</label>)}
        </div>
        {!cfg.cluster_ready&&!on&&<div className="hint-s" style={{marginTop:8}}>The cluster client ({cfg.slurm_client}) is not installed on this computer.</div>}
        {on&&<>
          <div className="hint-s" style={{marginBottom:12}}>Each date’s recordings are copied to the fast disk of the computer that runs it,
            analysed there, and the results copied back to the results folder above. Nothing is written to the NAS.</div>
          <div className="f"><span className="f-l">The cluster’s computers</span>
            <span className="hint-s">Each one’s own paths: the analysis Python, the MEA-Analysis folder and where the NAS is mounted on it.</span></div>
          <div className="ledger" style={{marginBottom:10}}>
            {nodes.length===0&&<div className="empty"><div className="empty-t">No computers listed</div></div>}
            {nodes.map((n,i)=><div key={i} className="cl-node">
              <input aria-label="Computer" className="inp mono" placeholder="computer name" value={n.node||""} onChange={e=>setNode(i,"node",e.target.value)}/>
              <input aria-label="Analysis Python" className="inp mono" placeholder="…/MEA-Analysis/.venv/bin/python3" value={n.python||""} onChange={e=>setNode(i,"python",e.target.value)}/>
              <input aria-label="MEA-Analysis folder" className="inp mono" placeholder="…/MEA-Analysis" value={n.mea_repo||""} onChange={e=>setNode(i,"mea_repo",e.target.value)}/>
              <input aria-label="NAS on it" className="inp mono" placeholder="/mnt/benshalom-nas" value={n.nas||""} onChange={e=>setNode(i,"nas",e.target.value)}/>
              <button className="btn ghost sm" aria-label={`Remove ${n.node||"computer"}`} onClick={()=>setT("slurm_nodes",nodes.filter((_,j)=>j!==i))}><X s={13}/></button>
            </div>)}
          </div>
          <div style={{display:"flex",gap:8,flexWrap:"wrap",marginBottom:16}}>
            <button className="btn sm" onClick={()=>setT("slurm_nodes",[...nodes,{node:"",python:"",mea_repo:"",nas:""}])}>Add a computer</button>
            {nodes.length===0&&<button className="btn sm" onClick={()=>setT("slurm_nodes",LAB_NODES)}>Use the lab’s three computers</button>}
          </div>
          <div className="f"><label className="f-l" htmlFor="cl-nas">The NAS on this computer</label>
            <input id="cl-nas" className="inp mono" placeholder="/mnt/benshalom-nas" value={cfg.slurm_nas_here||""} onChange={e=>setT("slurm_nas_here",e.target.value)}/>
            <span className="hint-s">Dates must be on the NAS for the cluster’s computers to read them.</span></div>
          <div className="row2">
            {num("slurm_cpus","CPUs per date","1 to 24.",1,24)}
            {num("slurm_mem_gb","Memory per date (GB)","Up to 48. A date that needs more is stopped.",1,48)}
            {num("slurm_hours","Time limit per date (hours)","Up to 24.",0.1,24,0.5)}
            {num("slurm_max_jobs","Dates sent to the cluster at once","The rest wait in line here, where they can still be held.",1,30)}
          </div>
          {sorting&&<div className="f"><label className="f-l" htmlFor="cl-gpu">Spike sorting runs on</label>
            <select id="cl-gpu" className="sel" value={cfg.slurm_gpu_node||""} onChange={e=>setT("slurm_gpu_node",e.target.value)}>
              <option value="">Any computer with a free graphics card</option>
              {nodes.filter(n=>n.node).map(n=><option key={n.node} value={n.node}>{n.node}</option>)}</select>
            <span className="hint-s">Pick the one with the most graphics memory for large recordings (labtower1: 32 GB; the others: 12 GB).</span></div>}
          <button id="cl-check" className="btn ink" disabled={!!chk?.checking||!nodes.length} onClick={check}>
            {chk?.checking?<span className="spin"/>:null} Check the cluster</button>
          <span className="hint-s" style={{marginLeft:10}}>Sends a small test job to each computer; takes about a minute.</span>
          {chk&&!chk.checking&&<div style={{marginTop:14}}>
            {(chk.server||[]).some(x=>!x.ok)&&<Steps steps={chk.server}/>}
            {(chk.nodes||[]).map(r=><div key={r.node} style={{marginTop:10}}>
              <div className="f-l" style={{marginBottom:6}}>{r.node} <span className={"stamp "+(r.ok?"ok":"bad")}>{r.ok?"Ready":"Not ready"}</span></div>
              <Steps steps={r.steps}/></div>)}
            {chk.ok&&<div style={{marginTop:10}}><Callout kind="green" icon={<Check s={17}/>}>Every computer is ready. Save settings to start using the cluster.</Callout></div>}
          </div>}
          <div style={{marginTop:22}}>
            <Switch id="nf" checked={!!cfg.nextflow_enabled} onChange={v=>setT("nextflow_enabled",v)}
                    label="Offer Nextflow for dates added by hand"
                    hint="Nextflow uses KiloSort on labtower1 and labtower2 for Network recordings. Watched projects and the Master Sheet always use MEA Orchestration."/>
            {cfg.nextflow_enabled&&<div className="row2" style={{marginTop:10}}>
              <div className="f"><label className="f-l" htmlFor="cl-nfout">Nextflow results folder</label>
                <input id="cl-nfout" className="inp mono" value={cfg.nextflow_output_dir||""} onChange={e=>setT("nextflow_output_dir",e.target.value)}/>
                <span className="hint-s">Each date in &lt;project&gt;/&lt;date&gt;: every well’s final bundle and Nextflow’s own reports.</span></div>
              {num("nextflow_max_jobs","Nextflow wells on the cluster at once","Each holds a computer and its graphics card for hours, one well per computer: labtower1 and labtower2.",1,2)}
            </div>}
            {cfg.nextflow_enabled&&(cfg.nextflow_problems||[]).length>0&&<div style={{marginTop:10}}>
              <Callout kind="amber" icon={<Alert s={17}/>}>{cfg.nextflow_problems.join(" ")}</Callout></div>}
          </div>
          {"custom_enabled" in cfg&&<div style={{marginTop:22}}>
            <Switch id="cp" checked={!!cfg.custom_enabled} onChange={v=>setT("custom_enabled",v)}
                    label="Offer custom pipelines for dates added by hand"
                    hint="People build pipelines from MEA Orchestration’s and Nextflow’s steps on the Pipelines page. One cluster job per well on labtower1 and labtower2."/>
            {cfg.custom_enabled&&<div className="row2" style={{marginTop:10}}>
              <div className="f"><label className="f-l" htmlFor="cl-cpout">Custom pipelines’ results folder</label>
                <input id="cl-cpout" className="inp mono" value={cfg.custom_output_dir||""} onChange={e=>setT("custom_output_dir",e.target.value)}/>
                <span className="hint-s">Each date in &lt;project&gt;/&lt;date&gt;/&lt;pipeline&gt;/: one folder per well, with the steps and settings it ran with.</span></div>
            </div>}
            {cfg.custom_enabled&&(cfg.custom_problems||[]).length>0&&<div style={{marginTop:10}}>
              <Callout kind="amber" icon={<Alert s={17}/>}>{cfg.custom_problems.join(" ")}</Callout></div>}
          </div>}
          {"axon_enabled" in cfg&&<div style={{marginTop:22}}>
            <Switch id="ax" checked={!!cfg.axon_enabled} onChange={v=>setT("axon_enabled",v)}
                    label="Offer axonal tracking for dates added by hand"
                    hint="Follows each neuron’s axon in AxonTracking recordings, on every computer of the cluster. It only runs on dates someone picks. Watched projects and the Master Sheet never start it."/>
            {cfg.axon_enabled&&<div className="row2" style={{marginTop:10}}>
              <div className="f"><label className="f-l" htmlFor="cl-axout">Axonal tracking results folder</label>
                <input id="cl-axout" className="inp mono" value={cfg.axon_output_dir||""} onChange={e=>setT("axon_output_dir",e.target.value)}/>
                <span className="hint-s">Each date in &lt;project&gt;/&lt;date&gt;: one folder per well, with its table and pictures.</span></div>
            </div>}
            {cfg.axon_enabled&&(cfg.axon_problems||[]).length>0&&<div style={{marginTop:10}}>
              <Callout kind="amber" icon={<Alert s={17}/>}>{cfg.axon_problems.join(" ")}</Callout></div>}
          </div>}
          {"sorting_enabled" in cfg&&<div style={{marginTop:22}}>
            <Switch id="so" checked={!!cfg.sorting_enabled} onChange={v=>setT("sorting_enabled",v)}
                    label="Offer a choice of spike sorter for dates added by hand"
                    hint="Kilosort, Lupin, or both to compare, under Add recordings. It only runs on dates someone picks, and never replaces the usual results."/>
            {cfg.sorting_enabled&&<div className="row2" style={{marginTop:10}}>
              <div className="f"><label className="f-l" htmlFor="cl-soout">Spike sorting results folder</label>
                <input id="cl-soout" className="inp mono" value={cfg.sorting_output_dir||""} onChange={e=>setT("sorting_output_dir",e.target.value)}/>
                <span className="hint-s">One folder for Kilosort and one for Lupin; in each, &lt;project&gt;/&lt;date&gt;.</span></div>
            </div>}
            {cfg.sorting_enabled&&<div style={{marginTop:10}}>
              <Switch id="sodup" checked={Number(cfg.kilosort_dup_fix_ms)>0} onChange={v=>setT("kilosort_dup_fix_ms",v?0.3:0)}
                      label="Remove spikes Kilosort counted twice"
                      hint="Kilosort sometimes lists one spike twice, and the quality check then turns good neurons away. Used only for dates sorted with this choice. Dates already sorted are sorted again when they are added again."/></div>}
            {cfg.sorting_enabled&&(cfg.sorting_problems||[]).length>0&&<div style={{marginTop:10}}>
              <Callout kind="amber" icon={<Alert s={17}/>}>{cfg.sorting_problems.join(" ")}</Callout></div>}
          </div>}
        </>}
      </div></div>
    </div>);
}

/* ── Old projects: the lab's master sheet, worked through when free ──── */
function OldProjectsSettings({cfg,setT}){
  const on=!!cfg.backfill_enabled;
  return (
    <div className="sec">
      <div className="sec-h"><div className="sec-t">Master Sheet</div>
        <div className="sec-d">Analyse every date on the lab's master sheet, oldest first, whenever the bench is free</div></div>
      <div className="card"><div className="card-b">
        <Switch id="bf-on" checked={on} onChange={v=>setT("backfill_enabled",v)}
                label="Analyse the Master Sheet's dates when nobody needs the bench"
                hint={on?"On: when a Network slot is free and no one's date is waiting, the oldest date not yet analysed starts. Network analysis and Activity scan, without spike sorting. Anyone's date goes first: an old date in its way stops, and carries on later from where it was.":
                  "Off: only dates people add or watch are analysed."}/>
        <div className="row2" style={{marginTop:12}}>
          <div className="f"><label className="f-l" htmlFor="bf-sheet">Master sheet</label>
            <input id="bf-sheet" className="inp mono" value={cfg.backfill_sheet||""} onChange={e=>setT("backfill_sheet",e.target.value)}
                   placeholder="/mnt/benshalom-nas/raw_data/MaxTwo_Project_Master_Sheet_VERIFIED.xlsx"/>
            <span className="hint-s">Only read, never changed. Read again by itself when it changes.</span></div>
          <div className="f"><label className="f-l" htmlFor="bf-free">Stop starting old dates when the results disk has less than (GB) free</label>
            <input id="bf-free" className="inp tnum" type="number" min="0" value={cfg.backfill_min_free_gb??1000}
                   onChange={e=>setT("backfill_min_free_gb",e.target.value===""?"":Number(e.target.value))}/></div>
        </div>
      </div></div>
    </div>);
}

/* ── Settings tab ─────────────────────────────────────────────────────── */
function Field({spec,value,onChange}){
  const set=v=>onChange(spec.key,v);
  if(spec.type==="flag")return <Switch id={"o-"+spec.key} checked={!!value} onChange={set} label={spec.flag} hint={spec.help}/>;
  const L=<span className="f-l mono" style={{fontWeight:500}}>{spec.flag}</span>;
  const H=<span className="hint-s">{spec.help}</span>;
  if(spec.type==="tristate")return <div className="f">{L}
    <select className="sel" value={value==null?"":String(value)} onChange={e=>set(e.target.value===""?null:e.target.value==="true")}>
      <option value="">Default</option><option value="true">On</option><option value="false">Off</option></select>{H}</div>;
  if(spec.type==="choice")return <div className="f">{L}
    <select className="sel" value={value??""} onChange={e=>set(e.target.value||null)}>
      <option value="">Default</option>{spec.choices.map(c=><option key={c} value={c}>{c}</option>)}</select>{H}</div>;
  if(spec.type==="list")return <div className="f">{L}
    <input className="inp mono" placeholder="comma separated" value={Array.isArray(value)?value.join(", "):(value??"")}
           onChange={e=>set(e.target.value.split(",").map(s=>s.trim()).filter(Boolean))}/>{H}</div>;
  const num=spec.type==="int"||spec.type==="float";
  return <div className="f">{L}
    <input className={"inp"+(spec.type==="path"?" mono":"")} type={num?"number":"text"} step={spec.type==="float"?"0.01":"1"}
           placeholder="Default" value={value??""}
           onChange={e=>set(e.target.value===""?null:(num?Number(e.target.value):e.target.value))}/>{H}</div>;
}

function Settings({cfg,setCfg,schema,shared,onSave,busy,toast,ask,user,projects,watching,onProjects}){
  const [br,setBr]=useState(null);
  const [q,setQ]=useState("");
  const [openG,setOpenG]=useState({});
  const [preview,setPreview]=useState(null);
  const [py,setPy]=useState(null);
  const setT=(k,v)=>setCfg(c=>({...c,[k]:v}));
  const setO=(k,v)=>setCfg(c=>({...c,driver_options:{...c.driver_options,[k]:v}}));
  const sorting=!cfg.driver_options.skip_spikesorting;
  const ql=q.trim().toLowerCase();
  const groups=schema.groups.map(g=>({...g,fields:g.fields.filter(f=>!ql||f.key.includes(ql)||f.flag.includes(ql)||(f.help||"").toLowerCase().includes(ql))})).filter(g=>g.fields.length);
  const doPreview=async()=>{try{setPreview(await api("/api/preview",{method:"POST",body:JSON.stringify(onSave.payload())}));}
    catch(e){toast("No preview",e.message,"error");}};
  const testPy=async()=>{try{setPy(await api("/api/driver-python",{method:"POST",body:JSON.stringify({python:cfg.driver_python||""})}));}
    catch(e){toast("Test failed",e.message,"error");}};

  return (<div className="rise">
    {shared&&<div style={{marginBottom:18}}><Callout kind="blue" icon={<Info s={17}/>}>
      <b>Analyses are running.</b> You can still change and save settings: dates already in line or running keep
      the settings they were added with, and yours apply to the dates added after you save. Only how many analyses
      run at once, and where they run, wait until nothing is in line or running.</Callout></div>}

    <WatchedProjects projects={projects} user={user} toast={toast} ask={ask} onChange={onProjects} watching={watching}/>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Where results go</div></div>
      <div className="card"><div className="card-b">
        <div className="f" style={{marginBottom:0}}><label className="f-l" htmlFor="out">MEA Orchestration results folder</label>
          <div className="f-row"><input id="out" className="inp mono" value={cfg.driver_options.output_dir??""}
                 onChange={e=>setO("output_dir",e.target.value||null)}/>
            <button className="btn" onClick={()=>setBr(br==="out"?null:"out")}><Folder s={15}/> Choose</button></div>
          <span className="hint-s">Each project gets its own folder here, with its results, scans, logs and reports.
            {cfg.env?.suggested_output&&cfg.driver_options.output_dir!==cfg.env.suggested_output&&<> The lab's results folder is <span className="mono">{cfg.env.suggested_output}</span>{" "}
              <button className="btn ghost sm" onClick={()=>setO("output_dir",cfg.env.suggested_output)}>Use it</button></>}</span>
          {br==="out"&&<Browser initial={cfg.driver_options.output_dir||""} onClose={()=>setBr(null)} onPick={p=>setO("output_dir",p)}/>}
        </div>
      </div></div>
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">MEA Orchestration · What to analyse</div></div>
      <div className="card"><div className="card-b">
        <Switch id="net" checked={cfg.run_network} onChange={v=>setT("run_network",v)}
                label="Network analysis" hint="Spikes and network bursts from each well's network recording."/>
        <Switch id="sort" checked={sorting} disabled={!cfg.run_network} onChange={v=>setO("skip_spikesorting",!v)}
                label="Spike sorting (slow — about an hour per well)"
                hint={sorting?"On: separates individual neurons with the graphics card. Much slower.":
                  "Off (recommended): counts spikes on each electrode. A few minutes per well, no graphics card needed."}/>
        <Switch id="nwb" checked={!!cfg.nwb_convert} disabled={!cfg.run_network} onChange={v=>setT("nwb_convert",v)}
                label="Convert to NWB first (for sharing on DANDI)"
                hint={cfg.nwb_convert?"On: each well is saved as an NWB file in the results folder, and the analysis reads it from there. Conversion adds a few seconds per well and about one more copy of the data on disk.":
                  "Off: the analysis reads the original recordings directly. Turn on to also keep a standard NWB copy of every well."}/>
        <Switch id="act" checked={cfg.run_activity} onChange={v=>setT("run_activity",v)}
                label="Activity scan" hint="Whole-chip activity maps and quality checks. Takes seconds."/>
        <Switch id="stg" checked={!!cfg.stage_locally} onChange={v=>setT("stage_locally",v)}
                label="Use the fast local disk while working"
                hint="Keeps big temporary files on the computer's fast disk and deletes them afterwards. Several times faster."/>
        {cfg.stage_locally&&<Switch id="cln" checked={!!cfg.driver_options.clean_up} onChange={v=>setO("clean_up",v)}
                label="Delete each well's working files as soon as it finishes"
                hint={cfg.driver_options.clean_up?"On (recommended): only one well's working files, up to about 150 GB, are on the fast disk at a time.":
                  "Off: every well's working files stay until the whole date has finished. A big date can need several TB, the fast disk can fill up, and the remaining wells then fail."}/>}
        {cfg.stage_locally&&<Switch id="cpy" checked={!!cfg.copy_input_first} disabled={cfg.nwb_convert} onChange={v=>setT("copy_input_first",v)}
                label="Copy the recordings to the fast disk first"
                hint={cfg.nwb_convert?"Not used while NWB conversion is on.":cfg.copy_input_first?
                  "On: each date's recordings are copied to the fast disk in one go, analysed there, and the copies deleted afterwards. The originals are only read. Needs room for the date's recordings.":
                  "Off: the analysis reads the recordings from where they are, in small pieces. From the NAS that is slower."}/>}
      </div></div>
    </div>

    <ClusterSettings cfg={cfg} setT={setT} shared={shared} toast={toast} sorting={sorting&&cfg.run_network}/>

    <OldProjectsSettings cfg={cfg} setT={setT}/>

    <details className="adv">
      <summary><span className="chev"><Chev s={14}/></span>Advanced settings — for whoever maintains the pipeline</summary>
      <div className="card" style={{marginTop:8}}><div className="card-b">
        <div className="row2">
          <div className="f"><label className="f-l">Confirm a copy has finished after (seconds)</label>
            <input className="inp tnum" type="number" min="1" value={cfg.settle_seconds} onChange={e=>setT("settle_seconds",e.target.value)}/></div>
          <div className="f"><label className="f-l">Check for new recordings every (seconds)</label>
            <input className="inp tnum" type="number" min="1" value={cfg.poll_seconds} onChange={e=>setT("poll_seconds",e.target.value)}/></div>
          <div className="f"><label className="f-l">Network analyses at once</label>
            <input className="inp tnum" type="number" min="1" max="8" value={cfg.max_concurrent_network??1} disabled={shared} title={shared?"Can be changed when nothing is in line or running":undefined} onChange={e=>setT("max_concurrent_network",e.target.value)}/></div>
          <div className="f"><label className="f-l">Activity scans at once</label>
            <input className="inp tnum" type="number" min="1" max="16" value={cfg.max_concurrent_activity??2} disabled={shared} title={shared?"Can be changed when nothing is in line or running":undefined} onChange={e=>setT("max_concurrent_activity",e.target.value)}/></div>
          <div className="f"><label className="f-l">Fast-disk folder</label>
            <input className="inp mono" value={cfg.scratch_dir||""} onChange={e=>setT("scratch_dir",e.target.value)}/></div>
          <div className="f"><label className="f-l">NWB compression</label>
            <select className="sel" value={cfg.nwb_compression||"gzip"} onChange={e=>setT("nwb_compression",e.target.value)}>
              <option value="gzip">Standard (gzip) — any reader and DANDI can open it</option>
              <option value="maxwell">MaxWell's own — smaller, needs MaxWell's plugin to read</option>
            </select></div>
          <div className="f"><label className="f-l">Always keep this much free on it (GB)</label>
            <input className="inp tnum" type="number" min="0" value={cfg.stage_min_free_gb??200} onChange={e=>setT("stage_min_free_gb",e.target.value)}/></div>
        </div>
        <Switch id="mk" checked={cfg.require_finished_marker} onChange={v=>setT("require_finished_marker",v)}
                label="Wait for MaxWell's 'finished' mark" hint="Also require the recording software to have marked the recording complete."/>
        <Switch id="ex" checked={cfg.skip_settle_for_existing} onChange={v=>setT("skip_settle_for_existing",v)}
                label="Folders already here are ready" hint="Skip the copy check for folders present when watching starts."/>
        <Switch id="dry" checked={cfg.dry_run} onChange={v=>setT("dry_run",v)}
                label="Test mode" hint="Find recordings and show what would run, without running anything."/>
        <Switch id="lio" checked={cfg.logs_in_output!==false} onChange={v=>setT("logs_in_output",v)}
                label="Keep logs beside the results"/>
        <div className="f" style={{marginTop:12}}><label className="f-l">Pipeline Python</label>
          <div className="f-row"><input className="inp mono" placeholder="(detected automatically)" value={cfg.driver_python??""}
                 onChange={e=>setT("driver_python",e.target.value)}/><button className="btn" onClick={testPy}>Test</button></div>
          {py&&<Callout kind={py.ok?"green":"red"} icon={py.ok?<Check s={17}/>:<Alert s={17}/>}>
            <span className="mono">{py.python}</span> — {py.ok?"has everything the pipeline needs.":`missing ${(py.missing||[]).join(", ")||py.error}.`}</Callout>}
        </div>

        <div className="sec-h" style={{marginTop:22}}><div className="sec-t" style={{fontSize:20}}>Pipeline options</div>
          <div className="sec-d">Passed to MEA-Analysis</div></div>
        <input className="inp" placeholder="Search options…" value={q} onChange={e=>setQ(e.target.value)} aria-label="Search options"/>
        {groups.map(g=>{const o=!!ql||!!openG[g.group];return(
          <div className="grp" key={g.group}>
            <button className="grp-h" aria-expanded={o} onClick={()=>setOpenG(x=>({...x,[g.group]:!x[g.group]}))}>
              <span style={{display:"inline-flex",transform:o?"rotate(90deg)":"none",transition:"transform .2s"}}><Chev s={13}/></span>
              {g.group}<span className="hint-s" style={{marginLeft:"auto"}}>{g.fields.length}</span></button>
            {o&&<div className="grp-b">{g.fields.map(f=><Field key={f.key} spec={f} value={cfg.driver_options[f.key]} onChange={setO}/>)}</div>}
          </div>);})}
        <div style={{marginTop:16}}><button className="btn" onClick={doPreview}><Lines s={14}/> Show the exact command</button></div>
        {preview&&(preview.commands||[]).map(c=><div key={c.job} style={{marginTop:10}}>
          <div className="hint-s" style={{marginBottom:4}}>MEA Orchestration · {c.job_label}{preview.example_run?` · for ${preview.example_run}`:""}</div><Code text={c.command}/></div>)}
      </div></div>
    </details>

    <div className="sticky" style={{background:"var(--sheet)",color:"var(--ink)",border:"1px solid var(--rule-2)"}}>
      <div style={{flex:1}} className="hint">Changes apply to analyses started after you save.</div>
      <button className="btn ink" disabled={busy} onClick={()=>onSave()}>{busy?<span className="spin"/>:<Check s={14}/>} Save settings</button>
    </div>
  </div>);
}


/* ── Dashboard ────────────────────────────────────────────────────────── */
const fmtBytes=b=>{if(b==null)return"—";const u=["B","KB","MB","GB","TB"];let i=0,v=b;
  while(v>=1024&&i<u.length-1){v/=1024;i++;}return`${v<10&&i?v.toFixed(1):Math.round(v)} ${u[i]}`;};
const pct=(a,b)=>b?Math.round(100*a/b):0;
const WELL_OUT={complete:["finished","ok"],silent:["no activity","queue"],not_recorded:["not in the recording file","wait"],
  earlier:["analysed earlier","ok"],empty:["empty recording","wait"],
  failed:["problem","bad"],stopped:["stopped","bad"],running:["in progress","run"]};
const RUN_SAY={done:["Done","ok"],failed:["Failed","bad"],interrupted:["Interrupted","wait"],held:["On hold","wait"],
  preempted:["Paused for someone's date","wait"],running:["Analysing","run"],
  dispatched:["Starting","queue"],queued:["In line","queue"],detected:["Found (test mode)","wait"]};
const runSay=st=>RUN_SAY[st]||[st||"—","wait"];
const jobName=j=>j==="nextflow"?"Nextflow":j==="custom"?"Custom pipeline":j==="axon"?"Axonal tracking":isSorter(j)?`Spike sorting · ${SORTER[j]}`:"MEA Orchestration · "+(j==="activity"?"Activity scan":"Network analysis");
// Analyses with one cluster job per well.
const WELL_JOBS=["nextflow","axon","kilosort","lupin"];
// The watcher's once-a-minute "still running" note; not a step.
const HEARTBEAT=/^running .+ · last log output .+ ago$/;
const goRun=id=>{if(id)location.hash="run/"+id;};
const whenStarted=iso=>{if(!iso)return"";const t=new Date(iso);if(isNaN(t))return"";
  return t.toLocaleString([], {day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});};
// "started by Ana · 14 Oct, 09:12" for a run that names who started it.
const startedBy=r=>r&&r.started_by?`started by ${r.started_by}${r.dispatched_at||r.created?` · ${whenStarted(r.dispatched_at||r.created)}`:""}`:"";

function Meter({value,max,label,sub,danger}){
  const f=max?Math.min(100,100*value/max):0;
  return (<div className="meter-row">
    <div className="meter-top"><span>{label}</span><span className="hint-s">{sub}</span></div>
    <div className="meter"><i style={{width:`${f}%`}} data-k={danger?"bad":f>85?"warn":"ok"}/></div>
  </div>);
}

function SysHealth({sys}){
  if(!sys?.ready) return <div className="card"><div className="card-b hint" style={{display:"flex",gap:10,alignItems:"center"}}>
    <span className="spin"/> Measuring the computer…</div></div>;
  const c=sys.cpu||{}, m=sys.memory||{}, g=sys.gpu||{};
  const mine=(sys.processes||[]).filter(p=>p.mine), others=(sys.processes||[]).filter(p=>!p.mine);
  const byUser={};others.forEach(p=>{byUser[p.user]=(byUser[p.user]||0)+1;});
  return (<div className="card"><div className="card-b">
    <div className="health">
      <div className="hcell">
        <div className="h-k">Processors</div>
        <div className="h-v tnum">{c.percent==null?"…":`${Math.round(c.percent)}%`}</div>
        <div className="hint-s">{c.cores} cores · load {(c.load||[])[0]}{c.iowait_percent?` · waiting on disks ${Math.round(c.iowait_percent)}%`:""}</div>
      </div>
      <div className="hcell">
        <div className="h-k">Memory</div>
        <div className="h-v tnum">{m.total?`${pct(m.used,m.total)}%`:"—"}</div>
        <div className="hint-s">{fmtBytes(m.available)} free of {fmtBytes(m.total)}</div>
      </div>
      <div className="hcell">
        <div className="h-k">Graphics card</div>
        {g.ok?(g.gpus||[]).map((x,i)=>(<React.Fragment key={i}>
          <div className="h-v tnum">{Math.round(x.util)}%</div>
          <div className="hint-s">{x.name} · {Math.round(x.mem_used_mb/1024)} of {Math.round(x.mem_total_mb/1024)} GB · {Math.round(x.temp_c)}°C</div></React.Fragment>))
          :<><div className="h-v" style={{color:"var(--red)",fontSize:22}}>Not usable</div>
            <div className="hint-s" style={{color:"var(--red)"}}>{g.error}</div></>}
      </div>
    </div>
    <div className="disks">
      <Meter label="Memory in use" value={m.used||0} max={m.total} sub={`${fmtBytes(m.used)} / ${fmtBytes(m.total)}`}/>
      {Object.entries(sys.disks||{}).map(([k,d])=>d.error
        ?<div className="meter-row" key={k}><div className="meter-top"><span>{k}</span><span className="hint-s" style={{color:"var(--red)"}}>{d.error}</span></div></div>
        :<Meter key={k} label={k} value={d.used} max={d.total} sub={`${fmtBytes(d.free)} free of ${fmtBytes(d.total)}`}/>)}
    </div>
    <div className="sub-h">Analysis programs running now</div>
    {mine.length===0?<div className="hint">None of yours.</div>:
      <div className="tw"><table className="tbl"><thead><tr><th>What</th><th>Working on</th><th className="n">Processor</th>
        <th className="n">Memory</th><th className="n">Running for</th></tr></thead><tbody>
        {mine.map(p=><tr key={p.pid}><td>{p.kind}</td><td className="mono">{p.target||"—"}</td>
          <td className="n">{p.cpu_percent==null?"…":`${Math.round(p.cpu_percent)}%`}</td><td className="n">{fmtBytes(p.rss)}</td>
          <td className="n">{dur(p.elapsed_s)}</td></tr>)}
      </tbody></table></div>}
    {others.length>0&&<div className="hint-s" style={{marginTop:8}}>Also on this computer: {Object.entries(byUser).map(([u,n])=>`${n} analysis program${n===1?"":"s"} of ${u}`).join(", ")}.</div>}
  </div></div>);
}

function RunCard({r}){
  const p=r.progress||{}, [say,k]=runSay(r.status), dt=prettyDate(r.date);
  return (<button className="runcard rise" onClick={()=>goRun(r.id)}>
    <div className="rc-top"><span className="rc-date">{dt.big} {dt.year}</span><span className={"stamp "+k}>{say}</span></div>
    <div className="hint-s">{prettyProject(r.project)} · {jobName(r.job)}</div>
    {r.started_by&&<div className="hint-s">{startedBy(r)}</div>}
    {(r.job==="network"||WELL_JOBS.includes(r.job)&&p.total>0)&&<>
      <div className="bar"><i style={{width:`${p.fraction!=null?Math.round(100*p.fraction):0}%`}}/></div>
      <div className="rc-meta">{p.total?<b>{p.done} of {p.total} wells</b>:<b>{p.done||0} wells finished</b>}
        {p.seconds_left!=null&&<span> · about {dur(p.seconds_left)} left</span>}</div>
    </>}
    <div className="hint-s">{r.elapsed_s!=null?"Running for "+dur(r.elapsed_s):"In progress"}
      {r.last_output_age_s!=null&&!WELL_JOBS.includes(r.job)&&" · last activity "+dur(r.last_output_age_s)+" ago"}</div>
    {r.conversion_summary&&<div className="hint-s">NWB: {r.conversion_summary.converted} converted, {r.conversion_summary.reused} reused</div>}
  </button>);
}

function HistoryTable({fixedLimit}){
  const [f,setF]=useState({project:"",job:"",status:""});
  const [data,setData]=useState(null);
  const [limit,setLimit]=useState(fixedLimit||25);
  const load=useCallback(()=>{
    const q=new URLSearchParams({...f,limit:String(limit)}).toString();
    api("/api/history?"+q).then(setData).catch(()=>setData({runs:[],total:0,projects:[]}));},[f,limit]);
  useEffect(()=>{load();const t=setInterval(()=>{if(!document.hidden)load();},15000);return()=>clearInterval(t);},[load]);
  if(!data) return <div className="skel" style={{height:120}}/>;
  return (<>
    {!fixedLimit&&<div className="filters">
      <select className="sel" value={f.project} onChange={e=>setF({...f,project:e.target.value})} aria-label="Project">
        <option value="">All projects</option>{(data.projects||[]).map(p=><option key={p} value={p}>{prettyProject(p)}</option>)}</select>
      <select className="sel" value={f.job} onChange={e=>setF({...f,job:e.target.value})} aria-label="Analysis">
        <option value="">All analyses</option>{["network","activity",...WELL_JOBS].map(j=><option key={j} value={j}>{jobName(j)}</option>)}</select>
      <select className="sel" value={f.status} onChange={e=>setF({...f,status:e.target.value})} aria-label="Outcome">
        <option value="">Any outcome</option><option value="done">Done</option><option value="failed">Failed</option>
        <option value="interrupted">Interrupted</option><option value="held">On hold</option><option value="preempted">Paused for someone's date</option><option value="running,dispatched,queued">Running or starting</option></select>
      <span className="hint-s">{data.total} run{data.total===1?"":"s"}</span>
    </div>}
    {data.runs.length===0?<div className="hint" style={{padding:"10px 2px"}}>No runs match.</div>:
    <div className="tw"><table className="tbl hover"><thead><tr><th>Recording date</th><th>Project</th><th>Analysis</th>
      <th>Outcome</th><th>Started by</th><th className="n">Took</th><th>Finished</th></tr></thead><tbody>
      {data.runs.map(r=>{const [say,k]=runSay(r.status),dt=prettyDate(r.date);return(
        <tr key={r.id} onClick={()=>goRun(r.id)} tabIndex={0} onKeyDown={e=>e.key==="Enter"&&goRun(r.id)}>
          <td><b>{dt.big}</b> <span className="hint-s">{dt.year}</span></td><td>{prettyProject(r.project)}</td>
          <td>{jobName(r.job)}</td><td><span className={"stamp "+k}>{say}</span></td>
          <td>{r.started_by||<span className="hint-s">—</span>}{r.started_by&&<div className="hint-s">{whenStarted(r.created)}</div>}</td>
          <td className="n">{r.duration_s!=null?dur(r.duration_s):"—"}</td><td className="hint-s">{r.completed_at?ago(r.completed_at):"—"}</td></tr>);})}
    </tbody></table></div>}
    {!fixedLimit&&data.total>data.runs.length&&<div style={{marginTop:10}}>
      <button className="btn sm" onClick={()=>setLimit(l=>l+50)}>Show more</button></div>}
  </>);
}

/* ── Old projects tab ─────────────────────────────────────────────────── */
const OLD_SAY={waiting:["Waiting","queue"],running:["Analysing","run"],paused:["Paused — goes first","wait"],
  held:["On hold","wait"],done:["Done","ok"],failed:["Failed","bad"],nothing:["Nothing to analyse","wait"],
  skipped:["On the watch list","wait"],left_out:["Left out","wait"],gone:["Not on the sheet","wait"]};
const oldSay=st=>OLD_SAY[st]||[st||"—","wait"];
// The part of a NAS path a person recognises: the drive and below.
const shortPath=p=>(p||"").replace(/^.*\/rbs_maxtwo_desktop\//,"");

// A report that covers several dates of a project: "230906-231002_8dates".
const severalDates=label=>{const m=/^(\d{6})-(\d{6})_(\d+)dates$/.exec(label||"");if(!m)return null;
  const a=prettyDate(m[1]),b=prettyDate(m[2]);return`${m[3]} dates, ${a.big} ${a.year} to ${b.big} ${b.year}`;};
const datesIn=r=>+(/_(\d+)dates$/.exec(r.label)||[0,0])[1];

// Every project on the sheet, with buttons to do it first or leave it out,
// and its finished dates with their reports.
function SheetProjects({user,toast,onChange,reports}){
  const [d,setD]=useState(null),[q,setQ]=useState(""),[busy,setBusy]=useState(false),[all,setAll]=useState(false);
  // Each open project's finished dates, kept up to date while it is open.
  const [open,setOpen]=useState({}),[doneOf,setDoneOf]=useState({});
  const fetchDone=useCallback(name=>api(`/api/backfill/dates?state=done&sheet=${encodeURIComponent(name)}&limit=1000`)
    .then(r=>setDoneOf(x=>({...x,[name]:r.dates})))
    .catch(e=>setDoneOf(x=>Array.isArray(x[name])?x:{...x,[name]:{error:e.message}})),[]);
  const showReports=name=>{const o=!open[name];setOpen(x=>({...x,[name]:o}));if(o)fetchDone(name);};
  useEffect(()=>{const names=Object.keys(open).filter(k=>open[k]);if(!names.length)return;
    const t=setInterval(()=>{if(!document.hidden)names.forEach(fetchDone);},30000);return()=>clearInterval(t);},[open,fetchDone]);
  const load=useCallback(()=>api("/api/backfill/projects").then(setD).catch(()=>setD({projects:[]})),[]);
  useEffect(()=>{load();const t=setInterval(()=>{if(!document.hidden)load();},30000);return()=>clearInterval(t);},[load]);
  const set=async(name,order)=>{setBusy(true);
    try{await api("/api/backfill/project",{method:"POST",body:JSON.stringify({name,order})});load();onChange();
      toast({first:`${name} goes first`,skip:`${name} is left out`,normal:`${name} is back in its place`}[order],
        {first:"Its dates start before other old dates. People's dates still go before it.",
         skip:"Its dates are not analysed. Dates already analysed keep their results.",normal:"Oldest dates first, as before."}[order]);}
    catch(e){toast("Could not do that",e.message,"error");}finally{setBusy(false);}};
  if(!d) return <div className="skel" style={{height:120}}/>;
  const ql=q.trim().toLowerCase();
  const rows=d.projects.filter(p=>!ql||p.name.toLowerCase().includes(ql)||p.folders.some(f=>f.toLowerCase().includes(ql)));
  const shown=all||ql?rows:rows.filter(p=>p.order!=="normal").concat(rows.filter(p=>p.order==="normal")).slice(0,25);
  return (<>
    <div className="filters">
      <input className="inp" style={{maxWidth:300}} placeholder="Find a project on the sheet" value={q}
             onChange={e=>setQ(e.target.value)} aria-label="Find a project on the sheet"/>
      <span className="hint-s">{rows.length} project{rows.length===1?"":"s"}</span>
    </div>
    <div className="tw"><table className="tbl"><thead><tr><th>Project on the sheet</th><th>Folder</th>
      <th className="n">Done</th><th>Order</th><th/></tr></thead><tbody>
      {shown.map(p=>{const c=p.counts||{},done=(c.done||0)+(c.nothing||0),dates=doneOf[p.name];
        const mine=new Set(Array.isArray(dates)?dates.map(t=>t.project):[]);
        // The report of most of its dates, the newest if two cover as many.
        const whole=mine.size?Object.values(reports||{}).filter(r=>mine.has(r.project)&&severalDates(r.label))
                                .sort((a,b)=>datesIn(b)-datesIn(a)||(b.mtime||0)-(a.mtime||0))[0]:null;
        return(<React.Fragment key={p.name}>
        <tr><td><b>{p.name}</b></td>
          <td className="hint-s mono">{p.folders.map(shortPath).join(" · ")||"—"}</td>
          <td className="n">{p.dates?`${done} of ${p.dates}`:"no dates"}</td>
          <td>{p.order==="first"?<span className="stamp run">Done first</span>:p.order==="skip"?<span className="stamp wait">Left out</span>:<span className="hint-s">Oldest first</span>}</td>
          <td style={{whiteSpace:"nowrap",textAlign:"right"}}>
            {(c.done||0)>0&&<button className="btn sm" aria-expanded={!!open[p.name]} onClick={()=>showReports(p.name)}>
              <Doc s={13}/> Reports</button>}
            {p.order!=="normal"?<button className="btn ghost sm" disabled={!user||busy} onClick={()=>set(p.name,"normal")}>Back in order</button>:<>
              <button className="btn ghost sm" disabled={!user||busy||!p.dates} onClick={()=>set(p.name,"first")}>Do first</button>
              <button className="btn ghost sm" disabled={!user||busy} onClick={()=>set(p.name,"skip")}>Leave out</button></>}
          </td></tr>
        {open[p.name]&&<tr className="sub"><td colSpan={5}>
          {!dates?<span className="hint-s">Looking for its finished dates…</span>
           :dates.error?<span className="hint-s">Could not list its dates: {dates.error}</span>
           :dates.length===0?<span className="hint-s">None of its dates is done yet.</span>
           :<div className="reps">
             <FirstLookRep project={dates[0].project}/>
             {whole&&<span className="rep-i whole"><span><b>All in one</b> <span className="hint-s">{severalDates(whole.label)}</span></span>
               <ReportLink report={whole}/></span>}
             {dates.map(t=>{const dt=prettyDate(t.date);return(
               <span className="rep-i" key={t.path}><span><b>{dt.big}</b> <span className="hint-s">{dt.year}</span></span>
                 <ReportLink report={(reports||{})[`${t.project}/${t.date}`]}/></span>);})}
           </div>}
        </td></tr>}
        </React.Fragment>);})}
    </tbody></table></div>
    {!all&&!ql&&rows.length>shown.length&&<div style={{marginTop:10}}>
      <button className="btn sm" onClick={()=>setAll(true)}>Show all {rows.length}</button></div>}
  </>);
}

// Each project's first-look report (MEA_Bench_Reports), {project: url}; App loads it.
const FirstLookCtx=createContext({});
function FirstLookLink({project}){
  const url=useContext(FirstLookCtx)[project];
  return url?<a className="btn tint sm" href={url} target="_blank" rel="noopener"
                title="The first-look report for the whole project"><Layers s={14}/> First look <ArrowUR s={12}/></a>:null;
}

// In a project's list of reports: its first-look report, once it is built.
function FirstLookRep({project}){
  return useContext(FirstLookCtx)[project]?<span className="rep-i whole"><span><b>First look</b> <span className="hint-s">whole project</span></span>
    <FirstLookLink project={project}/></span>:null;
}

// A finished date's report, to open in a new tab; or why there is none.
function ReportLink({report}){
  return report?<a className="btn ink sm" href={`/api/reports/view?path=${encodeURIComponent(report.path)}`}
                   target="_blank" rel="noopener"><Doc s={14}/> Report</a>
               :<span className="hint-s">no report yet</span>;
}

function OldProjects({user,toast,goSettings,reports,host}){
  const [s,setS]=useState(null);
  const [list,setList]=useState(null);
  const [recent,setRecent]=useState(null);
  const [f,setF]=useState({state:"",q:""});
  const [limit,setLimit]=useState(100);
  const [busy,setBusy]=useState(false);
  const load=useCallback(()=>{if(!document.hidden)api("/api/backfill").then(setS).catch(()=>{});},[]);
  const loadList=useCallback(()=>{
    const q=new URLSearchParams({...f,limit:String(limit)}).toString();
    api("/api/backfill/dates?"+q).then(setList).catch(()=>setList({total:0,dates:[]}));},[f,limit]);
  useEffect(()=>{load();const t=setInterval(load,5000);return()=>clearInterval(t);},[load]);
  useEffect(()=>{loadList();const t=setInterval(()=>{if(!document.hidden)loadList();},15000);return()=>clearInterval(t);},[loadList]);
  const loadRecent=useCallback(()=>{if(!document.hidden)api("/api/backfill/dates?state=done&newest=true&limit=25")
    .then(setRecent).catch(()=>{});},[]);
  useEffect(()=>{loadRecent();const t=setInterval(loadRecent,15000);return()=>clearInterval(t);},[loadRecent]);
  const reportOf=d=>(reports||{})[`${d.project}/${d.date}`];
  const post=async(path,body,say)=>{setBusy(true);
    try{const r=await api(path,{method:"POST",body:JSON.stringify(body||{})});if(say)toast(...say(r));load();loadList();}
    catch(e){toast("Could not do that",e.message,"error");}finally{setBusy(false);}};
  if(!s) return <div className="skel" style={{height:240}}/>;
  const c=s.counts||{}, n=k=>c[k]||0, finished=n("done")+n("nothing");
  const line=!s.enabled?["wait","Off. Turn it on in Settings to work through these dates when the bench is free."]
    :s.paused_by?["wait",`Paused by ${s.paused_by}. Nothing from the sheet starts until someone presses Carry on.`]
    :s.status==="ready"?["ok",s.running.length?"Working through old dates. Anyone's date still goes first."
                                          :"On. The next old date starts when a Network slot is free and no one's date is waiting."]
    :["wait",`On, but not starting anything: ${s.status}.`];
  const retry=paths=>post("/api/backfill/retry",{paths},r=>[`${r.requeued} date${r.requeued===1?"":"s"} back in line`,"They start again when the bench is free."]);
  return (<div className="rise">
    <div className="slots">
      <span className={"dot "+line[0]}/>MEA Orchestration · {line[1]}
      <span style={{marginLeft:"auto",display:"flex",gap:8,flexWrap:"wrap"}}>
        {s.paused_by&&<button className="btn sm ink" disabled={!user||busy} onClick={()=>post("/api/backfill/carry-on",{},()=>["The Master Sheet carries on","The next one starts when the bench is free."])}>Carry on</button>}
        <button className="btn sm" disabled={!user||busy||s.reading} onClick={()=>post("/api/backfill/read",{},r=>r.started?["Reading the master sheet","Listing every date takes a few minutes."]:["Already reading it",""])}>
          <Again s={13}/> {s.reading?"Reading the sheet…":"Read the sheet again"}</button>
        <button className="btn sm" onClick={goSettings}>Settings</button>
      </span>
    </div>

    <div className="tally">
      {[["done",finished,"Done",`of ${s.total} dates`],["wait",n("waiting")+n("paused"),"Waiting",n("paused")?`${n("paused")} paused`:"dates"],
        ["run",n("running"),"Analysing","dates"],["bad",n("failed"),"Failed","dates"]].map(([k,v,l,sub])=>(
        <div className="tal" key={k} data-k={k} data-on={v>0}>
          <div className="tal-v">{v}</div><div className="tal-k">{l} <span className="hint-s">{sub}</span></div></div>))}
    </div>
    {s.total>0&&<div className="bar" style={{marginTop:-16,marginBottom:28}}><i style={{width:`${Math.max(1,Math.round(100*finished/s.total))}%`}}/></div>}
    {((s.first||[]).length>0||(s.skip||[]).length>0)&&<div className="hint" style={{marginTop:-14,marginBottom:24}}>
      {(s.first||[]).length>0&&<div><b>Done first:</b> {s.first.join(", ")}</div>}
      {(s.skip||[]).length>0&&<div><b>Left out:</b> {s.skip.join(", ")}</div>}</div>}

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Running now</div>
        <div className="sec-d">{s.running.length?"Old dates being analysed or paused for someone's date":"No old date is being analysed"}</div></div>
      {s.running.length>0&&<div className="tw"><table className="tbl"><thead><tr><th>Recording date</th><th>Project</th>
        <th>Analysis</th><th>Computer</th><th>State</th><th>Note</th></tr></thead><tbody>
        {s.running.map(r=>{const dt=prettyDate(r.date),{say,k}=jobInfo(r.status);return(
          <tr key={r.key}><td><b>{dt.big}</b> <span className="hint-s">{dt.year}</span></td><td>{prettyProject(r.project)}</td>
            <td>{jobName(r.job)}</td><td>{r.worker||(r.job==="activity"&&r.status==="running"?host||"this computer":"")}</td>
            <td><span className={"stamp "+k}>{say}</span></td>
            <td className="hint-s">{r.detail||""}</td></tr>);})}
      </tbody></table></div>}
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Recently done</div>
        <div className="sec-d">{n("done")?`The last ${Math.min(25,n("done"))} of ${n("done")} done, newest first. Every date is under Every date below.`
                                          :"No old date has finished yet"}</div></div>
      {recent&&recent.dates.length>0&&<div className="tw"><table className="tbl"><thead><tr><th>Recording date</th><th>Reports</th>
        <th>Project</th><th>Finished</th></tr></thead><tbody>
        {recent.dates.map(d=>{const dt=prettyDate(d.date);return(
          <tr key={d.path}><td><b>{dt.big}</b> <span className="hint-s">{dt.year}</span></td><td><ReportLink report={reportOf(d)}/> <FirstLookLink project={d.project}/></td>
            <td>{prettyProject(d.project)}</td><td className="hint-s">{d.finished?ago(d.finished):""}</td></tr>);})}
      </tbody></table></div>}
    </div>

    {s.failed.length>0&&<div className="sec">
      <div className="sec-h"><div className="sec-t">Failed</div>
        <div className="sec-d">Not tried again by themselves. Fix the cause, then put them back in line.</div>
        <button className="btn sm" style={{marginLeft:"auto"}} disabled={!user||busy} onClick={()=>retry(s.failed.map(d=>d.path))}>Try all again</button></div>
      <div className="tw"><table className="tbl"><thead><tr><th>Recording date</th><th>Project</th><th>Why</th><th/></tr></thead><tbody>
        {s.failed.map(d=>{const dt=prettyDate(d.date);return(
          <tr key={d.path}><td><b>{dt.big}</b> <span className="hint-s">{dt.year}</span></td>
            <td>{prettyProject(d.project)}<div className="hint-s mono">{shortPath(d.path)}</div></td>
            <td className="hint-s">{d.detail}</td>
            <td><button className="btn ghost sm" disabled={!user||busy} onClick={()=>retry([d.path])}>Try again</button></td></tr>);})}
      </tbody></table></div>
    </div>}

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Next up</div><div className="sec-d">Projects marked "Do first", then paused dates, then the oldest recordings</div></div>
      {s.next.length===0?<div className="hint">{s.total?"Nothing left to start.":"No dates yet. The master sheet has not been read."}</div>:
      <div className="tw"><table className="tbl"><thead><tr><th>Recording date</th><th>Project</th><th>Folder</th><th>State</th></tr></thead><tbody>
        {s.next.map(d=>{const dt=prettyDate(d.date),[say,k]=oldSay(d.state);return(
          <tr key={d.path}><td><b>{dt.big}</b> <span className="hint-s">{dt.year}</span></td><td>{prettyProject(d.project)}</td>
            <td className="hint-s mono">{shortPath(d.path)}</td><td><span className={"stamp "+k}>{say}</span></td></tr>);})}
      </tbody></table></div>}
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Projects on the sheet</div>
        <div className="sec-d">Do a project first, or leave it out. People's dates always go before old ones.</div></div>
      <div className="card"><div className="card-b"><SheetProjects user={user} toast={toast} reports={reports}
        onChange={()=>{load();loadList();}}/></div></div>
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Every date</div><div className="sec-d">Oldest first</div></div>
      <div className="card"><div className="card-b">
        <div className="filters">
          <select className="sel" value={f.state} onChange={e=>{setLimit(100);setF({...f,state:e.target.value});}} aria-label="State">
            <option value="">Any state</option>{Object.entries(OLD_SAY).map(([k,[l]])=><option key={k} value={k}>{l}{c[k]?` (${c[k]})`:""}</option>)}</select>
          <input className="inp" style={{maxWidth:260}} placeholder="Find a project or folder" value={f.q}
                 onChange={e=>{setLimit(100);setF({...f,q:e.target.value});}} aria-label="Find a project or folder"/>
          <span className="hint-s">{list?`${list.total} date${list.total===1?"":"s"}`:"…"}</span>
        </div>
        {!list?<div className="skel" style={{height:120}}/>:list.dates.length===0?<div className="hint" style={{padding:"10px 2px"}}>No dates match.</div>:
        <div className="tw"><table className="tbl"><thead><tr><th>Recording date</th><th>Reports</th><th>Project</th><th>Folder</th><th>State</th><th>Note</th></tr></thead><tbody>
          {list.dates.map(d=>{const dt=prettyDate(d.date),[say,k]=oldSay(d.state);return(
            <tr key={d.path}><td><b>{dt.big}</b> <span className="hint-s">{dt.year}</span></td>
              <td>{d.state==="done"&&<><ReportLink report={reportOf(d)}/> <FirstLookLink project={d.project}/></>}</td><td>{prettyProject(d.project)}</td>
              <td className="hint-s mono">{shortPath(d.path)}</td><td><span className={"stamp "+k}>{say}</span></td>
              <td className="hint-s">{d.detail||""}{d.finished&&d.state!=="waiting"?` · ${ago(d.finished)}`:""}</td></tr>);})}
        </tbody></table></div>}
        {list&&list.total>list.dates.length&&<div style={{marginTop:10}}>
          <button className="btn sm" onClick={()=>setLimit(l=>l+200)}>Show more</button></div>}
      </div></div>
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">The master sheet</div>
        <div className="sec-d">{s.last_read?`Read ${ago(s.last_read)}: ${s.maxtwo_rows} MaxTwo rows of ${s.sheet_rows}`:"Not read yet"}</div></div>
      <div className="card"><div className="card-b">
        <div className="hint-s mono" style={{marginBottom:8}}>{s.sheet}</div>
        {s.read_error&&<Callout kind="red" icon={<Alert s={17}/>}>Could not read it: {s.read_error}</Callout>}
        {s.rows_without_dates.length>0&&<details className="adv">
          <summary><span className="chev"><Chev s={14}/></span>{s.rows_without_dates.length} row{s.rows_without_dates.length===1?"":"s"} with no dates to analyse</summary>
          <div className="tw" style={{marginTop:8}}><table className="tbl"><thead><tr><th>Name on the sheet</th><th>Folder</th><th>Why</th></tr></thead><tbody>
            {s.rows_without_dates.map(r=><tr key={r.name+r.folder}><td>{r.name}</td>
              <td className="hint-s mono">{shortPath(r.folder)||r.raw}</td><td className="hint-s">{r.note}</td></tr>)}
          </tbody></table></div></details>}
        <div className="hint-s" style={{marginTop:8}}>MaxOne computers' rows are left out. Copies of a project on two drives are analysed once.</div>
      </div></div>
    </div>
  </div>);
}

// The Master Sheet on the Dashboard, apart from people's runs.
function MasterSheetBrief({m,goMaster}){
  if(!m) return null;
  const c=m.counts||{}, n=k=>c[k]||0, done=n("done")+n("nothing");
  const ok=m.enabled&&!m.paused_by&&m.status==="ready";
  const say=!m.enabled?"Off. Turn it on in Settings to analyse the sheet's dates when the bench is free."
    :m.paused_by?`Paused by ${m.paused_by}. Press Carry on in the Master Sheet tab when it is sorted.`
    :ok?(m.running.length?"Working through the sheet's dates. Anyone's date still goes first."
                          :"On. The next date starts when a Network slot is free and no one's date is waiting.")
    :`On, but not starting anything: ${m.status}.`;
  const first=new Set(m.first||[]);
  return (<div className="sec">
    <div className="sec-h"><div className="sec-t">Master Sheet</div>
      <div className="sec-d">Old projects from the lab's master sheet run with MEA Orchestration when the bench is free</div>
      <button className="btn sm" style={{marginLeft:"auto"}} onClick={goMaster}>Open the Master Sheet</button></div>
    <div className="card"><div className="card-b">
      <div style={{display:"flex",alignItems:"center",gap:9,flexWrap:"wrap",fontWeight:500}}>
        <span className={"dot "+(ok?"ok":"wait")}/>{say}
        <span className="hint-s">{done} of {m.total} dates done{n("failed")?` · ${n("failed")} failed`:""}{n("left_out")?` · ${n("left_out")} left out`:""}</span></div>
      {m.total>0&&<div className="bar" style={{margin:"12px 0 4px"}}><i style={{width:`${Math.max(1,Math.round(100*done/m.total))}%`}}/></div>}
      {m.running.length>0&&<div className="runcards" style={{marginTop:14}}>{m.running.map(r=><RunCard key={r.id} r={r}/>)}</div>}
      {m.paused.length>0&&<div className="hint" style={{marginTop:12}}><b>Paused for someone's date:</b> {m.paused.map(p=>
        `${prettyProject(p.project)} ${prettyDate(p.date).big} ${prettyDate(p.date).year}`).join(", ")}. They carry on by themselves.</div>}
      {m.next.length>0&&<><div className="sub-h" style={{marginTop:14}}>Next up</div>
        <div className="tw"><table className="tbl"><thead><tr><th>Recording date</th><th>Project</th><th/></tr></thead><tbody>
          {m.next.map(d=>{const dt=prettyDate(d.date);return(
            <tr key={d.path}><td><b>{dt.big}</b> <span className="hint-s">{dt.year}</span></td><td>{prettyProject(d.project)}</td>
              <td>{first.has(d.sheet_name)?<span className="stamp run">Done first</span>:d.state==="paused"?<span className="stamp wait">Paused</span>:null}</td></tr>);})}
        </tbody></table></div></>}
    </div></div>
  </div>);
}

/* ── Axonal tracking tab ──────────────────────────────────────────────── */
const AXON_SAY={done:["Done","ok"],failed:["Failed","bad"],running:["Analysing","run"],held:["On hold","wait"],interrupted:["Paused","wait"]};
const axonSay=st=>AXON_SAY[st]||["Waiting","wait"];
const AXON_FOUND={axon:["Axon found","ok"],"no axon":["No axon seen","wait"],"too few spikes":["Too few spikes","wait"],
  error:["Could not be tracked","bad"]};
const several=xs=>new Set(xs).size>1;
// "Well 3", with the chip and the recording only when the date has several.
const wellName=(w,all)=>[several(all.map(x=>x.chip))&&w.chip,"Well "+(+(/\d+$/.exec(w.well||"")||[0])[0]+1),
  several(all.filter(x=>x.chip===w.chip).map(x=>x.run))&&"recording "+w.run].filter(Boolean).join(" · ");
const count=n=>n==null?"–":Number(n).toLocaleString("en-US");
const speed=v=>v==null?"–":v.toFixed(2);
const tracked=w=>w.result&&!w.result.skipped;
// The wells with an answer, one list per recording.
const byRecording=ws=>{const g=new Map();ws.filter(x=>x.result).forEach(x=>{const k=[x.chip,x.run].join("/");g.set(k,[...(g.get(k)||[]),x]);});return [...g.values()];};

function Axons({user,cfg,toast,ask,goAdd,goProgress}){
  const [d,setD]=useState(null);
  const [open,setOpen]=useState({});
  const [seen,setSeen]=useState(null);       // null: the list; {path, unit}: one well's results
  const [busy,setBusy]=useState(false);
  const load=useCallback(()=>{if(!document.hidden)api("/api/axons").then(setD)
    .catch(e=>setD(x=>x||{error:e.message,dates:[]}));},[]);
  useEffect(()=>{load();const t=setInterval(load,5000);return()=>clearInterval(t);},[load]);
  if(!d) return <div className="skel" style={{height:240}}/>;
  const act=async(fn,...say)=>{setBusy(true);
    try{await fn();toast(...say);load();}catch(e){toast("Could not do that",e.message,"error");}finally{setBusy(false);}};
  const label=x=>{const dt=prettyDate(x.date);return`${dt.big} ${dt.year}`.trim();};
  const again=x=>act(()=>api("/api/queue",{method:"POST",body:JSON.stringify({folders:[x.folder],lane:"axon",rerun:true})}),
    `${label(x)} is back in line`,"Finished wells are kept; only the others run.");
  const remove=async x=>{
    if(!(await ask({title:`Remove ${label(x)}?`,ok:"Remove",
      body:"It is taken off this list and will not be analysed. Nothing is deleted. You can add it again under Add recordings."})))return;
    act(()=>api("/api/axons/remove",{method:"POST",body:JSON.stringify({path:x.path})}),`${label(x)} removed`,"Nothing was deleted.");};
  const at=seen&&d.dates.find(x=>x.path===seen.path);
  if(at) return <AxonResults d={at} unit={seen.unit} pick={unit=>setSeen({path:at.path,unit})} onBack={()=>setSeen(null)}/>;
  const off=!cfg.axon_enabled, bad=(d.problems||[]).join(" ");
  const kind=x=>axonSay(x.status)[1], n=k=>d.dates.filter(x=>kind(x)===k).length;
  const now=d.dates.filter(x=>x.status==="running"), dates=k=>`${k} date${k===1?"":"s"}`;
  const finished=x=>x.wells.filter(w=>w.status==="done").length;
  const wellsOf=x=>x.wells.length?`${finished(x)} of ${x.wells.length}`:"–";
  const chips=x=>[...new Set(x.wells.map(w=>w.chip).filter(Boolean))].join(", ")||"–";
  const total=(x,k)=>{const w=x.wells.filter(tracked);return w.length?count(w.reduce((a,b)=>a+b.result[k],0)):"–";};
  const date=x=>{const dt=prettyDate(x.date);return <><b>{dt.big}</b> <span className="hint-s">{dt.year}</span></>;};
  return (<div className="rise">
    <div className="slots">
      <span className={"dot "+(now.length?"run":off||bad?"wait":"ok")}/>Axonal tracking · {now.length?`Analysing ${dates(now.length)}`
        :off?"Off. Turn it on in Settings → Where analyses run.":n("wait")?`${dates(n("wait"))} waiting`:"Nothing is being analysed"}
      <span style={{marginLeft:"auto",display:"flex",gap:8}}>
        {now.length>0&&<button className="btn" onClick={goProgress}>View progress</button>}
        <button className="btn ink" disabled={off||!!bad} onClick={goAdd}>Choose dates</button></span>
    </div>
    {d.error&&<div style={{marginBottom:18}}><Callout kind="red" icon={<Alert s={17}/>}>{d.error}</Callout></div>}
    {bad&&<div style={{marginBottom:18}}><Callout kind="amber" icon={<Alert s={17}/>}>{bad}</Callout></div>}

    <div className="tally">
      {[["ok","done","Done"],["wait","wait","Waiting"],["run","run","Analysing"],["bad","bad","Failed"]].map(([k,c,l])=>(
        <div className="tal" key={k} data-k={c} data-on={n(k)>0}>
          <div className="tal-v">{n(k)}</div><div className="tal-k">{l} <span className="hint-s">dates</span></div></div>))}
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Running now</div>
        <div className="sec-d">{now.length?"One well at a time on each computer":"No date is being analysed"}</div></div>
      {now.length>0&&<div className="tw"><table className="tbl"><thead><tr><th>Recording date</th><th>Project</th><th>Chip and well</th>
        <th>Step</th><th>Computer</th><th>Wells done</th></tr></thead><tbody>
        {now.flatMap(x=>{const on=x.wells.filter(w=>w.status==="running");
          return (on.length?on:[null]).map(w=><tr key={x.path+(w?.unit||"")}><td>{date(x)}</td><td>{prettyProject(x.project)}</td>
            <td>{w?(several(x.wells.map(y=>y.chip))||!w.chip?"":w.chip+" · ")+wellName(w,x.wells):"–"}</td>
            <td>{w?w.step||"Starting":"Waiting for a free computer"}</td><td>{w?.node||"–"}</td><td>{wellsOf(x)}</td></tr>);})}
      </tbody></table></div>}
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Every date</div>
        <div className="sec-d">{d.dates.length?"Newest first. Open a date to see its wells.":"No date has been added yet"}</div></div>
      {d.dates.length>0&&<div className="tw"><table className="tbl"><thead><tr><th>Recording date</th><th>Project</th><th>Chip</th>
        <th>Wells</th><th className="n">Neurons</th><th className="n">Axon found</th><th>State</th><th/></tr></thead><tbody>
        {d.dates.map(x=>{const [say,k]=axonSay(x.status), first=x.wells.find(w=>tracked(w)&&w.result.axons)||x.wells.find(tracked), o=!!open[x.path];return(
          <React.Fragment key={x.path}><tr>
            <td><button className="axopen" aria-expanded={o} aria-label={`Wells of ${label(x)}`} disabled={!x.wells.length}
                  onClick={()=>setOpen(y=>({...y,[x.path]:!o}))}><Chev s={13}/> {date(x)}</button></td>
            <td>{prettyProject(x.project)}</td><td>{chips(x)}</td><td>{wellsOf(x)}</td>
            <td className="n">{total(x,"neurons")}</td><td className="n">{total(x,"axons")}</td>
            <td><span className={"stamp "+k}>{say}</span></td>
            <td className="axacts">
              {first&&<button className="btn sm" onClick={()=>setSeen({path:x.path,unit:first.unit})}>Results</button>}
              {x.status==="failed"&&<button className="btn ghost sm" disabled={!user||busy||off||!!bad} onClick={()=>again(x)}>Try again</button>}
              {(x.status==="held"||x.status==="interrupted")&&<button className="btn ghost sm" disabled={!user||busy||off||!!bad} onClick={()=>again(x)}>Resume</button>}
              {(k==="wait"||k==="bad")&&<button className="btn ghost sm" disabled={!user||busy} onClick={()=>remove(x)}>Remove</button>}</td></tr>
            {k==="bad"&&x.detail&&<tr className="sub"><td colSpan="8" className="hint-s">{x.detail}</td></tr>}
            {o&&x.wells.map(w=>{const [ws,wk]=w.result?.skipped?["Nothing to track","wait"]:axonSay(w.status);return(
              <tr className="sub" key={w.unit}><td>{wellName(w,x.wells)}</td>
                <td colSpan="3" className="hint-s">{w.result?.skipped?w.result.skipped+" Skipped.":w.status==="failed"?w.error||"":w.status==="running"?w.step||"":""}</td>
                <td className="n">{tracked(w)?count(w.result.neurons):"–"}</td><td className="n">{tracked(w)?count(w.result.axons):"–"}</td>
                <td><span className={"stamp "+wk}>{ws}</span></td>
                <td className="axacts">{tracked(w)&&<button className="btn ghost sm" onClick={()=>setSeen({path:x.path,unit:w.unit})}>Open</button>}</td></tr>);})}
          </React.Fragment>);})}
      </tbody></table></div>}
    </div>
  </div>);
}

// One well: how many axons, the picture of the whole chip, and every neuron.
function AxonResults({d,unit,pick,onBack}){
  const [r,setR]=useState(null);
  const [limit,setLimit]=useState(50);
  const [pic,setPic]=useState(null);         // the neuron whose own picture is shown
  const [only,setOnly]=useState(false);
  const base=[d.project,d.date,unit].map(encodeURIComponent).join("/");
  useEffect(()=>{let gone=false;setR(null);setPic(null);setLimit(50);
    api("/api/axons/results/"+base).then(x=>{if(!gone)setR(x);}).catch(e=>{if(!gone)setR({error:e.message});});
    return()=>{gone=true;};},[base]);
  const dt=prettyDate(d.date), w=d.wells.find(x=>x.unit===unit)||{}, s=r?.result;
  const file=rel=>`/api/axons/file/${base}/${rel}`;
  const found=x=>x.status==="axon";
  const rows=(r?.neurons||[]).filter(x=>!only||found(x)).sort((a,b)=>found(b)-found(a));   // with an axon first
  return (<div className="rise">
    <div className="slots"><button className="btn ghost sm" onClick={onBack}>‹ All dates</button>
      <span><b>{dt.big} {dt.year}</b> · {prettyProject(d.project)}{w.chip?` · Chip ${w.chip}`:""}</span></div>
    <div className="axruns">{byRecording(d.wells).map((ws,i,all)=>{const g=ws[0], name=[several(d.wells.map(x=>x.chip))&&"Chip "+g.chip,"Recording "+g.run].filter(Boolean).join(" · ");return(
      <div className="axwells" role="group" aria-label={"Wells of "+name} key={name}>
        {all.length>1&&<span className="axrun">{name}</span>}
        {ws.map(x=><button key={x.unit} className={"wellb"+(x.unit===unit?" on":"")} aria-pressed={x.unit===unit}
          onClick={()=>pick(x.unit)}>{wellName(x,ws)}<small>{x.result.skipped?"nothing to track":`${count(x.result.axons)} axon${x.result.axons===1?"":"s"}`}</small></button>)}
      </div>);})}</div>
    {!r?<div className="skel" style={{height:240}}/>:r.error?<Callout kind="red" icon={<Alert s={17}/>}>{r.error}</Callout>
    :s.skipped?<Callout kind="blue" icon={<Info s={17}/>}>{s.skipped} Skipped.</Callout>:<>
      <div className="tally">
        {[[count(s.neurons),"","Neurons"],[count(s.axons),"","Axon found"],[speed(s.velocity_m_s),"m/s","Middle speed"],
          [s.length_um==null?"–":count(Math.round(s.length_um)),"µm","Middle length, at least"]].map(([v,u,l])=>(
          <div className="tal" key={l}><div className="tal-v">{v}{u&&v!=="–"&&<span className="axunit"> {u}</span>}</div><div className="tal-k">{l}</div></div>))}
      </div>
      <div className="note"><b>How to read this.</b> Every branch shown was found twice, in two separate halves of the neuron’s spikes.
        Some real branches are still missed, so lengths are the least the axon can be, and “No axon seen” does not mean the neuron has none.</div>
      <div className="axgrid">
        <figure className="fig">{pic
          ?<><img src={file(`units/unit_${encodeURIComponent(pic)}/footprint.png`)} alt={`The axon of neuron ${pic}`}/>
            <figcaption>Neuron {pic}. <button className="btn ghost sm" onClick={()=>setPic(null)}>Show every axon</button></figcaption></>
          :r.picture?<><img src={file("all_axons.png")} alt="Every axon found in this well"/>
            <figcaption>Every axon found in this well. Each colour is one neuron; the dot is where its signal is largest.</figcaption></>
          :<figcaption>{s.axons?"There is no picture for this well.":"No axon was found in this well, so there is nothing to draw."}</figcaption>}</figure>
        <div>
          <div className="filters"><label className="axonly"><input type="checkbox" checked={only} onChange={e=>setOnly(e.target.checked)}/> Only neurons with an axon</label>
            <a className="btn sm" style={{marginLeft:"auto"}} href={file("neurons.csv")} download>Download table</a></div>
          <div className="tw"><table className="tbl"><thead><tr><th>Neuron</th><th className="n">Spikes</th><th>Result</th><th className="n">Branches</th>
            <th className="n">Length, at least (µm)</th><th className="n">Speed (m/s)</th><th/></tr></thead><tbody>
            {rows.slice(0,limit).map(x=>{const [say,k]=AXON_FOUND[x.status]||[x.status,"wait"], has=x.status==="axon";return(
              <tr key={x.unit}><td><b>{x.unit}</b></td><td className="n">{count(x.spikes)}</td><td><span className={"stamp "+k}>{say}</span></td>
                <td className="n">{has?x.branches:"–"}</td><td className="n">{has&&x.length_um!=null?count(Math.round(x.length_um)):"–"}</td>
                <td className="n">{has?speed(x.velocity_m_s):"–"}</td>
                <td>{has&&x.picture&&<button className="btn ghost sm" aria-pressed={pic===x.unit} onClick={()=>setPic(x.unit)}>Picture</button>}</td></tr>);})}
          </tbody></table></div>
          {rows.length>limit&&<div style={{marginTop:10}}><button className="btn sm" onClick={()=>setLimit(l=>l+200)}>Show more</button>
            <span className="hint-s" style={{marginLeft:10}}>{limit} of {count(rows.length)} neurons</span></div>}
          <div className="hint-s mono" style={{marginTop:12,overflowWrap:"anywhere"}}>{r.folder}</div>
        </div>
      </div></>}
  </div>);
}

/* ── Spike sorting tab: what each sorter made of a date ────────────────── */
const TURNED={"Low Presence":"Silent for part of the recording","High Contam":"Mixed with another neuron","Low FR":"Too few spikes",
  "Low Amp":"Signal too small","Duplicate":"The same neuron twice","Repeat":"Repeats a neuron next to it"};
const sortedBy=(w,s)=>{const r=w.sorters[s]?.result;return r&&!r.skipped?r:null;};
const sum=(ws,s,k)=>{const r=ws.map(w=>w.sorters[s]?.result).filter(Boolean);return r.length?r.reduce((a,b)=>a+(b[k]||0),0):null;};
const keptOf=(kept,found)=>found==null?"–":<><b>{count(kept)}</b> <span className="hint-s">of {count(found)}</span></>;

function Sorting({user,cfg,toast,ask,goAdd,goProgress}){
  const [d,setD]=useState(null);
  const [open,setOpen]=useState({});
  const [seen,setSeen]=useState(null);       // null: the list; {folder, unit}: one well side by side
  const [busy,setBusy]=useState(false);
  const load=useCallback(()=>{if(!document.hidden)api("/api/sorting").then(setD)
    .catch(e=>setD(x=>x||{error:e.message,dates:[]}));},[]);
  useEffect(()=>{load();const t=setInterval(load,5000);return()=>clearInterval(t);},[load]);
  if(!d) return <div className="skel" style={{height:240}}/>;
  const at=seen&&d.dates.find(x=>x.folder===seen.folder);
  if(at) return <SortedWell d={at} unit={seen.unit} pick={unit=>setSeen({folder:at.folder,unit})} onBack={()=>setSeen(null)}/>;
  const act=async(fn,...say)=>{setBusy(true);
    try{await fn();toast(...say);load();}catch(e){toast("Could not do that",e.message,"error");}finally{setBusy(false);}};
  const label=x=>{const dt=prettyDate(x.date);return`${dt.big} ${dt.year}`.trim();};
  const runs=x=>Object.entries(x.runs);
  const state=x=>folderState(runs(x).map(([,r])=>r));
  const laneFor=js=>js.length>1?"sorters":js[0];
  const again=(x,js)=>act(()=>api("/api/queue",{method:"POST",body:JSON.stringify({folders:[x.folder],lane:laneFor(js),rerun:true})}),
    `${label(x)} is back in line`,"Finished wells are kept; only the others run.");
  const remove=async x=>{
    if(!(await ask({title:`Remove ${label(x)}?`,ok:"Remove",
      body:runs(x).some(([,r])=>r.status==="done")
        ?"The sorter that has not finished is taken off this date. The finished one stays here with its results. Nothing is deleted."
        :"It is taken off this list and will not be sorted. Nothing is deleted. You can add it again under Add recordings."})))return;
    act(async()=>{for(const [,r] of runs(x))if(r.status!=="done")await api("/api/sorting/remove",{method:"POST",body:JSON.stringify({path:r.path})});},
      `${label(x)} removed`,"Nothing was deleted.");};
  const off=!cfg.sorting_enabled, bad=(d.problems||[]).join(" ");
  const now=d.dates.filter(x=>state(x)==="running"), dates=k=>`${k} date${k===1?"":"s"}`;
  const inLine=d.dates.filter(x=>state(x)==="dispatched").length;
  const date=x=>{const dt=prettyDate(x.date);return <><b>{dt.big}</b> <span className="hint-s">{dt.year}</span></>;};
  const wellsDone=(x,s)=>x.wells.filter(w=>w.sorters[s]?.status==="done").length;
  return (<div className="rise">
    <div className="slots">
      <span className={"dot "+(now.length?"run":off||bad?"wait":"ok")}/>Spike sorting · {now.length?`Analysing ${dates(now.length)}`
        :off?"Off. Turn it on in Settings → Where analyses run.":inLine?`${dates(inLine)} waiting`:"Nothing is being analysed"}
      <span style={{marginLeft:"auto",display:"flex",gap:8}}>
        {now.length>0&&<button className="btn" onClick={goProgress}>View progress</button>}
        <button className="btn ink" disabled={off||!!bad} onClick={goAdd}>Choose dates</button></span>
    </div>
    {d.error&&<div style={{marginBottom:18}}><Callout kind="red" icon={<Alert s={17}/>}>{d.error}</Callout></div>}
    {bad&&<div style={{marginBottom:18}}><Callout kind="amber" icon={<Alert s={17}/>}>{bad}</Callout></div>}
    <div className="note"><b>Neurons kept</b> passed the lab’s quality check. The check is the same for both sorters, with one more rule for Lupin: a unit that only repeats a neuron next to it is turned away. Dates here were sorted
      because someone chose a sorter; the usual results are not changed.</div>

    {d.dates.length===0?<div className="ledger"><div className="empty"><div className="empty-t">No date has been sorted yet</div>
      <div className="empty-d">Under Add recordings, choose Kilosort, Lupin, or both to compare.</div></div></div>
    :<div className="tw"><table className="tbl"><thead><tr><th>Recording date</th><th>Project</th><th>Chip</th>
        <th className="n">Kilosort kept</th><th className="n">Lupin kept</th><th>State</th><th/></tr></thead><tbody>
        {d.dates.map(x=>{const st=state(x), [say,k]=st==="dispatched"?["Waiting","wait"]:axonSay(st), o=!!open[x.folder];
          const first=x.wells.find(w=>sortedBy(w,"kilosort")||sortedBy(w,"lupin"));
          const left=runs(x).filter(([,r])=>["failed","held","interrupted"].includes(r.status)).map(([j])=>j);
          const why=runs(x).filter(([,r])=>r.status==="failed"&&r.detail);return(
          <React.Fragment key={x.folder}><tr>
            <td><button className="axopen" aria-expanded={o} aria-label={`Wells of ${label(x)}`} disabled={!x.wells.length}
                  onClick={()=>setOpen(y=>({...y,[x.folder]:!o}))}><Chev s={13}/> {date(x)}</button></td>
            <td>{prettyProject(x.project)}</td><td>{[...new Set(x.wells.map(w=>w.chip).filter(Boolean))].join(", ")||"–"}</td>
            {Object.keys(SORTER).map(s=><td className="n" key={s}>{!x.runs[s]?<span className="hint-s">not run</span>:<>
              {keptOf(sum(x.wells,s,"kept"),sum(x.wells,s,"found"))}
              {x.runs[s].status!=="done"&&x.wells.length>0&&<div className="hint-s">{wellsDone(x,s)} of {x.wells.length} wells done</div>}</>}</td>)}
            <td><span className={"stamp "+k}>{say}</span></td>
            <td className="axacts">
              {first&&<button className="btn sm" onClick={()=>setSeen({folder:x.folder,unit:first.unit})}>{x.runs.kilosort&&x.runs.lupin?"Compare":"Results"}</button>}
              {left.length>0&&st!=="running"&&<button className="btn ghost sm" disabled={!user||busy||off||!!bad}
                onClick={()=>again(x,left)}>{st==="failed"?"Try again":"Resume"}</button>}
              {(k==="wait"||k==="bad")&&<button className="btn ghost sm" disabled={!user||busy} onClick={()=>remove(x)}>Remove</button>}</td></tr>
            {why.map(([j,r])=><tr className="sub" key={j}><td colSpan="7" className="hint-s">{SORTER[j]}: {r.detail}</td></tr>)}
            {o&&x.wells.map(w=><tr className="sub" key={w.unit}><td colSpan="3">{wellName(w,x.wells)}</td>
              {Object.keys(SORTER).map(s=>{const u=w.sorters[s], r=u?.result;return <td className="n" key={s}>{!u?"–"
                :r?.skipped?<span className="hint-s">No neurons</span>:r?keptOf(r.kept,r.found)
                :<span className="hint-s">{u.status==="failed"?"Failed":u.status==="running"?u.step||"Starting":"Waiting"}</span>}</td>;})}
              <td className="hint-s">{Object.keys(SORTER).map(s=>w.sorters[s]?.status==="failed"&&w.sorters[s].error).filter(Boolean).join(" ")}</td>
              <td className="axacts">{(sortedBy(w,"kilosort")||sortedBy(w,"lupin"))&&
                <button className="btn ghost sm" onClick={()=>setSeen({folder:x.folder,unit:w.unit})}>Open</button>}</td></tr>)}
          </React.Fragment>);})}
      </tbody></table></div>}
  </div>);
}

// One well, one column per sorter: the numbers, why units were turned away, the picture.
function SortedWell({d,unit,pick,onBack}){
  const [r,setR]=useState(null);
  const base=[d.project,d.date,unit].map(encodeURIComponent).join("/");
  const at=d.wells.find(x=>x.unit===unit)||{sorters:{}};
  const ready=Object.keys(SORTER).filter(s=>at.sorters[s]?.result).join();   // read again when the other one finishes
  useEffect(()=>{let gone=false;setR(null);
    api("/api/sorting/results/"+base).then(x=>{if(!gone)setR(x);}).catch(e=>{if(!gone)setR({error:e.message});});
    return()=>{gone=true;};},[base,ready]);
  const dt=prettyDate(d.date), both=Object.keys(SORTER).filter(s=>d.runs[s]);
  const res=s=>r?.sorters?.[s]?.result, has=s=>res(s)&&!res(s).skipped;
  const file=(s,rel)=>`/api/sorting/file/${s}/${base}/${rel}`;
  const val=(s,f)=>{const x=res(s);return !x?"Not ready":x.skipped?"–":f(x);};
  const num=(v,k=2,u="")=>v==null?"–":Number(v).toFixed(k)+u;
  const ROWS=[["Neurons kept",x=><b className="big">{count(x.kept)}</b>],["Found before the quality check",x=>count(x.found)],
    ["Firing rate, middle neuron",x=>num(x.firing_rate_hz,2," per second")],
    ["Signal size, middle neuron",x=>x.amplitude_uv==null?"–":num(Math.abs(x.amplitude_uv),0," µV")],
    ["Network bursts",x=>x.bursts?num(x.bursts.per_min,1," per minute"):"–"],
    ["Burst length, average",x=>x.bursts?num(x.bursts.duration_s,2," seconds"):"–"],
    ["Time to find the neurons",x=>x.seconds==null?"–":dur(x.seconds)],["Computer",x=>x.computer||"–"],
    ["Version",x=>x.version?`${x.label} ${x.version}`+(x.dup_fix_ms?", spikes counted twice removed":""):"–"]];
  const rules=[...new Set(both.flatMap(s=>has(s)?Object.keys(res(s).turned_away):[]))];
  return (<div className="rise">
    <div className="slots"><button className="btn ghost sm" onClick={onBack}>‹ All dates</button>
      <span><b>{dt.big} {dt.year}</b> · {prettyProject(d.project)}{at.chip?` · Chip ${at.chip}`:""}</span></div>
    <div className="axwells" role="group" aria-label="Wells" style={{marginBottom:18}}>
      {d.wells.map(w=><button key={w.unit} className={"wellb"+(w.unit===unit?" on":"")} aria-pressed={w.unit===unit}
        disabled={!both.some(s=>w.sorters[s]?.result)} onClick={()=>pick(w.unit)}>{wellName(w,d.wells)}<small>{
          both.map(s=>{const x=w.sorters[s]?.result;return !x?"…":x.skipped?0:x.kept;}).join(" | ")} kept</small></button>)}</div>
    {!r?<div className="skel" style={{height:240}}/>:r.error?<Callout kind="red" icon={<Alert s={17}/>}>{r.error}</Callout>:<>
      {both.filter(s=>res(s)?.skipped).map(s=><div key={s} style={{marginBottom:12}}><Callout kind="blue" icon={<Info s={17}/>}>{res(s).skipped}.</Callout></div>)}
      {r.same!=null&&<div className="note"><b>{count(r.same)} of the kept neurons {r.same===1?"is":"are"} the same in both.</b> The
        others were kept by one sorter only, or the two divided their spikes differently. A higher number is not always better: open the pictures and the signals to judge.</div>}
      <div className="tw" style={{marginBottom:20}}><table className="tbl cmp"><thead><tr><th/>{both.map(s=><th key={s}>{SORTER[s]}</th>)}</tr></thead><tbody>
        {ROWS.map(([l,f])=><tr key={l}><td>{l}</td>{both.map(s=><td key={s}>{val(s,f)}</td>)}</tr>)}
        {rules.length>0&&<tr className="cmp-h"><td colSpan={both.length+1}>Turned away by the quality check (one can fail more than one rule)</td></tr>}
        {rules.map(k=><tr key={k}><td>{TURNED[k]||k}</td>{both.map(s=><td key={s}>{val(s,x=>count(x.turned_away[k]||0))}</td>)}</tr>)}
      </tbody></table></div>
      <div className="cmpgrid">{both.map(s=>has(s)&&<figure className="fig cmpfig" key={s}>
        <figcaption><b>{SORTER[s]}</b>: every kept neuron’s spikes in the first minute, and the network bursts</figcaption>
        {r.sorters[s].pictures.raster?<a href={file(s,r.sorters[s].pictures.raster)} target="_blank" rel="noopener">
          <img src={file(s,r.sorters[s].pictures.raster)} alt={`Spikes and bursts found with ${SORTER[s]}`}/></a>
          :<div className="hint">There is no picture for this well.</div>}
        <div className="cmpfiles">{[["waveforms_grid.pdf","Signals of each neuron"],["metrics_curated.xlsx","Table of kept neurons"],
          ["rejection_log.xlsx","Table of those turned away"]].filter(([n])=>r.sorters[s].files.includes(n)).map(([n,l])=>
          <a key={n} className="btn sm" href={file(s,n)} target="_blank" rel="noopener">{l}</a>)}</div>
        <div className="hint-s mono" style={{marginTop:10,overflowWrap:"anywhere"}}>{r.sorters[s].folder}</div>
      </figure>)}</div></>}
  </div>);
}

// Decorative illustrations only. Run progress below always comes from the bench.
function SignalArt({sorted}){
  return <svg className="signal-art" aria-hidden="true" viewBox="0 0 180 120">
    {sorted?Array.from({length:9},(_,i)=><path key={i} stroke="currentColor" fill="none"
      strokeWidth="1.6" opacity={.26+.08*i} transform={"translate(0 "+(i*4-16)+")"}
      d={"M0 55 Q22 53 37 55 T64 48 C71 42 76 "+(116-i*2)+" 83 95 S90 "+(1+i*2)+" 101 22 S107 70 124 61 Q133 52 140 55 T180 55"}/>):
      Array.from({length:12*8},(_,i)=>{
        const x=i%12,y=Math.floor(i/12),v=Math.exp(-((x-6)**2+(y-3)**2)/10)*(.68+.3*Math.sin(i*14));
        return <circle key={i} cx={8+x*15} cy={7+y*15} r={2+v*5} fill="currentColor" opacity={.18+v}/>;
      })}
  </svg>;
}

function AxonArt(){
  return <svg className="signal-art" aria-hidden="true" viewBox="0 0 180 120">
    <g fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round">
      <path d="M28 92C58 88 66 66 92 62S132 40 168 16" opacity=".85"/><path d="M92 62C116 62 132 76 170 72" opacity=".6"/>
      <path d="M62 78C82 88 98 100 138 106" opacity=".45"/></g>
    <circle cx="28" cy="92" r="11" fill="currentColor"/>
    {[[62,78],[92,62],[128,43],[168,16],[132,71],[170,72],[98,97],[138,106]].map(([x,y])=>
      <circle key={x+"-"+y} cx={x} cy={y} r="3.6" fill="currentColor"/>)}
  </svg>;
}

function PipelineStart({cfg,choose,goReports}){
  const on=cfg.nextflow_enabled, problem=(cfg.nextflow_problems||[]).join(" ");
  const ax=cfg.axon_enabled, axProblem=(cfg.axon_problems||[]).join(" ");
  const standard=cfg.run_network&&cfg.run_activity?"Network activity and whole-chip activity maps.":
    cfg.run_network?"Network activity for each recorded well.":cfg.run_activity?"Whole-chip activity maps.":"Choose analyses in Settings.";
  return <section className="start" aria-labelledby="start-title">
    <div className="start-head">
      <div><h2 id="start-title">Analyse recordings</h2>
        <p>{on||ax?"Choose a pipeline, then pick your recording dates.":"Pick your recording dates to get started."}</p></div>
      <button className="btn" onClick={goReports}><Doc/> View reports</button>
    </div>
    <div className="choices">
      <button className="pipe" onClick={()=>choose("standard")}>
        <SignalArt/><span className="pipe-tag">Default</span>
        <strong>MEA Orchestration</strong><span>{standard}</span>
        <span className="choose">Choose dates <Chev/></span>
      </button>
      {on&&<button className="pipe nf" disabled={!!problem} onClick={()=>choose("nextflow")}>
        <SignalArt sorted/><span className="pipe-tag">KiloSort</span>
        <strong>Nextflow</strong><span>Sort spikes in Network recordings with KiloSort. Allow several hours per well.</span>
        <span className="choose">{problem?"Unavailable":<>Choose dates <Chev/></>}</span>
      </button>}
      {ax&&<button className="pipe ax" disabled={!!axProblem} onClick={()=>choose("axon")}>
        <AxonArt/><span className="pipe-tag">AxonTracking recordings</span>
        <strong>Axonal tracking</strong><span>Follow each neuron’s axon across the chip and measure how fast its signal travels. Allow up to two hours per well.</span>
        <span className="choose">{axProblem?"Unavailable":<>Choose dates <Chev/></>}</span>
      </button>}
    </div>
    {ax&&axProblem&&<p role="status">Axonal tracking is unavailable. {axProblem}</p>}
    {on&&(problem?<p role="status">Nextflow is unavailable. {problem}</p>:
      <button className="btn ghost both" onClick={()=>choose("both")}>Use both pipelines <Chev/></button>)}
    {cfg.custom_enabled&&<button className="btn ghost both" onClick={()=>choose("build")}>
      Build your own pipeline from both <Chev/></button>}
  </section>;
}

function Dashboard({user,cfg,choose,goReports,goProgress,goSettings,goMaster,toast}){
  const [ov,setOv]=useState(null);
  const [sys,setSys]=useState(null);
  const [busy,setBusy]=useState(false);
  const load=useCallback(()=>{if(document.hidden)return;
    api("/api/overview").then(setOv).catch(()=>{});api("/api/system").then(setSys).catch(()=>{});},[]);
  useEffect(()=>{load();const t=setInterval(load,5000);return()=>clearInterval(t);},[load]);
  const dismiss=async paths=>{setBusy(true);
    try{const r=await api("/api/attention/dismiss",{method:"POST",body:JSON.stringify({paths})});load();
      const n=r.dismissed.length;toast(`${n} card${n===1?"":"s"} dismissed`,"Nothing was deleted. The run stays in its history.");}
    catch(e){toast("Could not dismiss",e.message,"error");}finally{setBusy(false);}};
  if(!ov) return <div className="skel" style={{height:240}}/>;
  const failed=ov.attention.filter(a=>a.kind==="failed"&&a.path);
  const lim=ov.limits||{}, act=ov.active_jobs||{};
  const projs=ov.projects||[], on=projs.filter(p=>!p.paused);
  return (<div className="rise">
    <PipelineStart cfg={cfg} choose={choose} goReports={goReports}/>
    <div className="sec">
      <div className="sec-h"><div className="sec-t">Running now</div>
        <div className="sec-d">{ov.running.length?"People's dates. Click a run for its wells, steps and log":"No one's date is being analysed at the moment"}</div>
        <button className="btn sm" style={{marginLeft:"auto"}} onClick={goProgress}>View progress <Chev/></button></div>
      {ov.running.length>0&&<div className="runcards">{ov.running.map(r=><RunCard key={r.id} r={r}/>)}</div>}
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Needs attention</div>
        {failed.length>1&&<button className="btn ghost sm" style={{marginLeft:"auto"}} disabled={!user||busy}
          onClick={()=>dismiss(failed.map(a=>a.path))}><X s={13}/> Dismiss all failed</button>}</div>
      {ov.attention.length===0
        ?<Callout kind="green" icon={<Check s={17}/>}>Nothing needs attention.</Callout>
        :<div className="att">{ov.attention.map((a,i)=>(
          <div key={i} className={"att-i "+(a.level||"warn")} onClick={()=>a.run_id&&goRun(a.run_id)} style={{cursor:a.run_id?"pointer":"default"}}>
            <span className="ic">{a.level==="bad"?<Alert s={17}/>:<Info s={17}/>}</span>
            <div style={{flex:1,minWidth:0}}>
              {a.date&&<b>{prettyDate(a.date).big} {prettyDate(a.date).year} · {jobName(a.job)} — </b>}{a.text}</div>
            {a.kind==="failed"&&a.path&&<button className="btn ghost sm" disabled={!user||busy} aria-label="Dismiss"
              title={user?"Hide this card. Nothing is deleted or analysed again.":"Sign in to dismiss"}
              onClick={e=>{e.stopPropagation();dismiss([a.path]);}}><X s={13}/> Dismiss</button>}
            {a.run_id&&<Chev s={15}/>}
          </div>))}</div>}
    </div>

    <div className="slots">
      <span className={"dot "+(ov.watching&&on.length?"ok":"wait")}/>{ov.watching&&on.length
        ?`Watching ${on.length} project${on.length===1?"":"s"} for new recordings`:"Not watching for new recordings"}
      <span className="hint-s">· MEA Orchestration · Network analyses {ov.executor==="slurm"?"on the lab cluster":"running"} {act.network||0} of {lim.network||1} · Activity scans {act.activity||0} of {lim.activity||1}</span>
      {cfg.nextflow_enabled&&<span className="hint-s">· Nextflow · {act.nextflow||0} of 1 date</span>}
      {cfg.axon_enabled&&<span className="hint-s">· Axonal tracking · {act.axon||0} of 1 date</span>}
      {cfg.sorting_enabled&&<span className="hint-s">· Kilosort · {act.kilosort||0} of 1 date · Lupin · {act.lupin||0} of 1 date</span>}
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Watched projects</div>
        <div className="sec-d">{projs.length?"MEA Orchestration analyses new recordings while watching is on.":
          "None yet"}</div>
        <button className="btn sm" style={{marginLeft:"auto"}} onClick={goSettings}>{projs.length?"Add or change":"Add a project"}</button></div>
      {projs.length>0&&<div className="ledger">{projs.map(p=><ProjectRow key={p.path} p={p} watching={!!ov.watching} user={user}/>)}</div>}
    </div>

    <MasterSheetBrief m={ov.master} goMaster={goMaster}/>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Run history</div><div className="sec-d">Every analysis run, newest first</div></div>
      <div className="card"><div className="card-b"><HistoryTable/></div></div>
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">The computer</div><div className="sec-d">Updates every few seconds</div></div>
      <SysHealth sys={sys}/>
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Who did what</div><div className="sec-d">Sign-ins, queueing, holds, stops and settings changes</div></div>
      <div className="card"><div className="card-b"><Audit/></div></div>
    </div>
  </div>);
}

function Audit(){
  const [d,setD]=useState(null);
  const [n,setN]=useState(15);
  useEffect(()=>{const load=()=>{if(!document.hidden)api(`/api/audit?limit=${n}`).then(setD).catch(()=>{});};
    load();const t=setInterval(load,15000);return()=>clearInterval(t);},[n]);
  if(!d) return <div className="skel" style={{height:80}}/>;
  if(!(d.entries||[]).length) return <div className="hint">Nothing yet.</div>;
  return (<>
    <div className="tw"><table className="tbl"><thead><tr><th>When</th><th>Who</th><th>What</th></tr></thead><tbody>
      {d.entries.map((e,i)=><tr key={i}><td className="hint-s" style={{whiteSpace:"nowrap"}}>{whenStarted(e.time)}</td>
        <td title={e.email||""}>{e.name||"—"}</td>
        <td style={{whiteSpace:"normal"}}>{e.action}{e.detail?<span className="hint-s"> — {e.detail}</span>:null}</td></tr>)}
    </tbody></table></div>
    {d.entries.length>=n&&<button className="btn sm" style={{marginTop:10}} onClick={()=>setN(x=>x+50)}>Show more</button>}
  </>);
}

/* ── Run detail ───────────────────────────────────────────────────────── */
// A custom pipeline's run: each step and who did it, and the settings it ran with.
function RecipeRan({recipe,output}){
  const [catalog,setCatalog]=useState(null);
  useEffect(()=>{api("/api/recipes").then(d=>setCatalog(d.steps)).catch(()=>{});},[]);
  const set=Object.entries(recipe.settings||{}).flatMap(([b,v])=>Object.entries(v).map(([k,x])=>`${b} ${k}=${x??"automatic"}`));
  return <dl className="kv"><dt>Pipeline</dt><dd>Custom pipeline “{recipe.name}”</dd>
    <dt>Steps</dt><dd>{catalog?<StepChain steps={recipe.steps} catalog={catalog}/>:recipe.summary}</dd>
    <dt>Settings</dt><dd className="mono">{set.join(" · ")||"defaults"}</dd>
    <dt>Results</dt><dd className="mono">{output?`${output}/${recipe.folder}`:"See the log"}</dd></dl>;
}

function RunDetail({id,onLog,onBack}){
  const [d,setD]=useState(null);
  const [err,setErr]=useState("");
  const [showAll,setShowAll]=useState(false);
  useEffect(()=>{let t;setD(null);setErr("");
    const load=()=>api("/api/history/"+id).then(x=>{setD(x);
      if(!["done","failed","interrupted","detected","held","preempted"].includes(x.status)&&!t)t=setInterval(()=>{if(!document.hidden)load();},5000);
      else if(["done","failed","interrupted","detected","held","preempted"].includes(x.status)&&t){clearInterval(t);t=null;}})
      .catch(e=>setErr(e.message));
    load();return()=>t&&clearInterval(t);},[id]);
  if(err) return <div className="rise"><button className="btn sm" onClick={onBack}>← Back</button>
    <div style={{marginTop:16}}><Callout kind="red" icon={<Alert s={17}/>}>{err}</Callout></div></div>;
  if(!d) return <div className="skel" style={{height:300}}/>;
  const [say,k]=runSay(d.status), dt=prettyDate(d.date), ls=d.log_summary||{}, p=d.progress||{};
  const wells=ls.wells||[], conv=ls.conversion||[];
  const probs=wells.filter(w=>["failed","stopped"].includes(w.outcome));
  const shown=showAll?wells:wells.slice(0,60);
  const st=d.settings||{};
  const report=(d.outputs||[]).find(o=>o.report);
  return (<div className="rise">
    <button className="btn sm" onClick={onBack}>← Back</button>
    <div className="rd-h">
      <div><div className="rd-t">{dt.big} {dt.year}</div>
        <div className="hint">{prettyProject(d.project)} · {jobName(d.job)} · folder <span className="mono">{d.date}</span>
          {d.attempt>1&&` · run ${d.attempt} for this date`}{d.imported?" · imported from before history was kept":""}</div></div>
      <div className="acts" style={{alignItems:"center"}}>
        <span className={"stamp "+k} style={{fontSize:13}}>{say}</span>
        {report&&<a className="btn ink sm" target="_blank" rel="noopener" href={`/api/reports/view?path=${encodeURIComponent(report.path)}`}><Doc s={14}/> Report</a>}
        {!WELL_JOBS.includes(d.job)&&<FirstLookLink project={d.project}/>}
        {d.log&&<button className="btn sm" onClick={()=>onLog(d.log,`${dt.big} ${dt.year} · ${jobName(d.job)}`)}><Lines s={14}/> Log</button>}
      </div>
    </div>

    <div className="tally" style={{marginBottom:22}}>
      <div className="tal"><div className="tal-k">Started by</div><div className="rd-v">{d.started_by||"—"}</div>
        {d.created&&<div className="hint-s">{whenStarted(d.created)}{d.started_by_email?` · ${d.started_by_email}`:""}</div>}</div>
      <div className="tal"><div className="tal-k">Started</div><div className="rd-v">{d.started_at?ago(d.started_at):"—"}</div></div>
      <div className="tal"><div className="tal-k">{["done","failed","interrupted","held","preempted"].includes(d.status)?"Took":"Running for"}</div><div className="rd-v">{d.elapsed_s!=null?dur(d.elapsed_s):"—"}</div></div>
      <div className="tal"><div className="tal-k">Finished</div><div className="rd-v">{d.completed_at?ago(d.completed_at):"not yet"}</div></div>
      <div className="tal"><div className="tal-k">Wells</div><div className="rd-v">{WELL_JOBS.includes(d.job)?(p.total?p.done+" of "+p.total+" finished":"—"):d.job==="network"?
        `${(ls.counts||{}).complete||0} finished${(ls.counts||{}).earlier?` · ${ls.counts.earlier} analysed earlier`:""}${(ls.counts||{}).empty?` · ${ls.counts.empty} empty`:""}${probs.length?` · ${probs.length} problem${probs.length===1?"":"s"}`:""}`:((ls.summary||{}).wells??"—")}</div></div>
    </div>

    {d.error&&<div style={{marginBottom:18}}><Callout kind="red" icon={<Alert s={17}/>}><b>What went wrong:</b> {d.error}</Callout></div>}
    {d.live_detail&&<div style={{marginBottom:18}}><Callout kind="blue">{d.live_detail}</Callout></div>}

    {d.job==="network"&&!["done","failed","interrupted","held","preempted"].includes(d.status)&&<div className="sec">
      <div className="sec-h"><div className="sec-t">Progress</div></div>
      <div className="card"><div className="card-b">
        <div className="bar" style={{height:10}}><i style={{width:`${p.fraction!=null?Math.round(100*p.fraction):0}%`}}/></div>
        <div style={{marginTop:8}}>{p.total?<b>{p.done} of {p.total} wells done</b>:<b>{p.done||0} wells done</b>}
          {p.seconds_left!=null&&<span> · about {dur(p.seconds_left)} left</span>}
          {!p.expected_known&&<span className="hint-s"> · counting this date's wells…</span>}
          {d.last_output_age_s!=null&&<span className="hint-s"> · last activity {dur(d.last_output_age_s)} ago</span>}</div>
      </div></div></div>}

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Steps</div><div className="sec-d">What happened, in order</div></div>
      <div className="card"><div className="card-b"><ol className="tl">
        {(d.events||[]).length===0&&<li className="hint">No step record — this run happened before history was kept.</li>}
        {(d.events||[]).filter(e=>e.status||!HEARTBEAT.test(e.message||"")).map((e,i)=><li key={i} data-k={runSay(e.status)[1]}>
          <span className="tl-t">{e.time?new Date(e.time).toLocaleString():""}</span>
          <span>{e.status?<b>{runSay(e.status)[0]}</b>:null}{e.status&&e.message?" — ":""}{e.message}</span></li>)}
        {ls.conversion_summary&&<li data-k="ok"><span className="tl-t">NWB</span><span><b>Converted to NWB</b> — {ls.conversion_summary.converted} converted,
          {" "}{ls.conversion_summary.reused} reused, {ls.conversion_summary.failed} failed in {dur(ls.conversion_summary.seconds)}</span></li>}
        {ls.driver_seconds!=null&&<li data-k="ok"><span className="tl-t">Analysis</span><span><b>All wells analysed</b> in {dur(ls.driver_seconds)}</span></li>}
      </ol></div></div>
    </div>

    {d.job==="network"&&<div className="sec">
      <div className="sec-h"><div className="sec-t">Wells</div><div className="sec-d">{wells.length} well{wells.length===1?"":"s"} in the log</div></div>
      {wells.length===0?<div className="card"><div className="card-b hint">No wells started yet.</div></div>:
      <div className="card"><div className="card-b"><div className="tw"><table className="tbl"><thead><tr><th>Chip</th><th>Recording</th><th>Well</th>
        <th>Outcome</th><th>Step reached</th><th className="n">Spikes</th><th className="n">Took</th><th>Why</th></tr></thead><tbody>
        {shown.map((w,i)=>{const [s2,k2]=WELL_OUT[w.outcome]||[w.outcome,"wait"];return(
          <tr key={i}><td className="mono">{w.chip}</td><td className="mono">{w.run}</td><td>{+String(w.well).replace(/\D/g,"")+1}</td>
            <td><span className={"stamp "+k2}>{s2}</span></td><td className="hint-s">{w.phase}</td>
            <td className="n">{w.spikes!=null?w.spikes.toLocaleString():"—"}</td><td className="n">{w.seconds!=null?dur(w.seconds):"—"}</td>
            <td className="hint-s" style={{whiteSpace:"normal",maxWidth:320}}>{w.reason?plainWellError({error:w.reason,status:"failed"}):""}</td></tr>);})}
      </tbody></table></div>
      {wells.length>60&&<button className="btn sm" style={{marginTop:10}} onClick={()=>setShowAll(x=>!x)}>{showAll?"Show fewer":`Show all ${wells.length}`}</button>}
      </div></div>}
    </div>}

    {conv.length>0&&<div className="sec">
      <div className="sec-h"><div className="sec-t">NWB conversion</div></div>
      <div className="card"><div className="card-b"><div className="tw"><table className="tbl"><thead><tr><th>Chip</th><th>Recording</th><th>Well</th><th>Result</th><th className="n">Took</th><th>Why</th></tr></thead><tbody>
        {conv.map((c,i)=><tr key={i}><td className="mono">{c.chip}</td><td className="mono">{c.run}</td><td>{+String(c.well).replace(/\D/g,"")+1}</td>
          <td><span className={"stamp "+(c.outcome==="failed"?"bad":c.outcome==="not_recorded"?"wait":"ok")}>{c.outcome==="not_recorded"?"not in the file":c.outcome}</span></td>
          <td className="n">{c.seconds?dur(c.seconds):"—"}</td><td className="hint-s">{c.reason||""}</td></tr>)}
      </tbody></table></div></div></div></div>}

    <div className="sec">
      <div className="sec-h"><div className="sec-t">{WELL_JOBS.includes(d.job)?"Where to find results and logs":"What it produced"}</div></div>
      <div className="card"><div className="card-b">{(d.outputs||[]).length===0?<div className="hint">Nothing yet.</div>:
        <div className="outs">{d.outputs.map((o,i)=><div className="out" key={i}>
          <div><b>{o.label}</b> <span className="hint-s">{o.count} {o.unit}{o.bytes!=null?` · ${fmtBytes(o.bytes)}`:""}</span></div>
          <div className="mono hint-s" style={{wordBreak:"break-all"}}>{o.path}</div>
          {o.report&&<a className="btn sm" target="_blank" rel="noopener" href={`/api/reports/view?path=${encodeURIComponent(o.path)}`}><Ext s={13}/> Open</a>}
          {o.log&&<button className="btn sm" onClick={()=>onLog(o.path,`${dt.big} ${dt.year} · ${jobName(d.job)}`)}><Lines s={13}/> Open</button>}
          {o.maxwell&&<a className="btn sm" target="_blank" rel="noopener" href={`/api/maxwell/view?path=${encodeURIComponent(o.path)}`}><Ext s={13}/> Open</a>}
        </div>)}</div>}</div></div>
    </div>

    <div className="sec">
      <div className="sec-h"><div className="sec-t">Settings it ran with</div></div>
      <div className="card"><div className="card-b">
        {d.job==="custom"&&st.recipe?<RecipeRan recipe={st.recipe} output={d.output_dir}/>
          :d.job==="nextflow"?<dl className="kv"><dt>Pipeline</dt><dd>Nextflow</dd>
          <dt>Spike sorting</dt><dd>KiloSort 4{st.nextflow_ks4_batch_size?" · batch size "+st.nextflow_ks4_batch_size:""}</dd>
          <dt>Results</dt><dd className="mono">{d.output_dir||"See the log"}</dd></dl>
          :d.job==="axon"?<dl className="kv"><dt>Pipeline</dt><dd>Axonal tracking</dd>
          <dt>Spike sorting</dt><dd>KiloSort 4</dd>
          <dt>Results</dt><dd className="mono">{d.output_dir||"See the log"}</dd></dl>
          :isSorter(d.job)?<dl className="kv"><dt>Pipeline</dt><dd>MEA Orchestration, with a chosen sorter</dd>
          <dt>Spike sorting</dt><dd>{SORTER[d.job]}{d.job==="kilosort"&&Number(st.kilosort_dup_fix_ms)>0?" · spikes counted twice are removed":""}</dd>
          <dt>Results</dt><dd className="mono">{d.output_dir||"See the log"}</dd></dl>
          :Object.keys(st).length===0?<div className="hint">Not recorded for this run (it happened before history was kept).</div>:
        <dl className="kv">
          <dt>Spike sorting</dt><dd>{st.spike_sorting?"On":"Off (spike detection only)"}</dd>
          <dt>Converted to NWB first</dt><dd>{st.nwb_convert?`Yes (${st.nwb_compression==="maxwell"?"MaxWell compression":"standard compression"})`:"No"}</dd>
          <dt>Fast local disk</dt><dd>{st.stage_locally?`Yes — ${st.scratch_dir||"default folder"}`:"No"}</dd>
          <dt>Analyses at once</dt><dd>Network {st.max_concurrent_network} · Activity scan {st.max_concurrent_activity}</dd>
          <dt>Recordings from</dt><dd className="mono">{st.watch_dir}</dd>
          <dt>Results to</dt><dd className="mono">{st.output_dir}</dd>
        </dl>}
        {!WELL_JOBS.includes(d.job)&&d.command&&<details className="adv"><summary><span className="chev"><Chev s={14}/></span>Exact command</summary><Code text={d.command}/></details>}
      </div></div>
    </div>
  </div>);
}

/* ── App ──────────────────────────────────────────────────────────────── */
function App({user,onSignOut}){
  const [schema,setSchema]=useState(null);
  const [cfg,setCfg]=useState(null);
  const [status,setStatus]=useState(null);
  const [fatal,setFatal]=useState("");
  const VIEWS=["dashboard","progress","add","pipelines","reports","old","sorting","axons","settings"];
  const [tab,setTab]=useState(()=>{const h=location.hash.slice(1);
    if(VIEWS.includes(h))return h;
    try{const t=localStorage.getItem("mea-tab");return VIEWS.includes(t)?t:"dashboard";}catch(e){return"dashboard";}});
  // A run's detail page has its own address (#run/<id>) so Back works.
  const [initialLane,setInitialLane]=useState("standard");
  const [runId,setRunId]=useState(()=>location.hash.startsWith("#run/")?location.hash.slice(5):null);
  const [reports,setReports]=useState({});
  const [firstLook,setFirstLook]=useState({});   // {project: url of its first-look report}
  const [wells,setWells]=useState({});
  const [openW,setOpenW]=useState({});
  const [log,setLog]=useState(null);
  const [feed,setFeed]=useState([]);
  const [toasts,setToasts]=useState([]);
  const [busy,setBusy]=useState(false);
  const [confirmAsk,setConfirmAsk]=useState(null);
  const tid=useRef(0),seq=useRef(0),polling=useRef(false),openWRef=useRef({}),confirmRes=useRef(null);

  const toast=useCallback((t,m,k="ok")=>{const id=++tid.current;setToasts(x=>[...x,{id,t,m,k}]);
    setTimeout(()=>setToasts(x=>x.filter(y=>y.id!==id)),k==="error"?9000:4500);},[]);
  const ask=useCallback(a=>new Promise(res=>{confirmRes.current=res;setConfirmAsk(a);}),[]);
  const closeAsk=v=>{setConfirmAsk(null);confirmRes.current&&confirmRes.current(v);};

  useEffect(()=>{try{localStorage.setItem("mea-tab",tab);}catch(e){}
    if(!runId&&location.hash.slice(1)!==tab)history.replaceState(null,"","#"+tab);},[tab,runId]);
  useEffect(()=>{const h=()=>{const t=location.hash.slice(1);
    if(t.startsWith("run/")){setRunId(t.slice(4));window.scrollTo(0,0);return;}
    setRunId(null);if(VIEWS.includes(t)){setInitialLane(history.state?.lane||"standard");setTab(t);}};
    addEventListener("hashchange",h);addEventListener("popstate",h);
    return()=>{removeEventListener("hashchange",h);removeEventListener("popstate",h);};},[]);
  useEffect(()=>{openWRef.current=openW;},[openW]);

  useEffect(()=>{(async()=>{try{
    const [s,c]=await Promise.all([api("/api/schema"),api("/api/config")]);setSchema(s);setCfg(c);
  }catch(e){setFatal(e.message);}})();},[]);

  const loadReports=useCallback(()=>Promise.all([
    api("/api/reports").then(d=>{
      const m={};(d.reports||[]).forEach(r=>{m[`${r.project}/${r.label}`]=r;});setReports(m);}).catch(()=>{}),
    api("/api/first-look").then(d=>{
      const m={};(d.projects||[]).forEach(x=>{if(x.url)m[x.project]=x.url;});setFirstLook(m);}).catch(()=>{})]),[]);

  // Status every 3 s, one request at a time, never while the tab is hidden.
  const refresh=useCallback(async force=>{
    if(polling.current||(!force&&document.hidden))return;
    polling.current=true;
    try{
      await Promise.all([
        api("/api/status").then(setStatus).catch(()=>{}),
        api(`/api/logs?since=${seq.current}`).then(d=>{if(d.lines?.length){seq.current=d.last_seq;
          setFeed(a=>[...a,...d.lines].slice(-60));}}).catch(()=>{}),
      ]);
    }finally{polling.current=false;}
  },[]);
  useEffect(()=>{
    refresh(true);loadReports();
    const t=setInterval(()=>refresh(false),3000), r=setInterval(loadReports,60000);
    const v=()=>{if(!document.hidden){refresh(true);loadReports();}};
    document.addEventListener("visibilitychange",v);
    return()=>{clearInterval(t);clearInterval(r);document.removeEventListener("visibilitychange",v);};
  },[refresh,loadReports]);

  // Wells: fetched when opened; refreshed every 20 s only while that date is running.
  // One read per date at a time: on a busy results disk a read can take a
  // minute, and stacking more behind it only makes every one slower.
  const inFlight=useRef({});
  const fetchWells=useCallback(async(folder,logPath)=>{
    if(inFlight.current[folder])return;
    inFlight.current[folder]=true;
    try{
      const [d,lg]=await Promise.all([
        api(`/api/runs/checkpoints?path=${encodeURIComponent(folder)}`),
        logPath?api(`/api/runs/log?path=${encodeURIComponent(logPath)}&tail=1000000`).catch(()=>null):null]);
      const notes=lg?parseWellNotes(lg.lines||[]):{};
      setWells(w=>({...w,[folder]:{...d,wells:withEmptyWells(d.wells,notes),notes}}));}
    catch(e){setWells(w=>({...w,[folder]:{error:e.message}}));}
    finally{delete inFlight.current[folder];}
  },[]);
  const runningNet=useMemo(()=>(status?.runs||[]).filter(r=>r.job==="network"&&r.status==="running")
    .map(r=>[r.folder,r.log]),[status]);
  useEffect(()=>{
    runningNet.forEach(([f,l])=>fetchWells(f,l));
    const t=setInterval(()=>{if(!document.hidden)runningNet.forEach(([f,l])=>fetchWells(f,l));},20000);
    return()=>clearInterval(t);
  },[runningNet.map(x=>x[0]).join("|"),fetchWells]);

  // Log drawer: follows live while that job runs.
  const loadLog=useCallback(async(l)=>{
    try{const d=await api(`/api/runs/log?path=${encodeURIComponent(l.path)}&tail=600`);
        setLog(x=>x&&x.path===l.path?{...x,lines:d.lines,error:null}:x);}
    catch(e){setLog(x=>x&&x.path===l.path?{...x,error:e.message}:x);}
  },[]);
  const logLive=!!log&&(status?.runs||[]).some(r=>r.log===log.path&&r.status==="running");
  useEffect(()=>{if(!log||!logLive)return;const t=setInterval(()=>loadLog(log),4000);return()=>clearInterval(t);},[log?.path,logLive,loadLog]);

  const folders=useMemo(()=>{
    const m={};
    (status?.runs||[]).forEach(r=>{(m[r.folder]=m[r.folder]||{folder:r.folder,date:r.run,project:projectOf(r.folder),jobs:[]}).jobs.push(r);});
    return Object.values(m).sort((a,b)=>a.project.localeCompare(b.project)||b.date.localeCompare(a.date));
  },[status]);

  /* ------- early returns: every hook is above this line ------- */
  if(fatal) return (
    <div className="wrap"><div className="card rise" style={{maxWidth:560,margin:"12vh auto"}}><div className="card-b">
      <div className="sec-t" style={{color:"var(--red)"}}>Can’t reach the analysis server</div>
      <p className="hint">{fatal}</p><button className="btn ink" onClick={()=>location.reload()}>Try again</button>
    </div></div></div>);
  if(!schema||!cfg) return (
    <div className="wrap"><div className="skel" style={{height:50,width:300}}/>
      <div className="skel" style={{height:96,marginTop:30}}/><div className="skel" style={{height:260,marginTop:20}}/></div>);

  const runs=status?.runs||[];
  const active=(status?.active_jobs?.network||0)+(status?.active_jobs?.activity||0)+(status?.active_jobs?.nextflow||0)
    +(status?.active_jobs?.custom||0)+(status?.active_jobs?.axon||0)
    +(status?.active_jobs?.kilosort||0)+(status?.active_jobs?.lupin||0);
  const watching=!!status?.running;
  const projects=status?.projects||cfg.watch_dirs||[];
  const watchingN=projects.filter(p=>!p.paused).length;
  const tally={
    wait:folders.filter(f=>["dispatched","waiting","interrupted","detected","held","preempted"].includes(folderState(f.jobs))).length,
    run:folders.filter(f=>folderState(f.jobs)==="running").length,
    done:folders.filter(f=>folderState(f.jobs)==="done").length,
    bad:folders.filter(f=>folderState(f.jobs)==="failed").length,
  };

  const payload=()=>({
    driver_options:cfg.driver_options,h5_glob:cfg.h5_glob,assay_subfolder:cfg.assay_subfolder,
    run_network:!!cfg.run_network,run_activity:!!cfg.run_activity,activity_subfolder:cfg.activity_subfolder,
    activity_output_dir:cfg.activity_output_dir||"",activity_active_hz:Number(cfg.activity_active_hz),
    activity_figures:!!cfg.activity_figures,max_concurrent_network:Number(cfg.max_concurrent_network)||1,
    max_concurrent_activity:Number(cfg.max_concurrent_activity)||1,gpu_cooldown_seconds:Number(cfg.gpu_cooldown_seconds)||0,
    queue_poll_seconds:Number(cfg.queue_poll_seconds)||1,settle_seconds:Number(cfg.settle_seconds),
    poll_seconds:Number(cfg.poll_seconds),require_finished_marker:!!cfg.require_finished_marker,
    skip_settle_for_existing:!!cfg.skip_settle_for_existing,driver_python:cfg.driver_python||"",
    logs_in_output:cfg.logs_in_output!==false,stage_locally:!!cfg.stage_locally,scratch_dir:cfg.scratch_dir||"",
    stage_min_free_gb:Number(cfg.stage_min_free_gb)||200,copy_input_first:!!cfg.copy_input_first,dry_run:!!cfg.dry_run,
    ai_requirements:cfg.ai_requirements||"",auto_handoff:cfg.auto_handoff!==false,
    nwb_convert:!!cfg.nwb_convert,nwb_python:cfg.nwb_python||"",nwb_compression:cfg.nwb_compression||"gzip",
    backfill_enabled:!!cfg.backfill_enabled,backfill_sheet:cfg.backfill_sheet||"",
    backfill_min_free_gb:Number(cfg.backfill_min_free_gb??1000),
    ...("executor" in cfg?{executor:cfg.executor||"local",slurm_nodes:(cfg.slurm_nodes||[]).filter(n=>(n.node||"").trim()),
      slurm_nas_here:cfg.slurm_nas_here||"",slurm_cpus:Number(cfg.slurm_cpus)||8,slurm_mem_gb:Number(cfg.slurm_mem_gb)||32,
      slurm_hours:Number(cfg.slurm_hours)||24,slurm_max_jobs:Number(cfg.slurm_max_jobs)||1,slurm_gpu_node:cfg.slurm_gpu_node||""}:{}),
    ...("nextflow_enabled" in cfg?{nextflow_enabled:!!cfg.nextflow_enabled,nextflow_output_dir:cfg.nextflow_output_dir||"",
      nextflow_max_jobs:Number(cfg.nextflow_max_jobs)||1}:{}),
    ...("custom_enabled" in cfg?{custom_enabled:!!cfg.custom_enabled,custom_output_dir:cfg.custom_output_dir||""}:{}),
    ...("axon_enabled" in cfg?{axon_enabled:!!cfg.axon_enabled,axon_output_dir:cfg.axon_output_dir||""}:{}),
    ...("sorting_enabled" in cfg?{sorting_enabled:!!cfg.sorting_enabled,sorting_output_dir:cfg.sorting_output_dir||"",
      kilosort_dup_fix_ms:Number(cfg.kilosort_dup_fix_ms)||0}:{}),
  });
  const run_=async(fn,ok,m)=>{setBusy(true);try{await fn();if(ok)toast(ok,m);refresh(true);}
    catch(e){toast("That didn’t work",e.message,"error");}finally{setBusy(false);}};

  // Saving replaces the server's scheduler, so never while work is running.
  const save=()=>run_(()=>api("/api/config",{method:"POST",body:JSON.stringify(payload())}),"Settings saved");
  save.payload=payload;
  // Saving settings is refused while anything is in line or running.
  const inLine=runs.some(r=>["dispatched","queued","running"].includes(r.status));
  const dateList=fs=>fs.map(f=>{const d=prettyDate(f.date);return `${d.big} ${d.year}`;}).join(", ");
  const startWatch=async()=>{
    if(!watchingN){toast(projects.length?"Every project is paused":"No project to watch",
      projects.length?"Resume a project under Settings → Watched projects.":"Add one under Settings → Watched projects.","error");
      pickTab("settings");return;}
    // Starting picks interrupted dates up again; say which, and let them wait.
    const intr=folders.filter(f=>f.jobs.some(j=>j.status==="interrupted"));
    let hold=false;
    if(intr.length){
      const n=intr.length, s=n===1?"":"s";
      const a=await ask({title:`Continue ${n} interrupted date${s}?`,ok:n===1?"Continue it":"Continue them",
        alt:"Keep on hold",
        body:`${n===1?"This date was":"These dates were"} stopped before ${n===1?"it":"they"} finished: ${dateList(intr)}.\n\n`+
          `Continue ${n===1?"it":"them"} now, or keep ${n===1?"it":"them"} on hold and only watch for new dates. `+
          `Dates on hold can be resumed later from Progress.`});
      if(!a)return;
      hold=a==="alt";
    }
    run_(async()=>{
      if(!active&&!inLine) await api("/api/config",{method:"POST",body:JSON.stringify(payload())});
      await api("/api/watcher/start"+(hold?"?hold_interrupted=true":""),{method:"POST"});},
      "Watching for new recordings",hold?"Interrupted dates are on hold. New dates are picked up once copied.":
        "New dates are picked up automatically once copied.");
  };
  const onHold=async f=>{
    const dt=prettyDate(f.date), running=f.jobs.some(j=>j.status==="running");
    const paths=f.jobs.filter(j=>HOLDABLE.includes(j.status)).map(j=>j.path);
    if(!(await ask({title:`Put ${dt.big} on hold? · ${pipelineName(laneOf(f),f)}`,danger:running,ok:running?"Stop and hold":"Put on hold",
      body:running?"Its analysis is running and will be stopped now. Wells that already finished keep their results, "+
        "so resuming it later repeats only the well that was in progress.":
        "It will be taken off the queue and kept for later. Nothing is deleted. Press Resume on it when you want it analysed."})))return;
    run_(()=>api("/api/runs/hold",{method:"POST",body:JSON.stringify({paths})}),
      "On hold",`${dt.big} will not be analysed until you resume it.`);
  };
  const onPriority=(f,on)=>{const dt=prettyDate(f.date);
    const paths=f.jobs.filter(j=>j.line_position).map(j=>j.path);
    run_(()=>api("/api/runs/priority",{method:"POST",body:JSON.stringify({paths,priority:on})}),
      on?"Priority":"Regular",on?`${dt.big} goes ahead of every regular date still waiting.`:`${dt.big} is back in the regular line.`);};
  // A custom pipeline carries on with the recipe the date was added with.
  const sameRecipe=f=>laneOf(f)==="custom"?{recipe_id:f.jobs[0].recipe?.id,keep_recipe:true}:{};
  const onResume=f=>{const dt=prettyDate(f.date);
    run_(()=>api("/api/queue",{method:"POST",body:JSON.stringify({folders:[f.folder],lane:laneOf(f),...sameRecipe(f)})}),
      "Resumed",`${dt.big} is back in the queue.`);};
  const holdable=runs.filter(r=>HOLDABLE.includes(r.status));
  const resetQueue=async()=>{
    const c=sts=>holdable.filter(r=>sts.includes(r.status)).length, pl=n=>n===1?"":"s";
    const nRun=c(["running"]), nWait=c(["dispatched","queued"]), nInt=c(["interrupted","waiting"]);
    const lines=[nRun&&`• ${nRun} running analysis job${pl(nRun)} will be stopped now`,
      nWait&&`• ${nWait} waiting job${pl(nWait)} will be taken out of the queue`,
      nInt&&`• ${nInt} interrupted job${pl(nInt)} will be kept from resuming`,
      watching&&"• Watching for new recordings will be paused"].filter(Boolean);
    if(!(await ask({title:"Reset the queue?",danger:nRun>0,ok:"Reset queue",
      body:lines.join("\n")+"\n\nThese dates are put “On hold”: nothing starts them until you press Resume on them — "+
        "for example after switching off Network analysis in Settings to run only the activity scan.\n\n"+
        "Finished results are kept. Wells that already finished keep theirs too, so resuming repeats only the well in progress."})))return;
    run_(()=>api("/api/queue/reset",{method:"POST"}),"Queue reset",
      "Nothing will start until you resume a date or add recordings.");
  };
  const pauseWatch=()=>run_(()=>api("/api/watcher/stop",{method:"POST"}),
    "Paused","No new dates will be started. Analyses already running carry on.");
  const stopAll=async()=>{
    if(!(await ask({title:"Stop all analyses?",danger:true,ok:"Stop everything",
      body:`${active} analysis job${active===1?"":"s"} will be stopped now. Dates that were in progress will need to be analysed again.`})))return;
    run_(()=>api("/api/watcher/stop?cancel_running=true",{method:"POST"}),"Stopped","All analyses were stopped.");
  };
  const onWells=f=>{const o=!openW[f.folder];setOpenW(x=>({...x,[f.folder]:o}));
    const settled=folderState(f.jobs)==="done"&&wells[f.folder]&&!wells[f.folder].error;
    if(o&&!settled)fetchWells(f.folder,f.jobs.find(j=>j.job==="network")?.log);};
  const onLog=(f,own)=>{const j=(own?.log&&own)||f.jobs.find(x=>x.job==="network"&&x.log)||f.jobs.find(x=>x.log);if(!j)return;
    const dt=prettyDate(f.date);const l={path:j.log,title:`${dt.big} ${dt.year} · ${jobName(j.job)}`,lines:[]};
    setLog(l);loadLog(l);};
  const onAgain=async f=>{
    const dt=prettyDate(f.date);
    if(laneOf(f)!=="standard"){
      const name=pipelineName(laneOf(f),f);
      if(await ask({title:`Finish this date with ${name}?`,ok:"Finish the rest",
        body:`${laneOf(f)==="custom"?"It runs with the steps and settings it was added with. ":""}`+
          "Finished wells are kept; only the ones without complete results run."}))
        run_(()=>api("/api/queue",{method:"POST",body:JSON.stringify({folders:[f.folder],lane:laneOf(f),rerun:true,...sameRecipe(f)})}),
          "Added again",`${name} will check for missing wells.`);
      return;
    }
    const choice=await ask({title:`Analyse ${dt.big} again with MEA Orchestration?`,ok:"Finish the rest",alt:"Redo every well",
      body:"Finish the rest: wells that already have results keep them, and only the others are analysed. "
        +"Use this after a date was stopped or had problems.\n\n"
        +"Redo every well: every well is analysed again from the beginning and its results are replaced. "
        +"Use this after changing the settings. It takes as long as the first time."});
    if(!choice)return;
    const redo=choice==="alt";
    run_(async()=>{for(const j of f.jobs)await api("/api/runs/reset",{method:"POST",body:JSON.stringify({path:j.path})});
      await api("/api/queue",{method:"POST",body:JSON.stringify({folders:[f.folder],lane:"standard",rerun:true,redo})});},
      "Added again",redo?`Every well of ${dt.big} will be analysed again from the beginning.`
        :`${dt.big}: the wells without results will be analysed.`);
  };

  const openLogPath=(path,title)=>{const l={path,title,lines:[]};setLog(l);loadLog(l);};
  const pickTab=(k,lane="standard")=>{setInitialLane(lane);setRunId(null);setTab(k);history.pushState({lane},"","#"+k);};
  const TABS=[["dashboard","Dashboard"],["progress","Progress",folders.length],["add","Add recordings"],
    ...(cfg.custom_enabled?[["pipelines","Pipelines"]]:[]),
    ["reports","Reports",Object.keys(reports).length],["old","Master Sheet"],
    ...(cfg.sorting_enabled?[["sorting","Spike sorting"]]:[]),
    ...(cfg.axon_enabled?[["axons","Axonal tracking"]]:[]),["settings","Settings"]];
  return (<FirstLookCtx.Provider value={firstLook}>
    <div className="wrap">
      <h1 className="sr">MEA Bench — analysis control</h1>
      {PAGE_VERSION&&status?.app_version&&String(status.app_version)!==PAGE_VERSION&&
        <div className="stale" role="status">This page was updated on the server. Reload to see the newest version.
          <button className="btn ink sm" onClick={()=>location.reload()}><Again s={13}/> Reload</button></div>}
      <header className="top rise" style={{"--i":0}}>
        <div>
          <div className="brand"><Grid s={25}/> MEA Bench</div>
          <div className="brand-sub">Ben-Shalom Lab</div>
        </div>
        {cfg.dry_run&&<span className="test-mode">Test mode · No analyses will run</span>}
        <div className="grow"/>
        <div className="ctrl">
          <span className="livechip">
            <i className={"dot "+(active?"run":watching?"ok":"wait")}/>
            {active?<><b>{active}</b> analysing now</>:watching&&watchingN?`Watching ${watchingN} project${watchingN===1?"":"s"}`:"Idle"}
          </span>
          {watching
            ? <button className="btn" disabled={busy} onClick={pauseWatch}><Pause s={14}/> Pause watching</button>
            : <button className="btn" disabled={busy} onClick={startWatch} title="Automatically analyse new dates as they are copied in"><Play s={12}/> Watch for new</button>}
          {active>0&&<button className="btn red" disabled={busy} onClick={stopAll}><Stop s={12}/> Stop all</button>}
          <ThemeSwitch/>
          <span className="me" title={user.email}>{user.name}
            <button className="btn ghost sm" onClick={onSignOut}>Sign out</button></span>
        </div>
      </header>

      <nav className="tabs" role="tablist">
        {TABS.map(([k,l,n])=>(
          <button key={k} role="tab" className="tab" aria-selected={!runId&&tab===k} onClick={()=>pickTab(k)}>
            {l}{n?<span className="n">{n}</span>:null}</button>))}
      </nav>
      <div className="tabline"/>

      {runId&&<RunDetail id={runId} onLog={openLogPath} onBack={()=>{location.hash=tab;}}/>}
      {!runId&&tab==="dashboard"&&<Dashboard user={user} toast={toast} cfg={cfg} choose={lane=>pickTab(lane==="build"?"pipelines":"add",lane)}
        goReports={()=>pickTab("reports")} goProgress={()=>pickTab("progress")} goSettings={()=>pickTab("settings")} goMaster={()=>pickTab("old")}/>}
      {!runId&&tab==="progress"&&<>
        <div className="tally rise" style={{"--i":1}}>
          {[["wait","Waiting"],["run","Analysing"],["done","Done"],["bad","Need attention"]].map(([k,l])=>(
            <div className="tal" key={k} data-k={k} data-on={tally[k]>0}>
              <div className="tal-v">{status?tally[k]:"–"}</div><div className="tal-k">{l} <span className="hint-s">dates</span></div>
            </div>))}
        </div>
        {holdable.length>0&&<div className="qbar rise" style={{"--i":1}}>
          <button className="btn sm" disabled={busy} onClick={resetQueue}
            title="Stop and hold everything that has not finished, so you can decide what to run"><Again s={13}/> Reset queue</button>
        </div>}
        <Progress folders={folders} reports={reports} wells={wells} openW={openW}
                  onWells={onWells} onLog={onLog} onAgain={onAgain} onHold={onHold} onResume={onResume}
                  onPriority={onPriority} feed={feed} goAdd={()=>pickTab("add")}
                  cfg={cfg} host={status?.host} limits={status?.limits}/>
      </>}
      {!runId&&tab==="add"&&<AddRecordings initialLane={initialLane} projects={projects} cfg={cfg} toast={toast} ask={ask} onQueued={()=>{refresh(true);pickTab("progress");}}
                                           goPipelines={()=>pickTab("pipelines")}/>}
      {!runId&&tab==="pipelines"&&<Pipelines cfg={cfg} toast={toast} ask={ask} goAdd={l=>pickTab("add",l)}/>}
      {!runId&&tab==="reports"&&<AiReport cfg={cfg} reports={reports} toast={toast}/>}
      {!runId&&tab==="old"&&<OldProjects user={user} toast={toast} goSettings={()=>setTab("settings")} reports={reports}
                                              host={status?.host}/>}
      {!runId&&tab==="sorting"&&<Sorting user={user} cfg={cfg} toast={toast} ask={ask} goAdd={()=>pickTab("add","sorters")}
                                         goProgress={()=>pickTab("progress")}/>}
      {!runId&&tab==="axons"&&<Axons user={user} cfg={cfg} toast={toast} ask={ask} goAdd={()=>pickTab("add","axon")}
                                     goProgress={()=>pickTab("progress")}/>}
      {!runId&&tab==="settings"&&<Settings cfg={cfg} setCfg={setCfg} schema={schema} shared={active>0||inLine} onSave={save} busy={busy} toast={toast}
                                            ask={ask} user={user} projects={projects} watching={watching} onProjects={()=>refresh(true)}/>}

      <div className="foot"><span>MEA Bench</span><span>·</span><span>recordings are only ever read, never changed</span></div>

      {log&&<LogDrawer log={log} live={logLive} onClose={()=>setLog(null)}/>}
      <Confirm ask={confirmAsk} onClose={closeAsk}/>
      <Toasts items={toasts} close={id=>setToasts(t=>t.filter(x=>x.id!==id))}/>
    </div></FirstLookCtx.Provider>);
}

/* ── Signing in ───────────────────────────────────────────────────────── */
function Login({onIn}){
  const [name,setName]=useState(()=>{try{return localStorage.getItem("mea-name")||"";}catch(e){return"";}});
  const [email,setEmail]=useState(()=>{try{return localStorage.getItem("mea-email")||"";}catch(e){return"";}});
  const [err,setErr]=useState("");
  const [busy,setBusy]=useState(false);
  const go=async e=>{e.preventDefault();setErr("");setBusy(true);
    try{const r=await api("/api/login",{method:"POST",body:JSON.stringify({name,email})});
      try{localStorage.setItem("mea-name",name);localStorage.setItem("mea-email",email);}catch(x){}
      onIn(r.user);}
    catch(x){setErr(x.message);}finally{setBusy(false);}};
  return (<div className="wrap"><div className="card rise login" style={{maxWidth:440,margin:"12vh auto"}}><div className="card-b">
    <div className="brand"><Grid s={25}/> MEA Bench</div>
    <div className="brand-sub" style={{marginBottom:20}}>Ben-Shalom Lab</div>
    <form onSubmit={go} noValidate>
      <label className="f"><span className="f-l">Your name</span>
        <input className="inp" name="name" autoComplete="name" value={name} onChange={e=>setName(e.target.value)} autoFocus/></label>
      <label className="f"><span className="f-l">Email</span>
        <input className="inp" name="email" type="email" autoComplete="email" value={email} onChange={e=>setEmail(e.target.value)}/></label>
      <div className="hint-s" style={{margin:"4px 0 14px"}}>No password. Your name is shown on every analysis you start, so others know whose it is.</div>
      {err&&<div style={{marginBottom:12}}><Callout kind="red" icon={<Alert s={16}/>}>{err}</Callout></div>}
      <button className="btn ink" type="submit" disabled={busy}>{busy?<span className="spin"/>:null} Sign in</button>
    </form>
  </div></div></div>);
}

function Root(){
  const [user,setUser]=useState(undefined);          // undefined: still asking
  const [err,setErr]=useState("");
  useEffect(()=>{api("/api/me").then(r=>setUser(r.user||null)).catch(e=>setErr(e.message));
    const out=()=>setUser(null);addEventListener("mea-signed-out",out);
    return()=>removeEventListener("mea-signed-out",out);},[]);
  const signOut=async()=>{try{await api("/api/logout",{method:"POST"});}catch(e){}setUser(null);};
  if(err) return (<div className="wrap"><div className="card rise" style={{maxWidth:560,margin:"12vh auto"}}><div className="card-b">
      <div className="sec-t" style={{color:"var(--red)"}}>Can’t reach the analysis server</div>
      <p className="hint">{err}</p><button className="btn ink" onClick={()=>location.reload()}>Try again</button></div></div></div>);
  if(user===undefined) return <div className="wrap"><div className="skel" style={{height:50,width:300}}/></div>;
  if(!user) return <Login onIn={setUser}/>;
  return <App key={user.email} user={user} onSignOut={signOut}/>;
}

ReactDOM.createRoot(document.getElementById("root")).render(<Root/>);
