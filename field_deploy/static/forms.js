'use strict';

// Shared inline validation. Native validation bubbles are disabled on every form.
function fieldError(input,message){
  if(!input)return;
  const output=document.getElementById(input.id+'-error');
  if(output)output.textContent=message;
  input.setAttribute('aria-invalid',message?'true':'false');
}
function enhanceForm(form){
  form.noValidate=true;
  for(const input of $$('input,select,textarea',form)){
    if(!input.id)input.id='f-'+input.name;
    const label=$$('label',form).find(x=>x.htmlFor===input.id);
    if(label){
      $('.required-mark',label)?.remove();
      if(input.required)label.insertAdjacentHTML('beforeend',' <span class="required-mark" aria-hidden="true">*</span>');
    }
    if(!document.getElementById(input.id+'-error'))input.insertAdjacentHTML('afterend',`<div class="field-error" role="alert" id="${esc(input.id)}-error"></div>`);
    input.setAttribute('aria-describedby',input.id+'-error');
    input.onblur=()=>validateField(input);
    if(!input.dataset.validationBound){
      input.dataset.validationBound='true';
      input.addEventListener('input',()=>{if(input.getAttribute('aria-invalid')==='true')validateField(input)});
      input.addEventListener('change',()=>{if(input.getAttribute('aria-invalid')==='true')validateField(input)});
    }
  }
}
function validateField(input){
  if(input.disabled)return true;
  const value=input.value.trim();
  const label=$$('label',input.form||document).find(x=>x.htmlFor===input.id)?.textContent.replace('*','').trim()||input.getAttribute?.('aria-label')||'此项';
  let error='';
  if(input.required && (input.type==='checkbox'?!input.checked:!value))error='请填写或选择'+label;
  else if(value){
    if(input.type==='number' && (!Number.isInteger(Number(value)) || (input.min!=='' && Number(value)<Number(input.min)) || (input.max!=='' && Number(value)>Number(input.max))))error=`请输入 ${input.min}–${input.max} 范围内的整数`;
    else if(input.minLength>0 && value.length<input.minLength)error=`请至少输入 ${input.minLength} 个字符`;
    else if(input.pattern && !new RegExp('^(?:'+input.pattern+')$').test(value))error='标识仅允许字母、数字、点、下划线和短横线，最长 80 个字符';
    else if(['directory','backup_root','staging_root','log_path','source_directory','java_home'].includes(input.name) && (!value.startsWith('/') || value.split('/').includes('..')))error='请填写不含 .. 的 Linux 绝对路径';
    else if(input.name==='restart_args' && value!=='-l y')error='启动参数只支持留空或 -l y';
    else if(input.name==='jar_directory' && value!=='.' && (value.startsWith('/') || /[\\:\x00-\x1f]/.test(value) || value.split('/').some(p=>!p||p==='.'||p==='..')))error='请填写相对应用根目录的子目录，例如 target/lib；留空自动探测';
    else if(input.name==='host_key' && !/^SHA256:[A-Za-z0-9+/]{43}$/.test(value))error='指纹格式应为 SHA256: 后跟 43 位指纹';
    else if(input.name==='additional_ports' && value.split(/[,、/\s]+/).some(x=>!/^\d+$/.test(x)||Number(x)<1||Number(x)>65535))error='请输入 1–65535 的端口，多个端口用逗号分隔';
  }
  fieldError(input,error);
  return !error;
}
function validateForm(form,fields=null){
  const inputs=$$('input,select,textarea',form).filter(i=>!fields||fields.includes(i.name));
  const valid=inputs.map(validateField).every(Boolean);
  if(!valid){const first=inputs.find(i=>i.getAttribute('aria-invalid')==='true');for(let parent=first?.parentElement;parent&&parent!==form;parent=parent.parentElement)if(parent.tagName==='DETAILS')parent.open=true;first?.focus()}
  return valid;
}
function applyFieldErrors(form,error){
  if(!form || !error.fields?.length)return false;
  let applied=false;
  for(const detail of error.fields){
    const parts=detail.field.split('.');
    const name=parts.includes('nacos')?'nacos_'+parts.at(-1):parts.includes('boot_conf')?'boot_'+parts.at(-1):parts.at(-1);
    const input=$$('input,select,textarea',form).find(x=>x.name===name);
    if(input){fieldError(input,detail.message.replace(/^Value error, /,''));applied=true}
  }
  if(applied)$('[aria-invalid="true"]',form)?.focus();
  return applied;
}
function selectField(name,label,items,value,required=true){
  return `<div class="field"><label for="f-${name}">${label}</label><select id="f-${name}" name="${name}" ${required?'required':''}><option value="">请选择</option>${items.map(x=>`<option value="${esc(x.value)}" ${x.value===value?'selected':''}>${esc(x.label)}</option>`).join('')}</select></div>`;
}
function editServer(id){
  const p=project(),server=p.servers.find(x=>x.id===id),hasPassword=!!state.credentials?.[p.id]?.[id];
  modal(server?'编辑服务器连接':'新增服务器','维护连接信息与主机身份。测试不会保存其他字段，完成后请点击保存。',`<section class="form-section"><h3>基本信息</h3><div class="form-grid">
    ${field('id','服务器标识',server?.id||'','text',`required pattern="[A-Za-z0-9][A-Za-z0-9_.-]{0,79}" ${server?'readonly':''}`)}
    ${field('alias','别名',server?.alias||'')}
    ${field('host','IP / 主机名',server?.host||'','text','required')}
    ${field('port','SSH 端口',server?.port||22,'number','min="1" max="65535" required')}
    </div></section><section class="form-section"><h3>登录凭据</h3><div class="form-grid">
    ${field('username','登录用户',server?.username||'','text','required autocomplete="username"')}
    ${field('password',hasPassword?'登录密码（已保存，留空保留）':'登录密码','','password',`${hasPassword?'':'required'} autocomplete="new-password"`)}
    </div><p class="hint">已保存的密码不回显；新密码经 SM4 加密后保存在本机。</p></section><section class="form-section"><h3>主机身份</h3>
    ${field('host_key','SSH SHA256 指纹（选填）',server?.host_key||'','text',`${server?.host_key?'readonly':''} placeholder="测试成功后自动填入"`)}
    <p class="hint">${server?.host_key?'已登记指纹只作比对，不会自动覆盖。':'可留空，首次测试成功后自动填入。'}</p></section><p id="connection-result" class="connection-result" role="status">尚未测试 · 将验证 SSH 登录和 SFTP；离线时也可先保存配置信息。</p>`);
  const form=$('#modal-form');
  const footer=$('.dialog-footer',form);footer.insertAdjacentHTML('afterbegin','<button type="button" class="secondary-action" id="test-connection">测试连接</button>');
  const button=$('#test-connection'),output=$('#connection-result');let revision=0,lastCheck=null;
  const recordCheck=(values,status,at)=>{lastCheck={host:values.host,port:values.port,username:values.username,status,at};if(server&&!values.password&&values.host===server.host&&values.port===server.port&&values.username===server.username)connectionChecks.set(p.id+'\u0000'+values.id,lastCheck)};
  const snapshot=()=>['id','host','port','username','password','host_key'].map(name=>form.elements[name].value).join('\u0000');
  for(const name of ['id','host','port','username','password','host_key'])form.elements[name].addEventListener('input',()=>{
    revision++;lastCheck=null;button.disabled=false;button.textContent='测试连接';$('button[type=submit]',form).disabled=false;
    output.className='connection-result';output.textContent='连接信息已修改，请重新测试。';
    if(!server?.host_key && ['host','port'].includes(name))form.elements.host_key.value='';
  });
  button.onclick=async()=>{
    if(!validateForm(form,['id','host','port','username','password','host_key']))return;
    const request=++revision,values=dataForm(form),stamp=snapshot();values.port=Number(values.port);
    const current=()=>request===revision&&$('#dialog').open&&$('#modal-form')===form&&projectId===p.id&&snapshot()===stamp;
    button.disabled=true;button.textContent='正在测试…';$('button[type=submit]',form).disabled=true;output.className='connection-result';output.textContent='正在校验 SSH 登录、SFTP 与主机指纹…';
    try{
      const result=await api('/connection-test',{method:'POST',body:{project_id:p.id,server:values}});
      if(!current())return;
      if(server?.host_key&&result.fingerprint!==server.host_key)throw Error('主机指纹与已登记值不一致，未更新原指纹');
      if(!server?.host_key)form.elements.host_key.value=result.fingerprint;
      fieldError(form.elements.host_key,'');output.className='connection-result success-text';
      const at=new Date().toISOString();output.textContent=result.message+' · 测试时间 '+date(at)+' · 尚未保存';
      recordCheck(values,'success',at);
    }catch(error){
      if(!current())return;
      applyFieldErrors(form,error);output.className='connection-result field-error';
      const at=new Date().toISOString();output.textContent=readableError(error)+' · 测试时间 '+date(at);
      recordCheck(values,'failed',at);
    }finally{if(request===revision&&$('#modal-form')===form){button.disabled=false;button.textContent='重新测试';$('button[type=submit]',form).disabled=false}}
  };
  formSubmit(async f=>{
    const item=dataForm(f);item.port=Number(item.port);
    if(!server && p.servers.some(s=>s.id===item.id)){fieldError(f.elements.id,'服务器标识已存在');return}
    await api('/projects/'+encodeURIComponent(p.id)+'/servers/'+encodeURIComponent(item.id),{method:'PUT',body:item});
    if(lastCheck)connectionChecks.set(p.id+'\u0000'+item.id,lastCheck);else if(item.password)connectionChecks.delete(p.id+'\u0000'+item.id);
    await refresh();if($('#modal-form')===f)$('#dialog').close();notice('服务器已保存，其他应用配置保持不变');
  });
}

