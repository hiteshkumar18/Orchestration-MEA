// What runs now, on top of Progress, and a report for every finished date.
//
//   node running_now_ui.js
//
// Dates being analysed are shown first under "Running now", whoever started
// them (a person or the Master Sheet), then the dates next in line in their
// order; a date goes back to its project's place once it has finished. On the
// Master Sheet tab every finished date has its report, also a date reported
// as one of several.

const fs=require('fs'); const path=require('path'); const {JSDOM}=require('jsdom');
const code=fs.readFileSync(path.join(__dirname,'..','orchestration','static','app.js'),'utf8');
const NAS='/mnt/benshalom-nas/raw_data/rbs_maxtwo_desktop/harddisk20tb';
const K=`${NAS}/KohlLab/Canine/Canine`, F=`${NAS}/FolicAcid/FolicAcid`, S=`${NAS}/SPTAN1/SPTAN1`;
const job=(dir,date,j,status,extra)=>({path:`${dir}/${date}::${j}`,folder:`${dir}/${date}`,run:date,job:j,status,...extra});

const RUNS=[
  job(K,'261127','network','done',{started_by:'Aadhavan'}),
  job(K,'261129','network','running',{started_by:'Aadhavan',worker:'benshalom-labtower1'}),
  job(F,'231013','network','running',{started_by:'Master sheet',backfill:true,worker:'BenShalomLabServer'}),
  job(K,'261201','network','dispatched',{started_by:'Aadhavan',line_position:2}),
  job(S,'230925','network','dispatched',{started_by:'Hitesh',line_position:1}),
  job(S,'230921','network','queued',{started_by:'Hitesh'}),
];
const REPORTS=[
  {project:'FolicAcid',label:'230928',path:'/out/FolicAcid/AI_HANDOFF/x_230928/report/report.html'},
  {project:'Canine',label:'261127',path:'/out/Canine/AI_HANDOFF/y_261120-261201_4dates/report/dates/261127/report.html'},
];
const done=(p,d)=>({path:`${NAS}/${p}/${p}/${d}`,project:p,date:d,state:'done',finished:new Date().toISOString(),
                    detail:'analysed from the master sheet'});

function page(hash,runs){
  const dom=new JSDOM('<!DOCTYPE html><div id="root"></div>',{runScripts:'dangerously',pretendToBeVisual:true,url:'http://localhost:8000/#'+hash});
  const w=dom.window;
  w.scrollTo=()=>{};
  global.window=w; global.document=w.document; global.navigator=w.navigator;
  global.HTMLElement=w.HTMLElement; global.Element=w.Element;
  global.requestAnimationFrame=w.requestAnimationFrame; global.cancelAnimationFrame=w.cancelAnimationFrame;
  const asked=[];
  const data={
   '/api/status':{running:false,runs,counts:{},events:[],candidates:[],scanning:false,resumable:0,
     output_dir:'/out',enabled_jobs:['network'],limits:{network:3},active_jobs:{network:2},executor:'slurm'},
   '/api/config':{env:{},watch_dirs:[],driver_options:{output_dir:'/out',skip_spikesorting:true},run_network:true,
     run_activity:false,max_concurrent_network:3,max_concurrent_activity:2,settle_seconds:600,poll_seconds:30,
     stage_locally:true,scratch_dir:'/ssd',stage_min_free_gb:200},
   '/api/schema':{groups:[]},'/api/queue':{batches:[]},'/api/handoff':{state:'idle'},
   '/api/overview':{running:[],attention:[],recent:[],counts:{},limits:{network:3},active_jobs:{network:2}},
   '/api/system':{ready:false},'/api/history':{total:0,runs:[],projects:[]},'/api/reports':{reports:REPORTS},
   '/api/logs':{lines:[]},'/api/audit':{entries:[]},'/api/me':{user:{id:1,name:'Test Person',email:'test@lab.org'}},
   '/api/backfill':{enabled:true,status:'ready',paused_by:null,reading:false,sheet:'/sheet.xlsx',last_read:null,
     read_error:null,sheet_rows:1,maxtwo_rows:1,total:10,min_free_gb:0,counts:{done:2,waiting:7,running:1},
     running:[],next:[],failed:[],rows_without_dates:[],first:[],skip:[]},
   '/api/backfill/projects':{projects:[]},
  };
  w.fetch=(u)=>{const s=String(u); asked.push(s); const p=s.split('?')[0];
    let body=data[p]??{};
    if(p==='/api/backfill/dates') body=s.includes('newest=true')
      ?{total:2,dates:[done('FolicAcid','230928'),done('FolicAcid','230925')]}
      :{total:2,dates:[done('FolicAcid','230925'),done('FolicAcid','230928')]};
    return Promise.resolve({ok:true,status:200,json:()=>Promise.resolve(body),text:()=>Promise.resolve(JSON.stringify(body))});};
  w.React=require('react'); w.ReactDOM=require('react-dom/client');
  const errors=[];
  w.addEventListener('error',e=>errors.push(e.error?.stack||e.message));
  const el=w.document.createElement('script'); el.textContent=code; w.document.body.appendChild(el);
  return {w,errors,asked};
}
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const fails=[];
const check=(ok,what)=>{console.log((ok?'  ok   ':'  FAIL ')+what); if(!ok) fails.push(what);};
const sec=(w,title)=>[...w.document.querySelectorAll('.sec')].find(x=>x.querySelector('.sec-t')?.textContent===title);

