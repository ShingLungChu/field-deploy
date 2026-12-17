// Filtering/pagination, offline cross-page state, and async history refresh in a sandbox.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');

function fixture(){
  const nodes={},calls=[],pending=[];
  const node=()=>({innerHTML:'',textContent:'',contains(value){return value===this||value?.parent===this}});
  for(const kind of ['jobs','errors']){
    const root=node(),form=node();root.table=node();root.pager=node();form.error=node();
    nodes['#'+kind+'-history-result']=root;nodes['#'+kind+'-filters']=form;
  }
  const context={URLSearchParams,Date,projectId:'project',view:'jobs',document:{activeElement:null},
    state:{artifacts:[{id:'material',filename:'modules.zip',sha256:'abc12345'}]},
    $:(s,r)=>r?s==='[data-filter-error]'?r.error:s==='[data-history-table]'?r.table:r.pager:nodes[s],
    $$:()=>[],esc:v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
    bindActions(){},date:x=>x,badge:x=>x,readableError:x=>x.message,
    actionText:{deploy:'物料部署',logs:'采集日志'},statusText:{succeeded:'已完成',failed:'失败'},stages:{install:'替换文件'},
    api:path=>{calls.push(path);return new Promise((resolve,reject)=>pending.push({resolve,reject}))}
  };
  vm.createContext(context);vm.runInContext(fs.readFileSync('field_deploy/static/lists.js','utf8'),context);
  return {context,nodes,calls,pending};
}

