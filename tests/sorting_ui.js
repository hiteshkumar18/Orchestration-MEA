// The choice of spike sorter: when dates are added by hand, its switch in
// Settings, and its own page, where Kilosort and Lupin are side by side.
//
//   node sorting_ui.js

const fs=require('fs'); const path=require('path'); const {JSDOM}=require('jsdom');
const code=fs.readFileSync(path.join(__dirname,'..','orchestration','static','app.js'),'utf8');

const P='/nas/Lab/B6J_09092026_PVS/B6J_09092026_PVS';
const res=(found,kept,more={})=>({found,kept,turned_away:{'Low Amp':found-kept},seconds:32,computer:'benshalom-labtower2',
  firing_rate_hz:1.957,amplitude_uv:-34.6,bursts:{count:72,per_min:14.4,duration_s:0.41},label:'Lupin',version:'0.105',...more});
const one=(status,result,more={})=>({status,step:null,node:null,error:null,result:result||null,...more});
const well=(n,sorters)=>({unit:`u_well00${n}`,chip:'M08024',run:'000011',well:`well00${n}`,sorters});
const run=(d,s,status,detail=null)=>({path:`${P}/${d}::${s}`,status,detail,started_by:'Ana'});
const date=(d,runs,wells)=>({folder:`${P}/${d}`,date:d,project:'B6J_09092026_PVS',runs,wells});
const DATES=[
  date('260930',{kilosort:run('260930','kilosort','running'),lupin:run('260930','lupin','done')},
    [well(0,{kilosort:one('done',res(21,14)),lupin:one('done',res(27,16))}),
     well(1,{kilosort:one('running',null,{step:'2 of 4 · Finding neurons with Kilosort'}),lupin:one('done',{skipped:'Lupin found no neurons in this well'})})]),
  date('260929',{lupin:run('260929','lupin','dispatched')},[]),
  date('260928',{kilosort:run('260928','kilosort','failed','1 of 1 well(s) failed'),lupin:run('260928','lupin','done')},
    [well(0,{kilosort:one('failed',null,{error:'the graphics card ran out of memory'}),lupin:one('done',res(1200,1100))})]),
];

function page(hash,cfg,options={skip_spikesorting:true},runs=[]){
  const dom=new JSDOM('<!DOCTYPE html><div id="root"></div>',{runScripts:'dangerously',pretendToBeVisual:true,url:'http://localhost:8766/#'+hash});
  const w=dom.window;
  global.window=w; global.document=w.document; global.navigator=w.navigator;
  global.HTMLElement=w.HTMLElement; global.Element=w.Element;
  global.requestAnimationFrame=w.requestAnimationFrame; global.cancelAnimationFrame=w.cancelAnimationFrame;
  const posts=[], gets=[], urls=[];
  const data={
   '/api/status':{running:true,runs,counts:{},events:[],candidates:[],scanning:false,resumable:0,projects:[{path:P,name:'B6J_09092026_PVS',paused:false,exists:true,counts:{}}],
     output_dir:'/out',enabled_jobs:['network'],limits:{network:1},active_jobs:runs.length?{kilosort:1}:{}},
   '/api/config':{env:{},watch_dirs:[{path:P,added_by:'Ana',paused:false}],driver_options:{output_dir:'/out',...options},run_network:true,run_activity:false,
     max_concurrent_network:1,max_concurrent_activity:2,settle_seconds:600,poll_seconds:30,stage_locally:true,scratch_dir:'/ssd',
     stage_min_free_gb:200,cluster_ready:true,slurm_client:'/usr/local/bin/mea-slurm',...(cfg||{})},
   '/api/schema':{groups:[]},'/api/queue':{batches:[],queued:[{path:P+'/260929',job:'lupin'}],skipped:[]},'/api/handoff':{state:'idle'},
   '/api/overview':{running:[],attention:[],recent:[],counts:{},limits:{network:1},active_jobs:{},watching:true,projects:[{path:P,name:'B6J_09092026_PVS',paused:false,exists:true,counts:{}}]},
   '/api/system':{ready:false},'/api/history':{total:0,runs:[],projects:[]},'/api/reports':{reports:[]},'/api/logs':{lines:[]},
   '/api/audit':{entries:[]},'/api/me':{user:{id:1,name:'Test Person',email:'test@lab.org'}},
   '/api/browse':{path:P,parent:'/nas/Lab',entries:[{name:'260929',path:P+'/260929',is_run:true,recordings:4,finished:true}]},
   '/api/queue/inspect':{folders:[]},'/api/sorting':{enabled:true,output_dir:'/out-so',problems:cfg?.sorting_problems||[],dates:DATES},
  };
  w.fetch=(u,opt)=>{const p=String(u).split('?')[0]; urls.push(String(u));
    if(opt&&opt.method==='POST') posts.push({p,body:JSON.parse(opt.body||'{}')}); else gets.push(p);
    let body=(opt&&opt.method==='POST'&&!data[p])?{ok:true}:(data[p]??{});
    if(/log/.test(p)&&!data[p]) body={lines:['step 1'],path:'x'};
    if(p.startsWith('/api/sorting/results/')) body={same:11,sorters:{
      kilosort:{result:res(21,14,{label:'Kilosort',turned_away:{'Low Presence':5,'Low Amp':3}}),folder:'/out-so/Kilosort/x',
        pictures:{raster:'raster_burst_plot_60s.png'},files:['metrics_curated.xlsx','waveforms_grid.pdf']},
      lupin:{result:res(27,16),folder:'/out-so/Lupin/x',pictures:{},files:[]}}};
    return Promise.resolve({ok:true,status:200,statusText:'OK',json:()=>Promise.resolve(body),text:()=>Promise.resolve(JSON.stringify(body))});};
  w.React=require('react'); w.ReactDOM=require('react-dom/client');
  const errors=[];
  w.addEventListener('error',e=>errors.push(e.error?.stack||e.message));
  const el=w.document.createElement('script'); el.textContent=code; w.document.body.appendChild(el);
  const $=q=>w.document.querySelector(q), all=q=>[...w.document.querySelectorAll(q)];
  const txt=()=>w.document.body.textContent.replace(code,'');
  const btn=(re,within=w.document)=>[...within.querySelectorAll('button')].find(b=>re.test((b.textContent||'').trim()));
  const click=x=>x.dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
  return {w,posts,gets,urls,errors,txt,btn,click,$,all};
}
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const fails=[];
const check=(ok,what)=>{console.log((ok?'  ok   ':'  FAIL ')+what); if(!ok) fails.push(what);};
const ON={executor:'slurm',sorting_enabled:true,sorting_output_dir:'/out-so',sorting_problems:[],kilosort_dup_fix_ms:0};
const picks=x=>x.all('.sortopt').map(o=>o.querySelector('b').textContent+(o.querySelector('input').checked?'*':'')).join('|');

