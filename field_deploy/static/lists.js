'use strict';

const LIST_PAGE_SIZES=[20,50,100],APP_PAGE_SIZES=[10,20,50];
const listStates=new Map();
const historyRequests=new Map();
const offlineDrafts=new Map();

function paginateRows(rows,{page=1,pageSize=20}={},sizes=LIST_PAGE_SIZES){
  pageSize=sizes.includes(Number(pageSize))?Number(pageSize):sizes[0];
  const total=rows.length,pages=Math.max(1,Math.ceil(total/pageSize));
  page=Math.max(1,Math.min(pages,Math.floor(Number(page)||1)));
  return {items:rows.slice((page-1)*pageSize,page*pageSize),total,page,pageSize,pages};
}

function listPager(key,result){
  const pageSize=result.pageSize||result.page_size||20,page=result.page||1,pages=result.pages||1,total=result.total||0;
  const sizes=['apps','project-versions'].includes(key)?APP_PAGE_SIZES:LIST_PAGE_SIZES;
  if(pages<=1&&sizes!==APP_PAGE_SIZES)return `<div class="list-pager single-page"><span class="hint" role="status">共 ${total} 条</span></div>`;
  return `<div class="list-pager" data-list-pager="${esc(key)}" data-page="${page}" data-pages="${pages}" data-size="${pageSize}">
    <span class="hint" role="status">共 ${total} 条 · 第 ${page} / ${pages} 页</span>
    <label>每页 <select data-list-size aria-label="每页条数">${sizes.map(size=>`<option value="${size}" ${size===pageSize?'selected':''}>${size}</option>`).join('')}</select> 条</label>
    <div class="actions"><button type="button" data-list-page="${page-1}" ${page===1?'disabled':''} aria-label="上一页">‹</button><span class="mono">${page} / ${pages}</span><button type="button" data-list-page="${page+1}" ${page===pages?'disabled':''} aria-label="下一页">›</button></div>
    <label for="list-${esc(key)}-jump">跳至 <input id="list-${esc(key)}-jump" data-list-jump type="number" min="1" max="${pages}" value="${page}" aria-label="跳转页码"> 页</label><button type="button" data-list-jump-submit>跳转</button>
  </div>`;
}

function bindListPager(root,key,onChange){
  const pager=$$('[data-list-pager]',root).find(node=>node.dataset.listPager===key);
  if(!pager)return;
  const change=page=>onChange({page:Math.max(1,Math.min(Number(pager.dataset.pages)||1,Math.floor(Number(page)||1))),pageSize:Number(pager.dataset.size)||20});
  $$('[data-list-page]',pager).forEach(button=>button.onclick=()=>change(button.dataset.listPage));
  $('[data-list-size]',pager).onchange=event=>onChange({page:1,pageSize:Number(event.target.value)});
  $('[data-list-jump-submit]',pager).onclick=()=>change($('[data-list-jump]',pager).value);
  $('[data-list-jump]',pager).onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();change(event.target.value)}};
}

function listState(kind,project=projectId){
  const key=project+'\u0000'+kind;
  if(!listStates.has(key))listStates.set(key,{filters:{},page:1,pageSize:kind==='apps'?10:20});
  return listStates.get(key);
}

function matchesText(row,query){
  return !query||String(row??'').toLocaleLowerCase().includes(String(query).trim().toLocaleLowerCase());
}