(async()=>{
  const orig=console.error;
  console.error=(...a)=>{const s=a.join(' '); if(!/not wrapped in act|^Warning:/.test(s)) orig(s.slice(0,300));};

  const p=page('progress',RUNS); await wait(1500);
  const secs=[...p.w.document.querySelectorAll('.sec .sec-t')].map(x=>x.textContent);
  check(secs[0]==='Running now', 'Running now is the first thing on Progress');
  const now=sec(p.w,'Running now');
  const nowDates=[...now.querySelectorAll('.line')].map(l=>l.querySelector('.d-code')?.textContent||'');
  check(nowDates.length===2&&nowDates.some(t=>t.includes('261129'))&&nowDates.some(t=>t.includes('231013')),
        'it lists every date being analysed, a person\'s and the Master Sheet\'s');
  check(now.textContent.includes('started by Aadhavan')&&now.textContent.includes('started by Master sheet'),
        'each says who started it');
  check(now.textContent.includes('Canine')&&now.textContent.includes('FolicAcid'), 'and names its project');
  const next=sec(p.w,'Next in line');
  const order=[...next.querySelectorAll('.line .d-code')].map(x=>x.textContent.split('·')[1].trim());
  check(JSON.stringify(order)===JSON.stringify(['230921','230925','261201']),
        'Next in line follows the line: the one sent to the cluster first, then by place');
  const groups=[...p.w.document.querySelectorAll('.ledger .proj-n')].map(x=>x.textContent);
  const canine=[...p.w.document.querySelectorAll('.ledger')].find(l=>l.querySelector('.proj-n')?.textContent==='Canine');
  check(canine&&canine.querySelectorAll('.line').length===1&&canine.textContent.includes('261127'),
        'a finished date stays in its project, without the running and waiting ones');
  check(!groups.includes('FolicAcid'), 'a project with only a running date has no group of its own yet');
  check(canine.textContent.includes('Report'), 'a finished date reported with others has its own Report');

  const q=page('progress',[job(K,'261127','network','done',{started_by:'Aadhavan'})]); await wait(1500);
  check(sec(q.w,'Running now').textContent.includes('Nothing is being analysed right now'),
        'with nothing running it says so, at the top');
  check(!sec(q.w,'Next in line'), 'and no empty Next in line');

  const m=page('old',[]); await wait(1800);
  const rd=sec(m.w,'Recently done');
  check(!!rd, 'the Master Sheet tab has Recently done');
  check(m.asked.some(u=>u.includes('/api/backfill/dates?state=done&newest=true')), 'newest first');
  const rows=[...rd.querySelectorAll('tbody tr')];
  const link=rows[0]?.querySelector('a.btn');
  check(link&&link.getAttribute('href')===`/api/reports/view?path=${encodeURIComponent(REPORTS[0].path)}`&&link.target==='_blank',
        'a finished date has a Report button that opens its report');
  check(rows[1]?.textContent.includes('no report yet'), 'one without a report says so');
  const every=sec(m.w,'Every date');
  check([...every.querySelectorAll('tbody tr')].filter(r=>r.querySelector('a.btn')).length===1,
        'Every date has the Report button on finished dates too');

  check(![p,q,m].some(x=>x.errors.length), 'no page errors');
  console.error=orig;
  console.log(fails.length?`\n${fails.length} FAILED`:'\nall passed');
  process.exit(fails.length?1:0);
})();
