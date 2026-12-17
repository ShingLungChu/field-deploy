// Real deployment handlers in a small DOM tree; all calls stay in memory.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const decode=text=>String(text).replace(/&quot;/g,'"').replace(/&#39;/g,"'").replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&amp;/g,'&');
class Element{
  constructor(tag='div',attrs={}){this.tag=tag;this.attrs=attrs;this.children=[];this.dataset={};this.value=attrs.value||'';this.checked='checked'in attrs;this.disabled='disabled'in attrs;this.textContent='';this.classList={add(){},remove(){}};for(const [key,value]of Object.entries(attrs))if(key.startsWith('data-'))this.dataset[key.slice(5).replace(/-([a-z])/g,(_,c)=>c.toUpperCase())]=value}
  set innerHTML(html){this.html=html;this.children=[];const stack=[this];let end=0;const tags=/<\/?[^>]+>/g;let match;
    while((match=tags.exec(html))){const text=decode(html.slice(end,match.index));stack.at(-1).textContent+=text;end=tags.lastIndex;const token=match[0];if(token.startsWith('</')){const closed=stack.pop();if(closed.tag==='textarea')closed.value=closed.textContent;if(closed.tag==='select'){const opts=closed.children.filter(x=>x.tag==='option');closed.value=(opts.find(x=>'selected'in x.attrs)||opts[0])?.value||''}continue}
      const name=token.match(/^<([\w-]+)/)?.[1];if(!name)continue;const attrs={};for(const a of token.slice(name.length+1,-1).matchAll(/([\w-]+)(?:="([^"]*)")?/g))attrs[a[1]]=decode(a[2]??'');const child=new Element(name,attrs);child.parent=stack.at(-1);child.parent.children.push(child);if(!['input','br','hr','img','meta','link'].includes(name))stack.push(child);
    }
  }
  get innerHTML(){return this.html||''}
  focus(){this.focused=true}
}
function descendants(root){return root.children.flatMap(child=>[child,...descendants(child)])}
function matches(node,selector){
  if(selector.startsWith('#'))return node.attrs.id===selector.slice(1);
  const attribute=selector.match(/^([\w-]+)?\[([\w-]+)(?:=([^\]]+))?\](:checked)?$/);
  if(attribute)return(!attribute[1]||node.tag===attribute[1])&&attribute[2]in node.attrs&&(!attribute[3]||node.attrs[attribute[2]]===attribute[3].replace(/^['"]|['"]$/g,''))&&(!attribute[4]||node.checked);
  return node.tag===selector;
}
function fixture(){
  const document=new Element(),requests=[],errors=[];
  const project={id:'site',servers:Array.from({length:180},(_,i)=>({id:'server-'+i,alias:'主机 '+i,host:'192.0.2.'+i,scan_roots:['/data/app-'+i]})),applications:[{id:'app',server_id:'server-0',directory:'/data/app-0',name:'应用'}]};
  const $$=(selector,root=document)=>descendants(root).filter(node=>selector.split(',').some(part=>matches(node,part.trim())));
  const $=(selector,root=document)=>$$(selector,root)[0];
  const context={projectId:'site',artifact:{id:'material'},plan:null,view:'deploy',document,project:()=>project,$,$$,header:title=>`<h1>${title}</h1>`,size:n=>n+' B',
    esc:value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
    fieldError:(field,message)=>{errors.push(message);const output=field&&$('#'+field.attrs.id+'-error');if(output)output.textContent=message},readableError:error=>error.message,
    busy:(button,fn)=>fn(),refresh:async()=>{},render(){},showJob:async()=>{},notice(){},renderArtifact(){},
    api:async(path,options)=>{requests.push({path,body:options.body});return path==='/deploy'?{id:'job'}:path==='/batch/deploy'?{jobs:[{}]}:path==='/batch/export'?{directory:'/offline',archive:'/offline.zip',scripts:[]}:context.response}
  };
  vm.createContext(context);
  for(const file of ['lists.js','deployment.js'])vm.runInContext(fs.readFileSync('field_deploy/static/'+file,'utf8'),context);
  vm.runInContext(fs.readFileSync('field_deploy/static/app.js','utf8').match(/function invalidatePlan\([^\n]+/)[0],context);
  const mount=html=>document.innerHTML=html;
  const base=()=>mount('<input name="deployment-scope" value="single" checked><select id="deploy-app"><option value="app">app</option></select><input name="mode" value="incremental" checked><input id="restart-after"><input id="artifact-file"><div id="plan-panel"></div>');
  const page=(key,n)=>{const root=$$('[data-list-pager]',$('#'+key)).find(node=>node.dataset.listPager===key);$('#list-'+key+'-jump',root).value=String(n);$('[data-list-jump-submit]',root).onclick()};
  const search=(key,query)=>{$('#'+key+'-query').value=query;$('#'+key+'-search').onclick()};
  const click=id=>$('#'+id).onclick({target:$('#'+id)});
  context.response={plan_id:'receipt',host:'sandbox',application:'app',target:'/data/app',backup:'/backup',protected:['bin','config'],warnings:[],note:'',
    files:Array.from({length:180},(_,i)=>`target/lib/module-${i}.jar`),backup_files:Array.from({length:180},(_,i)=>`target/lib/old-${i}.jar`),
    jar_mappings:Array.from({length:180},(_,i)=>({source:`patch-${i}.jar`,target:`target/lib/module-${i}.jar`,existing:[`target/lib/old-${i}.jar`],identity:{module:'module-'+i},basis:'模块信息'}))};
  return{context,project,requests,errors,$,$$,mount,base,page,search,click};
}
(async()=>{
  let f=fixture();const{context,project}=f;
  f.mount(context.renderDeployment(project));context.bindDeployment(project);
  assert.equal(f.$$('[data-scan-server]').length,20);
  let config=context.readDeploymentConfiguration();assert.equal(config.targets.length,180);
  f.$('#batch-roots-0').value='/data/changed-root';f.$('#batch-roots-0').oninput();
  f.$('#batch-server-1').checked=false;f.$('#batch-server-1').onchange();
  context.plan={plan_id:'still-current'};
  f.page('deployment-targets',9);assert.ok(f.$('#batch-server-179'));
  f.$('#batch-roots-179').value='/opt/final-app';f.$('#batch-roots-179').oninput();
  context.plan={plan_id:'still-current'};
  f.search('deployment-targets','主机 179');assert.equal(f.$$('[data-scan-server]').length,1);
  assert.equal(context.plan.plan_id,'still-current');
  f.click('deployment-targets-none');assert.equal(context.plan,null);
  config=context.readDeploymentConfiguration();assert.equal(config.targets.length,178);assert.equal(config.targets[0].roots[0],'/data/changed-root');
  f.click('deployment-targets-reset');f.page('deployment-targets',9);assert.equal(f.$('#batch-roots-179').value,'/opt/final-app');assert.equal(f.$('#batch-server-179').checked,false);
  f.click('deployment-targets-all');assert.equal(context.readDeploymentConfiguration().targets.length,180);
  f.$('#batch-roots-179').value='../bad';f.$('#batch-roots-179').oninput();f.page('deployment-targets',1);
  assert.equal(context.readDeploymentConfiguration(),null);assert.ok(f.$('#batch-roots-179'));assert.match(f.$('#batch-roots-179-error').textContent,/绝对目录/);

  // All recognized instances are selected even when 160 rows are off screen.
  f=fixture();f.mount(f.context.renderDeployment(f.project));f.context.bindDeployment(f.project);
  f.context.response={id:'batch-receipt',warnings:[],unmatched:Array.from({length:180},(_,i)=>({source:`unknown-${i}.jar`,reason:'模块未知'})),instances:Array.from({length:180},(_,i)=>({id:'instance-'+i,server_id:'server-'+i,host:'host-'+i,module_name:'module-'+i,directory:'/data/app-'+i,ready:i!==179,reason:i===179?'冲突':'',matched_sources:['shared.jar'],files:['target/lib/shared.jar'],backup_files:[],jar_mappings:[]}))};
  await f.context.generateDeploymentPlan();assert.equal(f.$$('[data-batch-instance]').length,20);
  f.$('#confirm-batch').checked=true;f.page('batch-instances',9);assert.equal(f.$('#confirm-batch').checked,true);assert.ok(f.$('#batch-instance-179').disabled);
  f.search('batch-instances','module-178');assert.equal(f.$$('[data-batch-instance]').length,1);assert.equal(f.$('#confirm-batch').checked,true);
  f.click('batch-instances-none');assert.equal(f.$('#confirm-batch').checked,false);
  f.click('batch-instances-reset');f.page('batch-instances',9);assert.equal(f.$('#batch-instance-178').checked,false);
  f.page('batch-unmatched',9);assert.match(f.$('#batch-unmatched').innerHTML,/unknown-179.jar/);
  await f.click('export-batch');assert.equal(f.requests.at(-1).body.instance_ids.length,178);assert.ok(f.requests.at(-1).body.instance_ids.includes('instance-150'));assert.ok(!f.requests.at(-1).body.instance_ids.includes('instance-178'));
  f.$('#confirm-batch').checked=true;await f.click('execute-batch');assert.equal(f.requests.at(-1).body.instance_ids.length,178);

  // Single-app review exposes every path after the old 150-file cutoff and
  // changing only review filters/pages preserves final confirmation and receipt.
  f=fixture();f.base();await f.context.makePlan();f.$('#confirm-plan').checked=true;
  for(const [key,last]of [['single-mappings','patch-179.jar'],['single-files','module-179.jar'],['single-backups','old-179.jar']]){
    f.page(key,9);assert.match(f.$('#'+key).innerHTML,new RegExp(last));assert.equal(f.$('#confirm-plan').checked,true);
    f.search(key,last);assert.match(f.$('#'+key).innerHTML,/筛选结果 1 项/);assert.equal(f.$('#confirm-plan').checked,true);
  }
  f.click('single-files-reset');
  const pageSize=f.$('[data-list-size]',f.$('#single-files'));pageSize.value='100';pageSize.onchange({target:pageSize});
  f.page('single-files',2);assert.match(f.$('#single-files').innerHTML,/module-179.jar/);assert.match(f.$('#single-files').innerHTML,/第 2 \/ 2 页/);assert.equal(f.$('#confirm-plan').checked,true);
  await f.click('execute-btn');assert.equal(f.requests.at(-1).body.plan_id,'receipt');

  // 125 ambiguous mappings: values survive page/filter changes and validation
  // finds missing values on another page before sending the complete mapping.
  f=fixture();f.base();const choices={};
  f.context.response.jar_unresolved=Array.from({length:125},(_,i)=>({source:`patch-${i}.jar`,reason:'需要确认',candidates:[`lib/old-${i}.jar`],allow_new:true,new_name:`module-${i}.jar`,target_directories:['target/lib']}));
  f.context.response.jar_inventory=Array.from({length:125},(_,i)=>({path:`lib/old-${i}.jar`,identity:{module:'module-'+i}}));
  for(let i=0;i<124;i++)choices[`patch-${i}.jar`]=`lib/old-${i}.jar`;
  await f.context.makePlan(choices);
  f.$('#jar-choice-0').value='new:target/lib/module-0.jar';f.$('#jar-choice-0').onchange();f.page('single-unresolved',7);
  f.search('single-unresolved','patch-0.jar');assert.equal(f.$('#jar-choice-0').value,'new:target/lib/module-0.jar');
  await f.click('resolve-jars');assert.equal(f.requests.length,1);assert.ok(f.$('#jar-choice-124'));assert.match(f.$('#single-unresolved-error').textContent,/1 项未完成/);
  f.$('#jar-choice-124').value='lib/old-124.jar';f.$('#jar-choice-124').onchange();f.page('single-unresolved',1);
  await f.click('resolve-jars');const request=f.requests.at(-1).body;
  assert.equal(Object.keys(request.jar_choices).length,124);assert.equal(request.jar_targets['patch-0.jar'],'target/lib/module-0.jar');assert.equal(request.jar_choices['patch-124.jar'],'lib/old-124.jar');assert.equal(request.jar_choices['patch-0.jar'],undefined);
  console.log('PASS: 180-server/instance/file pagination, all-filtered selection, cross-page roots/choices, 125 unresolved mappings, complete submissions, inline off-page validation and preserved confirmations');
})().catch(error=>{console.error(error);process.exitCode=1});
