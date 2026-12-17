"""Business JAR inventory and release policy with isolated application trees."""
import io
import json
from pathlib import Path
import zipfile

import pytest

from field_deploy import remote_agent as worker
from field_deploy.store import native_path


def jar(artifact="", version="", manifest="", content="payload"):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("app.class", content)
        if artifact:
            z.writestr("META-INF/maven/site/"+artifact+"/pom.properties",
                       f"groupId=site\nartifactId={artifact}\nversion={version}\n")
        if manifest:
            z.writestr("META-INF/MANIFEST.MF","Manifest-Version: 1.0\nImplementation-Version: "+manifest+"\n")
    return data.getvalue()


def test_discovery_per_application_versions_and_evidence(tmp_path):
    base = native_path(tmp_path)/"apps"
    for app in ("aims-service","ptms-service"):
        root=base/app
        (root/"bin").mkdir(parents=True)
        (root/"bin/restart.sh").write_text("exit 80")
        lib=root/"target/lib"
        lib.mkdir(parents=True)
        (lib/"treasury-common-1.0.jar").write_bytes(jar("treasury-common","2.1" if app=="aims-service" else "2.2"))
        (lib/"renamed.jar").write_bytes(jar("gtcp-special","3.0.0-SNAPSHOT"))
        (lib/"nsosp-job-runtime.jar").write_bytes(jar(manifest="4.2.1"))
        (lib/"flyway-core-10.15.0-site1.jar").write_bytes(b"test")
        (lib/"mdm-custom.jar").write_bytes(b"opaque")
        (lib/"abc-aims-other-2.1.jar").write_bytes(jar())
    data = worker.discover_applications({"roots":[str(base)],"include_metadata":True})["instances"]
    assert len(data)==2
    for instance,version in zip(data, ["2.1","2.2"]):
        rows = instance["business_jars"]
        assert len(rows)==5
        byname={r["filename"]:r for r in rows}
        assert byname["treasury-common-1.0.jar"]["version"]==version
        assert byname["treasury-common-1.0.jar"]["version_source"]=="Maven"
        assert byname["renamed.jar"]["prefix"]=="gtcp-"
        assert byname["nsosp-job-runtime.jar"]["version"]=="4.2.1"
        assert byname["flyway-core-10.15.0-site1.jar"]["version"]=="10.15.0-site1"
        assert byname["mdm-custom.jar"]["version"]==""
        assert all(r["sha256"]==worker.digest(Path(instance["directory"])/r["path"]) for r in rows)


@pytest.fixture
def target(tmp_path):
    base=native_path(tmp_path)
    app=base/"app/aims-service"
    lib=app/"target/lib"
    stage=base/"stage/one"
    for folder in (lib,stage,app/"bin",app/"config"):
        folder.mkdir(parents=True)
    (app/"bin/boot.conf").write_text("APP_WCT=BES\n")
    (app/"config/settings").write_text("old-config")
    (app/"obsolete.txt").write_text("keep on overlay")
    (lib/"aims-core-1.0.jar").write_bytes(jar("aims-core","1.0"))
    (lib/"old-name.jar").write_bytes(jar("gtcp-client","2.3"))
    (lib/"flyway-old-1.1.jar").write_bytes(jar())
    (lib/"util-1.0.jar").write_bytes(jar("util","1.0"))
    archive=stage/"product.zip"
    with zipfile.ZipFile(archive,"w") as z:
        z.writestr("target/lib/aims-core-3.0.jar",jar("aims-core","3.0"))
        z.writestr("target/lib/treasury-new-1.4.jar",jar())
        z.writestr("target/lib/renamed.jar",jar("gtcp-client","3.0"))
        z.writestr("target/lib/util-2.0.jar",jar("util","2.0"))
        z.writestr("bin/boot.conf","NEW=yes\nAPP_WCT=TOMCAT\n")
        z.writestr("config/settings","product config")
        z.writestr("public/page.html","new page")
    meta=worker.inspect_package(archive)
    spec=dict(app=dict(id="aims",directory=str(app)),staging_root=str(stage.parent), staging=str(stage),
              backup_root=str(base/"backups"), filename=archive.name, sha256=meta["sha256"], action="deploy",
              mode="full", project_id="proj",job_id="job", restart=False,business_policy="keep",bin_policy="merge",
              files=[r["path"] for r in meta["files"] if not r["path"].startswith(("config/","bin/"))],
              jar_identities=meta["jar_identities"])
    return app,spec


