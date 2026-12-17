import json
from pathlib import Path

import pytest

from field_deploy.diagnostics import classify, console_summary, list_reports, record_error, redact, redact_data, report_path
from field_deploy.engine import Engine
from field_deploy.models import Application, Project, Server
from field_deploy.store import Store


@pytest.mark.parametrize('stage,code', [
    ('connect','FD-SSH-001'), ('backup','FD-BACKUP-001'), ('install','FD-DEPLOY-002'),
    ('restart','FD-START-001'), ('process','FD-START-002'), ('log','FD-START-003'),
    ('nacos','FD-NACOS-001'), ('collect','FD-LOG-001'), ('download','FD-LOG-002'),
    ('rollback','FD-RESTORE-001'), ('api','FD-INTERNAL-001'),
])
def test_stage_specific_codes_and_actionable_advice(stage,code):
    actual,title,cause,steps=classify(stage, RuntimeError('injected failure'))
    assert actual==code and title and cause and len(steps)>=3


def test_human_report_has_location_context_and_timeline(tmp_path):
    try:
        raise RuntimeError('无法读取启动日志')
    except RuntimeError as exc:
        job=dict(id='job-id',action='deploy',project_id='site',application_id='app',target='192.0.2.10:22:/data/apps/app',remote_staging='/tmp/field-deploy/site/app/job-id',events=[dict(stage='backup_verified',message='备份校验通过',at='2026-11-25T10:00:00+00:00',backup='/data/backups/site/app/backup-id'),dict(stage='install',message='替换文件',at='2026-11-25T10:00:01+00:00')])
        report=record_error(tmp_path,exc,stage='log',job=job)
    text=Path(report['local_path']).read_text(encoding='utf-8')
    for expected in ['FD-START-003','失败阶段','发生时间','job-id','192.0.2.10','/data/backups/site/app/backup-id','restart-output.log','日志完整路径','事件时间线','RuntimeError','test_human_report_has_location_context_and_timeline']:
        assert expected in text
    assert '不要直接重复部署' in report['impact']
    assert report_path(tmp_path,report['error_id']).read_text(encoding='utf-8')==text
    assert list_reports(tmp_path)[0]['error_id']==report['error_id']
    assert report['error_id'] in console_summary(report)


def test_known_and_unknown_credentials_redacted_without_breaking_json(tmp_path):
    secret='A"quoted\\password with spaces'
    value={'message':f'failed because {secret}', 'detail': 'password="unknown value with spaces" accessToken=unknown-token Authorization: Bearer private-bearer'}
    result=redact_data(value,[secret])
    assert secret not in str(result)
    assert all(x not in str(result) for x in ['unknown value','unknown-token','private-bearer'])
    report=record_error(tmp_path,RuntimeError(value['message']+' '+value['detail']),secrets=[secret])
    text=Path(report['local_path']).read_text(encoding='utf-8')
    data=json.loads(Path(report['local_path']).with_suffix('.json').read_text(encoding='utf-8'))
    assert secret not in text and 'unknown value' not in text
    assert data['error_id']==report['error_id']


def test_restore_and_pre_mutation_impact_are_distinct(tmp_path):
    before=record_error(tmp_path,OSError('备份失败'),stage='backup',job={'events':[{'stage':'backup','message':'开始备份'}]})
    restored=record_error(tmp_path,OSError('install failed'),stage='install',job={'events':[{'stage':'install','message':'替换文件'},{'stage':'install','message':'已恢复','restored':True}]})
    assert '尚未进入' in before['impact']
    assert '文件恢复并通过校验' in restored['impact']


