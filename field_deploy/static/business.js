'use strict';

function businessTable(rows,editable=false){
  if(!rows.length)return '<p class="hint">没有符合条件的业务 JAR。</p>';
  return `<div class="version-scroll"><table class="version-table ${editable?'version-editable':''}"><thead><tr><th>业务模块 / 位置</th><th>版本</th><th>识别依据</th>${editable?'<th>操作</th>':''}</tr></thead><tbody>
    ${rows.map((row,i)=>`<tr><td><strong>${esc(row.module||row.filename)}</strong><small class="mono">${esc(row.path)}</small>
      ${row.sha256?`<details><summary>SHA-256</summary><code>${esc(row.sha256)}</code></details>`:''}</td>
      <td><span class="tag ${row.version?'success':'warning'}">${esc(row.version||'未识别')}</span></td>
      <td>${esc(row.version_source||'未识别')}<small>前缀 ${esc(row.prefix)}</small></td>
      ${editable?`<td><button type="button" class="version-remove" data-remove-jar="${i}" aria-label="删除记录 ${esc(row.path)}">删除</button></td>`:''}</tr>`).join('')}
    </tbody></table></div>`;
}

function businessList(key,title,rows){
  return deploymentList(key,title,rows,{placeholder:'模块、版本、前缀或路径',renderRows:businessTable});
}

function confirmVersionRemoval(p,a,row,submit){
  const dialog=document.createElement('dialog');
  dialog.className='app-modal jar-removal';
  dialog.setAttribute('aria-labelledby','remove-jar-title');
  dialog.innerHTML=`<div class="dialog-head"><div><h2 id="remove-jar-title">删除业务包记录</h2>
    <p>仅从本地清单和项目统计中移除，保留服务器上的 JAR 和历史记录。</p></div>
    <button type="button" aria-label="关闭" data-dismiss>×</button></div>
    <div class="jar-remove-body"><div class="connection"><strong>${esc(row.module)} · ${esc(row.version||'未识别')}</strong>
      <p>${esc(p.name)} / ${esc(a.name)} · ${esc(p.servers.find(s=>s.id===a.server_id)?.host)}</p>
      <code>${esc(a.directory+'/'+row.path)}</code></div>
      <p class="hint">${a.source_app_id?'此日志副本与源应用共用清单。':''}部署保护规则保持不变。如果现场文件仍存在，下次探测会再次收录。</p>
      <div class="error" role="alert"></div></div>
    <div class="dialog-footer"><button type="button" data-dismiss autofocus>取消</button>
    <button type="button" class="remove-confirm primary">确认删除</button></div>`;
  document.body.append(dialog);
  dialog.onclose=()=>dialog.remove();
  const confirm=$('.remove-confirm',dialog);
  for(const button of $$('[data-dismiss]',dialog))button.onclick=()=>dialog.close();
  dialog.oncancel=event=>{if(confirm.disabled)event.preventDefault()};
  confirm.onclick=async()=>{
    for(const button of $$('button',dialog))button.disabled=true;
    try{await submit();dialog.close()}
    catch(e){
      $('.error',dialog).textContent=readableError(e);
      for(const button of $$('button',dialog))button.disabled=false;
    }
  };
  dialog.showModal();
}

function showBusiness(id){
  const p=project(),a=p.applications.find(item=>item.id===id);
  if(!a)return;
  modal('业务包版本信息表',esc(a.name)+' · '+esc(a.module_id),'<div id="version-records"></div>','');
  $('#modal-form .dialog-footer [data-close]').textContent='关闭';
  bindVersions($('#version-records'),p,a);
}