function filterFields(kind,fields,filters){
  const renderField=field=>`<div class="field"><label for="${kind}-filter-${field.name}">${esc(field.label)}</label>${field.options?`<select id="${kind}-filter-${field.name}" name="${field.name}"><option value="">${esc(field.emptyLabel||'全部')}</option>${field.options.map(option=>`<option value="${esc(option.value)}" ${filters[field.name]===String(option.value)?'selected':''}>${esc(option.label)}</option>`).join('')}</select>`:`<input id="${kind}-filter-${field.name}" name="${field.name}" type="${field.type||'search'}" value="${esc(filters[field.name]||'')}" ${field.placeholder?`placeholder="${esc(field.placeholder)}"`:''}>`}</div>`;
  const basic=fields.slice(0,3),advanced=fields.slice(3),count=advanced.filter(f=>filters[f.name]).length;
  return `<form id="${kind}-filters" class="list-filters" novalidate>${basic.map(renderField).join('')}<div class="actions"><button type="submit">筛选</button><button type="button" data-list-reset>重置</button></div>${advanced.length?`<details class="filter-more" ${listState(kind).advanced||count?'open':''}><summary>高级筛选${count?' · 已设置 '+count+' 项':''}</summary><div class="advanced-fields">${advanced.map(renderField).join('')}</div></details>`:''}<div class="field-error" data-filter-error role="alert"></div></form>`;
}

function bindListFilters(kind,root,onApply){
  const form=$('#'+kind+'-filters',root),model=listState(kind);
  if(!form)return;
  const advanced=$('.filter-more',form);if(advanced)advanced.ontoggle=()=>model.advanced=advanced.open;
  form.onsubmit=event=>{event.preventDefault();model.filters=Object.fromEntries(new FormData(form));model.page=1;onApply()};
  $('[data-list-reset]',form).onclick=()=>{form.reset();for(const input of form.elements)if(input.name)input.value='';model.filters={};model.page=1;onApply()};
}

function localRows(kind,p,filters){
  if(kind==='servers')return p.servers.filter(s=>matchesText([s.id,s.alias,s.host,s.username].join(' '),filters.q)&&(!filters.connection||(connectionCheck(p,s)?.status||'untested')===filters.connection));
  if(kind==='dictionary')return (p.module_dictionary||[]).filter(m=>matchesText(m.id+' '+m.name,filters.q)&&(!filters.enabled||(m.enabled!==false)===(filters.enabled==='yes')));
  return p.applications.filter(a=>matchesText([a.id,a.name,a.module_id,a.directory,a.log_path].join(' '),filters.q)&&(!filters.server_id||a.server_id===filters.server_id)&&(!filters.module_id||a.module_id===filters.module_id)&&(!filters.kind||(filters.kind==='profile')===!!a.source_app_id));
}

function localFilters(kind,p){
  const fields=[{name:'q',label:'关键词',placeholder:kind==='servers'?'IP、别名、登录用户或标识':kind==='dictionary'?'模块名称或标识':'应用名称、标识、目录或日志路径'}];
  if(kind==='servers')fields.push({name:'connection',label:'连接测试（本次会话）',options:[{value:'success',label:'测试成功'},{value:'failed',label:'测试失败'},{value:'untested',label:'尚未测试'}]});
  if(kind==='dictionary')fields.push({name:'enabled',label:'使用状态',options:[{value:'yes',label:'已启用'},{value:'no',label:'已停用'}]});
  if(kind==='apps')fields.push({name:'server_id',label:'服务器',options:p.servers.map(s=>({value:s.id,label:s.alias||s.id}))},{name:'module_id',label:'应用模块',options:(p.module_dictionary||[]).map(m=>({value:m.id,label:m.name+' / '+m.id}))},{name:'kind',label:'配置类型',options:[{value:'deployment',label:'部署配置'},{value:'profile',label:'日志副本'}]});
  return filterFields(kind,fields,listState(kind).filters);
}

