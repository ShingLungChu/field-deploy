// Execute the real application editor save callback with a synthetic form and API.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
async function editAndSave(existingMode){
  const application=existingMode?{id:'app',module_id:'ptms',name:'付款',server_id:'server',directory:'/data/apps/ptms',jar_match_mode:existingMode,log_path:'/data/apps/ptms/logs/ptms.log'}:null;
  const project={id:'site',servers:[{id:'server',host:'192.0.2.10'}],module_dictionary:[{id:'ptms',name:'付款'}],applications:application?[application]:[]};
  const elements=new Proxy({}, {get(target,name){return target[name]??=({value:name==='directory'?'/data/apps/ptms':name==='module_id'?'ptms':'',checked:false,addEventListener(){}})}});
  const form={elements};let body,submit,request;
  const context={project:()=>project,esc:v=>String(v??''),field:(name,label)=>`<input name="${name}">`,
    modal:(title,description,html)=>body=html,formSubmit:fn=>submit=fn,dataForm:f=>f,
    $:selector=>selector==='#modal-form'?form:selector==='#dialog'?{close(){}}:{},
    $$:()=>[],crypto:{randomUUID:()=> 'generated'},fieldError(){},notice(){},refresh:async()=>{},
    api:async(path,options)=>request={path,...options}};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync('field_deploy/static/forms.js','utf8'),context);
  context.enhanceForm=()=>{};
  context.fieldError=()=>{};
  context.editApp(application?.id);
  assert.doesNotMatch(body,/name="jar_match_mode"/);
  assert.match(body,/所有增量 JAR 统一/);
  await submit({module_id:'ptms',server_id:'server',directory:'/data/apps/ptms',additional_ports:'',version:'',process_keyword:'',restart_args:'',timeout_seconds:'180',
    log_path:'/data/apps/ptms/logs/ptms.log',log_encoding:'utf-8',success_patterns:'启动成功',protected_dirs:'bin,config,logs',jar_target:'',jar_directory:'target/lib',java_home:'',login_shell:'on',
    nacos_url:'',nacos_service:'',nacos_namespace:'',nacos_group:'DEFAULT_GROUP',nacos_instance_ip:'',nacos_instance_port:'',nacos_cluster:'',nacos_access_token:''});
  assert.equal(request.body.jar_match_mode,existingMode||'exact');
  assert.equal(request.body.jar_directory,'target/lib');
}
(async()=>{
  for(const mode of ['module','exact',null])await editAndSave(mode);
  console.log('PASS: automatic JAR rules with no obsolete selector; saved legacy setting retained for existing apps and defaulted for new apps');
})().catch(error=>{console.error(error);process.exitCode=1});
