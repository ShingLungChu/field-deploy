"""Directory uploads use sandbox files and direct endpoints, never a server."""
import io
import zipfile
from pathlib import Path

import pytest

from field_deploy import cli
from field_deploy.store import Store, native_path
from field_deploy.engine import Engine
from field_deploy import materials


def jar_bytes():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
    return stream.getvalue()


def test_cli_upload_directory_keeps_target_and_multiple_jars(tmp_path, monkeypatch):
    root = native_path(tmp_path)
    folder = root / "target"
    (folder / "lib").mkdir(parents=True)
    (folder / "lib/a.jar").write_bytes(jar_bytes())
    (folder / "lib/b.jar").write_bytes(jar_bytes())
    (folder / "runtime.txt").write_text("runtime resource")
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE", "sandbox-master-passphrase")
    outputs = []
    monkeypatch.setattr(cli, "output", outputs.append)
    cli.main(["--data-dir", str(root / "client-data"), "upload", str(folder)])
    result = outputs[0]
    assert result["filename"] == "target.zip"
    assert {item["path"] for item in result["files"]} == {"target/lib/a.jar", "target/lib/b.jar", "target/runtime.txt"}
    store = Store(root / "client-data")
    with zipfile.ZipFile(store.artifact(result["id"])["path"]) as archive:
        assert archive.read("target/runtime.txt") == b"runtime resource"
    assert not list((root / "client-data/uploads").iterdir())


@pytest.fixture
def engine(tmp_path):
    store = Store(native_path(tmp_path) / "client-data")
    store.unlock("sandbox-master-passphrase")
    return Engine(store)


def test_upload_directory_endpoint_streams_many_files_and_closes_them(engine, monkeypatch):
    import field_deploy.api as api
    from starlette.datastructures import UploadFile, FormData
    app = api.create_app(engine.store.root)
    endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", "") == "/api/artifacts/directory")
    files = [UploadFile(io.BytesIO(jar_bytes()), filename="target/lib/a.jar"),
             UploadFile(io.BytesIO(jar_bytes()), filename="target/lib/b.jar"),
             *[UploadFile(io.BytesIO(b"asset"), filename=f"target/classes/resource-{i}.txt") for i in range(1001)]]
    for upload in files:
        upload.file._rolled = False  # Same in-memory branch as real spooled uploads.
    form = FormData([("files", file) for file in files])
    options = {}
    class FormContext:
        async def __aenter__(self): return form
        async def __aexit__(self, *args): await form.close()
    class Request:
        async def stream(self):
            yield b""
        def form(self, **kwargs):
            options.update(kwargs)
            return FormContext()
    async def direct_thread(function, *args): return function(*args)
    monkeypatch.setattr(api, "run_in_threadpool", direct_thread)
    coroutine = endpoint(Request())
    with pytest.raises(StopIteration) as done:
        coroutine.send(None)
    result = done.value.value
    assert len(result["files"]) == 1003
    assert options["max_files"] == materials.MAX_FILES
    assert all(upload.file.closed for upload in files)
    assert not list((engine.store.root / "uploads").iterdir())


@pytest.mark.parametrize("names", [
    ["target/../outside.jar"], ["/outside.jar"], ["target\\lib\\a.jar"],
    ["a.jar"], ["target//a.jar"], ["target/./a.jar"],
    ["target/a.jar", "other/b.jar"], ["target/a.jar", "target/a.jar"],
    ["target/lib", "target/lib/a.jar"], ["target/lib/a.jar", "target/lib"],
])
def test_directory_paths_rejected_and_temporary_archive_cleaned(engine, names):
    from starlette.datastructures import UploadFile
    uploads = [UploadFile(io.BytesIO(b"file"), filename=name) for name in names]
    with pytest.raises(ValueError):
        materials.ingest_uploaded_directory(engine, uploads)
    assert not engine.store.artifacts()
    assert not list((engine.store.root / "uploads").iterdir())


def test_directory_limit_counts_all_file_bytes_not_compressed_size(engine, monkeypatch):
    from starlette.datastructures import UploadFile
    monkeypatch.setattr(materials, "MAX_UPLOAD", 100)
    uploads = [UploadFile(io.BytesIO(b"x" * 60), filename="target/a.txt"), UploadFile(io.BytesIO(b"x" * 60), filename="target/b.txt")]
    with pytest.raises(ValueError, match="总大小"):
        materials.ingest_uploaded_directory(engine, uploads)
    assert not engine.store.artifacts()
    assert not list((engine.store.root / "uploads").iterdir())


