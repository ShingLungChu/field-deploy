"""Fetch the CPython 3.11 dependency sets used by the offline installers."""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = {
    "linux-cp311": ["manylinux_2_28_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64"],
    "macos-arm64-cp311": ["macosx_11_0_arm64"],
    "macos-x64-cp311": ["macosx_10_15_x86_64"],
}


def download(folder):
    command = [sys.executable, "-m", "pip", "download", "--only-binary=:all:",
               "--implementation", "cp", "--python-version", "3.11", "--abi", "cp311",
               "--dest", f".work/release-wheels/{folder}", "-r", "requirements.lock"]
    for platform in PLATFORMS[folder]:
        command.extend(["--platform", platform])
    subprocess.run(command, cwd=ROOT, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=PLATFORMS, help="Download one target (default: all)")
    args = parser.parse_args()
    for name in ([args.target] if args.target else PLATFORMS):
        download(name)
