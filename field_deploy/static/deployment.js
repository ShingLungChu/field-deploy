'use strict';
let deploymentPlanRevision=0;
let materialUploadRevision=0;

let deploymentScope='batch';
let stagedMaterial=null;
let batchPlan=null;
const deploymentTargetStates=new Map();

// Each section owns its presentation state. Filtering and paging never change a
// deployment receipt; selection and editable values live outside the DOM.
function deploymentList(key,title,rows,options={}){
  return {key,title,rows,state:{query:'',page:1,pageSize:20},...options};
}

function deploymentFilteredRows(list){
  const query=list.state.query.trim().toLocaleLowerCase();
  return list.rows.filter(row=>!query||String(list.searchText?list.searchText(row):JSON.stringify(row)).toLocaleLowerCase().includes(query));
}

function deploymentListBody(list){
  const filtered=deploymentFilteredRows(list),page=paginateRows(filtered,list.state);
  Object.assign(list.state,{page:page.page,pageSize:page.pageSize});list.visible=page.items;
  return `<h3 class="spaced">${esc(list.title)}</h3><div class="list-filters"><div class="field"><label for="${list.key}-query">搜索${esc(list.title)}</label><input id="${list.key}-query" type="search" value="${esc(list.state.query)}" placeholder="${esc(list.placeholder||'输入名称或路径')}"></div><div class="actions"><button type="button" id="${list.key}-search">筛选</button><button type="button" id="${list.key}-reset">重置</button></div></div><p class="hint">共 ${list.rows.length} 项，筛选结果 ${filtered.length} 项。${list.scopeHelp||''}</p>${list.actions?list.actions(filtered):''}${list.renderRows(page.items)}${listPager(list.key,page)}`;
}

function deploymentListHTML(list){return `<section id="${list.key}" class="deployment-list">${deploymentListBody(list)}</section>`}

function bindDeploymentList(list){
  const root=$('#'+list.key);
  const redraw=()=>{
    if(!root)return;
    if(list.capture)list.capture(list.visible);
    root.innerHTML=deploymentListBody(list);bindDeploymentList(list);
  };
  list.redraw=redraw;
  if(root){
    const search=()=>{list.state.query=$('#'+list.key+'-query').value;list.state.page=1;redraw()};
    $('#'+list.key+'-search').onclick=search;
    $('#'+list.key+'-query').onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();search()}};
    $('#'+list.key+'-reset').onclick=()=>{list.state.query='';list.state.page=1;redraw()};
    bindListPager(root,list.key,next=>{Object.assign(list.state,next);redraw()});
  }
  if(list.onBind)list.onBind(list.visible||[],list);
}

function deploymentTargets(p){
  const key=projectId;
  if(!deploymentTargetStates.has(key))deploymentTargetStates.set(key,{records:new Map(),list:null});
  const model=deploymentTargetStates.get(key),ids=new Set(p.servers.map(server=>server.id));
  for(const id of model.records.keys())if(!ids.has(id))model.records.delete(id);
  p.servers.forEach((server,index)=>{
    const defaults=deploymentServerRoots(p,server).join('\n');
    if(!model.records.has(server.id))model.records.set(server.id,{selected:true,roots:defaults,error:''});
    const row=model.records.get(server.id);
    if(row.defaults!==defaults&&row.roots===row.defaults){row.roots=defaults;row.error=''}
    Object.assign(row,{server,index,defaults});
  });
  return model;
}

function captureDeploymentTargets(model,rows=model.list?.visible||[...model.records.values()].slice(0,20)){
  rows.forEach(row=>{
    const field=$('#batch-roots-'+row.index),check=$('#batch-server-'+row.index);
    if(field)row.roots=field.value;if(check)row.selected=check.checked;
  });
}

function deploymentTargetList(p){
  const model=deploymentTargets(p);
  const list=deploymentList('deployment-targets','目标主机', [...model.records.values()],{
    placeholder:'主机别名、IP 或扫描目录',scopeHelp:'全选和取消仅作用于全部筛选结果（包含其他页）；执行范围包括所有页的已选主机。',
    searchText:row=>[row.server.alias,row.server.id,row.server.host,row.roots].join(' '),
    capture:rows=>captureDeploymentTargets(model,rows),
    actions:()=>`<div class="actions"><button type="button" id="deployment-targets-all">全选筛选结果</button><button type="button" id="deployment-targets-none">取消筛选结果</button><span id="deployment-targets-selected" class="hint">全部主机中已选 ${[...model.records.values()].filter(row=>row.selected).length} 台</span></div>`,
    renderRows:rows=>`<div class="batch-targets">${rows.map(row=>`<div class="batch-target"><label class="check"><input id="batch-server-${row.index}" type="checkbox" data-scan-server="${esc(row.server.id)}" ${row.selected?'checked':''}><span>${esc(row.server.alias||row.server.id)}<small>${esc(row.server.host)}</small></span></label><details class="target-editor" ${row.error?'open':''}><summary><code data-root-summary="${row.index}">${esc(row.roots.trim().replace(/\n/g,' · ')||'尚未填写目录')}</code><span>编辑目录</span></summary><div class="field"><label for="batch-roots-${row.index}">扫描根目录（每行一个） <span class="required-mark">*</span></label><textarea id="batch-roots-${row.index}" rows="3" required ${row.selected?'':'disabled'} aria-describedby="batch-roots-${row.index}-error">${esc(row.roots)}</textarea><div id="batch-roots-${row.index}-error" class="field-error" role="alert">${esc(row.error)}</div></div></details></div>`).join('')||'<p class="hint">没有符合条件的主机。</p>'}</div>`,
    onBind:(rows,currentList)=>{
      const changed=()=>{invalidatePlan();const summary=$('#deployment-targets-selected');if(summary)summary.textContent=`全部主机中已选 ${[...model.records.values()].filter(row=>row.selected).length} 台`};
      rows.forEach(row=>{
        const check=$('#batch-server-'+row.index),field=$('#batch-roots-'+row.index);
        if(check)check.onchange=()=>{row.selected=check.checked;if(field)field.disabled=!row.selected;changed()};
        if(field)field.oninput=()=>{row.roots=field.value;row.error='';fieldError(field,'');const summary=$('[data-root-summary="'+row.index+'"]');if(summary)summary.textContent=row.roots.trim().replace(/\n/g,' · ')||'尚未填写目录';changed()};
      });
      for(const [suffix,selected] of [['all',true],['none',false]]){
        const button=$('#deployment-targets-'+suffix);
        if(button)button.onclick=()=>{captureDeploymentTargets(model);deploymentFilteredRows(currentList).forEach(row=>row.selected=selected);changed();if($('#'+currentList.key)){$('#'+currentList.key).innerHTML=deploymentListBody(currentList);bindDeploymentList(currentList)}};
      }
    }
  });
  if(model.list)list.state=model.list.state;model.list=list;return list;
}