function localTable(kind,p,items){
  if(kind==='servers')return `<table><thead><tr><th>服务器 / 地址</th><th>登录用户</th><th>连接测试</th><th>SSH 信任</th><th>应用数</th><th>操作</th></tr></thead><tbody>${items.map(s=>{const check=connectionCheck(p,s);return `<tr><td><strong>${esc(s.alias||s.id)}</strong><small class="mono">${esc(s.host)}:${s.port}</small><small>${esc(s.id)}</small></td><td>${esc(s.username||'未填写')}</td><td><span class="tag ${check?.status==='success'?'success':check?.status==='failed'?'failed':''}">${check?.status==='success'?'测试成功':check?.status==='failed'?'测试失败':'尚未测试'}</span>${check?`<small>${date(check.at)}</small>`:''}</td><td><span class="tag ${s.host_key?'success':'warning'}">${s.host_key?'已登记指纹':'待获取指纹'}</span></td><td>${p.applications.filter(a=>a.server_id===s.id).length}</td><td><div class="actions"><button data-server="${esc(s.id)}">编辑</button><button data-server-test="${esc(s.id)}">测试连接</button></div></td></tr>`}).join('')||'<tr><td colspan="6">没有符合条件的服务器。</td></tr>'}</tbody></table>`;
  if(kind==='dictionary')return `<table><thead><tr><th>模块名称</th><th>模块标识</th><th>使用状态</th><th>引用数</th><th>操作</th></tr></thead><tbody>${items.map(m=>`<tr><td><strong>${esc(m.name)}</strong></td><td class="mono">${esc(m.id)}</td><td><span class="tag ${m.enabled!==false?'success':''}">${m.enabled!==false?'已启用':'已停用'}</span></td><td>${p.applications.filter(a=>a.module_id===m.id).length}</td><td><div class="actions"><button data-module="${esc(m.id)}">编辑</button><button data-module-delete="${esc(m.id)}" ${p.applications.some(a=>a.module_id===m.id)?'disabled title="已被应用引用，可编辑为停用"':''}>删除</button></div></td></tr>`).join('')||'<tr><td colspan="5">没有符合条件的字典项。</td></tr>'}</tbody></table>`;
  return `<table class="app-table"><thead><tr><th class="app-tick"><input type="checkbox" id="select-app-page" aria-label="全选本页应用" ${items.length?'':'disabled'}></th><th>应用 / 版本</th><th>服务器 / 端口</th><th>应用部署根目录</th><th>启动检查</th><th>操作</th></tr></thead><tbody>${items.map(a=>`<tr><td class="app-tick"><input type="checkbox" data-app-pick="${esc(a.id)}" aria-label="选择 ${esc(a.name)} · ${esc(a.directory)} · ${esc(a.id)}"></td><td><strong>${esc(a.name)}</strong><small>${esc(a.module_id)} · ${esc(a.version||'未记录版本')}</small><small>${a.source_app_id?'日志副本 · '+esc(a.source_app_id):'部署配置 · '+esc(a.id)}</small></td><td>${esc(p.servers.find(s=>s.id===a.server_id)?.alias||a.server_id)}<small>${a.port||'未设置端口'}</small></td><td class="mono">${esc(a.directory)}<small>${esc(a.log_path)}</small></td><td><span class="tag ${a.log_path?'success':'warning'}">${a.log_path?'已配置日志':'待配置日志'}</span><small>Nacos ${a.nacos?.enabled?'已启用':'未启用'}</small></td><td><div class="actions"><button data-app="${esc(a.id)}">配置</button><button data-versions="${esc(a.id)}">业务版本</button><button data-copy-app="${esc(a.id)}">复制</button>${!a.source_app_id?`<button data-operation="restart" data-app-id="${esc(a.id)}">重启</button>`:''}<button data-operation="logs" data-app-id="${esc(a.id)}">采集日志</button><button class="remove-configuration" data-remove-app="${esc(a.id)}" aria-label="删除 ${esc(a.name)} 的${a.source_app_id?'日志副本':'应用配置'}">删除</button></div></td></tr>`).join('')||'<tr><td colspan="6">没有符合条件的应用配置。</td></tr>'}</tbody></table>`;
}

