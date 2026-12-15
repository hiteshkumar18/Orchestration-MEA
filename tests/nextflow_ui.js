// Nextflow with KiloSort as a second lane: the Pipeline choice when dates
// are added by hand, and its switch under Where analyses run.
//
//   node nextflow_ui.js

const fs=require('fs'); const path=require('path'); const {JSDOM}=require('jsdom');
const code=fs.readFileSync(path.join(__dirname,'..','orchestration','static','app.js'),'utf8');

const LAB='/nas/BenShalomLab';
const B6J=LAB+'/B6J_09092026_PVS/B6J_09092026_PVS', IPN=LAB+'/IPN_Organoids_08142026_PVS/IPN_Organoids_08142026_PVS';
const OLD=LAB+'/Old_2025/Old_2025';
const PROJECTS=[
  {path:B6J,name:'B6J_09092026_PVS',added_by:'Ana',added_by_email:'ana@lab.org',added_at:'2026-11-01T10:00:00Z',paused:false,
   exists:true,dates_found:13,dates_tracked:3,counts:{done:2,running:1},last_checked:new Date().toISOString()},
  {path:IPN,name:'IPN_Organoids_08142026_PVS',added_by:'Test Person',added_by_email:'test@lab.org',added_at:'2026-11-02T10:00:00Z',
   paused:false,exists:true,dates_found:4,dates_tracked:1,counts:{dispatched:1},last_checked:new Date().toISOString()},
  {path:OLD,name:'Old_2025',added_by:'Ana',added_by_email:'ana@lab.org',added_at:'',paused:true,exists:true,
   dates_found:null,dates_tracked:0,counts:{}},
];
const RUNS=[
  {path:B6J+'/260929::network',folder:B6J+'/260929',run:'260929',job:'network',status:'running',started_by:'Ana'},
  {path:IPN+'/260825::network',folder:IPN+'/260825',run:'260825',job:'network',status:'dispatched',line_position:2,
   detail:'queued — waiting for a free network slot',started_by:'Test Person',priority:false},
  {path:IPN+'/260826::network',folder:IPN+'/260826',run:'260826',job:'network',status:'dispatched',line_position:1,
   detail:'queued — waiting for a free network slot',started_by:'Ana',priority:true},
];

