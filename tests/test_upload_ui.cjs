// Material staging and the single upload/parse/scan action; no browser, sockets or servers.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
function fixture(){
  const zone={classList:{add(){},remove(){}},contains:()=>false};
  const nodes={
    '#deploy-app':{value:'ptms'}, '#artifact-file':{files:[{name:'patch.tar',size:25}],value:'patch.tar'},
    '#artifact-directory':{files:[],value:''}, '#material-dropzone':zone,'#material-selection':{innerHTML:'',textContent:''},
    '#artifact-info':{innerHTML:''}, '#plan-panel':{innerHTML:''},
    'input[name=mode]:checked':{value:'incremental'}, '#restart-after':{checked:false},
    '#execute-btn':{}, '#confirm-plan':{checked:false}
  };
  const requests=[],errors=[];
  class FormData {constructor(){this.entries=[]}append(...entry){this.entries.push(entry)}}
  const context={projectId:'site',artifact:null,plan:null,view:'deploy',FormData,
    $:s=>nodes[s],esc:v=>String(v??''),size:n=>n+' B',fieldError:(field,error)=>errors.push(error),readableError:e=>e.message,
    busy:(button,fn)=>fn(),refresh:async()=>{},render:()=>{},showJob:async()=>{},renderArtifact:()=>{nodes['#artifact-info'].innerHTML=context.artifact.id},
    api:async(path,options)=>{requests.push({path,body:options.body});return path.startsWith('/artifacts')?{id:'uploaded'}:context.response}
  };
  context.response={host:'sandbox',application:'ptms',target:'/app/ptms',backup:'/backup',protected:['bin','config'],warnings:[],note:'',files:['target/lib/a.jar'],plan_id:'receipt',
    jar_mappings:[{source:'target/lib/a.jar',target:'target/lib/a.jar',existing:['target/lib/a.jar'],basis:'路径一致',selection:'auto'}]};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync('field_deploy/static/lists.js','utf8'),context);
  vm.runInContext(fs.readFileSync('field_deploy/static/deployment.js','utf8'),context);
  vm.runInContext(fs.readFileSync('field_deploy/static/app.js','utf8').match(/function invalidatePlan\([^\n]+/)[0],context);
  return {context,nodes,requests,errors};
}
function fileEntry(name){return {name,isFile:true,file:resolve=>resolve({name,size:5})}}
function directoryEntry(name,batches){return {name,isDirectory:true,createReader(){let index=0;return {readEntries:resolve=>resolve(batches[index++]||[])}}}}
(async()=>{
  let {context,nodes,requests}=fixture();
  const controls=context.deploymentUploadControls();
  assert.match(controls,/accept="[^"]*\.tar,/);
  assert.match(controls,/id="artifact-directory"[^>]*webkitdirectory/);
  assert.doesNotMatch(controls,/<button|上传并|上传文件并/);
  context.bindDeploymentUpload();nodes['#artifact-file'].onchange();
  assert.equal(requests.length,0,'selecting a file must only stage it');
  assert.match(nodes['#material-selection'].innerHTML,/已暂存 1 个文件/);
  await context.generateDeploymentPlan();
  assert.deepEqual(requests.map(r=>r.path),['/artifacts','/plan']);
  assert.equal(requests[1].body.mode,'incremental');assert.equal(context.plan.plan_id,'receipt');
  assert.equal(requests.some(r=>r.path==='/deploy'),false);
  // Planning a new target reuses the material already uploaded by this selection.
  context.invalidatePlan();await context.generateDeploymentPlan();
  assert.deepEqual(requests.map(r=>r.path),['/artifacts','/plan','/plan']);

  ({context,nodes,requests}=fixture());
  nodes['#artifact-directory'].files=[{name:'a.jar',webkitRelativePath:'target/a.jar',size:10},{name:'b.jar',webkitRelativePath:'target/lib/b.jar',size:10}];
  context.bindDeploymentUpload();nodes['#artifact-directory'].onchange();
  assert.equal(requests.length,0);
  await context.generateDeploymentPlan();
  assert.deepEqual(requests.map(r=>r.path),['/artifacts/directory','/plan']);
  assert.deepEqual(requests[0].body.entries.map(e=>[e[0],e[2]]),[['files','target/a.jar'],['files','target/lib/b.jar']]);

  ({context,nodes,requests}=fixture());
  const root=directoryEntry('target',[[fileEntry('a.jar')],[directoryEntry('lib',[[fileEntry('b.jar')],[fileEntry('c.jar')],[]])],[]]);
  const transfer={items:[{kind:'file',webkitGetAsEntry:()=>root}]};
  context.bindDeploymentUpload();await nodes['#material-dropzone'].ondrop({preventDefault(){},dataTransfer:transfer});
  assert.equal(requests.length,0,'dropping a directory must only stage it');
  await context.generateDeploymentPlan();
  assert.deepEqual(requests[0].body.entries.map(e=>e[2]),['target/a.jar','target/lib/b.jar','target/lib/c.jar']);

  ({context,nodes,requests}=fixture());
  context.stageMaterial([{file:{name:'a.jar',size:5},path:'a.jar'},{file:{name:'b.jar',size:5},path:'b.jar'}]);
  await context.generateDeploymentPlan();
  assert.deepEqual(requests[0].body.entries.map(e=>e[2]),['materials/a.jar','materials/b.jar']);

  ({context,nodes}=fixture());const failures=[];
  context.fieldError=(field,error)=>failures.push(error);
  context.materialSelectionChanged(nodes['#artifact-file'],nodes['#artifact-directory']);
  context.api=async()=>{throw Error('物料路径错误')};await context.generateDeploymentPlan();
  assert.equal(failures.at(-1),'物料路径错误');assert.equal(context.artifact,null);

  for(const change of ['file','application','mode-roundtrip','page','project']){
    ({context,nodes}=fixture());let complete,calls=0;
    context.materialSelectionChanged(nodes['#artifact-file'],nodes['#artifact-directory']);
    context.api=()=>{calls++;return new Promise(resolve=>complete=resolve)};
    const pending=context.generateDeploymentPlan();
    if(change==='file'){nodes['#artifact-file'].files=[{name:'new.jar',size:1}];context.materialSelectionChanged(nodes['#artifact-file'],nodes['#artifact-directory'])}
    if(change==='application')nodes['#deploy-app'].value='other';
    if(change==='mode-roundtrip'){nodes['input[name=mode]:checked'].value='full';context.invalidatePlan();nodes['input[name=mode]:checked'].value='incremental';context.invalidatePlan()}
    if(change==='page')delete nodes['#plan-panel'];
    if(change==='project')context.projectId='another';
    complete({id:'stale'});await pending;
    assert.equal(calls,1,change);assert.equal(context.artifact,null,change);
  }
  // An older recursive drop must not overwrite a newer picker selection.
  ({context,nodes}=fixture());let finishRead;
  const delayed={name:'old.jar',isFile:true,file:resolve=>finishRead=()=>resolve({name:'old.jar',size:1})};
  context.bindDeploymentUpload();
  const dropping=nodes['#material-dropzone'].ondrop({preventDefault(){},dataTransfer:{items:[{kind:'file',webkitGetAsEntry:()=>delayed}]}});
  nodes['#artifact-file'].onchange();finishRead();await dropping;
  assert.match(nodes['#material-selection'].innerHTML,/patch.tar/);
  assert.doesNotMatch(nodes['#material-selection'].innerHTML,/old.jar/);
  console.log('PASS: stage-only file/folder/recursive drop, one plan action, grouped loose JARs, cached upload reuse, inline errors and stale input/target/navigation/drop guards');
})().catch(error=>{console.error(error);process.exitCode=1});
