// The Old projects tab and its switch in Settings.
//
//   node old_projects_ui.js
//
// The bench works through every date on the lab's master sheet when nobody
// needs it. The tab says whether it is on and why it is waiting, what runs
// now, what comes next, what failed (with Try again), every date, and the
// sheet's rows that have no dates. Stop all pauses it; Carry on undoes that.

const fs=require('fs'); const path=require('path'); const {JSDOM}=require('jsdom');
const code=fs.readFileSync(path.join(__dirname,'..','orchestration','static','app.js'),'utf8');
const NAS='/mnt/benshalom-nas/raw_data/rbs_maxtwo_desktop/harddisk20tb';

function page(hash,backfill){
  const dom=new JSDOM('<!DOCTYPE html><div id="root"></div>',{runScripts:'dangerously',pretendToBeVisual:true,url:'http://localhost:8000/#'+hash});
  const w=dom.window;
  w.scrollTo=()=>{};
  global.window=w; global.document=w.document; global.navigator=w.navigator;
  global.HTMLElement=w.HTMLElement; global.Element=w.Element;
  global.requestAnimationFrame=w.requestAnimationFrame; global.cancelAnimationFrame=w.cancelAnimationFrame;
  const sent=[];
  const date=(d,p,state,detail)=>({path:`${NAS}/${p}/${p}/${d}`,project:p,date:d,state,detail});
  const data={
   '/api/status':{running:false,runs:[],counts:{},events:[],candidates:[],scanning:false,
     resumable:0,watch_dir:'/in',output_dir:'/out',enabled_jobs:['network','activity'],limits:{}},
   '/api/config':{env:{},watch_dir:'/in',driver_options:{output_dir:'/out',clean_up:true,skip_spikesorting:true},
     run_network:true,run_activity:true,max_concurrent_network:2,max_concurrent_activity:2,gpu_cooldown_seconds:5,
     queue_poll_seconds:2,settle_seconds:600,poll_seconds:30,logs_in_output:true,stage_locally:false,
     scratch_dir:'',stage_min_free_gb:200,activity_active_hz:0.05,h5_glob:'data.raw.h5',driver_python:'',
     backfill_enabled:false,backfill_sheet:'/mnt/benshalom-nas/raw_data/MaxTwo_Project_Master_Sheet_VERIFIED.xlsx',
     backfill_min_free_gb:1000},
   '/api/schema':{groups:[]},'/api/env':{},'/api/queue':{batches:[]},'/api/handoff':{state:'idle'},
   '/api/overview':{running:[],attention:[],recent:[],counts:{},limits:{network:2},active_jobs:{network:1},
     master:{enabled:true,status:'ready',paused_by:null,total:1077,counts:{done:40,nothing:33,waiting:1000,failed:2},
       first:['SPTAN1_2_09062023'],skip:['Test_Paula'],
       running:[{id:'r9',status:'running',date:'230906',project:'SPTAN1_2_09062023',job:'network',started_by:'Master sheet',
                 progress:{done:2,total:6,fraction:0.33},elapsed_s:600}],
       paused:[{project:'IPN',date:'240601',job:'network'}],
       next:[{path:`${NAS}/SPTAN1_2_09062023/SPTAN1_2_09062023/230907`,project:'SPTAN1_2_09062023',sheet_name:'SPTAN1_2_09062023',date:'230907',state:'waiting'}]}},
   '/api/system':{ready:false},
   '/api/history':{total:0,runs:[],projects:[]},'/api/reports':{reports:[]},'/api/logs':{lines:[]},'/api/picker':{},
   '/api/me':{user:{id:1,name:'Test Person',email:'test@lab.org'}},
   '/api/backfill':{enabled:true,status:'paused by Ana (Stop all)',paused_by:'Ana (Stop all)',reading:false,
     sheet:'/mnt/benshalom-nas/raw_data/MaxTwo_Project_Master_Sheet_VERIFIED.xlsx',last_read:new Date().toISOString(),
     read_error:null,sheet_rows:305,maxtwo_rows:206,total:1077,min_free_gb:1000,
     counts:{done:40,waiting:1000,paused:1,running:1,failed:2,nothing:33},
     running:[{key:`${NAS}/CDKL5_T2/CDKL5_T2/250115::network`,folder:`${NAS}/CDKL5_T2/CDKL5_T2/250115`,project:'CDKL5_T2',
       date:'250115',job:'network',status:'running',detail:'old project from the master sheet'},
      {key:`${NAS}/IPN/IPN/240601::network`,folder:`${NAS}/IPN/IPN/240601`,project:'IPN',date:'240601',job:'network',
       status:'preempted',detail:"paused to make room for someone's date"}],
     next:[date('240601','IPN','paused'),date('240603','IPN','waiting')],
     failed:[date('240301','Old','failed','the driver exited 0 but all 6 well subprocess(es) failed')],
     rows_without_dates:[{name:'hello',folder:`${NAS}/hello`,raw:'',note:'no date folders found'}],
     first:['SPTAN1_2_09062023'],skip:['Test_Paula']},
   '/api/backfill/dates':{total:2,dates:[date('240301','Old','failed','all failed'),date('240601','IPN','paused')]},
   '/api/backfill/projects':{projects:[
     {name:'SPTAN1_2_09062023',folders:[`${NAS}/SPTAN1_2_09062023`],counts:{waiting:20},dates:20,order:'first'},
     {name:'Test_Paula',folders:[`${NAS}/Test_Paula`],counts:{left_out:3},dates:3,order:'skip'},
     {name:'CDKL5_Organoids_T1_11132023',folders:[`${NAS}/CDKL5_Organoids_T1_11132023`],counts:{done:2,waiting:8},dates:10,order:'normal'}]},
  };
  w.fetch=(u,opt)=>{const p=String(u).split('?')[0];
    if(opt&&opt.method==='POST') sent.push({path:p,body:JSON.parse(opt.body||'{}')});
    const body=(opt&&opt.method==='POST')?{ok:true,requeued:1,started:true}:(data[p]??{});
    return Promise.resolve({ok:true,status:200,json:()=>Promise.resolve(body),text:()=>Promise.resolve(JSON.stringify(body))});};
  w.React=require('react'); w.ReactDOM=require('react-dom/client');
  const errors=[];
  w.addEventListener('error',e=>errors.push(e.error?.stack||e.message));
  const el=w.document.createElement('script'); el.textContent=code; w.document.body.appendChild(el);
  const click=label=>{const b=[...w.document.querySelectorAll('button')].find(x=>(x.textContent||'').trim()===label);
    if(b) b.dispatchEvent(new w.MouseEvent('click',{bubbles:true})); return !!b;};
  return {w,sent,errors,click,txt:()=>(w.document.getElementById('root').textContent||'')};
}
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const fails=[];
const check=(ok,what)=>{console.log((ok?'  ok   ':'  FAIL ')+what); if(!ok) fails.push(what);};

