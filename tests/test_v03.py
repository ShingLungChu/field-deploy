"""v0.3 regression scenarios; all hosts/processes are sandbox fixtures."""
import json
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from field_deploy.api import create_app
from field_deploy.engine import Engine
from field_deploy.models import Application, Project, Server
from field_deploy.store import Store, native_path
from field_deploy import remote_agent as worker
from field_deploy.transport import RemoteExecutionError
from field_deploy.diagnostics import classify


@pytest.fixture
def project():
    return Project(id="site", name="沙盒", servers=[Server(id="srv", host="192.0.2.10", username="deploy", password="sandbox-only", host_key="SHA256:"+"a"*43)],
        applications=[Application(id=name, name=name, server_id="srv", directory="/data/apps/"+name) for name in ("gtcp", "ptms")])


@pytest.fixture
def store(tmp_path, project):
    store=Store(tmp_path / "data")
    store.unlock("sandbox-master-passphrase")
    store.save_project(project)
    return store


def endpoint(app, path):
    return next(route.endpoint for route in app.routes if getattr(route,"path",None)==path)


def test_running_gtcp_allows_saving_ptms_through_store(store):
    Engine(store).create_job("restart", "site", "gtcp", restart=False)
    data=store.project("site")
    data["applications"][1]["version"]="ptms-edited"
    store.save_project(Project.model_validate(data))
    assert store.project("site")["applications"][1]["version"]=="ptms-edited"


def test_running_gtcp_allows_saving_ptms_through_api(tmp_path,project):
    app=create_app(tmp_path/"api", "sandbox-session")
    app.state.store.unlock("sandbox-master-passphrase")
    app.state.store.save_project(project)
    app.state.engine.create_job("restart","site","gtcp",restart=False)
    data=app.state.store.project("site")
    data["applications"][1]["log_path"]="/data/apps/ptms/logs/other.log"
    endpoint(app,"/api/projects/{project_id}")("site",Project.model_validate(data))
    assert app.state.store.project("site")["applications"][1]["log_path"].endswith("other.log")


def test_nohup_java_permission_error_is_reported_without_monitor_timeout(tmp_path,monkeypatch):
    directory=tmp_path/"app"
    (directory/"bin").mkdir(parents=True)
    (directory/"bin/restart.sh").write_text("# fixture only")
    stage=tmp_path/"stage";stage.mkdir()
    class FakeProcess:
        def __init__(self,command,**kwargs):
            kwargs["stdout"].write("nohup: 无法运行命令 'java': 权限不够\n".encode())
            kwargs["stdout"].flush()
        def wait(self,**kwargs): return 0
    monkeypatch.setattr(worker.subprocess,"Popen",FakeProcess)
    monkeypatch.setattr(worker,"monitor",lambda *args:pytest.fail("明确的 Java 权限错误不应等到启动监测超时"))
    with pytest.raises(RuntimeError,match="Java.*权限"):
        worker.restart_and_monitor({"directory":str(directory),"log_path":str(directory/"app.log")},"192.0.2.10",stage)


@pytest.mark.parametrize("change", ["application", "server", "password", "backup", "staging", "dictionary", "delete"])
def test_running_target_and_shared_dependencies_stay_protected(store, change):
    Engine(store).create_job("restart","site","gtcp",restart=False)
    data=store.project("site")
    if change=="application": data["applications"][0]["version"]="changed"
    if change=="server": data["servers"][0]["host"]="192.0.2.20"
    if change=="password": data["servers"][0]["password"]="new-secret"
    if change=="backup": data["backup_root"]="/data/new-backup"
    if change=="staging": data["staging_root"]="/tmp/new-stage"
    if change=="dictionary": data["module_dictionary"][0]["name"]="新名称"
    if change=="delete": data["applications"]=data["applications"][1:]
    with pytest.raises(ValueError,match="gtcp.*运行"):
        store.save_project(Project.model_validate(data))


