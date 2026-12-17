// Opt-in browser sandbox: node tests/browser_ui_v07.mjs
// Uses isolated headless Edge, loopback fixture APIs, and generated data only.
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import http from 'node:http';
import {spawn} from 'node:child_process';

const root=process.cwd(),out=path.join(root,'.work','ui-v07-browser');
await fs.mkdir(out,{recursive:true});
const reports=[],requests=[],pageErrors=[],connections=[];
const modules=[{id:'ptms-service',name:'支付结算',enabled:true},{id:'gtcp-service',name:'公共参数',enabled:true},{id:'ctms-service',name:'资金调度',enabled:false}];
const project={id:'sandbox',name:'界面验收沙盒',backup_root:'/data/backups',staging_root:'/tmp/field-deploy',module_dictionary:modules,
  servers:Array.from({length:125},(_,i)=>({id:'srv-'+i,alias:i===0?'UAT · 支付节点':`应用节点 ${i+1}`,host:`192.0.2.${i+1}`,port:22,username:'deploy',password:'',host_key:i===0?'':'SHA256:'+'a'.repeat(43)})),
  applications:modules.map((m,i)=>({id:'app-'+i,name:m.name,module_id:m.id,server_id:'srv-'+i,directory:'/data/'+m.id,log_path:'/data/'+m.id+'/logs/'+m.id+'.log',version:'2.0.5',port:8080+i,additional_ports:[],restart_args:[],timeout_seconds:180,log_encoding:'utf-8',success_patterns:['启动成功'],protected_dirs:['bin','config','logs'],nacos:{enabled:false},source_app_id:'',jar_directory:'',jar_target:'',java_home:'',login_shell:true}))};
