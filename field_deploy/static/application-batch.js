'use strict';

// Keep the target identity across page/filter changes, without caching credentials.
const appSelections=new Map();
function appReference(p,a){
  const server=p.servers.find(s=>s.id===a.server_id);
  return {id:a.id,module_id:a.module_id,server_id:a.server_id,source_app_id:a.source_app_id||'',
    directory:a.directory,log_path:a.log_path,host:server?.host,port:server?.port||22};
}
function appSelectionBar(){
  return `<div class="app-selection">
    <div class="app-count"><strong id="app-selection-count" role="status">已选择 0 条</strong>
      <button type="button" id="app-clear" disabled>清空选择</button></div>
    <div class="actions" aria-label="批量操作">
      <button type="button" data-app-batch="reprobe" disabled>一键重新探测</button>
      <button type="button" data-app-batch="boot_conf" disabled>批量设置 boot.conf</button>
      <button type="button" data-app-batch="nacos" disabled>批量设置 Nacos</button>
      <button type="button" data-app-batch="delete" class="batch-danger" disabled>批量删除</button>
    </div></div>`;
}

function bindAppSelection(p,root){
  if(!appSelections.has(p.id))appSelections.set(p.id,new Map());
  const selection=appSelections.get(p.id),items=new Map(p.applications.map(a=>[a.id,a]));
  for(const [id,ref] of selection){
    if(!items.has(id)||JSON.stringify(appReference(p,items.get(id)))!==JSON.stringify(ref))selection.delete(id);
  }
  const toggle=$('#select-app-page',root),boxes=$$('[data-app-pick]',root);
  const clear=$('#app-clear',root),actions=$$('[data-app-batch]',root);
  function update(){
    let onPage=0;
    for(const box of boxes){
      box.checked=selection.has(box.dataset.appPick);
      if(box.checked)onPage++;
      box.closest('tr').classList.toggle('app-selected',box.checked);
    }
    toggle.checked=!!boxes.length&&onPage===boxes.length;
    toggle.indeterminate=onPage>0&&onPage<boxes.length;
    $('#app-selection-count',root).textContent=`已选择 ${selection.size} 条`+(selection.size?` · 本页 ${onPage} 条 · 其他页或筛选外 ${selection.size-onPage} 条`:' · 可跨页勾选');
    clear.disabled=!selection.size;
    actions.forEach(b=>b.disabled=!selection.size);
  }
  function select(id,enabled){
    if(enabled)selection.set(id,appReference(p,items.get(id)));else selection.delete(id);
  }
  boxes.forEach(b=>b.onchange=()=>{select(b.dataset.appPick,b.checked);update()});
  toggle.onchange=()=>{boxes.forEach(b=>select(b.dataset.appPick,toggle.checked));update()};
  clear.onclick=()=>{selection.clear();update()};
  actions.forEach(b=>b.onclick=()=>{
    const refs=[...selection.values()];
    if(!refs.length||projectId!==p.id)return;
    const rows=refs.map(ref=>items.get(ref.id));
    openAppBatch(p,b.dataset.appBatch,rows,refs);
  });
  update();
}

function batchScope(p,rows,remove,scopeLabel='已选'){
  const sources=new Set(rows.map(a=>a.source_app_id||a.id));
  const related=p.applications.filter(a=>sources.has(a.source_app_id||a.id));
  const shared=!remove&&related.some(a=>a.source_app_id);
  const details=rows.map(a=>{
    const host=p.servers.find(s=>s.id===a.server_id);
    return `<li><strong>${esc(a.name)}${a.source_app_id?' · 日志副本':''}</strong><span>${esc(host?.alias||a.server_id)} · ${esc(host?.host)}</span><code>${esc(a.source_app_id?a.log_path:a.directory)}</code></li>`;
  }).join('');
  return `<details class="batch-scope" ${remove?'open':''}><summary>${scopeLabel} ${rows.length} 条配置 · 查看范围</summary>
    <ul>${details}</ul></details>${shared?`<p class="note warning">日志副本与源应用共享启动和注册配置，本次涉及 ${sources.size} 个源应用及其关联日志副本。</p>`:''}`;
}

const batchNacosFields=[
  ['enabled','注册检查','enabled'],['url','Nacos 基础地址','url'],['service','注册服务名','service'],
  ['namespace','Namespace ID'],['group','Group'],['cluster','集群'],
  ['instance_ip','实例 IP'],['instance_port','实例端口','number'],['access_token','Access Token','password']
];

