// Custom pipelines: the Pipelines tab and its builder, picking a saved
// pipeline under Add recordings, and how a custom run is named on Progress.
// The builder's checks come from the real rules (orchestration/recipes.py).
//
//   node pipelines_ui.js

const fs=require('fs'); const path=require('path'); const {JSDOM}=require('jsdom');
const {execFileSync}=require('child_process');
const code=fs.readFileSync(path.join(__dirname,'..','orchestration','static','app.js'),'utf8');
const ORCH=path.join(__dirname,'..','orchestration');

// What /api/recipes/check answers, from recipes.py itself.
const rules=steps=>JSON.parse(execFileSync('python3',['-c',`
import json, sys
sys.path.insert(0, ${JSON.stringify(ORCH)})
import recipes
steps = {k: (json.loads(sys.argv[1]).get(k) or "") for k in recipes.STEP_KEYS}
bad = recipes.problems(steps)
print(json.dumps({"steps": recipes.choices(steps), "problems": bad, "summary": recipes.summary(steps),
                  "plan": None if bad else recipes.plan({"steps": steps, "settings": {}}),
                  "default_steps": recipes.DEFAULT_STEPS}))`,JSON.stringify(steps)]).toString());

const LAB='/nas/BenShalomLab', B6J=LAB+'/B6J_09092026_PVS/B6J_09092026_PVS';
const PROJECTS=[{path:B6J,name:'B6J_09092026_PVS',added_by:'Ana',added_by_email:'ana@lab.org',added_at:'2026-11-01T10:00:00Z',
  paused:false,exists:true,dates_found:1,dates_tracked:0,counts:{},last_checked:new Date().toISOString()}];
const MIX={prepare:'nextflow',clean:'nextflow',spikes:'nextflow_ks4',tidy:'standard',reports:'standard',export:'skip'};
const SAVED={id:'r1',name:'NF sort, standard bursts',steps:MIX,settings:{'spikes.nextflow_ks4':{batch_size:25000}},
  folder:'NF-sort-standard-bursts-abc123',summary:'Nextflow: prepare, clean, spikes · MEA Orchestration: tidy, reports',
  created_by:'Ana',updated_by:'Ana',updated_at:'2026-12-16T10:00:00+00:00'};
const ON={executor:'slurm',nextflow_enabled:true,nextflow_output_dir:'/out-nf',nextflow_max_jobs:2,nextflow_problems:[],
  custom_enabled:true,custom_output_dir:'/out-custom',custom_problems:[]};

