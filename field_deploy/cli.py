from __future__ import annotations

import argparse
import getpass
import json
import os
import secrets
import sys
import webbrowser
from pathlib import Path
from pydantic import ValidationError

from .engine import Engine
from .retry import RetryRequest, retry_options
from .application_batch import ApplicationBatch, application_references, change_applications
from .materials import ingest_directory
from .diagnostics import record_error, console_summary, report_path
from .excel import export_workbook, import_workbook
from .business import versions, version_workbook, VersionRemoval, remove_version
from .project_versions import project_versions, project_version_workbook
from .models import Project, Server
from .store import Store, now
from .transport import probe_host
from .transport import test_connection
from .offline import OfflineRequest, export_bundle, run_bundle
from .batch_bundle import export_batch_bundle, export_batch_plan, deploy_batch_plan, run_batch_bundle
from .maintenance import ApplyRequest, Maintenance, ReviewRequest, Selection, delete_application


def output(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def unlock(store):
    phrase = os.environ.get("FIELD_DEPLOY_PASSPHRASE") or getpass.getpass("主口令（至少 12 个字符，不回显）：")
    store.unlock(phrase)


def parser():
    root = argparse.ArgumentParser(description="现场部署工作台：离线管理端 + SSH 部署 + CLI")
    default_data = (Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()) / "data"
    root.add_argument("--data-dir", type=Path, default=Path(os.environ.get("FIELD_DEPLOY_DATA", str(default_data))))
    sub = root.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="启动本地中文工作台")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--no-browser", action="store_true")
    sub.add_parser("init", help="初始化/解锁本地加密凭据库")
    template = sub.add_parser("template", help="生成 Excel 信息表模板")
    template.add_argument("output", type=Path)
    imp = sub.add_parser("import", help="导入标准或旧版服务器信息表")
    imp.add_argument("file", type=Path)
    imp.add_argument("--project", required=True)
    imp.add_argument("--name", required=True)
    imp.add_argument("--apply", action="store_true", help="确认写入；默认仅输出预览，密码不回显")
    imp.add_argument("--replace", action="store_true", help="允许替换同名项目元数据")
    export = sub.add_parser("export", help="导出不含密码的服务器/应用信息表")
    export.add_argument("project")
    export.add_argument("output", type=Path)
    sub.add_parser("projects", help="列出项目（不含密码）")
    save = sub.add_parser("configure", help="从 JSON 文件保存项目元数据")
    save.add_argument("file", type=Path)
    password = sub.add_parser("password", help="交互更新服务器密码，不进入命令历史")
    password.add_argument("project")
    password.add_argument("server")
    probe = sub.add_parser("host-key", help="读取待人工核对的服务器指纹，不保存信任")
    probe.add_argument("host")
    probe.add_argument("--port", type=int, default=22)
    upload = sub.add_parser("upload", help="登记本地 JAR/ZIP/TAR 物料或 target 等程序目录")
    upload.add_argument("file", type=Path, help="物料文件或目录；目录保留所选根目录名并自动打包")
    test = sub.add_parser("test-connection", help="测试 SSH 登录/SFTP；首次成功自动保存指纹，后续比对")
    test.add_argument("project")
    test.add_argument("server")
    check = sub.add_parser("check-servers", help="对所选服务器批量测试 SSH 和 SFTP")
    check.add_argument("project")
    check.add_argument("servers", nargs="+", help="一个或多个已登记的服务器标识")
    check.add_argument("--save-first", action="store_true", help="同时保存首次获取的指纹，已登记指纹仅比对")
    load = sub.add_parser("load-apps", help="从已登记的服务器探测应用元数据，默认只预览")
    load.add_argument("project")
    load.add_argument("servers", nargs="+")
    load.add_argument("--root", action="append", help="业务扫描目录，可重复，默认 /data")
    load.add_argument("--execution", choices=["local", "ssh"], default="ssh")
    load.add_argument("--apply", action="store_true", help="仅新增识别明确的应用及缺失字典项，不改已有应用")
    load.add_argument("--sync-boot", action="store_true", help="确认按现场 boot.conf 同步已登记应用的差异，同时补齐空缺端口和版本")
    batch_apps = sub.add_parser("app-batch", help="按应用配置编号批量重新探测、设置或删除")
    batch_apps.add_argument("project")
    batch_apps.add_argument("operation", choices=["reprobe", "boot_conf", "nacos", "delete"])
    batch_apps.add_argument("applications", nargs="+", help="一个或多个应用配置编号")
    batch_apps.add_argument("--changes", type=Path, help="只包含要改动字段的 JSON 文件")
    batch_apps.add_argument("--service-from-module", action="store_true", help="使用各自模块标识作为 Nacos 注册服务名")
    batch_apps.add_argument("--execution", choices=["ssh","local"], default="ssh", help="重新探测的执行方式")
    batch_apps.add_argument("--yes", action="store_true", help="确认对全部所选配置保存设置或删除")
    remove = sub.add_parser("remove-app", help="删除一项本地应用配置或日志副本，保留服务器文件和历史")
    remove.add_argument("project")
    remove.add_argument("application")
    remove.add_argument("--yes", action="store_true", help="确认删除本地应用配置")
    offline = sub.add_parser("offline-export", help="在 data/offline 生成可迁移 Linux 离线包和命令脚本")
    offline.add_argument("file", type=Path, help="包含 project_id 和 commands 的 JSON")
    run = sub.add_parser("offline-run", help="执行已导出的命令集，任一步失败即停止")
    run.add_argument("file", type=Path)
    run.add_argument("--server", required=True)
    run.add_argument("--execution", choices=["local", "ssh"], default="local")
    run.add_argument("--yes", action="store_true", help="已核实当前机器及完整命令集，跳过交互确认")
    batch_plan = sub.add_parser("batch-plan", help="扫描多个服务器目录，生成模块到应用实例的批量部署计划")
    batch_plan.add_argument("project")
    batch_plan.add_argument("artifact")
    batch_plan.add_argument("--targets", type=Path, required=True, help="JSON 数组：[{server_id, roots:[绝对路径]}]")
    batch_plan.add_argument("--execution", choices=["ssh", "local"], default="ssh")
    batch_plan.add_argument("--restart", action="store_true", help="部署后重启；默认只备份和增量替换")
    batch_deploy = sub.add_parser("batch-deploy", help="确认并逐实例执行批量计划，任一步失败停止")
    batch_deploy.add_argument("plan_id")
    batch_deploy.add_argument("--instances", help="逗号分隔的实例标识；默认选择全部就绪实例")
    batch_deploy.add_argument("--execution", choices=["ssh", "local"], help="核对计划的执行方式，不允许修改")
    batch_deploy.add_argument("--yes", action="store_true", help="已核对实例、实际替换路径和备份范围")
    batch_export = sub.add_parser("batch-export", help="导出断网批量扫描请求，或已选计划的实例范围")
    batch_export.add_argument("source", help="扫描请求 JSON 文件或 batch-plan 返回的计划编号")
    batch_export.add_argument("--instances", help="计划导出时选择实例标识，以逗号分隔")
    batch_run = sub.add_parser("batch-run", help="执行离线批量请求：重新扫描、确认后备份和部署")
    batch_run.add_argument("file", type=Path)
    batch_run.add_argument("--server", required=True)
    batch_run.add_argument("--execution", choices=["local", "ssh"], default="local")
    batch_run.add_argument("--yes", action="store_true", help="已核对机器；仅全部匹配且就绪时跳过交互确认")
    summary = sub.add_parser("project-versions", help="汇总项目业务包版本与应用覆盖情况")
    summary.add_argument("project")
    summary.add_argument("--output", type=Path, help="导出项目业务包版本统计 Excel")
    inventory = sub.add_parser("business-versions", help="读取或重新采集指定应用的业务 JAR 版本")
    inventory.add_argument("project")
    inventory.add_argument("application")
    inventory.add_argument("--execution", choices=["ssh", "local"], default="ssh")
    inventory.add_argument("--remove-path", help="从最新清单删除指定相对路径记录，需同时指定 --snapshot 和 --yes")
    inventory.add_argument("--yes", action="store_true", help="确认仅删除本地业务包记录")
    selection = inventory.add_mutually_exclusive_group()
    selection.add_argument("--scan", action="store_true", help="从应用目录重新探测")
    selection.add_argument("--snapshot", type=int, help="读取指定历史记录编号")
    inventory.add_argument("--output", type=Path, help="另存为 Excel 文件")
    for name in ("plan", "deploy"):
        op = sub.add_parser(name, help="预览部署计划" if name == "plan" else "确认并执行部署")
        op.add_argument("project")
        op.add_argument("application")
        op.add_argument("artifact")
        op.add_argument("--mode", choices=["incremental", "full"], required=True)
        op.add_argument("--business-policy", choices=["keep","replace"], default="keep", help="全量保留现场业务包或全部替换。其他 JAR 以新版为准")
        op.add_argument("--bin-policy", choices=["keep","merge"], default="keep", help="全量保留 bin 或使用新版并回填 boot.conf")
        if name == "plan":
            op.add_argument("--execution", choices=["ssh", "local"], default="ssh")
            op.add_argument("--jar-map", type=Path, help="人工模块映射 JSON：上传文件名 → 旧文件相对路径")
            op.add_argument("--jar-targets", type=Path, help="未识别新增 JAR 的目标 JSON：物料相对路径 → 应用内新目标路径")
        if name == "deploy":
            op.add_argument("--plan-id", default="", help="使用 plan 探测并确认后返回的 plan_id")
            op.add_argument("--yes", action="store_true", help="已核对计划，确认执行")
            op.add_argument("--no-restart", action="store_true")
            op.add_argument("--execution", choices=["ssh", "local"], default="ssh")
    for name in ("restart", "monitor", "logs"):
        op = sub.add_parser(name, help={"restart": "重启并检查进程/新日志/Nacos", "monitor": "从现在开始监测进程/新日志/Nacos", "logs": "采集日志并下载到本地"}[name])
        op.add_argument("project")
        op.add_argument("application")
        op.add_argument("--execution", choices=["ssh", "local"], default="ssh")
        if name == "restart":
            op.add_argument("--yes", action="store_true")
        if name == "logs":
            op.add_argument("--source-dir", default="", help="本次远端日志采集目录；文件名保持元数据中的原名")
            op.add_argument("--output-dir", default="", help="本地保存根目录；每次任务单独子目录，保留原日志文件名")
    retry = sub.add_parser("retry", help="根据已结束任务重试，无需重新上传物料")
    retry.add_argument("id", help="来源任务编号")
    retry.add_argument("--stage", choices=["backup", "replace", "restart"], required=True,
                       help="重新备份并替换、复用备份替换，或仅重启并监测")
    retry.add_argument("--restart", action=argparse.BooleanOptionalAction, default=None, help="替换后重启，默认沿用原任务")
    retry.add_argument("--yes", action="store_true", help="确认目标和重试阶段")
    jobs = sub.add_parser("jobs", help="查看任务与失败阶段")
    jobs.add_argument("id", nargs="?")
    errors = sub.add_parser("errors", help="列出错误报告，指定编号可读取人类可读的完整诊断")
    errors.add_argument("id", nargs="?")
    for listing in (jobs, errors):
        listing.add_argument("--page", type=int, default=1, help="页码，从 1 开始")
        listing.add_argument("--page-size", type=int, choices=[20, 50, 100], default=20, help="每页条数，默认 20")
        listing.add_argument("--project", default="", help="项目编号；__unlinked__ 表示公共/未关联")
        listing.add_argument("--application", default="", help="应用配置编号")
        listing.add_argument("--action", default="", help="操作，如 deploy、restart、logs")
        listing.add_argument("--status", default="", help="任务状态，如 failed、running、succeeded")
        listing.add_argument("--query", default="", help="按名称、编号或目标路径搜索")
        listing.add_argument("--after", default="", help="包含起始时间，需带时区的 ISO 时间")
        listing.add_argument("--before", default="", help="不包含结束时间，需带时区的 ISO 时间")
        listing.add_argument("--has-log", choices=["yes", "no"], default="", help="是否已有应用日志")
    errors.add_argument("--code", default="", help="错误代码")
    errors.add_argument("--stage", default="", help="失败阶段")
    acknowledge = sub.add_parser("acknowledge", help="人工核实远端已停止后关闭遗留任务记录，不会清除远端锁")
    acknowledge.add_argument("id")
    acknowledge.add_argument("--remote-checked", action="store_true", required=True)
    return root


