"""Cross-page operation contracts on an isolated project with 24 configurations."""
import pytest
from fastapi.testclient import TestClient

from field_deploy.api import create_app
from field_deploy.models import Application, Project, Server
from field_deploy import remote_agent as worker
from field_deploy.store import native_path

BASE = "/api/projects/demo/applications/batch"
IDS = [0,1,2,10,11,12]


@pytest.fixture
def site(tmp_path):
    app = create_app(tmp_path/"data","mock-client")
    store = app.state.store
    store.unlock("isolated-master-key")
    servers = [Server(id="s",host="192.0.2.20",username="user",password="test-only",host_key="SHA256:"+"a"*43)]
    apps = [Application(id=f"a{i}",server_id="s",directory=f"/data/service-{i}",name=f"服务{i}",
                        module_id=f"service-{i}",boot_conf={"APP_WCT":"BES","NACOS_PASSWORD":f"old-secret-{i}"},
                        nacos={"service":f"service-{i}","access_token":f"token-{i}"}) for i in range(24)]
    store.save_project(Project(id="demo",name="Demo",servers=servers,applications=apps))
    with TestClient(app,headers={"Authorization":"Bearer mock-client"}) as client:
        yield client, store, app.state.engine


def request(store, operation, indices=IDS, **kw):
    project=store.project("demo")
    rows=project["applications"]
    apps=[{k:rows[i][k] for k in ("id","module_id","server_id","directory","log_path","source_app_id")} for i in indices]
    for a in apps:
        a.update(host="192.0.2.20",port=22)
    return dict(operation=operation,applications=apps,confirmed=operation!="reprobe",**kw)


def test_six_selected_patch_only_chosen_fields_and_preserve_secrets(site):
    client,store,_=site
    old=store.project("demo",True)["applications"]
    for operation,changes in (("boot_conf",{"NACOS_NAMESPACE":"SITE","PLUMELOG_REDIS_AUTH":"new-redis-secret"}),
                              ("nacos",dict(enabled=True,url="https://nacos.example.invalid/nacos",instance_port=9001))):
        response=client.post(BASE,json=request(store,operation,changes=changes))
        assert response.status_code==200, response.text
        assert response.json()["affected"]==[f"a{i}" for i in IDS]
    for i,a in enumerate(store.project("demo",True)["applications"]):
        if i not in IDS:
            assert old[i]==a
        else:
            assert a["boot_conf"]==dict(old[i]["boot_conf"],NACOS_NAMESPACE="SITE",PLUMELOG_REDIS_AUTH="new-redis-secret")
            assert a["nacos"]==dict(old[i]["nacos"],enabled=True,url="https://nacos.example.invalid/nacos",instance_port=9001)
    response=client.post(BASE,json=request(store,"nacos",service_from_module=True,changes={"access_token":"new-access-token"}))
    assert response.status_code==200
    for i in IDS:
        item=store.project("demo",True)["applications"][i]
        assert item["nacos"]["access_token"]=="new-access-token" and item["nacos"]["service"]==item["module_id"]
    with store.db() as db:
        raw=db.execute("SELECT data FROM projects WHERE id='demo'").fetchone()[0]
    for secret in ("new-redis-secret","new-access-token","old-secret-"):
        assert secret not in raw+client.get("/api/state").text+response.text


@pytest.mark.parametrize("change",[
    dict(operation="boot_conf",changes={}),dict(operation="boot_conf",changes={"NACOS_USERNAME":" "}),
    dict(operation="boot_conf",changes={"APP_WCT":"unknown"}),dict(operation="boot_conf",changes={"CUSTOM":"bad"}),
    dict(operation="nacos",changes={"enabled":True}),dict(operation="nacos",changes={"url":"wrong"}),
    dict(operation="nacos",changes={"instance_port":65536}),dict(operation="nacos",changes={"other":False}),
    dict(operation="delete",confirmed=False),dict(operation="delete",changes={"key":"x"}),
])
def test_invalid_batch_does_not_partially_write(site,change):
    client,store,_=site
    old=store.project("demo",True)
    body=request(store,"delete")
    body.update(change)
    assert client.post(BASE,json=body).status_code in (400,422)
    assert store.project("demo",True)==old


def test_delete_guard_and_selection(site):
    client,store,_=site
    old=store.project("demo",True)["applications"]
    for kind in ("missing","duplicate","changed","host"):
        body=request(store,"delete")
        last=body["applications"][-1]
        if kind=="missing":last["id"]="deleted"
        if kind=="duplicate":body["applications"].append(last)
        if kind=="changed":last["directory"]="/data/different"
        if kind=="host":last["host"]="192.0.2.44"
        assert client.post(BASE,json=body).status_code==400
        assert store.project("demo",True)["applications"]==old
    response=client.post(BASE,json=request(store,"delete"))
    assert response.status_code==200 and response.json()["selected"]==6
    assert store.project("demo",True)["applications"]==[a for i,a in enumerate(old) if i not in IDS]


