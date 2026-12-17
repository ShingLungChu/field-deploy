"""Human-readable, secret-redacted incident reports shared by UI and CLI."""
from __future__ import annotations

import json
import re
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path


STAGES = {
    "retry": "核对重试条件", "installed": "已完成文件替换",
    "business_versions": "核对业务包版本",
    "boot_conf": "检查与回填 bin/boot.conf",
    "inventory": "加载应用元数据",
    "lock_cleanup": "清理应用互斥锁",
    "offline": "执行离线命令集",
    "local": "准备 Linux 本机执行",
    "queued": "创建任务", "connect": "连接 SSH", "upload": "上传物料",
    "preflight": "部署预检", "verify_upload": "校验上传物料", "extract": "检查与解压物料",
    "backup": "生成备份", "backup_verified": "验证备份迁移", "clean": "清理目标文件",
    "install": "迁移与校验程序文件", "rollback": "恢复原程序文件", "restart": "执行重启脚本",
    "process": "检查进程和端口", "log": "检查本次启动日志", "nacos": "检查 Nacos 实例注册",
    "collect": "采集远端日志", "download": "下载日志", "complete": "完成任务",
    "input": "检查输入参数", "api": "处理本地接口请求", "cli": "执行 CLI 命令",
}

GUIDES = {
    "retry": ("FD-RETRY-001", "未通过重试校验", "原任务的物料、备份清单或现场文件与记录不符。", ["核对来源任务、服务器及应用目录。", "原备份不可用时，确认现场文件无变化后选择重新备份并替换。", "物料缺失或现场程序已变更时，重新生成部署计划。"]),
    "installed": ("FD-DEPLOY-003", "替换完成后未能继续", "程序文件已替换，后续阶段未完成。", ["核对应用启动状态与日志，确认需要重启后可选择仅重启。"]),
    "business_versions": ("FD-BUSINESS-001", "业务包版本核对失败", "现场 JAR、物料或计划发生变化，或版本清单读取失败。", ["核对应用目录、业务包前缀和文件权限。", "检查备份清单和恢复记录，确认现场文件后重新探测生成计划。"]),
    "boot_conf": ("FD-BOOT-001", "boot.conf 配置处理失败", "启动配置读取、合并、写入或校验未通过。", ["核对物料和现场 bin/boot.conf 的字段名、引号、重复项与文件编码。", "核对应用元数据中的启动配置、bin 目录写入权限及文件归属。", "检查是否已恢复原文件，按本次备份和事件时间线核对后再重试。"]),
    "inventory": ("FD-INVENTORY-001", "无法加载应用元数据", "未能完成目标主机的应用目录读取。", ["在服务器维护中测试该主机并核对指纹。", "检查扫描目录是否存在、当前用户是否有读取权限。", "检查 Python 3 和项目临时目录权限。若扫描结果过大，请缩小扫描范围。"]),
    "lock_cleanup": ("FD-LOCK-002", "应用锁清理失败", "任务动作已结束，但互斥锁未能清理；不能据此认定部署或重启未执行。", ["检查报告中的锁路径、任务编号和执行器进程状态。", "确认旧任务及启动脚本已结束，核对当前应用、目录权限和备份。", "将确认遗留的锁文件改名留存；不要直接重复部署或重启。"]),
    "offline": ("FD-BATCH-001", "离线命令集已停止", "某一步执行失败，后续命令尚未执行。已完成的步骤保持原结果。", ["根据原始错误中的任务编号运行 cli.sh jobs <任务编号>。", "查看该任务的具体阶段诊断、备份和临时目录。", "核对现场状态后重新导出需要的命令，不直接重放原批次。"]),
    "local": ("FD-LOCAL-001", "Linux 本机执行未能准备完成", "当前平台、目录权限或本机运行依赖不满足要求。", ["确认脚本已复制到目标 Linux 服务器并使用正确账号运行。", "检查 Python 3.11、venv/pip 和包内依赖是否完整。", "检查部署、临时和备份目录的读写权限。"]),
    "connect": ("FD-SSH-001", "无法建立服务器连接", "网络、SSH 服务或登录配置未满足连接条件。", ["核对目标 IP、SSH 端口和现场网络/VPN。", "使用相同用户执行 ssh，核对主机指纹与认证结果。", "检查服务器 SSH 服务及访问控制，连接恢复后新建任务。"]),
    "upload": ("FD-UPLOAD-001", "物料上传未完成", "SFTP 连接、临时目录权限或磁盘空间可能异常。", ["检查网络是否中断。", "检查任务临时目录的读写权限和磁盘空间。", "重新上传时创建新任务，不复用未完成文件。"]),
    "preflight": ("FD-PREFLIGHT-001", "部署前置条件未通过", "目标目录、运行锁、权限或启动脚本不符合要求。", ["检查应用目录、bin/restart.sh 与日志路径是否已准备。", "若存在部署锁，先确认原任务进程是否仍在运行。", "检查应用、备份与临时目录是否相互独立，且不经过符号链接。"]),
    "verify_upload": ("FD-ARTIFACT-002", "上传物料校验失败", "远端文件与登记的 SHA-256 不一致或无法读取。", ["核对本地原包是否在上传后发生变化。", "检查临时目录空间与 SFTP 传输结果。", "重新登记原包并创建新任务，不直接使用损坏的临时包。"]),
    "extract": ("FD-ARTIFACT-001", "物料无法安全解压", "包损坏、格式不支持，或包含越界路径、链接、重复文件等。", ["检查 ZIP/TAR 格式与 deploy.json 的 root/application。", "重新打包普通文件，移除符号链接、硬链接和绝对路径。", "检查大小与条目限制，重新生成执行计划。"]),
    "backup": ("FD-BACKUP-001", "备份未完成或校验未通过", "备份目录权限、空间、文件迁移或源文件变化可能导致失败。", ["检查备份根目录和任务临时目录的可写权限及剩余空间。", "查看 manifest.json 与文件是否完整，核对 SHA-256。", "停止其他更新程序文件的操作，解决问题后新建部署任务。"]),
    "backup_verified": ("FD-BACKUP-002", "备份后的文件状态不一致", "备份完成后目标文件发生变化，或写入任务日志失败。", ["核对是否有其他发布工具同时修改应用文件。", "检查备份清单和 journal.json。", "确认原程序与备份状态后再决定是否重新部署。"]),
    "clean": ("FD-DEPLOY-001", "目标文件清理失败", "文件权限、占用、文件系统或目录结构可能异常。", ["先查看恢复结果，确认哪些文件已被移动或移除。", "检查目标目录权限、磁盘状态和其他操作进程。", "按本次 manifest.json 核对目标与备份，确认后再重试。"]),
    "install": ("FD-DEPLOY-002", "程序文件替换失败", "目标空间、写入权限、目录冲突或校验不一致可能导致失败。", ["先查看本报告的文件恢复结果。", "核对目标文件、备份清单和临时 payload 目录。", "确认应用文件一致后再启动；不要直接重复执行原任务。"]),
    "rollback": ("FD-RESTORE-001", "文件自动恢复失败", "恢复过程中出现文件系统或权限错误，当前文件可能不完整。", ["暂停继续部署和重启。", "保存备份、manifest.json 与 journal.json，核对具体缺失文件。", "由现场人员根据清单恢复原文件并检查校验值。"]),
    "restart": ("FD-START-001", "重启脚本执行失败", "restart.sh 返回非零退出码、超时或缺少执行前置条件。", ["查看任务临时目录中的 restart-output.log 和应用日志。", "核对 JDK/环境变量、脚本权限以及是否需要 -l y。", "先确认进程现状，再决定是否重新执行重启。"]),
    "process": ("FD-START-002", "应用进程或监听端口未就绪", "进程可能已退出，端口可能冲突，或当前用户无法查看端口所属进程。", ["检查应用日志与 restart-output.log 中的启动异常。", "核对进程关键字、所有监听端口以及 ss/netstat 输出权限。", "确认监听端口的 PID 属于目标应用，必要时调整阶段超时时间。"]),
    "log": ("FD-START-003", "未发现本次启动成功日志", "应用尚未启动完成，或日志路径、编码、成功关键字不匹配。", ["查看本次重启后产生的应用日志，不以旧的成功日志判断。", "核对日志完整路径、编码、日志轮转方式和成功文本。", "如应用确实需要更长时间，调整启动超时后重新监测。"]),
    "nacos": ("FD-NACOS-001", "目标实例未通过注册检查", "注册信息不匹配、实例不健康、Nacos 不可达或 Token 失效。", ["从目标服务器检查 Nacos 地址连通性及鉴权状态。", "核对服务名、namespace ID、group、cluster、实例 IP 和端口。", "在 Nacos 中核对 healthy/enabled，检查应用注册相关日志。"]),
    "collect": ("FD-LOG-001", "远端日志采集失败", "日志可能不存在、不可读、经过符号链接或临时目录不可写。", ["核对日志完整路径及部署账号读权限。", "检查轮转后文件是否仍存在，确认使用真实普通文件路径。", "检查任务临时目录空间，再重新采集。"]),
    "download": ("FD-LOG-002", "日志下载或校验失败", "网络中断、本地写入失败，或下载内容的 SHA-256 不一致。", ["检查本地日志目录空间、权限和网络连接。", "核对远端 collected.log 是否仍可读取。", "重新采集下载，不将校验失败的文件作为完整日志。"]),
    "input": ("FD-INPUT-001", "输入内容需要修正", "必填字段、格式、文件路径或当前任务状态不满足要求。", ["根据原始错误检查对应字段。", "核对项目、服务器、应用标识与文件路径。", "修正后重新预览；涉及部署时重新确认计划。"]),
}


