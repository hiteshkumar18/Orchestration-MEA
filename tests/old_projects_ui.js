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
   '/api/overview':{running:[],attention:[],recent:[],counts:{},limits:{},active_jobs:{}},'/api/system':{ready:false},
   '/api/history':{total:0,runs:[],projects:[]},'/api/reports':{reports:[]},'/api/logs':{lines:[]},'/api/picker':{},
   '/api/me':{user:{id:1,name:'Test Person',email:'test@lab.org'}},
   '/api/backfill':{enabled:true,status:'paused by Ana (Stop all)',paused_by:'Ana',reading:false,
     sheet:'/mnt/benshalom-nas/raw_data/MaxTwo_Project_Master_Sheet_VERIFIED.xlsx',last_read:new Date().toISOString(),
     read_error:null,sheet_rows:305,maxtwo_rows:206,total:1077,min_free_gb:1000,
     counts:{done:40,waiting:1000,paused:1,running:1,failed:2,nothing:33},
     running:[{key:`${NAS}/CDKL5_T2/CDKL5_T2/250115::network`,folder:`${NAS}/CDKL5_T2/CDKL5_T2/250115`,project:'CDKL5_T2',
       date:'250115',job:'network',status:'running',detail:'old project from the master sheet'},
      {key:`${NAS}/IPN/IPN/240601::network`,folder:`${NAS}/IPN/IPN/240601`,project:'IPN',date:'240601',job:'network',
       status:'preempted',detail:"paused to make room for someone's date"}],
     next:[date('240601','IPN','paused'),date('240603','IPN','waiting')],
     failed:[date('240301','Old','failed','the driver exited 0 but all 6 well subprocess(es) failed')],
     rows_without_dates:[{name:'hello',folder:`${NAS}/hello`,raw:'',note:'no date folders found'}]},
   '/api/backfill/dates':{total:2,dates:[date('240301','Old','failed','all failed'),date('240601','IPN','paused')]},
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
  check(t.includes('Old projects'), 'there is an Old projects tab');
  check(t.includes('Paused by Ana with Stop all'), 'says it is paused, and by whom');
  check(/73\s*Done\s*of 1077 dates/.test(t), 'done counts dates with nothing to analyse: 73 of 1077');
  check(t.includes('Paused for someone\'s date'), 'a preempted date reads as paused for someone');
  check(t.includes('Paused — goes first'), 'next up shows the paused date first');
  check(t.includes('CDKL5_T2/CDKL5_T2/250115')||t.includes('CDKL5 T2'), 'running date listed');
  check(t.includes('harddisk20tb/IPN/IPN/240603'), 'folders are shown from the drive down');
  check(t.includes('1 row with no dates to analyse'), 'sheet rows without dates are listed');
  check(o.click('Try again'), 'a failed date has Try again'); await wait(300);
  check(o.sent.some(s=>s.path==='/api/backfill/retry'&&s.body.paths[0].endsWith('/Old/Old/240301')),
        'Try again sends that date');
  check(o.click('Carry on'), 'Carry on is offered while paused'); await wait(300);
  check(o.sent.some(s=>s.path==='/api/backfill/carry-on'), 'Carry on undoes the pause');

  const s=page('settings'); await wait(1500);
  check(s.txt().includes('Analyse old projects when nobody needs the bench'), 'Settings has the switch');
  const sw=s.w.document.getElementById('bf-on');
  check(sw&&sw.getAttribute('aria-checked')==='false', 'off as saved');
  sw.dispatchEvent(new s.w.MouseEvent('click',{bubbles:true})); await wait(300);
  check(s.txt().includes('Anyone\'s date goes first'), 'the on text says people go first');
  const save=[...s.w.document.querySelectorAll('button')].find(b=>/^Save/.test((b.textContent||'').trim()));
  if(save){ save.dispatchEvent(new s.w.MouseEvent('click',{bubbles:true})); await wait(800); }
  const cfg=s.sent.find(x=>x.path==='/api/config');
  check(cfg&&cfg.body.backfill_enabled===true&&cfg.body.backfill_min_free_gb===1000
        &&cfg.body.backfill_sheet.endsWith('VERIFIED.xlsx'), 'Save sends the old-project settings');
  check(!o.errors.length&&!s.errors.length, 'no page errors');

  console.error=orig;
  console.log(fails.length?`\n${fails.length} FAILED`:'\nall passed');
  process.exit(fails.length?1:0);
})();
