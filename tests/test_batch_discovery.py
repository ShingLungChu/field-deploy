"""Discovery and material routing in sandbox trees; never contact real hosts."""
from pathlib import Path
import zipfile

import pytest

from field_deploy import remote_agent as worker
from field_deploy.batch import BatchEngine, normalize_targets, route_material
from field_deploy.engine import Engine
from field_deploy.models import Project, Server
from field_deploy.store import Store, native_path
from test_jar_locations import write_jar


def identity(module, version="2.0.0"):
    return dict(kind="maven", module="example:" + module, artifact=module, version=version)


def instance(key, name, modules, server="s1"):
    return dict(id=key, names={name}, name=name, server_id=server, configured=None,
                directory="/data/apps/" + key,
                inventory=[dict(path="target/lib/" + m + "-1.0.0.jar", identity=identity(m, "1.0.0")) for m in modules])


def metadata(paths):
    return dict(root="", files=[dict(path=p, source=p, size=1, mode=0o644) for p in paths],
                jar_identities={p: identity(module) for p, module in paths.items() if p.endswith(".jar")})


@pytest.mark.parametrize("scope,expected", [
    ("single", {"pay-one"}),
    ("one_host_multiple_apps", {"pay-one", "orders-one"}),
    ("multiple_hosts", {"pay-one", "pay-two", "orders-one", "orders-two"}),
    ("selected_product_across_hosts", {"pay-one", "pay-two"}),
])
def test_four_routing_scopes(scope, expected):
    hosts = [instance("pay-one", "payment", ["payment", "shared"]),
             instance("orders-one", "orders", ["orders", "shared"]),
             instance("pay-two", "payment", ["payment", "shared"], "s2"),
             instance("orders-two", "orders", ["orders", "shared"], "s2")]
    if scope == "single":
        selected = hosts[:1]
        payload = metadata({"payment-2.0.0.jar": "payment"})
    elif scope == "one_host_multiple_apps":
        selected = hosts[:2]
        payload = metadata({"payment/target/lib/payment-2.0.0.jar": "payment",
                            "orders/target/lib/orders-2.0.0.jar": "orders"})
    elif scope == "multiple_hosts":
        selected = hosts
        payload = metadata({"shared-2.0.0.jar": "shared"})
    else:
        selected = hosts
        payload = metadata({"payment/target/lib/payment-2.0.0.jar": "payment",
                            "payment/target/lib/shared-2.0.0.jar": "shared"})
    assignments, unmatched, _ = route_material(payload, selected)
    assert not unmatched
    assert {key for key, entries in assignments.items() if entries} == expected


def test_named_product_tree_does_not_fanout_shared_dependencies():
    payload = metadata({"payment/target/lib/payment-2.0.0.jar": "payment",
                        "payment/target/lib/shared-2.0.0.jar": "shared",
                        "payment/target/classes/payment.properties": None})
    targets = [instance("pay", "payment", ["payment", "shared"]),
               instance("other", "orders", ["orders", "shared"])]
    assignments, unmatched, _ = route_material(payload, targets)
    assert not unmatched and len(assignments["pay"]) == 3
    assert assignments["other"] == []


def test_shared_only_target_tree_does_not_fanout_unanchored_resources():
    payload = metadata({"target/lib/shared-2.0.0.jar": "shared", "target/classes/payment.properties": None})
    targets = [instance("pay", "payment", ["payment", "shared"]),
               instance("other", "orders", ["orders", "shared"])]
    assignments, unmatched, _ = route_material(payload, targets)
    assert {e["path"] for entries in assignments.values() for e in entries} == {"target/lib/shared-2.0.0.jar"}
    assert [row["source"] for row in unmatched] == ["target/classes/payment.properties"]


def test_named_product_does_not_route_to_app_embedding_that_product_as_dependency():
    payload = metadata({"payment/target/lib/payment-2.0.0.jar": "payment",
                        "payment/target/classes/payment.properties": None})
    targets = [instance("pay", "payment", ["payment"]),
               instance("other", "orders", ["orders", "payment"])]
    assignments, unmatched, _ = route_material(payload, targets)
    assert not unmatched and assignments["pay"]
    assert assignments["other"] == []


def test_missing_product_does_not_route_its_shared_dependencies_elsewhere():
    payload = metadata({"payment/target/lib/shared-2.0.0.jar": "shared"})
    assignments, unmatched, _ = route_material(payload, [instance("other", "orders", ["shared"])])
    assert not assignments["other"] and unmatched


