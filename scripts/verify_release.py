"""Check the five archives, manifest and checksums without installing the packages."""
import hashlib
import json
import tarfile
import tomllib
import zipfile
from pathlib import PurePosixPath

from repository import ROOT, source_files


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    folder = ROOT / "releases"
    prefix = f"field-deploy-{version}-"
    suffixes = {"source.zip", "windows-x64.zip", "linux-x64-py311.tar.gz",
                "macos-arm64-py311.tar.gz", "macos-x64-py311.tar.gz"}
    manifest = json.loads((folder / f"release-manifest-{version}.json").read_text("utf-8"))
    records = manifest["artifacts"]
    require(manifest["version"] == version and len(records) == len(suffixes) and
            {item["filename"] for item in records} == {prefix + suffix for suffix in suffixes},
            "版本或五个发行文件名不符")
    sums = (folder / f"SHA256SUMS-{version}.txt").read_text("ascii").splitlines()
    source = {"field-deploy/" + path.relative_to(ROOT).as_posix() for path in source_files()}
    expected_wheels = {tuple(line.lower().replace("-", "_").split("=="))
                       for line in (ROOT / "requirements.lock").read_text().split()}
    for record in records:
        name = record["filename"]
        path = folder / name
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        require(record["bytes"] == path.stat().st_size and record["sha256"] == digest and
                f"{digest}  {name}" in sums, f"{name} 校验失败")
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                files = set(archive.namelist())
                require(archive.testzip() is None, f"{name} ZIP 数据损坏")
                if name.endswith("-source.zip"):
                    require(files == source, "源码清单与压缩包不一致")
                else:
                    require({"field-deploy/field-deploy.exe", "field-deploy/start-workbench.cmd",
                             "field-deploy/_internal/field_deploy/resources/linux-runtime.tar.gz"} <= files,
                            "Windows 包缺少程序或离线资源")
        else:
            with tarfile.open(path, "r:gz") as archive:
                files = set(archive.getnames())
                require(all(m.isfile() for m in archive), f"{name} 存在非常规文件")
            wheels = {p for p in files if p.startswith("field-deploy/wheelhouse/") and p.endswith(".whl")}
            pairs = {tuple(PurePosixPath(p).name.lower().split("-")[:2]) for p in wheels}
            require(pairs == expected_wheels and len(wheels) == len(pairs), f"{name} 依赖与锁文件不符")
            require(files - wheels == source, f"{name} 源码清单不一致")
        require({"field-deploy/LICENSE", "field-deploy/README.md", "field-deploy/dev_build.md"} <= files,
                f"{name} 缺少许可或说明")
        for file in files:
            parts = PurePosixPath(file).parts
            require(parts and parts[0] == "field-deploy" and ".." not in parts and
                    not {".git", ".work", ".venv", "data", "logs", "error-logs"}.intersection(parts)
                    and not file.endswith((".db", ".sqlite3", ".ndjson", ".env")), f"{name} 包含非发布内容")
        print("Verified", name)


if __name__ == "__main__":
    verify()
