// AI report tab: each project's first-look report (built after every export)
// with Open and Rebuild, the reason when it failed, and its settings. Elsewhere
// (Progress, Master Sheet): a First look button beside every basic Report button,
// once that project's first-look report is built.
//
//   node first_look_ui.js

const fs=require('fs'); const path=require('path'); const {JSDOM}=require('jsdom');
const code=fs.readFileSync(path.join(__dirname,'..','orchestration','static','app.js'),'utf8');

const P='SYNGAP1_T3_C1_08092024', Q='B6J_09092026_PVS';
const REPORTS=[{project:P,label:'240909',path:'/out/'+P+'/AI_HANDOFF/x_240909/report/report.html',built:'2026-12-10T15:00'},
               {project:Q,label:'260929',path:'/out/'+Q+'/AI_HANDOFF/x_260929/report/report.html',built:'2026-12-10T14:00'}];
const SETTINGS={dir:'/w/MEA_Bench_Reports',config:'/w/MEA_Bench_Reports/config.env',python:'/w/mea-report-venv/bin/python',
                reports_root:'/mnt/Vol20tb2/mea_reports',problems:[]};

function page(firstLook,hash='reports',extra={}){
  const dom=new JSDOM('<!DOCTYPE html><div id="root"></div>',{runScripts:'dangerously',pretendToBeVisual:true,url:'http://localhost:8000/#'+hash});
  const w=dom.window;
  global.window=w; global.document=w.document; global.navigator=w.navigator;
  global.HTMLElement=w.HTMLElement; global.Element=w.Element;
  global.requestAnimationFrame=w.requestAnimationFrame; global.cancelAnimationFrame=w.cancelAnimationFrame;
  const posts=[];
  const data={
   '/api/status':{running:false,runs:[],counts:{},events:[],candidates:[],scanning:false,resumable:0,projects:[],
     output_dir:'/out',enabled_jobs:['network'],limits:{network:1},active_jobs:{}},
   '/api/config':{env:{},watch_dirs:[],driver_options:{output_dir:'/out'},run_network:true,run_activity:false,
     max_concurrent_network:1,max_concurrent_activity:2,settle_seconds:600,poll_seconds:30,auto_handoff:true},
   '/api/schema':{groups:[]},'/api/queue':{batches:[],queued:[],skipped:[]},'/api/handoff':{state:'idle'},
   '/api/overview':{running:[],attention:[],recent:[],counts:{},limits:{network:1},active_jobs:{},watching:false,projects:[]},
   '/api/system':{ready:false},'/api/history':{total:0,runs:[],projects:[]},'/api/reports':{reports:REPORTS},'/api/logs':{lines:[]},
   '/api/audit':{entries:[]},'/api/me':{user:{id:1,name:'Test Person',email:'test@lab.org'}},
   '/api/first-look':firstLook,'/api/first-look/settings':firstLook,
   ...extra,
  };
  w.fetch=(u,opt)=>{const p=String(u).split('?')[0];
    if(opt&&opt.method==='POST') posts.push({p,body:JSON.parse(opt.body||'{}')});
    const body=(opt&&opt.method==='POST'&&!data[p])?{ok:true}:(data[p]??{});
    return Promise.resolve({ok:true,status:200,json:()=>Promise.resolve(body),text:()=>Promise.resolve(JSON.stringify(body))});};
  w.React=require('react'); w.ReactDOM=require('react-dom/client');
  const errors=[];
  w.addEventListener('error',e=>errors.push(e.error?.stack||e.message));
  const el=w.document.createElement('script'); el.textContent=code; w.document.body.appendChild(el);
  const txt=()=>w.document.getElementById('root').textContent||'';
  const btn=re=>[...w.document.querySelectorAll('button')].find(b=>re.test((b.textContent||'').trim()));
  const click=el=>el.dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
  return {w,posts,errors,txt,btn,click};
}
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const fails=[];
const check=(ok,what)=>{console.log((ok?'  ok   ':'  FAIL ')+what); if(!ok) fails.push(what);};

