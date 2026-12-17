"""Derive retry choices from recorded milestones. No caller-supplied remote paths."""
from typing import Literal

from pydantic import StrictBool
from .models import Model


class RetryRequest(Model):
    stage: Literal["backup", "replace", "restart"]
    confirmed: StrictBool = False
    restart: StrictBool | None = None


def checkpoints(job):
    """Old clients recorded the start of a step, not necessarily its completion."""
    events = job.get("events", [])
    stages = {e.get("stage") for e in events if not e.get("failed")}
    backup = job.get("verified_backup") or job.get("reuse_backup")
    if not backup:
        verified = next((e for e in reversed(events)
                         if e.get("stage") == "backup_verified" and not e.get("failed") and e.get("backup")), None)
        if verified:
            backup = dict(path=verified["backup"], job_id=verified.get("backup_job_id", job["id"]),
                          batch_id=verified.get("backup_batch_id", job.get("batch_id", "")),
                          sha256=verified.get("manifest_sha256", ""))
    restored = any(e.get("restored") is True for e in events)
    installed = (job["status"] == "succeeded" or "installed" in stages or
                 ("install" in stages and bool(stages & {"restart", "process", "log", "nacos"})))
    uncertain = (bool(stages & {"clean", "install", "rollback"}) and not installed and not restored)
    uploaded = job.get("upload_completed") or job.get("upload_job_id") or bool(stages & {"verify_upload", "extract"}) or backup
    return bool(uploaded), backup, installed, uncertain


def retry_options(job):
    if job["status"] not in {"failed", "succeeded", "interrupted"} or job["action"] not in {"deploy", "restart"}:
        return None
    if job["action"] == "restart":
        return dict(stages=["restart"], recommended="restart")
    uploaded, backup, installed, uncertain = checkpoints(job)
    if uncertain:
        return dict(stages=[], reason="文件替换或恢复结果尚未确认，请先核对现场文件和备份。")
    stages = []
    if uploaded and job.get("remote_staging") and job.get("artifact_id"):
        stages.append("backup")
        if backup:
            stages.append("replace")
    if installed:
        stages.append("restart")
    return dict(stages=stages, recommended=stages[-1] if stages else "",
                backup=backup["path"] if backup else "", installed=installed,
                reason="" if stages else "没有物料上传完成记录，请从物料部署重新生成计划。")


def check_target(job, app, server):
    if (job["target"] != f"{server.host}:{server.port}:{app.directory}" or
            job.get("server_id", server.id) != server.id or job.get("module_id", app.module_id) != app.module_id or
            job.get("server_pin", server.host_key) != server.host_key or job.get("directory", app.directory) != app.directory):
        raise ValueError("原任务的服务器、指纹、应用标识或部署目录已经变化，不能重试。请核对当前应用配置。")
    if job.get("execution") not in {"local", "ssh"}:
        raise ValueError("原任务缺少有效执行方式，请重新生成计划")


def retry_details(job, request, project, app, server, store):
    if not request.confirmed:
        raise ValueError("请核对原任务、目标及重试范围后确认执行")
    if request.stage == "restart" and request.restart is False:
        raise ValueError("仅重启与禁止重启不能同时指定")
    options = retry_options(job)
    if not options or request.stage not in options["stages"]:
        raise ValueError((options or {}).get("reason") or "原任务当前状态不允许从所选阶段重试")
    check_target(job, app, server)
    details = dict(retry_of=job["id"], retry_stage=request.stage)
    if request.stage == "restart":
        return details
    if job.get("remote_staging") != f"{project.staging_root}/{project.id}/{app.id}/{job['id']}":
        raise ValueError("原任务临时目录与当前项目约定不一致，不能复用物料")
    if job["mode"] == "full" and not {"business_policy", "bin_policy", "plan_id"} <= job.keys():
        raise ValueError("原任务缺少全量部署选项或计划，请重新生成计划")
    artifact = store.artifact(job["artifact_id"])
    if (job.get("artifact_sha256", artifact["sha256"]) != artifact["sha256"] or
            job.get("artifact_filename", artifact["filename"]) != artifact["filename"]):
        raise ValueError("原任务的物料记录已变化，请重新生成计划")
    details.update(upload_job_id=job.get("upload_job_id", job["id"]), upload_root=project.staging_root,
                   previously_installed=options["installed"] or job.get("previously_installed", False))
    if request.stage == "replace":
        details["reuse_backup"] = checkpoints(job)[1]
    return details
