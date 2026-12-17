"""Portable encrypted project snapshots and reviewable POSIX command sets."""
from __future__ import annotations

import json
import hashlib
import re
import shlex
import shutil
import tarfile
import uuid
import zipfile
from pathlib import Path
from typing import Literal

from pydantic import Field

from .engine import Engine
from .models import Model, Project, identifier
from .remote_agent import digest, backup_preview
from .store import Store, now
from . import __version__


class OfflineCommand(Model):
    application_id: str
    action: Literal["deploy", "restart", "monitor", "logs"] = "logs"
    artifact_id: str = ""
    mode: Literal["incremental", "full"] = "incremental"
    restart: bool = True
    business_policy: Literal["keep", "replace"] = "keep"
    bin_policy: Literal["keep", "merge"] = "keep"
    jar_choices: dict[str, str] = Field(default_factory=dict)
    jar_targets: dict[str, str] = Field(default_factory=dict)


class OfflineRequest(Model):
    project_id: str
    commands: list[OfflineCommand] = Field(min_length=1)


def project_digest(store, project_id):
    with store.db() as db:
        row = db.execute("SELECT data FROM projects WHERE id=?", (project_id,)).fetchone()
    if not row:
        raise ValueError("离线项目不存在")
    return hashlib.sha256(row[0].encode("utf-8")).hexdigest()


def validate_commands(store, request, batch_id=""):
    """Validate the complete batch before any host can be changed."""
    engine = Engine(store)
    planned, seen = [], set()
    for command in request.commands:
        project, app, server = engine.target(request.project_id, command.application_id)
        key = (server.host, server.port, app.directory, command.action,
               app.log_path if command.action == "logs" else "")
        if key in seen:
            raise ValueError("命令集中同一目录有重复操作；部署/重启只选择源配置，日志采集按路径去重")
        seen.add(key)
        if app.source_app_id and command.action != "logs":
            raise ValueError("日志副本只能执行日志采集")
        plan = engine.plan(project.id, app.id, command.artifact_id, command.mode, command.business_policy, command.bin_policy) if command.action == "deploy" else {}
        if plan and batch_id:
            plan["backup"] = backup_preview(project.backup_root, server.id, app.name, batch_id)
        planned.append(dict(**command.model_dump(), server_id=server.id, host=server.host,
                            directory=app.directory, log_path=app.log_path, plan=plan))
    return planned


def copy_runtime(destination):
    packaged = Path(__file__).with_name("resources") / "linux-runtime.tar.gz"
    if packaged.is_file():
        with tarfile.open(packaged) as archive:
            # This is our bundled runtime, still restrict members before extraction.
            for member in archive.getmembers():
                target = (destination / member.name).resolve()
                if destination.resolve() not in target.parents or not (member.isfile() or member.isdir()):
                    raise ValueError("离线运行资源包含非法路径")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(member) as source, target.open("xb") as output:
                        shutil.copyfileobj(source, output)
        return
    root = Path(__file__).resolve().parents[1]
    wheels = root / "wheelhouse"
    if not wheels.exists():
        wheels = root / ".work/release-wheels/linux-cp311"
    if not list(wheels.rglob("*.whl")):
        raise ValueError("缺少离线依赖，请使用包含目标平台运行资源的完整发行包")
    shutil.copytree(root / "field_deploy", destination / "field_deploy",
                    ignore=shutil.ignore_patterns("__pycache__", "resources", "*.pyc"))
    shutil.copytree(wheels, destination / "wheelhouse")
    for source_name, platform_name in (("macos-arm64-cp311", "darwin-arm64"), ("macos-x64-cp311", "darwin-x86_64")):
        additional = root / ".work/release-wheels" / source_name
        target = destination / "wheelhouse" / platform_name
        if additional.is_dir() and not target.exists():
            shutil.copytree(additional, target)
    for name in ("requirements.lock", "LICENSE"):
        shutil.copyfile(root / name, destination / name)
    (destination / "scripts").mkdir()
    shutil.copyfile(root / "scripts/install_linux.sh", destination / "scripts/install_linux.sh")
    shutil.copyfile(root / "scripts/install_posix.sh", destination / "scripts/install_posix.sh")


