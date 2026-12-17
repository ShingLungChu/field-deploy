'use strict';

const projectReports=new Map();

function renderProjectVersions(p){
  return header('项目版本统计','汇总当前项目各应用的最新业务包清单，日志副本与源应用合并统计。',
    '<button id="version-report-refresh">刷新统计</button><button id="version-report-export" class="primary">导出项目 Excel</button>')+
    '<div id="version-report" aria-live="polite"></div>';
}

async function loadProjectVersions(p){
  const root=$('#version-report');
  if(!root||!p||view!=='versions'||p.id!==projectId)return;
  const base='/projects/'+encodeURIComponent(p.id)+'/versions';
  const refreshButton=$('#version-report-refresh'),save=$('#version-report-export');
  const request=Symbol();root.request=request;
  const active=()=>root.isConnected&&root.request===request&&p.id===projectId;
  refreshButton.disabled=save.disabled=true;
  root.setAttribute('aria-busy','true');
  if(!root.childElementCount)root.innerHTML='<p class="hint">正在汇总本地业务版本…</p>';
  refreshButton.onclick=()=>loadProjectVersions(p);
  save.onclick=()=>busy(save,async()=>download(await api(base+'/export'),p.id+'_项目版本统计.xlsx'));
  try{
    const data=await api(base);
    if(!active())return;
    drawProjectVersions(root,data);
    save.disabled=false;
  }catch(e){if(active())root.innerHTML=`<div class="note error">${esc(readableError(e))}</div>`}
  finally{if(active()){refreshButton.disabled=false;root.removeAttribute('aria-busy')}}
}

function packageStatuses(data,row){
  return row.flags.map(flag=>`<span class="tag ${flag==='multiple'||flag==='different'?'warning':flag==='consistent'?'success':flag==='unknown'?'unknown-version':''}">${esc(flag==='multiple'?'该业务包有多个版本':data.package_states[flag])}</span>`).join(' ');
}

// Link each display row to only its own files without copying the inventory.
function reportVersionRows(data,apps){
  const modules=new Map();
  for(const pkg of data.packages){
    const versions=new Map();
    modules.set(pkg.module,versions);
    for(const file of pkg.files){
      const app=apps.get(file.app_id);
      if(!versions.has(file.version))versions.set(file.version,[]);
      versions.get(file.version).push({file,app});
    }
  }
  return data.version_rows.map(row=>({...row,entries:modules.get(row.module).get(row.version)}));
}

function versionEntryText({file,app}){
  return [app.name,app.module_id,app.id,app.host,app.alias,app.server_id,file.filename,file.prefix,
          file.absolute_path,file.sha256].join(' ');
}

function showPackageDistribution(data,row){
  const version=row.version||'未识别';
  const list=deploymentList('module-instances','应用与文件明细',row.entries,{
    placeholder:'应用、机器 IP、JAR 文件名、路径或 SHA-256',
    searchText:versionEntryText,
    renderRows:items=>items.length?`<div class="version-scroll" role="region" aria-label="当前版本的应用与文件明细" tabindex="0">
      <table class="package-instances"><thead><tr><th scope="col">所属应用名称</th><th scope="col">机器IP</th><th scope="col">业务包JAR / 文件目录（绝对路径）</th><th scope="col">记录时间 / 来源</th></tr></thead><tbody>
      ${items.map(({app,file})=>`<tr><td><strong>${esc(app.name)}</strong><small>${esc(app.module_id)}</small></td>
        <td><code>${esc(app.host)}</code><small>${esc(app.alias||app.server_id)}</small></td>
        <td><code class="jar-name">${esc(file.filename)}</code><small class="mono">${esc(file.file_directory)}</small>
        <details><summary>完整路径与校验信息</summary><code>${esc(file.absolute_path)}</code><small>版本来源　${esc(file.version_source||'未识别')}</small>
        <small>SHA-256</small><code>${esc(file.sha256||'未记录')}</code></details></td>
        <td>${date(app.at)}<small>${esc(app.source)}</small></td></tr>`).join('')}
      </tbody></table></div>`:'<p class="hint">当前版本没有匹配的记录。</p>'
  });
  modal(`应用分布 · ${esc(row.module)}`,`${esc(data.name)} · ${row.app_count} 个应用实例 · ${row.host_count} 台机器 · ${row.file_count} 个文件`,
    `<section class="package-details"><div class="distribution-filter">版本号 <code class="report-version">${esc(version)}</code>${packageStatuses(data,row)}</div>
      ${deploymentListHTML(list)}</section>`,'','center');
  const form=$('#modal-form');form.onsubmit=e=>e.preventDefault();
  $('.dialog-footer [data-close]',form).textContent='关闭';
  bindDeploymentList(list);
}