function page(hash,cfg,runs=[]){
  const idle=!runs.length;
  const dom=new JSDOM('<!DOCTYPE html><div id="root"></div>',{runScripts:'dangerously',pretendToBeVisual:true,url:'http://localhost:8766/#'+hash});
  const w=dom.window;
  global.window=w; global.document=w.document; global.navigator=w.navigator;
  global.HTMLElement=w.HTMLElement; global.Element=w.Element;
  global.requestAnimationFrame=w.requestAnimationFrame; global.cancelAnimationFrame=w.cancelAnimationFrame;
  const posts=[];
  const data={
   '/api/status':{running:true,runs,counts:{},events:[],candidates:[],scanning:false,resumable:0,projects:PROJECTS,
     output_dir:'/out',enabled_jobs:['network'],limits:{network:1},active_jobs:idle?{}:{network:1}},
   '/api/config':{env:{},watch_dirs:PROJECTS.map(({path,added_by,added_by_email,added_at,paused})=>({path,added_by,added_by_email,added_at,paused})),
     driver_options:{output_dir:'/out',skip_spikesorting:true},run_network:true,run_activity:false,max_concurrent_network:1,
     max_concurrent_activity:2,settle_seconds:600,poll_seconds:30,stage_locally:true,scratch_dir:'/ssd',stage_min_free_gb:200,
     cluster_ready:true,slurm_client:'/usr/local/bin/mea-slurm',...(cfg||{})},
   '/api/schema':{groups:[]},'/api/queue':{batches:[],queued:[{path:B6J+'/260929',job:'network'}],skipped:[]},'/api/handoff':{state:'idle'},
   '/api/overview':{running:[],attention:[],recent:[],counts:{},limits:{network:1},active_jobs:{network:1},watching:true,projects:PROJECTS},
   '/api/system':{ready:false},'/api/history':{total:0,runs:[],projects:[]},'/api/reports':{reports:[]},'/api/logs':{lines:[]},
   '/api/audit':{entries:[]},'/api/me':{user:{id:1,name:'Test Person',email:'test@lab.org'}},
   '/api/browse':{path:B6J,parent:LAB,entries:[{name:'260929',path:B6J+'/260929',is_run:true,recordings:4,finished:true}]},
   '/api/queue/inspect':{folders:[]},
   '/api/projects/check':{ok:false,kind:'lab',path:LAB,dates:0,problems:[],
     say:'This folder holds 2 projects, not recording dates. Pick one project to watch.',suggestions:[B6J,LAB+'/New_11012026/New_11012026']},
  };
  w.fetch=(u,opt)=>{const p=String(u).split('?')[0];
    if(opt&&opt.method==='POST') posts.push({p,body:JSON.parse(opt.body||'{}')});
    if(p==='/api/queue'&&opt?.method==='POST'){
      const {lane}=JSON.parse(opt.body);
      data[p].queued=(lane==='both'?['network','nextflow']:[lane==='nextflow'?'nextflow':'network']).map(job=>({path:B6J+'/260929',job}));
    }
    const body=(opt&&opt.method==='POST'&&!data[p])?{ok:true}:(data[p]??{});
    return Promise.resolve({ok:true,status:200,json:()=>Promise.resolve(body),text:()=>Promise.resolve(JSON.stringify(body))});};
  w.React=require('react'); w.ReactDOM=require('react-dom/client');
  const errors=[];
  w.addEventListener('error',e=>errors.push(e.error?.stack||e.message));
  const el=w.document.createElement('script'); el.textContent=code; w.document.body.appendChild(el);
  const txt=()=>(w.document.getElementById('root').textContent||'')+(w.document.querySelector('.modal')?.textContent||'');
  const btn=re=>[...w.document.querySelectorAll('button')].find(b=>re.test((b.textContent||'').trim()));
  const click=el=>el.dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
  return {w,posts,errors,txt,btn,click};
}
const safelyNamed=page=>!/varda/i.test(page.txt());
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const fails=[];
const check=(ok,what)=>{console.log((ok?'  ok   ':'  FAIL ')+what); if(!ok) fails.push(what);};
const ON={executor:'slurm',nextflow_enabled:true,nextflow_output_dir:'/out-nf',nextflow_max_jobs:1,nextflow_problems:[]};