function localListResult(kind,p){
  const model=listState(kind),result=paginateRows(localRows(kind,p,model.filters),model,kind==='apps'?APP_PAGE_SIZES:LIST_PAGE_SIZES);
  model.page=result.page;
  return `<div class="table-wrap">${localTable(kind,p,result.items)}</div>${listPager(kind,result)}`;
}

function renderLocalList(kind,p){
  const headings={servers:['服务器维护','维护登录凭据与主机指纹。测试状态来自本次会话，不代表实时在线状态。','<button data-action="export">导出信息表</button><button data-action="batch-test">批量测试连接</button><button class="primary" data-action="new-server">添加服务器</button>'],apps:['应用元数据','定义部署目录、启动方式、成功标志和注册中心检查。','<button data-action="edit-project">项目约定</button><button data-view="dictionary">维护应用字典</button><button data-action="load-apps">一键加载</button><button class="primary" data-action="new-app">添加应用</button>'],dictionary:['应用数据字典','维护应用模块名称与标识。已被应用引用的标识不可删除。','<button class="primary" data-action="new-module">新增字典项</button>']};
  return header(...headings[kind])+`<section class="card">${localFilters(kind,p)}${kind==='apps'?appSelectionBar():''}<div id="${kind}-list-result">${localListResult(kind,p)}</div></section>`;
}

function bindLocalList(kind,p){
  const root=$('#content'),model=listState(kind),result=$('#'+kind+'-list-result',root);
  const redraw=()=>{result.innerHTML=localListResult(kind,p);bindPage();bindActions(result)};
  const bindPage=()=>{
    bindListPager(result,kind,next=>{Object.assign(model,next);redraw()});
    if(kind==='apps')bindAppSelection(p,root);
  };
  bindListFilters(kind,root,redraw);bindPage();
}

// Date-only filters represent the user's local calendar days, including DST changes.
function historyDate(value,nextDay=false){
  if(!value)return '';
  const match=/^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if(!match)throw Error('日期格式应为年-月-日');
  const year=Number(match[1]),month=Number(match[2]),day=Number(match[3]),point=new Date(year,month-1,day);
  if(point.getFullYear()!==year||point.getMonth()!==month-1||point.getDate()!==day)throw Error('请填写有效日期');
  if(nextDay)point.setDate(point.getDate()+1);
  return point.toISOString();
}

function historyQuery(kind,model,pid){
  const filters=model.filters,params=new URLSearchParams({page:String(model.page),page_size:String(model.pageSize)});
  params.set('project_id',kind==='errors'?(filters.scope==='all'?'':filters.scope==='unlinked'?'__unlinked__':pid):pid);
  for(const name of ['q','application_id','status','action','has_log','code','stage'])if(filters[name])params.set(name,filters[name]);
  if(filters.from&&filters.to&&filters.from>filters.to)throw Error('开始日期不能晚于结束日期');
  if(filters.from)params.set('after',historyDate(filters.from));
  if(filters.to)params.set('before',historyDate(filters.to,true));
  if(kind==='logs')params.set('has_log','yes');
  return '/'+(kind==='logs'?'jobs':kind)+'?'+params.toString();
}

function historyFilters(kind,p){
  const fields=[{name:'q',label:'关键词',placeholder:kind==='errors'?'报告编号、错误原因或标题':'任务编号、批次、应用、服务器或目录'}];
  if(kind==='errors')fields.push({name:'scope',label:'项目范围',emptyLabel:p.id?'当前项目':'所有项目及公共报告',options:[...(p.id?[{value:'all',label:'所有项目及公共报告'}]:[]),{value:'unlinked',label:'公共 / 未关联项目'}]});
  else fields.push({name:'status',label:'任务状态',options:Object.entries(statusText).map(([value,label])=>({value,label}))});
  fields.push({name:'application_id',label:'应用',options:p.applications.map(a=>({value:a.id,label:a.name+' / '+a.id}))},{name:'action',label:'操作',options:Object.entries(actionText).map(([value,label])=>({value,label}))});
  if(kind==='jobs')fields.push({name:'has_log',label:'应用日志',options:[{value:'yes',label:'已采集应用日志'},{value:'no',label:'未采集应用日志'}]});
  if(kind==='errors')fields.push({name:'code',label:'错误代码',placeholder:'例如 FD-SSH-001'},{name:'stage',label:'失败阶段',options:Object.entries(stages).map(([value,label])=>({value,label}))});
  fields.push({name:'from',label:'开始日期（本地时间）',type:'date'},{name:'to',label:'结束日期（含当天）',type:'date'});
  return filterFields(kind,fields,listState(kind).filters);
}