def redact(text, secrets=()):
    text = str(text)
    for secret in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(secret, "[已隐藏]")
    # Protect common credential-bearing diagnostics even when the value is unknown.
    text = re.sub(r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+)?[^\s,;]+", r"\1[已隐藏]", text)
    text = re.sub(r'''(?i)((?:plumelog_redis_auth|password|passwd|pwd|passphrase|access[_-]?token|token|密码|口令)\s*["']?\s*[:=]\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)''', r"\1[已隐藏]", text)
    text = re.sub(r"(https?://)[^/@\s]+:[^/@\s]+@", r"\1[已隐藏]@", text)
    return text


def redact_data(value, secrets=()):
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, list):
        return [redact_data(item, secrets) for item in value]
    if isinstance(value, dict):
        return {key: redact_data(item, secrets) for key, item in value.items()}
    return value


def classify(stage, exc):
    message = str(exc).lower()
    if (type(exc).__name__ == "PlanValidationError" or getattr(exc, "error_type", "") == "PlanValidationError"
            or "jar 位置或旧文件状态与已确认计划不一致" in message):
        return ("FD-PLAN-001", "部署计划核对未通过",
                "本次执行未取得有效确认计划，或程序报告的实际探测结果与计划不一致。需要结合逐项差异核实，不能仅凭该错误认定旧文件已改变。",
                ["查看“计划核对差异”，对照已确认计划与执行时探测的文件路径、模块和 SHA-256。",
                 "使用当前版本客户端重新生成并确认计划；Linux 离线执行需重新导出离线包。",
                 "若路径和 SHA-256 均相同仍失败，保留计划编号、任务编号及本报告，交维护人员排查计划比较逻辑。"])
    if "应用互斥锁已存在" in message:
        return ("FD-LOCK-001", "应用被已有任务锁定", "目标目录已有互斥锁，本次部署或重启尚未开始。", ["按原始错误中的锁路径读取 job、pid 和创建时间。", "在目标服务器核对 PID 对应的命令、启动时间及旧任务状态。", "旧任务仍运行时等待；确认已结束后将遗留锁改名留存，再新建任务。"])
    if type(exc).__name__ == "ProbeExecutionError" or getattr(exc, "error_type", "") == "ProbeExecutionError":
        return ("FD-PROBE-001", "启动探测未能完成", "探测命令、权限或接口响应不满足要求；当前证据不足以判断应用是否启动成功。",
                ["查看最后一次监测证据中的探测工具、端口、PID 可见性或 HTTP 状态。",
                 "使用同一账号核对 ps、Linux 的 ss/netstat 或 macOS 的 lsof；端口已监听但 PID 不可见时先检查权限。",
                 "修复探测条件后再独立执行启动监测，不要仅增加超时时间或直接再次重启。"])
    if isinstance(exc, TimeoutError) or getattr(exc, "error_type", "") == "TimeoutError":
        return ("FD-TIMEOUT-001", STAGES.get(stage, stage) + "超时", "当前阶段已到配置等待时限，尚未确认成功；应结合实测耗时和最后探测证据判断原因。",
                ["对照阶段时间记录中的配置时限、单调时钟实测耗时及探测次数；配置按每个阶段分别计时。",
                 "查看本任务采集的应用日志，并核对未就绪原因、监听端口 PID 或注册接口的最后响应。",
                 "确认应用确实需要更长时间后，再调整该应用的阶段超时设置；探测不可用时先修复探测条件。"])
    if stage == "restart" and "java" in message:
        return ("FD-JAVA-001", "Java 启动环境检查失败", "工具执行环境中的 Java 路径或执行权限与预期不一致。", ["在应用元数据中启用登录 shell 环境，必要时指定 JAVA_HOME。", "根据脚本输出中的 executable 路径核对文件、父目录执行权限。", "若同用户手工正常，比较实际 Java 路径；若仍失败，再检查 noexec/SELinux。"])
    if stage == "connect" and ("指纹" in message or "host key" in message):
        return ("FD-SSH-003", "SSH 主机指纹不匹配", "当前服务器公钥与已登记指纹不一致，连接已被拒绝。", ["通过可信服务器控制台核对主机公钥，确认是否重装或更换服务器。", "核对当前 IP 是否指向预期主机。", "仅在确认主机身份后更新指纹，不关闭指纹校验。"])
    if stage == "connect" and ("authentication" in message or type(exc).__name__ == "AuthenticationException"):
        return ("FD-SSH-002", "SSH 登录认证失败", "用户名、密码或服务器认证策略不匹配。", ["核对登录用户和密码，并检查账号是否锁定。", "确认服务器允许该账号使用密码认证。", "更新本地加密凭据后重新创建任务。"])
    return GUIDES.get(stage, ("FD-INTERNAL-001", "程序执行遇到异常", "程序内部错误、输入数据异常或本地环境问题，需结合技术详情定位。", ["保留本报告的错误编号、任务编号和最后成功阶段。", "检查原始错误与技术堆栈的最后几行。", "将脱敏后的报告交给维护人员，暂不重复执行有副作用的步骤。"]))