function deploymentFileList(key,title,files){
  return deploymentList(key,title,files,{searchText:row=>row,renderRows:rows=>`<div class="file-list">${rows.map(path=>`<div>${esc(path)}</div>`).join('')||'无文件'}</div>`});
}

function deploymentUploadControls(){
  return `<div id="material-dropzone" class="upload-zone material-dropzone" tabindex="0" role="group" aria-label="拖放部署物料，也可使用下方文件或目录选择器" aria-describedby="material-help artifact-file-error">
    <strong>拖入 JAR、压缩包或程序目录 <span class="required-mark">*</span></strong>
    <p id="material-help">选择或拖放只暂存物料。点击“生成执行计划”后统一上传、解析并探测。</p>
    <div class="material-pickers"><div class="field"><label for="artifact-file">选择 JAR 或压缩包</label><input id="artifact-file" type="file" multiple accept=".tar.gz,.tgz,.tar,.zip,.jar" aria-describedby="artifact-file-error"></div>
    <div class="field"><label for="artifact-directory">选择程序目录</label><input id="artifact-directory" type="file" webkitdirectory multiple aria-describedby="artifact-file-error"></div></div>
    <small>支持多个 JAR，或一个 ZIP / TAR.GZ / TAR；目录保留完整结构，总大小不超过 2 GiB。</small>
    <div id="material-selection" class="material-selection" role="status" aria-live="polite"></div>
    <div id="artifact-file-error" class="field-error" role="alert"></div>
  </div>`;
}

function deploymentServerRoots(p,server){
  const configured=(p.applications||[]).filter(app=>app.server_id===server.id&&!app.source_app_id).map(app=>app.directory);
  return [...new Set(configured.length?configured:server.scan_roots?.length?server.scan_roots:['/data'])];
}

function renderDeployment(p){
  if(stagedMaterial&&stagedMaterial.project!==projectId)stagedMaterial=null;
  return header('物料部署','按物料自动匹配现场应用，核对实际路径后执行。')+`
    <div class="deployment-flow" aria-label="部署流程"><span><b>1</b>选择物料</span><i></i><span><b>2</b>扫描匹配</span><i></i><span><b>3</b>确认并执行</span></div>
    <section class="deployment-scope"><h2>部署方式</h2><div class="mode-grid">
      <label class="mode-choice"><input type="radio" name="deployment-scope" value="batch" ${deploymentScope==='batch'?'checked':''}><span>自动匹配多个应用</span></label>
      <label class="mode-choice"><input type="radio" name="deployment-scope" value="single" ${deploymentScope==='single'?'checked':''}><span>单应用部署</span></label>
    </div></section>
    <div class="deployment-preparation"><section class="card"><h2>部署物料</h2>${deploymentUploadControls()}<div id="artifact-info"></div></section>
    <section class="card"><div id="batch-scope" ${deploymentScope==='batch'?'':'hidden'}><h2>主机范围与扫描目录 <span class="required-mark">*</span></h2>
      <p class="hint">默认使用已配置的应用目录，没有应用配置时使用 /data。可展开“编辑目录”设置多个绝对路径，公共 JAR 可匹配多个应用实例。</p>
      ${deploymentListHTML(deploymentTargetList(p))}
      <div id="batch-target-error" class="field-error" role="alert"></div><p class="hint">批量计划使用增量部署。未识别或存在冲突的实例会显示原因，不会加入执行范围。</p></div>
    <div id="single-scope" ${deploymentScope==='single'?'':'hidden'}><h2>目标应用</h2><label for="deploy-app">目标应用 <span class="required-mark">*</span></label><select id="deploy-app" required aria-describedby="deploy-app-error">${p.applications.filter(a=>!a.source_app_id).map(a=>`<option value="${esc(a.id)}">${esc(a.name)} · ${esc(p.servers.find(s=>s.id===a.server_id)?.host)} · ${esc(a.directory)}</option>`).join('')}</select><div id="deploy-app-error" class="field-error" role="alert"></div>
      <h3 class="spaced">部署模式 <span class="required-mark">*</span></h3><div class="mode-grid"><label class="mode-choice"><input name="mode" type="radio" value="incremental" checked><span>增量部署<small>自动匹配模块、版本及实际替换位置。</small></span></label><label class="mode-choice"><input name="mode" type="radio" value="full"><span>全量部署<small>选择业务包和 bin 处理方式，使用完整物料。</small></span></label></div>${typeof fullPolicyControls==='function'?fullPolicyControls():''}</div>
    </section></div>
    <div class="deploy-actionbar"><label class="check"><input id="restart-after" type="checkbox" ${deploymentScope==='single'?'checked':''}>部署后重启并监测启动</label><div class="actions"><button id="export-scan-btn" ${deploymentScope==='batch'?'':'hidden'} ${!p.servers.length?'disabled':''}>导出离线扫描脚本</button><button id="plan-btn" class="primary" ${!p.servers.length?'disabled':''}>生成执行计划</button></div></div>
    <p id="export-scan-help" class="hint" ${deploymentScope==='batch'?'':'hidden'}>导出不连接目标服务器；复制到 Linux/macOS 目标主机后才扫描、核对并执行。主机无法连通时也可准备离线物料。</p><div id="scan-export-result" class="spaced"></div>
    <section class="card plan-section"><div class="card-head"><h2>执行计划</h2><span class="hint">确认计划后才执行备份与替换</span></div><div id="plan-panel"><p class="hint">选择物料和扫描范围后，点击“生成执行计划”。已识别的对应关系会默认选中。</p></div></section>`;
}