(async()=>{
  let {context,nodes,calls,pending}=fixture();
  const rows=Array.from({length:117},(_,i)=>i);
  assert.deepEqual(Array.from(context.paginateRows(rows,{page:6,pageSize:20}).items),rows.slice(100));
  assert.equal(context.paginateRows(rows,{page:9,pageSize:100}).page,2);
  assert.equal(context.paginateRows(rows,{page:-2,pageSize:999}).pageSize,20);
  assert.equal(context.paginateRows([]).pages,1);
  assert.match(context.listPager('rows',context.paginateRows(rows)),/共 117 条/);
  assert.match(context.listPager('rows',context.paginateRows(rows)),/跳转页码/);
  const p={id:'project',servers:[{id:'s1',alias:'UAT-PTMS',host:'10.0.0.1',username:'nstc'},{id:'s2',alias:'other',host:'10.0.0.2',username:'other'}],module_dictionary:[{id:'pay',name:'支付'},{id:'core',name:'核心'}],applications:Array.from({length:45},(_,i)=>({id:'app'+i,name:'应用'+i,module_id:i%2?'core':'pay',server_id:i%2?'s2':'s1',directory:'/data/service'+i,log_path:'/data/service'+i+'/logs/app.log',source_app_id:i===0?'source':''}))};
  assert.equal(context.localRows('servers',p,{q:'uat-ptms'}).length,1);
  assert.equal(context.localRows('servers',p,{q:'NSTC'}).length,1);
  assert.equal(context.localRows('apps',p,{server_id:'s1',module_id:'pay',kind:'profile'}).length,1);
  assert.equal(context.localRows('dictionary',p,{q:'支付'})[0].id,'pay');
  const appState=context.listState('apps');appState.page=3;appState.filters={q:'service44'};
  assert.match(context.localListResult('apps',p),/共 1 条/);assert.equal(appState.page,1);
  context.projectId='different';assert.equal(context.listState('apps').page,1);context.projectId='project';assert.equal(context.listState('apps').filters.q,'service44');

  // Selections and per-row options are stored by application ID, not by rendered row.
  const draft=context.offlineDraft(p);Object.assign(draft.get('app1'),{selected:true,action:'deploy',artifact_id:'material',mode:'full',restart:false});Object.assign(draft.get('app44'),{selected:true,action:'logs'});
  context.listState('offline').page=3;
  assert.match(context.offlineTable(p),/name="select_44" checked/);
  assert.doesNotMatch(context.offlineTable(p),/name="select_1"/);
  context.listState('offline').filters={server_id:'s1'};
  assert.equal(context.offlineCommands(p).length,2);
  assert.equal(context.offlineCommands(p)[0].artifact_id,'material');assert.equal(context.offlineCommands(p)[0].mode,'full');assert.equal(context.offlineCommands(p)[0].restart,false);
  assert.equal(context.offlineCommands(p)[1].action,'logs');
  context.listState('offline').filters={};context.listState('offline').page=1;
  assert.match(context.offlineTable(p),/value="material" selected/);
  assert.equal((context.offlineTable(p).match(/data-offline-row=/g)||[]).length,20);

  const query=new URL('http://sandbox'+context.historyQuery('jobs',{page:4,pageSize:50,filters:{from:'2026-12-01',to:'2026-12-02',has_log:'yes',q:'jar'}},'project'));
  assert.equal(query.searchParams.get('page'),'4');assert.equal(query.searchParams.get('has_log'),'yes');
  assert.equal(new Date(query.searchParams.get('after')).getDate(),1);
  assert.equal(new Date(query.searchParams.get('before')).getDate(),3);
  assert.throws(()=>context.historyQuery('jobs',{page:1,pageSize:20,filters:{from:'2026-12-02',to:'2026-12-01'}},'p'),/开始日期/);
  assert.throws(()=>context.historyDate('2026-02-30'),/有效日期/);
  assert.equal(new URL('http://sandbox'+context.historyQuery('errors',{page:1,pageSize:20,filters:{scope:'unlinked'}},'project')).searchParams.get('project_id'),'__unlinked__');
  assert.equal(new URL('http://sandbox'+context.historyQuery('errors',{page:1,pageSize:20,filters:{scope:'all'}},'project')).searchParams.get('project_id'),'');
  // The next calendar midnight follows DST (23 h), rather than adding 24 h.
  const oldTZ=process.env.TZ;process.env.TZ='America/New_York';
  assert.equal((Date.parse(context.historyDate('2026-03-08',true))-Date.parse(context.historyDate('2026-03-08')))/3600000,23);
  if(oldTZ===undefined)delete process.env.TZ;else process.env.TZ=oldTZ;

  const payload=(id,page=1)=>({items:[{id,application_id:'app',created_at:'now',stage:'install',status:'succeeded',action:'deploy',has_application_log:true}],page,page_size:20,pages:6,total:117});
  const first=context.loadHistory('jobs');context.listState('jobs').page=2;const second=context.loadHistory('jobs');
  pending[1].resolve(payload('new-task',2));await second;pending[0].resolve(payload('stale-task'));await first;
  assert.match(nodes['#jobs-history-result'].table.innerHTML,/new-task/);assert.doesNotMatch(nodes['#jobs-history-result'].table.innerHTML,/stale-task/);
  assert.equal(context.listState('jobs').page,2);
  assert.match(nodes['#jobs-history-result'].table.innerHTML,/打开应用日志/);

  // Polling does not rebuild filter forms and leaves a focused pager control in place.
  const root=nodes['#jobs-history-result'],form=nodes['#jobs-filters'];form.innerHTML='unsaved keyword';root.pager.innerHTML='page input being edited';
  context.document.activeElement={parent:root.pager};
  const polling=context.loadHistory('jobs',true);const duplicate=context.loadHistory('jobs',true);assert.equal(calls.length,3);
  pending[2].resolve(payload('updated-task',2));await Promise.all([polling,duplicate]);
  assert.equal(root.pager.innerHTML,'page input being edited');assert.equal(form.innerHTML,'unsaved keyword');assert.match(root.table.innerHTML,/updated-task/);

  // Responses from a prior project or a detached view cannot repaint the current page.
  const old=context.loadHistory('jobs');context.projectId='other';pending[3].resolve(payload('old-project'));await old;
  assert.doesNotMatch(root.table.innerHTML,/old-project/);context.projectId='project';
  const detached=context.loadHistory('jobs');nodes['#jobs-history-result']={...root};pending[4].resolve(payload('detached'));await detached;
  assert.doesNotMatch(root.table.innerHTML,/detached/);
  console.log('List filtering, pagination, cross-page offline state, local dates, and history race tests passed');
})().catch(error=>{console.error(error);process.exitCode=1});
