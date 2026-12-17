"""Portable batch scan requests and sequential execution through the normal engine."""
from __future__ import annotations

import json
import shlex
import shutil
import sqlite3
import uuid
import zipfile
from pathlib import Path, PurePosixPath

from .diagnostics import console_summary
from .engine import Engine
from .models import Project, identifier, absolute_dir
from .offline import copy_runtime, project_digest, VERIFY_PY, CLI_SH
from .remote_agent import digest
from .store import Store, now


BATCH_SCHEMA = "field-deploy/batch-request-v1"
def _batch_factory(store):
    from .batch import BatchEngine
    return BatchEngine(store)


def validate_scan_request(store, request):
    """Only validate local metadata here; exporting never opens a connection."""
    from .batch import normalize_targets
    if hasattr(request, "model_dump"):
        request = request.model_dump()
    if not isinstance(request, dict):
        raise ValueError("批量扫描请求必须是 JSON 对象")
    extras = set(request) - {"project_id", "artifact_id", "targets", "restart", "execution"}
    if extras:
        raise ValueError("批量扫描请求包含不支持的字段：" + ", ".join(sorted(extras)))
    project = Project.model_validate(store.project(request.get("project_id", "")))
    artifact = store.artifact(request.get("artifact_id", ""))
    raw_targets = request.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        raise ValueError("请至少指定一台服务器及其扫描根目录")
    for target in raw_targets:
        if not isinstance(target, dict) or set(target) != {"server_id", "roots"}:
            raise ValueError("扫描目标必须包含 server_id 和 roots")
        if not isinstance(target["server_id"], str):
            raise ValueError("服务器标识必须是字符串")
        identifier(target["server_id"])
        roots = target["roots"]
        if not isinstance(roots, list) or not roots or not all(isinstance(root, str) for root in roots):
            raise ValueError("每台服务器必须提供非空 roots 路径数组")
    # Export can contain several future local runs; each script chooses one host.
    # Share address/alias and scan-root validation with the connected planner.
    targets = normalize_targets(project, raw_targets, "ssh")
    execution = request.get("execution", "local")
    restart = request.get("restart", False)
    if execution not in {"ssh", "local"} or type(restart) is not bool:
        raise ValueError("execution 只能是 ssh/local，restart 必须为布尔值")
    if digest(artifact["path"]) != artifact["sha256"]:
        raise ValueError("物料与登记的 SHA-256 不一致，请重新上传")
    return {"project_id": project.id, "artifact_id": artifact["id"], "targets": targets,
            "restart": restart, "execution": execution}


def select_ready_instances(plan, instance_ids=None, *, allow_partial=False):
    rows = plan.get("instances", [])
    by_id = {row["id"]: row for row in rows}
    if instance_ids is not None:
        if not isinstance(instance_ids, list) or not instance_ids or len(set(instance_ids)) != len(instance_ids):
            raise ValueError("请选择不重复的实例标识")
        if any(instance not in by_id or not by_id[instance].get("ready") for instance in instance_ids):
            raise ValueError("所选实例不在计划内或尚未就绪，请重新扫描并核对")
        return [by_id[instance] for instance in instance_ids]
    if not allow_partial and (plan.get("unmatched") or any(not row.get("ready") for row in rows)):
        raise ValueError("计划含未匹配物料或未就绪实例；请核对后用 --instances 明确选择可执行实例")
    selected = [row for row in rows if row.get("ready")]
    if not selected:
        raise ValueError("没有可执行的匹配实例，未创建部署任务")
    return selected