CLI_SH = '''#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd -- "$ROOT"
PYTHON="${FIELD_DEPLOY_PYTHON:-python3.11}"
PYTHON="$("$PYTHON" -c 'import sys; print(sys.executable)')"
"$PYTHON" verify.py
RUNTIME_CHECK='import sys; assert sys.version_info >= (3,11); from cryptography.hazmat.primitives.ciphers import Cipher; import paramiko,fastapi,uvicorn,openpyxl,multipart'
if [[ -n "${FIELD_DEPLOY_PYTHON:-}" ]] && "$PYTHON" -c "$RUNTIME_CHECK" >/dev/null 2>&1; then
  RUNTIME_PYTHON="$PYTHON"
else
  if [[ ! -x runtime/.venv/bin/python ]] || ! runtime/.venv/bin/python -c "$RUNTIME_CHECK" >/dev/null 2>&1; then
    bash runtime/scripts/install_posix.sh
  fi
  RUNTIME_PYTHON="$ROOT/runtime/.venv/bin/python"
fi
cd -- "$ROOT/runtime"
exec "$RUNTIME_PYTHON" -m field_deploy --data-dir "$ROOT/data" "$@"
'''

VERIFY_PY = '''import hashlib, json
from pathlib import Path
root = Path(__file__).resolve().parent
for name, expected in json.loads((root / "checksums.json").read_text(encoding="utf-8")).items():
    path = (root / name).resolve()
    if root not in path.parents or not path.is_file():
        raise SystemExit("离线文件缺失或路径异常: " + name)
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise SystemExit("离线文件校验失败，请重新导出: " + name)
print("离线物料与运行资源 SHA256 校验通过")
'''