def test_directory_file_count_limit(engine, monkeypatch):
    from starlette.datastructures import UploadFile
    monkeypatch.setattr(materials, "MAX_FILES", 1)
    with pytest.raises(ValueError, match="数量"):
        materials.ingest_uploaded_directory(engine, [UploadFile(io.BytesIO(b"x"), filename="target/a.txt"), UploadFile(io.BytesIO(b"y"), filename="target/b.txt")])


def test_directory_cannot_contain_local_tool_data(engine):
    with pytest.raises(ValueError, match="不能包含工具 data"):
        materials.ingest_directory(engine, engine.store.root.parent)


def test_directory_rejects_reparse_point_before_opening(engine, tmp_path, monkeypatch):
    folder = native_path(tmp_path) / "target"
    folder.mkdir()
    (folder / "linked.jar").write_bytes(jar_bytes())
    original = Path.lstat
    class Reparse:
        st_mode = 0o100644
        st_file_attributes = 0x400
    def mocked_status(path):
        return Reparse() if path.name == "linked.jar" else original(path)
    monkeypatch.setattr(Path, "lstat", mocked_status)
    with pytest.raises(ValueError, match="重解析点"):
        materials.ingest_directory(engine, folder)
    assert not engine.store.artifacts()


def test_empty_directory_is_actionable_error(engine, tmp_path):
    folder = native_path(tmp_path) / "empty-target"
    folder.mkdir()
    with pytest.raises(ValueError, match="没有可上传文件"):
        materials.ingest_directory(engine, folder)


def test_cli_jar_targets_passed_to_planner(tmp_path, monkeypatch):
    root = native_path(tmp_path)
    target_map = root / "targets.json"
    target_map.write_text('{"new.jar": "target/lib/new.jar"}')
    calls = []
    monkeypatch.setenv("FIELD_DEPLOY_PASSPHRASE", "sandbox-master-passphrase")
    monkeypatch.setattr(Engine, "preview", lambda self, *args, **kwargs: calls.append((args, kwargs)) or {})
    monkeypatch.setattr(cli, "output", lambda result: None)
    cli.main(["--data-dir", str(root / "client-data"), "plan", "site", "app", "artifact", "--mode", "incremental", "--jar-targets", str(target_map)])
    assert calls[0][1]["jar_targets"] == {"new.jar": "target/lib/new.jar"}


def test_directory_receive_limit_stops_parser_and_closes_partial_files(engine, monkeypatch):
    import field_deploy.api as api
    import starlette.formparsers as formparsers
    from starlette.requests import Request
    from starlette.exceptions import HTTPException
    app = api.create_app(engine.store.root)
    endpoint = next(route.endpoint for route in app.routes if getattr(route, "path", "") == "/api/artifacts/directory")
    monkeypatch.setattr(api, "MAX_UPLOAD", 256)
    monkeypatch.setattr(api, "DIRECTORY_MULTIPART_ALLOWANCE", 128, raising=False)
    chunks = [b'--sandbox\r\nContent-Disposition: form-data; name="files"; filename="target/a.txt"\r\n\r\n' + b'x' * 16,
              b'x' * 512, b'\r\n--sandbox--\r\n']
    async def receive():
        chunk = chunks.pop(0)
        return {"type": "http.request", "body": chunk, "more_body": bool(chunks)}
    request = Request({"type": "http", "method": "POST", "path": "/api/artifacts/directory", "app": app,
                       "headers": [(b"content-type", b"multipart/form-data; boundary=sandbox")]}, receive)
    spooled = []
    original = formparsers.SpooledTemporaryFile
    def record_spool(*args, **kwargs):
        file = original(*args, **kwargs)
        spooled.append(file)
        return file
    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", record_spool)
    async def direct_thread(function, *args): return function(*args)
    monkeypatch.setattr(api, "run_in_threadpool", direct_thread)
    coroutine = endpoint(request)
    with pytest.raises(HTTPException) as error:
        coroutine.send(None)
    assert error.value.status_code == 400
    assert "上传大小超限" in error.value.detail
    assert len(chunks) == 1  # No further body is received after the limit.
    assert spooled and all(file.closed for file in spooled)
    assert not engine.store.artifacts()
    assert not (engine.store.root / "uploads").exists()