function bindDeployment(p){
  bindDeploymentUpload();
  renderMaterialSelection();
  renderArtifact();
  $('#plan-btn').onclick=event=>busy(event.target,generateDeploymentPlan);
  $('#export-scan-btn').onclick=event=>busy(event.target,exportOfflineScan);
  $('#deploy-app').onchange=invalidatePlan;
  $$('input[name=mode],#restart-after,#release-options select').forEach(input=>input.onchange=()=>{
    $('#release-options').hidden=$('input[name=mode]:checked').value!=='full';
    invalidatePlan();
  });
  $$('input[name=deployment-scope]').forEach(input=>input.onchange=()=>{
    deploymentScope=input.value;
    $('#batch-scope').hidden=deploymentScope!=='batch';
    $('#single-scope').hidden=deploymentScope!=='single';
    $('#export-scan-btn').hidden=deploymentScope!=='batch';
    $('#export-scan-help').hidden=deploymentScope!=='batch';
    $('#scan-export-result').innerHTML='';
    $('#restart-after').checked=deploymentScope==='single';
    invalidatePlan();
  });
  bindDeploymentList(deploymentTargets(p).list||deploymentTargetList(p));
}

function renderMaterialSelection(){
  const output=$('#material-selection');
  if(!output)return;
  if(stagedMaterial?.project===projectId){
    const records=stagedMaterial.records,total=records.reduce((sum,row)=>sum+row.file.size,0);
    output.innerHTML=`<strong>已暂存 ${records.length} 个文件 · ${size(total)}</strong><div class="file-list">${records.slice(0,12).map(row=>`<div>${esc(row.path)}</div>`).join('')}${records.length>12?`<div>另有 ${records.length-12} 个文件</div>`:''}</div><small>点击“生成执行计划”后处理；断网现场可直接导出离线扫描脚本。</small>`;
  }else output.innerHTML=artifact?'<p>可复用已登记物料，或选择新物料。</p>':'';
}

function stageMaterial(records,directory=false){
  artifact=null;stagedMaterial=null;invalidatePlan();
  if($('#artifact-info'))$('#artifact-info').innerHTML='';
  const field=$('#artifact-file');fieldError(field,'');
  if(!records.length){fieldError(field,'请选择或拖入部署物料');renderMaterialSelection();return false}
  if(records.length>100000||records.reduce((sum,row)=>sum+row.file.size,0)>2*1024**3){fieldError(field,'物料不能超过 100,000 个文件或 2 GiB');renderMaterialSelection();return false}
  if(!directory&&records.length>1&&records.some(row=>!row.file.name.toLowerCase().endsWith('.jar'))){fieldError(field,'多个文件请仅选择 JAR；ZIP、TAR.GZ 或 TAR 压缩包请单独选择');renderMaterialSelection();return false}
  if(!directory&&records.length===1&&!/\.(jar|zip|tar|tar\.gz|tgz)$/i.test(records[0].file.name)){fieldError(field,'请选择 JAR、ZIP、TAR.GZ 或 TAR 物料');renderMaterialSelection();return false}
  const bundled=directory||records.length>1;
  if(bundled&&!directory)records=records.map(row=>({...row,path:'materials/'+row.file.name}));
  if(records.some(row=>!row.path||row.path.startsWith('/')||/[\\:\x00-\x1f]/.test(row.path)||row.path.split('/').some(part=>!part||part==='.'||part==='..'))){fieldError(field,'目录物料包含无效相对路径，请重新选择');renderMaterialSelection();return false}
  stagedMaterial={project:projectId,records,directory:bundled,artifact:null};
  renderMaterialSelection();
  if($('#plan-panel'))$('#plan-panel').innerHTML='<p class="hint">物料已暂存，点击“生成执行计划”后统一上传、解析并探测。</p>';
  return true;
}

function materialSelectionChanged(input,other,directory=false){
  if(other)other.value='';
  const files=[...(input.files||[])];
  stageMaterial(files.map(file=>({file,path:directory?file.webkitRelativePath:file.name})),directory);
}