def test_noop_save_with_plain_or_blank_secrets_during_job(store):
    Engine(store).create_job("restart","site","gtcp",restart=False)
    store.save_project(Project.model_validate(store.project("site")))
    store.save_project(Project.model_validate(store.project("site",True)))


def test_application_endpoint_merges_latest_other_application(tmp_path,project):
    app=create_app(tmp_path/"api","sandbox")
    store=app.state.store;store.unlock("sandbox-master-passphrase");store.save_project(project)
    old_form=Application.model_validate(store.project("site")["applications"][1])
    newer=store.project("site");newer["applications"][0]["version"]="newer-gtcp"
    store.save_project(Project.model_validate(newer))
    Engine(store).create_job("restart","site","gtcp",restart=False)
    old_form.version="edited-ptms"
    endpoint(app,"/api/projects/{project_id}/applications/{application_id}")("site","ptms",old_form)
    by_id={a["id"]:a for a in store.project("site")["applications"]}
    assert by_id["gtcp"]["version"]=="newer-gtcp"
    assert by_id["ptms"]["version"]=="edited-ptms"


def test_restart_uses_login_shell_and_quoted_java_home(tmp_path):
    script=tmp_path/"app/bin/restart.sh";script.parent.mkdir(parents=True);script.write_text("nohup java -jar app.jar &")
    app={"java_home":"/opt/jdk with spaces","restart_args":["-l","y"]}
    command=worker.restart_command(app,script)
    assert command[:2]==["bash","-lc"]
    assert command[-5:]==[str(script.parent),"/opt/jdk with spaces","1","-l","y"]
    assert "java -version" in command[2] and '"$java_bin" -version' in command[2]
    assert worker.restart_command({**app,"login_shell":False},script)[1]=="-c"


@pytest.fixture
def jar_deployment(tmp_path):
    tmp_path = native_path(tmp_path)
    app=tmp_path/"apps/gtcp";stage=tmp_path/"staging/site/gtcp/job";backup=tmp_path/"backups"
    for path in [app/"lib",app/"config",app/"bin",stage]:path.mkdir(parents=True)
    old={"lib/gtcp-application-2.4.0-SNAPSHOT.jar":"old app","lib/gtcp-base-entity-2.4.0-SNAPSHOT.jar":"old base", "lib/gtcp-common-2.4.0-SNAPSHOT.jar":"untouched module","lib/gson-2.8.6.jar":"third party","config/site.yml":"protected"}
    for name,value in old.items():(app/name).write_text(value)
    package=stage/"patch.zip"
    with zipfile.ZipFile(package,"w") as archive:
        archive.writestr("lib/gtcp-application-2.5.0-SNAPSHOT.jar","new app")
        archive.writestr("lib/gtcp-base-entity-2.5.0-SNAPSHOT.jar","new base")
        archive.writestr("config/site.yml","do not overwrite")
    spec=dict(action="deploy",app={"id":"gtcp","name":"gtcp","directory":str(app),"protected_dirs":["bin","config","logs"],"jar_match_mode":"module","jar_target":"ignored.jar"},project_id="site",host="192.0.2.1",backup_root=str(backup),staging_root=str(tmp_path/"staging"),staging=str(stage),job_id="job",mode="incremental",restart=False,filename=package.name,sha256=worker.digest(package))
    metadata=worker.inspect_package(package)
    spec["jar_resolution"]=worker.inspect_jar_locations({**spec,"files":[f["path"] for f in metadata["files"] if f["path"].split('/')[0] not in spec["app"]["protected_dirs"]],"jar_identities":metadata["jar_identities"]})
    return app,spec,old