def history_options(args):
    return dict(page=args.page, page_size=args.page_size, project_id=args.project, application_id=args.application,
                action=args.action, status=args.status, q=args.query, after=args.after, before=args.before, has_log=args.has_log)


def diagnostic_context(args, store):
    context = {"operation": args.command, "action": args.command}
    if store is None:
        return context
    project_id = getattr(args, "project", "")
    plan_id = getattr(args, "plan_id", "")
    try:
        with store.db() as db:
            if not project_id and plan_id:
                row = db.execute("SELECT json_extract(data,'$.project_id') FROM batch_plans WHERE id=?", (plan_id,)).fetchone()
                project_id = row[0] if row else ""
            if project_id and db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
                context.update(project_id=project_id, application_id=getattr(args, "application", ""), plan_id=plan_id)
    except Exception:
        # Metadata lookup must not hide the command's original failure.
        pass
    return context


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parser().parse_args(["serve"] if argv is None and len(sys.argv) == 1 else argv)
    diagnostic_secrets = [os.environ.get("FIELD_DEPLOY_PASSPHRASE", "")]
    store = None
    try:
        if args.command == "serve":
            import uvicorn
            from .api import create_app
            token = secrets.token_urlsafe(32)
            url = f"http://127.0.0.1:{args.port}/#token={token}"
            app = create_app(args.data_dir, token)
            print("工作台只监听本机。保持此进程运行，关闭后将无法访问。")
            print(url, flush=True)
            if not args.no_browser:
                import threading
                threading.Timer(1.5, webbrowser.open, args=(url,)).start()
            uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)
            return
        if args.command == "template":
            args.output.write_bytes(export_workbook())
            output({"file": str(args.output.resolve())})
            return
        if args.command == "host-key":
            server = Server(id="probe", host=args.host, port=args.port)
            output(probe_host(server.host, server.port))
            return
        store = Store(args.data_dir)
        engine = Engine(store)
        if args.command == "errors":
            if args.id:
                print(report_path(store.root, args.id).read_text(encoding="utf-8"))
            else:
                output(store.errors_page(**history_options(args), code=args.code, stage=args.stage))
            return
        unlock(store)
        if args.command == "init":
            output({"initialized": True, "directory": str(store.root)})
        elif args.command == "projects":
            output(store.projects())
        elif args.command == "import":
            project, warnings = import_workbook(args.file.read_bytes(), args.project, args.name)
            if args.apply:
                if not args.replace and any(p["id"] == project.id for p in store.projects()):
                    raise ValueError("项目已存在；核对后使用 --replace")
                store.save_project(project)
            data = project.model_dump()
            for s in data["servers"]:
                s["password"] = ""
            output(dict(applied=args.apply, project=data, warnings=warnings))
        elif args.command == "export":
            args.output.write_bytes(export_workbook(Project.model_validate(store.project(args.project))))
            output({"file": str(args.output.resolve())})
        elif args.command == "configure":
            data = Project.model_validate_json(args.file.read_text(encoding="utf-8-sig"))
            store.save_project(data)
            output(store.project(data.id))
        elif args.command == "password":
            project = Project.model_validate(store.project(args.project))
            server = next((s for s in project.servers if s.id == args.server), None)
            if server is None:
                raise ValueError("服务器不存在")
            password = getpass.getpass("服务器密码（不回显）：")
            if not password:
                raise ValueError("密码不能为空")
            server.password = password
            store.save_project(project)
            output({"updated": server.id})
        elif args.command == "upload":
            output(ingest_directory(engine, args.file) if args.file.is_dir() else engine.ingest(args.file))
        elif args.command in {"check-servers", "load-apps"}:
            operation = "check" if args.command == "check-servers" else "discover"
            maintenance = Maintenance(store)
            request = ReviewRequest(operation=operation, server_ids=args.servers, roots=getattr(args, "root", None) or ["/data"])
            summary = maintenance.preview(args.project, request, getattr(args, "execution", "ssh"))
            choices = []
            for result in summary["results"]:
                token = result.pop("token", None)
                if token and getattr(args, "save_first", False):
                    choices.append(Selection(token=token))
                for row in result["rows"]:
                    token = row.pop("token", None)
                    if token and ((row["status"] == "new" and getattr(args, "apply", False))
                                  or (row["status"] == "sync" and getattr(args, "sync_boot", False))):
                        choices.append(Selection(token=token))
            if choices:
                summary["saved"] = maintenance.apply(args.project, ApplyRequest(operation=operation, selections=choices))
            output(summary)
            if not all(r["ok"] for r in summary["results"]):
                raise SystemExit(1)
        elif args.command == "app-batch":
            project = Project.model_validate(store.project(args.project))
            if args.operation != "reprobe" and not args.yes:
                raise ValueError("请核对所选应用和操作后使用 --yes 确认")
            body = ApplicationBatch(operation=args.operation, confirmed=args.yes,
                applications=application_references(project, args.applications),
                service_from_module=args.service_from_module,
                changes=json.loads(args.changes.read_text(encoding="utf-8-sig")) if args.changes else {})
            if args.operation == "reprobe":
                result = Maintenance(store).reprobe(args.project, body, engine, args.execution)
                for item in result["results"]:
                    for row in item["rows"]:
                        row.pop("token", None)
                output(result)
                if not all(item["ok"] for item in result["results"]):
                    raise SystemExit(1)
            else:
                output(change_applications(store, args.project, body))
        elif args.command == "remove-app":
            if not args.yes:
                raise ValueError("请核对应用配置编号后使用 --yes 确认删除")
            output(delete_application(store, args.project, args.application))
        elif args.command == "test-connection":
            project = Project.model_validate(store.project(args.project, True))
            server = next((s for s in project.servers if s.id == args.server), None)
            if server is None:
                raise ValueError("服务器不存在")
            diagnostic_secrets.append(server.password)
            result = test_connection(server)
            server.host_key = result["fingerprint"]
            store.save_project(project)
            output(result)
        elif args.command == "offline-export":
            output(export_bundle(store, OfflineRequest.model_validate_json(args.file.read_text(encoding="utf-8-sig"))))
        elif args.command == "offline-run":
            output(run_bundle(store, args.file, args.server, args.execution, args.yes))
        elif args.command == "batch-plan":
            from .batch import BatchEngine
            targets = json.loads(args.targets.read_text(encoding="utf-8-sig"))
            output(BatchEngine(store).preview(args.project, args.artifact, targets, execution=args.execution, restart=args.restart))
        elif args.command == "batch-export":
            instances = [value.strip() for value in args.instances.split(",") if value.strip()] if args.instances is not None else None
            source = Path(args.source)
            if source.is_file():
                if instances is not None:
                    raise ValueError("扫描请求尚无实例编号；--instances 只用于已扫描计划的导出")
                output(export_batch_bundle(store, json.loads(source.read_text(encoding="utf-8-sig"))))
            else:
                output(export_batch_plan(store, args.source, instances))
        elif args.command == "batch-deploy":
            if not args.yes:
                raise ValueError("请先核对批量计划中的实例、替换路径与备份范围，再用 --yes 确认执行")
            instances = [value.strip() for value in args.instances.split(",") if value.strip()] if args.instances is not None else None
            output(deploy_batch_plan(store, args.plan_id, instances, execution=args.execution,
                                     callback=lambda event: print(json.dumps(event, ensure_ascii=False), flush=True)))
        elif args.command == "batch-run":
            output(run_batch_bundle(store, args.file, args.server, args.execution, args.yes,
                                    callback=lambda event: print(json.dumps(event, ensure_ascii=False), flush=True)))
        elif args.command == "project-versions":
            data = project_versions(store, args.project)
            if args.output:
                args.output.write_bytes(project_version_workbook(data))
            output(data)
        elif args.command == "business-versions":
            if args.remove_path is not None:
                if not args.yes or args.snapshot is None or args.scan:
                    raise ValueError("请核对当前应用的最新记录编号及相对路径，使用 --snapshot 和 --yes 确认删除本地记录")
                remove_version(store, args.project, args.application, VersionRemoval(
                    path=args.remove_path, snapshot=args.snapshot, confirmed=True))
                args.snapshot = None
            data = (engine.scan_business(args.project, args.application, args.execution) if args.scan
                    else versions(store, args.project, args.application, args.snapshot))
            if args.output:
                args.output.write_bytes(version_workbook(data))
            output(data)
        elif args.command == "plan":
            choices = json.loads(args.jar_map.read_text(encoding="utf-8-sig")) if args.jar_map else {}
            targets = json.loads(args.jar_targets.read_text(encoding="utf-8-sig")) if args.jar_targets else {}
            output(engine.preview(args.project, args.application, args.artifact, args.mode, args.execution, choices, jar_targets=targets, business_policy=args.business_policy, bin_policy=args.bin_policy))
        elif args.command in {"deploy", "restart", "monitor", "logs", "retry"}:
            if args.command in {"deploy", "restart"} and not args.yes:
                raise ValueError("请先核对目标/部署计划，然后使用 --yes 明确确认")
            if args.command == "retry":
                job = engine.retry_job(args.id, RetryRequest(stage=args.stage, restart=args.restart, confirmed=args.yes))
            else:
                job = engine.create_job(args.command, args.project, args.application, getattr(args, "artifact", ""),
                    getattr(args, "mode", "incremental"), args.command == "deploy" and not args.no_restart, args.execution,
                    {"source_directory":getattr(args,"source_dir",""), "output_directory":getattr(args,"output_dir","")},
                    getattr(args,"plan_id",""), getattr(args,"business_policy","keep"), getattr(args,"bin_policy","keep"))
            result = engine.run(job["id"], lambda e: print(json.dumps(e, ensure_ascii=False), flush=True))
            output(result)
            if result["status"] != "succeeded":
                if result.get("diagnostic"):
                    print(console_summary(result["diagnostic"]), file=sys.stderr)
                raise SystemExit(1)
        elif args.command == "jobs":
            if args.id:
                job = store.job(args.id)
                output(dict(job, retry_options=retry_options(job)))
            else:
                output(store.jobs_page(**history_options(args)))
        elif args.command == "acknowledge":
            job = store.job(args.id)
            if job["status"] not in {"queued", "running"}:
                raise ValueError("只可关闭遗留的待执行/运行任务")
            job.update(status="interrupted", updated_at=now(), error="用户已核对远端状态并关闭遗留记录；未删除远端锁")
            store.save_job(job)
            output(job)
    except ValidationError as exc:
        safe = ValueError("；".join(".".join(map(str, e["loc"])) + "：" + e["msg"] for e in exc.errors()))
        report = record_error(args.data_dir, safe, stage="input", context=diagnostic_context(args, store), include_trace=False)
        print(console_summary(report), file=sys.stderr)
        raise SystemExit(1)
    except Exception as exc:
        stage = "connect" if args.command == "test-connection" else "input" if isinstance(exc, ValueError) else "offline" if args.command in {"offline-run", "batch-run", "batch-deploy"} else "cli"
        report = record_error(args.data_dir, exc, stage=stage, context=diagnostic_context(args, store), secrets=diagnostic_secrets)
        print(console_summary(report), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