function historyTable(kind,items){
  if(kind==='errors')return items.map(d=>`<div class="list-line"><div><strong>[${esc(d.code)}] ${esc(d.title)}</strong><small>${date(d.at)} · ${esc(d.stage_name||d.stage)} · ${esc(d.error_id)}</small><small>${esc(d.project_id||'公共 / 未关联项目')}${d.application_id?' · '+esc(d.application_id):''}</small></div><div class="actions"><button data-error="${esc(d.error_id)}">查看诊断</button><button data-error-download="${esc(d.error_id)}">下载报告</button></div></div>`).join('')||'<p class="muted">没有符合条件的错误报告。</p>';
  return `<div class="table-wrap"><table><thead><tr><th>${kind==='logs'?'日志来源 / 应用':'任务 / 应用'}</th><th>时间</th><th>当前阶段</th><th>状态</th><th>操作</th></tr></thead><tbody>${items.map(j=>`<tr><td><strong>${j.retry_of?'重试 · ':''}${actionText[j.action]||esc(j.action)}${j.application_name?' · '+esc(j.application_name):''}</strong><small>${esc(j.module_id||'')}${j.module_id?' · ':''}${esc(j.application_id)}</small>${j.server_id||j.directory?`<small>${esc(j.server_id||'')} · ${esc(j.directory||'')}</small>`:''}</td><td>${date(j.created_at)}<small class="mono">${esc(j.id.slice(0,12))}</small>${j.batch_id?`<small class="mono" title="${esc(j.batch_id)}">批次 ${esc(j.batch_id.slice(0,12))}</small>`:''}</td><td>${stages[j.stage]||esc(j.stage)}</td><td>${badge(j.status)}</td><td><div class="actions"><button data-job="${esc(j.id)}">${kind==='logs'?'来源任务':'查看详情'}</button>${kind==='jobs'&&['deploy','restart'].includes(j.action)&&['failed','succeeded','interrupted'].includes(j.status)&&j.retry_available!==false?`<button type="button" data-retry-job="${esc(j.id)}">重试</button>`:''}${j.has_application_log?`<button data-log="${esc(j.id)}">打开应用日志</button><button data-download="${esc(j.id)}">下载日志</button>`:''}</div></td></tr>`).join('')||'<tr><td colspan="5">没有符合条件的任务。</td></tr>'}</tbody></table></div>`;
}

const historyTabs=new Map();
function historyTab(){return historyTabs.get(projectId)||'jobs'}
function renderHistory(p){
  const labels={jobs:'任务记录',logs:'应用日志',errors:'错误报告'},selected=historyTab();
  return header('任务与日志','查看执行过程、采集的应用日志和本地诊断报告。','<button data-action="refresh">刷新记录</button>')+`<section class="card history-workspace"><div class="view-tabs" role="tablist" aria-label="任务与日志分类">${Object.entries(labels).map(([kind,label])=>`<button id="history-${kind}-tab" role="tab" data-history-tab="${kind}" aria-selected="${selected===kind}" aria-controls="history-${kind}-pane">${label}</button>`).join('')}</div>${Object.keys(labels).map(kind=>`<section id="history-${kind}-pane" class="history-pane" role="tabpanel" aria-labelledby="history-${kind}-tab" data-history-pane="${kind}" ${selected===kind?'':'hidden'}>${historyFilters(kind,p)}<div id="${kind}-history-result"><div data-history-table><p class="muted">正在加载记录…</p></div><div data-history-pager></div></div></section>`).join('')}</section><p class="history-retention">历史任务、应用日志和错误报告不会自动删除。100 条是单页显示上限，可筛选、翻页或跳转查看全部历史。长期留存可按项目与时间归档完整 data 目录。</p>`;
}

