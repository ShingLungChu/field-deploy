// Dictionary candidate/pagination contracts without browser or network.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const context={projectId:'large-project',esc:x=>String(x??'').replaceAll('<','&lt;'),header:()=>''};
vm.createContext(context);
for(const file of ['lists','workspace'])vm.runInContext(fs.readFileSync('field_deploy/static/'+file+'.js','utf8'),context);
const project={id:'large-project',module_dictionary:[{id:'existing',name:'已有',enabled:false}],applications:[
  {module_id:'same',name:'模块'},{module_id:'same',name:'模块'},
  {module_id:'conflict',name:'甲'},{module_id:'conflict',name:'乙'},
  {module_id:'existing',name:'已有'},
  ...Array.from({length:125},(_,i)=>({module_id:'module-'+i,name:'模块 '+i}))
]};
const rows=context.dictionaryCandidates(project,'applications');
assert.equal(rows.filter(r=>r.id==='same').length,1);
assert.equal(rows.find(r=>r.id==='conflict').status,'conflict');
assert.equal(rows.find(r=>r.id==='existing').status,'exists');
let html=context.dictionaryInitializeBody(project);
assert.equal((html.match(/data-dictionary-select=/g)||[]).length,20);
assert.equal(context.dictionaryWorkspace(project).selected.size,126);
context.listState('dictionary-init').page=7;
html=context.dictionaryInitializeBody(project);
assert.match(html,/module-124/);
assert.equal(context.dictionaryWorkspace(project).selected.size,126);
context.listState('dictionary-init').filters={q:'模块 124'};
html=context.dictionaryInitializeBody(project);
assert.equal((html.match(/data-dictionary-select=/g)||[]).length,1);
assert.doesNotMatch(html,/data-list-pager=/);
assert.equal(context.dictionaryWorkspace(project).selected.size,126);
assert.equal(context.listState('dictionary-init').page,1);
context.dictionaryWorkspace(project).selected.delete('module-124');
context.listState('dictionary-init').filters={};context.dictionaryInitializeBody(project);
assert.equal(context.dictionaryWorkspace(project).selected.has('module-124'),false);
assert.equal(project.module_dictionary[0].enabled,false);
assert.equal(context.localRows('dictionary',project,{enabled:'no'}).length,1);
assert.equal(context.localRows('dictionary',project,{enabled:'yes'}).length,0);
assert.equal(context.dictionaryWorkspace({id:'empty',module_dictionary:[]}).view,'initialize');
assert.equal(context.dictionaryWorkspace({id:'populated',module_dictionary:[{id:'x'}]}).view,'maintenance');
console.log('PASS: dictionary duplicate/conflict preview, disabled rows, 128-row initialization paging, filtered selection retention, and empty/populated defaults');