const jobs=Array.from({length:125},(_,i)=>({id:'job-'+i,project_id:project.id,application_id:'app-0',application_name:'支付结算',module_id:'ptms-service',server_id:'srv-0',directory:'/data/ptms-service',created_at:'2026-12-02T02:00:00Z',updated_at:'2026-12-02T02:03:00Z',action:'deploy',status:i===0?'failed':'succeeded',stage:i===0?'process':'complete',has_application_log:i%2===0,result:{},events:[]}));
const errors=Array.from({length:125},(_,i)=>({error_id:'ERR-SANDBOX-'+i,project_id:'sandbox',application_id:'app-0',code:'FD-TIMEOUT-001',title:'启动监测超时',stage:'process',stage_name:'进程与端口',at:'2026-12-02T02:03:00Z'}));
const detail={...jobs[0],failure_kind:'timeout',error:'进程与端口检查超时（阶段上限 180 秒）',remote_staging:'/tmp/field-deploy/sandbox/job-0',events:[{at:'2026-12-02T02:03:00Z',stage:'process',message:'等待应用进程与端口',elapsed_seconds:180.2,timeout_seconds:180,attempts:61,failed:true}],application_log:{filename:'ptms-service.log',local_path:'sandbox/logs/job-0/ptms-service.log',source_path:'/data/ptms-service/logs/ptms-service.log',sampled:false},diagnostic:{code:'FD-TIMEOUT-001',title:'启动监测超时',impact:'当前阶段超时；请查看应用日志。',suggestions:['检查应用日志中的启动异常','核对启动关键字与监听端口'],error_id:'ERR-SANDBOX-0',local_path:'sandbox/error-logs/ERR-SANDBOX-0.log'}};
const clone=x=>JSON.parse(JSON.stringify(x));
function page(rows,query){const size=Number(query.get('page_size')||20),pages=Math.max(1,Math.ceil(rows.length/size)),current=Math.min(pages,Math.max(1,Number(query.get('page')||1)));return {items:rows.slice((current-1)*size,current*size),total:rows.length,page:current,pages,page_size:size}}
const server=http.createServer(async(req,res)=>{
  try{
    const url=new URL(req.url,'http://127.0.0.1'),parts=[];for await(const chunk of req)parts.push(chunk);
    const raw=Buffer.concat(parts).toString(),body=raw?JSON.parse(raw):null;
    if(!url.pathname.startsWith('/api/')){
      const file=url.pathname==='/'?'index.html':url.pathname.replace(/^\/static\//,'');
      if(file.includes('..')||file.includes('/')||file.includes('\\')){res.writeHead(404).end();return}
      const content=await fs.readFile(path.join(root,'field_deploy','static',file));
      res.setHeader('Content-Type',file.endsWith('.css')?'text/css':file.endsWith('.js')?'text/javascript':'text/html; charset=utf-8');res.end(content);return;
    }
    requests.push({method:req.method,path:url.pathname,query:url.search});
    res.setHeader('Content-Type','application/json; charset=utf-8');
    let result;
    if(url.pathname==='/api/state')result={initialized:true,unlocked:true,projects:[project],credentials:{sandbox:Object.fromEntries(project.servers.map(s=>[s.id,true]))},jobs:jobs.slice(0,8),artifacts:[],stats:{jobs:{active:0}}};
    else if(url.pathname==='/api/connection-test'){connections.push({res,body});return}
    else if(url.pathname==='/api/jobs'){let rows=jobs;if(url.searchParams.get('has_log')==='yes')rows=rows.filter(j=>j.has_application_log);if(url.searchParams.get('q'))rows=rows.filter(j=>JSON.stringify(j).includes(url.searchParams.get('q')));if(url.searchParams.get('status'))rows=rows.filter(j=>j.status===url.searchParams.get('status'));result=page(rows,url.searchParams)}
    else if(/^\/api\/jobs\/job-\d+$/.test(url.pathname))result={...detail,id:url.pathname.split('/').at(-1)};
    else if(url.pathname==='/api/errors')result=page(errors,url.searchParams);
    else if(url.pathname==='/api/projects/sandbox/modules/initialize'){
      result={added:[],skipped:[],conflicts:[]};for(const m of body){const old=project.module_dictionary.find(x=>x.id===m.id);if(old){result[old.name===m.name?'skipped':'conflicts'].push(m.id)}else{project.module_dictionary.push(m);result.added.push(m.id)}}
    }else if(/^\/api\/projects\/sandbox\/servers\//.test(url.pathname)&&req.method==='PUT'){
      const index=project.servers.findIndex(s=>s.id===body.id);project.servers[index<0?project.servers.length:index]={...body,password:''};result=project;
    }else if(/^\/api\/projects\/sandbox\/modules\//.test(url.pathname)&&req.method==='PUT'){
      const i=project.module_dictionary.findIndex(m=>m.id===body.entry.id);project.module_dictionary[i<0?project.module_dictionary.length:i]=body.entry;result=project;
    }else if(/^\/api\/projects\/sandbox\/applications\//.test(url.pathname)&&req.method==='PUT'){
      const i=project.applications.findIndex(a=>a.id===body.id);project.applications[i<0?project.applications.length:i]=body;result=project;
    }else throw Error('Unexpected sandbox request: '+req.method+' '+url.pathname);
    res.end(JSON.stringify(result));
  }catch(e){res.statusCode=500;res.end(JSON.stringify({detail:e.message}));pageErrors.push(e.message)}
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const uiPort=server.address().port,profile=await fs.mkdtemp(path.join(out,'edge-profile-'));
const edge=spawn(process.env.EDGE_PATH||'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',['--headless=new','--disable-gpu','--disable-background-networking','--disable-component-update','--no-first-run','--no-default-browser-check','--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],{windowsHide:true,stdio:'ignore'});
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function until(fn,label){for(let i=0;i<150;i++){try{if(await fn())return}catch{}await delay(50)}throw Error('Timed out: '+label)}
let socket,call;
try{
  let port;await until(async()=>{const text=await fs.readFile(path.join(profile,'DevToolsActivePort'),'utf8');port=Number(text.split('\n')[0]);return port},'headless Edge startup');
  const targets=await(await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  socket=new WebSocket(targets.find(t=>t.type==='page').webSocketDebuggerUrl);
  await new Promise((resolve,reject)=>{socket.onopen=resolve;socket.onerror=reject});
  let seq=0;const pending=new Map();
  socket.onmessage=event=>{const msg=JSON.parse(event.data);if(msg.id){const p=pending.get(msg.id);pending.delete(msg.id);msg.error?p.reject(Error(JSON.stringify(msg.error))):p.resolve(msg.result)}else if(msg.method==='Runtime.exceptionThrown')pageErrors.push(msg.params.exceptionDetails.exception?.description||msg.params.exceptionDetails.text)};
  call=(method,params={})=>new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});socket.send(JSON.stringify({id,method,params}))});
  const evaluate=async expression=>{const result=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true,userGesture:true,replMode:true});if(result.exceptionDetails)throw Error(result.exceptionDetails.exception?.description||result.exceptionDetails.text);return result.result.value};
  const click=selector=>evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const visible=selector=>evaluate(`!!document.querySelector(${JSON.stringify(selector)})?.getClientRects().length`);
  const wait=expression=>until(()=>evaluate(expression),expression);
  async function screenshot(name,width=1440,height=1000){await call('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});await delay(100);const result=await call('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});await fs.writeFile(path.join(out,name+'.png'),Buffer.from(result.data,'base64'))}
  await call('Runtime.enable');await call('Page.enable');await call('Emulation.setTimezoneOverride',{timezoneId:'Asia/Shanghai'});await call('Emulation.setDeviceMetricsOverride',{width:1440,height:1000,deviceScaleFactor:1,mobile:false});
  await call('Page.navigate',{url:`http://127.0.0.1:${uiPort}/#token=sandbox-only`});
  await wait("document.querySelector('#servers-list-result')&&document.querySelector('#gate').hidden");
  await evaluate(`window.testFill=(name,value)=>{const input=document.querySelector('#modal-form').elements[name];input.value=value;input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new Event('change',{bubbles:true}))}`);

  // T1: six ordered primary entries; auxiliary destinations remain reachable.
  assert.deepEqual(await evaluate("[...document.querySelectorAll('nav [data-view]')].map(b=>b.dataset.view)"),['servers','apps','versions','deploy','jobs','dictionary']);
  assert.equal(await evaluate('view'),'servers');
  await click('.workspace-tools [data-view="offline"]');assert.ok(await visible('#offline-form'));
  await click('.workspace-tools [data-view="overview"]');assert.match(await evaluate("document.querySelector('h1').textContent"),/项目总览/);
  await click('nav [data-view="servers"]');
  assert.equal(await evaluate("document.querySelectorAll('#servers-list-result tbody tr').length"),20);
  await screenshot('01-servers');
  reports.push('T1 PASS: ordered navigation, default page, auxiliary pages, 125-row pagination');

  // T2: no-save-on-invalid, retained credentials, fresh fingerprint, stale responses.
  await click('[data-action="new-server"]');await click('#modal-form button[type="submit"]');
  assert.equal(await evaluate("document.querySelector('#f-host').getAttribute('aria-invalid')"),'true');
  assert.match(await evaluate("document.querySelector('#f-host-error').textContent"),/请填写/);
  assert.equal(requests.filter(r=>r.method==='PUT').length,0);await click('[data-close]');
  await click('[data-server="srv-0"]');assert.equal(await evaluate("document.querySelector('#f-password').value"),'');
  assert.equal(await evaluate("document.querySelector('#f-host_key').required"),false);
  await click('#test-connection');await until(()=>connections.length===1,'first connection request');
  await evaluate("testFill('host','192.0.2.200')");connections.shift().res.end(JSON.stringify({fingerprint:'SHA256:'+'b'.repeat(43),message:'沙盒连接成功'}));await delay(80);
  assert.equal(await evaluate("document.querySelector('#f-host_key').value"),'');
  await click('#test-connection');await until(()=>connections.length===1,'second connection request');
  connections.shift().res.end(JSON.stringify({fingerprint:'SHA256:'+'c'.repeat(43),message:'SSH 与 SFTP 测试成功（沙盒）'}));
  await wait("document.querySelector('#f-host_key').value.startsWith('SHA256:')");
  assert.equal(await evaluate("document.querySelector('#f-host_key').value"),'SHA256:'+'c'.repeat(43));
  assert.match(await evaluate("document.querySelector('#connection-result').textContent"),/尚未保存/);
  await screenshot('02-server-editor');
  await click('#test-connection');await until(()=>connections.length===1,'closing connection request');
  await click('[data-close]');await click('[data-server="srv-1"]');
  connections.shift().res.end(JSON.stringify({fingerprint:'SHA256:'+'d'.repeat(43),message:'stale'}));await delay(80);
  assert.equal(await evaluate("document.querySelector('#f-host_key').value"),'SHA256:'+'a'.repeat(43));
  assert.equal(await evaluate("document.querySelector('#f-host_key').readOnly"),true);await click('[data-close]');
  await click('[data-server="srv-1"]');await evaluate("testFill('password','temporary-sandbox-edit')");await click('#test-connection');
  await until(()=>connections.length===1,'unsaved credentials request');connections.shift().res.end(JSON.stringify({fingerprint:'SHA256:'+'a'.repeat(43),message:'沙盒新密码验证成功'}));
  await wait("document.querySelector('#connection-result').textContent.includes('尚未保存')");
  assert.equal(await evaluate("connectionCheck(project(),project().servers[1])"),null);
  await click('#modal-form button[type="submit"]');await wait("!document.querySelector('#dialog').open");
  assert.equal(await evaluate("connectionCheck(project(),project().servers[1]).status"),'success');
  reports.push('T2 PASS: inline required errors, no empty save, secret not echoed, optional/pinned fingerprint, changed/closed-form response guards');

  // T3: dropdown dictionary, log rules, advanced validation, Nacos and copy.
  await click('nav [data-view="apps"]');await click('[data-action="new-app"]');
  assert.ok(!(await evaluate("[...document.querySelector('#f-module_id').options].map(o=>o.value)")).includes('ctms-service'));
  await evaluate("testFill('module_id','ptms-service');testFill('server_id','srv-0');testFill('directory','/data/new-service')");
  assert.equal(await evaluate("document.querySelector('#f-log_path').value"),'/data/new-service/logs/ptms-service.log');
  await evaluate("testFill('log_path','/var/log/custom.log');testFill('directory','/data/changed')");
  assert.equal(await evaluate("document.querySelector('#f-log_path').value"),'/var/log/custom.log');
  await click('#reset-log');assert.equal(await evaluate("document.querySelector('#f-log_path').value"),'/data/changed/logs/ptms-service.log');
  await evaluate("testFill('port','1.5');document.querySelector('#modal-form').requestSubmit()");
  assert.equal(await evaluate("document.querySelector('#f-port').closest('details').open"),true);
  assert.match(await evaluate("document.querySelector('#f-port-error').textContent"),/整数/);
  await click('[data-close]');await click('[data-app="app-2"]');
  assert.equal(await evaluate("document.querySelector('#f-module_id').value"),'ctms-service');await click('[data-close]');
  await click('[data-copy-app="app-0"]');assert.match(await evaluate("document.querySelector('.dialog-head h2').textContent"),/复制/);
  await screenshot('03-application-editor');await click('[data-close]');
  reports.push('T3 PASS: enabled dropdowns, existing disabled reference, automatic/custom logs, advanced inline integer validation, copy editor');

  // T4: compact scope, per-host editor, cross-page state; no deploy is executed.
  await click('nav [data-view="deploy"]');
  assert.equal(await evaluate("document.querySelectorAll('.batch-target').length"),20);
  assert.equal(await evaluate("document.querySelector('#batch-roots-0').closest('details').open"),false);
  await click('.target-editor summary');await evaluate("const f=document.querySelector('#batch-roots-0');f.value='/data/ptms\\n/opt/apps';f.dispatchEvent(new Event('input'))");
  await click('#deployment-targets [data-list-page="2"]');await click('#deployment-targets [data-list-page="1"]');
  assert.equal(await evaluate("document.querySelector('#batch-roots-0').value"),'/data/ptms\n/opt/apps');
  await evaluate("const f=document.querySelector('#batch-roots-0');f.value='relative';f.dispatchEvent(new Event('input'))");await click('#plan-btn');
  assert.equal(await evaluate("document.querySelector('#batch-roots-0').closest('details').open"),true);
  assert.match(await evaluate("document.querySelector('#batch-roots-0-error').textContent"),/绝对目录/);
  await evaluate("const f=document.querySelector('#batch-roots-0');f.value='/data/ptms';f.dispatchEvent(new Event('input'));f.closest('details').open=false");
  await screenshot('04-deployment');
  assert.equal(requests.filter(r=>r.path.includes('/deploy')||r.path.includes('/batch/plan')).length,0);
  reports.push('T4 PASS: full-width material/hosts, folded roots, cross-page roots, invalid roots reveal/focus; no deployment requests');

  // T5: independent history tabs, >100 records, no focus loss on refresh.
  await click('nav [data-view="jobs"]');await wait("document.querySelector('#jobs-history-result tbody')");
  await click('#jobs-history-result [data-list-page="2"]');await wait("listState('jobs').page===2&&!historyRequests.get('sandbox\\u0000jobs')?.pending");
  await click('[data-history-tab="logs"]');await wait("document.querySelector('#logs-history-result tbody')");
  assert.ok(requests.some(r=>r.path==='/api/jobs'&&r.query.includes('has_log=yes')));
  await evaluate("document.querySelector('#logs-filter-q').value='job-0';document.querySelector('#logs-filters').requestSubmit()");
  await wait("document.querySelector('#logs-history-result').textContent.includes('共 1 条')");
  assert.equal(await visible('#logs-history-result [data-list-pager]'),false);
  await click('[data-history-tab="jobs"]');assert.equal(await evaluate("listState('jobs').page"),2);
  await wait("document.querySelector('#jobs-history-result [data-list-jump]')");
  await evaluate("document.querySelector('#jobs-history-result [data-list-jump]').value='7';document.querySelector('#jobs-history-result [data-list-jump-submit]').click()");
  await wait("document.querySelector('#jobs-history-result').textContent.includes('共 125 条 · 第 7 / 7 页')");
  await evaluate("document.querySelector('#jobs-filter-q').value='未提交关键词';document.querySelector('#jobs-filter-q').focus();window.filterNode=document.activeElement;await refreshHistory(true)");
  assert.equal(await evaluate("document.activeElement===window.filterNode&&document.activeElement.value==='未提交关键词'"),true);
  await screenshot('05-history');
  await evaluate("await showJob('job-0')");await click('[data-job-tab="logs"]');
  assert.ok(await visible('#job-body [data-log="job-0"]'));
  await evaluate("document.querySelector('#job-body [data-log=\"job-0\"]').focus();window.logNode=document.activeElement;updateJobView(document.querySelector('#job-body'),await api('/jobs/job-0'))");
  assert.equal(await evaluate("document.activeElement===window.logNode"),true);
  assert.equal(await evaluate("jobTabs.get('job-0')"),'logs');
  await click('[data-job-tab="execution"]');assert.match(await evaluate("document.querySelector('#job-execution-pane').textContent"),/阶段上限 180 秒/);
  await screenshot('06-job-detail');
  await evaluate("document.querySelector('[data-job-tab=\"execution\"]').focus()");
  await call('Input.dispatchKeyEvent',{type:'keyDown',key:'ArrowRight',code:'ArrowRight'});await call('Input.dispatchKeyEvent',{type:'keyUp',key:'ArrowRight',code:'ArrowRight'});
  assert.equal(await evaluate("document.activeElement.dataset.jobTab"),'logs');
  await click('[data-job-tab="diagnostic"]');assert.ok(await visible('#job-body [data-error="ERR-SANDBOX-0"]'));await click('[data-close]');
  reports.push('T5 PASS: independent history filters/pages, 125 records reachable, collected-log query, single-page pager, focus-preserving refresh, timeout timing, three detail tabs and arrow navigation');

  // T6: initialize preview, merge without overwrite, maintenance/edit, keyboard.
  await click('nav [data-view="dictionary"]');await click('[data-dictionary-view="initialize"]');
  await evaluate("document.querySelector('#dictionary-source').value='templates';document.querySelector('#dictionary-source').dispatchEvent(new Event('change'))");
  assert.match(await evaluate("document.querySelector('#dictionary-initialize-pane').textContent"),/可新增 1/);
  assert.equal(await evaluate("document.querySelector('#dictionary-initialize').disabled"),false);
  await screenshot('07-dictionary-initialize');await click('#dictionary-initialize');
  await wait("document.querySelector('#dictionary-maintenance-pane').textContent.includes('账户管理')");
  assert.equal(project.module_dictionary.find(m=>m.id==='ctms-service').enabled,false);
  await click('[data-module="aims-service"]');assert.equal(await evaluate("document.querySelector('#f-id').readOnly"),true);await click('[data-close]');
  reports.push('T6 PASS: initialization candidates, duplicates skipped, merged template, disabled status retained, readonly identifier, maintenance accessible');

  // Responsive geometry on the actual browser engine, not a DOM stub.
  for(const width of [1440,1024,700]){
    await call('Emulation.setDeviceMetricsOverride',{width,height:1000,deviceScaleFactor:1,mobile:false});
    for(const v of ['servers','apps','deploy','jobs','dictionary']){
      await click(`nav [data-view="${v}"]`);
      const geometry=await evaluate("({client:document.documentElement.clientWidth,scroll:document.documentElement.scrollWidth,content:document.querySelector('#content').getBoundingClientRect().width})");
      assert.ok(geometry.scroll<=geometry.client+1,`${v} overflows at ${width}: ${JSON.stringify(geometry)}`);
    }
  }
  await screenshot('08-narrow-dictionary',700,1000);
  assert.deepEqual(pageErrors.filter(e=>!e.includes('favicon.ico')),[]);
  reports.push('Layout PASS: five pages at 1440/1024/700px; no document-level horizontal overflow or JavaScript exceptions');
  await fs.writeFile(path.join(out,'results.json'),JSON.stringify({reports,requests,pageErrors},null,2));
  console.log(reports.join('\n'));console.log('Screenshots: '+out);
}finally{
  for(const pending of connections)pending.res.end(JSON.stringify({message:'sandbox closed',fingerprint:''}));
  if(call&&socket?.readyState===WebSocket.OPEN){try{await call('Browser.close')}catch{}}
  socket?.close();edge.kill();server.close();server.closeAllConnections();
}