function projectPackagesTable(data,rows){
  const more=(count,unit)=>count>1?`<small>共 ${count} ${unit}</small>`:'';
  return `<div class="table-wrap package-grid" role="region" aria-label="业务包版本列表" tabindex="0">
    <table class="version-report-table package-versions"><thead><tr>
      ${['项目','业务包编号','业务包jar','版本号','所属应用名称','机器IP','记录时间','文件目录（绝对路径）','操作'].map(label=>`<th scope="col">${label}</th>`).join('')}
    </tr></thead><tbody>${rows.map(({summary:r,entry:{app,file}},i)=>`<tr>
      <td title="${esc(data.project_id)}">${esc(data.name)}</td>
      <td><strong class="mono">${esc(r.module)}</strong></td>
      <td><code>${esc(file.filename)}</code>${more(r.filename_count,'个文件名')}</td>
      <td><code class="report-version${r.version?'':' unknown-version'}">${esc(r.version||'未识别')}</code>${r.flags.includes('different')?'<small class="version-conflict">同版本内容不同</small>':''}</td>
      <td>${esc(app.name)}${more(r.app_count,'个实例')}</td>
      <td><code>${esc(app.host)}</code>${more(r.host_count,'台')}</td>
      <td class="report-time">${date(app.at)}</td>
      <td><code>${esc(file.file_directory)}</code>${more(r.directory_count,'个目录')}</td>
      <td><button type="button" data-package-details="${i}" aria-label="查看应用分布 · ${esc(r.module)} · ${esc(r.version||'未识别')}">查看应用分布</button></td>
    </tr>`).join('')}</tbody></table></div>`;
}

function projectCoverageTable(data,rows){
  return `<div class="table-wrap"><table class="version-report-table"><thead><tr><th>应用 / 标识</th><th>主机 / 部署目录</th><th>清单状态</th><th>业务包</th><th>记录时间 / 来源</th><th>操作</th></tr></thead>
    <tbody>${rows.map(a=>`<tr><td><strong>${esc(a.name)}</strong><small>${esc(a.module_id)}</small></td>
      <td>${esc(a.alias||a.server_id)} · ${esc(a.host)}<small class="mono">${esc(a.directory)}</small></td>
      <td><span class="tag ${a.state==='ready'?'success':a.state==='stale'?'warning':''}">${esc(data.application_states[a.state])}</span></td>
      <td>${['ready','empty'].includes(a.state)?`${a.modules} 个模块<small>${a.files} 个文件${a.unknown?' · '+a.unknown+' 个版本未识别':''}</small>`:'—'}</td>
      <td>${date(a.at)}<small>${esc(a.source)}</small></td><td><button type="button" data-application-inventory="${esc(a.id)}">查看清单</button></td></tr>`).join('')}</tbody></table></div>`;
}