def test_versioned_release_wrapper_uses_current_module_evidence():
    payload = metadata({"release-20261202/target/lib/payment-2.0.0.jar": "payment",
                        "release-20261202/target/lib/new-2.0.0.jar": "new",
                        "release-20261202/target/classes/runtime.properties": None})
    assignments, unmatched, _ = route_material(payload, [instance("pay", "payment", ["payment"])])
    assert len(assignments["pay"]) == 3 and not unmatched


def make_app(root, name, module="payment"):
    path = root / name
    (path / "target/lib").mkdir(parents=True)
    (path / "bin").mkdir()
    (path / "bin/restart.sh").write_text("# synthetic fixture", encoding="utf-8")
    write_jar(path / "target/lib" / (module + "-1.0.0.jar"), artifact=module, version="1.0.0")
    return path


def test_discovery_overlapping_scopes_are_deduplicated_and_backups_excluded(tmp_path):
    root = native_path(tmp_path) / "business"
    first = make_app(root, "payment")
    second = make_app(root, "orders", "orders")
    make_app(root / "backup", "old-payment")
    custom_backup = root / "archive-location"
    make_app(custom_backup, "stored-payment")
    result = worker.discover_applications(dict(roots=[str(first), str(root)], excluded=[str(custom_backup)], known_directories=[]))
    assert {row["directory"] for row in result["instances"]} == {str(first), str(second)}
    assert all(len(row["inventory"]) == 1 for row in result["instances"])


def test_discovery_prunes_link_directories_and_link_files(tmp_path, monkeypatch):
    root = native_path(tmp_path) / "business"
    root.mkdir()
    good = make_app(root, "payment")
    linked = make_app(root, "linked-copy")
    real_is_symlink = Path.is_symlink
    # Windows CI may lack symlink privileges. Represent links at the filesystem
    # inspection seam and assert os.walk prunes them before reading JAR metadata.
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == linked or p.name == "linked.jar" or real_is_symlink(p))
    (good / "target/lib/linked.jar").write_bytes(b"link placeholder")
    real_identity = worker.jar_identity
    inspected = []
    def inspect(path):
        inspected.append(Path(path))
        return real_identity(path)
    monkeypatch.setattr(worker, "jar_identity", inspect)
    result = worker.discover_applications(dict(roots=[str(root)]))
    assert [row["directory"] for row in result["instances"]] == [str(good)]
    assert all(linked not in path.parents and path.name != "linked.jar" for path in inspected)


@pytest.fixture
def managed_batch(tmp_path):
    root = native_path(tmp_path)
    locations = {"/data/site/pay-one": make_app(root / "apps", "pay-one"),
                 "/data/site/pay-two": make_app(root / "apps", "pay-two")}
    store = Store(root / "client-data")
    store.unlock("synthetic-master-passphrase")
    project = Project(id="site", name="synthetic", servers=[Server(id="s1", host="192.0.2.10", username="deploy", password="synthetic-secret", host_key="SHA256:" + "a" * 43)])
    store.save_project(project)
    upload = root / "payment-2.0.0.jar"
    write_jar(upload, artifact="payment", version="2.0.0")
    artifact = Engine(store).ingest(upload)
    class Transport:
        active = ["/data/site/pay-one"]
        discoveries = 0
        def __init__(self, server):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def mkdir(self, path):
            pass
        def upload(self, *args):
            pass
        def run_worker(self, path, action, spec, callback):
            if action == "discover":
                Transport.discoveries += 1
                return {"instances": [dict(directory=name, name="payment", inventory=[
                    dict(path="target/lib/payment-1.0.0.jar", identity=worker.jar_identity(locations[name] / "target/lib/payment-1.0.0.jar"))]) for name in Transport.active]}
            assert action == "inspect"
            mapped = {**spec, "app": {**spec["app"], "directory": str(locations[spec["app"]["directory"]])},
                      "backup_root": str(root / "backup"), "staging_root": str(root / "stage")}
            return worker.inspect_jar_locations(mapped)
    return BatchEngine(store, Transport), artifact, Transport, locations


