'use strict';

function templateDownloads(p){
  return `<details class="template-menu"><summary>下载模板</summary><div class="template-options">
    <button type="button" data-action="template">初始化下载<small>标准模板，含示例数据</small></button>
    <button type="button" data-action="export" ${p?'':'disabled'}>当前项目信息下载<small>${p?'含服务器、应用和字典，不含密码或 Token':'请先选择项目'}</small></button>
  </div></details>`;
}

function bindMaintenanceActions(root){
  $$('[data-remove-app]',root).forEach(b=>b.onclick=()=>removeApplication(b.dataset.removeApp));
  const menu=$('.template-menu',root);
  if(menu){
    menu.addEventListener('keydown',e=>{if(e.key==='Escape'){menu.open=false;$('summary',menu).focus()}});
    menu.addEventListener('focusout',e=>{if(e.relatedTarget&&!menu.contains(e.relatedTarget))menu.open=false});
    menu.addEventListener('click',e=>{if(e.target.closest('button'))menu.open=false});
  }
}
document.addEventListener('click',e=>{
  const menu=$('.template-menu[open]');
  if(menu&&!menu.contains(e.target))menu.open=false;
});

function removeApplication(id){
  const p=project(),a=p.applications.find(app=>app.id===id);
  if(!a)return notice('应用配置已变更，请刷新后重试',true);
  const server=p.servers.find(s=>s.id===a.server_id),children=p.applications.filter(item=>item.source_app_id===id);
  const kind=a.source_app_id?'日志副本':'应用配置';
  modal('删除'+kind,'只移除当前项目中的这条配置。服务器上的程序、日志、备份和本地任务历史都会保留。',
    `<div class="connection review-info"><strong>${esc(a.name)} · ${esc(a.module_id)}</strong>
    <p>${esc(p.name)} / ${esc(server?.alias||a.server_id)} · ${esc(server?.host)}</p>
    <p>部署目录</p><code>${esc(a.directory)}</code><p>日志文件</p><code>${esc(a.log_path)}</code></div>
    ${children.length?`<div class="note warning spaced">该配置关联了 ${children.length} 个日志副本，请先删除副本，也可将源配置和副本一起勾选后批量删除。${children.map(c=>`<small>${esc(c.log_path)}</small>`).join('')}</div>`:''}`,
    children.length?'':'确认删除','center');
  if(children.length)return;
  const form=$('#modal-form');
  $('button[type=submit]',form).classList.add('remove-confirm');
  formSubmit(async()=>{
    const {server_id,directory,module_id,log_path,source_app_id}=a;
    await api('/projects/'+encodeURIComponent(p.id)+'/applications/'+encodeURIComponent(id),
      {method:'DELETE',body:{confirmed:true,expected:{server_id,directory,module_id,log_path,source_app_id:source_app_id||''}}});
    offlineDrafts.get(p.id)?.delete(id);
    appSelections.get(p.id)?.delete(id);
    if($('#modal-form')===form)$('#dialog').close();
    await refresh();notice(kind+'已删除，服务器文件和历史记录已保留');
  });
}

