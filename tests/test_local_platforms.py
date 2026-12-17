"""Platform gates only: no worker, application, socket or shell is started."""
import sys

import pytest

from field_deploy.engine import Engine
from field_deploy.models import Application, Project, Server
from field_deploy.store import Store, native_path
from field_deploy.transport import LocalTransport


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_engine_and_transport_agree_on_local_platform_support(tmp_path, monkeypatch, platform):
    store = Store(native_path(tmp_path) / "data")
    store.unlock("sandbox-platform-passphrase")
    server = Server(id="local", host="192.0.2.10")
    store.save_project(Project(id="site", name="平台检查", servers=[server], applications=[
        Application(id="demo", name="Demo", server_id="local", directory="/Users/operator/apps/demo")]))
    engine = Engine(store, lambda *_: pytest.fail("platform gate must not connect SSH"))
    monkeypatch.setattr(sys, "platform", platform)
    if platform == "win32":
        with pytest.raises(ValueError, match="Windows"):
            LocalTransport(server)
        with pytest.raises(ValueError, match="Windows"):
            engine.create_job("monitor", "site", "demo", restart=False, execution="local")
        assert not store.jobs()
    else:
        transport = LocalTransport(server)
        assert transport.__enter__() is transport
        job = engine.create_job("monitor", "site", "demo", restart=False, execution="local")
        assert job["execution"] == "local" and job["status"] == "queued"