def test_shared_profiles_and_running_task_are_atomic(site):
    client,store,engine=site
    data=store.project("demo")
    data["applications"].append(dict(data["applications"][0],id="logcopy",source_app_id="a0",log_path="/data/service-0/logs/alt.log"))
    store.save_project(Project.model_validate(data))
    assert client.post(BASE,json=request(store,"delete")).status_code==400
    assert client.post(BASE,json=request(store,"boot_conf",[24],changes={"APP_WCT":"TONGWEB"})).status_code==400
    assert store.project("demo")["applications"][0]["boot_conf"]["APP_WCT"]=="BES"
    response=client.post(BASE,json=request(store,"boot_conf",[0,24],changes={"APP_WCT":"TONGWEB"}))
    assert response.json()["affected"]==["a0"]
    assert store.project("demo")["applications"][-1]["boot_conf"]["APP_WCT"]=="TONGWEB"
    engine.create_job("monitor","demo","a12",restart=False)
    old=store.project("demo",True)
    for operation,changes in [("delete",{}),("boot_conf",{"APP_WCT":"TOMCAT"}),("nacos",{"namespace":"foo"})]:
        assert client.post(BASE,json=request(store,operation,IDS+[24],changes=changes)).status_code==400
        assert store.project("demo",True)==old
    assert client.post(BASE,json=request(store,"delete",[0,24])).status_code==200
    assert len(store.project("demo")["applications"])==23


def test_reprobe_only_selected_directories_and_apply_explicit_changes(site,monkeypatch):
    client,store,engine=site
    calls=[]
    def read(project,app,server,execution,include_metadata):
        calls.append(app.id)
        assert include_metadata
        if app.id=="a11":
            raise ValueError("不可读")
        return dict(directory=app.directory, restart=True, port=8888, version="1.2",boot_status="read",
                    boot_conf={"NACOS_PASSWORD":"detected-only","APP_WCT":"TONGWEB"},
                    business_jars=[dict(path="target/lib/aims-core-2.0.jar",version="2.0")])
    monkeypatch.setattr(engine,"read_inventory",read)
    response=client.post(BASE,json=request(store,"reprobe"))
    assert response.status_code==200 and "detected-only" not in response.text
    results=response.json()["results"]
    assert len(calls)==len(IDS) and set(calls)=={f"a{i}" for i in IDS}
    assert [r["application_id"] for r in results if not r["ok"]]==["a11"]
    assert all(a["boot_conf"]["APP_WCT"]=="BES" for a in store.project("demo")["applications"])
    with store.db() as db:
        assert db.execute("SELECT count(*) FROM business_versions").fetchone()[0]==5
    token=results[0]["rows"][0]["token"]
    assert client.post("/api/projects/demo/maintenance/apply",json=dict(operation="discover",selections=[dict(token=token)])).status_code==200
    apps=store.project("demo",True)["applications"]
    assert apps[0]["boot_conf"]["NACOS_PASSWORD"]=="detected-only" and apps[0]["port"]==8888
    assert apps[1]["boot_conf"]["NACOS_PASSWORD"]=="old-secret-1" and apps[1]["port"] is None


def test_exact_inventory_includes_only_selected_root_and_real_boot(tmp_path):
    base=native_path(tmp_path)
    for name in ["one","two"]:
        root=base/"apps"/name
        for folder in ("bin","target/lib","config"):
            (root/folder).mkdir(parents=True)
        (root/"bin/boot.conf").write_text("NACOS_NAMESPACE="+name+"\n")
        (root/"config/application.properties").write_text("server.port=7788\nspring.application.name="+name+"\n")
        (root/f"target/lib/aims-{name}-2.1.jar").write_bytes(b"fixture")
    result=worker.inspect_jar_locations(dict(app={"directory":str(base/"apps/one")},staging_root=str(base/"stage"),
        backup_root=str(base/"backups"),inventory_only=True,include_metadata=True))
    assert result["boot_conf"]=={"NACOS_NAMESPACE":"one"} and result["port"]==7788
    assert [r["module"] for r in result["business_jars"]]==["aims-one"]


def test_cli_batch_does_not_echo_secrets_or_delete_without_confirmation(site,tmp_path,monkeypatch,capsys):
    import json
    from field_deploy import cli
    _,store,_=site
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE","isolated-master-key")
    base=["--data-dir",str(store.root),"app-batch","demo"]
    file=tmp_path/"changes.json"
    file.write_text(json.dumps({"NACOS_PASSWORD":"temporary-batch-secret"}))
    cli.main(base+["boot_conf","a0","a11","--changes",str(file),"--yes"])
    content=capsys.readouterr().out
    assert "temporary-batch-secret" not in content and json.loads(content)["selected"]==2
    assert store.project("demo",True)["applications"][11]["boot_conf"]["NACOS_PASSWORD"]=="temporary-batch-secret"
    with pytest.raises(SystemExit):
        cli.main(base+["delete","a0","a11"])
    assert len(store.project("demo")["applications"])==24
    cli.main(base+["delete","a0","a11","--yes"])
    assert len(store.project("demo")["applications"])==22