// One picker for both operations. Selection remains keyed by server ID across pages.
function openMaintenance(operation){
  const p=project(),discover=operation==='discover',hosts=p.servers;
  if(!hosts.length)return notice('请先在服务器维护中登记要操作的服务器',true);
  const chosen=new Set(hosts.length===1?[hosts[0].id]:[]);
  const state={page:1,pageSize:20},title=discover?'一键加载应用':'批量测试连接';
  modal(title,discover?'从当前项目已登记的服务器识别应用，核对结果后再保存。':'逐台验证 SSH 登录、SFTP 和主机指纹，可在结果中核对并保存首次指纹。',
    `<section class="maintenance"><fieldset class="host-picker" aria-describedby="host-error">
    <legend>选择服务器 <span class="required-mark" aria-hidden="true">*</span></legend>
    <div class="picker-tools"><div class="field">
    <input type="search" id="host-search" aria-label="搜索服务器" placeholder="搜索别名、IP、登录用户或标识"></div>
    <button type="button" id="host-all">全选筛选结果</button><button type="button" id="host-none">清空选择</button></div>
    <div class="maint-count"><span id="host-count" role="status"></span><span>跨页保留选择</span></div>
    <div id="host-error" class="field-error" role="alert"></div><div id="host-grid"></div></fieldset>
    ${discover?`<div class="field scan-field"><label for="load-roots">扫描根目录</label>
    <textarea id="load-roots" name="scan_roots" rows="2" required>/data</textarea>
    <p class="hint">每行一个绝对路径，适用于所选主机。扫描会跳过项目备份与临时目录。请先在服务器维护中登记主机指纹。</p></div>`:''}
    <div id="maint-progress" role="status" hidden></div></section>`,discover?'开始加载':'开始测试');
  const form=$('#modal-form'),grid=$('#host-grid'),search=$('#host-search');
  const current=()=>projectId===p.id&&$('#dialog').open&&$('#modal-form')===form;
  const filtered=()=>hosts.filter(s=>matchesText([s.alias,s.id,s.host,s.username].join(' '),search.value));
  const summary=()=>{
    $('#host-count').textContent=`已选 ${chosen.size} / ${hosts.length} 台 · 筛选结果 ${filtered().length} 台`;
    if(chosen.size)$('#host-error').textContent='';
  };
  const redraw=()=>{
    const page=paginateRows(filtered(),state);state.page=page.page;
    grid.innerHTML=`<div class="host-list">${page.items.map(s=>`<label class="host-item">
      <input type="checkbox" data-host-choice="${esc(s.id)}" ${chosen.has(s.id)?'checked':''}>
      <span><strong>${esc(s.alias||s.id)}</strong><small>${esc(s.id)} · ${esc(s.username||'未填写用户')}</small></span>
      <span class="mono">${esc(s.host)}:${s.port}</span><span class="tag ${s.host_key?'success':'warning'}">${s.host_key?'已登记指纹':'待获取指纹'}</span>
      </label>`).join('')||'<p class="hint">没有符合条件的服务器</p>'}</div>${listPager('host-picker',page)}`;
    $$('[data-host-choice]',grid).forEach(box=>box.onchange=()=>{box.checked?chosen.add(box.dataset.hostChoice):chosen.delete(box.dataset.hostChoice);summary()});
    bindListPager(grid,'host-picker',next=>{Object.assign(state,next);redraw()});summary();
  };
  search.oninput=()=>{state.page=1;redraw()};
  search.onkeydown=e=>{if(e.key==='Enter')e.preventDefault()};
  $('#host-all').onclick=()=>{filtered().forEach(s=>chosen.add(s.id));redraw()};
  $('#host-none').onclick=()=>{chosen.clear();redraw()};redraw();
  formSubmit(async()=>{
    if(!chosen.size){$('#host-error').textContent='请至少选择一台服务器';search.focus();return}
    const ids=[...chosen],results=[],payload={operation};
    if(discover){
      const field=$('#load-roots'),roots=[...new Set(field.value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean))];
      if(!roots.length||roots.some(s=>!s.startsWith('/')||!s.replaceAll('/','')||s.split('/').includes('..')||/[\\\x00-\x1f]/.test(s))){
        fieldError(field,'请填写业务目录的绝对路径，每行一个，不能使用 / 或 ..');field.focus();return;
      }
      const addresses=hosts.filter(s=>chosen.has(s.id)).map(s=>s.host.toLowerCase());
      if(new Set(addresses).size!==ids.length){$('#host-error').textContent='同一主机有多个别名，请只选择一个';return}
      payload.roots=roots;
    }
    const inputs=$$('.maintenance input,.maintenance textarea,.maintenance button,.maintenance select',form).filter(x=>!x.disabled);
    inputs.forEach(x=>x.disabled=true);
    const progress=$('#maint-progress');progress.hidden=false;progress.scrollIntoView({block:'nearest'});
    try{
      for(let i=0;i<ids.length&&current();i+=4){
        const server_ids=ids.slice(i,i+4);
        progress.textContent=`已完成 ${results.length} / ${ids.length} 台，正在${discover?'加载应用':'测试连接'}…`;
        const response=await api('/projects/'+encodeURIComponent(p.id)+'/maintenance/preview',{method:'POST',body:{...payload,server_ids}});
        if(!current())return;
        results.push(...response.results);
        if(!discover)for(const row of response.results){
          connectionChecks.set(p.id+'\u0000'+row.server_id,{host:row.host,port:row.port,username:row.username,status:row.ok?'success':'failed',at:row.at});
        }
      }
      if(!current())return;
      if(!discover&&view==='servers')render();
      showMaintenanceResults(p,operation,results);
    }finally{inputs.forEach(x=>x.disabled=false);progress.hidden=true}
  });
}

function bootSummary(row){
  if(row.boot_status==='error')return `<p class="error">${esc(row.boot_error||'无法读取 bin/boot.conf')}</p>`;
  if(row.boot_status!=='read')return '<small>未发现 bin/boot.conf</small>';
  const values=row.boot_conf||{},names=Object.keys(values),changed=row.boot_changed||[];
  const detail=bootFields.filter(([k])=>k in values).map(([key,,type])=>`<dt>${key}</dt><dd>${type==='password'?'已探测，不回显':esc(values[key]||'（空值）')}</dd>`).join('');
  return `<details class="boot-summary"><summary>bin/boot.conf · 已识别 ${names.length} / 9 项${changed.length?' · '+changed.length+' 项待同步':''}</summary><dl>${detail}</dl></details>
    ${changed.length?`<small class="boot-changes">差异字段　${esc(changed.join('、'))}</small>`:''}`;
}