async function readDroppedMaterial(transfer){
  const entries=[...(transfer.items||[])].filter(item=>item.kind==='file').map(item=>({entry:item.webkitGetAsEntry?.(),file:item.getAsFile?.()}));
  if(!entries.length)return {records:[...(transfer.files||[])].map(file=>({file,path:file.name})),directory:false};
  const records=[];let total=0;
  const append=(file,path)=>{total+=file.size;if(records.length>=100000||total>2*1024**3)throw Error('拖入物料不能超过 100,000 个文件或 2 GiB');records.push({file,path})};
  async function walk(entry,prefix=''){
    const path=prefix+entry.name;
    if(entry.isFile){const file=await new Promise((resolve,reject)=>entry.file(resolve,reject));append(file,path);return}
    if(!entry.isDirectory)throw Error('无法读取拖入的目录项，请使用目录选择器');
    const reader=entry.createReader();
    while(true){const batch=await new Promise((resolve,reject)=>reader.readEntries(resolve,reject));if(!batch.length)break;for(const child of batch)await walk(child,path+'/')}
  }
  const directory=entries.some(row=>row.entry?.isDirectory);
  for(const row of entries){if(row.entry)await walk(row.entry);else if(row.file)append(row.file,row.file.name);else throw Error('浏览器无法读取拖入目录，请使用目录选择器')}
  // A multipart directory upload has one common root, including mixed drops.
  if(directory&&entries.length>1)records.forEach(row=>row.path='materials/'+row.path);
  return {records,directory};
}

function bindDeploymentUpload(){
  const file=$('#artifact-file'),directory=$('#artifact-directory'),zone=$('#material-dropzone');
  file.onchange=()=>materialSelectionChanged(file,directory,false);
  directory.onchange=()=>materialSelectionChanged(directory,file,true);
  zone.ondragover=event=>{event.preventDefault();zone.classList.add('drag-active');if(event.dataTransfer)event.dataTransfer.dropEffect='copy'};
  zone.ondragleave=event=>{if(!zone.contains(event.relatedTarget))zone.classList.remove('drag-active')};
  zone.ondrop=async event=>{
    event.preventDefault();zone.classList.remove('drag-active');
    artifact=null;stagedMaterial=null;invalidatePlan();
    const revision=materialUploadRevision,currentProject=projectId;
    $('#material-selection').textContent='正在读取拖入的文件与目录…';
    try{
      const result=await readDroppedMaterial(event.dataTransfer);
      if(revision!==materialUploadRevision||projectId!==currentProject||$('#material-dropzone')!==zone)return;
      file.value='';directory.value='';stageMaterial(result.records,result.directory);
    }catch(error){if(revision===materialUploadRevision&&$('#material-dropzone')===zone){fieldError(file,readableError(error));$('#material-selection').textContent='物料读取失败，请重新选择'}}
  };
}

function readDeploymentConfiguration(validate=true){
  const scope=$('input[name=deployment-scope]:checked')?.value||'single';
  const config={scope,project_id:projectId,restart:$('#restart-after')?.checked||false};
  if(scope==='single'){
    config.application_id=$('#deploy-app')?.value||'';config.mode=$('input[name=mode]:checked')?.value||'incremental';
    if(config.mode==='full')Object.assign(config,releasePolicies());
    if(validate&&!config.application_id){fieldError($('#deploy-app'),'请选择目标应用');return null}
  }else{
    const p=project(),model=deploymentTargets(p);captureDeploymentTargets(model);config.targets=[];let firstInvalid=null;
    for(const row of model.records.values()){
      if(!row.selected)continue;
      const roots=[...new Set(row.roots.split(/\r?\n/).map(value=>value.trim().replace(/\/+$/,'')).filter(Boolean))];
      const error=!roots.length?'请填写至少一个扫描根目录':roots.some(path=>!path.startsWith('/')||path==='/'||/[\\:\x00-\x1f]/.test(path)||path.split('/').includes('..'))?'请填写 Linux/macOS 绝对目录，每行一个；不能使用 /、.. 或反斜杠':'';
      if(error&&!firstInvalid)firstInvalid=row;
      if(validate){row.error=error;const field=$('#batch-roots-'+row.index);if(field)fieldError(field,error)}
      config.targets.push({server_id:row.server.id,roots});
    }
    if(validate){
      $('#batch-target-error').textContent=config.targets.length?'':'请至少选择一台目标主机';
      if(firstInvalid&&model.list){
        model.list.state.query='';model.list.state.page=Math.floor([...model.records.values()].indexOf(firstInvalid)/model.list.state.pageSize)+1;
        model.list.redraw?.();
        const field=$('#batch-roots-'+firstInvalid.index),editor=field?.closest?.('details');if(editor)editor.open=true;field?.focus?.();
      }
      if(firstInvalid||!config.targets.length)return null;
    }
  }
  return config;
}

async function ensureDeploymentMaterial(panel,current){
  const selected=stagedMaterial?.project===projectId?stagedMaterial:null;
  if(!selected&&!artifact){fieldError($('#artifact-file'),'请先选择或拖入部署物料');return false}
  if(selected&&!selected.artifact){
    panel.innerHTML='<p role="status">正在上传并解析暂存物料…</p>';
    const body=new FormData();
    if(selected.directory)selected.records.forEach(row=>body.append('files',row.file,row.path));else body.append('file',selected.records[0].file);
    let uploaded;
    try{uploaded=await api(selected.directory?'/artifacts/directory':'/artifacts',{method:'POST',body})}
    catch(error){if(current()){fieldError($('#artifact-file'),readableError(error));panel.innerHTML='<p class="hint">物料未能完成处理，请查看上方提示。</p>'}return false}
    if(!current())return false;
    selected.artifact=uploaded;artifact=uploaded;renderArtifact();
  }else if(selected)artifact=selected.artifact;
  return current();
}