function batchControl(operation,[key,label,type]){
  const name=(operation==='boot_conf'?'boot_':'nacos_')+key,id='f-'+name;
  const identity=`id="${id}" name="${name}" disabled aria-label="${esc(label)}"`;
  let html;
  if(type==='select'||type==='enabled'){
    const choices=type==='select'?[['TOMCAT','TOMCAT'],['TONGWEB','TONGWEB'],['BES','BES']]:[['yes','启用'],['no','停用']];
    html=`<select ${identity}><option value="">请选择</option>${choices.map(([v,t])=>`<option value="${v}">${t}</option>`).join('')}</select>`;
  }else{
    const placeholder=type==='password'?'输入新的凭据':type==='url'?'http://nacos:8848/nacos':key==='JVM_OPT'?'-server -Xms1g -Xmx1g':'输入统一值';
    html=`<input ${identity} type="${['password','number','url'].includes(type)?type:'text'}" autocomplete="${type==='password'?'new-password':'off'}" ${type==='number'?'min="1" max="65535"':'maxlength="8192"'} placeholder="${placeholder}">`;
  }
  const mode=type==='service'?`<select id="batch-service-mode" disabled aria-label="服务名填写方式"><option value="module">各自应用标识</option><option value="text">统一服务名</option></select>`:'';
  return `<div class="batch-control ${key==='JVM_OPT'?'batch-wide':''}" data-setting="${key}">
    <label class="batch-label"><input type="checkbox" id="set-${name}" aria-controls="${id}" data-change="${key}">
      ${esc(label)}<span class="required-mark" hidden>*</span>${operation==='boot_conf'?`<code>${key}</code>`:''}</label>
    <div class="field">${mode}${html}<div id="${id}-error" class="field-error" role="alert"></div></div></div>`;
}