def test_every_preview_performs_fresh_discovery(managed_batch):
    batch, artifact, transport, _ = managed_batch
    target = [dict(server_id="s1", roots=["/data/site"])]
    first = batch.preview("site", artifact["id"], target)
    assert first["status"] == "ready"
    assert [row["directory"] for row in first["instances"]] == ["/data/site/pay-one"]
    transport.active = ["/data/site/pay-two"]
    second = batch.preview("site", artifact["id"], target)
    assert second["status"] == "ready"
    assert [row["directory"] for row in second["instances"]] == ["/data/site/pay-two"]
    assert transport.discoveries == 2


def test_duplicate_or_unrecognized_selected_instances_create_no_jobs(managed_batch):
    batch, artifact, _, _ = managed_batch
    plan = batch.preview("site", artifact["id"], [dict(server_id="s1", roots=["/data/site"])])
    chosen = plan["instances"][0]["id"]
    with pytest.raises(ValueError, match="不重复"):
        batch.create_jobs(plan["id"], [chosen, chosen])
    with pytest.raises(ValueError, match="未识别或不属于"):
        batch.create_jobs(plan["id"], ["unknown-instance"])
    assert not batch.store.jobs()


def test_unknown_material_has_no_executable_target(managed_batch, tmp_path):
    batch, _, _, _ = managed_batch
    source = tmp_path / "unrecognized-1.0.0.jar"
    write_jar(source, artifact="unrecognized", version="1.0.0")
    artifact = batch.engine.ingest(source)
    plan = batch.preview("site", artifact["id"], [dict(server_id="s1", roots=["/data/site"])])
    assert plan["status"] == "needs_attention" and plan["unmatched"]
    with pytest.raises(ValueError, match="至少一个"):
        batch.create_jobs(plan["id"])
    assert not batch.store.jobs()


def test_duplicate_host_alias_is_rejected_before_scanning():
    project = Project(id="site", name="synthetic", servers=[Server(id="a", host="192.0.2.10"), Server(id="b", host="192.0.2.10")])
    with pytest.raises(ValueError, match="多个服务器别名"):
        normalize_targets(project, [dict(server_id="a", roots=["/data/site"]), dict(server_id="b", roots=["/data/site"])], "ssh")


def test_batch_ignores_old_fixed_jar_name_and_directory_settings(managed_batch):
    from field_deploy.models import Application
    batch, artifact, _, _ = managed_batch
    project = Project.model_validate(batch.store.project("site"))
    project.applications.append(Application(id="configured-pay", name="payment", module_id="payment", server_id="s1",
        directory="/data/site/pay-one", jar_directory="old-fixed/lib", jar_target="unrelated.jar"))
    project.module_dictionary = [dict(id="payment", name="payment")]
    batch.store.save_project(project)
    plan = batch.preview("site", artifact["id"], [dict(server_id="s1", roots=["/data/site"])])
    assert plan["status"] == "ready"
    row = plan["instances"][0]
    assert row["source_application_id"] == "configured-pay"
    assert row["files"] == ["target/lib/payment-2.0.0.jar"]
    _, target, _ = batch.engine.target("site", row["application_id"])
    assert target.jar_directory == target.jar_target == ""


def test_resource_only_product_is_inspected_and_gets_confirmed_receipt(managed_batch, tmp_path):
    batch, _, _, locations = managed_batch
    app = locations["/data/site/pay-one"]
    (app / "target/classes").mkdir()
    (app / "target/classes/runtime.properties").write_bytes(b"old")
    archive_path = tmp_path / "resources.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("pay-one/target/classes/runtime.properties", b"new")
    artifact = batch.engine.ingest(archive_path)
    plan = batch.preview("site", artifact["id"], [dict(server_id="s1", roots=["/data/site"])])
    assert plan["status"] == "ready"
    row = plan["instances"][0]
    assert row["plan_id"]
    assert row["backup_files"] == ["target/classes/runtime.properties"]
    receipt = batch.store.deployment_plan(row["plan_id"])
    assert receipt["resolution"]["existing"][0]["sha256"] == worker.digest(app / "target/classes/runtime.properties")


def test_target_named_ancestor_outside_scope_does_not_hide_lib_application(tmp_path):
    scope = native_path(tmp_path) / "target/business"
    app = scope / "payment"
    (app / "lib").mkdir(parents=True)
    write_jar(app / "lib/payment-1.0.0.jar", artifact="payment", version="1.0.0")
    result = worker.discover_applications(dict(roots=[str(scope)]))
    assert [row["directory"] for row in result["instances"]] == [str(app)]
