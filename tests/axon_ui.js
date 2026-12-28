// Axonal tracking: its card, its choice when dates are added by hand, its
// switch in Settings, and its own page with every date and its results.
//
//   node axon_ui.js

const fs=require('fs'); const path=require('path'); const {JSDOM}=require('jsdom');
const code=fs.readFileSync(path.join(__dirname,'..','orchestration','static','app.js'),'utf8');

const P='/nas/Lab/B6J_09092026_PVS/B6J_09092026_PVS';
const OK={neurons:276,axons:76,velocity_m_s:0.44,length_um:736.2,errors:0};
const well=(n,status,more={})=>({unit:`u_well00${n}`,chip:'M08024',run:'000011',well:`well00${n}`,status,step:null,node:null,error:null,result:null,...more});
const date=(d,status,wells,more={})=>({path:`${P}/${d}::axon`,folder:`${P}/${d}`,date:d,project:'B6J_09092026_PVS',status,detail:null,started_by:'Ana',wells,...more});
const DATES=[
  date('260930','running',[well(0,'done',{result:OK}),well(1,'running',{step:'2 of 3 · Finding neurons',node:'benshalom-labtower2'}),well(2,'waiting')]),
  date('260929','dispatched',[]),
  date('260928','done',[well(0,'done',{result:OK}),well(1,'done',{result:{skipped:'Almost no signal in this well.'}}),well(2,'done',{result:{...OK,neurons:1200,axons:1}})]),
  date('260927','failed',[well(0,'done',{result:OK}),well(1,'failed',{error:'tracking the axons failed'})],{detail:'1 of 2 well(s) failed'}),
];
const NEURONS=[{unit:'6',status:'no axon',spikes:700,branches:0,length_um:null,velocity_m_s:null,picture:false},
  {unit:'7',status:'axon',spikes:9120,branches:3,length_um:812.4,velocity_m_s:0.45,picture:true},
  {unit:'8',status:'no axon',spikes:500,branches:0,length_um:null,velocity_m_s:null,picture:false},
  {unit:'9',status:'too few spikes',spikes:40,branches:0,length_um:null,velocity_m_s:null,picture:false}];

function page(hash,cfg,runs=[],dates=DATES){
  const dom=new JSDOM('<!DOCTYPE html><div id="root"></div>',{runScripts:'dangerously',pretendToBeVisual:true,url:'http://localhost:8766/#'+hash});
  const w=dom.window;
  global.window=w; global.document=w.document; global.navigator=w.navigator;
  global.HTMLElement=w.HTMLElement; global.Element=w.Element;
  global.requestAnimationFrame=w.requestAnimationFrame; global.cancelAnimationFrame=w.cancelAnimationFrame;
  const posts=[], gets=[];
  const data={
   '/api/status':{running:true,runs,counts:{},events:[],candidates:[],scanning:false,resumable:0,projects:[{path:P,name:'B6J_09092026_PVS',paused:false,exists:true,counts:{}}],
     output_dir:'/out',enabled_jobs:['network'],limits:{network:1},active_jobs:runs.length?{axon:1}:{}},
   '/api/config':{env:{},watch_dirs:[{path:P,added_by:'Ana',paused:false}],driver_options:{output_dir:'/out',skip_spikesorting:true},run_network:true,run_activity:false,
     max_concurrent_network:1,max_concurrent_activity:2,settle_seconds:600,poll_seconds:30,stage_locally:true,scratch_dir:'/ssd',
     stage_min_free_gb:200,cluster_ready:true,slurm_client:'/usr/local/bin/mea-slurm',...(cfg||{})},
   '/api/schema':{groups:[]},'/api/queue':{batches:[],queued:[{path:P+'/260929',job:'axon'}],skipped:[]},'/api/handoff':{state:'idle'},
   '/api/overview':{running:[],attention:[],recent:[],counts:{},limits:{network:1},active_jobs:{},watching:true,projects:[{path:P,name:'B6J_09092026_PVS',paused:false,exists:true,counts:{}}]},
   '/api/system':{ready:false},'/api/history':{total:0,runs:[],projects:[]},'/api/reports':{reports:[]},'/api/logs':{lines:[]},
   '/api/audit':{entries:[]},'/api/me':{user:{id:1,name:'Test Person',email:'test@lab.org'}},
   '/api/browse':{path:P,parent:'/nas/Lab',entries:[{name:'260929',path:P+'/260929',is_run:true,recordings:4,finished:true}]},
   '/api/queue/inspect':{folders:[]},'/api/axons':{enabled:true,output_dir:'/out-ax',problems:cfg?.axon_problems||[],dates},
  };
  w.fetch=(u,opt)=>{const p=String(u).split('?')[0];
    if(opt&&opt.method==='POST') posts.push({p,body:JSON.parse(opt.body||'{}')}); else gets.push(p);
    let body=(opt&&opt.method==='POST'&&!data[p])?{ok:true}:(data[p]??{});
    if(p.startsWith('/api/axons/results/')) body=p.endsWith('well001')
      ?{result:{skipped:'Almost no signal in this well.'},neurons:[],folder:'/out-ax/x',picture:false}
      :{result:OK,neurons:NEURONS,folder:'/out-ax/x',picture:true};
    return Promise.resolve({ok:true,status:200,statusText:'OK',json:()=>Promise.resolve(body),text:()=>Promise.resolve(JSON.stringify(body))});};
  w.React=require('react'); w.ReactDOM=require('react-dom/client');
  const errors=[];
  w.addEventListener('error',e=>errors.push(e.error?.stack||e.message));
  const el=w.document.createElement('script'); el.textContent=code; w.document.body.appendChild(el);
  const $=q=>w.document.querySelector(q), all=q=>[...w.document.querySelectorAll(q)];
  const txt=()=>w.document.body.textContent.replace(code,'');
  const btn=(re,within=w.document)=>[...within.querySelectorAll('button')].find(b=>re.test((b.textContent||'').trim()));
  const click=x=>x.dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
  return {w,posts,gets,errors,txt,btn,click,$,all};
}
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const fails=[];
const check=(ok,what)=>{console.log((ok?'  ok   ':'  FAIL ')+what); if(!ok) fails.push(what);};
const ON={executor:'slurm',axon_enabled:true,axon_output_dir:'/out-ax',axon_problems:[]};