def export_bundle(store: Store, request: OfflineRequest):
    store.require_vault()
    project = Project.model_validate(store.project(request.project_id))
    reference = uuid.uuid4().hex
    bundle_id = "offline-" + reference
    batch_id = reference if sum(c.action == "deploy" for c in request.commands) > 1 else ""
    commands = validate_commands(store, request, batch_id)
    output = store.root / "offline" / bundle_id
    output.mkdir(parents=True, mode=0o700)
    try:
        snapshot = Store(output / "data")
        # Copy encrypted values and their original KDF metadata/context IDs unchanged.
        with store.db() as source, snapshot.db() as target:
            for row in source.execute("SELECT * FROM meta"):
                target.execute("INSERT INTO meta VALUES (?,?)", tuple(row))
            row = source.execute("SELECT * FROM projects WHERE id=?", (project.id,)).fetchone()
            target.execute("INSERT INTO projects VALUES (?,?)", tuple(row))
            for record in source.execute("SELECT * FROM business_versions WHERE project_id=?", (project.id,)):
                target.execute("INSERT INTO business_versions VALUES (?,?,?,?,?,?,?,?)", tuple(record))
        for artifact_id in {c.artifact_id for c in request.commands if c.action == "deploy"}:
            artifact = store.artifact(artifact_id)
            if digest(artifact["path"]) != artifact["sha256"]:
                raise ValueError("物料已发生变化，请重新上传后导出")
            relative = Path("artifacts") / artifact_id / artifact["filename"]
            destination = snapshot.root / relative
            destination.parent.mkdir(parents=True, mode=0o700)
            shutil.copyfile(artifact["path"], destination)
            if digest(destination) != artifact["sha256"]:
                raise ValueError("离线物料复制校验失败")
            artifact["path"] = relative.as_posix()
            snapshot.put_artifact(artifact)
        # Rebuild from the captured snapshot, so a concurrent editor cannot mix
        # a newer project definition into an older command plan.
        commands = validate_commands(snapshot, request, batch_id)
        copy_runtime(output / "runtime")
        manifest = dict(version=1, created_at=now(), project_id=project.id, project_sha256=project_digest(snapshot, project.id), commands=commands)
        if batch_id:
            manifest["batch_id"] = batch_id
        (output / "commands.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (output / "cli.sh").write_text(CLI_SH, encoding="utf-8", newline="\n")
        (output / "verify.py").write_text(VERIFY_PY, encoding="utf-8", newline="\n")
        scripts = []
        for server_id in sorted({c["server_id"] for c in commands}):
            identifier(server_id)
            for execution in ("local", "ssh"):
                name = f"run-{server_id}-{execution}.sh"
                text = ('#!/usr/bin/env bash\nset -euo pipefail\n'
                        'ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"\n'
                        f'exec bash "$ROOT/cli.sh" offline-run "$ROOT/commands.json" --server {shlex.quote(server_id)} --execution {execution} "$@"\n')
                (output / name).write_text(text, encoding="utf-8", newline="\n")
                scripts.append(name)
        (output / "README.txt").write_text(
            f"离线执行包 / Field Deploy {__version__}\n\n"
            "部署时每个应用单独备份，目录格式为 机器编号-应用名-YYYYMMDDHHmiss-批次ID或任务ID。实际路径见任务详情。\n"
            "目标环境：Linux/macOS，Python 3.11（含 venv/pip），bash。安装器按操作系统和架构选择离线依赖。\n"
            "将整个目录复制到目标服务器并解压，核对 commands.json，然后执行 bash run-<服务器标识>-local.sh。\n"
            "local 在当前机器上直接操作配置目录，不连接 SSH。请核实所在服务器。\n"
            "ssh 脚本适用于跳板机，需要提前保存通过测试的指纹与凭据。\n"
            "首次自动安装包内匹配的运行依赖；缺少当前平台依赖时停止，可用 FIELD_DEPLOY_WHEELHOUSE 指定匹配的离线依赖。\n"
            "也可用 FIELD_DEPLOY_PYTHON 指定已备妥依赖的 Python 3.11+；输入 Windows 端相同主口令，核对计划后输入服务器标识确认。\n"
            "非交互场景可传 --yes，表示已核对目标服务器及完整计划；主口令应通过受控环境提供。\n"
            "任一命令失败即停止，完成记录位于 data/field-deploy.sqlite3，错误报告在 data/error-logs/。\n"
            "采集日志在 data/logs/。保留任务状态；重复执行同一命令集不会自动重放已完成的步骤。\n"
            "如需重新部署，请重新导出；失败后先用 cli.sh jobs/errors 排查，不能盲目重试。\n"
            "全量发布按已选策略处理业务包与 bin，config 保留。非业务 JAR 按新包清单更新，旧版只留备份。\n"
            "业务版本可用 bash cli.sh business-versions <项目> <应用> --output versions.xlsx 导出。\n"
            "commands.json 为执行计划，data 中的数据库包含加密凭据，不应公开分享。\n",
            encoding="utf-8")
        # Database and execution state are mutable. Immutable resources and materials are verified at every launch.
        checks = {p.relative_to(output).as_posix(): digest(p) for p in output.rglob("*") if p.is_file() and p != snapshot.path}
        (output / "checksums.json").write_text(json.dumps(checks, indent=2), encoding="utf-8")
        archive_path = output.with_suffix(".zip")
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in output.rglob("*"):
                if path.is_file():
                    archive.write(path, Path(bundle_id) / path.relative_to(output))
        return dict(id=bundle_id, batch_id=batch_id, directory=str(output), archive=str(archive_path), scripts=scripts,
                    commands=commands, sha256=digest(archive_path))
    except Exception:
        shutil.rmtree(output)
        output.with_suffix(".zip").unlink(missing_ok=True)
        raise


def run_bundle(store, file, server_id, execution, confirmed=False, engine_factory=Engine):
    from .diagnostics import console_summary
    manifest = json.loads(Path(file).read_text(encoding="utf-8"))
    if manifest.get("version") != 1:
        raise ValueError("不支持的离线命令集版本")
    if project_digest(store, manifest["project_id"]) != manifest.get("project_sha256"):
        raise ValueError("项目元数据或凭据与导出快照不一致，请重新导出离线包")
    commands = [OfflineCommand.model_validate({k: v for k, v in c.items() if k in OfflineCommand.model_fields})
                for c in manifest["commands"] if c["server_id"] == server_id]
    if not commands:
        raise ValueError("该服务器没有可执行命令")
    request = OfflineRequest(project_id=manifest["project_id"], commands=commands)
    batch_id = manifest.get("batch_id", "")
    if not isinstance(batch_id, str) or (batch_id and not re.fullmatch(r"[0-9a-f]{32}", batch_id)):
        raise ValueError("离线命令集的批次编号不正确，请重新导出")
    planned = validate_commands(store, request, batch_id)
    original = [c for c in manifest["commands"] if c["server_id"] == server_id]
    if planned != original:
        raise ValueError("项目配置或物料与导出计划不一致，请重新导出离线包")
    engine = engine_factory(store)
    resolved_plans = {}
    for item in planned:
        _, _, server = engine.target(request.project_id, item["application_id"], True)
        if execution == "ssh" and not (server.username and server.password and server.host_key):
            raise ValueError("SSH 执行前需补齐登录凭据并测试保存主机指纹")
        if item["action"] == "deploy":
            print("备份目录格式　" + item["plan"]["backup"])
            artifact = store.artifact(item["artifact_id"])
            if digest(artifact["path"]) != artifact["sha256"]:
                raise ValueError("物料校验失败；批次未开始")
            if item["plan"].get("needs_jar_resolution"):
                policies = {k: item[k] for k in ("business_policy", "bin_policy")} if item["mode"] == "full" else {}
                choices = dict(item.get("jar_choices", {}))
                targets = dict(item.get("jar_targets", {}))
                preview = engine.preview(request.project_id, item["application_id"], item["artifact_id"], item["mode"], execution, choices, targets, **policies)
                if preview.get("jar_unresolved"):
                    print(json.dumps(preview, ensure_ascii=False, indent=2))
                    if confirmed:
                        raise ValueError("JAR 模块关联不明确；--yes 不会自动选择旧文件。请交互执行或填写命令集中的 jar_choices / jar_targets 后重新导出")
                    inventory = {row["path"] for row in preview["jar_inventory"]}
                    for row in preview["jar_unresolved"]:
                        selected = input("请选择 " + row["source"] + " 对应旧 JAR 的相对路径；新增使用 new:目标相对路径：").strip()
                        if selected.startswith("new:"):
                            targets[row["source"]] = selected[4:]
                            choices.pop(row["source"], None)
                        elif selected not in inventory:
                            raise ValueError("选择的旧 JAR 不在探测结果中；批次未开始")
                        else:
                            choices[row["source"]] = selected
                            targets.pop(row["source"], None)
                    preview = engine.preview(request.project_id, item["application_id"], item["artifact_id"], item["mode"], execution, choices, targets, **policies)
                if not preview.get("plan_id"):
                    raise ValueError("JAR 替换位置尚未明确；批次未开始")
                resolved_plans[item["application_id"]] = preview["plan_id"]
                if policies:
                    print(json.dumps({key: preview[key] for key in ("warnings", "business_before", "business_incoming", "business_skipped", "removed_files")}, ensure_ascii=False, indent=2))
                print(json.dumps({"应用根目录": preview["target"], "JAR映射": preview["jar_mappings"], "备份文件": preview["backup_files"]}, ensure_ascii=False, indent=2))
        print(f"{item['action']} | {server_id} ({item['host']}) | {item['directory']} | {item['log_path']} | {item['mode']}")
    print("执行方式：" + ("当前 Linux/macOS 主机本机；请核实所在机器" if execution == "local" else "SSH 连接配置的服务器"))
    if not confirmed and input(f"确认上述计划后输入服务器标识 {server_id}：").strip() != server_id:
        raise ValueError("目标服务器未确认，未执行任何命令")
    key = f"offline:{digest(file)}:{server_id}"
    with store.db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS offline_runs (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
        # This record persists across process interruption and blocks accidental replay.
        try:
            db.execute("INSERT INTO offline_runs VALUES (?, 'running')", (key,))
        except Exception as exc:
            import sqlite3
            if isinstance(exc, sqlite3.IntegrityError):
                raise ValueError("此命令集已执行或中断；请查看 jobs/errors。确认现场状态后重新导出，不自动重放") from exc
            raise
    results = []
    try:
        for command in commands:
            extra = {"plan_id": resolved_plans[command.application_id]} if command.action == "deploy" and command.application_id in resolved_plans else {}
            if command.action == "deploy" and batch_id:
                extra["batch_id"] = batch_id
            if command.action == "deploy" and command.mode == "full":
                extra.update(business_policy=command.business_policy, bin_policy=command.bin_policy)
            job = engine.create_job(command.action, request.project_id, command.application_id,
                                    command.artifact_id, command.mode, command.restart if command.action == "deploy" else False, execution, **extra)
            result = engine.run(job["id"], lambda event: print(f"[{event['at']}] {event['stage']}：{event['message']}", flush=True))
            results.append(result)
            if result["status"] != "succeeded":
                if result.get("diagnostic"):
                    print(console_summary(result["diagnostic"]))
                raise RuntimeError("离线命令集已停止：任务 " + job["id"] + " 失败，请检查 data/error-logs")
    except BaseException:
        with store.db() as db:
            db.execute("UPDATE offline_runs SET state='failed' WHERE id=?", (key,))
        raise
    with store.db() as db:
        db.execute("UPDATE offline_runs SET state='succeeded' WHERE id=?", (key,))
    return results