(async()=>{
  const orig=console.error;
  console.error=(...a)=>{const s=a.join(' '); if(!/not wrapped in act|^Warning:/.test(s)) orig(s.slice(0,300));};

  // Off: no choice, and dates go to the Bench's own analysis.
  const a=page('add'); await wait(1500);
  a.click(a.w.document.querySelector('.tile input[type=checkbox]')); await wait(200);
  check(!a.w.document.querySelector('select[aria-label=Pipeline]'), 'off: no Pipeline choice');
  a.click(a.btn(/Analyse 1 date/)); await wait(500);
  check(a.posts.find(x=>x.p==='/api/queue')?.body.lane==='standard', 'off: added for the Bench');

  // On: MEA Orchestration by default; Nextflow when chosen.
  const b=page('add',ON); await wait(1500);
  const sel=b.w.document.querySelector('select[aria-label=Pipeline]');
  check(sel&&sel.value==='standard', 'on: a Pipeline choice, MEA Orchestration by default');
  sel.value='nextflow'; sel.dispatchEvent(new b.w.Event('change',{bubbles:true})); await wait(100);
  check(b.txt().includes('with KiloSort')&&safelyNamed(b),'Nextflow names KiloSort in the date picker');
  check(b.posts.filter(x=>x.p==='/api/queue/inspect').at(-1)?.body.lane==='nextflow'&&
        b.posts.filter(x=>x.p==='/api/browse').length===1,'switching pipelines checks the selected pipeline without browsing again');
  b.click(b.w.document.querySelector('.tile input[type=checkbox]')); await wait(200);
  b.click(b.btn(/Analyse 1 date/)); await wait(500);
  check(b.posts.find(x=>x.p==='/api/queue')?.body.lane==='nextflow', 'on: added for Nextflow when chosen');
  check(b.w.document.body.textContent.includes('for Nextflow'), 'and says so');

  // On but not ready: Nextflow cannot be chosen, and the reason is given.
  const c=page('add',{...ON,nextflow_problems:['No Nextflow setup at /x (mea_env.sh).']}); await wait(1500);
  c.click(c.w.document.querySelector('.tile input[type=checkbox]')); await wait(200);
  const opts=[...(c.w.document.querySelector('select[aria-label=Pipeline]')?.options||[])];
  check(opts.length===3&&opts.filter(o=>o.disabled).map(o=>o.value).join()==='nextflow,both', 'not ready: only MEA Orchestration can be chosen');
  check((c.w.document.querySelector('select[aria-label=Pipeline]')?.closest('label')?.title||'').includes('mea_env.sh'), 'and the reason is shown');

  // Settings: the switch is there with the cluster, and its folder is saved.
  const s=page('settings',ON); await wait(1500);
  check(s.txt().includes('Nextflow uses KiloSort')&&safelyNamed(s),'Nextflow names KiloSort in Settings');
  check(s.txt().includes('Offer Nextflow'), 'settings: the Nextflow switch, with the cluster');
  check(s.w.document.getElementById('cl-nfout')?.value==='/out-nf', 'settings: its results folder');
  s.click(s.btn(/Save settings/)); await wait(500);
  const saved=s.posts.find(x=>x.p==='/api/config')?.body;
  check(saved&&saved.nextflow_enabled===true&&saved.nextflow_output_dir==='/out-nf'&&saved.nextflow_max_jobs===1, 'settings: saved with the rest');
  const l=page('settings',{executor:'local',nextflow_enabled:false}); await wait(1500);
  check(!l.txt().includes('Offer Nextflow'), 'settings: not shown without the cluster');

  const home=page('dashboard',ON), bad=page('dashboard',{...ON,nextflow_problems:['Cannot start']});
  const nf={...RUNS[0],path:B6J+'/260929::nextflow',job:'nextflow',status:'held',run_id:7,log:'nf.log'};
  const progress=page('progress',ON,[RUNS[0],nf]);
  await wait(1200);
  check(safelyNamed(home)&&!/varda/i.test(code),'no personal name in pipeline labels or details');
  check(home.txt().includes('MEA Orchestration')&&home.w.document.querySelector('.pipe.nf .pipe-tag')?.textContent==='KiloSort'&&
        home.w.document.querySelector('option[value=nextflow]')?.textContent==='Nextflow','home and history name both pipelines');
  check(bad.w.document.querySelector('.pipe.nf')?.disabled&&bad.txt().includes('Cannot start')&&!bad.btn(/Use both/),
        'unavailable pipeline cannot be selected from home');
  home.click(home.btn(/Use both pipelines/)); await wait(300);
  check(home.w.document.querySelector('[aria-label=Pipeline]')?.value==='both','home carries both pipelines to the date picker');
  home.click(home.w.document.querySelector('.tile input[type=checkbox]')); await wait(150);
  home.click(home.btn(/Analyse 1 date/)); await wait(400);
  check(home.posts.find(x=>x.p==='/api/queue')?.body.lane==='both','both pipelines submitted together');
  const rows=[...progress.w.document.querySelectorAll('.line')];
  const row=rows.find(el=>el.textContent.includes('Nextflow'));
  check(rows.length===2&&row&&!row.textContent.includes('Wells')&&!row.textContent.includes('Report')&&
        row.textContent.includes('Log')&&row.textContent.includes('Details'),'same date gets separate controls and results');
  progress.click(progress.btn(/Resume/)); await wait(300);
  check(progress.posts.find(x=>x.p==='/api/queue')?.body.lane==='nextflow','resume sends only Nextflow');
  progress.click(row.querySelector('[aria-label="Analyse again"]')); await wait(200);
  progress.click(progress.btn(/Finish the rest/)); await wait(400);
  const retry=progress.posts.filter(x=>x.p==='/api/queue').at(-1)?.body;
  check(retry?.lane==='nextflow'&&retry.rerun,'retry only checks for unfinished Nextflow wells');
  check(![a,b,c,s,l,home,bad,progress].some(x=>x.errors.length), 'no page errors');
  console.error=orig;
  console.log(fails.length?`\n${fails.length} FAILED`:'\nall passed');
  process.exit(fails.length?1:0);
})();
