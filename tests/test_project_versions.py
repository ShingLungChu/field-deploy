import io
import json

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from field_deploy import cli
from field_deploy.api import create_app
from field_deploy.business import save_versions
from field_deploy.models import Project,Application,Server

URL = "/api/projects/demo"
VERSIONS = URL + "/versions"
APP = URL + "/applications/one/versions"


def jar(module, version, checksum="a", folder="target/lib"):
    filename=f"{module}-{version}.jar"
    return dict(module=module, version=version, sha256=checksum*64, path=folder+"/"+filename,
                filename=filename, version_source="Maven" if version else "未识别", prefix="aims-")


@pytest.fixture
def site(tmp_path):
    api=create_app(tmp_path/"state", "local")
    db=api.state.store
    db.unlock("demo-only-passphrase")
    server=Server(id="node",host="192.0.2.40",username="deploy",password="mock-only-secret")
    apps=[Application(id=name,name="应用"+name,server_id=server.id,directory="/data/"+name,
                      boot_conf={"NACOS_PASSWORD":"private-configuration"}) for name in ("one","two","three","four")]
    apps.append(apps[0].model_copy(update={"id":"profile","source_app_id":"one","log_path":"/data/one/logs/second.log"}))
    p=Project(id="demo",name="demo",servers=[server],applications=apps)
    db.save_project(p)
    db.save_project(Project(id="other",name="other"))
    save_versions(db,p,apps[0],[jar("aims-old","9.9")],"部署前")
    save_versions(db,p,apps[0],[jar("aims-core","2.0"),jar("aims-core","2.0",folder="other"),
                               jar("aims-unknown",""),jar("aims-common","1.0"),jar("aims-ok","1.5")],"部署后")
    save_versions(db,p,apps[1],[jar("aims-core","3.0"),jar("aims-common","1.0","b"),jar("aims-ok","1.5")],"单独探测")
    save_versions(db,p,apps[2],[],"批量重新探测")
    with TestClient(api,headers={"Authorization":"Bearer local"}) as client:
        yield client,db,p


def test_project_latest_and_deduplication(site):
    client,db,p=site
    result=client.get(VERSIONS)
    assert result.status_code==200 and "mock-only-secret" not in result.text and "private-configuration" not in result.text
    data=result.json()
    counts=data["counts"]
    assert (counts["apps"],counts["covered"],counts["empty"],counts["missing"])==(4,3,1,1)
    assert (counts["files"],counts["modules"],counts["multiple"],counts["different"],counts["unknown"])==(8,4,1,1,1)
    packages={item["module"]:item for item in data["packages"]}
    assert "aims-old" not in packages and packages["aims-ok"]["flags"]==["consistent"]
    assert packages["aims-common"]["flags"]==["different"]
    assert packages["aims-core"]["distribution"][0]==dict(version="2.0",files=2,apps=1,different=False)
    assert client.get("/api/projects/other/versions").json()["counts"]["apps"]==0
    assert client.get("/api/projects/other/applications/one/versions").status_code==400


def test_one_row_per_project_module_version_with_all_file_locations(site):
    client,db,p=site
    p.servers.append(Server(id="node2",host="192.0.2.41"))
    p.applications[1].server_id="node2"
    db.save_project(p)
    save_versions(db,p,p.applications[0],[jar("aims-core","2.0"),jar("aims-core","2.0",folder="plugins"),
        jar("aims-core","3.0"),jar("aims-core",""),jar("aims-util","2.0")],"探测",captured="2099-01-01T00:00:00+00:00")
    latest="2099-01-02T01:02:03+00:00"
    second=dict(jar("aims-core","2.0","b"),filename="custom.jar",path="custom.jar")
    save_versions(db,p,p.applications[1],[second],"探测",captured=latest)
    data=client.get(VERSIONS).json()
    rows={(r["module"],r["version"]):r for r in data["version_rows"]}
    assert len(rows)==data["counts"]["version_rows"]==4
    assert data["counts"]["files"]==6
    row=rows["aims-core","2.0"]
    assert (row["app_count"],row["host_count"],row["file_count"],row["directory_count"],row["filename_count"])==(2,2,3,3,2)
    assert (row["app_id"],row["application_name"],row["host"],row["at"])==("two","应用two","192.0.2.41",latest)
    assert row["filename"]=="custom.jar" and row["file_directory"]=="/data/two"
    assert row["flags"]==["multiple","different"]
    assert rows["aims-core","3.0"]["flags"]==["multiple"]
    assert rows["aims-core",""]["flags"]==["unknown"]
    assert rows["aims-util","2.0"]["flags"]==["single"]
    assert client.get("/api/projects/other/versions").json()["version_rows"]==[]
    paths={f["absolute_path"] for pkg in data["packages"] if pkg["module"]=="aims-core"
           for f in pkg["files"] if f["version"]=="2.0"}
    assert paths=={"/data/one/target/lib/aims-core-2.0.jar","/data/one/plugins/aims-core-2.0.jar","/data/two/custom.jar"}