const bootFields=[
  ['NACOS_SEVER_ADDR','Nacos 服务器地址'],['NACOS_NAMESPACE','Nacos 命名空间'],
  ['NACOS_CONFIG_GROUP','Nacos 配置分组'],['NACOS_USERNAME','Nacos 用户名'],
  ['NACOS_PASSWORD','Nacos 密码','password'],['APP_WCT','应用模式','select'],
  ['PLUMELOG_REDIS_HOST','PlumeLog Redis 地址'],['PLUMELOG_REDIS_AUTH','PlumeLog Redis 密码','password'],
  ['JVM_OPT','JVM 启动参数']
];

function bootEditor(values={}){
  const fields=bootFields.map(([key,label,type])=>{
    const name='boot_'+key,title=label+' · '+key;
    if(type==='select')return selectField(name,title,['TOMCAT','TONGWEB','BES'].map(value=>({label:value,value})),values[key],false);
    if(type==='password')return field(name,title,'','password',`autocomplete="new-password" maxlength="8192" placeholder="${key in values?'已加密保存，留空保留':'未维护，留空沿用现场'}"`);
    const input=field(name,title,values[key]??'','text','maxlength="8192" placeholder="留空沿用现场"');
    return key==='JVM_OPT'?`<div class="full boot-jvm">${input}</div>`:input;
  }).join('');
  return `<details class="form-advanced" id="boot-editor"><summary>启动配置 · bin/boot.conf · 已维护 ${Object.keys(values).length} / 9 项</summary>
    <p class="hint">全量选择“使用新版并回填”时优先使用新包模板，缺少模板时沿用现场文件。应用属性优先于现场值，增量部署不修改此文件。密码留空保留，JVM 参数无需填写外层引号。</p>
    <div class="form-grid">${fields}</div></details>`;
}

