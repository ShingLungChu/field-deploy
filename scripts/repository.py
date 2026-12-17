"""Shared inventory for Git checks and source packaging. Requires Python 3.11+."""
from __future__ import annotations

import json
import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROOT_FILES = set("""
.editorconfig .gitignore .gitattributes AGENTS.md CONTRIBUTING.md LICENSE README.md
SECURITY.md dev_build.md pyproject.toml requirements.txt requirements.lock requirements-dev.txt run.py
""".split())
EXAMPLES = {"project.json", "deploy.json", "demo-incremental.zip",
            "服务器服务信息表_模板.xlsx", "错误诊断报告_示例.log"}
TYPES = {
    ".github": {".md", ".yml", ".yaml"},
    "field_deploy": {".py", ".html", ".js", ".css"},
    "scripts": {".sh", ".py", ".ps1", ".cmd"},
    "tests": {".py", ".cjs", ".mjs"},
    "docs": {".md", ".png", ".json"},
}


def allowed(path: Path) -> bool:
    if path.as_posix() in ROOT_FILES or path.as_posix() == ".github/CODEOWNERS":
        return True
    if len(path.parts) < 2 or any(p in {"__pycache__", ".git", "data", ".work", ".env"}
                                 for p in path.parts):
        return False
    if path.parts[0] == "examples":
        return len(path.parts) == 2 and path.name in EXAMPLES
    return path.suffix in TYPES.get(path.parts[0], set())


def git_paths(root, *options):
    data = subprocess.check_output(["git", "ls-files", "-z", *options], cwd=root)
    return {Path(name) for name in data.decode("utf-8").split("\0") if name}


def source_files(root=ROOT):
    required = {Path(name) for name in ROOT_FILES} | {Path("examples", name) for name in EXAMPLES}
    if (root / ".git").exists():
        files = git_paths(root, "--cached")
        rejected = git_paths(root, "--cached", "--ignored", "--exclude-per-directory=.gitignore")
        rejected.update(p for p in files if not allowed(p))
        if rejected:
            raise ValueError("提交中包含本地文件或未登记的文件类型：" + ", ".join(map(str, sorted(rejected))))
    else:
        # A source ZIP has no Git index. Restrict the scan to distribution directories.
        files = required | {p.relative_to(root) for folder in (*TYPES, "examples")
                            for p in (root / folder).rglob("*") if p.is_file() and allowed(p.relative_to(root))}
    if required - files:
        raise ValueError("缺少必需文件：" + ", ".join(map(str, sorted(required - files))))
    result = []
    for path in sorted(files):
        absolute = root / path
        if not absolute.is_file() or absolute.resolve() != absolute:
            raise ValueError(f"文件缺失或链接不允许打包：{path}")
        result.append(absolute)
    return result


def check(root=ROOT):
    files = source_files(root)
    for path in files:
        if path.suffix in {".xlsx", ".zip", ".png"}:
            continue
        text = path.read_bytes().decode("utf-8")
        if path.suffix == ".sh" and "\r" in text:
            raise ValueError(f"Shell 脚本必须使用 LF：{path.name}")
        if re.search(r"-----BEGIN (?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----"
                     r"|\b(?:github_pat_|gh[pousr]_)[A-Za-z0-9_]{30,}", text):
            raise ValueError(f"检测到疑似私钥或访问令牌：{path.relative_to(root)}")
    project = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]
    direct = set((root / "requirements.txt").read_text().split())
    locked = set((root / "requirements.lock").read_text().split())
    if set(project["dependencies"]) != direct or not direct <= locked:
        raise ValueError("请同步 pyproject.toml、requirements.txt 和 requirements.lock")
    demo = json.loads((root / "examples/project.json").read_text("utf-8"))
    if any(s.get("password") or s["host"] != "192.0.2.10" for s in demo["servers"]):
        raise ValueError("示例项目必须使用演示地址并留空密码")
    print(f"Checked {len(files)} files for Field Deploy {project['version']}")


if __name__ == "__main__":
    check()