async function loadHistory(kind,background=false){
  if(view!=='jobs')return;
  const pid=projectId,key=pid+'\u0000'+kind,root=$('#'+kind+'-history-result'),form=$('#'+kind+'-filters');
  if(!root||!form)return;
  if(background&&historyRequests.get(key)?.pending)return;
  const model=listState(kind,pid),request={pending:true};historyRequests.set(key,request);
  let path;
  try{path=historyQuery(kind,model,pid)}catch(error){$('[data-filter-error]',form).textContent=error.message;request.pending=false;return}
  try{
    const result=await api(path);
    if(historyRequests.get(key)!==request||projectId!==pid||view!=='jobs'||$('#'+kind+'-history-result')!==root)return;
    $('[data-filter-error]',form).textContent='';model.page=result.page;
    const table=$('[data-history-table]',root),pager=$('[data-history-pager]',root),focus=document.activeElement;
    const tableHtml=historyTable(kind,result.items),pagerHtml=listPager(kind,result);
    if(table.innerHTML!==tableHtml&&!(background&&table.contains(focus))){table.innerHTML=tableHtml;bindActions(table)}
    if(pager.innerHTML!==pagerHtml&&!(background&&pager.contains(focus))){pager.innerHTML=pagerHtml;bindListPager(pager,kind,next=>{Object.assign(model,next);loadHistory(kind)})}
  }catch(error){if(historyRequests.get(key)===request&&projectId===pid&&$('#'+kind+'-history-result')===root)$('[data-filter-error]',form).textContent=readableError(error)}
  finally{request.pending=false}
}

function bindHistory(){
  for(const kind of ['jobs','logs','errors'])bindListFilters(kind,$('#content'),()=>loadHistory(kind));
  bindWorkspaceTabs($('#content'),'[data-history-tab]',button=>{
    const kind=button.dataset.historyTab;historyTabs.set(projectId,kind);
    $$('[data-history-tab]').forEach(tab=>tab.setAttribute('aria-selected',String(tab===button)));
    $$('[data-history-pane]').forEach(panel=>panel.hidden=panel.dataset.historyPane!==kind);
    loadHistory(kind);
  });
  loadHistory(historyTab());
}
async function refreshHistory(background=false){await loadHistory(historyTab(),background)}

function offlineDraft(p){
  if(!offlineDrafts.has(p.id))offlineDrafts.set(p.id,new Map());
  const draft=offlineDrafts.get(p.id);
  for(const a of p.applications)if(!draft.has(a.id))draft.set(a.id,{selected:false,action:a.source_app_id?'logs':'deploy',artifact_id:'',mode:'incremental',restart:true,business_policy:'keep',bin_policy:'keep'});
  return draft;
}

function offlineCommands(p){
  const draft=offlineDraft(p);
  return p.applications.flatMap(a=>{const row=draft.get(a.id);return row.selected?[{application_id:a.id,action:row.action,artifact_id:row.action==='deploy'?row.artifact_id:'',mode:row.mode,restart:row.restart,...(row.action==='deploy'&&row.mode==='full'?{business_policy:row.business_policy||'keep',bin_policy:row.bin_policy||'keep'}:{})}]:[]});
}