function bindVersions(root,p,a){
  const base='/projects/'+encodeURIComponent(p.id)+'/applications/'+encodeURIComponent(a.id)+'/versions';
  const host=p.servers.find(s=>s.id===a.server_id);
  root.innerHTML=`<div class="version-head"><div><strong>${esc(host?.alias||host?.host)}</strong><small class="mono">${esc(host?.host)} · ${esc(a.directory)}</small></div>
    <div class="actions"><button type="button" id="version-scan" class="primary">重新探测</button><button type="button" id="version-export" disabled>导出 Excel</button></div></div>
    <div class="version-controls"></div><div class="field-error" role="alert"></div><div class="version-result"></div>`;
  const scan=$('#version-scan',root),save=$('#version-export',root),error=$('.field-error',root),controls=$('.version-controls',root),result=$('.version-result',root);
  let current=null;
  async function load(snapshot='',rescan=false,priorState=null){
    result.inert=true;
    scan.disabled=save.disabled=true;error.textContent='';
    const old=$('select',controls);
    if(old)old.disabled=true;
    scan.textContent=rescan?'探测中…':'读取中…';
    try{
      const data=await api(base+(rescan?'/scan':snapshot?'?snapshot='+snapshot:''),rescan?{method:'POST'}:{});
      if(!root.isConnected||p.id!==projectId)return;
      current=data.current;
      if(!current){
        controls.innerHTML='';result.innerHTML='<p class="note">当前应用和前缀规则下暂无记录。可重新探测，或通过一键加载、全量部署计划采集。</p>';return;
      }
      controls.innerHTML=`<label for="version-history">清单记录 · ${data.snapshots.length} 次</label><select id="version-history">${data.snapshots.map(s=>`<option value="${s.id}" ${current.id===s.id?'selected':''}>${date(s.at)} · ${esc(s.source)} · ${s.count} 个业务包${s.job_id?' · '+esc(s.job_id.slice(0,8)):''}</option>`).join('')}</select>`;
      $('select',controls).onchange=e=>load(e.target.value);
      const list=businessList('application-versions','业务版本明细',data.rows);
      const editable=current.id===data.snapshots[0].id;
      if(priorState)Object.assign(list.state,priorState);
      if(editable){
        const snapshot=current.id;
        list.renderRows=rows=>businessTable(rows,true);
        list.onBind=rows=>{
          for(const button of $$('[data-remove-jar]',result)){
            const row=rows[Number(button.dataset.removeJar)];
            button.onclick=()=>confirmVersionRemoval(p,a,row,async()=>{
              await api(base,{method:'DELETE',body:{confirmed:true,snapshot,path:row.path}});
              await load('',false,list.state);
              if(view==='versions'&&projectId===p.id)loadProjectVersions(p);
            });
          }
        };
      }
      const message=editable?(current.source==='手动删除'?'本地清单已修改，服务器文件及原始探测记录保留。':'删除仅影响当前清单和统计，服务器文件保留。'):'历史记录只读。选择最新清单可删除记录。';
      result.innerHTML=`<p class="hint version-annotation">${message}</p>`+(current.same_rules?'':`<p class="note warning">此记录使用旧前缀规则。请重新探测获取最新版本。<br>采集时的前缀　${esc(data.captured_prefixes.join('、'))}</p>`)+deploymentListHTML(list);
      bindDeploymentList(list);
      if(rescan&&view==='versions')loadProjectVersions(p);
    }catch(e){error.textContent=readableError(e);if(old&&current)old.value=current.id}
    finally{result.inert=false;scan.disabled=false;scan.textContent='重新探测';save.disabled=!current;if(old)old.disabled=false}
  }
  scan.onclick=()=>load('',true);
  save.onclick=()=>busy(save,async()=>{
    const snapshot=current.id;
    download(await api(base+'/export?snapshot='+snapshot),p.id+'_'+a.id+'_业务包版本_'+snapshot+'.xlsx');
  });
  load();
}