function page(hash,cfg,runs=[]){
  const dom=new JSDOM('<!DOCTYPE html><div id="root"></div>',{runScripts:'dangerously',pretendToBeVisual:true,url:'http://localhost:8766/#'+hash});
  const w=dom.window;
  global.window=w; global.document=w.document; global.navigator=w.navigator;
  global.HTMLElement=w.HTMLElement; global.Element=w.Element;
  global.requestAnimationFrame=w.requestAnimationFrame; global.cancelAnimationFrame=w.cancelAnimationFrame;
  const posts=[];
  const base=rules({});
  const data={
   '/api/status':{running:false,runs,counts:{},events:[],candidates:[],scanning:false,resumable:0,projects:PROJECTS,
     output_dir:'/out',enabled_jobs:['network'],limits:{network:1},active_jobs:{}},
   '/api/config':{env:{},watch_dirs:PROJECTS,driver_options:{output_dir:'/out',skip_spikesorting:true},run_network:true,
     run_activity:false,max_concurrent_network:1,max_concurrent_activity:2,settle_seconds:600,poll_seconds:30,
     cluster_ready:true,slurm_client:'/usr/local/bin/mea-slurm',...(cfg||{})},
   '/api/schema':{groups:[]},'/api/queue':{batches:[],queued:[{path:B6J+'/260929',job:'custom'}],skipped:[]},
   '/api/handoff':{state:'idle'},'/api/overview':{running:[],attention:[],recent:[],counts:{},limits:{},active_jobs:{},projects:PROJECTS},
   '/api/system':{ready:false},'/api/history':{total:0,runs:[],projects:[]},'/api/reports':{reports:[]},'/api/logs':{lines:[]},
   '/api/audit':{entries:[]},'/api/me':{user:{id:1,name:'Test Person',email:'test@lab.org'}},
   '/api/browse':{path:B6J,parent:LAB,entries:[{name:'260929',path:B6J+'/260929',is_run:true,recordings:1,finished:true}]},
   '/api/queue/inspect':{folders:[{path:B6J+'/260929',name:'260929',exists:true,jobs:[{job:'custom',label:'Custom pipeline',
     status:'new',analysed:false,previous:null,in_flight:null}]}]},
   '/api/recipes':{recipes:[SAVED],steps:base.steps,default_steps:base.default_steps,import_ready:false},
  };
  w.fetch=(u,opt)=>{const p=String(u).split('?')[0], body=opt?.body?JSON.parse(opt.body):{};
    if(opt&&opt.method&&opt.method!=='GET') posts.push({p,m:opt.method,body});
    let out=(opt&&opt.method==='POST'&&!data[p])?{ok:true}:(data[p]??{ok:true});
    if(p==='/api/recipes/check') out=rules(body.steps);
    if(p==='/api/recipes'&&opt?.method==='POST') out={recipe:{...SAVED,id:'r2',name:body.name,steps:body.steps}};
    return Promise.resolve({ok:true,status:200,json:()=>Promise.resolve(out),text:()=>Promise.resolve(JSON.stringify(out))});};
  w.React=require('react'); w.ReactDOM=require('react-dom/client');
  const errors=[];
  w.addEventListener('error',e=>errors.push(e.error?.stack||e.message));
  const el=w.document.createElement('script'); el.textContent=code; w.document.body.appendChild(el);
  const txt=()=>(w.document.getElementById('root').textContent||'')+(w.document.querySelector('.modal')?.textContent||'');
  const btn=re=>[...w.document.querySelectorAll('button')].find(b=>re.test((b.textContent||'').trim()));
  const click=el=>el.dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
  // A step's choice by its visible label.
  const choice=(step,label)=>[...w.document.querySelectorAll(`.seg[aria-label="${step}"] .seg-o`)]
    .find(b=>b.querySelector('.seg-l').textContent.startsWith(label));
  return {w,posts,errors,txt,btn,click,choice};
}
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const fails=[];
const check=(ok,what)=>{console.log((ok?'  ok   ':'  FAIL ')+what); if(!ok) fails.push(what);};