def test_multiple_jars_backup_replace_versions_preserve_dependencies(jar_deployment):
    app,spec,old=jar_deployment
    result=worker.deploy(spec)
    backup=Path(result["backup"])
    manifest=json.loads((backup/"manifest.json").read_text(encoding="utf-8"))
    expected={"lib/gtcp-application-2.4.0-SNAPSHOT.jar","lib/gtcp-base-entity-2.4.0-SNAPSHOT.jar"}
    assert set(result["removed_files"])==expected
    assert {x["path"] for x in manifest["files"]}==expected
    assert set(manifest["removed_files"])==expected
    for name in expected:
        assert (backup/"files"/name).read_text()==old[name]
        assert not (app/name).exists()
    assert (app/"lib/gtcp-application-2.5.0-SNAPSHOT.jar").read_text()=="new app"
    for name in set(old)-expected:assert (app/name).read_text()==old[name]
    assert not (app/"ignored.jar").exists()


def test_multi_jar_install_failure_restores_old_versions(jar_deployment,monkeypatch):
    app,spec,old=jar_deployment
    def fail(source,target,files):
        (target/"lib/gtcp-application-2.5.0-SNAPSHOT.jar").write_text("partial")
        raise OSError("sandbox failure")
    monkeypatch.setattr(worker,"install_files",fail)
    with pytest.raises(OSError):worker.deploy(spec)
    assert not (app/"lib/gtcp-application-2.5.0-SNAPSHOT.jar").exists()
    for name,value in old.items():assert (app/name).read_text()==value


def test_jar_matching_stays_in_directory_and_rejects_competing_versions():
    incoming=["lib/gtcp-base-2.5.0-SNAPSHOT.jar"]
    existing=["lib/gtcp-base-2.4.0-SNAPSHOT.jar","lib/gtcp-base-2.4.0-sources.jar","other/gtcp-base-2.4.0-SNAPSHOT.jar","lib/gson-2.8.6.jar"]
    assert worker.incremental_selection(incoming,existing,"module")==([existing[0]],[existing[0]])
    assert worker.incremental_selection(incoming,existing,"exact")==([],[])
    with pytest.raises(ValueError,match="多个 JAR 版本"):
        worker.incremental_selection(incoming+[existing[0]],existing,"module")


def make_remote(log_file, fail=False, capture_fail=False):
    class Remote:
        calls=[]
        def __init__(self,server):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def mkdir(self,path):pass
        def upload(self,*args):pass
        def download(self,source,target):shutil.copyfile(source,target)
        def run_worker(self,path,action,spec,callback):
            self.calls.append((action,spec))
            if fail and action!="logs":
                callback(dict(stage="log",message="读取启动日志超时",error_type="TimeoutError",failed=True,at="2026-11-26T07:00:00Z"))
                raise RemoteExecutionError("读取启动日志超时",error_type="TimeoutError")
            if capture_fail:raise PermissionError("应用日志不可读")
            return dict(remote_path=str(log_file),sha256=worker.digest(log_file),sampled=False,collected_at="2026-11-26T07:00:01Z")
    return Remote


def test_log_directory_override_preserves_original_name_and_metadata(store,tmp_path):
    source=tmp_path/"fixture.log";source.write_bytes(b"application log")
    remote=make_remote(source)
    engine=Engine(store,remote)
    job=engine.create_job("logs","site","gtcp",restart=False,log_options={"source_directory":"/data/alternate-logs","output_directory":str(tmp_path/"chosen output")})
    result=engine.run(job["id"])
    assert result["status"]=="succeeded"
    assert remote.calls[0][1]["app"]["log_path"]=="/data/alternate-logs/gtcp.log"
    output=Path(result["result"]["local_path"])
    assert output.name=="gtcp.log" and output.parent.name==job["id"] and output.read_bytes()==b"application log"
    assert output.parent.parent.name=="chosen output"
    assert store.project("site")["applications"][0]["log_path"]=="/data/apps/gtcp/logs/gtcp.log"