function bootChanges(data,prior={}){
  const values={};
  for(const [key,,type] of bootFields){
    const value=data['boot_'+key];
    if(value!==undefined&&value!=='')values[key]=key==='JVM_OPT'?value.replace(/^(['"])(.*)\1$/,'$2'):value;
    else if(type==='password'&&key in prior)values[key]=null;
    else if(prior[key]==='')values[key]='';
  }
  return values;
}


function editApp(id,copy=false){
  const p=project(),a=p.applications.find(x=>x.id===id),n=a?.nacos||{},dictionary=(p.module_dictionary||[]).filter(m=>m.enabled!==false||m.id===a?.module_id);
  if(!p.servers.length)return notice('请先添加服务器',true);
  if(!dictionary.length){view='dictionary';render();return notice('请先初始化数据字典或启用一个应用模块',true)}
  const moduleId=a?.module_id||'',isProfile=!!a?.source_app_id&&!copy;
  modal(copy?'复制应用元数据':a?'编辑应用元数据':'添加部署应用',
    '名称与标识来自项目字典。同一服务器、同一目录的副本共用部署配置，请指定另一份日志；更换服务器或目录则建立独立部署配置。',`<div class="form-grid">
    ${selectField('module_id','应用模块标识',dictionary.map(m=>({value:m.id,label:m.id})),moduleId)}
    ${selectField('module_name','应用模块名称',dictionary.map(m=>({value:m.id,label:m.name+' ('+m.id+')'})),moduleId)}
    ${selectField('server_id','部署服务器',p.servers.map(s=>({value:s.id,label:(s.alias||s.id)+' / '+s.host})),a?.server_id||'')}
    ${field('directory','应用部署根目录',a?.directory||'','text','required placeholder="/data/nstcapp/ptms-service"')}
    <details class="form-advanced"><summary>程序定位、端口与版本</summary><div class="form-grid">
    ${field('jar_directory','JAR 替换子目录（选填）',a?.jar_directory||'','text','placeholder="留空自动探测，或填写 target/lib"')}
    ${field('port','应用监听端口',a?.port||'','number','min="1" max="65535"')}
    ${field('additional_ports','其他监听端口（逗号分隔）',a?.additional_ports?.join(',')||'')}
    ${field('version','当前版本',a?.version||'')}${field('process_keyword','进程匹配关键字（默认模块标识）',a?.process_keyword||'')}
    <div class="field full"><p class="hint">应用根目录用于 bin/restart.sh、日志与互斥锁。所有增量 JAR 统一结合模块、版本与目录结构自动匹配，无需另选匹配规则；只有无法确定时需要人工处理。子目录用于缩小探测范围。应用根目录保持不变。</p></div>
    <details class="field full"><summary>单个 JAR 改名（可选）</summary>${field('jar_target','单文件目标名',a?.jar_target||'','text','placeholder="留空由模块和版本探测确定"')}<p class="hint">只作用于直接上传的一个 .jar 文件，不影响压缩包或目录物料中的多个 JAR。</p></details>
    </div></details><div class="form-divider"><h3>启动与日志</h3>${isProfile?'<p class="hint">日志副本共享源应用的部署、启动与 Nacos 设置。这里可调整日志路径、编码和成功文本。</p>':''}</div>
    ${field('restart_args','restart.sh 参数',a?.restart_args?.join(' ')||'','text','placeholder="留空或 -l y"')}
    ${field('java_home','JAVA_HOME（选填）',a?.java_home||'','text','placeholder="/opt/jdk-17"')}
    <div class="field"><label class="check"><input id="f-login_shell" type="checkbox" name="login_shell" ${a?.login_shell!==false?'checked':''}>加载登录 shell 环境</label><p class="hint">适用于手工 SSH 正常、工具重启失败的环境差异；指定 JAVA_HOME 时会优先使用该 JDK。</p></div>
    ${field('timeout_seconds','每个阶段超时（秒）',a?.timeout_seconds||180,'number','min="3" max="3600" required')}
    <div class="field full"><label for="f-log_path">日志完整路径</label><input id="f-log_path" name="log_path" value="${esc(a?.log_path||'')}" required><p class="hint">默认：部署目录/logs/应用模块标识.log。可手动修改为其他日志文件。</p><button type="button" id="reset-log">按默认规则重新生成</button></div>
    ${field('log_encoding','日志编码',a?.log_encoding||'utf-8','text','required')}
    ${field('success_patterns','成功关键字（使用 | 分隔）',a?.success_patterns?.join('|')||'启动成功|start {applicationName} success','text','required')}
    ${field('protected_dirs','保护目录（逗号分隔）',a?.protected_dirs?.join(',')||'bin,config,logs','text','required')}
    ${bootEditor(a?.boot_conf)}
    <details class="form-advanced" ${n.enabled?'open':''}><summary>Nacos 注册检查 · ${n.enabled?'已启用':'可选'}</summary><div class="form-grid"><div class="field full"><label class="check"><input id="f-nacos_enabled" type="checkbox" name="nacos_enabled" ${n.enabled?'checked':''}>启用本实例健康注册检查</label></div>
    ${field('nacos_url','Nacos 基础地址',n.url||'','text','placeholder="http://nacos:8848/nacos"')}
    ${field('nacos_service','注册服务名',n.service||'')}
    ${field('nacos_namespace','Namespace ID',n.namespace||'')}${field('nacos_group','Group',n.group||'DEFAULT_GROUP')}
    ${field('nacos_instance_ip','实例 IP（默认服务器 IP）',n.instance_ip||'')}
    ${field('nacos_instance_port','实例端口（默认应用端口）',n.instance_port||'','number','min="1" max="65535"')}
    ${field('nacos_cluster','集群（可选）',n.cluster||'')}
    ${field('nacos_access_token','Access Token（加密保存，留空保留）','','password','autocomplete="new-password"')}
    </div></details>
    ${a&&!copy?'<details class="form-advanced" id="version-appendix"><summary>附录 · 业务包版本信息表</summary><div id="version-records"></div></details>':''}</div>`);
  const form=$('#modal-form');
  const appendix=$('#version-appendix',form);
  if(appendix)appendix.ontoggle=()=>{
    if(appendix.open&&!$('#version-records',form).childElementCount)bindVersions($('#version-records',form),p,a);
  };
  const defaultLog=()=>form.elements.directory.value.trim().replace(/\/+$/,'')+'/logs/'+form.elements.module_id.value+'.log';
  let automatic=!a || a.log_path===defaultLog();
  const syncLog=()=>{if(automatic&&form.elements.directory.value&&form.elements.module_id.value){form.elements.log_path.value=defaultLog();fieldError(form.elements.log_path,'')}};
  form.elements.module_id.onchange=()=>{form.elements.module_name.value=form.elements.module_id.value;syncLog()};
  form.elements.module_name.onchange=()=>{form.elements.module_id.value=form.elements.module_name.value;syncLog()};
  form.elements.directory.addEventListener('input',syncLog);
  form.elements.log_path.addEventListener('input',()=>automatic=false);
  $('#reset-log').onclick=()=>{automatic=true;syncLog()};
  const nacosRequired=()=>{for(const name of ['nacos_url','nacos_service','nacos_group']){form.elements[name].required=form.elements.nacos_enabled.checked;fieldError(form.elements[name],'')}enhanceForm(form)};
  form.elements.nacos_enabled.onchange=nacosRequired;nacosRequired();syncLog();
  if(isProfile){for(const input of $$('input,select',form))if(!['log_path','log_encoding','success_patterns'].includes(input.name))input.disabled=true;$('#reset-log').disabled=true}
  formSubmit(async f=>{
    const d=dataForm(f);
    let item;
    if(isProfile)item={...a,log_path:d.log_path,log_encoding:d.log_encoding,success_patterns:d.success_patterns.split('|').map(x=>x.trim()).filter(Boolean)};
    else item={id:a&&!copy?a.id:'app-'+crypto.randomUUID().replaceAll('-','').slice(0,20),module_id:d.module_id,name:dictionary.find(m=>m.id===d.module_id).name,source_app_id:'',server_id:d.server_id,directory:d.directory.trim(),port:d.port?Number(d.port):null,additional_ports:d.additional_ports.split(/[,、/\s]+/).filter(Boolean).map(Number),version:d.version,modules:a?.modules||[],process_keyword:d.process_keyword,restart_args:d.restart_args.trim()?d.restart_args.trim().split(/\s+/):[],timeout_seconds:Number(d.timeout_seconds),log_path:d.log_path.trim(),log_encoding:d.log_encoding,success_patterns:d.success_patterns.split('|').map(x=>x.trim()).filter(Boolean),protected_dirs:d.protected_dirs.split(',').map(x=>x.trim()).filter(Boolean),jar_target:d.jar_target,jar_directory:d.jar_directory,jar_match_mode:a?.jar_match_mode||'exact',java_home:d.java_home,login_shell:!!d.login_shell,nacos:{enabled:!!d.nacos_enabled,url:d.nacos_url,service:d.nacos_service,namespace:d.nacos_namespace,group:d.nacos_group,instance_ip:d.nacos_instance_ip,instance_port:d.nacos_instance_port?Number(d.nacos_instance_port):null,cluster:d.nacos_cluster,access_token:d.nacos_access_token}};
    if(!isProfile)item.boot_conf=bootChanges(d,a?.boot_conf);
    if(copy){
      await api('/projects/'+encodeURIComponent(p.id)+'/applications/'+encodeURIComponent(a.id)+'/copy',{method:'POST',body:{application:item}});
      await refresh();$('#dialog').close();notice('副本已保存；同目录日志共享一次部署');return;
    }
    await api('/projects/'+encodeURIComponent(p.id)+'/applications/'+encodeURIComponent(item.id),{method:'PUT',body:item});
    await refresh();$('#dialog').close();notice('应用配置已保存，未覆盖其他应用的元数据');
  });
}

function collectLogsDialog(id){
  const p=project(),app=p?.applications.find(x=>x.id===id);
  if(!app)return notice('原应用配置已不存在，无法重新采集。已下载的历史日志仍可打开。',true);
  const parts=app.log_path.split('/'),filename=parts.pop();
  modal('采集应用日志','本次可调整采集目录和本地保存目录，文件名保持原名；不会改动应用元数据。',`<div class="form-grid">
    ${field('source_directory','服务器上的日志目录',parts.join('/')||'/','text','required')}
    ${field('filename','日志文件名（保持原名）',filename,'text','readonly')}
    ${field('output_directory','本地保存根目录（留空使用 data/logs）','','text','placeholder="例如 D:\\现场日志 或 /data/collected-logs"')}
    <p class="hint full">每次任务使用独立子目录保存 ${esc(filename)}，不会覆盖以前采集的文件。超过 5 MiB 时仍采集开头和末尾各 20,000 行。</p>
    </div>`,'开始采集');
  formSubmit(async form=>{const d=dataForm(form);await runOperation('logs',id,false,{source_directory:d.source_directory,output_directory:d.output_directory})});
}

function applicationLogCard(job){
  if(job.collecting_failure_log)return '<div class="note spaced" role="status">任务已失败，正在采集应用日志；上方已显示失败原因和时间。</div>';
  const log=job.application_log||(job.action==='logs'&&job.status==='succeeded'?job.result:null);
  if(log?.local_path)return `<section class="card spaced"><h3>应用日志 · ${esc(log.filename||log.local_path.split(/[\\/]/).pop())}</h3><p class="hint">${esc(log.source_path||job.log_path||'')} · ${log.sampled?'开头 / 末尾各 20,000 行':'完整日志'}</p><div class="actions"><button type="button" data-log="${job.id}">打开应用日志</button><button type="button" data-download="${job.id}">下载原名日志</button></div><p class="hint">保存位置：${esc(log.local_path)}</p></section>`;
  if(job.status==='failed')return `<div class="note spaced">应用日志尚未取得${job.application_log_error?'：'+esc(job.application_log_error):'。'}<button type="button" data-operation="logs" data-app-id="${esc(job.application_id)}">选择目录重新采集</button></div>`;
  return '';
}

function renderDictionary(p){return renderDictionaryWorkspace(p)}

function editModule(id){
  const p=project(),entry=p.module_dictionary?.find(m=>m.id===id);
  modal(entry?'编辑字典条目':'新增字典条目','标识用于物料匹配和默认日志文件名。停用后保留已有引用，新应用不能使用。',`<div class="form-grid">${field('id','应用模块标识',entry?.id||'','text',`required pattern="[A-Za-z0-9][A-Za-z0-9_.-]{0,79}" ${entry?'readonly':''}`)}${field('name','应用模块名称',entry?.name||'','text','required')}<div class="field full"><label class="check"><input name="enabled" type="checkbox" ${entry?.enabled!==false?'checked':''}>启用此模块，允许新应用选择</label></div></div>`);
  formSubmit(async f=>{
    const item=dataForm(f);item.name=item.name.trim();item.enabled=!!item.enabled;
    if(!entry&&p.module_dictionary.some(m=>m.id===item.id)){fieldError(f.elements.id,'应用模块标识已存在');return}
    await api('/projects/'+encodeURIComponent(p.id)+'/modules/'+encodeURIComponent(item.id),{method:'PUT',body:{entry:item,original_name:entry?.name??null}});
    await refresh();$('#dialog').close();notice('字典已保存，应用模块下拉同步更新');
  });
}
function deleteModule(id){
  modal('删除字典项',`删除应用模块 ${esc(id)}。已引用项不能删除。`,'','删除');
  formSubmit(async()=>{await api('/projects/'+encodeURIComponent(projectId)+'/modules/'+encodeURIComponent(id),{method:'DELETE'});await refresh();$('#dialog').close();notice('未引用字典项已删除')});
}

function renderOffline(p){return renderOfflineList(p)}
function bindOffline(p){bindOfflineList(p)}
