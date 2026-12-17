// Verify the actual UI functions with fake data; no browser, server or sockets.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
let dialog, submit, request;
const fixture = {id:'site',applications:[{id:'gtcp',log_path:'/data/apps/gtcp/logs/gtcp.log'}]};
const context = {
  project:()=>fixture,
  esc:v=>String(v??'').replaceAll('<','&lt;'),
  field:(name,label,value,type,extra)=>`<input name="${name}" value="${value}" ${extra||''}>`,
  modal:(title,description,body)=>{dialog={title,description,body}},
  formSubmit:fn=>submit=fn,
  dataForm:f=>f,
  runOperation:(...args)=>{request=args}
};
vm.createContext(context);
vm.runInContext(fs.readFileSync('field_deploy/static/forms.js','utf8'),context);
const source = fs.readFileSync('field_deploy/static/app.js','utf8');
vm.runInContext(source.match(/async function openLog\([^\n]+/)[0],context);

(async()=>{
  context.collectLogsDialog('gtcp');
  assert.match(dialog.body, /name="source_directory" value="\/data\/apps\/gtcp\/logs"[^>]*required/);
  assert.match(dialog.body, /name="filename" value="gtcp.log"[^>]*readonly/);
  await submit({source_directory:'/var/log',output_directory:'D:\\chosen',filename:'ignored-change.log'});
  assert.equal(request[0],'logs');
  assert.equal(request[3].source_directory,'/var/log');
  assert.equal(request[3].output_directory,'D:\\chosen');
  assert.equal(request[3].filename,undefined);
  assert.equal(fixture.applications[0].log_path,'/data/apps/gtcp/logs/gtcp.log');

  const meta={filename:'gtcp.log',local_path:'D:\\logs\\task\\gtcp.log',source_path:'/var/log/gtcp.log'};
  const card=context.applicationLogCard({id:'task',status:'failed',application_log:meta});
  assert.match(card,/打开应用日志/);assert.match(card,/下载原名日志/);
  assert.match(context.applicationLogCard({collecting_failure_log:true}),/任务已失败/);
  assert.match(context.applicationLogCard({status:'failed',application_id:'gtcp',application_log_error:'不可读'}),/选择目录重新采集/);

  let savedName,opened,pre;
  context.api=async path=>path.endsWith('/log')?new Blob(['<script>application content</script>']):{application_log:meta};
  context.download=(blob,name)=>{savedName=name};
  context.TextDecoder=TextDecoder;
  context.window={open:()=>opened={opener:'parent',document:{createElement:()=>pre={style:{}},body:{replaceChildren:()=>{}}},close:()=>{}}};
  await context.openLog('task',true);
  assert.equal(savedName,'gtcp.log');
  await context.openLog('task',false);
  assert.equal(opened.document.title,'应用日志 · gtcp.log');
  assert.equal(pre.textContent,'<script>application content</script>');
  assert.equal(pre.innerHTML,undefined);
  assert.equal(opened.opener,null);
  console.log('PASS: editable log directories, immutable filename, original-name download, failed-task application log, pending capture feedback, text-safe viewer');
})().catch(error=>{console.error(error);process.exitCode=1});