(async()=>{
  const off=page('dashboard',{...ON,custom_enabled:false});
  const list=page('pipelines',ON);
  await wait(900);
  check(!off.btn(/^Pipelines$/)&&!off.txt().includes('Build your own pipeline'),'no Pipelines tab while custom pipelines are off');
  check(!!list.btn(/^Pipelines$/),'Pipelines tab when they are on');
  check(list.txt().includes('NF sort, standard bursts')&&list.txt().includes('NF-sort-standard-bursts-abc123'),
        'saved pipeline listed with its results folder');
  const links=[...list.w.document.querySelectorAll('.pipes .link')].map(l=>[l.className.split(' ')[1],l.querySelector('.link-v').textContent]);
  check(JSON.stringify(links.map(x=>x[0]))===JSON.stringify(['nextflow','nextflow','nextflow','standard','standard','skip'])&&
        links[3][1]==='MEA Orchestration','each step shown with the pipeline doing it');
  check(!/varda/i.test(list.txt())&&!/varda/i.test(code),'no personal name on the page');

  // Build one: Nextflow first, then MEA Orchestration.
  list.click(list.btn(/New pipeline/)); await wait(700);
  check(list.w.document.querySelectorAll('.step').length===6,'the builder has the six steps');
  const save=()=>list.btn(/Save pipeline/);
  check(save()?.disabled,'nothing saved without a name');
  const name=list.w.document.getElementById('pl-name');
  const set=Object.getOwnPropertyDescriptor(list.w.HTMLInputElement.prototype,'value').set;
  set.call(name,'Mix for CDKL5'); name.dispatchEvent(new list.w.Event('input',{bubbles:true}));
  list.click(list.choice('Prepare recording','Convert to NWB')); await wait(500);
  list.click(list.choice('Clean the signal','Nextflow preprocessing')); await wait(500);
  list.click(list.choice('Find spikes','Kilosort 4.0.38')); await wait(500);
  list.click(list.choice('Tidy up units','Merge + quality analysis')); await wait(500);
  check(list.txt().includes('MEA Orchestration runs tidy, reports on what Nextflow handed over'),'the plan says who runs what');
  // MEA Orchestration reads the well, Nextflow cleans it: no import step needed.
  list.click(list.choice('Prepare recording','Read the Maxwell file')); await wait(600);
  check(list.txt().includes('MEA Orchestration reads each well, then Nextflow runs preprocessing, sorting, then MEA Orchestration runs tidy, reports on what Nextflow handed over')&&!save().disabled,
        'step 1 by MEA Orchestration, step 2 by Nextflow, in order');
  list.click(list.choice('Prepare recording','Convert to NWB')); await wait(500);
  // Standard cleaning, then Nextflow sorting: not possible yet, and it says why.
  list.click(list.choice('Clean the signal','High-pass')); await wait(500);
  const nf=list.choice('Find spikes','Kilosort 4.0.38');
  check(list.w.document.querySelector('.step-why')?.textContent.includes('import step')&&save().disabled,
        'Nextflow after a standard step is refused, with the reason');
  check(list.choice('Find spikes','Kilosort 4.1.1')&&!list.choice('Find spikes','Kilosort 4.1.1').disabled,
        'MEA Orchestration’s Kilosort is still offered');
  list.click(list.choice('Clean the signal','Nextflow preprocessing')); await wait(600);
  check(!save().disabled,'fixed again, it can be saved');
  // Its settings, under Advanced.
  const adv=[...list.w.document.querySelectorAll('.step-adv')];
  check(adv.length>=2&&list.txt().includes('Motion correction')&&list.txt().includes('Kilosort batch size'),
        'settings under Advanced, per step');
  list.click(save()); await wait(500);
  const post=list.posts.find(x=>x.p==='/api/recipes'&&x.m==='POST');
  check(post&&post.body.name==='Mix for CDKL5'&&JSON.stringify(post.body.steps)===JSON.stringify(MIX),
        'saved with its name and steps');

  // Use it for dates.
  const add=page('add',ON);
  await wait(400);
  const sel=add.w.document.querySelector('[aria-label=Pipeline]');
  check([...sel.querySelectorAll('optgroup option')].some(o=>o.textContent==='NF sort, standard bursts'),
        'saved pipelines in the Pipeline choice');
  sel.value='recipe:r1'; sel.dispatchEvent(new add.w.Event('change',{bubbles:true})); await wait(700);
  check(add.txt().includes('Nextflow: prepare, clean, spikes · MEA Orchestration: tidy, reports'),'its steps shown');
  const ins=add.posts.filter(x=>x.p==='/api/queue/inspect').at(-1);
  check(ins?.body.lane==='custom'&&ins.body.recipe_id==='r1','checked against that pipeline');
  add.click(add.w.document.querySelector('.tile input[type=checkbox]')); await wait(150);
  add.click(add.btn(/Analyse 1 date/)); await wait(400);
  const q=add.posts.find(x=>x.p==='/api/queue');
  check(q?.body.lane==='custom'&&q.body.recipe_id==='r1','queued with that pipeline');

  // On Progress, a custom run is named by its pipeline; resume keeps its recipe.
  const run={path:B6J+'/260929::custom',folder:B6J+'/260929',run:'260929',job:'custom',status:'held',
    job_label:'Custom pipeline: NF sort, standard bursts',recipe:{id:'r1',name:'NF sort, standard bursts',steps:MIX}};
  const prog=page('progress',ON,[run]);
  await wait(900);
  check(prog.txt().includes('Custom pipeline'),'Progress names the custom pipeline');
  const resume=prog.btn(/Resume/);
  if(resume){prog.click(resume); await wait(400);}
  const r=prog.posts.find(x=>x.p==='/api/queue');
  check(r&&r.body.lane==='custom'&&r.body.recipe_id==='r1'&&r.body.keep_recipe===true,'resume keeps the recipe it was added with');

  const errs=[off,list,add,prog].flatMap(p=>p.errors);
  check(!errs.length,'no page errors'+(errs.length?': '+errs[0]:''));
  console.log(fails.length?`\n${fails.length} FAILED`:'\nall passed');
  process.exit(fails.length?1:0);
})();