(async()=>{
  const orig=console.error;
  console.error=(...a)=>{const s=a.join(' '); if(!/not wrapped in act|^Warning:/.test(s)) orig(s.slice(0,300));};

  // Off: nothing of it is seen.
  const off=page('dashboard',{executor:'slurm',axon_enabled:false}); await wait(1200);
  check(!off.$('.pipe.ax')&&!off.btn(/^Axonal tracking$/),'off: no card and no page');

  // The card leads to the date picker with axonal tracking chosen.
  const h=page('dashboard',ON); await wait(1200);
  check(h.$('.pipe.ax')?.textContent.includes('AxonTracking recordings')&&h.btn(/^Axonal tracking$/),'on: the card and the page');
  check(h.txt().includes('Axonal tracking · 0 of 1 date')&&h.txt().includes('Choose a pipeline'),'on: its slot, beside MEA Orchestration');
  h.click(h.$('.pipe.ax')); await wait(1200);
  const sel=h.$('select[aria-label=Pipeline]');
  check(sel?.value==='axon'&&[...sel.options].map(o=>o.value).join()==='standard,axon','the date picker opens with it, without Nextflow');
  check(h.posts.filter(x=>x.p==='/api/queue/inspect').at(-1)?.body.lane==='axon','dates are checked for axonal tracking');
  h.click(h.$('.tile input[type=checkbox]')); await wait(200);
  h.click(h.btn(/Analyse 1 date/)); await wait(500);
  check(h.posts.find(x=>x.p==='/api/queue')?.body.lane==='axon'&&h.txt().includes('for Axonal tracking'),'added for axonal tracking, and says so');
  const bad=page('dashboard',{...ON,axon_problems:['No axonal tracking software at /x.']}); await wait(1200);
  check(bad.$('.pipe.ax')?.disabled&&bad.txt().includes('No axonal tracking software'),'not ready: the card says why');

  // Settings.
  const s=page('settings',ON); await wait(1500);
  check(s.txt().includes('Offer axonal tracking')&&s.$('#cl-axout')?.value==='/out-ax','settings: the switch and the results folder');
  s.click(s.btn(/Save settings/)); await wait(500);
  const saved=s.posts.find(x=>x.p==='/api/config')?.body;
  check(saved?.axon_enabled===true&&saved.axon_output_dir==='/out-ax','settings: saved with the rest');

  // Its page.
  const a=page('axons',ON); await wait(1500);
  check(a.all('.tal').map(x=>x.textContent.trim()).join('|')==='1Done dates|1Waiting dates|1Analysing dates|1Failed dates','the counts');
  const [now,every]=a.all('.tbl');
  check(now.textContent.includes('M08024 · Well 2')&&now.textContent.includes('2 of 3 · Finding neurons')&&
        now.textContent.includes('benshalom-labtower2')&&now.textContent.includes('1 of 3'),'running now: well, step, computer, wells done');
  const rows=()=>[...every.querySelectorAll('tbody tr:not(.sub)')];
  check(rows().length===4&&rows()[2].textContent.includes('1,476')&&rows()[2].textContent.includes('77'),'every date, skipped wells not counted');
  check(!a.btn(/Remove/,rows()[0])&&a.btn(/Remove/,rows()[1])&&!a.btn(/Results/,rows()[1])&&a.btn(/Try again/,rows()[3])&&
        a.btn(/Results/,rows()[3]),'each state has its own buttons');
  check(a.txt().includes('1 of 2 well(s) failed'),'a failed date says why');
  a.click(rows()[2].querySelector('.axopen')); await wait(200);
  check(a.txt().includes('Almost no signal in this well. Skipped.')&&a.txt().includes('Nothing to track'),'an opened date shows its wells');
  a.click(a.btn(/Try again/,rows()[3])); await wait(300);
  const again=a.posts.find(x=>x.p==='/api/queue')?.body;
  check(again?.lane==='axon'&&again.rerun&&again.folders[0]===P+'/260927','try again sends the date again');
  a.click(a.btn(/Remove/,rows()[1])); await wait(200);
  a.click(a.btn(/^Remove$/,a.$('.modal'))); await wait(300);
  check(a.posts.find(x=>x.p==='/api/axons/remove')?.body.path===P+'/260929::axon','remove asks first, then takes it off the list');

  // One well's results.
  a.click(a.btn(/Results/,rows()[2])); await wait(400);
  check(a.gets.includes('/api/axons/results/B6J_09092026_PVS/260928/u_well000'),'results of the first well');
  check(a.txt().includes('How to read this.')&&a.txt().includes('Middle speed')&&a.txt().includes('0.44 m/s')&&a.txt().includes('736 µm'),'its numbers');
  check(a.$('.fig img')?.getAttribute('src').endsWith('/u_well000/all_axons.png'),'the picture of every axon');
  check(['Axon found','No axon seen','Too few spikes'].every(x=>a.$('.axgrid table').textContent.includes(x)),'every neuron with its result');
  check(a.$('.axgrid tbody tr').textContent.startsWith('7'),'those with an axon first');
  a.click(a.btn(/^Picture$/)); await wait(200);
  check(a.$('.fig img')?.getAttribute('src').endsWith('/units/unit_7/footprint.png'),'one neuron’s picture');
  a.click(a.$('.axonly input')); await wait(200);
  check(a.all('.axgrid tbody tr').length===1,'only neurons with an axon');
  a.click(a.all('.wellb')[1]); await wait(400);
  check(a.txt().includes('Almost no signal in this well. Skipped.')&&!a.$('.axgrid'),'a skipped well says why');
  a.click(a.btn(/All dates/)); await wait(200);
  check(a.txt().includes('Every date'),'and back to the list');

  // Several recordings on one date: a line each, opening on the first well with an axon.
  const at=(run,i,axons)=>({...well(i,'done',{result:{...OK,axons}}),run,unit:`r${run}_well00${i}`});
  const m=page('axons',ON,[],[date('260926','done',[at('000009',0,0),at('000009',1,5),at('000010',0,7)])]); await wait(1200);
  m.click(m.btn(/Results/)); await wait(400);
  check(m.gets.includes('/api/axons/results/B6J_09092026_PVS/260926/r000009_well001'),'opens on the first well with an axon');
  check(m.all('.axwells').length===2&&m.all('.axrun')[1].textContent==='Recording 000010'&&m.all('.wellb')[0].textContent==='Well 10 axons','each recording on its own line');

  // Progress: a row of its own beside the same date's Network analysis.
  const base={folder:P+'/260930',run:'260930',started_by:'Ana'};
  const g=page('progress',ON,[{...base,path:P+'/260930::network',job:'network',status:'done'},
    {...base,path:P+'/260930::axon',job:'axon',status:'running',step:'1 of 3 wells done',log:'a.log'}]); await wait(1200);
  const line=g.all('.line').find(x=>x.textContent.includes('Axonal tracking'));
  check(g.all('.line').length===2&&line,'progress: its own row');
  const q=page('progress',{...ON,executor:'slurm',slurm_nodes:[{node:'a'},{node:'b'}]},[
    {...base,path:P+'/260930::axon',job:'axon',status:'running',nf_units:{u:{status:'running',node:'a'}}},
    {...base,path:P+'/260929::axon',folder:P+'/260929',date:'260929',job:'axon',status:'dispatched',line_position:1}]); await wait(1200);
  check(q.all('.mach')[1]?.textContent.includes('starts when the running one is finished'),'progress: a free computer says the next date waits for this one');

  const errs=[off,h,bad,s,a,m,g,q].flatMap(x=>x.errors);
  check(!errs.length,'no errors on any page'+(errs[0]?': '+errs[0].slice(0,400):''));
  console.log(fails.length?`\n${fails.length} failed`:'\nall ok');
  process.exit(fails.length?1:0);
})();
