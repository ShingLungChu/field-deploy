"""Exercise release boundaries using a temporary checkout with synthetic files."""
from pathlib import Path
import subprocess

import pytest
from scripts import repository


@pytest.mark.parametrize("path", [
    ".work/build.log", "data/field-deploy.sqlite3", "examples/another.xlsx",
    "examples/customer/project.json", "tests/data/project.py", "releases/code.zip",
    "docs/credentials.pem", "dist/field-deploy.exe", "field_deploy/__pycache__/bad.py",
])
def test_reject_local_file_types(path):
    assert not repository.allowed(Path(path))


def test_git_inventory_rejects_forced_files_and_omits_untracked_docs(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    for name in repository.ROOT_FILES:
        (tmp_path / name).touch()
    (tmp_path / ".gitignore").write_text("/docs/*.local.json\n", encoding="utf8")
    (tmp_path / "examples").mkdir()
    for name in repository.EXAMPLES:
        (tmp_path / "examples" / name).touch()
    git("init", "-q")
    git("add", ".")
    (tmp_path / "docs").mkdir()
    report = tmp_path / "docs" / "report.json"
    report.touch()
    assert report not in repository.source_files(tmp_path)
    git("add", "docs/report.json")
    assert report in repository.source_files(tmp_path)
    (tmp_path / "docs" / "private.local.json").touch()
    git("add", "-f", "docs/private.local.json")
    with pytest.raises(ValueError, match="private.local.json"):
        repository.source_files(tmp_path)