@pytest.mark.parametrize("capture_fail",[False,True])
def test_timeout_retains_failure_stage_and_captures_application_not_tool_log(store,tmp_path,capture_fail):
    source=tmp_path/"fixture.log";source.write_text("business failure details",encoding="utf-8")
    engine=Engine(store,make_remote(source,fail=True,capture_fail=capture_fail))
    job=engine.create_job("restart","site","gtcp",restart=False)
    result=engine.run(job["id"])
    assert result["status"]=="failed" and result["stage"]=="log" and result["failure_kind"]=="timeout"
    assert result["diagnostic"]["code"]=="FD-TIMEOUT-001"
    report=Path(result["diagnostic"]["local_path"]).read_text(encoding="utf-8")
    assert "超时" in report and "Traceback" not in report
    if capture_fail:
        assert "不可读" in result["application_log_error"] and "application_log" not in result
    else:
        path=Path(result["application_log"]["local_path"])
        assert path.name=="gtcp.log" and path.read_text(encoding="utf-8")=="business failure details"
        assert "错误诊断报告" not in path.read_text(encoding="utf-8")


def test_failed_job_application_log_download_from_custom_output(tmp_path,project):
    app=create_app(tmp_path/"api","sandbox")
    store=app.state.store;store.unlock("sandbox-master-passphrase");store.save_project(project)
    source=tmp_path/"fixture.log";source.write_text("the application log")
    engine=Engine(store,make_remote(source,fail=True))
    job=engine.create_job("restart","site","gtcp",restart=False,log_options={"output_directory":str(tmp_path/"chosen")})
    engine.run(job["id"])
    response=endpoint(app,"/api/jobs/{job_id}/log")(job["id"])
    assert response.filename=="gtcp.log"
    assert Path(response.path).read_text()=="the application log"


def test_java_and_timeout_have_direct_diagnostic_codes():
    assert classify("restart",RuntimeError("Java 无法执行：权限不足"))[0]=="FD-JAVA-001"
    assert classify("nacos",RemoteExecutionError("check expired",error_type="TimeoutError"))[0]=="FD-TIMEOUT-001"


def test_excel_roundtrip_preserves_new_deployment_settings(project):
    from field_deploy.excel import export_workbook, import_workbook
    project.applications[0].jar_match_mode = "module"
    project.applications[0].java_home = "/opt/jdk-17"
    project.applications[0].login_shell = False
    restored, warnings = import_workbook(export_workbook(project), project.id, project.name)
    assert not warnings
    app = restored.applications[0]
    assert (app.jar_match_mode, app.java_home, app.login_shell) == ("module", "/opt/jdk-17", False)


@pytest.mark.parametrize("directory", ["/var/log", "/tmp", "/"])
def test_readonly_log_source_allows_system_log_directories(directory):
    from field_deploy.models import LogOptions
    assert LogOptions(source_directory=directory).source_directory == directory


def test_timeout_is_reported_before_attempting_log_collection(store, tmp_path):
    source = tmp_path / "fixture.log"
    source.write_text("application details")
    base = make_remote(source, fail=True)
    class Remote(base):
        def run_worker(self, path, action, spec, callback):
            if action == "logs":
                pending = store.job(spec["job_id"])
                assert pending["failure_kind"] == "timeout"
                assert pending["collecting_failure_log"] is True
                assert Path(pending["diagnostic"]["local_path"]).is_file()
                assert "超时" in pending["error"]
            return super().run_worker(path, action, spec, callback)
    engine = Engine(store, Remote)
    job = engine.create_job("restart", "site", "gtcp", restart=False)
    result = engine.run(job["id"])
    assert result["status"] == "failed"
    assert result["application_log"]["filename"] == "gtcp.log"
    assert not result["collecting_failure_log"]


def test_timeout_report_omits_trace_by_default(tmp_path):
    from field_deploy.diagnostics import record_error
    try:
        raise TimeoutError("启动等待超时")
    except TimeoutError as exc:
        report = record_error(tmp_path, exc, stage="log")
    assert "Traceback" not in Path(report["local_path"]).read_text(encoding="utf-8")
