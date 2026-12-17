"""Loopback UI acceptance fixture with the real FastAPI/SQLite implementation."""
from pathlib import Path
import socket
import sys
import tempfile
import zipfile

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from field_deploy import transport, remote_agent as worker_agent
from field_deploy.api import create_app
from field_deploy.business import save_versions
import hashlib
from field_deploy.models import Project, Server, Application

PIN = "SHA256:" + "a" * 43


def fake_check(server):
    if server.id == "srv-2":
        raise ValueError("沙盒主机登录失败，请核对账号和密码")
    return dict(authenticated=True, sftp=True, fingerprint=server.host_key or "SHA256:" + "b"*43)


class SimulatedHost:
    def __init__(self, server):
        self.server = server

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def mkdir(self, directory):
        assert directory.startswith(("/tmp/field-deploy/alpha/","/tmp/field-deploy/gamma/"))

    def upload(self, local, remote):
        assert local.name == "remote_agent.py"

    def run_worker(self, worker, action, spec, callback):
        if action == "restart":
            assert spec["app"]["id"] == "item-6" and "filename" not in spec
            for stage, message in (("restart", "执行 bin/restart.sh"), ("process", "进程及监听端口已就绪"),
                                   ("log", "本次启动日志已确认"), ("complete", "任务完成")):
                callback(dict(stage=stage, message=message, at=worker_agent.timestamp()))
            return dict(restarted=True)
        if action == "inspect":
            if spec.get("include_metadata"):
                directory=spec["app"]["directory"]
                spec["app"]["directory"]=str(self.root/"gamma"/Path(directory).name)
                spec.update(staging_root=str(self.root/"stage"),backup_root=str(self.root/"backup"))
                result=worker_agent.inspect_jar_locations(spec)
                result["directory"]=directory
                return result
            spec["app"]["directory"]=str(self.root/"ptms")
            spec.update(staging_root=str(self.root/"stage"),backup_root=str(self.root/"backup"))
            return worker_agent.inspect_jar_locations(spec)
        assert action == "discover" and spec["include_metadata"]
        if self.server.id == "srv-2":
            raise ValueError("沙盒目录不可读")
        return dict(instances=[
            dict(directory="/data/ptms-service", restart=True, application_name="ptms-service", port=8081,
                 business_jars=worker_agent.business_inventory(["target/lib/"+p.name for p in (self.root/"ptms/target/lib").iterdir()],spec["business_prefixes"],self.root/"ptms"),
                 boot_status="read", boot_conf=dict(NACOS_SEVER_ADDR="192.0.2.51:8848", NACOS_NAMESPACE="fixture-uat",
                 NACOS_CONFIG_GROUP="SITE", NACOS_USERNAME="registry", NACOS_PASSWORD="ui-secret-a",
                 PLUMELOG_REDIS_HOST="192.0.2.52:6379", PLUMELOG_REDIS_AUTH="ui-secret-b", APP_WCT="TONGWEB",
                 JVM_OPT="-server -Xms1g -Xmx1g -Xmn512m -XX:MetaspaceSize=256m -XX:MaxMetaspaceSize=512m "),
                 version="2.0.5", logs=["ptms-service.log"], libraries=["target/lib"], jar_count=68),
            dict(directory="/data/gtcp-service", restart=True, port=9080, version="1.4.2",
                 logs=["gtcp-service.log"], libraries=["target/lib"], jar_count=42),
            dict(directory="/data/other", restart=False, logs=["other.log"], libraries=["lib"]),
            dict(directory="/data/legacy app", restart=False, logs=[]),
        ])


