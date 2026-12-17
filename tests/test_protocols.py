import io
import json
import socket
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import paramiko
import pytest
from fastapi.testclient import TestClient

from field_deploy.api import create_app
from field_deploy.excel import export_workbook
from field_deploy.models import Server
from field_deploy.remote_agent import registration_ok
from field_deploy.transport import SSH, fingerprint


@pytest.mark.parametrize("trust", [True, False])
def test_ssh_verifies_key_before_sending_password(monkeypatch, trust):
    key = paramiko.RSAKey.generate(2048)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(5)
    port = listener.getsockname()[1]
    authenticated, finished = [], threading.Event()

    class ServerAuth(paramiko.ServerInterface):
        def get_allowed_auths(self, username):
            return "password"

        def check_auth_password(self, username, password):
            authenticated.append(username)
            return paramiko.AUTH_SUCCESSFUL

    def accept():
        transport = None
        try:
            conn, _ = listener.accept()
            transport = paramiko.Transport(conn)
            transport.add_server_key(key)
            transport.start_server(server=ServerAuth())
            finished.wait(5)
        except ConnectionResetError:
            # The client closes immediately when it rejects the server key.
            if trust:
                raise
        except (EOFError, paramiko.SSHException):
            pass
        finally:
            if transport:
                transport.close()
            listener.close()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()

    class FakeSFTP:
        def get_channel(self):
            return self
        def settimeout(self, value):
            pass

    monkeypatch.setattr(paramiko.SSHClient, "open_sftp", lambda _: FakeSFTP())
    server = Server(id="test", host="127.0.0.1", port=port, username="test-user", password="ephemeral-test", host_key=fingerprint(key) if trust else "SHA256:" + "a" * 43)
    try:
        if trust:
            with SSH(server):
                pass
            assert authenticated == ["test-user"]
        else:
            with pytest.raises(ValueError, match="指纹"):
                with SSH(server):
                    pass
            assert authenticated == []
    finally:
        finished.set()
        thread.join(timeout=6)


def test_nacos_matches_exact_healthy_instance_and_scope():
    requests = []
    response = {"hosts": [{"ip": "192.0.2.10", "port": 8080, "healthy": True, "enabled": True}]}
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(urlsplit(self.path))
            raw = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)
        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    config = dict(url=f"http://127.0.0.1:{server.server_port}/nacos", service="demo", namespace="namespace-id", group="GROUP", cluster="cluster-a", access_token="test-token", instance_ip="192.0.2.10", instance_port=8080)
    try:
        assert registration_ok(config, "unused-host", 9999)
        query = parse_qs(requests[0].query)
        assert requests[0].path == "/nacos/v1/ns/instance/list"
        assert query["namespaceId"] == ["namespace-id"]
        assert query["groupName"] == ["GROUP"]
        assert query["clusters"] == ["cluster-a"]
        response["hosts"][0]["healthy"] = False
        assert not registration_ok(config, "unused-host", 9999)
        response["hosts"][0]["healthy"] = True
        response["hosts"][0]["port"] = 18080
        assert not registration_ok(config, "unused-host", 9999)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_api_import_upload_and_confirmed_plan(tmp_path):
    app = create_app(tmp_path / "api", "test-token")
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer test-token"}
        assert client.post('/api/unlock', headers=headers, json={"passphrase": "temporary-master-passphrase"}).status_code == 200
        preview = client.post('/api/import/preview', headers=headers, files={"file": ("test.xlsx", export_workbook())}, data={"project_id": "demo", "name": "测试项目"})
        assert preview.status_code == 200, preview.text
        record = preview.json()
        assert record["project"]["servers"][0]["password"] == ""
        assert client.get('/api/state', headers=headers).json()["projects"] == []
        saved = client.post('/api/import/confirm', headers=headers, json={"import_token": record["import_token"]})
        assert saved.status_code == 200
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as z:
            z.writestr('lib/update.jar', 'test')
            z.writestr('config/site.yml', 'must not be deployed')
        upload = client.post('/api/artifacts', headers=headers, files={"file": ("patch.zip", archive.getvalue())})
        assert upload.status_code == 200, upload.text
        aid = upload.json()["id"]
        request = dict(project_id="demo", application_id="example-service", artifact_id=aid, mode="full")
        plan = client.post('/api/plan', headers=headers, json=request)
        assert plan.status_code == 200, plan.text
        assert plan.json()["files"] == ["lib/update.jar"]
        assert plan.json()["ignored"] == ["config/site.yml"]
        assert client.post('/api/deploy', headers=headers, json=request).status_code == 400
        request["confirmed"] = True
        # Missing credentials still block deployment before any SSH call.
        blocked = client.post('/api/deploy', headers=headers, json=request)
        assert blocked.status_code == 400
        assert "指纹" in blocked.json()["detail"]