function offlineTable(p){
  const draft=offlineDraft(p),model=listState('offline'),result=paginateRows(localRows('offline',p,model.filters),model),artifacts=state.artifacts||[];model.page=result.page;
  const rows=result.items.map(a=>{const row=draft.get(a.id),i=p.applications.indexOf(a);return `<tr data-offline-row="${esc(a.id)}"><td><label class="check"><input type="checkbox" name="select_${i}" ${row.selected?'checked':''}><span>${esc(a.name)}<small>${a.source_app_id?'日志副本':'部署配置'} · ${esc(a.module_id)}</small></span></label></td><td>${esc(p.servers.find(s=>s.id===a.server_id)?.alias||a.server_id)}<small class="mono">${esc(a.directory)}</small><small>${esc(a.log_path)}</small></td><td><label class="sr-only" for="offline-action-${i}">操作 *</label><select id="offline-action-${i}" name="action_${i}">${(a.source_app_id?['logs']:['deploy','restart','monitor','logs']).map(op=>`<option value="${op}" ${row.action===op?'selected':''}>${actionText[op]}</option>`).join('')}</select></td><td><label class="sr-only" for="offline-artifact-${i}">部署物料 *</label><select id="offline-artifact-${i}" name="artifact_${i}"><option value="">请选择已上传物料</option>${artifacts.map(x=>`<option value="${esc(x.id)}" ${row.artifact_id===x.id?'selected':''}>${esc(x.filename)} · ${esc(x.sha256.slice(0,8))}</option>`).join('')}</select></td><td><label class="sr-only" for="offline-mode-${i}">部署模式 *</label><select id="offline-mode-${i}" name="mode_${i}"><option value="incremental" ${row.mode==='incremental'?'selected':''}>增量</option><option value="full" ${row.mode==='full'?'selected':''}>全量</option></select>${typeof fullPolicyControls==='function'?fullPolicyControls(row,'_'+i):''}<label class="check"><input type="checkbox" name="restart_${i}" ${row.restart?'checked':''}>部署后重启</label></td></tr>`});
  return `<div class="table-wrap"><table><thead><tr><th>选择 / 应用</th><th>服务器 / 路径</th><th>操作 *</th><th>部署物料 *</th><th>部署模式 *</th></tr></thead><tbody>${rows.join('')||'<tr><td colspan="5">没有符合条件的应用。</td></tr>'}</tbody></table></div>${listPager('offline',result)}`;
}

function renderOfflineList(p){
  return header('Linux / macOS 离线执行包','在 Windows 维护后导出到 data/offline，复制到目标 Linux/macOS 主机后执行对应脚本。')+`<section class="card"><h2>选择命令集</h2><p class="hint">按应用列表顺序执行，筛选和翻页不会清除已勾选项或操作配置。每台服务器生成本机执行与 SSH 两份脚本。</p><div class="note">目标环境：Linux/macOS、Python 3.11（含 venv/pip）和 bash。离线依赖须匹配目标系统与架构；安装器会检查，缺少适配依赖时按提示补齐。</div>${filterFields('offline',[{name:'q',label:'关键词',placeholder:'应用名称、标识、目录或日志路径'},{name:'server_id',label:'服务器',options:p.servers.map(s=>({value:s.id,label:s.alias||s.id}))}],listState('offline').filters)}<form id="offline-form" novalidate><div id="offline-list-result">${offlineTable(p)}</div><p id="offline-selection-count" class="hint" role="status"></p><p class="hint">物料在“物料部署”页面生成计划或导出离线扫描脚本后即可选择。未配置应用或无法 SSH 时，可直接在该页面导出离线扫描脚本，在目标主机探测。物料和模式仅在选择部署时必填。日志及错误报告仍写入包内 data 目录。</p><div id="offline-error" class="field-error" role="alert"></div><button type="submit" class="primary">生成离线文件与 SH 脚本</button></form></section><section id="offline-result" class="card spaced" hidden></section>`;
}