def test_keep_business_packages_replaces_entire_dependency_set(target):
    app,spec=target
    plan=worker.inspect_jar_locations(spec)
    assert plan["resolved"] and len(plan["business_before"])==3
    assert len(plan["business_incoming"])==3
    assert plan["removed_files"]==["target/lib/util-1.0.jar"]
    before={r["path"]:r["sha256"] for r in plan["business_before"]}
    result=worker.deploy(dict(spec,jar_resolution=plan))
    assert all(worker.digest(app/p)==d for p,d in before.items())
    assert (app/"obsolete.txt").exists() and (app/"target/lib/util-2.0.jar").exists()
    assert not (app/"target/lib/util-1.0.jar").exists()
    assert (app/"public/page.html").read_text()=="new page"
    assert all(not (app/row["path"]).exists() for row in plan["business_incoming"])
    assert (app/"bin/boot.conf").read_text()=="NEW=yes\nAPP_WCT=BES\n"
    assert (app/"config/settings").read_text()=="old-config"
    backup=Path(result["backup"])
    assert (backup/"files/target/lib/util-1.0.jar").exists()
    assert not (backup/"files/target/lib/aims-core-1.0.jar").exists()
    assert json.loads((backup/"business-versions.json").read_bytes())["rows"]==plan["business_before"]


@pytest.mark.parametrize("policy", ["keep","replace"])
@pytest.mark.parametrize("bin_policy", ["keep","merge"])
def test_full_matrix_and_backup(target, policy, bin_policy):
    app,spec=target
    spec.update(business_policy=policy, bin_policy=bin_policy)
    lib = app/"target/lib"
    (lib/"discontinued.jar").write_bytes(b"old discontinued")
    (lib/"same.jar").write_bytes(b"old same")
    (app/"bin/restart.sh").write_bytes(b"old script")
    (app/"bin/site-only.sh").write_bytes(b"site only")
    archive = Path(spec["staging"])/spec["filename"]
    with zipfile.ZipFile(archive, "a") as z:
        z.writestr("target/lib/same.jar",b"new same")
        z.writestr("target/lib/flyway-old-1.1.jar",b"new business")
        z.writestr("bin/restart.sh",b"new script")
        z.writestr("bin/extra.sh",b"new additional")
        z.writestr("config/new",b"new config")
    meta = worker.inspect_package(archive)
    spec.update(sha256=meta["sha256"],jar_identities=meta["jar_identities"],
                files=[r["path"] for r in meta["files"] if not r["path"].startswith("config/") and
                       (not r["path"].startswith("bin/") or bin_policy=="merge" and r["path"]!="bin/boot.conf")])
    old={p.relative_to(app).as_posix():p.read_bytes() for p in app.rglob("*") if p.is_file()}
    plan = worker.inspect_jar_locations(spec)
    result = worker.deploy(dict(spec,jar_resolution=worker.full_receipt(plan)))
    saved=Path(result["backup"])/"files"
    for name in ("util-1.0.jar","discontinued.jar","same.jar"):
        key="target/lib/"+name
        assert (saved/key).read_bytes()==old[key]
    assert not (lib/"util-1.0.jar").exists() and not (lib/"discontinued.jar").exists()
    assert (lib/"util-2.0.jar").exists() and (lib/"same.jar").read_bytes()==b"new same"
    assert (lib/"aims-core-1.0.jar").exists()==(policy=="keep")
    assert (lib/"aims-core-3.0.jar").exists()==(policy=="replace")
    assert (lib/"treasury-new-1.4.jar").exists()==(policy=="replace")
    assert (lib/"flyway-old-1.1.jar").read_bytes()==(old["target/lib/flyway-old-1.1.jar"] if policy=="keep" else b"new business")
    assert (app/"bin/site-only.sh").read_bytes()==b"site only"
    assert (app/"bin/restart.sh").read_bytes()==(b"old script" if bin_policy=="keep" else b"new script")
    assert (app/"bin/extra.sh").exists()==(bin_policy=="merge")
    assert (saved/"bin/restart.sh").exists()==(bin_policy=="merge")
    assert (app/"bin/boot.conf").read_text()==("APP_WCT=BES\n" if bin_policy=="keep" else "NEW=yes\nAPP_WCT=BES\n")
    assert not (app/"config/new").exists() and (app/"config/settings").read_text()=="old-config"


