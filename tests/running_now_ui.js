// What runs now, on top of Progress, and a report for every finished date.
//
//   node running_now_ui.js
//
// Progress starts with one card per computer, saying what each analyses now,
// so all of them are seen without scrolling; then the dates being analysed
// under "Running now", whoever started them (a person or the Master Sheet),
// then the dates next in line in their order; a date goes back to its
// project's place once it has finished. On the Master Sheet tab every
// finished date has its report right next to it, also a date reported as one
// of several, and each project lists its finished dates with their reports.
// A page older than the server's says so.

const fs=require('fs'); const path=require('path'); const {JSDOM}=require('jsdom');
const code=fs.readFileSync(path.join(__dirname,'..','orchestration','static','app.js'),'utf8');
const NAS='/mnt/benshalom-nas/raw_data/rbs_maxtwo_desktop/harddisk20tb';
const K=`${NAS}/KohlLab/Canine/Canine`, F=`${NAS}/FolicAcid/FolicAcid`, S=`${NAS}/SPTAN1/SPTAN1`;
const job=(dir,date,j,status,extra)=>({path:`${dir}/${date}::${j}`,folder:`${dir}/${date}`,run:date,job:j,status,...extra});

const ago=min=>new Date(Date.now()-min*60e3).toISOString();
const RUNS=[
  job(K,'261127','network','done',{started_by:'Aadhavan'}),
  job(K,'261129','network','running',{started_by:'Aadhavan',worker:'benshalom-labtower1',started_at:ago(75),log:'/out/k.log'}),
  job(K,'261129','activity','running',{started_by:'Aadhavan',started_at:ago(3)}),
  job(F,'231013','network','running',{started_by:'Master sheet',backfill:true,worker:'BenShalomLabServer',started_at:ago(20)}),
  job(K,'261201','network','dispatched',{started_by:'Aadhavan',line_position:2}),
  job(S,'230925','network','dispatched',{started_by:'Hitesh',line_position:1}),
  job(S,'230921','network','queued',{started_by:'Hitesh'}),
];
const REPORTS=[
  {project:'FolicAcid',label:'230928',path:'/out/FolicAcid/AI_HANDOFF/x_230928/report/report.html',mtime:3},
  {project:'Canine',label:'261127',path:'/out/Canine/AI_HANDOFF/y_261120-261201_4dates/report/dates/261127/report.html',mtime:2},
  {project:'FolicAcid',label:'230921-230928_2dates',path:'/out/FolicAcid/AI_HANDOFF/z_230921-230928_2dates/report/report.html',mtime:1},
  {project:'FolicAcid',label:'230925-230928_2dates',path:'/out/FolicAcid/AI_HANDOFF/w_230925-230928_2dates/report/report.html',mtime:2},
  {project:'FolicAcid',label:'230918-230928_3dates',path:'/out/FolicAcid/AI_HANDOFF/v_230918-230928_3dates/report/report.html',mtime:0},
];
const done=(p,d)=>({path:`${NAS}/${p}/${p}/${d}`,project:p,date:d,state:'done',finished:new Date().toISOString(),
                    detail:'analysed from the master sheet',sheet_name:p+'_sheet'});
const NODES=[{node:'BenShalomLabServer'},{node:'benshalom-labtower1'},{node:'benshalom-labtower2'}];