(async()=>{
  const orig=console.error;
  console.error=(...a)=>{const s=a.join(' '); if(!/not wrapped in act|^Warning:/.test(s)) orig(s.slice(0,300));};

  // Switched on: P was built, Q failed with a configuration problem.
  const on=page({enabled:true,...SETTINGS,projects:[
    {project:P,state:'done',finished:new Date(Date.now()-3600e3).toISOString(),seconds:437,
     report:'/mnt/Vol20tb2/mea_reports/'+P+'/report.html',url:'/api/first-look/view/'+P+'/report.html'},
    {project:Q,state:'failed',error:'Configuration or input problem: no run tags under RAW_DATA_ROOT',exit:2}]});
  await wait(1500);
  const lines=[...on.w.document.querySelectorAll('.line')].filter(l=>/First look/.test(l.textContent));
  check(lines.length===2, 'a first-look line under each project');
  const open=[...on.w.document.querySelectorAll('a')].find(a=>a.getAttribute('href')==='/api/first-look/view/'+P+'/report.html');
  check(!!open&&open.getAttribute('target')==='_blank', 'the built report opens in a new tab');
  check(/Built 1 h ago in 7 min/.test(lines[0]?.textContent||''), 'when it was built and how long it took');
  check(/no run tags under RAW_DATA_ROOT/.test(lines[1]?.textContent||''), 'a failed build says why');
  const rebuild=[...lines[0].querySelectorAll('button')].find(b=>/Rebuild/.test(b.textContent));
  on.click(rebuild); await wait(300);
  check(on.posts.some(x=>x.p==='/api/first-look/run'&&x.body.project===P), 'Rebuild asks for that project');
  check(on.w.document.getElementById('fl-dir')?.value===SETTINGS.dir, 'its settings show the report folder');
  check(/mea_reports/.test(on.txt()), 'and where the reports are written');
  on.click(on.btn(/Save first-look settings/)); await wait(300);
  const saved=on.posts.find(x=>x.p==='/api/first-look/settings');
  check(saved&&saved.body.enabled===true&&saved.body.config===SETTINGS.config, 'saving sends the four settings');
  check(on.errors.length===0, 'no page errors');

  // Switched off and never built: no first-look line, only its settings.
  const off=page({enabled:false,dir:'',config:'',python:'',reports_root:'',problems:['Give the MEA_Bench_Reports folder: the one that holds run.sh.'],projects:[]});
  await wait(1500);
  check(![...off.w.document.querySelectorAll('.line')].some(l=>/First look/.test(l.textContent)), 'off: no first-look lines');
  check(!/Give the MEA_Bench_Reports folder/.test(off.txt()), 'off: no complaint about missing settings');
  check(!!off.w.document.getElementById('fl-on'), 'off: the switch is there to turn it on');
  check(off.errors.length===0, 'no page errors');

  // Progress and the Master Sheet: First look beside Report, for P only (Q has none built).
  const NAS='/nas/raw_data/rbs_maxtwo_desktop/hd';
  const built={enabled:true,...SETTINGS,projects:[{project:P,state:'done',url:'/api/first-look/view/'+P+'/report.html'},
                                                  {project:Q,state:'failed',error:'x'}]};
  const firstLooks=d=>[...d.w.document.querySelectorAll('a')].filter(a=>/First look/.test(a.textContent));
  const run=(proj,date)=>({path:`${NAS}/${proj}/${proj}/${date}::network`,folder:`${NAS}/${proj}/${proj}/${date}`,run:date,
                           job:'network',status:'done',duration_s:600});
  const prog=page(built,'progress',{'/api/status':{running:false,runs:[run(P,'240909'),run(Q,'260929')],counts:{},events:[],
    candidates:[],scanning:false,resumable:0,projects:[],output_dir:'/out',enabled_jobs:['network'],limits:{network:1},active_jobs:{}}});
  await wait(1500);
  check(firstLooks(prog).length===1&&firstLooks(prog)[0].getAttribute('href')==='/api/first-look/view/'+P+'/report.html',
        'Progress: First look beside the Report of a date of P, not of Q');
  check(prog.errors.length===0, 'no page errors');

  const done=(proj,date)=>({path:`${NAS}/${proj}/${proj}/${date}`,project:proj,date,state:'done',finished:new Date().toISOString()});
  const old=page(built,'old',{'/api/backfill':{enabled:true,status:'ready',paused_by:null,reading:false,sheet:'/x.xlsx',
      counts:{done:2},total:2,running:[],next:[],failed:[],rows_without_dates:[],first:[],skip:[]},
    '/api/backfill/dates':{total:2,dates:[done(P,'240909'),done(Q,'260929')]},'/api/backfill/projects':{projects:[]}});
  await wait(1500);
  const rows=[...old.w.document.querySelectorAll('tr')].filter(r=>/240909|260929|Sep|2024|2026/.test(r.textContent)&&r.querySelector('a'));
  check(rows.some(r=>/First look/.test(r.textContent)&&/Report/.test(r.textContent)), 'Master Sheet: a done date of P has both Report and First look');
  check(rows.filter(r=>/First look/.test(r.textContent)).every(r=>r.querySelector('a[href*="'+P+'"]')), 'Master Sheet: First look only for P');
  check(old.errors.length===0, 'no page errors');

  console.log(fails.length?`\n${fails.length} failed`:'\nall passed');
  process.exit(fails.length?1:0);
})();
