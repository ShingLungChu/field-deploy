"""Build the Linux runtime resource shipped inside the Windows executable bundle."""
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parents[1]


def prepare():
    wheels = ROOT / "wheelhouse"
    if not wheels.exists():
        wheels = ROOT / ".work/release-wheels/linux-cp311"
    if not list(wheels.glob("*.whl")):
        raise SystemExit("Missing Linux CPython 3.11 x86_64 wheelhouse; prepare it before building")
    destination = ROOT / ".work/linux-runtime.tar.gz"
    destination.parent.mkdir(exist_ok=True)
    with tarfile.open(destination, "w:gz") as archive:
        for path in (ROOT / "field_deploy").rglob("*"):
            if path.is_file() and path.suffix in {".py", ".html", ".css", ".js"} and "__pycache__" not in path.parts and "resources" not in path.parts:
                archive.add(path, arcname=path.relative_to(ROOT).as_posix(), recursive=False)
        for name in ("LICENSE", "requirements.lock", "scripts/install_linux.sh", "scripts/install_posix.sh"):
            archive.add(ROOT / name, arcname=name, recursive=False)
        for path in wheels.glob("*.whl"):
            archive.add(path, arcname="wheelhouse/" + path.name, recursive=False)
        for source, platform in (("macos-arm64-cp311", "darwin-arm64"), ("macos-x64-cp311", "darwin-x86_64")):
            dependencies = list((ROOT / ".work/release-wheels" / source).glob("*.whl"))
            if not dependencies:
                raise SystemExit("Missing macOS offline dependencies: " + source)
            for path in dependencies:
                archive.add(path, arcname="wheelhouse/" + platform + "/" + path.name, recursive=False)
    print(destination)


if __name__ == "__main__":
    prepare()