(async()=>{
  const orig=console.error;
  console.error=(...a)=>{const s=a.join(' '); if(!/not wrapped in act|^Warning:/.test(s)) orig(s.slice(0,300));};

  const o=page('old'); await wait(1500);
  const t=o.txt();
  check(t.includes('Master Sheet'), 'there is a Master Sheet tab');
  check(t.includes('Paused by Ana (Stop all)'), 'says it is paused, and by whom');
  check(/73\s*Done\s*of 1077 dates/.test(t), 'done counts dates with nothing to analyse: 73 of 1077');
  check(t.includes('Paused for someone\'s date'), 'a preempted date reads as paused for someone');
  check(t.includes('Paused — goes first'), 'next up shows the paused date first');
  check(t.includes('CDKL5_T2/CDKL5_T2/250115')||t.includes('CDKL5 T2'), 'running date listed');
  check(t.includes('harddisk20tb/IPN/IPN/240603'), 'folders are shown from the drive down');
  check(t.includes('1 row with no dates to analyse'), 'sheet rows without dates are listed');
  check(t.includes('Done first: SPTAN1_2_09062023')&&t.includes('Left out: Test_Paula'), 'the choices are shown at the top');
  check(t.includes('2 of 10'), 'a project shows how many of its dates are done');
  check(o.click('Do first'), 'a project in normal order can be done first'); await wait(400);
  check(o.sent.some(s=>s.path==='/api/backfill/project'&&s.body.name==='CDKL5_Organoids_T1_11132023'&&s.body.order==='first'),
        'Do first sends that project');
  check(o.click('Try again'), 'a failed date has Try again'); await wait(300);
  check(o.sent.some(s=>s.path==='/api/backfill/retry'&&s.body.paths[0].endsWith('/Old/Old/240301')),
        'Try again sends that date');
  check(o.click('Carry on'), 'Carry on is offered while paused'); await wait(300);
  check(o.sent.some(s=>s.path==='/api/backfill/carry-on'), 'Carry on undoes the pause');

  const dsh=page('dashboard'); await wait(1500);
  const dt=dsh.txt();
  check(dt.includes('Master Sheet')&&dt.includes('Old projects from the lab\'s master sheet'), 'the Dashboard has a Master Sheet list');
  check(dt.includes('No one\'s date is being analysed'), 'Running now keeps to people\'s dates');
  check(dt.includes('73 of 1077 dates done')&&dt.includes('2 failed'), 'its progress is shown');
  check(dt.includes('2 of 6 wells'), 'its running date is shown there');
  check(dt.includes('Paused for someone\'s date: IPN 1 Jun 2024'), 'its paused dates are named');
  check(dt.includes('Done first'), 'next up marks the projects done first');
  check(dsh.click('Open the Master Sheet'), 'a button opens the Master Sheet'); await wait(500);
  check(dsh.w.location.hash==='#old', 'it goes to the Master Sheet tab');

  const s=page('settings'); await wait(1500);
  check(s.txt().includes("Analyse the Master Sheet's dates when nobody needs the bench"), 'Settings has the switch');
  const sw=s.w.document.getElementById('bf-on');
  check(sw&&sw.getAttribute('aria-checked')==='false', 'off as saved');
  sw.dispatchEvent(new s.w.MouseEvent('click',{bubbles:true})); await wait(300);
  check(s.txt().includes('Anyone\'s date goes first'), 'the on text says people go first');
  const save=[...s.w.document.querySelectorAll('button')].find(b=>/^Save/.test((b.textContent||'').trim()));
  if(save){ save.dispatchEvent(new s.w.MouseEvent('click',{bubbles:true})); await wait(800); }
  const cfg=s.sent.find(x=>x.path==='/api/config');
  check(cfg&&cfg.body.backfill_enabled===true&&cfg.body.backfill_min_free_gb===1000
        &&cfg.body.backfill_sheet.endsWith('VERIFIED.xlsx'), 'Save sends the old-project settings');
  check(!o.errors.length&&!s.errors.length&&!dsh.errors.length, 'no page errors');

  console.error=orig;
  console.log(fails.length?`\n${fails.length} FAILED`:'\nall passed');
  process.exit(fails.length?1:0);
})();