def test_workbook_version_summary_and_absolute_paths(site):
    client,db,p=site
    workbook=load_workbook(io.BytesIO(client.get(VERSIONS+"/export").content),read_only=True)
    rows=list(workbook["业务包版本分布"].values)
    assert rows[0][:8]==("项目","业务包编号","业务包jar","版本号","所属应用名称","机器IP","记录时间","文件目录（绝对路径）")
    assert len(rows)==6
    assert [r[3] for r in rows[1:] if r[1]=="aims-core"]==["2.0","3.0"]
    assert rows[1][2:6]==("aims-core-2.0.jar","2.0","应用one","192.0.2.40")
    assert rows[1][7:11]==("/data/one/target/lib",1,1,2)
    assert rows[1][-3:]==(2,2,"否")
    files=list(workbook["应用业务包明细"].values)
    assert len(files)==9 and "/data/one/other/aims-core-2.0.jar" in {r[-1] for r in files[1:]}
    workbook.close()


def test_remove_only_selected_path_keeps_evidence_and_rescan_returns(site):
    client,db,p=site
    old=client.get(APP).json()
    item=old["rows"][0]
    change=dict(confirmed=True,path=item["path"],snapshot=old["current"]["id"])
    assert client.request("DELETE",APP,json=change).json()["remaining"]==4
    latest=client.get(APP).json()
    assert latest["current"]["source"]=="手动删除"
    assert latest["rows"]==old["rows"][1:]
    assert client.get(APP,params={"snapshot":change["snapshot"]}).json()["rows"]==old["rows"]
    assert client.get(URL+"/applications/profile/versions").json()["rows"]==latest["rows"]
    assert client.get(VERSIONS).json()["counts"]["files"]==7
    assert client.request("DELETE",APP,json=change).status_code==400
    assert db.project("demo",True)["applications"][0]["boot_conf"]["NACOS_PASSWORD"]=="private-configuration"
    save_versions(db,p,p.applications[0],old["rows"],"重新探测")
    assert client.get(APP).json()["rows"]==old["rows"]
    assert client.get(VERSIONS).json()["counts"]["files"]==8


@pytest.mark.parametrize("error",["wrong-app","history","path","confirm","newer"])
def test_delete_stale_or_unconfirmed_is_rejected(site,error):
    client,db,p=site
    old=client.get(APP).json()
    change=dict(confirmed=True,path=old["rows"][0]["path"],snapshot=old["current"]["id"])
    if error=="wrong-app": change["snapshot"]=client.get(URL+"/applications/two/versions").json()["current"]["id"]
    if error=="history": change.update(snapshot=old["snapshots"][-1]["id"],path="target/lib/aims-old-9.9.jar")
    if error=="path": change["path"]="../fake.jar"
    if error=="confirm": change["confirmed"]=False
    if error=="newer": save_versions(db,p,p.applications[0],old["rows"],"重新探测")
    assert client.request("DELETE",APP,json=change).status_code==400
    assert client.get(APP).json()["rows"]==old["rows"]


def test_stale_prefixes_and_changed_directory_are_not_counted(site):
    client,db,p=site
    p.business_extra_prefixes=["site-"]
    db.save_project(p)
    data=client.get(VERSIONS).json()
    assert data["counts"]["stale"]==3 and not data["packages"]
    save_versions(db,p,p.applications[0],[jar("site-core","2.1")],"探测")
    assert client.get(VERSIONS).json()["counts"]["single"]==1
    p.applications[1].directory="/data/replaced"
    db.save_project(p)
    assert client.get(VERSIONS).json()["counts"]["missing"]==2


def test_export_cli_and_last_row_removal(site,monkeypatch,capsys,tmp_path):
    client,db,p=site
    save_versions(db,p,p.applications[0],[jar("=unsafe","1.0")],"探测")
    workbook=load_workbook(io.BytesIO(client.get(VERSIONS+"/export").content),read_only=True)
    assert [ws.max_row for ws in workbook]==[5,5,5]
    assert "'=unsafe" in str(list(workbook.worksheets[0].values))
    workbook.close()
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE","demo-only-passphrase")
    base=["--data-dir",str(db.root)]
    cli.main(base+["project-versions","demo","--output",str(tmp_path/"project.xlsx")])
    data=json.loads(capsys.readouterr().out)
    assert data["counts"]["version_rows"]==len(data["version_rows"])==4
    snap=data["applications"][0]["snapshot"]
    assert (tmp_path/"project.xlsx").is_file()
    cli.main(base+["business-versions","demo","one","--snapshot",str(snap),"--remove-path","target/lib/=unsafe-1.0.jar","--yes"])
    assert not json.loads(capsys.readouterr().out)["rows"]
    assert client.get(VERSIONS).json()["counts"]["empty"]==2