async function generateDeploymentPlan(){
  const config=readDeploymentConfiguration();if(!config)return;
  plan=null;batchPlan=null;
  const panel=$('#plan-panel'),revision=++deploymentPlanRevision,selectionRevision=materialUploadRevision;
  const current=()=>$('#plan-panel')===panel&&revision===deploymentPlanRevision&&selectionRevision===materialUploadRevision&&JSON.stringify(readDeploymentConfiguration(false))===JSON.stringify(config);
  if(!await ensureDeploymentMaterial(panel,current))return;
  if(config.scope==='batch')await makeBatchPlan(config);else await makePlan();
}

function offlineBatchResult(exported,unscanned=false){
  return `<div class="note"><strong>${unscanned?'离线扫描包已生成':'离线包已生成'}</strong>${exported.batch_id?`<p>离线部署批次　<code>${esc(exported.batch_id)}</code></p>`:''}<p>目录：<code>${esc(exported.directory)}</code></p><p>压缩包：<code>${esc(exported.archive)}</code></p><div class="file-list">${(exported.filenames||exported.scripts||[]).map(name=>`<div>bash ${esc(name)}</div>`).join('')}</div><p>${unscanned?'导出过程未连接目标主机。请将完整包复制到对应 Linux/macOS 目标主机，使用 local 脚本在本机扫描并确认实际部署计划。':'将完整包复制到对应 Linux/macOS 目标主机，核对机器及部署计划后执行对应脚本。'}</p></div>`;
}

async function exportOfflineScan(){
  const config=readDeploymentConfiguration();if(!config||config.scope!=='batch')return;
  plan=null;batchPlan=null;
  const output=$('#scan-export-result'),panel=$('#plan-panel'),revision=++deploymentPlanRevision,selectionRevision=materialUploadRevision;
  const current=()=>$('#scan-export-result')===output&&$('#plan-panel')===panel&&revision===deploymentPlanRevision&&selectionRevision===materialUploadRevision&&JSON.stringify(readDeploymentConfiguration(false))===JSON.stringify(config);
  panel.innerHTML='<p class="hint">正在准备离线扫描包；实际部署计划将在目标主机上扫描生成。</p>';
  if(!await ensureDeploymentMaterial(output,current))return;
  output.innerHTML='<p role="status">正在生成离线物料和扫描脚本，不连接目标主机…</p>';
  try{
    const exported=await api('/batch/export',{method:'POST',body:{project_id:config.project_id,artifact_id:artifact.id,targets:config.targets,restart:config.restart}});
    if(current())output.innerHTML=offlineBatchResult(exported,true);
  }catch(error){if(current())output.innerHTML=`<p class="error">${esc(readableError(error))}</p>`}
}

async function makeBatchPlan(config){
  const panel=$('#plan-panel'),revision=++deploymentPlanRevision,body={project_id:config.project_id,artifact_id:artifact.id,targets:config.targets,restart:config.restart};
  const current=()=>$('#plan-panel')===panel&&revision===deploymentPlanRevision&&artifact?.id===body.artifact_id&&JSON.stringify(readDeploymentConfiguration(false))===JSON.stringify(config);
  panel.innerHTML='<p role="status">正在扫描所选主机，按物料匹配各应用实例及实际替换位置…</p>';
  let result;
  try{result=await api('/batch/plan',{method:'POST',body})}catch(error){if(current())panel.innerHTML=`<p class="error">${esc(readableError(error))}</p>`;return}
  if(!current())return;
  batchPlan=result;plan={result,scope:'batch'};
  renderBatchPlan(result,panel,current,body.project_id);
}

