'use strict';

// Presentation-only state. Passwords and execution receipts never enter this map.
const connectionChecks=new Map();
const dictionaryWorkspaces=new Map();
const moduleTemplates=[{id:'ptms-service',name:'支付结算'},{id:'gtcp-service',name:'公共参数'},{id:'ctms-service',name:'资金调度'},{id:'aims-service',name:'账户管理'}];

function connectionCheck(p,server){
  const result=connectionChecks.get(p.id+'\u0000'+server.id);
  return result&&result.host===server.host&&result.port===server.port&&result.username===server.username?result:null;
}

function dictionaryWorkspace(p){
  if(!dictionaryWorkspaces.has(p.id))dictionaryWorkspaces.set(p.id,{view:(p.module_dictionary||[]).length?'maintenance':'initialize',source:'applications',selected:null});
  return dictionaryWorkspaces.get(p.id);
}

function dictionaryCandidates(p,source){
  const candidates=source==='templates'?moduleTemplates:(p.applications||[]).map(a=>({id:a.module_id||a.id,name:a.name}));
  const groups=new Map();
  candidates.forEach(item=>{if(!groups.has(item.id))groups.set(item.id,[]);groups.get(item.id).push(item)});
  return [...groups.values()].map(items=>{
    const item=items[0],existing=(p.module_dictionary||[]).find(m=>m.id===item.id);
    const conflict=new Set(items.map(m=>m.name)).size>1||(existing&&existing.name!==item.name);
    return {...item,enabled:true,existing,status:conflict?'conflict':existing?'exists':'new'};
  });
}

function dictionaryInitializeBody(p){
  const model=dictionaryWorkspace(p),rows=dictionaryCandidates(p,model.source),available=rows.filter(r=>r.status==='new'),pageState=listState('dictionary-init');
  const filtered=rows.filter(r=>matchesText(r.id+' '+r.name,pageState.filters.q)),result=paginateRows(filtered,pageState);pageState.page=result.page;
  if(model.selected===null)model.selected=new Set(available.map(r=>r.id));
  else model.selected=new Set([...model.selected].filter(id=>available.some(r=>r.id===id)));
  return `<div class="dictionary-source"><label for="dictionary-source">初始化来源</label><select id="dictionary-source"><option value="applications" ${model.source==='applications'?'selected':''}>从现有应用提取</option><option value="templates" ${model.source==='templates'?'selected':''}>常用模块模板</option></select></div>
    <p class="hint">核对名称与标识后合并到当前项目。已有定义不覆盖，冲突条目不加入。模板名称可在初始化后修改。</p>
    <div class="dictionary-summary"><span class="tag success">可新增 ${available.length}</span><span class="tag">已存在 ${rows.filter(r=>r.status==='exists').length}</span><span class="tag warning">冲突 ${rows.filter(r=>r.status==='conflict').length}</span></div>
    ${filterFields('dictionary-init',[{name:'q',label:'筛选候选条目',placeholder:'模块名称或标识'}],pageState.filters)}<div class="table-wrap"><table><thead><tr><th><input id="dictionary-select-all" type="checkbox" aria-label="选择全部筛选结果中的可新增条目（含其他页）" ${available.length&&available.every(r=>model.selected.has(r.id))?'checked':''} ${available.length?'':'disabled'}></th><th>模块名称</th><th>模块标识</th><th>处理方式</th></tr></thead><tbody>${result.items.map(r=>`<tr><td><input type="checkbox" data-dictionary-select="${esc(r.id)}" aria-label="加入 ${esc(r.name)}" ${r.status==='new'?'':'disabled'} ${model.selected.has(r.id)?'checked':''}></td><td>${esc(r.name)}</td><td class="mono">${esc(r.id)}</td><td><span class="tag ${r.status==='conflict'?'warning':r.status==='new'?'success':''}">${{new:'新增',exists:'已存在 · 跳过',conflict:'名称冲突'}[r.status]}</span>${r.status==='conflict'?`<small>${r.existing?'当前名称：'+esc(r.existing.name):'来源中同一标识存在不同名称'}</small>`:''}</td></tr>`).join('')||'<tr><td colspan="4">暂无可提取的应用。请选择常用模块模板，或手动新增字典项。</td></tr>'}</tbody></table></div>${listPager('dictionary-init',result)}
    <div class="dictionary-footer"><span id="dictionary-selection-count" class="hint">已选 ${model.selected.size} 个新增条目</span><button type="button" id="dictionary-initialize" class="primary" ${model.selected.size?'':'disabled'}>初始化已选条目</button></div><div id="dictionary-initialize-error" class="field-error" role="alert"></div>`;
}

