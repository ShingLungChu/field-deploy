// Multi-host plan review against in-memory DOM and API doubles.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
function fixture(){
  const project={id:'site',servers:[{id:'one',host:'192.0.2.1'},{id:'two',host:'192.0.2.2',scan_roots:['/Applications/apps','/opt/apps']}],applications:[{id:'ptms',name:'付款',server_id:'one',directory:'/data/apps/ptms'}]};
  const nodes={
    'input[name=deployment-scope]:checked':{value:'batch'},'#restart-after':{checked:false},
    '#batch-server-0':{checked:true},'#batch-server-1':{checked:true},
    '#batch-roots-0':{value:'/data/apps/ptms'},'#batch-roots-1':{value:'/Applications/apps\n/opt/apps'},
    '#batch-target-error':{textContent:''},'#artifact-file':{},'#plan-panel':{innerHTML:''},
    '#scan-export-result':{innerHTML:''},'#material-selection':{innerHTML:''},'#artifact-info':{innerHTML:''},
    '#batch-instance-0':{checked:true},'#batch-instance-1':{checked:true},'#batch-instance-2':{checked:false,disabled:true},
    '#batch-selection-summary':{textContent:''},'#batch-selection-error':{textContent:''},
    '#confirm-batch':{checked:false},'#execute-batch':{},'#export-batch':{},'#batch-export-result':{innerHTML:''},
    '#deploy-app':{value:'ptms'},'input[name=mode]:checked':{value:'incremental'}
  };
  const requests=[],errors=[];
  class FormData{constructor(){this.entries=[]}append(...entry){this.entries.push(entry)}}
  const context={projectId:'site',artifact:{id:'material'},plan:null,view:'deploy',project:()=>project,FormData,size:n=>n+' B',renderArtifact(){},
    $:s=>nodes[s],esc:v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
    header:title=>`<h1>${title}</h1>`,fieldError:(field,error)=>errors.push(error),readableError:e=>e.message,
    busy:(button,fn)=>fn(),refresh:async()=>{},render(){},notice(){},
    api:async(path,options)=>{requests.push({path,body:options.body});return path.startsWith('/artifacts')?{id:'fresh-material'}:path==='/batch/deploy'?{batch_id:'batch',jobs:[{},{}]}:path==='/batch/export'?{directory:'/out',batch_id:'offline-id',archive:'/out.zip',scripts:['run-one-local.sh']} : context.response}
  };
  const instance=(id,host,directory)=>({id,server_id:host,host,directory,module_name:'付款',backup:'/data/backups/'+host+'-付款-<YYYYMMDDHHmiss>-batch-plan',ready:true,files:['target/lib/common.jar'],backup_files:['target/lib/common.jar'],matched_sources:['common.jar'],jar_mappings:[]});
  context.response={id:'batch-plan',batch_id:'batch-plan',status:'needs_attention',artifact_id:'material',warnings:[],unmatched:[{source:'missing.jar',reason:'未找到模块'}],instances:[instance('a','one','/data/apps/ptms'),instance('b','two','/Applications/apps/ptms'),{...instance('c','two','/opt/apps/unknown'),ready:false,reason:'模块冲突'}]};
  vm.createContext(context);vm.runInContext(fs.readFileSync('field_deploy/static/lists.js','utf8'),context);
  vm.runInContext(fs.readFileSync('field_deploy/static/deployment.js','utf8'),context);
  vm.runInContext(fs.readFileSync('field_deploy/static/app.js','utf8').match(/function invalidatePlan\([^\n]+/)[0],context);
  return {context,nodes,requests,errors,project};
}
(async()=>{
  let {context,nodes,requests,errors,project}=fixture();
  assert.deepEqual(Array.from(context.deploymentServerRoots(project,project.servers[0])),['/data/apps/ptms']);
  assert.deepEqual(Array.from(context.deploymentServerRoots(project,project.servers[1])),['/Applications/apps','/opt/apps']);
  assert.deepEqual(Array.from(context.deploymentServerRoots({applications:[]},{id:'new'})),['/data']);
  const html=context.renderDeployment(project);
  assert.match(html,/value="batch" checked/);assert.doesNotMatch(html,/id="upload-btn"/);
  assert.match(html,/id="export-scan-btn"/);assert.match(html,/导出不连接目标服务器/);
  assert.doesNotMatch(html,/服务器扫描目录或/);
  const many={servers:Array.from({length:65},(_,i)=>({id:'host'+i,host:'host'+i})),applications:[]};
  assert.equal((context.renderDeployment(many).match(/data-scan-server=/g)||[]).length,20);
  context.renderDeployment(project);
  await context.generateDeploymentPlan();
  assert.equal(requests[0].path,'/batch/plan');assert.equal(requests[0].body.restart,false);
  assert.equal(JSON.stringify(requests[0].body.targets),JSON.stringify([{server_id:'one',roots:['/data/apps/ptms']},{server_id:'two',roots:['/Applications/apps','/opt/apps']}]));
  assert.match(nodes['#plan-panel'].innerHTML,/id="batch-instance-0"[^>]*checked/);
  assert.match(nodes['#plan-panel'].innerHTML,/id="batch-instance-1"[^>]*checked/);
  assert.match(nodes['#plan-panel'].innerHTML,/id="batch-instance-2"[^>]*disabled/);
  assert.match(nodes['#plan-panel'].innerHTML,/missing.jar/);
  assert.match(nodes['#plan-panel'].innerHTML,/部署批次.*batch-plan/);
  for(const host of ['one','two'])assert.ok(nodes['#plan-panel'].innerHTML.includes(host+'-付款-&lt;YYYYMMDDHHmiss&gt;-batch-plan'));
  assert.match(nodes['#batch-selection-summary'].textContent,/已选择 2 个实例/);
  await nodes['#execute-batch'].onclick({target:{}});
  assert.equal(requests.length,1);assert.match(errors.pop(),/勾选确认/);
  nodes['#batch-instance-1'].checked=false;nodes['#batch-instance-1'].onchange();
  nodes['#batch-instance-2'].checked=true; // Even forged UI state cannot include a non-ready instance.
  nodes['#confirm-batch'].checked=true;await nodes['#execute-batch'].onclick({target:{}});
  assert.equal(requests[1].path,'/batch/deploy');assert.equal(requests[1].body.plan_id,'batch-plan');
  assert.equal(JSON.stringify(requests[1].body.instance_ids),'["a"]');assert.equal(requests[1].body.confirmed,true);

  ({context,nodes,requests}=fixture());await context.generateDeploymentPlan();
  await nodes['#export-batch'].onclick({target:{}});
  assert.equal(requests.at(-1).path,'/batch/export');assert.equal(requests.at(-1).body.plan_id,'batch-plan');
  assert.match(nodes['#batch-export-result'].innerHTML,/run-one-local.sh/);
  context.invalidatePlan();await nodes['#execute-batch'].onclick({target:{}});
  assert.equal(requests.length,2);assert.match(nodes['#batch-selection-error'].textContent,/计划已失效/);

  // Fully disconnected export uploads staged material locally and never scans SSH.
  ({context,nodes,requests}=fixture());
  context.stageMaterial([{file:{name:'patch.jar',size:10},path:'patch.jar'}]);
  assert.equal(requests.length,0);
  await context.exportOfflineScan();
  assert.deepEqual(requests.map(request=>request.path),['/artifacts','/batch/export']);
  assert.equal(requests[1].body.artifact_id,'fresh-material');
  assert.equal(requests[1].body.project_id,'site');assert.equal(requests[1].body.restart,false);
  assert.equal(requests[1].body.plan_id,undefined);assert.equal(requests[1].body.instance_ids,undefined);
  assert.equal(requests[1].body.targets.length,2);
  assert.match(nodes['#scan-export-result'].innerHTML,/未连接目标主机/);
  assert.match(nodes['#scan-export-result'].innerHTML,/离线部署批次.*offline-id/);
  assert.match(nodes['#scan-export-result'].innerHTML,/Linux\/macOS/);
  assert.match(nodes['#scan-export-result'].innerHTML,/bash run-one-local.sh/);
  await context.exportOfflineScan();
  assert.deepEqual(requests.map(request=>request.path),['/artifacts','/batch/export','/batch/export']);

  ({context,nodes,requests,errors}=fixture());nodes['#batch-roots-1'].value='../outside';
  await context.generateDeploymentPlan();assert.equal(requests.length,0);assert.ok(errors.some(error=>error.includes('绝对目录')));
  nodes['#batch-server-0'].checked=false;nodes['#batch-server-1'].checked=false;
  await context.generateDeploymentPlan();assert.equal(requests.length,0);assert.match(nodes['#batch-target-error'].textContent,/至少选择/);

  // A response for a former scope or project cannot populate the current plan.
  for(const change of ['scope','project','roots','page']){
    ({context,nodes}=fixture());let finish;
    context.api=()=>new Promise(resolve=>finish=resolve);
    const pending=context.generateDeploymentPlan();
    await Promise.resolve();
    if(change==='scope')nodes['input[name=deployment-scope]:checked'].value='single';
    if(change==='project')context.projectId='other';
    if(change==='roots')nodes['#batch-roots-0'].value='/data/different';
    if(change==='page')delete nodes['#plan-panel'];
    finish(context.response);await pending;assert.equal(context.plan,null,change);
  }
  // Changing scope while a disconnected export runs cannot display a stale bundle.
  ({context,nodes}=fixture());let finishExport;
  context.api=()=>new Promise(resolve=>finishExport=resolve);
  const pendingExport=context.exportOfflineScan();await Promise.resolve();
  nodes['#batch-roots-0'].value='/data/changed';
  finishExport({directory:'/stale',archive:'/stale.zip',scripts:[]});await pendingExport;
  assert.doesNotMatch(nodes['#scan-export-result'].innerHTML,/离线扫描包已生成/);
  console.log('PASS: multi-host default roots without machine cap, per-instance default selection, shared artifact instances, excluded conflicts, selected deploy/export, confirmation and stale-scope guards');
})().catch(error=>{console.error(error);process.exitCode=1});
