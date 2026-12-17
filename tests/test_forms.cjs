// Runs the form contract in an in-memory DOM stub, without a browser/server.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const nodes=new Map();
const form={controls:[],labels:[],querySelector(selector){return this.controls.find(x=>x.attrs['aria-invalid']==='true')}};
const context={document:{getElementById:id=>nodes.get(id)},console,esc:s=>String(s??'').replaceAll('<','&lt;'),
  $$:(selector,root)=>selector==='label'?root.labels:root.controls,
  $:(selector,root)=>selector==='button[type=submit]'?{}:root?.querySelector(selector),
  busy:(button,fn)=>fn()};
vm.createContext(context);
vm.runInContext(fs.readFileSync('field_deploy/static/forms.js','utf8'),context);
function input(name,label,value='',extra={}){
  const element={id:'f-'+name,name,value,type:'text',required:false,disabled:false,min:'',max:'',minLength:-1,pattern:'',form,attrs:{},
    setAttribute(name,value){this.attrs[name]=value},getAttribute(name){return this.attrs[name]},focus(){this.focused=true},...extra};
  form.controls.push(element);form.labels.push({htmlFor:element.id,textContent:label});nodes.set(element.id+'-error',{textContent:''});return element;
}
const username=input('username','登录用户 *','  ',{required:true});
assert.equal(context.validateForm(form),false);
assert.match(nodes.get('f-username-error').textContent,/登录用户/);
assert.equal(username.attrs['aria-invalid'],'true');assert.equal(username.focused,true);
username.value='deploy';assert.equal(context.validateForm(form),true);assert.equal(nodes.get('f-username-error').textContent,'');
const fingerprint=input('host_key','SSH 指纹','');
assert.equal(context.validateField(fingerprint),true);
fingerprint.value='bad';assert.equal(context.validateField(fingerprint),false);
fingerprint.value='SHA256:'+'a'.repeat(43);assert.equal(context.validateField(fingerprint),true);
const password=input('password','登录密码','',{required:true});assert.equal(context.validateField(password),false);
password.required=false;assert.equal(context.validateField(password),true);
const port=input('port','SSH 端口','70000',{required:true,type:'number',min:'1',max:'65535'});
assert.equal(context.validateField(port),false);port.value='22';assert.equal(context.validateField(port),true);
const directory=input('directory','部署目录','../etc',{required:true});assert.equal(context.validateField(directory),false);
directory.value='/data/apps/service';assert.equal(context.validateField(directory),true);
const nacos=input('nacos_service','注册服务名','',{required:true});assert.equal(context.validateField(nacos),false);
nacos.disabled=true;assert.equal(context.validateField(nacos),true);nacos.disabled=false;nacos.value='service';
assert.equal(context.applyFieldErrors(form,{fields:[{field:'body.applications.0.nacos.service',message:'服务名错误'}]}),true);
assert.equal(nodes.get('f-nacos_service-error').textContent,'服务名错误');
const select=context.selectField('module_id','模块标识',[{value:'service',label:'服务 <A>'}],'service');
assert.match(select,/<select[^>]+required>/);assert.match(select,/selected/);assert.match(select,/服务 &lt;A>/);

// Check the actual submit wrapper blocks persistence until all required inputs pass.
const app=fs.readFileSync('field_deploy/static/app.js','utf8');
vm.runInContext(app.match(/function formSubmit\(fn\)\{[^\n]+/)[0],context);
context.$=(selector,root)=>selector==='#modal-form'?form:selector==='#dialog-error'?{textContent:''}:{};
let saves=0;context.formSubmit(()=>saves++);
username.value='';form.onsubmit({preventDefault(){},target:form});assert.equal(saves,0);
username.value='deploy';form.onsubmit({preventDefault(){},target:form});assert.equal(saves,1);
assert.ok(!app.includes('reportValidity('));assert.ok(!app.includes('alert('));
assert.match(fs.readFileSync('field_deploy/static/index.html','utf8'),/unlock-form" novalidate/);
console.log('PASS: required fields, inline errors, blank password retention, optional fingerprint, ranges, dependent fields, API field mapping, dropdown escaping, no-save-on-invalid, no validation popups');