function renderBatchPlan(result,panel,current,project){
  const instances=result.instances||[],ready=instances.filter(instance=>instance.ready),unmatched=result.unmatched||[];
  const selectedIds=new Set(ready.map(instance=>instance.id));
  const detailLists=new Map(instances.map((instance,index)=>[instance.id,[
    deploymentMappingList('batch-mapping-'+index,instance.jar_mappings||[]),
    deploymentFileList('batch-files-'+index,'部署文件',instance.files||[]),
    deploymentFileList('batch-backups-'+index,'备份文件',instance.backup_files||[])
  ]]));
  const selected=()=>instances.filter(instance=>instance.ready&&selectedIds.has(instance.id)).map(instance=>instance.id);
  const update=(changed=false)=>{const count=selected().length;$('#batch-selection-summary').textContent=`全部实例中已选择 ${count} 个实例；包含其他页的已选实例，每个实例单独备份、执行并记录结果。`;if(changed){$('#confirm-batch').checked=false;fieldError($('#confirm-batch'),'')}};
  const instanceList=deploymentList('batch-instances','应用实例',instances.map((instance,index)=>({instance,index})),{
    placeholder:'主机、模块、应用目录、物料或状态',scopeHelp:'全选和取消作用于全部筛选结果（包含其他页），仅可执行实例能被选中。',
    searchText:({instance})=>[instance.host,instance.server_id,instance.module_name,instance.application_id,instance.directory,...(instance.matched_sources||[]),instance.ready?'可执行':'需处理',instance.reason].join(' '),
    actions:()=>'<div class="actions"><button type="button" id="batch-instances-all">全选筛选结果中可执行实例</button><button type="button" id="batch-instances-none">取消筛选结果</button></div>',
    renderRows:rows=>`<div class="table-wrap spaced"><table class="batch-instance-table"><thead><tr><th>选择 / 主机</th><th>应用实例</th><th>物料与执行范围</th><th>状态</th></tr></thead><tbody>${rows.map(({instance,index})=>`<tr><td><label class="check"><input id="batch-instance-${index}" type="checkbox" data-batch-instance="${esc(instance.id)}" ${instance.ready?(selectedIds.has(instance.id)?'checked':''):'disabled'}><span>${esc(instance.host||instance.server_id)}<small>${esc(instance.server_id)}</small></span></label></td><td><strong>${esc(instance.module_name||instance.application_id||'发现的应用')}</strong><code>${esc(instance.directory)}</code></td><td>${(instance.matched_sources||[]).map(source=>`<small class="mono">${esc(source)}</small>`).join('')}<details><summary>核对 ${instance.files?.length||0} 个目标文件与备份</summary>${instance.backup?`<small>备份目录格式</small><code>${esc(instance.backup)}</code>`:''}${detailLists.get(instance.id).map(deploymentListHTML).join('')}</details></td><td><span class="tag ${instance.ready?'success':'warning'}">${instance.ready?'可执行':'需处理'}</span>${instance.reason?`<small>${esc(instance.reason)}</small>`:''}</td></tr>`).join('')||'<tr><td colspan="4">没有符合条件的应用实例，请调整筛选或扫描目录。</td></tr>'}</tbody></table></div>`,
    onBind:(rows,list)=>{
      rows.forEach(({instance,index})=>{
        const check=$('#batch-instance-'+index);
        if(check)check.onchange=()=>{if(instance.ready&&check.checked)selectedIds.add(instance.id);else selectedIds.delete(instance.id);update(true)};
        detailLists.get(instance.id).forEach(bindDeploymentList);
      });
      for(const [suffix,select] of [['all',true],['none',false]]){
        const button=$('#batch-instances-'+suffix);
        if(button)button.onclick=()=>{deploymentFilteredRows(list).forEach(({instance})=>{if(select&&instance.ready)selectedIds.add(instance.id);else selectedIds.delete(instance.id)});update(true);list.redraw()};
      }
    }
  });
  const unmatchedList=deploymentList('batch-unmatched','未匹配物料',unmatched,{renderRows:rows=>`<ul>${rows.map(row=>`<li><code>${esc(row.source)}</code>：${esc(row.reason)}</li>`).join('')||'<li>没有符合条件的物料。</li>'}</ul>`});
  panel.innerHTML=`<div class="note" role="status">发现 ${instances.length} 个应用实例，${ready.length} 个可执行实例已默认选中。公共 JAR 在不同主机或应用目录中的匹配分别列出。${result.batch_id?`<br>部署批次　<code>${esc(result.batch_id)}</code>`:''}</div>
    ${(result.warnings||[]).map(warning=>`<div class="note warning spaced">${esc(warning)}</div>`).join('')}
    ${unmatched.length?`<details class="spaced"><summary>未匹配物料 ${unmatched.length} 项</summary>${deploymentListHTML(unmatchedList)}</details>`:''}
    ${deploymentListHTML(instanceList)}
    <p id="batch-selection-summary" class="hint" role="status"></p><div id="batch-selection-error" class="field-error" role="alert"></div>
    <label class="check"><input id="confirm-batch" type="checkbox" aria-describedby="confirm-batch-error">我已核对所选主机、应用目录及每个实例的文件和备份范围 <span class="required-mark">*</span></label><div id="confirm-batch-error" class="field-error" role="alert"></div>
    <div class="actions"><button id="execute-batch" class="primary" ${ready.length?'':'disabled'}>部署所选实例</button><button id="export-batch" ${ready.length?'':'disabled'}>导出所选实例离线包</button></div><div id="batch-export-result" class="spaced"></div>`;
  bindDeploymentList(instanceList);if(unmatched.length)bindDeploymentList(unmatchedList);update();
  const request=()=>{
    if(!current()||batchPlan!==result){$('#batch-selection-error').textContent='计划已失效，请重新生成执行计划';return null}
    const instance_ids=selected();$('#batch-selection-error').textContent=instance_ids.length?'':'请至少选择一个可执行实例';
    if(!instance_ids.length)return null;
    return {project_id:project,plan_id:result.id,instance_ids};
  };
  $('#execute-batch').onclick=event=>busy(event.target,async()=>{
    const body=request();if(!body)return;
    if(!$('#confirm-batch').checked){fieldError($('#confirm-batch'),'请先勾选确认所选实例的执行范围');return}
    const executed=await api('/batch/deploy',{method:'POST',body:{...body,confirmed:true}});
    await refresh(false);view='jobs';render();notice(`已创建 ${executed.jobs.length} 个部署任务，请在任务与日志中查看各实例结果`);
  });
  $('#export-batch').onclick=event=>busy(event.target,async()=>{
    const body=request();if(!body)return;
    const exported=await api('/batch/export',{method:'POST',body});
    if(!current())return;
    $('#batch-export-result').innerHTML=offlineBatchResult(exported);
  });
}

function jarPlanSummary(result){
  const rows=result.jar_mappings||[], unresolved=result.jar_unresolved||[];
  if(!rows.length&&!unresolved.length)return '';
  const added=rows.filter(row=>row.status==='add').length;
  const manual=rows.filter(row=>row.status!=='add'&&(row.selection==='manual'||row.basis==='人工指定')).length;
  const automatic=rows.length-added-manual;
  return `<div class="note spaced" role="status">自动匹配 ${automatic} 项 · 新增 ${added} 项${manual?` · 人工指定 ${manual} 项`:''}。${unresolved.length?`仅 ${unresolved.length} 项需要处理；已识别的对应关系已自动选定。`:'全部对应关系已确定，请核对整份执行计划。'}</div>`;
}