PLAN_FIELDS = {
    "existing.sha256": "旧文件 SHA-256",
    "mappings.target": "JAR 写入路径",
    "mappings.existing": "JAR 对应旧文件",
    "mappings.identity": "上传 JAR 的模块与版本",
    "mappings.old_identity": "旧 JAR 的模块与版本",
    "mappings.basis": "模块匹配依据",
    "mappings.status": "模块处理状态",
    "mappings.selection": "模块选择方式",
    "file_mappings.target": "资源文件写入路径",
    "files": "待部署文件清单",
    "selected": "待备份旧文件清单",
    "removed_files": "待移除旧文件清单",
    "unresolved": "无法确定的模块对应关系",
    "plan": "计划记录",
    "planner_schema": "计划格式版本",
}


def _safe_plan_value(value, secrets, depth=0):
    """A malformed diagnostic must not hide the original deployment failure."""
    if depth > 8:
        return "[内容层级过深，已省略]"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        import math
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (list, tuple)):
        result = [_safe_plan_value(item, secrets, depth + 1) for item in value[:100]]
        return result + (["[其余内容已省略]"] if len(value) > 100 else [])
    if isinstance(value, dict):
        result = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 100:
                result["[其余内容]"] = "已省略"
                break
            key = redact(str(key), secrets)
            if re.fullmatch(r"(?i)authorization|plumelog_redis_auth|password|passwd|pwd|passphrase|access[_-]?token|token|密码|口令", key):
                result[key] = "[已隐藏]"
            else:
                result[key] = _safe_plan_value(item, secrets, depth + 1)
        return result
    try:
        text = str(value)
    except Exception:
        text = "[无法序列化的 " + type(value).__name__ + "]"
    return redact(text[:16000] + ("…[已截断]" if len(text) > 16000 else ""), secrets)