function renderDictionaryWorkspace(p){
  const model=dictionaryWorkspace(p);
  return header('数据字典','统一模块名称与标识，供应用配置和物料匹配使用。','<button data-action="business-prefixes">业务包前缀</button><button class="primary" data-action="new-module">新增条目</button>')+`<section class="card dictionary-workspace"><div class="view-tabs" role="tablist" aria-label="数据字典功能"><button id="dictionary-maintenance-tab" role="tab" aria-controls="dictionary-maintenance-pane" data-dictionary-view="maintenance" aria-selected="${model.view==='maintenance'}">条目维护 · ${(p.module_dictionary||[]).length}</button><button id="dictionary-initialize-tab" role="tab" aria-controls="dictionary-initialize-pane" data-dictionary-view="initialize" aria-selected="${model.view==='initialize'}">初始化字典</button></div><div id="dictionary-maintenance-pane" role="tabpanel" aria-labelledby="dictionary-maintenance-tab" data-dictionary-panel="maintenance" ${model.view==='maintenance'?'':'hidden'}>${localFilters('dictionary',p)}<div id="dictionary-list-result">${localListResult('dictionary',p)}</div></div><div id="dictionary-initialize-pane" role="tabpanel" aria-labelledby="dictionary-initialize-tab" data-dictionary-panel="initialize" class="dictionary-init" ${model.view==='initialize'?'':'hidden'}>${dictionaryInitializeBody(p)}</div></section>`;
}

function bindDictionaryWorkspace(p){
  bindLocalList('dictionary',p);
  const model=dictionaryWorkspace(p);
  bindWorkspaceTabs($('#content'),'[data-dictionary-view]',button=>{
    model.view=button.dataset.dictionaryView;
    $$('[data-dictionary-view]').forEach(b=>b.setAttribute('aria-selected',String(b.dataset.dictionaryView===model.view)));
    $$('[data-dictionary-panel]').forEach(panel=>panel.hidden=panel.dataset.dictionaryPanel!==model.view);
  });
  const bindInit=()=>{
    const root=$('#dictionary-initialize-pane'),redraw=()=>{root.innerHTML=dictionaryInitializeBody(p);bindInit()};
    bindListFilters('dictionary-init',root,redraw);bindListPager(root,'dictionary-init',next=>{Object.assign(listState('dictionary-init'),next);redraw()});
    const selectable=()=>dictionaryCandidates(p,model.source).filter(r=>r.status==='new'&&matchesText(r.id+' '+r.name,listState('dictionary-init').filters.q));
    $('#dictionary-source').onchange=e=>{model.source=e.target.value;model.selected=null;listState('dictionary-init').page=1;$('#dictionary-initialize-pane').innerHTML=dictionaryInitializeBody(p);bindInit()};
    const selection=()=>{const available=selectable();$('#dictionary-select-all').disabled=!available.length;$('#dictionary-selection-count').textContent=`已选 ${model.selected.size} 个新增条目`;$('#dictionary-initialize').disabled=!model.selected.size;$('#dictionary-select-all').checked=!!available.length&&available.every(r=>model.selected.has(r.id));$('#dictionary-select-all').indeterminate=available.some(r=>model.selected.has(r.id))&&!available.every(r=>model.selected.has(r.id))};
    $$('[data-dictionary-select]').forEach(input=>input.onchange=()=>{input.checked?model.selected.add(input.dataset.dictionarySelect):model.selected.delete(input.dataset.dictionarySelect);selection()});
    $('#dictionary-select-all').onchange=e=>{selectable().forEach(row=>e.target.checked?model.selected.add(row.id):model.selected.delete(row.id));$$('[data-dictionary-select]').forEach(input=>input.checked=model.selected.has(input.dataset.dictionarySelect));selection()};
    selection();
    $('#dictionary-initialize').onclick=e=>busy(e.target,async()=>{
      const entries=dictionaryCandidates(p,model.source).filter(r=>r.status==='new'&&model.selected.has(r.id)).map(({id,name})=>({id,name,enabled:true}));
      if(!entries.length)return;
      const result=await api('/projects/'+encodeURIComponent(p.id)+'/modules/initialize',{method:'POST',body:entries});
      model.selected=null;model.view='maintenance';await refresh();
      notice(`字典初始化完成：新增 ${result.added.length} 项，跳过 ${result.skipped.length} 项，冲突 ${result.conflicts.length} 项${result.conflicts.length?'。未覆盖冲突项：'+result.conflicts.join('、'):''}`,!!result.conflicts.length);
    });
  };bindInit();
}

// Native buttons plus roving focus keep every tab group keyboard-operable.
function bindWorkspaceTabs(root,selector,select){
  const tabs=$$(selector,root);
  tabs.forEach((button,index)=>{
    button.tabIndex=button.getAttribute('aria-selected')==='true'?0:-1;
    button.onclick=()=>{select(button);tabs.forEach(tab=>tab.tabIndex=tab===button?0:-1)};
    button.onkeydown=event=>{
      let next;
      if(event.key==='ArrowRight')next=(index+1)%tabs.length;
      else if(event.key==='ArrowLeft')next=(index+tabs.length-1)%tabs.length;
      else if(event.key==='Home')next=0;
      else if(event.key==='End')next=tabs.length-1;
      else return;
      event.preventDefault();tabs[next].click();tabs[next].focus();
    };
  });
}