function bindBatchSettings(form,operation,fields){
  const read=()=>{
    const changes={};
    let service_from_module=false;
    for(const [key,,type] of fields){
      const card=$(`[data-setting="${key}"]`,form);
      if(!$('[data-change]',card).checked)continue;
      if(type==='service'&&$('#batch-service-mode',card).value==='module'){service_from_module=true;continue}
      const input=$('[name]',card),value=input.value;
      changes[key]=type==='enabled'?value==='yes':type==='number'?Number(value):
        key==='JVM_OPT'?value.replace(/^(['"])(.*)\1$/,'$2'):type==='password'?value:value.trim();
    }
    return {changes,service_from_module};
  };
  for(const [key,,type] of fields){
    const card=$(`[data-setting="${key}"]`,form),input=$('[name]',card),box=$('[data-change]',card);
    const mode=$('#batch-service-mode',card);
    const sync=()=>{
      if(mode)mode.disabled=!box.checked;
      const module=mode?.value==='module';
      input.hidden=module;input.disabled=!box.checked||module;
      input.required=!input.disabled;
      $('.required-mark',card).hidden=!input.required;
      card.classList.toggle('batch-editing',box.checked);
      fieldError(input,'');
      const n=$$('[data-change]:checked',form).length;
      $('#batch-field-count',form).textContent=`已勾选 ${n} 项`;
      $('#batch-fields-error',form).textContent='';
      if(key==='enabled'&&!box.checked)for(const item of ['url','service','group']){
        const target=$('#f-nacos_'+item,form);if(target?.disabled)fieldError(target,'');
      }
    };
    box.onchange=sync;if(mode)mode.onchange=sync;sync();
  }
  return read;
}

async function openAppBatch(p,operation,rows,refs){
  const post=body=>api('/projects/'+encodeURIComponent(p.id)+'/applications/batch',{method:'POST',body:{operation,applications:refs,...body}});
  const remove=operation==='delete',boot=operation==='boot_conf';
  if(operation==='reprobe'){
    modal('正在重新探测',`已选 ${rows.length} 条配置。按应用目录采集业务版本、启动配置、端口和版本。`,
      `<p class="note" role="status">正在读取现场文件，关闭窗口后探测仍会继续。</p>${batchScope(p,rows,false)}`,'','center');
    const form=$('#modal-form');
    $('.dialog-footer [data-close]',form).textContent='关闭';
    try{
      const data=await post({});
      if($('#dialog').open&&$('#modal-form')===form&&projectId===p.id)showMaintenanceResults(p,'discover',data.results,data.selected);
    }catch(e){if($('#modal-form')===form)$('#dialog-error').textContent=readableError(e)}
    return;
  }
  const fields=boot?bootFields:batchNacosFields;
  const ids=new Set(rows.map(r=>r.id)),missing=p.applications.filter(a=>ids.has(a.source_app_id)&&!ids.has(a.id));
  const blocked=remove&&missing.length>0;
  if(!remove&&rows.some(a=>a.source_app_id&&!ids.has(a.source_app_id))){
    const sources=[...new Set(rows.map(a=>a.source_app_id).filter(id=>id&&!ids.has(id)))];
    modal('请核对日志副本','日志副本与源应用共享启动和注册配置。为避免改动未选择的应用，请同时勾选下列源配置或取消选择相应副本。',
      batchScope(p,p.applications.filter(a=>sources.includes(a.id)),true,'需勾选'),'','center');
    return;
  }
  const title=remove?'批量删除应用配置':boot?'批量设置 bin/boot.conf':'批量设置 Nacos 注册检查';
  const description=remove?'只删除当前项目中的所选配置。保留服务器上的文件、备份、日志及本地任务历史。':
    boot?'仅修改勾选的应用属性。全量部署选择“使用新版并回填”时写入现场文件。':'仅修改勾选的注册检查字段。未勾选的值和凭据由每个应用各自保留。';
  const body=remove?(blocked?`<div class="note warning spaced">请同时勾选 ${missing.length} 条关联日志副本，或取消选择它们的源配置。${missing.map(a=>`<small>${esc(a.log_path)}</small>`).join('')}</div>`:''):
    `<div class="batch-field-summary"><strong>勾选要修改的字段</strong><span id="batch-field-count"></span></div>
      <div id="batch-fields-error" class="field-error" role="alert"></div><div class="batch-fields">${fields.map(f=>batchControl(operation,f)).join('')}</div>`;
  modal(title,description,batchScope(p,rows,remove)+body,blocked?'':remove?`确认删除 ${rows.length} 条`:'保存批量设置','center');
  if(blocked)return;
  const form=$('#modal-form'),read=remove?null:bindBatchSettings(form,operation,fields);
  if(remove)$('button[type=submit]',form).classList.add('remove-confirm');
  formSubmit(async()=>{
    const patch=read?read():{};
    if(read&&!patch.service_from_module&&!Object.keys(patch.changes).length){
      $('#batch-fields-error',form).textContent='请至少勾选一个要修改的字段';
      $('[data-change]',form).focus();return;
    }
    if(operation==='nacos'&&patch.changes.enabled===true){
      let first=null;
      for(const [key,label] of [['url','Nacos 基础地址'],['service','注册服务名'],['group','Group']]){
        if(key==='service'&&patch.service_from_module)continue;
        const missing=rows.filter(a=>!(patch.changes[key]??a.nacos?.[key]??'').trim());
        if(!missing.length)continue;
        const card=$(`[data-setting="${key}"]`,form);
        fieldError($('[name]',card),`${missing.length} 条配置缺少${label}，请勾选并填写`);
        first??=$('[data-change]',card);
      }
      if(first){first.focus();return}
    }
    if(patch.changes?.url){
      const input=$('#f-nacos_url',form);
      try{
        const url=new URL(patch.changes.url);
        if(!['http:','https:'].includes(url.protocol)||url.username||url.password||url.search||url.hash)throw Error();
      }catch{fieldError(input,'请填写不含账号、密码和查询参数的 HTTP 或 HTTPS 地址');input.focus();return}
    }
    const result=await post({...patch,confirmed:true});
    if(remove)for(const id of result.affected){
      appSelections.get(p.id)?.delete(id);
      offlineDrafts.get(p.id)?.delete(id);
    }
    if($('#modal-form')===form)$('#dialog').close();
    await refresh();
    if(projectId===p.id)notice(remove?`已删除 ${result.affected.length} 条配置，服务器文件及历史记录已保留`:
      `已更新 ${result.affected.length} 个应用的 ${boot?'boot.conf 属性':'Nacos 注册检查'}，未勾选的字段保持原值`);
  });
}