def _install_posix_resource(runtime):
    destination = runtime / "scripts/install_posix.sh"
    if destination.is_file():
        return
    source = Path(__file__).resolve().parents[1] / "scripts/install_posix.sh"
    if not source.is_file():
        raise ValueError("发行包缺少跨平台安装脚本，请使用完整的当前版本发行包")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def export_batch_bundle(store, request, *, instance_filter=None):
    store.require_vault()
    request = validate_scan_request(store, request)
    if instance_filter is not None:
        targets = {target["server_id"]: target["roots"] for target in request["targets"]}
        cleaned = []
        for row in instance_filter:
            server_id, directory = row["server_id"], absolute_dir(row["directory"])
            roots = targets.get(server_id, [])
            if not any(PurePosixPath(directory) == PurePosixPath(root) or PurePosixPath(root) in PurePosixPath(directory).parents for root in roots):
                raise ValueError("导出实例不在所选服务器的扫描范围内")
            cleaned.append({"server_id": server_id, "directory": directory})
        if not cleaned:
            raise ValueError("没有选中的实例可导出")
        instance_filter = cleaned
    batch_id = uuid.uuid4().hex
    bundle_id = "batch-offline-" + batch_id
    output = store.root / "offline" / bundle_id
    output.mkdir(parents=True, mode=0o700)
    archive_path = output.with_suffix(".zip")
    try:
        snapshot = Store(output / "data")
        with store.db() as source, snapshot.db() as target:
            for row in source.execute("SELECT * FROM meta"):
                target.execute("INSERT INTO meta VALUES (?,?)", tuple(row))
            row = source.execute("SELECT * FROM projects WHERE id=?", (request["project_id"],)).fetchone()
            target.execute("INSERT INTO projects VALUES (?,?)", tuple(row))
        artifact = store.artifact(request["artifact_id"])
        relative = Path("artifacts") / artifact["id"] / artifact["filename"]
        destination = snapshot.root / relative
        destination.parent.mkdir(parents=True, mode=0o700)
        shutil.copyfile(artifact["path"], destination)
        if digest(destination) != artifact["sha256"]:
            raise ValueError("离线物料复制校验失败")
        artifact["path"] = relative.as_posix()
        snapshot.put_artifact(artifact)
        # Revalidate the captured project rather than trusting a concurrent edit.
        request = validate_scan_request(snapshot, request)
        copy_runtime(output / "runtime")
        _install_posix_resource(output / "runtime")
        manifest = {"schema": BATCH_SCHEMA, "id": bundle_id, "created_at": now(), "request": request,
                    "project_sha256": project_digest(snapshot, request["project_id"]),
                    "artifact_sha256": artifact["sha256"], "instance_filter": instance_filter}
        (output / "commands.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (output / "cli.sh").write_text(CLI_SH, encoding="utf-8", newline="\n")
        (output / "verify.py").write_text(VERIFY_PY, encoding="utf-8", newline="\n")
        scripts = []
        for target in request["targets"]:
            for execution in ("local", "ssh"):
                name = "run-" + target["server_id"] + "-" + execution + ".sh"
                text = ('#!/usr/bin/env bash\nset -euo pipefail\n'
                        '# 先扫描并确认，再由部署执行器逐实例备份、校验和替换；任一步失败停止。\n'
                        'ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"\n'
                        'exec bash "$ROOT/cli.sh" batch-run "$ROOT/commands.json" --server '
                        + shlex.quote(target["server_id"]) + ' --execution ' + execution + ' "$@"\n')
                (output / name).write_text(text, encoding="utf-8", newline="\n")
                scripts.append(name)
        (output / "README.txt").write_text(
            "批量扫描与部署离线包\n\n"
            f"本包部署批次为 {batch_id}。每个实例在备份根目录下单独建目录，格式为 机器编号-应用名-YYYYMMDDHHmiss-批次ID。同名冲突时使用任务ID。\n"
            "本包保存的是扫描请求，不是已执行的扫描结论。Windows 导出时不访问客户服务器。\n"
            "将整个目录复制到目标 Linux/macOS，核对 commands.json，执行 bash run-<服务器标识>-local.sh。\n"
            "脚本先在当前机器重新扫描、展示各实例的模块/路径/备份清单，输入服务器标识后才开始部署。\n"
            "跳板机可使用 -ssh.sh；需要已登记并测试的服务器凭据和主机指纹。\n"
            "默认仅增量部署，不重启；只有请求中的 restart=true 才执行重启和监测。\n"
            "--yes 仅接受全部匹配且就绪的计划；存在未匹配内容时停止，不会自动猜测目标。\n"
            "每个实例先备份并逐文件校验，再清理和替换。任一实例失败即停止后续实例；已成功实例不自动回滚。\n"
            "同一命令集在同一服务器不能自动重放；请用 cli.sh jobs/errors 查看结果，核实后重新导出。\n"
            "Python 需为 3.11。Linux/macOS 安装器按操作系统和架构选择包内 wheelhouse，依赖不足会停止。\n"
            "可通过 FIELD_DEPLOY_WHEELHOUSE 提供匹配的离线依赖目录，或用 FIELD_DEPLOY_PYTHON 指定已备妥依赖的解释器。\n"
            "现有 Linux wheels 不能用于 macOS。Windows 可通过已安装客户端 batch-run 命令使用 SSH 执行。\n"
            "使用原主口令解锁快照。data 内含加密凭据、物料和执行记录；不要公开分享。\n",
            encoding="utf-8")
        checks = {path.relative_to(output).as_posix(): digest(path) for path in output.rglob("*")
                  if path.is_file() and path != snapshot.path}
        (output / "checksums.json").write_text(json.dumps(checks, indent=2), encoding="utf-8")
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in output.rglob("*"):
                if path.is_file():
                    archive.write(path, Path(bundle_id) / path.relative_to(output))
        return {"id": bundle_id, "batch_id": batch_id, "directory": str(output), "archive": str(archive_path), "scripts": scripts,
                "request": request, "instance_filter": instance_filter, "sha256": digest(archive_path)}
    except Exception:
        shutil.rmtree(output)
        archive_path.unlink(missing_ok=True)
        raise


def export_batch_plan(store, plan_id, instance_ids=None, *, batch_factory=_batch_factory):
    plan = batch_factory(store).get_plan(plan_id)
    selected = select_ready_instances(plan, instance_ids)
    server_ids = {row["server_id"] for row in selected}
    request = {key: plan[key] for key in ("project_id", "artifact_id", "execution", "restart")}
    request["targets"] = [target for target in plan["targets"] if target["server_id"] in server_ids]
    return export_batch_bundle(store, request, instance_filter=[{"server_id": row["server_id"], "directory": row["directory"]} for row in selected])


def run_created_jobs(store, jobs, *, engine_factory=Engine, callback=None):
    engine = engine_factory(store)
    results = []
    next_index = 0
    try:
        for index, job in enumerate(jobs):
            next_index = index
            result = engine.run(job["id"], callback)
            results.append(result)
            if result["status"] != "succeeded":
                if result.get("diagnostic"):
                    print(console_summary(result["diagnostic"]))
                raise RuntimeError("批量部署已停止：任务 " + job["id"] + " 失败；已完成实例保持原结果，后续实例未执行")
    except BaseException:
        for pending in jobs[next_index:]:
            current = store.job(pending["id"])
            if current["status"] == "queued":
                current.update(status="interrupted", updated_at=now(), error="批次前序任务失败或执行被中断，本实例尚未执行")
                store.save_job(current)
        raise
    return results


def deploy_batch_plan(store, plan_id, instance_ids=None, *, execution=None, batch_factory=_batch_factory, engine_factory=Engine, callback=None):
    batch = batch_factory(store)
    plan = batch.get_plan(plan_id)
    selected = select_ready_instances(plan, instance_ids)
    jobs = batch.create_jobs(plan_id, [row["id"] for row in selected], execution=execution)
    return run_created_jobs(store, jobs, engine_factory=engine_factory, callback=callback)


def run_batch_bundle(store, file, server_id, execution, confirmed=False, *, batch_factory=_batch_factory, engine_factory=Engine, callback=None):
    manifest = json.loads(Path(file).read_text(encoding="utf-8"))
    if manifest.get("schema") != BATCH_SCHEMA:
        raise ValueError("不支持的批量扫描命令集版本")
    request = validate_scan_request(store, manifest.get("request"))
    if project_digest(store, request["project_id"]) != manifest.get("project_sha256"):
        raise ValueError("项目元数据或凭据与导出快照不一致，请重新导出批量执行包")
    if store.artifact(request["artifact_id"])["sha256"] != manifest.get("artifact_sha256"):
        raise ValueError("物料与导出快照不一致，请重新导出")
    if execution not in {"local", "ssh"}:
        raise ValueError("执行方式必须是 local 或 ssh")
    target = next((target for target in request["targets"] if target["server_id"] == server_id), None)
    if target is None:
        raise ValueError("所选服务器不在此命令集中")
    key = "batch:" + digest(file) + ":" + server_id
    with store.db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS offline_runs (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
        if db.execute("SELECT 1 FROM offline_runs WHERE id=?", (key,)).fetchone():
            raise ValueError("此批量命令集已执行或中断，请检查 jobs/errors；核实后重新导出，不自动重放")
    batch = batch_factory(store)
    # Every machine executing a copy of this bundle belongs to the same batch.
    bundle_id = manifest.get("id", "")
    batch_options = {"batch_id": bundle_id.removeprefix("batch-offline-")} if bundle_id.startswith("batch-offline-") else {}
    plan = batch.preview(request["project_id"], request["artifact_id"], [target], execution=execution,
                         restart=request["restart"], **batch_options)
    filters = manifest.get("instance_filter")
    filtered_ids = None
    if filters is not None:
        expected = {(row["server_id"], row["directory"]) for row in filters if row["server_id"] == server_id}
        actual = {(row["server_id"], row["directory"]): row for row in plan.get("instances", [])}
        if not expected or any(key not in actual or not actual[key].get("ready") for key in expected):
            raise ValueError("导出时选择的实例已消失或未就绪，请核对后重新导出；未创建部署任务")
        filtered_ids = [actual[key]["id"] for key in sorted(expected)]
    print(json.dumps({"扫描计划": plan, "执行方式": execution, "服务器标识": server_id}, ensure_ascii=False, indent=2))
    if confirmed and (plan.get("unmatched") or any(not row.get("ready") for row in plan.get("instances", []))):
        raise ValueError("批量扫描仍有未匹配内容或未就绪实例；--yes 不会猜测或忽略，请交互核对后选择")
    selected = select_ready_instances(plan, filtered_ids, allow_partial=not confirmed)
    print(json.dumps({"本次选中实例": [{"id": row["id"], "server_id": row["server_id"], "directory": row["directory"]} for row in selected]}, ensure_ascii=False, indent=2))
    if not confirmed:
        suffix = "（仅部署上面已就绪的实例）" if plan.get("unmatched") or any(not row.get("ready") for row in plan.get("instances", [])) else ""
        if input("核对所在机器、实例路径及备份清单后，输入服务器标识 " + server_id + " 确认" + suffix + "：").strip() != server_id:
            raise ValueError("目标服务器及批量计划未确认，未执行部署")
    with store.db() as db:
        try:
            db.execute("INSERT INTO offline_runs VALUES (?, 'running')", (key,))
        except sqlite3.IntegrityError as exc:
            raise ValueError("此命令集已由另一进程开始执行，禁止重复部署") from exc
    try:
        jobs = batch.create_jobs(plan["id"], [row["id"] for row in selected], execution=execution)
        results = run_created_jobs(store, jobs, engine_factory=engine_factory, callback=callback)
    except BaseException:
        with store.db() as db:
            db.execute("UPDATE offline_runs SET state='failed' WHERE id=?", (key,))
        raise
    with store.db() as db:
        db.execute("UPDATE offline_runs SET state='succeeded' WHERE id=?", (key,))
    return results