function deploymentMappingList(key,rows){
  return deploymentList(key,'JAR 模块与实际替换位置',rows,{renderRows:items=>jarMappingTable({jar_mappings:items},false)||'<p class="hint">无对应项。</p>'});
}

function jarMappingTable(result,heading=true){
  const rows=result.jar_mappings||[];
  if(!rows.length)return '';
  return `${heading?'<h3 class="spaced">JAR 模块与实际替换位置</h3>':''}<div class="table-wrap"><table><thead><tr><th>处理方式 / 上传文件</th><th>模块 / 版本</th><th>旧文件</th><th>将写入的路径（相对应用根目录）</th></tr></thead><tbody>${rows.map(row=>`<tr><td><span class="tag ${row.status==='add'?'':'success'}">${row.status==='add'?'新增':row.selection==='manual'||row.basis==='人工指定'?'人工指定':'自动匹配'}</span><small>${esc(row.source)}</small><small>${esc(row.basis)}</small></td><td>新：${esc(row.identity?.module||'未取得内部模块信息')}<small>旧：${esc(row.status==='add'?'无旧文件':row.old_identity?.module||'未取得内部模块信息')}</small><small>${esc(row.status==='add'?'—':row.old_identity?.version||'未知')} → ${esc(row.identity?.version||'未知')}</small></td><td class="mono">${(row.existing||[]).map(esc).join('<br>')||'无旧文件'}</td><td class="mono">${esc(row.target)}</td></tr>`).join('')}</tbody></table></div>`;
}