def test_logging_failure_does_not_mask_original_error(tmp_path,monkeypatch):
    def fail(*args,**kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(Path,'write_text',fail)
    report=record_error(tmp_path,TimeoutError('original failure'),stage='process')
    assert report['code']=='FD-TIMEOUT-001'
    assert report['original_error']=='original failure'
    assert report['local_path']=='' and '无法写入磁盘' in report['log_write_error']


def test_ssh_auth_and_key_errors_have_distinct_help():
    assert classify('connect',RuntimeError('Authentication failed.'))[0]=='FD-SSH-002'
    assert classify('connect',ValueError('SSH 主机指纹不一致'))[0]=='FD-SSH-003'


def test_engine_records_failure_and_redacts_remote_events(tmp_path):
    password='NotForLogs_123"\\'
    s=Store(tmp_path/'data')
    s.unlock('temporary-test-master-passphrase')
    s.save_project(Project(id='site',name='测试',servers=[Server(id='server',host='192.0.2.10',username='test',password=password,host_key='SHA256:'+'a'*43)],applications=[Application(id='app',name='app',server_id='server',directory='/data/apps/app',log_path='/data/apps/app/logs/app.log')]))
    class FakeRemote:
        def __init__(self,server): pass
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def mkdir(self,path): pass
        def upload(self,*args): pass
        def run_worker(self,worker,action,spec,callback):
            callback(dict(stage='collect',message='remote error '+password,technical_detail='stack '+password,failed=True,at='2026-11-25T10:00:00+00:00'))
            raise RuntimeError('failed '+password)
    e=Engine(s,FakeRemote)
    job=e.create_job('logs','site','app',restart=False)
    failed=e.run(job['id'])
    assert failed['status']=='failed' and failed['diagnostic']['code']=='FD-LOG-001'
    assert password not in str(failed)
    assert password not in Path(failed['diagnostic']['local_path']).read_text(encoding='utf-8')
    assert password.encode() not in s.path.read_bytes()


def test_report_lookup_rejects_traversal(tmp_path):
    with pytest.raises(ValueError):
        report_path(tmp_path,'../../secret')


def test_poll_reports_last_observed_evidence_without_waiting(monkeypatch):
    from field_deploy import remote_agent as worker
    clock=iter([0,2])
    captured=[]
    monkeypatch.setattr(worker.time,'monotonic',lambda:next(clock))
    monkeypatch.setattr(worker,'emit',lambda stage,message,**details:captured.append(details))
    def check(): return False
    check.evidence={'进程关键字':'demo','匹配PID':[],'端口及监听PID':{'8080':['456']}}
    with pytest.raises(TimeoutError):
        worker.poll('process',check,1,'检查进程端口')
    assert captured[-1]['evidence']['端口及监听PID']=={'8080':['456']}


def test_nacos_error_evidence_does_not_expose_token(monkeypatch):
    from field_deploy import remote_agent as worker
    from urllib.error import HTTPError
    class Denied:
        def open(self,url,**kwargs):
            raise HTTPError(url,401,'Unauthorized',{},None)
    monkeypatch.setattr(worker.urllib.request,'build_opener',lambda *args:Denied())
    evidence={}
    assert not worker.registration_ok({'url':'http://nacos:8848/nacos','service':'demo','access_token':'secret-token'},'192.0.2.1',8080,evidence)
    assert evidence['HTTP状态']==401 and evidence['最近异常类型']=='HTTPError'
    assert 'secret-token' not in str(evidence)


def test_api_diagnostics_without_network_or_event_loop(tmp_path):
    from types import SimpleNamespace
    from field_deploy.api import create_app
    from fastapi.exceptions import RequestValidationError
    app=create_app(tmp_path/'api','sandbox-session')
    request=SimpleNamespace(method='POST',url=SimpleNamespace(path='/api/unlock'))
    def resolve_no_await(coroutine):
        # Exception handlers are synchronous work inside async handlers; driving
        # this coroutine needs neither sockets nor a running event loop.
        try:
            coroutine.send(None)
        except StopIteration as done:
            return done.value
        raise AssertionError('handler unexpectedly awaited IO')
    failure=resolve_no_await(app.exception_handlers[ValueError](request,ValueError('主口令错误或加密数据已损坏')))
    body=json.loads(failure.body)
    assert failure.status_code==400 and body['diagnostic']['code']=='FD-INPUT-001'
    invalid=RequestValidationError([{'loc':('body','password'),'msg':'Field required','type':'missing','input':'never-log-this-secret'}])
    failure=resolve_no_await(app.exception_handlers[RequestValidationError](request,invalid))
    body=json.loads(failure.body)
    assert failure.status_code==422 and 'never-log-this-secret' not in str(body)
    assert 'never-log-this-secret' not in Path(body['diagnostic']['local_path']).read_text(encoding='utf-8')
    unexpected=resolve_no_await(app.exception_handlers[Exception](request,RuntimeError('unexpected internal error')))
    assert unexpected.status_code==500 and json.loads(unexpected.body)['diagnostic']['code']=='FD-INTERNAL-001'