def _plan_comparison(events, secrets):
    raw = next((event["plan_comparison"] for event in reversed(events)
                if isinstance(event.get("plan_comparison"), dict)), None)
    if raw is None:
        return None
    rows = raw.get("differences", [])
    rows = rows if isinstance(rows, list) else []
    differences = []
    for row in rows[:100]:
        if not isinstance(row, dict):
            continue
        differences.append({key: _safe_plan_value(row.get(key), secrets)
                            for key in ("field", "path", "expected", "actual")})
    try:
        count = max(len(differences), int(raw.get("difference_count", len(rows))))
    except (ValueError, TypeError, OverflowError):
        count = len(rows)
    return {"reason": _safe_plan_value(raw.get("reason", "changed"), secrets), "differences": differences,
            "difference_count": count, "truncated": bool(raw.get("truncated")) or len(rows) > 100}


def _plan_value_text(value):
    if value is None:
        return "无（未记录或不存在）"
    if value == "":
        return "空值"
    if isinstance(value, str):
        return value.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    return json.dumps(value, ensure_ascii=False)


def plan_comparison_lines(comparison):
    lines = ["", "计划核对差异"]
    if comparison is None:
        return lines + ["旧执行器未提供逐项差异，无法从本报告确定哪个路径或校验值不一致。请使用当前版本重新生成计划后核对。"]
    reasons = {"changed": "确认计划与执行时探测结果不一致", "missing_plan": "缺少有效的确认计划",
               "unresolved": "执行时仍有模块无法确定对应关系"}
    reason = reasons.get(comparison["reason"], "计划核对未通过") if isinstance(comparison["reason"], str) else "计划核对未通过"
    lines += [f"核对结果：{reason}", f"差异数量：{comparison['difference_count']}"]
    for index, row in enumerate(comparison["differences"], 1):
        field = row.get("field")
        label = PLAN_FIELDS.get(field, "其他计划字段") if isinstance(field, str) else "其他计划字段"
        lines += [f"{index}. {label} [{_plan_value_text(field)}]",
                  f"   相关文件（相对应用根目录或物料根目录）：{_plan_value_text(row.get('path'))}",
                  f"   确认计划：{_plan_value_text(row.get('expected'))}",
                  f"   执行时探测：{_plan_value_text(row.get('actual'))}"]
    if comparison["truncated"]:
        lines.append("差异过多，当前仅显示部分明细；请重新生成完整执行计划后核对。")
    elif not comparison["differences"]:
        lines.append("执行器未提供逐项差异；请根据核对结果重新生成并确认计划。")
    return lines