async function makePlan(jarChoices={},jarTargets={}){
  if(!$('#deploy-app')?.value){fieldError($('#deploy-app'),'请选择目标应用');return}
  if(!artifact){fieldError($('#artifact-file'),'请先上传并识别物料');return}
  const body={project_id:projectId,application_id:$('#deploy-app').value,artifact_id:artifact.id,
    mode:$('input[name=mode]:checked').value,restart:$('#restart-after').checked,jar_choices:jarChoices,jar_targets:jarTargets};
  if(body.mode==='full')Object.assign(body,releasePolicies());
  const revision=++deploymentPlanRevision, panel=$('#plan-panel');
  const current=()=>revision===deploymentPlanRevision && $('#plan-panel')===panel &&
    projectId===body.project_id && $('#deploy-app')?.value===body.application_id &&
    artifact?.id===body.artifact_id && $('input[name=mode]:checked')?.value===body.mode &&
    (body.mode!=='full'||Object.entries(releasePolicies()).every(([k,v])=>body[k]===v)) &&
    $('#restart-after')?.checked===body.restart;
  // Invalidate any previous confirmation while the target is being inspected.
  plan=null;
  $('#plan-panel').innerHTML='<p role="status">正在探测应用目录、模块及版本，为本次物料自动匹配实际替换路径…</p>';
  let result;
  try{result=await api('/plan',{method:'POST',body})}
  catch(error){if(current())panel.innerHTML=`<p class="error">${esc(readableError(error))}</p>`;return}
  if(!current())return;
  plan={...body,plan_id:result.plan_id||'',result};
  const confirmedPlan=plan;
  const unresolved=result.jar_unresolved||[];
  const inventory=result.jar_inventory||[];
  const review=result.business_before?businessPlan(result):null;
  const mappingList=deploymentMappingList('single-mappings',result.jar_mappings||[]);
  const filesList=deploymentFileList('single-files',`将部署的文件（${result.files.length} 个）`,result.files);
  const backupsList=deploymentFileList('single-backups','将备份的旧文件',result.backup_files||[]);
  const choiceRows=unresolved.map((row,index)=>{
    const candidates=row.candidates?.length?inventory.filter(item=>row.candidates.includes(item.path)):inventory;
    const newPaths=row.allow_new&&row.new_name?(row.target_directories||[]).map(directory=>(directory==='.'?'':directory+'/')+row.new_name):[];
    const direct=row.allow_new&&!candidates.length&&!newPaths.length;
    return {row,index,candidates,newPaths,direct,value:body.jar_targets[row.source]?(direct?'':'new:')+body.jar_targets[row.source]:body.jar_choices[row.source]||'',error:''};
  });
  const captureChoices=rows=>rows.forEach(item=>{const field=$('#jar-choice-'+item.index);if(field)item.value=field.value});
  const choiceList=deploymentList('single-unresolved','需要处理的对应关系',choiceRows,{
    searchText:item=>[item.row.source,item.row.reason,item.row.identity?.module,item.value].join(' '),
    scopeHelp:'人工选择和输入在翻页、筛选后保留；确认时校验全部未识别项。',capture:captureChoices,
    renderRows:items=>items.map(({row,index,candidates,newPaths,direct,value,error})=>{
      if(direct)return `<div class="field spaced"><label for="jar-choice-${index}">${esc(row.source)} 新增 JAR 相对路径 <span class="required-mark">*</span></label><p class="hint">${esc(row.reason)}。未发现可用旧文件或程序目录，请填写相对应用根目录的完整目标路径。</p><input id="jar-choice-${index}" required value="${esc(value)}" placeholder="target/lib/${esc(row.new_name||'module.jar')}" aria-describedby="jar-choice-${index}-error"><div id="jar-choice-${index}-error" class="field-error" role="alert">${esc(error)}</div></div>`;
      return `<div class="field spaced"><label for="jar-choice-${index}">${esc(row.source)} ${newPaths.length?'处理位置':'对应的旧 JAR'} <span class="required-mark">*</span></label><p class="hint">${esc(row.identity?.module||'内部模块信息不明确')} · ${esc(row.reason)}</p><select id="jar-choice-${index}" required aria-describedby="jar-choice-${index}-error"><option value="">请选择对应的旧文件${newPaths.length?'或新增位置':''}</option>${candidates.map(item=>`<option value="${esc(item.path)}" ${value===item.path?'selected':''}>替换 ${esc(item.path)} · ${esc(item.identity?.module||'模块未知')} · ${esc(item.identity?.version||'版本未知')}</option>`).join('')}${newPaths.map(path=>`<option value="new:${esc(path)}" ${value==='new:'+path?'selected':''}>新增到 ${esc(path)}</option>`).join('')}</select><div id="jar-choice-${index}-error" class="field-error" role="alert">${esc(error)}</div></div>`;
    }).join('')||'<p class="hint">没有符合条件的未识别项。</p>',
    onBind:rows=>rows.forEach(item=>{const field=$('#jar-choice-'+item.index);if(field){const change=()=>{item.value=field.value;item.error='';fieldError(field,'')};field.oninput=change;field.onchange=change}})
  });
  panel.innerHTML=`<div class="path-block"><small>目标主机 / 应用</small><strong>${esc(result.host)} / ${esc(result.application)}</strong></div><div class="path-block"><small>应用部署根目录</small><code>${esc(result.target)}</code></div><div class="path-block"><small>备份目录格式 · 目标机本地时间</small><code>${esc(result.backup)}</code></div><div class="path-block"><small>模式 / 保护目录</small><strong>${body.mode==='full'?'全量':'增量'}部署</strong><small>${esc(result.protected.filter(p=>p!=='bin'||body.bin_policy!=='merge').join(' / '))}</small></div>${result.warnings.length?`<ul class="note warning spaced release-warnings">${result.warnings.map(w=>`<li>${esc(w)}</li>`).join('')}</ul>`:''}${review?review.info:body.mode==="full"?"":jarPlanSummary(result)+deploymentListHTML(mappingList)}${unresolved.length?`${deploymentListHTML(choiceList)}<div id="single-unresolved-error" class="field-error" role="alert"></div><button type="button" id="resolve-jars" class="primary spaced">确认全部未识别项并更新计划</button>`:`${deploymentListHTML(filesList)}${deploymentListHTML(backupsList)}<label class="check"><input id="confirm-plan" type="checkbox" aria-describedby="confirm-plan-error">${review?'我已核对业务版本、bin 选项及将备份移出的旧文件，确认使用完整物料':'我已核对主机、应用根目录、模块对应关系和实际替换路径'} <span class="required-mark">*</span></label><div id="confirm-plan-error" class="field-error" role="alert"></div><button id="execute-btn" class="primary">确认并部署</button>`}<p class="hint">${esc(result.note)}</p>`;
  review?.bind();
  if(result.preview_only){
    $('#execute-btn').remove();$('#confirm-plan').closest('label').remove();
    bindDeploymentList(filesList);bindDeploymentList(backupsList);return;
  }
  bindDeploymentList(mappingList);
  if(unresolved.length){
    bindDeploymentList(choiceList);
    $('#resolve-jars').onclick=e=>busy(e.target,async()=>{
      if(!current()||plan!==confirmedPlan)return;
      captureChoices(choiceList.visible);
      const selected={...body.jar_choices},targets={...body.jar_targets};let firstInvalid=null,invalidCount=0;
      choiceRows.forEach(item=>{
        const {row,direct}=item,value=item.value.trim();
        let error=!value?(direct?'请填写新增 JAR 的相对路径':'请选择要替换的旧 JAR 或可用的新增位置'):'';
        if(value&&direct&&(!value.toLowerCase().endsWith('.jar')||/[\\:\x00-\x1f]/.test(value)||value.split('/').some(part=>!part||part==='.'||part==='..')))error='请填写应用内的相对 JAR 路径，例如 target/lib/module.jar；不能使用绝对路径或 ..';
        item.error=error;const field=$('#jar-choice-'+item.index);if(field)fieldError(field,error);
        if(error){if(!firstInvalid)firstInvalid=item;invalidCount++;return}
        if(direct){targets[row.source]=value;delete selected[row.source]}
        else if(value.startsWith('new:')){targets[row.source]=value.slice(4);delete selected[row.source]}
        else {selected[row.source]=value;delete targets[row.source]}
      });
      if(firstInvalid){
        const summary=$('#single-unresolved-error');if(summary)summary.textContent=`还有 ${invalidCount} 项未完成，请处理后确认；已定位第一项。`;
        choiceList.state.query='';choiceList.state.page=Math.floor(firstInvalid.index/choiceList.state.pageSize)+1;choiceList.redraw();
        $('#jar-choice-'+firstInvalid.index)?.focus?.();return;
      }
      await makePlan(selected,targets);
    });
    return;
  }
  bindDeploymentList(filesList);bindDeploymentList(backupsList);
  $('#execute-btn').onclick=e=>busy(e.target,async()=>{
    if(!current()||plan!==confirmedPlan){fieldError($('#confirm-plan'),'计划已失效，请重新生成执行计划');return}
    if(!$('#confirm-plan').checked){fieldError($('#confirm-plan'),'请先勾选确认实际替换计划');return}
    const {result,...request}=confirmedPlan;
    const job=await api('/deploy',{method:'POST',body:{...request,confirmed:true}});
    await refresh(false);view='jobs';render();await showJob(job.id);
  });
}