const jobTabs=new Map();
function jobSections(j){
  const p=state.projects.find(p=>p.id===j.project_id),a=p?.applications.find(a=>a.id===j.application_id),s=p?.servers.find(s=>s.id===a?.server_id);
  const timing=e=>[e.elapsed_seconds!==undefined?`已用 ${Number(e.elapsed_seconds).toFixed(1)} 秒`:'',e.timeout_seconds!==undefined?`阶段上限 ${e.timeout_seconds} 秒`:'',e.attempts!==undefined?`检查 ${e.attempts} 次`:''].filter(Boolean).join(' · ');
  return {
    summary:`<div class="job-summary">${badge(j.collecting_failure_log?'failed':j.status)}<span class="tag">${stages[j.stage]||esc(j.stage)}</span><span class="hint">更新于 ${date(j.updated_at)}</span></div>${j.error?`<div class="note error spaced"><strong>${j.failure_kind==='timeout'?'阶段检查超时':'失败阶段'}：${stages[j.stage]||esc(j.stage)}</strong><br>${esc(j.error)}<br>采集时间：${date(j.failed_at||j.updated_at)}</div>`:''}`,
    execution:`${retrySummary(j)}<div class="connection"><strong>连接与部署位置</strong>${j.business_policy?`<p>全量部署 · ${j.business_policy==='keep'?'保留业务包':'替换业务包'} · ${j.bin_policy==='merge'?'新版 bin 并回填':'保留 bin'} · 保留 config</p>`:''}<p>${esc(s?.alias||j.server_id||'')} · ${esc(s?.host||'')} · SSH ${s?.port||22}</p><code>${esc(j.directory||a?.directory||'未记录应用目录')}</code>${j.batch_id?`<p>部署批次</p><code>${esc(j.batch_id)}</code>`:''}<p>任务临时目录</p><code>${esc(j.remote_staging||'尚未连接')}</code>${(j.result?.backup||j.verified_backup?.path)?`<p>备份位置</p><code>${esc(j.result?.backup||j.verified_backup?.path)}</code>`:''}</div><div class="timeline">${(j.events||[]).map(e=>`<div class="timeline-item ${e.failed?'failed':''}"><div><strong>${stages[e.stage]||esc(e.stage)}</strong><br><small>${date(e.at)}</small></div><div><p>${esc(e.message)}</p>${timing(e)?`<small>${esc(timing(e))}</small>`:''}${e.backup?`<code>${esc(e.backup)}</code>`:''}</div></div>`).join('')||'<p class="hint">等待阶段记录。</p>'}</div>`,
    logs:applicationLogCard(j)||'<p class="hint">此任务尚未采集应用日志。可在应用元数据列表中选择“采集日志”。</p>',
    diagnostic:j.diagnostic?`<p class="hint">工具诊断报告在本地生成，记录失败阶段、发生时间与排查入口。</p>${diagnosisCard(j.diagnostic)}`:'<p class="hint">此任务没有工具错误报告。</p>'
  };
}
function jobBody(j){
  const sections=jobSections(j),selected=jobTabs.get(j.id)||'execution',labels={execution:'执行过程',logs:'应用日志',diagnostic:'工具诊断'};
  return `<div data-job-section="summary">${sections.summary}</div><div class="view-tabs job-tabs" role="tablist" aria-label="任务详情">${Object.entries(labels).map(([key,label])=>`<button type="button" id="job-${key}-tab" role="tab" data-job-tab="${key}" aria-selected="${key===selected}" aria-controls="job-${key}-pane">${label}</button>`).join('')}</div>${Object.keys(labels).map(key=>`<section id="job-${key}-pane" class="job-pane" role="tabpanel" aria-labelledby="job-${key}-tab" data-job-section="${key}" ${key===selected?'':'hidden'}>${sections[key]}</section>`).join('')}`;
}
function bindJobTabs(root,id){
  bindWorkspaceTabs(root,'[data-job-tab]',button=>{
    const selected=button.dataset.jobTab;jobTabs.set(id,selected);
    $$('[data-job-tab]',root).forEach(tab=>tab.setAttribute('aria-selected',String(tab===button)));
    $$('[data-job-section]',root).forEach(panel=>panel.hidden=!['summary',selected].includes(panel.dataset.jobSection));
  });
}
function updateJobView(root,j){
  const sections=jobSections(j),dialog=$('#dialog'),scroll=dialog.scrollTop;
  for(const panel of $$('[data-job-section]',root)){
    const html=sections[panel.dataset.jobSection],selection=window.getSelection();
    if(panel.innerHTML===html||panel.contains(document.activeElement)||(selection&&!selection.isCollapsed&&panel.contains(selection.anchorNode)))continue;
    panel.innerHTML=html;bindActions(panel);
  }
  dialog.scrollTop=scroll;
}
