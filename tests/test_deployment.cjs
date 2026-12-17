// Actual plan UI with in-memory DOM/API doubles; no browser, sockets or servers.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
function fixture(){
  const nodes={
    '#deploy-app':{value:'ptms'}, '#artifact-file':{},
    'input[name=mode]:checked':{value:'incremental'}, '#restart-after':{checked:false},
    '#plan-panel':{innerHTML:''}, '#resolve-jars':{}, '#execute-btn':{},
    '#confirm-plan':{checked:false}, '#jar-choice-0':{value:''}
  };
  const requests=[], errors=[];
  const context={projectId:'site',artifact:{id:'material'},plan:null,view:'deploy',
    $:q=>nodes[q], esc:v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
    fieldError:(field,message)=>errors.push(message),readableError:e=>e.message,
    busy:(button,fn)=>fn(),refresh:async()=>{},render:()=>{},showJob:async()=>{},
    api:async(path,options)=>{requests.push({path,body:options.body});return path==='/deploy'?{id:'job'}:context.response}
  };
  context.response={host:'sandbox',application:'ptms',target:'/data/apps/ptms',backup:'/backup',protected:['bin','config'],warnings:[],note:'',
    plan_id:'inspected-id',files:['target/lib/bmms-service-1.2.4.jar'],backup_files:['target/lib/bmms-service-1.2.3.jar'],
    jar_mappings:[{source:'customer-patch.jar',target:'target/lib/bmms-service-1.2.4.jar',existing:['target/lib/bmms-service-1.2.3.jar'],
      identity:{module:'com.example:bmms-service',version:'1.2.4'},old_identity:{version:'1.2.3'},basis:'JAR 内部模块信息'}]};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync('field_deploy/static/lists.js','utf8'),context);
  vm.runInContext(fs.readFileSync('field_deploy/static/deployment.js','utf8'),context);
  vm.runInContext(fs.readFileSync('field_deploy/static/app.js','utf8').match(/function invalidatePlan\([^\n]+/)[0],context);
  return {context,nodes,requests,errors};
}
(async()=>{
  let {context,nodes,requests,errors}=fixture();
  await context.makePlan();
  assert.match(nodes['#plan-panel'].innerHTML,/自动匹配 1 项/);
  assert.doesNotMatch(nodes['#plan-panel'].innerHTML,/id="jar-choice-/);
  assert.match(nodes['#plan-panel'].innerHTML,/com.example:bmms-service/);
  assert.match(nodes['#plan-panel'].innerHTML,/target\/lib\/bmms-service-1.2.4.jar/);
  await nodes['#execute-btn'].onclick({target:{}});
  assert.match(errors.pop(),/勾选确认/);
  assert.equal(requests.filter(x=>x.path==='/deploy').length,0);
  nodes['#confirm-plan'].checked=true;
  await nodes['#execute-btn'].onclick({target:{}});
  assert.equal(requests.at(-1).body.plan_id,'inspected-id');
  assert.equal(requests.at(-1).body.confirmed,true);

  ({context,nodes,requests,errors}=fixture());
  context.response={...context.response,plan_id:undefined,jar_unresolved:[{source:'patch.jar',identity:{},reason:'无法唯一关联模块'}],
    jar_inventory:[{path:'target/lib/bmms-service-1.2.3.jar',identity:{module:'bmms-service',version:'1.2.3'}}]};
  await context.makePlan();
  assert.doesNotMatch(nodes['#plan-panel'].innerHTML,/id="execute-btn"/);
  assert.match(nodes['#plan-panel'].innerHTML,/id="jar-choice-0" required/);
  await nodes['#resolve-jars'].onclick({target:{}});
  assert.equal(requests.length,1);assert.match(errors.pop(),/请选择/);
  nodes['#jar-choice-0'].value='target/lib/bmms-service-1.2.3.jar';
  await nodes['#resolve-jars'].onclick({target:{}});
  assert.equal(requests.at(-1).body.jar_choices['patch.jar'],'target/lib/bmms-service-1.2.3.jar');

  ({context,nodes}=fixture());
  context.response={...context.response,jar_unresolved:[{source:'target/unknown.jar',identity:{},candidates:['target/lib/one.jar'],reason:'需要确认'}],
    jar_inventory:[{path:'target/lib/one.jar',identity:{}},{path:'unrelated/other.jar',identity:{}}]};
  await context.makePlan();
  assert.match(nodes['#plan-panel'].innerHTML,/仅 1 项需要处理/);
  assert.match(nodes['#plan-panel'].innerHTML,/value="target\/lib\/one.jar"/);
  assert.doesNotMatch(nodes['#plan-panel'].innerHTML,/value="unrelated\/other.jar"/);

  ({context,nodes,requests}=fixture());
  context.response={...context.response,jar_unresolved:[{source:'dep.jar',identity:{},candidates:[],reason:'请选择新增位置',allow_new:true,new_name:'dep-1.jar',target_directories:['target/lib']}],jar_inventory:[]};
  await context.makePlan({'dep.jar':'old.jar'});
  assert.match(nodes['#plan-panel'].innerHTML,/value="new:target\/lib\/dep-1.jar"/);
  nodes['#jar-choice-0'].value='new:target/lib/dep-1.jar';
  await nodes['#resolve-jars'].onclick({target:{}});
  assert.equal(requests.at(-1).body.jar_targets['dep.jar'],'target/lib/dep-1.jar');
  assert.equal(requests.at(-1).body.jar_choices['dep.jar'],undefined);

  // A new app with no inventory or detected directories can still specify a new path.
  ({context,nodes,requests,errors}=fixture());
  context.response={...context.response,jar_unresolved:[{source:'new.jar',identity:{},candidates:[],reason:'需要新增位置',allow_new:true,new_name:'new.jar',target_directories:[]}],jar_inventory:[]};
  await context.makePlan();
  assert.match(nodes['#plan-panel'].innerHTML,/<input id="jar-choice-0" required/);
  nodes['#jar-choice-0'].value='../outside.jar';
  await nodes['#resolve-jars'].onclick({target:{}});
  assert.equal(requests.length,1);assert.match(errors.pop(),/相对 JAR 路径/);
  nodes['#jar-choice-0'].value='target/lib/new.jar';
  await nodes['#resolve-jars'].onclick({target:{}});
  assert.equal(requests.at(-1).body.jar_targets['new.jar'],'target/lib/new.jar');

  ({context,nodes}=fixture());
  context.response.jar_mappings.push({source:'target/lib/new.jar',target:'target/lib/new.jar',existing:[],status:'add',selection:'auto',identity:{module:'new'},basis:'目录结构'});
  await context.makePlan();
  assert.match(nodes['#plan-panel'].innerHTML,/新增 1 项/);
  assert.doesNotMatch(nodes['#plan-panel'].innerHTML,/id="jar-choice-/);

  // Navigating away while inspection succeeds or fails must not touch a removed view.
  for(const failure of [false,true]){
    ({context,nodes}=fixture());let finish;
    context.api=()=>new Promise((resolve,reject)=>finish=()=>failure?reject(Error('probe failed')):resolve(context.response));
    const pending=context.makePlan();delete nodes['#plan-panel'];finish();await pending;
    assert.equal(context.plan,null);
  }
  // A slow old response cannot replace a newer result, even with identical selections.
  ({context,nodes}=fixture());const pending=[];
  context.api=()=>new Promise(resolve=>pending.push(resolve));
  const first=context.makePlan(),second=context.makePlan();
  pending[1]({...context.response,plan_id:'new'});await second;
  pending[0]({...context.response,plan_id:'old'});await first;
  assert.equal(context.plan.plan_id,'new');
  context.invalidatePlan();assert.equal(context.plan,null);
  nodes['#confirm-plan'].checked=true;
  await nodes['#execute-btn'].onclick({target:{}});
  assert.equal(pending.length,2);
  // Inventory and metadata are text, including filenames with HTML characters.
  assert.doesNotMatch(context.jarMappingTable({jar_mappings:[{source:'<script>',target:'<bad>',existing:['<old>'],identity:{module:'<module>'}}]}),/<script>|<bad>|<old>|<module>/);
  console.log('PASS: module/path review, required mapping and confirmation, plan receipt, stale response and navigation guards, text escaping');
})().catch(error=>{console.error(error);process.exitCode=1});