function inventoryRow(p,row){
  const {status,current}=row,canSelect=!!row.token,canChange=canSelect&&!['fill','sync'].includes(status);
  const choices=(p.module_dictionary||[]).filter(m=>m.enabled!==false);
  if(row.new_module)choices.unshift({id:row.module_id,name:'新增字典项'});
  const selected=row.choice,log=row.log_name||!selected?row.log_path:row.directory+'/logs/'+selected+'.log';
  const labels={new:'可新增',fill:'可补齐',sync:'待同步',review:'待核对',choose:'待选模块',exists:'已登记',blocked:'已跳过'};
  const details=`<span>端口 ${row.port||'未识别'}</span><span>版本 ${esc(selected===row.module_id&&row.version||'未识别')}</span><span>${esc(row.jar_count)} 个 JAR</span><span>${row.restart?'已发现 restart.sh':'未发现 restart.sh'}</span>`;
  return `<article class="inventory-item">
    <div class="result-title"><label><input type="checkbox" data-accept="${row.index}" aria-label="选择 ${esc(row.directory)}" ${canSelect&&selected?'':'disabled'} ${row.selected?'checked':''}><strong>${esc(row.serverLabel)}</strong></label>
    <span class="tag ${status==='new'?'success':status==='exists'?'':'warning'}">${labels[status]}</span></div>
    <code>${esc(row.directory)}</code>
    ${canChange?`<div class="module-select"><label for="module-${row.index}">应用模块 <span class="required-mark">*</span></label><select id="module-${row.index}" data-choice="${row.index}">
    <option value="">请选择已启用模块</option>${choices.map(m=>`<option value="${esc(m.id)}" ${selected===m.id?'selected':''}>${esc(m.name)} · ${esc(m.id)}</option>`).join('')}</select></div>`:`<small>${esc(row.name)} · ${esc(row.module_id)}</small>`}
    <div class="inventory-meta">${details}</div>
    ${row.libraries.length?`<small>JAR 位置　${esc(row.libraries.join('、'))}</small>`:''}
    <small>${row.log_name?'发现日志':'默认日志'}　${esc(log||'选择模块后生成')}</small>
    ${bootSummary(row)}
    ${row.business_jars?.length?`<details class="boot-summary"><summary>业务包版本 · ${row.business_jars.length} 个</summary>${businessTable(row.business_jars)}</details>`:'<small>未发现业务 JAR</small>'}
    ${current?`<small>当前配置　${esc(current.module_id)} · 端口 ${current.port||'未填'} · 版本 ${esc(current.version||'未填')} · ${esc(current.log_path)}</small>`:''}
    <div class="review-reason">${esc(row.new_module&&selected!==row.module_id?'将使用所选字典模块':row.reason)}</div>
  </article>`;
}

function hostResult(row){
  return `<article class="inventory-item"><div class="result-title"><label>
    ${row.token?`<input type="checkbox" data-accept="${row.index}" ${row.selected?'checked':''} aria-label="保存 ${esc(row.serverLabel)} 的首次指纹">`:''}
    <strong>${esc(row.serverLabel)}</strong></label><span class="tag ${row.ok?'success':'failed'}">${row.ok?'成功':'失败'}</span></div>
    <p>${esc(row.message)}</p>${row.fingerprint?`<code>${esc(row.fingerprint)}</code>`:''}
    <small>${date(row.at)}${row.error_id?' · '+esc(row.code)+' · '+esc(row.error_id):''}</small>
    ${row.has_report?`<button type="button" data-error-download="${esc(row.error_id)}">下载错误报告</button>`:''}</article>`;
}