function editBusinessPrefixes(){
  const p=project(),defaults=state.business_defaults,extra=[...(p.business_extra_prefixes||[])];
  modal('业务包前缀','公共前缀对所有项目生效，扩展项仅用于当前项目。按 JAR 文件名或包内模块标识的开头匹配，忽略大小写。',
    `<section class="prefix-section"><h3>公共前缀 · ${defaults.length} 项 <small>只读</small></h3>
      <div id="public-prefixes" class="prefix-tags">${defaults.map(t=>`<code>${esc(t)}</code>`).join('')}</div></section>
      <section class="prefix-section"><h3>项目扩展 · ${esc(p.name)}</h3>
      <div class="prefix-entry"><div class="field"><label for="extra-prefix">新增前缀 <span class="prefix-required">*</span></label>
      <input id="extra-prefix" maxlength="80" placeholder="例如 site-" autocomplete="off" aria-describedby="extra-prefix-error">
      <div class="field-error" id="extra-prefix-error" role="alert"></div></div><button type="button" id="prefix-add">添加</button></div>
      <div class="prefix-tags" id="extra-prefixes"></div></section>
      <p class="note">保存后请重新探测应用。全量部署会按最新前缀重新识别，原计划需要重新生成。</p>`,'保存扩展');
  const input=$('#extra-prefix'),box=$('#extra-prefixes'),err=$('#extra-prefix-error');
  function renderTags(){
    box.innerHTML=extra.map((t,i)=>`<button type="button" data-drop-prefix="${i}" aria-label="移除 ${esc(t)}">${esc(t)}　×</button>`).join('')||'<span class="hint">尚未添加项目扩展</span>';
    $$('[data-drop-prefix]',box).forEach(b=>b.onclick=()=>{extra.splice(Number(b.dataset.dropPrefix),1);renderTags()});
  }
  function add(){
    const text=input.value.trim().toLowerCase();
    err.textContent=!text?'请输入业务包前缀':!/^[a-z0-9][a-z0-9_.-]{0,79}$/.test(text)?'请以字母或数字开头，仅支持字母、数字、点、短横线和下划线':
      [...defaults,...extra].includes(text)?'该前缀已经存在':extra.length+defaults.length>=100?'公共和扩展前缀合计最多 100 项':'';
    if(err.textContent){input.focus();return false}
    extra.push(text);input.value='';renderTags();return true;
  }
  input.oninput=()=>err.textContent='';
  input.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();add()}};
  $('#prefix-add').onclick=add;
  renderTags();
  formSubmit(async()=>{
    if(input.value.trim()&&!add())return;
    await api('/projects/'+encodeURIComponent(p.id)+'/business-prefixes',{method:'PUT',body:{prefixes:extra}});
    $('#dialog').close();await refresh();notice('已保存项目业务包前缀');
  });
}

function fullPolicyControls(row={},suffix=''){
  const offline=!!suffix;
  return `<div class="release-options" ${offline?'':'id="release-options"'} ${row.mode==='full'&&row.action==='deploy'?'':'hidden'}>
    <label>业务 JAR <span class="required-mark">*</span><select required name="business_policy${suffix}" aria-label="业务 JAR">
      <option value="keep">保留现场业务包</option><option value="replace" ${row.business_policy==='replace'?'selected':''}>替换业务包</option></select></label>
    <label>bin 目录 <span class="required-mark">*</span><select required name="bin_policy${suffix}" aria-label="bin 目录">
      <option value="keep">保留现场 bin</option><option value="merge" ${row.bin_policy==='merge'?'selected':''}>使用新版并回填</option></select></label>
    <small>config 始终保留。非业务 JAR 备份后以新版为准。${offline?'':'新版 bin 覆盖同名文件，现场独有文件保留，boot.conf 回填 9 项参数。'}</small>
    </div>`;
}

function releasePolicies(){
  return {business_policy:$('[name=business_policy]').value,bin_policy:$('[name=bin_policy]').value};
}

function businessPlan(result){
  const keep=result.business_policy==='keep';
  const lists=[businessList('business-before',keep?'保留的现场业务包':'替换前的现场业务包',result.business_before),
    businessList('business-new',keep?'跳过的新版业务包':'将安装的新版业务包',result.business_incoming),
    deploymentFileList('business-removed','备份后移出的旧文件',result.removed_files)];
  const counts=lists.map(l=>`<details><summary>${esc(l.title)} <b>${l.rows.length}</b></summary>${deploymentListHTML(l)}</details>`).join('');
  const info=`<div class="release-review"><h3>${keep?'保留现场业务包':'替换业务包'} · ${result.bin_policy==='keep'?'保留现场 bin':'新版 bin 并回填'} · 保留 config</h3>
    <p class="hint">非业务 JAR　现场 ${result.dependency_before} 个 → 发布后 ${result.dependency_incoming} 个</p>
    ${counts}${result.boot_merge?'<p class="hint">bin/boot.conf 单独回填并校验。需要改动时，先备份原文件。</p>':''}</div>`;
  return {info,bind:()=>lists.forEach(bindDeploymentList)};
}