def record_error(root: Path, exc: Exception, *, stage="input", job=None, context=None, secrets=(), include_trace=True):
    job, context = job or {}, context or {}
    code, title, cause, actions = classify(stage, exc)
    if code == "FD-TIMEOUT-001":
        include_trace = False
    created = datetime.now(timezone.utc)
    error_id = created.strftime("ERR-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
    events = job.get("events", [])
    backup = next((e["backup"] for e in reversed(events) if e.get("backup")), job.get("result", {}).get("backup", ""))
    restored = any(e.get("restored") for e in events)
    mutated = any(e.get("stage") in {"clean", "install", "restart", "rollback"} for e in events)
    if restored:
        impact = "已执行本次文件恢复并通过校验；应用启动状态仍需现场确认。"
    elif mutated:
        impact = "任务已进入清理、替换或重启阶段。请核对当前文件和进程状态，不要直接重复部署。"
    else:
        impact = "记录中尚未进入目标文件清理、替换或重启阶段；请结合最后事件核对现场。"
    last_success = next((e for e in reversed(events) if not e.get("failed") and e.get("stage") != stage), None)
    # Events mark entry as well as completion; do not label an entered stage successful.
    last_event = last_success["message"] if last_success else "无前序阶段记录"
    report = dict(error_id=error_id, code=code, title=title, stage=stage, stage_name=STAGES.get(stage, stage), at=created.isoformat(timespec="seconds"), original_error=redact(str(exc), secrets), possible_cause=cause, suggestions=actions, impact=impact, backup=backup, job_id=job.get("id", ""), plan_id=_safe_plan_value(job.get("plan_id") or context.get("plan_id") or "", secrets), remote_staging=job.get("remote_staging", ""))
    report.update(project_id=_safe_plan_value(job.get("project_id") or context.get("project_id") or "", secrets),
                  application_id=_safe_plan_value(job.get("application_id") or context.get("application_id") or "", secrets),
                  action=_safe_plan_value(job.get("action") or context.get("action") or context.get("operation") or "", secrets))
    comparison = _plan_comparison(events, secrets)
    if comparison is not None:
        report["plan_comparison"] = comparison
    monitoring = {}
    for event in events:
        name = event.get("stage")
        if name in {"restart", "process", "log", "nacos"} and "elapsed_seconds" in event:
            monitoring[name] = _safe_plan_value({key: event.get(key) for key in
                ("timeout_seconds", "elapsed_seconds", "attempts", "timeout_scope", "outcome", "evidence") if key in event}, secrets)
    if monitoring:
        report["monitoring"] = monitoring
    action = job.get('action') or context.get('operation') or '未知'
    action_name = {'deploy': '物料部署', 'restart': '重启应用', 'monitor': '启动监测', 'logs': '采集日志'}.get(action, action)
    lines = ["现场部署工作台 · 错误诊断报告", "=" * 64,
             f"结论：{title}", f"错误代码：{code}", f"报告编号：{error_id}",
             f"发生时间：{report['at']}（UTC）", f"失败阶段：{report['stage_name']} [{stage}]",
             f"任务编号：{job.get('id') or '尚未创建任务'}", f"计划编号：{report['plan_id'] or '未记录'}", f"操作：{action_name} [{action}]",
             f"项目 / 应用：{job.get('project_id', '—')} / {job.get('application_id', '—')}",
             f"目标：{job.get('target') or context.get('target') or '本地操作'}", "",
             "原始错误", report["original_error"], "", "当前影响", impact]
    if job.get("retry_of"):
        report["retry_of"] = job["retry_of"]
        retry_label = {"backup":"重新备份并替换", "replace":"复用备份重试替换", "restart":"仅重启并监测"}
        lines += ["", "重试信息", "来源任务：" + job["retry_of"],
                  "重试阶段：" + retry_label.get(job.get("retry_stage"), "未知")]
        if job.get("upload_job_id"):
            lines.append("暂存物料所属任务：" + job["upload_job_id"])
    if code == "FD-PLAN-001" or comparison is not None:
        lines += plan_comparison_lines(comparison)
    if monitoring:
        lines += ["", "阶段时间记录（单调时钟计时）", "配置时限分别用于重启脚本、进程与端口、启动日志、Nacos 检查；不是整项任务共用的总时限。"]
        for name, measured in monitoring.items():
            lines.append(STAGES.get(name, name) + "：配置 " + str(measured.get("timeout_seconds", "未记录")) +
                         " 秒；实测 " + str(measured.get("elapsed_seconds", "未记录")) + " 秒；探测 " +
                         str(measured.get("attempts", "未记录")) + " 次；结果 " +
                         {"ready": "已就绪", "timeout": "到达阶段时限", "probe_error": "探测不可用"}.get(measured.get("outcome"), "进行中"))
    elif code == "FD-TIMEOUT-001":
        lines += ["", "阶段时间记录", "旧执行记录没有保存该次任务的配置时限、单调时钟耗时或探测次数；不能用当前已修改的应用配置倒推当时的时限。"]
    lines += ["", "可能原因（待现场核实）", cause, "", "建议排查顺序"]
    lines.extend(f"{i}. {action}" for i, action in enumerate(actions, 1))
    lines += ["", "定位入口", f"备份目录：{backup or '暂无已记录的备份路径'}", f"远端任务目录：{report['remote_staging'] or '尚未创建/连接'}"]
    if report["remote_staging"]:
        lines += [f"远端阶段记录：{report['remote_staging']}/journal.json"]
        if code != "FD-PLAN-001":
            lines += [f"重启脚本输出：{report['remote_staging']}/restart-output.log（执行过重启时）"]
    lines += [f"前序事件：{last_event}", "", "事件时间线"]
    lines.extend(f"{e.get('at','—')}  {STAGES.get(e.get('stage'),e.get('stage'))}  {e.get('message','')}" for e in events)
    for event in events:
        if event.get("evidence"):
            lines += ["", "最后一次监测证据（" + STAGES.get(event.get("stage"), event.get("stage", "")) + "）", json.dumps(event["evidence"], ensure_ascii=False, indent=2)]
    if include_trace:
        lines += ["", "技术详情（供维护人员定位）", "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))]
        for event in events:
            if event.get("technical_detail"):
                lines += ["远端错误堆栈", str(event["technical_detail"])]
        if getattr(exc, "technical_detail", ""):
            lines += ["远端标准错误", str(exc.technical_detail)]
    content = redact("\n".join(lines) + "\n", secrets)
    directory = Path(root) / "error-logs" / created.strftime("%Y-%m-%d")
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        text_path = directory / (error_id + ".log")
        text_path.write_text(content, encoding="utf-8")
        text_path.chmod(0o600)
        report["local_path"] = str(text_path.resolve())
        json_path = directory / (error_id + ".json")
        json_path.write_text(json.dumps(redact_data(report, secrets), ensure_ascii=False, indent=2), encoding="utf-8")
        json_path.chmod(0o600)
        try:
            from .store import Store
            Store(root).index_report(redact_data(report, secrets), json_path)
        except Exception:
            # Indexing is recoverable on the next listing and must never mask the
            # actual deployment failure or prevent reading the persisted report.
            pass
    except OSError as log_exc:
        # Never replace the original deployment error with a log-writing error.
        report["log_write_error"] = f"错误报告无法写入磁盘：{type(log_exc).__name__}；请复制当前错误摘要。"
        report["local_path"] = ""
    return redact_data(report, secrets)


def console_summary(report):
    parts = [f"[{report['code']}] {report['title']}", f"失败阶段：{report['stage_name']}；发生时间：{report['at']}", f"原始错误：{report['original_error']}"]
    parts.extend(f"{i}. {step}" for i, step in enumerate(report["suggestions"], 1))
    parts.append(f"报告编号：{report['error_id']}")
    parts.append(f"详细错误日志：{report['local_path']}" if report.get("local_path") else report.get("log_write_error", "日志未保存"))
    return "\n".join(parts)


def report_path(root, error_id, suffix=".log"):
    if not re.fullmatch(r"ERR-\d{8}-\d{6}-[a-f0-9]{8}", error_id):
        raise ValueError("错误报告编号格式不正确")
    day = error_id[4:12]
    path = Path(root) / "error-logs" / f"{day[:4]}-{day[4:6]}-{day[6:]}" / (error_id + suffix)
    if not path.is_file():
        raise ValueError("错误报告不存在")
    return path


def list_reports(root, limit=50):
    reports = []
    for path in sorted((Path(root) / "error-logs").glob("*/ERR-*.json"), reverse=True):
        try:
            reports.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        if limit is not None and len(reports) >= limit:
            break
    return reports