// opts: status / config fields to change, and the page version index.html would stamp on app.js.
function page(hash,runs,opts={}){
  const html=opts.version
    ?`<!DOCTYPE html><div id="root"></div><script src="file://${path.join(__dirname,'..','orchestration','static','app.js')}?v=${opts.version}"></script>`
    :'<!DOCTYPE html><div id="root"></div>';
  const dom=new JSDOM(html,{runScripts:'dangerously',pretendToBeVisual:true,url:'http://localhost:8000/#'+hash,
                            ...(opts.version?{resources:'usable'}:{})});
  const w=dom.window;
  w.scrollTo=()=>{};
  global.window=w; global.document=w.document; global.navigator=w.navigator;
  global.HTMLElement=w.HTMLElement; global.Element=w.Element;
  global.requestAnimationFrame=w.requestAnimationFrame; global.cancelAnimationFrame=w.cancelAnimationFrame;
  const asked=[];
  const data={
   '/api/status':{running:false,runs,counts:{},events:[],candidates:[],scanning:false,resumable:0,
     output_dir:'/out',enabled_jobs:['network'],limits:{network:3},active_jobs:{network:2},executor:'slurm',
     host:'benshalom-labtower1',app_version:'100',...opts.status},
   '/api/config':{env:{},watch_dirs:[],driver_options:{output_dir:'/out',skip_spikesorting:true},run_network:true,
     run_activity:false,max_concurrent_network:3,max_concurrent_activity:2,settle_seconds:600,poll_seconds:30,
     stage_locally:true,scratch_dir:'/ssd',stage_min_free_gb:200,executor:'slurm',slurm_nodes:NODES,...opts.config},
   '/api/runs/checkpoints':{summary:{wells:24,complete:7},wells:[]},'/api/runs/log':{lines:['[driver] well003 done']},
   '/api/schema':{groups:[]},'/api/queue':{batches:[]},'/api/handoff':{state:'idle'},
   '/api/overview':{running:[],attention:[],recent:[],counts:{},limits:{network:3},active_jobs:{network:2}},
   '/api/system':{ready:false},'/api/history':{total:0,runs:[],projects:[]},'/api/reports':{reports:REPORTS},
   '/api/logs':{lines:[]},'/api/audit':{entries:[]},'/api/me':{user:{id:1,name:'Test Person',email:'test@lab.org'}},
   '/api/backfill':{enabled:true,status:'ready',paused_by:null,reading:false,sheet:'/sheet.xlsx',last_read:null,
     read_error:null,sheet_rows:1,maxtwo_rows:1,total:10,min_free_gb:0,counts:{done:2,waiting:7,running:1},
     running:[{key:`${F}/231013::network`,folder:`${F}/231013`,project:'FolicAcid',date:'231013',job:'network',
               status:'running',detail:'running 20m',worker:'BenShalomLabServer'},
              {key:`${F}/231013::activity`,folder:`${F}/231013`,project:'FolicAcid',date:'231013',job:'activity',
               status:'running',detail:'running 2m',worker:null}],
     next:[],failed:[],rows_without_dates:[],first:[],skip:[]},
   '/api/backfill/projects':{projects:[
     {name:'FolicAcid_sheet',folders:[`${NAS}/FolicAcid`],counts:{done:2,waiting:3},dates:5,order:'normal'},
     {name:'Other_sheet',folders:[`${NAS}/Other`],counts:{waiting:4},dates:4,order:'normal'}]},
  };
  w.fetch=(u)=>{const s=String(u); asked.push(s); const p=s.split('?')[0];
    let body=data[p]??{};
    if(p==='/api/backfill/dates') body=s.includes('newest=true')
      ?{total:2,dates:[done('FolicAcid','230928'),done('FolicAcid','230925')]}
      :s.includes('sheet=FolicAcid_sheet')?{total:2,dates:[done('FolicAcid','230925'),done('FolicAcid','230928')]}
      :s.includes('sheet=')?{total:0,dates:[]}
      :{total:2,dates:[done('FolicAcid','230925'),done('FolicAcid','230928')]};
    return Promise.resolve({ok:true,status:200,json:()=>Promise.resolve(body),text:()=>Promise.resolve(JSON.stringify(body))});};
  w.React=require('react'); w.ReactDOM=require('react-dom/client');
  const errors=[];
  w.addEventListener('error',e=>errors.push(e.error?.stack||e.message));
  if(!opts.version){const el=w.document.createElement('script'); el.textContent=code; w.document.body.appendChild(el);}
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
  check(secs[0]==='On each computer'&&secs[1]==='Running now', 'each computer comes first on Progress, then Running now');
  const comp=sec(p.w,'On each computer');
  const cards=[...comp.querySelectorAll('.mach')];
  const card=n=>cards.find(c=>c.querySelector('.mach-n').textContent===n);
  check(cards.map(c=>c.querySelector('.mach-n').textContent).join()==='BenShalomLabServer,benshalom-labtower1,benshalom-labtower2',
        'one card for each of the cluster\'s computers, in their order');
  check(comp.querySelector('.sec-d').textContent==='2 of 3 computers busy', 'it says how many are busy');
  const t1=card('benshalom-labtower1'), sv=card('BenShalomLabServer'), t2=card('benshalom-labtower2');
  check(t1.classList.contains('busy')&&t1.textContent.includes('29 Nov')&&t1.textContent.includes('2026')
        &&t1.textContent.includes('Canine')&&t1.textContent.includes('started by Aadhavan'),
        'a busy computer shows its date, its project and who started it');
  check(t1.textContent.includes('running 1 h 15 min')&&t1.textContent.includes('7 of 24 wells finished so far'),
        'and how long it has run and how many wells are finished');
  check(t1.textContent.includes('this computer')&&t1.textContent.includes('Activity scan here: 29 Nov 2026 Canine'),
        'the bench\'s own computer shows the Activity scans it runs');
  check(sv.classList.contains('busy')&&sv.textContent.includes('13 Oct')&&sv.textContent.includes('Master Sheet')
        &&!sv.textContent.includes('Activity scan'), 'a Master Sheet date says so');
  check(!t2.classList.contains('busy')&&t2.textContent.includes('Free')&&t2.textContent.includes('the next date starts in a moment'),
        'a free computer says so, and that a date is waiting');
  t1.querySelector('button').click(); await wait(300);
  check(p.asked.some(u=>u.startsWith('/api/runs/log?path='+encodeURIComponent('/out/k.log'))), 'a card opens its date\'s log');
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
  check(sec(q.w,'On each computer').querySelector('.sec-d').textContent==='0 of 3 computers busy'
        &&[...q.w.document.querySelectorAll('.mach')].every(c=>c.textContent.includes('Free · nothing is waiting')),
        'with nothing running every computer is free');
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

  const rdHead=[...rd.querySelectorAll('th')].map(x=>x.textContent);
  check(rdHead[0]==='Recording date'&&rdHead[1]==='Reports', 'Recently done: the Reports (basic and first look) right next to the date');
  const evHead=[...every.querySelectorAll('th')].map(x=>x.textContent);
  check(evHead[0]==='Recording date'&&evHead[1]==='Reports', 'Every date: the Reports (basic and first look) right next to the date');
  const mrun=sec(m.w,'Running now');
  const mrows=[...mrun.querySelectorAll('tbody tr')].map(r=>[...r.querySelectorAll('td')].map(x=>x.textContent));
  check(mrun.querySelectorAll('th')[3].textContent==='Computer'&&mrows[0][3]==='BenShalomLabServer'&&mrows[1][3]==='benshalom-labtower1',
        'the Master Sheet\'s running dates say which computer they are on');
  const projs=sec(m.w,'Projects on the sheet');
  const pb=[...projs.querySelectorAll('tbody tr')].map(r=>[r.querySelector('td b')?.textContent,
             [...r.querySelectorAll('button')].find(b=>b.textContent.includes('Reports'))]);
  check(pb.length===2&&pb[0][1]&&!pb[1][1], 'a project with finished dates has a Reports button, one without has none');
  pb[0][1].click(); await wait(400);
  check(m.asked.some(u=>u==='/api/backfill/dates?state=done&sheet=FolicAcid_sheet&limit=1000'),
        'it lists the project\'s finished dates by its name on the sheet');
  const sub=projs.querySelector('tr.sub');
  const items=sub?[...sub.querySelectorAll('.rep-i')]:[];
  check(items.length===3&&items[0].textContent.includes('All in one')&&items[0].textContent.includes('3 dates, 18 Sep 2023 to 28 Sep 2023')
        &&items[0].querySelector('a.btn').getAttribute('href').includes(encodeURIComponent(REPORTS[4].path)),
        'under the project: the report of most of its dates first');
  check(items[1].textContent.includes('25 Sep')&&items[1].textContent.includes('no report yet')
        &&items[2].textContent.includes('28 Sep')&&items[2].querySelector('a.btn').getAttribute('href').includes(encodeURIComponent(REPORTS[0].path)),
        'then each finished date with its own Report');
  pb[0][1].click(); await wait(200);
  check(!projs.querySelector('tr.sub'), 'and the Reports button folds them away again');

  // Running on the cluster, before it has said which computer.
  const u=page('progress',[job(F,'231013','network','running',{backfill:true,started_by:'Master sheet',started_at:ago(1)})]); await wait(1500);
  const uc=[...u.w.document.querySelectorAll('.mach')];
  check(uc.length===4&&uc[3].textContent.includes('computer not known yet')&&uc[3].textContent.includes('13 Oct')
        &&sec(u.w,'On each computer').querySelector('.sec-d').textContent==='0 of 3 computers busy',
        'a date whose computer is not known yet is shown, and not counted as a computer');

  // The bench on one computer, not the cluster.
  const l=page('progress',[job(K,'261129','network','running',{started_by:'Aadhavan',started_at:ago(5)})],
               {status:{executor:'local',limits:{network:2}},config:{executor:'local',slurm_nodes:[]}}); await wait(1500);
  const lc=[...l.w.document.querySelectorAll('.mach')];
  check(lc.length===1&&lc[0].querySelector('.mach-n').textContent==='benshalom-labtower1'&&lc[0].textContent.includes('1 slot free')
        &&sec(l.w,'On each computer').querySelector('.sec-d').textContent==='1 of 2 Network slots in use',
        'without the cluster: one card for this computer, with its free slots');

  // A page loaded before the server was updated.
  const old=page('progress',RUNS,{version:'99'}); await wait(2500);
  const st=old.w.document.querySelector('.stale');
  check(st&&st.textContent.includes('updated on the server')&&st.querySelector('button').textContent.includes('Reload'),
        'a page older than the server\'s says so, with a Reload button');
  const cur=page('progress',RUNS,{version:'100'}); await wait(2500);
  check(cur.w.document.querySelector('.mach')&&!cur.w.document.querySelector('.stale'), 'the current page does not');

  check(![p,q,m,u,l,old,cur].some(x=>x.errors.length), 'no page errors');
  console.error=orig;
  console.log(fails.length?`\n${fails.length} FAILED`:'\nall passed');
  process.exit(fails.length?1:0);
})();