function bindOfflineList(p){
  const form=$('#offline-form'),root=$('#offline-list-result'),model=listState('offline'),draft=offlineDraft(p);
  const summary=()=>$('#offline-selection-count').textContent=`已选择 ${offlineCommands(p).length} 条操作（包括其他页及被筛选隐藏的已选项）`;
  const bindRows=()=>{
    for(const tr of $$('[data-offline-row]',root)){
      const a=p.applications.find(a=>a.id===tr.dataset.offlineRow),i=p.applications.indexOf(a),row=draft.get(a.id);
      const update=()=>{
        for(const kind of ['action','artifact','mode','restart']){const input=form.elements[kind+'_'+i];input.disabled=!row.selected||(kind!=='action'&&row.action!=='deploy');input.required=row.selected&&(kind==='action'||row.action==='deploy'&&['artifact','mode'].includes(kind));fieldError(input,'')}
        const controls=$('.release-options',tr);
        if(controls){
          controls.hidden=row.action!=='deploy'||row.mode!=='full';
          for(const key of ['business_policy','bin_policy']){
            const input=form.elements[key+'_'+i];input.disabled=controls.hidden||!row.selected;
            input.onchange=()=>{row[key]=input.value};
          }
        }
        summary();
      };
      form.elements['select_'+i].onchange=e=>{row.selected=e.target.checked;update()};
      for(const [kind,key] of [['action','action'],['artifact','artifact_id'],['mode','mode'],['restart','restart']])form.elements[kind+'_'+i].onchange=e=>{row[key]=kind==='restart'?e.target.checked:e.target.value;update()};
      update();
    }
    enhanceForm(form);summary();bindListPager(root,'offline',next=>{Object.assign(model,next);redraw()});
  };
  const redraw=()=>{root.innerHTML=offlineTable(p);bindRows()};
  bindListFilters('offline',$('#content'),redraw);bindRows();
  form.onsubmit=event=>{
    event.preventDefault();const output=$('#offline-error');output.textContent='';
    const commands=offlineCommands(p);
    if(!commands.length){output.textContent='请至少选择一条应用操作';return}
    const invalid=commands.filter(c=>c.action==='deploy'&&(!(state.artifacts||[]).some(a=>a.id===c.artifact_id)||!['incremental','full'].includes(c.mode)));
    const visibleValid=validateForm(form);
    if(invalid.length){output.textContent='以下已选应用尚未配置有效部署物料或模式（可能位于其他页）：'+invalid.map(c=>p.applications.find(a=>a.id===c.application_id)?.name||c.application_id).join('、');return}
    if(!visibleValid)return;
    busy($('button[type=submit]',form),async()=>{
      try{
        const result=await api('/offline/export',{method:'POST',body:{project_id:p.id,commands}});
        if(projectId!==p.id||$('#offline-form')!==form)return;
        const output=$('#offline-result');output.hidden=false;
        output.innerHTML=`<h2>离线包已生成</h2>${result.batch_id?`<div class="path-block"><small>离线部署批次</small><code>${esc(result.batch_id)}</code></div>`:''}<p>将 ZIP 完整复制到目标服务器并解压，使用本机脚本执行。首次输入与 Windows 相同的主口令并核对服务器标识。</p><div class="path-block"><small>本地目录</small><code>${esc(result.directory)}</code></div><div class="path-block"><small>离线 ZIP</small><code>${esc(result.archive)}</code></div><div class="file-list">${result.scripts.map(name=>`<div>bash ${esc(name)}</div>`).join('')}</div><p class="hint">local 在当前服务器直接执行；ssh 从跳板机连接。任一步失败停止，错误报告在 data/error-logs。</p><button id="download-offline">下载 ZIP</button>`;
        $('#download-offline').onclick=event=>busy(event.target,async()=>download(await api('/offline/'+result.id+'/download'),result.id+'.zip'));
      }catch(error){if(projectId===p.id&&$('#offline-form')===form)output.textContent=readableError(error)}
    });
  };
}