function drawProjectVersions(root,data){
  const c=data.counts,apps=new Map(data.applications.map(a=>[a.id,a]));
  const versions=reportVersionRows(data,apps);
  const versionCounts=Object.fromEntries(Object.keys(data.package_states).map(key=>[key,versions.filter(r=>r.flags.includes(key)).length]));
  if(!projectReports.has(data.project_id))projectReports.set(data.project_id,{tab:'packages',page:1,pageSize:10,query:'',status:'',app:''});
  const model=projectReports.get(data.project_id);
  if(model.app&&!apps.has(model.app))model.app='';
  const metric=(name,value,comment,tab,status='')=>`<button type="button" class="version-metric" data-metric="${tab}" data-state="${status}">
      <span>${name}</span><strong>${value}</strong><small>${comment}</small></button>`;
  root.innerHTML=`<div class="version-metrics">
    ${metric('已统计应用',`${c.covered}<em> / ${c.apps}</em>`,`未探测 ${c.missing} 个 · 前缀已变 ${c.stale} 个`,'applications')}
    ${metric('业务包总数',c.modules,`${versions.length} 条版本记录 · ${c.files} 个 JAR`,'packages')}
    ${metric('存在多个版本',c.multiple,'按业务包编号统计','packages','multiple')}
    ${metric('同版本内容不同',c.different,'同一版本存在多种 SHA-256','packages','different')}
    ${metric('版本未识别',c.unknown,'至少有一个文件缺少版本','packages','unknown')}
  </div>
  <section class="card project-report-card"><div class="report-tabs">
    <div class="view-tabs" role="tablist" aria-label="版本统计视图"><button type="button" role="tab" data-report-tab="packages">业务包版本 · ${versions.length}</button>
      <button type="button" role="tab" data-report-tab="applications">应用覆盖 · ${c.apps}</button></div>
    <small>汇总于 ${date(data.generated_at)}</small></div>
    <div class="report-controls"></div><div class="report-content"></div>
    <p class="hint report-note">未探测或前缀规则已变的应用不计入版本分布。日志副本与源应用合并统计。</p>
  </section>`;
  const controls=$('.report-controls',root),content=$('.report-content',root);
  const byApp=new Map();
  for(const pkg of data.packages)for(const row of pkg.files){
    if(!byApp.has(row.app_id))byApp.set(row.app_id,new Set());
    byApp.get(row.app_id).add(pkg.module);
  }
  const appText=a=>[a.name,a.id,a.module_id,a.host,a.alias,a.directory].join(' ');
  const isPackages=()=>model.tab==='packages';
  function redraw(){
    const packages=isPackages(),query=model.query;
    const rows=packages?versions.flatMap(summary=>{
      if(model.status&&!summary.flags.includes(model.status))return [];
      const groupMatch=matchesText([data.name,data.project_id,summary.module,summary.version||'未识别'].join(' '),query);
      // All displayed fields must come from the same matching observation.
      const entry=summary.entries.find(e=>(!model.app||e.app.id===model.app)&&(groupMatch||matchesText(versionEntryText(e),query)));
      return entry?[{summary,entry}]:[];
    }):data.applications.filter(a=>(!model.status||a.state===model.status)&&matchesText(appText(a)+' '+[...(byApp.get(a.id)||[])].join(' '),query));
    const page=paginateRows(rows,model,APP_PAGE_SIZES);model.page=page.page;
    const empty=!data.applications.length?'项目尚未登记应用，请先维护应用元数据。':
      (packages&&!data.packages.length?'暂无可统计的业务包。请在应用覆盖中查看清单或重新探测。':'没有符合条件的记录。');
    content.innerHTML=(page.total?(packages?projectPackagesTable(data,page.items):projectCoverageTable(data,page.items)):
      `<div class="empty small"><p>${empty}</p><button type="button" data-empty-action>${data.applications.length?'查看全部应用':'前往应用元数据'}</button></div>`)+listPager('project-versions',page);
    bindListPager(content,'project-versions',next=>{Object.assign(model,next);redraw()});
    $$('[data-package-details]',content).forEach(button=>button.onclick=()=>showPackageDistribution(data,page.items[button.dataset.packageDetails].summary));
    $$('[data-application-inventory]',content).forEach(button=>button.onclick=()=>showBusiness(button.dataset.applicationInventory));
    const emptyButton=$('[data-empty-action]',content);
    if(emptyButton)emptyButton.onclick=()=>{if(data.applications.length)select('applications');else{view='apps';render()}};
  }
  function filters(){
    const packages=isPackages(),labels=packages?data.package_states:data.application_states;
    $$('[data-report-tab]',root).forEach(tab=>{const active=tab.dataset.reportTab===model.tab;tab.setAttribute('aria-selected',String(active));tab.tabIndex=active?0:-1});
    controls.innerHTML=`<form class="list-filters" novalidate><div class="field"><label for="report-query">关键词</label>
      <input type="search" id="report-query" name="query" value="${esc(model.query)}" placeholder="${packages?'编号、JAR、版本、应用、IP 或绝对路径':'应用、业务包、服务器或路径'}"></div>
      <div class="field"><label for="report-state">${packages?'核对结果':'清单状态'}</label><select id="report-state" name="status"><option value="">全部</option>
        ${Object.entries(labels).map(([key,label])=>`<option value="${key}" ${model.status===key?'selected':''}>${esc(label)} · ${packages?versionCounts[key]:c[key]}</option>`).join('')}</select></div>
      ${packages?`<div class="field"><label for="report-app">关联应用</label><select id="report-app" name="app"><option value="">全部应用</option>
        ${data.applications.map(a=>`<option value="${esc(a.id)}" ${model.app===a.id?'selected':''}>${esc(a.name)} · ${esc(a.host)} · ${esc(a.directory)}</option>`).join('')}</select></div>`:''}
      <div class="actions"><button type="submit">筛选</button><button type="button" id="report-reset">重置</button></div></form>
      ${packages?`<p class="hint">每个业务包的每个版本占一行，显示${model.app||model.query?'符合筛选条件的':''}最新记录。点击“查看应用分布”可核对该版本在项目中的全部文件位置。</p>`:''}`;
    const form=$('form',controls);
    form.onsubmit=e=>{e.preventDefault();Object.assign(model,Object.fromEntries(new FormData(form)),{page:1});filters();redraw()};
    $('#report-reset',form).onclick=()=>select(model.tab);
  }
  function select(tab,status=''){
    Object.assign(model,{tab,status,query:'',app:'',page:1});filters();redraw();
  }
  $$('[data-metric]',root).forEach(button=>button.onclick=()=>select(button.dataset.metric,button.dataset.state));
  bindWorkspaceTabs(root,'[data-report-tab]',b=>select(b.dataset.reportTab));
  filters();redraw();
}