(async()=>{
  const orig=console.error;
  console.error=(...a)=>{const s=a.join(' '); if(!/not wrapped in act|^Warning:/.test(s)) orig(s.slice(0,300));};

  // Off: nothing of it is seen.
  const off=page('add',{executor:'slurm',sorting_enabled:false}); await wait(1200);
  check(!off.$('.sortpick')&&!off.btn(/^Spike sorting$/),'off: no choice and no page');

  // The choice, when dates are added by hand.
  const a=page('add',{...ON,axon_enabled:true,axon_problems:[]}); await wait(1200);
  check(picks(a)==='Spike detection only*|Kilosort|Lupin|Both, to compare','on: what Settings do stays chosen');
  a.click(a.$('.sortopt input[value=sorters]')); await wait(500);
  check(picks(a).endsWith('Both, to compare*')&&a.$('select[aria-label=Pipeline]').value==='standard','both, still in MEA Orchestration');
  check(a.posts.filter(x=>x.p==='/api/queue/inspect').at(-1)?.body.lane==='sorters','dates are checked for it');
  a.click(a.$('.tile input[type=checkbox]')); await wait(200);
  a.click(a.btn(/Analyse 1 date/)); await wait(500);
  check(a.posts.find(x=>x.p==='/api/queue')?.body.lane==='sorters'&&a.txt().includes('Kilosort and Lupin'),'added for both, and says so');
  const std=page('add',ON,{skip_spikesorting:false}); await wait(1200);
  check(picks(std)==='Kilosort*|Lupin|Both, to compare','when Settings sort already, Kilosort is the standard one');
  std.click(std.$('.tile input[type=checkbox]')); await wait(200);
  std.click(std.btn(/Analyse 1 date/)); await wait(500);
  check(std.posts.find(x=>x.p==='/api/queue')?.body.lane==='standard','and is the ordinary analysis');
  const bad=page('add',{...ON,sorting_problems:['No Lupin software at /x.']}); await wait(1200);
  check(bad.$('.sortopt input[value=lupin]').disabled&&!bad.$('.sortopt input[value=standard]').disabled&&bad.txt().includes('No Lupin software'),'not ready: says why, the usual way still works');

  // Settings.
  const s=page('settings',ON); await wait(1500);
  check(s.txt().includes('Offer a choice of spike sorter')&&s.$('#cl-soout')?.value==='/out-so','settings: the switch and the results folder');
  s.click(s.$('#sodup')); await wait(200);
  s.click(s.btn(/Save settings/)); await wait(500);
  const saved=s.posts.find(x=>x.p==='/api/config')?.body;
  check(saved?.sorting_enabled===true&&saved.sorting_output_dir==='/out-so'&&saved.kilosort_dup_fix_ms===0.3,'settings: saved with the rest');

  // Its page.
  const p=page('sorting',ON); await wait(1500);
  const rows=()=>p.all('.tbl tbody tr:not(.sub)');
  check(rows().length===3&&rows()[0].textContent.includes('14 of 21')&&rows()[0].textContent.includes('16 of 27')&&
        rows()[0].textContent.includes('1 of 2 wells done')&&rows()[0].textContent.includes('Analysing'),'one row per date, both sorters');
  check(rows()[1].textContent.includes('not run')&&rows()[1].textContent.includes('Waiting')&&p.btn(/Remove/,rows()[1])&&!p.btn(/Compare|Results/,rows()[1]),'a date for one sorter, waiting');
  check(p.txt().includes('Kilosort: 1 of 1 well(s) failed')&&rows()[2].textContent.includes('1,100 of 1,200'),'a failed sorter says why; the other’s result stays');
  p.click(p.btn(/Try again/,rows()[2])); await wait(300);
  const again=p.posts.find(x=>x.p==='/api/queue')?.body;
  check(again?.lane==='kilosort'&&again.rerun&&again.folders[0]===P+'/260928','try again runs only the sorter that failed');
  p.click(rows()[0].querySelector('.axopen')); await wait(200);
  check(p.txt().includes('No neurons')&&p.txt().includes('2 of 4 · Finding neurons'),'an opened date shows its wells');
  p.click(p.btn(/Remove/,rows()[1])); await wait(200);
  p.click(p.btn(/^Remove$/,p.$('.modal'))); await wait(300);
  check(p.posts.find(x=>x.p==='/api/sorting/remove')?.body.path===P+'/260929::lupin','remove asks first, then takes it off the list');

  const before=p.posts.length;
  p.click(p.btn(/Remove/,rows()[2])); await wait(200);
  check(p.$('.modal').textContent.includes('stays here with its results'),'removing a date with one finished sorter says it stays');
  p.click(p.btn(/^Remove$/,p.$('.modal'))); await wait(300);
  check(p.posts.slice(before).map(x=>x.body.path).join()===P+'/260928::kilosort','and leaves the finished one alone');

  // One well, side by side.
  p.click(p.btn(/Compare/,rows()[0])); await wait(400);
  check(p.gets.includes('/api/sorting/results/B6J_09092026_PVS/260930/u_well000'),'the first well’s results');
  const cmp=()=>p.$('.cmp').textContent;
  check([...p.all('.cmp th')].map(x=>x.textContent).join('|')==='|Kilosort|Lupin'&&p.txt().includes('11 of the kept neurons are the same in both'),'two columns, and what they agree on');
  check(['Neurons kept1416','Signal too small311','Silent for part of the recording50','1.96 per second','35 µV','14.4 per minute'].every(x=>cmp().includes(x)),'numbers and reasons in plain words');
  check(p.$('.cmpfig img')?.getAttribute('src')==='/api/sorting/file/kilosort/B6J_09092026_PVS/260930/u_well000/raster_burst_plot_60s.png','the picture');
  check(p.all('.cmpfiles a').map(x=>x.textContent).join('|')==='Signals of each neuron|Table of kept neurons','only files that exist are offered');
  p.click(p.btn(/All dates/)); await wait(200);
  check(rows().length===3,'back to the list');

  // Progress: both sorters of a date on one line.
  const job=(s,status)=>({path:`${P}/260930::${s}`,log:`/out-so/${s}.log`,nf_units:{u_well000:{status:'running',node:'computer-'+s}},folder:P+'/260930',run:'260930',job:s,status,started_at:new Date().toISOString()});
  const g=page('progress',ON,undefined,[job('kilosort','running'),job('lupin','dispatched')]); await wait(1500);
  check(g.txt().includes('Spike sorting · Kilosort')&&!/undefined/.test(g.txt()),'progress names the sorter');

  const g2=page('progress',ON,undefined,[job('kilosort','running'),job('lupin','running')]); await wait(1500);
  const card=g2.all('.mach-j').find(x=>x.textContent.includes('Lupin'));
  g2.click(g2.btn(/Log/,card)); await wait(300);
  check(g2.urls.some(u=>u.includes(encodeURIComponent('/out-so/lupin.log')))&&!g2.urls.some(u=>u.includes('kilosort.log')),'a computer’s Log is that sorter’s');

  const errs=[off,a,std,bad,s,p,g,g2].flatMap(x=>x.errors);
  check(errs.length===0,'no page errors'+(errs[0]?': '+errs[0].slice(0,300):''));
  console.log(fails.length?`\n${fails.length} FAILED`:'\nall passed');
  process.exit(fails.length?1:0);
})();