function showMaintenanceResults(p,operation,results,selectedCount=0){
  const reprobe=selectedCount>0;
  const discover=operation==='discover',failures=results.filter(r=>!r.ok),items=[];
  for(const result of results){
    const host=p.servers.find(s=>s.id===result.server_id);
    const serverLabel=(host?.alias||result.server_id)+' · '+result.host+':'+result.port+(result.target_directory&&!result.ok?' / '+result.target_directory:'');
    if(discover&&result.ok&&result.rows.length){
      for(const row of result.rows)items.push({...row,serverLabel,index:items.length,choice:row.module_id,selected:row.status==='new'});
    }else items.push({...result,serverLabel,index:items.length,selected:!!result.token});
  }
  const selectable=items.filter(r=>r.token),pageState={page:1,pageSize:20};
  const summary=reprobe?`已选 ${selectedCount} 条 · 探测 ${results.length} 个应用 · 成功 ${results.length-failures.length} 个 · 失败 ${failures.length} 个`:`共 ${results.length} 台 · 成功 ${results.length-failures.length} 台 · 失败 ${failures.length} 台${discover?' · 发现 '+items.filter(r=>r.directory).length+' 个应用目录':''}`;
  modal(reprobe?'重新探测结果':discover?'核对应用信息':'批量测试结果',summary,
    `<section class="maintenance"><div class="note">${reprobe?'已采集成功应用的业务版本。勾选后才会同步 boot.conf 差异并补齐空缺的端口和版本。':discover?'默认勾选识别明确的新应用。已登记应用会自动记录业务版本，勾选后才同步 boot.conf 并补齐空缺端口或版本。新模块会创建同名字典项。':'已登记的指纹仅比对。请核对首次获取的 SHA256 指纹，保存勾选项后才会登记。'}</div>
    <div class="picker-tools spaced"><input id="result-search" type="search" aria-label="筛选结果" placeholder="${discover?'搜索主机、应用或目录':'搜索主机或测试结果'}">
    <select id="result-filter" aria-label="结果状态"><option value="">全部结果</option><option value="failed">${reprobe?'失败应用':'失败主机'}</option>
    ${discover?'<option value="new">可新增</option><option value="fill">可补齐</option><option value="sync">待同步配置</option><option value="review">待核对或选择</option><option value="skip">已登记或跳过</option>':'<option value="first">首次指纹</option><option value="passed">测试成功</option>'}</select></div>
    <div class="maint-count"><span id="result-count" role="status"></span>${selectable.length?'<div class="actions"><button type="button" id="results-all">全选筛选结果</button><button type="button" id="results-none">清空选择</button></div>':''}</div>
    <div id="review-grid"></div></section>`,selectable.length?(reprobe?'同步勾选项':discover?'确认加载':'保存首次指纹'):'',reprobe?'center':'drawer');
  const form=$('#modal-form'),grid=$('#review-grid'),search=$('#result-search'),filter=$('#result-filter'),save=$('button[type=submit]',form);
  const filtered=()=>items.filter(r=>{
    const match={failed:r.ok===false,first:r.first,passed:r.ok===true,new:r.status==='new',fill:r.status==='fill',sync:r.status==='sync',review:['review','choose'].includes(r.status),skip:['exists','blocked'].includes(r.status)};
    return (!filter.value||match[filter.value])&&matchesText([r.serverLabel,r.name,r.directory,r.choice,r.message,r.reason,r.server_id].join(' '),search.value);
  });
  const eligible=row=>row.token&&(!discover||row.choice);
  const tally=()=>{
    const n=selectable.filter(row=>row.selected).length;
    $('#result-count').textContent=`筛选结果 ${filtered().length} 条 · 已选 ${n} 条（含其他页）`;
    if(save)save.disabled=!n;
  };
  const redraw=()=>{
    const page=paginateRows(filtered(),pageState);pageState.page=page.page;
    grid.innerHTML=page.items.map(r=>r.directory?inventoryRow(p,r):hostResult(r)).join('')||'<p class="hint">没有符合条件的结果。</p>';
    grid.insertAdjacentHTML('beforeend',listPager('review',page));
    bindActions(grid);
    $$('[data-accept]',grid).forEach(box=>box.onchange=()=>{items[box.dataset.accept].selected=box.checked;tally()});
    $$('[data-choice]',grid).forEach(select=>select.onchange=()=>{
      const row=items[select.dataset.choice];row.choice=select.value;row.selected=!!row.choice;redraw();$('#module-'+row.index)?.focus();
    });
    bindListPager(grid,'review',next=>{Object.assign(pageState,next);redraw()});tally();
  };
  search.onkeydown=e=>{if(e.key==='Enter')e.preventDefault()};
  search.oninput=filter.onchange=()=>{pageState.page=1;redraw()};
  redraw();
  if(!save){form.onsubmit=e=>e.preventDefault();$('.dialog-footer [data-close]',form).textContent='关闭';return}
  $('#results-all').onclick=()=>{filtered().filter(eligible).forEach(r=>r.selected=true);redraw()};
  $('#results-none').onclick=()=>{selectable.forEach(r=>r.selected=false);redraw()};
  formSubmit(async()=>{
    const selections=selectable.filter(r=>eligible(r)&&r.selected).map(r=>({token:r.token,module_id:r.choice||''}));
    if(!selections.length)return;
    const saved=await api('/projects/'+encodeURIComponent(p.id)+'/maintenance/apply',{method:'POST',body:{operation,selections}});
    if($('#modal-form')===form)$('#dialog').close();
    if(projectId!==p.id)return;
    await refresh();
    notice(discover?`已新增 ${saved.added.length} 个应用，更新 ${saved.filled.length} 个配置，新增 ${saved.modules.length} 个字典项`:`已登记 ${saved.pinned.length} 台服务器的首次指纹`);
  });
}