def main():
    transport.SSH = SimulatedHost
    transport.test_connection = fake_check
    directory = Path(tempfile.mkdtemp(prefix="ui-v08-data-", dir=Path.cwd()/".work"))
    app = create_app(directory, "sandbox-only")
    app.state.engine.ssh_factory = SimulatedHost
    SimulatedHost.root = directory
    lib = directory/"ptms/target/lib"
    lib.mkdir(parents=True)
    for name in ["aims-core-1.3.2", "gtcp-platform-3.8.0", "treasury-common-config-2.0.5", "nsosp-job-1.8.0", "mdm-business", "util-1.0"] + [f"nstc-service-{i}-1.0" for i in range(18)]:
        (lib/(name+".jar")).write_bytes(name.encode())
    with zipfile.ZipFile(directory/"product.zip","w") as archive:
        archive.writestr("bin/restart.sh", "new script")
        archive.writestr("bin/boot.conf", "APP_WCT=BES")
        archive.writestr("target/lib/gtcp-platform-4.0.0.jar", "new")
        archive.writestr("target/lib/util-2.0.jar", "new")
    app.state.engine.ingest(directory/"product.zip")
    store = app.state.store
    store.unlock("browser-generated-fixture")
    store.save_project(Project(id="alpha", name="资金管理 · 验收沙盒", servers=[
        Server(id=f"srv-{i}", host=f"192.0.2.{i+1}", alias=f"应用节点 {i+1:02d}", username="deploy", password="sandbox-only",
               host_key="" if i == 0 else PIN) for i in range(43)],
        applications=[Application(id="ptms", module_id="ptms-service", name="支付结算", directory="/data/ptms-service",server_id="srv-1")]))
    store.save_project(Project(id="beta", name="独立项目"))
    examples=[("aims","账户管理"),("gtcp","银企直联"),("ptms","支付结算"),("ctms","现金管理"),("mdm","主数据"),
              ("bems","票据管理"),("gcm","集团资金"),("rpt","报表服务"),("bill","票据服务"),("job","调度中心"),
              ("fund","资金计划"),("audit","审计服务"),("flow","工作流"),("budget","预算管理"),("notice","消息中心")]
    applications=[]
    for i in range(26):
        raw,title=examples[i%len(examples)]
        module=raw+"-service"
        name=module+"-"+str(i+1).zfill(2)
        applications.append(Application(id=f"item-{i}",module_id=module,name=title,server_id="node-"+str(i%3),
            directory="/data/"+name,port=8200+i,version="2.0.5",boot_conf=dict(NACOS_PASSWORD="old-credential")))
        base=directory/"gamma"/name
        for folder in ("bin","target/lib","config"):
            (base/folder).mkdir(parents=True)
        (base/"bin/restart.sh").write_text("fixture")
        (base/"bin/boot.conf").write_text("APP_WCT=BES\nNACOS_PASSWORD=secret-reprobe\n")
        (base/"config/application.properties").write_text("spring.application.name="+module+"\n")
        (base/"target/lib/treasury-common-2.0.5.jar").write_bytes(b"fixture")
    store.save_project(Project(id="gamma",name="资金管理 · 联调项目",applications=applications,
        servers=[Server(id=f"node-{i}",host=f"192.0.2.{i+10}",alias=f"应用节点 0{i+1}",username="user",password="fixture",host_key=PIN) for i in range(3)]))
    report_project=Project.model_validate(store.project("gamma"))
    for i,instance in enumerate(report_project.applications[:21]):
        rows=[]
        for index,module in enumerate(["treasury-common-config","gtcp-client","aims-core","gcm-api","mdm-client","nstc-platform",
                                       "nsosp-job-core","flyway-core","bems-adapter","treasury-auth","mdm-base","nstc-cache","gcm-support"]):
            if (index>1 and i%(index+2)>3) or i==20:
                continue
            version=["2.0.5","2.1.0","2.0.3","2.1.1","2.2.0"][i%5] if index==0 else ("1.9.0" if i%2==0 else "1.8.2") if index==1 else "" if index==4 else "1.2.3"
            name=module+("-"+version if version else "")+".jar"
            rows.append(dict(module=module,version=version,filename=name,path="target/lib/"+name,
                             prefix=module.split("-")[0]+"-",version_source="Maven" if version else "未识别",
                             sha256=hashlib.sha256((name+str(i if index==2 else 0)).encode()).hexdigest()))
        save_versions(store,report_project,instance,rows,"一键加载")
    with zipfile.ZipFile(directory/"release.zip","w") as archive:
        archive.writestr("public/app.js","fixture")
    artifact=app.state.engine.ingest(directory/"release.zip")
    batch_id="8c425210f50f46e68f49d2d34191d32b"
    job=app.state.engine.create_job("deploy","gamma","item-6",artifact["id"],restart=True,batch_id=batch_id)
    backup=report_project.backup_root+"/"+worker_agent.backup_name(job["server_id"],job["application_name"],"20261214140000",batch_id)
    job.update(status="failed", stage="process", failure_kind="timeout", failed_at=job["created_at"],
               error="进程及监听端口检查超时（180 秒）", upload_completed=True,
               remote_staging=report_project.staging_root+"/gamma/item-6/"+job["id"],
               verified_backup=dict(path=backup,job_id=job["id"],batch_id=batch_id),
               events=[dict(stage=stage,message=label,at=job["created_at"]) for stage,label in [
                   ("upload","物料上传完成"),("backup_verified","备份已迁移且逐文件校验通过"),
                   ("installed","部署文件替换完成，已验证 SHA-256"),("restart","执行 bin/restart.sh")]])
    store.save_job(job)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1], flush=True)
    uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False)).run(sockets=[sock])


if __name__ == "__main__":
    main()