def test_changed_business_jar_blocks_cleanup(target):
    app,spec=target
    plan=worker.inspect_jar_locations(spec)
    (app/"target/lib/aims-core-1.0.jar").write_bytes(b"customer changed")
    with pytest.raises(ValueError,match="业务包清单"):
        worker.deploy(dict(spec,jar_resolution=worker.full_receipt(plan)))
    assert (app/"target/lib/util-1.0.jar").exists() and not (app/"target/lib/util-2.0.jar").exists()


@pytest.mark.parametrize("policy", ["keep","replace"])
def test_automatic_restore_on_install_failure(target,monkeypatch,policy):
    app,spec=target
    spec["business_policy"]=policy
    archive = Path(spec["staging"])/spec["filename"]
    with zipfile.ZipFile(archive,"a") as z:
        z.writestr("bin/restart.sh","new")
    spec["files"].append("bin/restart.sh")
    spec["sha256"]=worker.digest(archive)
    (app/"bin/restart.sh").write_bytes(b"old")
    plan=worker.inspect_jar_locations(spec)
    def records():
        return {p.relative_to(app):p.read_bytes() for p in app.rglob("*") if p.is_file()}
    before=records()
    original=worker.install_files
    def fail(*args):
        original(*args)
        raise OSError("simulated I/O failure")
    monkeypatch.setattr(worker,"install_files",fail)
    with pytest.raises(OSError,match="simulated"):
        worker.deploy(dict(spec,jar_resolution=worker.full_receipt(plan)))
    assert records()==before


def test_boot_conf_change_after_preview_rejects_release(target):
    app,spec=target
    plan=worker.inspect_jar_locations(spec)
    (app/"bin/boot.conf").write_text("APP_WCT=TONGWEB\n")
    with pytest.raises(ValueError,match="全量计划"):
        worker.deploy(dict(spec,jar_resolution=worker.full_receipt(plan)))
    assert (app/"bin/boot.conf").read_text()=="APP_WCT=TONGWEB\n"
    assert (app/"target/lib/util-1.0.jar").exists()


def test_overlapping_renamed_jar_rejected_before_release(target):
    app,spec=target
    spec["files"].append("target/lib/old-name.jar")
    with pytest.raises(ValueError,match="业务包路径冲突"):
        worker.inspect_jar_locations(spec)


def test_public_business_prefixes_and_project_defaults():
    from field_deploy.models import Project
    expected=["aims-", "gtcp-", "treasury-", "nsosp-job", "nstc-", "bems-", "mdm-", "gcm-", "flyway-"]
    one=Project(id="one",name="one",business_extra_prefixes=["AIMS-","custom-","CUSTOM-"])
    two=Project(id="two",name="two")
    assert two.business_prefixes==expected and one.business_prefixes==expected+["custom-"]
    paths=[f"target/lib/{p.upper()}feature-1.2.3.jar" for p in one.business_prefixes]
    assert len(worker.business_inventory(paths,one.business_prefixes))==10
    assert len(worker.business_inventory(paths,two.business_prefixes))==9
    with pytest.raises(ValueError,match="前缀"):
        Project(id="bad",name="bad",business_extra_prefixes=["../"])
