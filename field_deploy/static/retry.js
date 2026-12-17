'use strict';

const retryLabels={backup:'重新备份并替换',replace:'复用备份重试替换',restart:'仅重启并监测'};

function retrySummary(job){
  const info=job.retry_options;
  const source=job.retry_of?`<div class="retry-origin"><span>${esc(retryLabels[job.retry_stage])} · 来源任务</span><button type="button" data-job="${esc(job.retry_of)}" class="quiet mono">${esc(job.retry_of)}</button></div>`:'';
  if(!info)return source;
  if(!info.stages.length)return source+`<p class="hint">${esc(info.reason)}</p>`;
  const note=job.action==='restart'?'使用当前应用的启动和监测配置。':info.installed?'文件已替换。仅重启时无需物料或备份。':info.backup?'已有备份，替换前会逐项复核。':'可复用目标机上的原物料。';
  return source+`<div class="retry-box"><span>${note}</span><button type="button" data-retry-job="${esc(job.id)}">重试任务</button></div>`;
}

function bindRetryButtons(root){
  for(const button of $$('[data-retry-job]',root)){
    button.onclick=()=>busy(button,async()=>{
      const id=button.dataset.retryJob,projectAtOpen=projectId;
      const job=await api('/jobs/'+encodeURIComponent(id));
      if(!button.isConnected||projectAtOpen!==projectId||button.closest('dialog:not([open])'))return;
      if(!job.retry_options?.stages?.length)throw Error(job.retry_options?.reason||'此任务暂时无法重试，请刷新任务记录。');
      openRetry(job);
    });
  }
}

function openRetry(job){
  if($('#retry-dialog'))return;
  const info=job.retry_options,dialog=document.createElement('dialog');
  const name=state.projects.find(p=>p.id===job.project_id)?.name||job.project_id;
  const artifact=job.artifact_filename||state.artifacts?.find(a=>a.id===job.artifact_id)?.filename||job.artifact_id;
  const descriptions={
    backup:'复用原物料，为当前文件新建备份，校验后执行替换。原备份保留。',
    replace:'复核原备份和目标文件后按原路径替换，跳过上传和新建备份。',
    restart:'使用当前启动配置执行 restart.sh 并检查启动结果，跳过上传、备份和替换。'
  };
  dialog.id='retry-dialog';dialog.className='app-modal';dialog.setAttribute('aria-labelledby','retry-title');
  dialog.innerHTML=`<div class="dialog-head"><div><h2 id="retry-title">重试任务</h2><p>来源任务　${esc(job.id)}</p></div><button type="button" data-dismiss aria-label="关闭">×</button></div>
    <div class="retry-body">
      <div class="connection"><strong>${esc(name)} / ${esc(job.application_name||job.application_id)}</strong>
      <p>${job.execution==='local'?'本机执行':'SSH'} · ${esc(job.target)}</p>
      ${job.action==='deploy'?`<code>${job.mode==='full'?'全量':'增量'} · ${esc(artifact)}</code>`:''}</div>
      <fieldset><legend>选择重试阶段 <span class="required-mark">*</span></legend>
        ${info.stages.map(key=>`<label class="retry-option">
          <input name="retry-stage" type="radio" value="${key}" ${key===info.recommended?'checked':''}>
          <span><strong>${retryLabels[key]}</strong>${key===info.recommended?'<em>推荐</em>':''}<small>${descriptions[key]}</small></span></label>`).join('')}
      </fieldset>
      <div id="retry-backup" class="hint" hidden>原备份　<code>${esc(info.backup)}</code></div>
      <label class="check" id="retry-restart-row"><input type="checkbox" id="retry-restart" ${job.restart?'checked':''}>替换完成后重启并监测</label>
      <p class="hint">仅执行当前应用，生成独立任务记录。${job.failure_kind==='timeout'?'上次检查超时，请先核对进程和应用日志，避免重复重启。':''}</p>
      <div class="error" role="alert"></div>
    </div>
    <div class="dialog-footer"><button type="button" data-dismiss autofocus>取消</button><button type="button" class="primary" id="submit-retry"></button></div>`;
  document.body.append(dialog);
  const submit=$('#submit-retry',dialog),stage=()=>$('[name=retry-stage]:checked',dialog).value;
  const after=$('#retry-restart',dialog);
  function update(){
    $('#retry-restart-row',dialog).hidden=stage()==='restart';
    $('#retry-backup',dialog).hidden=stage()!=='replace';
    submit.textContent=stage()==='restart'?'确认重启':after.checked?'确认替换并重启':'确认替换';
    $('.error',dialog).textContent='';
  }
  dialog.onchange=update;update();
  dialog.onclose=()=>dialog.remove();
  dialog.oncancel=e=>{if(submit.disabled)e.preventDefault()};
  for(const button of $$('[data-dismiss]',dialog))button.onclick=()=>dialog.close();
  submit.onclick=async()=>{
    const body={stage:stage(),confirmed:true};
    if(body.stage!=='restart')body.restart=after.checked;
    const controls=$$('button,input',dialog);
    controls.forEach(b=>b.disabled=true);
    submit.textContent='正在创建任务…';
    let child;
    try{
      child=await api('/jobs/'+encodeURIComponent(job.id)+'/retry',{method:'POST',body});
    }catch(e){
      controls.forEach(b=>b.disabled=false);
      update();$('.error',dialog).textContent=readableError(e);
      return;
    }
    dialog.close();
    try{
      if(view==='jobs')refreshHistory();
      await showJob(child.id);
    }catch(e){notice('已创建任务 '+child.id+'，请刷新任务记录查看。',true)}
  };
  dialog.showModal();
}
