"""Standalone Linux worker: Python 3.8+, standard library only.

Uploaded over authenticated SSH. stdout is a JSONL event protocol. No secrets
are written to the journal. File operations reject symlinks and special files.
"""
import argparse
import hashlib
import inspect
import tempfile
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import traceback
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

MAX_FILES = 100000
MAX_EXPANDED = 10 * 1024**3
MAX_UPLOAD = 2 * 1024**3
MAX_JARS = 2000
WORKER_VERSION = "0.15.0"
CURRENT_STAGE = "preflight"


class ApplicationLockError(FileExistsError):
    """An existing lock is evidence to inspect, never permission to remove it."""


class PlanValidationError(ValueError):
    """A missing or changed confirmed plan; no application mutation is allowed."""


def runtime_details():
    try:
        supports_missing_ok = "missing_ok" in inspect.signature(Path.unlink).parameters
    except (TypeError, ValueError):
        supports_missing_ok = None
    return dict(worker_version=WORKER_VERSION, python_version=sys.version.split()[0], python_executable=sys.executable,
                pathlib_file=getattr(sys.modules.get(Path.__module__), "__file__", "未知"),
                unlink_supports_missing_ok=supports_missing_ok)


def acquire_application_lock(lock):
    try:
        return os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        owner = {}
        try:
            with lock.open("r", encoding="utf-8") as source:
                value = json.loads(source.read(4096))
                if isinstance(value, dict):
                    owner = {k: str(value[k])[:160] for k in ("job", "pid", "at") if isinstance(value.get(k), (str, int))}
        except (OSError, ValueError):
            pass
        description = "；".join("{}={}".format(k, v) for k, v in owner.items()) or "锁内容无法读取或格式不完整"
        raise ApplicationLockError("应用互斥锁已存在：{}；{}。本次未执行部署或重启，请先核对旧任务及其进程状态".format(lock, description)) from exc


def release_application_lock(lock, primary_error):
    try:
        # Do not require the missing_ok keyword: remote interpreters/pathlib can
        # differ from the interactive login environment.
        lock.unlink()
    except FileNotFoundError:
        pass
    except Exception as cleanup_error:
        details = dict(lock_path=str(lock), cleanup_error="{}: {}".format(type(cleanup_error).__name__, cleanup_error))
        if primary_error is not None:
            # Preserve both the failure stage and the original exception.
            try:
                emit(CURRENT_STAGE, "应用锁清理失败，原始失败原因保留；请核对旧任务结束后处理遗留锁：" + str(lock), warning=True, **details)
            except OSError:
                pass
        else:
            emit("lock_cleanup", "任务动作已结束，但应用锁清理失败，请核对状态后处理遗留锁", **details)
            raise RuntimeError("任务动作已结束，但应用锁清理失败：{}；请勿直接重复部署或重启".format(lock)) from cleanup_error


def safe_detail(value, secret=""):
    value = str(value)
    value = re.sub(r"(?im)((?:PLUMELOG_REDIS_AUTH|NACOS_PASSWORD)\s*=\s*)[^\r\n]*", r"\1[已隐藏]", value)
    if secret:
        value = value.replace(secret, "[已隐藏]")
    return re.sub(r"(?i)((?:password|passwd|pwd|passphrase|access[_-]?token|token|密码|口令)\s*[\"']?\s*[:=]\s*[\"']?)[^\s,;\"']+", r"\1[已隐藏]", value)


def file_tail(path, count=40):
    try:
        with open(path, "rb") as source:
            source.seek(max(0, source.seek(0, 2) - 65536))
            return b"\n".join(source.read().splitlines()[-count:]).decode("utf-8", errors="replace")
    except OSError:
        return "无法读取脚本输出"


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def emit(stage, message, **data):
    global CURRENT_STAGE
    CURRENT_STAGE = stage
    print(json.dumps(dict(stage=stage, message=message, at=timestamp(), **data), ensure_ascii=False), flush=True)


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def relative_name(name):
    if not name or "\\" in name or "\x00" in name or any(ord(c) < 32 for c in name):
        raise ValueError("物料包含非法文件名")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or ":" in name or not path.parts:
        raise ValueError("物料路径必须位于包内，不能包含绝对路径或 ..")
    return path.as_posix()


def inspect_package(path, original_name=None):
    path = Path(path)
    name = original_name or path.name
    if path.stat().st_size > MAX_UPLOAD:
        raise ValueError("单个物料不能超过 2 GiB")
    kind = "jar" if name.lower().endswith(".jar") else "zip" if name.lower().endswith(".zip") else "tar.gz" if name.lower().endswith((".tar.gz", ".tgz")) else "tar" if name.lower().endswith(".tar") else ""
    if not kind:
        raise ValueError("只支持 .tar.gz、.tgz、.tar、.zip 和 .jar")
    if kind == "jar":
        if not zipfile.is_zipfile(path):
            raise ValueError("JAR 不是有效的 ZIP/JAR 文件")
        return dict(kind=kind, root="", files=[dict(path=name, size=path.stat().st_size)], jar_identities={name: jar_identity(path)}, recommended_mode="incremental", reason="单 JAR 先探测模块与实际位置，再确认增量替换", manifest={}, ignored=[], sha256=digest(path))
    entries, manifest, total = [], {}, 0
    archive = zipfile.ZipFile(path) if kind == "zip" else tarfile.open(path, "r:*")
    with archive:
        seen = set()
        members = archive.infolist() if kind == "zip" else archive
        for member in members:
            raw = member.orig_filename if kind == "zip" else member.name
            if raw.rstrip("/") in {"", "."}:
                continue
            rel = relative_name(raw)
            directory = member.is_dir() if kind == "zip" else member.isdir()
            mode = (member.external_attr >> 16) if kind == "zip" else member.mode
            if kind == "zip":
                filetype = stat.S_IFMT(mode)
                if filetype not in {0, stat.S_IFREG, stat.S_IFDIR} or member.flag_bits & 1:
                    raise ValueError("不支持符号链接、特殊文件或加密 ZIP")
            elif not member.isfile() and not member.isdir():
                raise ValueError("物料不能包含符号链接、硬链接或特殊文件")
            if rel in seen:
                raise ValueError("物料包含重复路径：" + rel)
            seen.add(rel)
            if len(seen) > MAX_FILES:
                raise ValueError("物料文件数量超限")
            if directory:
                continue
            size = member.file_size if kind == "zip" else member.size
            total += size
            if total > MAX_EXPANDED:
                raise ValueError("解压总大小不能超过 10 GiB")
            if rel == "deploy.json":
                if size > 65536:
                    raise ValueError("deploy.json 过大")
                source = archive.open(member) if kind == "zip" else archive.extractfile(member)
                with source:
                    manifest = json.loads(source.read().decode("utf-8"))
                if not isinstance(manifest, dict) or manifest.get("mode", "incremental") not in {"incremental", "full"}:
                    raise ValueError("deploy.json 格式或 mode 无效")
                continue
            entries.append(dict(path=rel, size=size, mode=mode & 0o777))
    if not entries:
        raise ValueError("物料不包含可部署文件")
    fileset = {e["path"] for e in entries}
    for name in fileset:
        if any(str(p) in fileset for p in PurePosixPath(name).parents if str(p) != "."):
            raise ValueError("物料文件与目录冲突")
    root = manifest.get("root", "")
    if root:
        root = relative_name(root).rstrip("/")
        if any(not e["path"].startswith(root + "/") for e in entries):
            raise ValueError("deploy.json root 未包含全部部署文件")
    else:
        first = {e["path"].split("/")[0] for e in entries}
        if len(first) == 1 and all("/" in e["path"] for e in entries):
            candidate = next(iter(first))
            children = {e["path"].split("/")[1] for e in entries}
            has_boot = candidate + "/bin/boot.conf" in fileset and len(children) > 1
            if ({"bin", "config"}.issubset(children) or has_boot) and candidate not in {"lib", "bin", "config", "logs", "static", "assets", "web", "classes"}:
                root = candidate
    for entry in entries:
        entry["source"] = entry["path"]
        if root:
            entry["path"] = entry["path"][len(root) + 1:]
    mode = manifest.get("mode", "incremental")
    reason = "采用 deploy.json 声明；仍需人工确认" if "mode" in manifest else "缺少部署清单，无法可靠判断全量；保守建议增量"
    identities = {}
    jars = [e for e in entries if has_jars([e["path"]])]
    if len(jars) > MAX_JARS:
        raise ValueError("单包 JAR 超过 2000 个，请拆分部署批次")
    if jars:
        with (zipfile.ZipFile(path) if kind == "zip" else tarfile.open(path, "r:*")) as source:
            for entry in jars:
                member = source.open(entry["source"]) if kind == "zip" else source.extractfile(entry["source"])
                with member, tempfile.TemporaryFile() as temporary:
                    shutil.copyfileobj(member, temporary, 1024 * 1024)
                    temporary.seek(0)
                    identities[entry["path"]] = jar_identity(temporary)
    return dict(kind=kind, root=root, files=entries, jar_identities=identities, recommended_mode=mode, reason=reason, manifest=manifest, ignored=[], sha256=digest(path))


def assert_no_symlink(path):
    path = Path(path)
    for part in [path, *path.parents]:
        if part.is_symlink():
            raise ValueError("路径不能经过符号链接：" + str(part))


def validate_roots(app, backup, staging):
    roots = [Path(p) for p in (app, backup, staging)]
    forbidden = {"/usr/bin", "/usr/lib", "/var/log", "/etc/init.d"}
    for path in roots:
        if not path.is_absolute() or ".." in path.parts or len(path.parts) < 3 or str(path) in forbidden:
            raise ValueError("不安全的目标目录")
        assert_no_symlink(path)
    for i, a in enumerate(roots):
        for b in roots[i + 1:]:
            if a == b or a in b.parents or b in a.parents:
                raise ValueError("应用、备份、临时目录不能互相包含")
    return roots


def tree_files(directory, protected):
    result = []
    def unreadable(exc):
        raise ValueError("目录无法完整读取，已停止操作，请检查权限：" + str(exc.filename))
    for base, dirs, files in os.walk(directory, followlinks=False, onerror=unreadable):
        rel = Path(base).relative_to(directory)
        if rel == Path("."):
            dirs[:] = [d for d in dirs if d not in protected]
            files = [f for f in files if f not in protected]
        for name in dirs + files:
            item = Path(base) / name
            if item.is_symlink():
                raise ValueError("部署范围含符号链接，请明确迁移后再部署：" + str(item))
            if not item.is_dir() and not item.is_file():
                raise ValueError("部署范围含特殊文件：" + str(item))
        result.extend((Path(base) / name).relative_to(directory).as_posix() for name in files)
    return sorted(result)


def extract_package(archive_path, plan, destination, protected, jar_target="", release_bin=False):
    destination.mkdir(parents=True, exist_ok=False)
    files, skipped = [], []
    if plan["kind"] == "jar":
        target = jar_target or plan["files"][0]["path"]
        if relative_name(target) != PurePosixPath(target).name:
            raise ValueError("JAR 目标文件名不能含目录")
        shutil.copyfile(archive_path, destination / target)
        os.chmod(destination / target, 0o644)
        return [target], []
    archive = zipfile.ZipFile(archive_path) if plan["kind"] == "zip" else tarfile.open(archive_path, "r:*")
    with archive:
        for item in plan["files"]:
            rel = item["path"]
            if PurePosixPath(rel).parts[0] in protected and not (release_bin and rel.startswith("bin/") and rel != BOOT_FILE):
                skipped.append(rel)
                continue
            target = destination / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            source = archive.open(item["source"]) if plan["kind"] == "zip" else archive.extractfile(item["source"])
            with source, open(target, "xb") as out:
                shutil.copyfileobj(source, out, 1024 * 1024)
            if target.stat().st_size != item["size"]:
                raise ValueError("解压文件长度不符：" + rel)
            os.chmod(target, item["mode"] or 0o644)
            files.append(rel)
    if not files:
        raise ValueError("物料只有受保护目录，没有可部署文件")
    return sorted(files), skipped


def write_json(path, data):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def backup_label(value):
    """Keep Chinese display names readable and confined to a single path component."""
    label = unicodedata.normalize("NFC", value)
    label = re.sub(r'[/\\:*?"<>|\x00-\x1f\x7f]+', "_", label).strip(" .") or "app"
    raw = label.encode("utf-8")
    # Leave room for an 80-byte server ID, separators, time and a 32-byte ID.
    if len(raw) > 120:
        label = raw[:111].decode("utf-8", errors="ignore") + "_" + hashlib.sha256(raw).hexdigest()[:8]
    return label


def backup_name(server_id, application_name, stamp, reference):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", server_id):
        raise ValueError("备份目录缺少有效的服务器标识")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,31}", reference):
        raise ValueError("备份目录的批次或任务编号无效")
    if not re.fullmatch(r"[0-9]{14}", stamp):
        raise ValueError("备份目录时间格式无效")
    return "-".join((server_id, backup_label(application_name), stamp, reference))


def backup_preview(root, server_id, application_name, batch_id=""):
    suffix = batch_id or "<任务ID>"
    return str(PurePosixPath(root) / "-".join((server_id, backup_label(application_name), "<YYYYMMDDHHmiss>", suffix)))


def reserve_backup(backup_root, spec, stamp):
    cfg = spec["app"]
    server_id = cfg.get("server_id") or spec.get("server_id") or "local"
    name = cfg.get("name") or Path(cfg["directory"]).name
    batch = spec.get("batch_id", "")
    # Two same-named instances on one host can finish within one second.
    # mkdir is exclusive even across processes sharing the backup volume.
    for reference in (batch, spec["job_id"]):
        if not reference:
            continue
        dest = backup_root / backup_name(server_id, name, stamp, reference)
        assert_no_symlink(dest)
        try:
            dest.mkdir(mode=0o700)
        except FileExistsError:
            if reference == spec["job_id"]:
                raise ValueError("备份目录已存在，拒绝覆盖：" + str(dest))
            continue
        return dest, dict(server_id=server_id, application_name=name, backup_time=stamp,
                          batch_id=batch, backup_id=reference)
    raise ValueError("缺少备份任务编号")


def backup_files(app, selected, staging, backup_root, spec, planned):
    emit("backup", "正在备份并生成 SHA-256 清单", files=len(selected))
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    tmp = staging / "backup-pending"
    (tmp / "files").mkdir(parents=True)
    records = []
    for rel in selected:
        source, target = app / rel, tmp / "files" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel.startswith("bin/"):
            assert_no_symlink(source)
            os.chmod(target.parent, 0o700)
        source_hash = digest(source)
        shutil.copy2(source, target)
        if rel == BOOT_FILE:
            os.chmod(target, 0o600)
        if digest(target) != source_hash or digest(source) != source_hash:
            raise ValueError("备份过程中源文件发生变化：" + rel)
        records.append(dict(path=rel, sha256=source_hash, size=target.stat().st_size))
    manifest = dict(version=1, created_at=timestamp(), project=spec["project_id"], application=spec["app"]["id"], directory=str(app), mode=spec["mode"], artifact_sha256=spec["sha256"], job_id=spec["job_id"], files=records, deployed_files=planned, removed_files=spec.get("removed_files", []))
    dest, identity = reserve_backup(backup_root, spec, stamp)
    manifest.update(identity)
    write_json(tmp / "manifest.json", manifest)
    # Publish the manifest last, never merge a partially copied backup into an existing one.
    for entry in ("files", "manifest.json"):
        shutil.move(str(tmp / entry), str(dest / entry))
    tmp.rmdir()
    if tmp.exists():
        raise ValueError("备份迁移后临时目录仍存在")
    if json.loads((dest / "manifest.json").read_text(encoding="utf-8")) != manifest:
        raise ValueError("备份清单迁移校验失败")
    for record in records:
        path = dest / "files" / record["path"]
        if not path.is_file() or digest(path) != record["sha256"]:
            raise ValueError("备份迁移校验失败：" + record["path"])
    emit("backup_verified", "备份已迁移且逐文件校验通过", backup=str(dest), files=len(records),
         backup_batch_id=identity["batch_id"],
         manifest_sha256=digest(dest / "manifest.json"))
    return dest, manifest


def remove_payload(app, protected, selected=None):
    if selected is not None:
        for rel in selected:
            target = app / rel
            assert_no_symlink(target)
            if target.is_file():
                target.unlink()
        return
    for item in app.iterdir():
        if item.name in protected:
            continue
        assert_no_symlink(item)
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()


def install_files(source, target, files):
    for rel in files:
        src, dest = source / rel, target / rel
        assert_no_symlink(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))


class ProbeExecutionError(RuntimeError):
    """Readiness could not be measured; this is not proof of application failure."""
    def __init__(self, message, evidence=None):
        super().__init__(message)
        self.evidence = evidence or {}


_PROBE_DEADLINE = ContextVar("field_deploy_probe_deadline", default=None)


def command(args, timeout=10, cwd=None):
    deadline = _PROBE_DEADLINE.get()
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("当前监测阶段已到时限，未继续执行探测命令")
        timeout = min(timeout, remaining)
    tool = Path(args[0]).name
    try:
        result = subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ProbeExecutionError("探测命令 " + tool + " 超过单次时限（" + str(round(timeout, 3)) + " 秒）；无法据此判断应用是否启动",
                                  {"探测工具": tool, "单次时限秒": round(timeout, 3), "探测状态": "命令超时"}) from None
    except OSError as exc:
        raise ProbeExecutionError("无法运行探测命令 " + tool + "：" + type(exc).__name__,
                                  {"探测工具": tool, "系统错误码": exc.errno, "探测状态": "命令不可用"}) from None
    return result.returncode, result.stdout.decode("utf-8", errors="replace"), result.stderr.decode("utf-8", errors="replace")


def matching_processes(keyword):
    args = ["ps", "-axww", "-o", "pid=,command="] if sys.platform == "darwin" else ["ps", "-eww", "-o", "pid=,args="]
    code, out, _ = command(args)
    if code:
        raise ProbeExecutionError("ps 探测命令返回失败，无法采集应用进程", {"探测工具": "ps", "退出码": code})
    own = {str(os.getpid()), str(os.getppid())}
    result = []
    for line in out.splitlines():
        row = line.strip().split(None, 1)
        if len(row) != 2 or not row[0].isdigit() or row[0] in own or keyword not in row[1]:
            continue
        # A manual grep running during deployment is not the application.
        executable = Path(row[1].split(None, 1)[0]).name
        if executable not in {"grep", "egrep", "fgrep", "pgrep"}:
            result.append(row[0])
    return result


class ListenerPids(set):
    def __init__(self, values, evidence):
        super().__init__(values)
        self.evidence = evidence


def listening_pids(port):
    executable = shutil.which("lsof") if sys.platform == "darwin" else (shutil.which("ss") or shutil.which("netstat"))
    if not executable:
        needed = "lsof" if sys.platform == "darwin" else "ss 或 netstat"
        raise ProbeExecutionError("目标环境缺少 " + needed + "，无法检查监听端口", {"端口": port, "探测状态": "工具缺失"})
    tool = Path(executable).name
    args = [executable, "-nP", "-a", "-iTCP:" + str(port), "-sTCP:LISTEN", "-Fpn"] if sys.platform == "darwin" else [executable, "-lntp"]
    code, out, error = command(args)
    if code and not (tool == "lsof" and code == 1 and not out.strip() and not error.strip()):
        raise ProbeExecutionError("端口探测命令 " + tool + " 返回失败", {"探测工具": tool, "端口": port, "退出码": code})
    result = set()
    endpoints = []
    if tool == "lsof":
        pid = None
        for line in out.splitlines():
            if line.startswith("p"):
                pid = line[1:] if line[1:].isdigit() else None
            elif line.startswith("n") and re.search(r":" + str(port) + r"$", line[1:]):
                endpoints.append(line[1:])
                if pid:
                    result.add(pid)
        return ListenerPids(result, {"探测工具": tool, "端口": port, "已监听": bool(endpoints),
            "本地地址": sorted(set(endpoints)), "PID可见": bool(result), "探测状态": "成功"})
    for line in out.splitlines():
        columns = line.split()
        if len(columns) < 5:
            continue
        # ss may prepend Netid; netstat has proto/recv/send/local/peer/state/pid.
        offset = 1 if tool == "ss" and columns[0].lower() in {"tcp", "tcp6", "udp", "udp6"} else 0
        local = columns[3 + offset]
        if not re.search(r":" + str(port) + r"$", local):
            continue
        endpoints.append(local)
        if tool == "ss":
            result.update(re.findall(r"pid=(\d+)", line))
            result.update(re.findall(r'\("[^\"]+",\s*(\d+),\s*\d+\)', line))
        else:
            result.update(re.findall(r"\b(\d+)/", line))
    return ListenerPids(result, {"探测工具": tool, "端口": port, "已监听": bool(endpoints),
        "本地地址": sorted(set(endpoints)), "PID可见": bool(result), "探测状态": "成功"})


def log_cursor(path):
    try:
        st = Path(path).stat()
        return dict(inode=st.st_ino, size=st.st_size)
    except FileNotFoundError:
        return dict(inode=0, size=0)


def registration_ok(config, host, port, evidence=None):
    evidence = evidence if evidence is not None else {}
    evidence.clear()
    expected_ip = config.get("instance_ip") or host
    expected_port = config.get("instance_port") or port
    parsed_url = urllib.parse.urlsplit(config["url"])
    evidence.update(接口地址=urllib.parse.urlunsplit((parsed_url.scheme, parsed_url.netloc, parsed_url.path, "", "")), 服务名=config["service"], 预期实例=f"{expected_ip}:{expected_port}", 分组=config.get("group", "DEFAULT_GROUP"), 命名空间=config.get("namespace", ""))
    query = dict(serviceName=config["service"], groupName=config.get("group", "DEFAULT_GROUP"), healthyOnly="true")
    if config.get("namespace"):
        query["namespaceId"] = config["namespace"]
    if config.get("cluster"):
        query["clusters"] = config["cluster"]
    if config.get("access_token"):
        query["accessToken"] = config["access_token"]
    url = config["url"].rstrip("/") + "/v1/ns/instance/list?" + urllib.parse.urlencode(query)
    # Avoid ambient proxy settings and token-bearing redirects.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        deadline = _PROBE_DEADLINE.get()
        request_timeout = min(5, max(0.001, deadline - time.monotonic())) if deadline is not None else 5
        with opener.open(url, timeout=request_timeout) as response:
            evidence["HTTP状态"] = response.status
            data = json.loads(response.read(2 * 1024 * 1024))
        evidence["返回实例数"] = len(data.get("hosts", []))
        evidence["匹配IP端口实例"] = [{k: x.get(k) for k in ("ip", "port", "healthy", "enabled")} for x in data.get("hosts", []) if x.get("ip") == expected_ip and x.get("port") == expected_port]
        return any(x.get("ip") == expected_ip and x.get("port") == expected_port and x.get("healthy") is True and x.get("enabled", True) is True for x in data.get("hosts", []))
    except Exception as exc:
        evidence["最近异常类型"] = type(exc).__name__
        if hasattr(exc, "code"):
            evidence["HTTP状态"] = exc.code
        return False


def poll(stage, check, timeout, description):
    started = time.monotonic()
    deadline = started + timeout
    attempts = 0
    token = _PROBE_DEADLINE.set(deadline)
    emit(stage, description, timeout_seconds=timeout, elapsed_seconds=0, attempts=0, timeout_scope="per_stage")
    def measurement(elapsed):
        return dict(timeout_seconds=timeout, elapsed_seconds=round(max(0, elapsed), 3), attempts=attempts,
                    timeout_scope="per_stage", evidence=getattr(check, "evidence", {}) or {})
    def expired(elapsed, detail=""):
        emit(stage, "阶段等待已到时限，保留最后一次监测结果" + detail, outcome="timeout", **measurement(elapsed))
        raise TimeoutError(description + "：阶段超时（配置 " + str(timeout) + " 秒，实测 " + str(round(elapsed, 3)) +
                           " 秒，探测 " + str(attempts) + " 次；采集时间 " + timestamp() + "）")
    try:
        while True:
            attempts += 1
            try:
                ready = check()
            except ProbeExecutionError as exc:
                elapsed = time.monotonic() - started
                check.evidence = {**(getattr(check, "evidence", {}) or {}), "探测错误": exc.evidence}
                if elapsed >= timeout:
                    expired(elapsed, "；本次探测未在阶段时限内结束")
                emit(stage, "探测未能完成；不能据此认定应用启动失败", outcome="probe_error", **measurement(elapsed))
                raise
            except TimeoutError:
                expired(time.monotonic() - started, "；监测预算已耗尽")
            elapsed = time.monotonic() - started
            if elapsed > timeout or (not ready and elapsed >= timeout):
                expired(elapsed)
            if ready:
                emit(stage, "检查通过", outcome="ready", **measurement(elapsed))
                return
            time.sleep(min(3, timeout - elapsed))
            elapsed = time.monotonic() - started
            if elapsed >= timeout:
                expired(elapsed)
    finally:
        _PROBE_DEADLINE.reset(token)


def monitor(app, host, cursor):
    timeout = app.get("timeout_seconds", 180)
    keyword = app.get("process_keyword") or app.get("module_id") or app["name"]
    def process_ready():
        if app.get("_restart_output"):
            check_java_failure(Path(app["_restart_output"]), app)
        process_ready.evidence = {"进程关键字": keyword, "匹配PID": [], "端口及监听PID": {}, "端口探测": {}}
        pids = set(matching_processes(keyword))
        ports = ([app["port"]] if app.get("port") else []) + app.get("additional_ports", [])
        listening, details = {}, {}
        process_ready.evidence["匹配PID"] = sorted(pids)
        for port in dict.fromkeys(ports):
            owners = listening_pids(port)
            listening[str(port)] = sorted(owners)
            details[str(port)] = getattr(owners, "evidence", {})
            process_ready.evidence.update({"端口及监听PID": listening, "端口探测": details})
            if details[str(port)].get("已监听") and not owners:
                raise ProbeExecutionError("端口 " + str(port) + " 已监听，但无法读取所属 PID；请核对当前账号的进程查看权限，不能按应用未启动处理", details[str(port)])
        process_ready.evidence["未就绪原因"] = ("未找到匹配进程，请核对进程关键字" if not pids else
            "部分端口未监听或所属 PID 不属于匹配进程" if not all(bool(pids & set(owners)) for owners in listening.values()) else "")
        return bool(pids) and all(bool(pids & set(owners)) for owners in listening.values())
    poll("process", process_ready, timeout, "每 3 秒检查应用进程及其监听端口")
    path = app.get("log_path")
    if not path:
        raise ValueError("未配置启动日志路径")
    patterns = [p.replace("{applicationName}", app.get("module_id") or app["name"]) for p in app.get("success_patterns", [])]
    if not patterns:
        raise ValueError("未配置启动成功日志关键字")
    state = dict(cursor)
    state["overlap"] = b""
    def log_ready():
        if app.get("_restart_output"):
            check_java_failure(Path(app["_restart_output"]), app)
        try:
            st = Path(path).stat()
            log_ready.evidence = {"日志路径": path, "日志编码": app.get("log_encoding", "utf-8"), "成功关键字": patterns, "当前大小": st.st_size, "读取起点": state["size"], "文件存在": True}
            if st.st_ino != state["inode"] or st.st_size < state["size"]:
                state.update(inode=st.st_ino, size=0, overlap=b"")
            # Check the boundary too: detects copytruncate followed by rapid regrowth.
            with open(path, "rb") as source:
                boundary = state.get("boundary", b"")
                if boundary and state["size"] >= len(boundary):
                    source.seek(state["size"] - len(boundary))
                    if source.read(len(boundary)) != boundary:
                        state.update(size=0, overlap=b"")
                source.seek(state["size"])
                matched = False
                while source.tell() < st.st_size:
                    deadline = _PROBE_DEADLINE.get()
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError("启动日志读取已到本阶段时限")
                    chunk = source.read(min(1024 * 1024, st.st_size - source.tell()))
                    if not chunk:
                        break
                    content = state["overlap"] + chunk
                    if any(pattern in content.decode(app.get("log_encoding", "utf-8"), errors="replace") for pattern in patterns):
                        matched = True
                    state["overlap"] = content[-4096:]
                state["size"] = source.tell()
                source.seek(max(0, state["size"] - 128))
                state["boundary"] = source.read(min(128, state["size"]))
            return matched
        except FileNotFoundError:
            log_ready.evidence = {"日志路径": path, "文件存在": False}
            return False
        except OSError as exc:
            raise ProbeExecutionError("无法读取启动日志：" + type(exc).__name__ + "；请核对日志路径及读取权限",
                                      {"日志路径": path, "系统错误码": exc.errno}) from None
    poll("log", log_ready, timeout, "每 3 秒读取本次启动后的新增日志")
    config = app.get("nacos", {})
    if config.get("enabled"):
        def nacos_check():
            ready = registration_ok(config, host, app.get("port"), nacos_check.evidence)
            if nacos_check.evidence.get("HTTP状态") in {401, 403, 404}:
                raise ProbeExecutionError("Nacos 探活接口返回 " + str(nacos_check.evidence["HTTP状态"]) + "；请核对鉴权与接口地址，不能按服务未注册处理", nacos_check.evidence)
            return ready
        nacos_check.evidence = {}
        poll("nacos", nacos_check, timeout, "每 3 秒检查 Nacos 中本机实例的健康注册状态")
    else:
        emit("nacos", "未启用注册检查", skipped=True)


RESTART_SHELL = r'''
app_bin=$1
configured_java_home=$2
check_java=$3
shift 3
if [ -n "$configured_java_home" ]; then
    export JAVA_HOME="$configured_java_home"
    export PATH="$JAVA_HOME/bin:$PATH"
fi
cd -- "$app_bin" || exit 72
printf '[FIELD-DEPLOY] user=%s JAVA_HOME=%s\n' "$(id -un)" "${JAVA_HOME:-未设置}"
if [ "$check_java" = 1 ]; then
    if [ -n "$configured_java_home" ]; then
        java_bin="$JAVA_HOME/bin/java"
        printf '[FIELD-DEPLOY JAVA] executable=%s\n' "$java_bin"
        if [ ! -f "$java_bin" ]; then
            printf '[FIELD-DEPLOY JAVA] 找不到 java：%s\n' "$java_bin"
            exit 127
        fi
        if [ ! -x "$java_bin" ]; then
            printf '[FIELD-DEPLOY JAVA] Java 执行权限不足：%s\n' "$java_bin"
            ls -ld -- "$java_bin" 2>/dev/null
            exit 126
        fi
        "$java_bin" -version || { code=$?; printf '[FIELD-DEPLOY JAVA] java -version 失败，退出码=%s，请核对目录权限、noexec 或 SELinux\n' "$code"; exit "$code"; }
    else
        java_bin=$(type -P java) || java_bin='未在登录 PATH 中定位，由 restart.sh 设置'
        printf '[FIELD-DEPLOY JAVA] login_executable=%s\n' "$java_bin"
    fi
fi
exec bash ./restart.sh "$@"
'''


def restart_command(app, script):
    text = script.read_text(encoding="utf-8", errors="replace")[:256000]
    directory = script.parent.parent
    java_app = bool(app.get("java_home") or re.search(r"\bjava\b|JAVA_HOME|\.jar\b", text)
                    or next(directory.glob("*.jar"), None) or next((directory / "lib").glob("*.jar"), None))
    return ["bash", "-lc" if app.get("login_shell", True) else "-c", RESTART_SHELL,
            "field-deploy-restart", str(script.parent), app.get("java_home", ""), "1" if java_app else "0", *app.get("restart_args", [])]


def check_java_failure(path, app):
    output = file_tail(path)
    lower = output.lower()
    if "java" in lower and any(x in lower for x in ("permission denied", "权限不够", "权限不足", "操作不允许")):
        emit("restart", "Java 执行权限检查失败", technical_detail=safe_detail(output, app.get("nacos", {}).get("access_token", "")))
        raise RuntimeError("Java 无法执行：权限不足。请核对登录环境中实际 Java 路径、文件及父目录权限、noexec/SELinux；可在应用元数据指定 JAVA_HOME")
    if "java" in lower and any(x in lower for x in ("command not found", "找不到 java", "no such file or directory", "没有那个文件或目录")):
        emit("restart", "Java 路径检查失败", technical_detail=safe_detail(output, app.get("nacos", {}).get("access_token", "")))
        raise RuntimeError("Java 路径不可用，请在应用元数据指定正确 JAVA_HOME，并核对登录 shell 环境")
    if "[field-deploy java] java -version 失败" in lower:
        emit("restart", "配置的 Java 运行检查失败", technical_detail=safe_detail(output, app.get("nacos", {}).get("access_token", "")))
        raise RuntimeError("配置的 Java 无法正常运行，请查看脚本输出中的 Java 路径、退出码与系统错误")


def restart_and_monitor(app, host, staging):
    script = Path(app["directory"]) / "bin" / "restart.sh"
    assert_no_symlink(script)
    if not script.is_file():
        raise ValueError("找不到 bin/restart.sh")
    if not app.get("log_path"):
        raise ValueError("重启前必须配置启动日志路径")
    cursor = log_cursor(app["log_path"])
    if cursor["size"]:
        with open(app["log_path"], "rb") as source:
            source.seek(max(0, cursor["size"] - 128))
            cursor["boundary"] = source.read(min(128, cursor["size"]))
    limit = app.get("timeout_seconds", 180)
    started = time.monotonic()
    emit("restart", "执行 bin/restart.sh" + (" -l y" if app.get("restart_args") else "") + ("（加载登录 shell 环境）" if app.get("login_shell", True) else ""),
         timeout_seconds=limit, elapsed_seconds=0, attempts=1, timeout_scope="per_stage")
    # Capture shell output in a private file. Descendants inheriting stdout must
    # not keep the SSH JSON stream open; no shell interpolation of user data.
    with open(staging / "restart-output.log", "ab") as out:
        process = subprocess.Popen(restart_command(app, script), cwd=script.parent, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = process.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            # A restart may already have affected the application; do not retry it.
            elapsed = round(time.monotonic() - started, 3)
            emit("restart", "重启脚本等待已到时限；保留脚本进程与应用现场", timeout_seconds=limit,
                 elapsed_seconds=elapsed, attempts=1, timeout_scope="per_stage", outcome="timeout",
                 evidence={"脚本PID": getattr(process, "pid", None), "返回退出码": False, "自动重试": False})
            raise TimeoutError(f"重启脚本执行超时（配置 {limit} 秒，实测 {elapsed} 秒）；任务停止等待，应用是否已启动请查看应用日志")
    check_java_failure(staging / "restart-output.log", app)
    if code:
        emit("restart", "脚本返回失败，已采集末尾输出", exit_code=code, technical_detail=safe_detail(file_tail(staging / "restart-output.log"), app.get("nacos", {}).get("access_token", "")))
        raise RuntimeError("restart.sh 返回非零退出码：" + str(code))
    emit("restart", "重启命令执行成功", exit_code=code, timeout_seconds=limit,
         elapsed_seconds=round(time.monotonic() - started, 3), attempts=1, timeout_scope="per_stage", outcome="ready")
    monitor({**app, "_restart_output": str(staging / "restart-output.log")}, host, cursor)


def jar_module(path):
    """Only recognize common unclassified Maven-style versions; ambiguous names stay exact."""
    name = PurePosixPath(path)
    match = re.fullmatch(r"(.+?)-\d+(?:\.\d+){1,3}(?:-(?:SNAPSHOT|RELEASE|Final|GA|RC\d*|M\d*|beta\d*|alpha\d*))?\.jar", name.name, re.I)
    return (str(name.parent), match[1]) if match else None


def incremental_selection(incoming, existing, jar_match_mode="exact"):
    selected = set(incoming) & set(existing)
    obsolete = set()
    if jar_match_mode == "module":
        by_module = {}
        for path in incoming:
            key = jar_module(path)
            if key:
                if key in by_module:
                    raise ValueError("物料包含同一模块的多个 JAR 版本，请先保留唯一版本：" + key[1])
                by_module[key] = path
        for path in existing:
            key = jar_module(path)
            if key in by_module and path != by_module[key]:
                obsolete.add(path)
    return sorted(selected | obsolete), sorted(obsolete)


def jar_subdirectory(value):
    value = value.strip()
    if not value or value == ".":
        return value
    if value.startswith("/") or "\\" in value or any(ord(c) < 32 for c in value) or any(p in {"", ".", ".."} for p in value.split("/")) or ":" in value:
        raise ValueError("JAR 替换子目录必须是相对应用根目录的路径，例如 target/lib；不允许绝对路径或 ..")
    return str(PurePosixPath(value))


def has_jars(files):
    return any(f.lower().endswith(".jar") for f in files)


def deployment_protected(app_cfg):
    app = Path(app_cfg["directory"])
    protected = set(["bin", "config", *app_cfg.get("protected_dirs", [])])
    if app_cfg.get("log_path") and app in Path(app_cfg["log_path"]).parents:
        protected.add(Path(app_cfg["log_path"]).relative_to(app).parts[0])
    return protected


def jar_identity(path):
    """Read bounded module metadata only; never load classes or extract a JAR."""
    try:
        with zipfile.ZipFile(path) as archive:
            records = []
            manifests = []
            for info in archive.infolist():
                if re.fullmatch(r"META-INF/maven/[^/]+/[^/]+/pom\.properties", info.filename):
                    records.append(info)
                elif info.filename.upper() == "META-INF/MANIFEST.MF":
                    manifests.append(info)
            if len(records) > 32 or len(manifests) > 1:
                return dict(kind="ambiguous", module="", version="", reason="包含多个模块或重复清单")
            identities = set()
            for record in records:
                if record.file_size > 65536 or record.flag_bits & 1:
                    return dict(kind="ambiguous", module="", version="", reason="模块元数据过大或加密")
                text = archive.read(record).decode("utf-8", errors="replace")
                props = {}
                for line in text.splitlines():
                    match = re.match(r"^\s*(groupId|artifactId|version)\s*[=:]\s*(.*?)\s*$", line)
                    if match:
                        props[match[1]] = match[2]
                if props.get("groupId") and props.get("artifactId"):
                    identities.add((props["groupId"], props["artifactId"], props.get("version", "")))
            if len(identities) == 1:
                group, artifact, version = next(iter(identities))
                return dict(kind="maven", module=group + ":" + artifact, artifact=artifact, version=version)
            if len(identities) > 1:
                return dict(kind="ambiguous", module="", version="", reason="JAR 内包含多个 Maven 模块")
            if manifests and manifests[0].file_size <= 65536 and not manifests[0].flag_bits & 1:
                text = archive.read(manifests[0]).decode("utf-8", errors="replace").replace("\r\n", "\n")
                # Manifest continuation lines belong to the preceding attribute.
                text = text.replace("\n ", "")
                props = dict(line.split(": ", 1) for line in text.split("\n\n", 1)[0].splitlines() if ": " in line)
                module = props.get("Automatic-Module-Name") or props.get("Bundle-SymbolicName", "").split(";", 1)[0]
                if module:
                    return dict(kind="manifest", module=module, version=props.get("Implementation-Version") or props.get("Bundle-Version", ""))
                version = props.get("Implementation-Version") or props.get("Bundle-Version")
                if version:
                    return dict(kind="unknown", module="", version=version)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, NotImplementedError):
        pass
    return dict(kind="unknown", module="", version="")


BUSINESS_PREFIXES = ("aims-", "gtcp-", "treasury-", "nsosp-job", "nstc-", "bems-", "mdm-", "gcm-", "flyway-")


def business_prefixes(values=None):
    if values is None:
        return list(BUSINESS_PREFIXES)
    if not isinstance(values, (list, tuple)) or not values or len(values) > 100:
        raise ValueError("请填写 1 至 100 个业务包前缀")
    result = []
    for value in values:
        if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", value.strip()):
            raise ValueError("业务包前缀仅支持字母、数字、点、短横线和下划线，最长 80 个字符")
        lowered = value.strip().lower()
        if lowered not in result:
            result.append(lowered)
    return result


def business_jar(path, identity, prefixes):
    """Recognise by basename or a reliable internal module, never by an ancestor directory."""
    name = PurePosixPath(path).name
    if not name.lower().endswith(".jar"):
        return None
    internal = identity.get("artifact") or identity.get("module", "").rsplit(":", 1)[-1]
    match = next((p for p in sorted(prefixes, key=len, reverse=True) if name.lower().startswith(p)), None)
    if not match:
        match = next((p for p in sorted(prefixes, key=len, reverse=True) if internal.lower().startswith(p)), None)
    if not match:
        return None
    stem = name[:-4]
    parsed = re.fullmatch(r"(.+?)-(\d+(?:\.\d+){1,7}(?:[_.+-][0-9a-zA-Z_.+~-]+)?)", stem)
    version = identity.get("version") or ""
    source = "Maven" if identity.get("kind") == "maven" else "Manifest"
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+~-]{0,159}", version):
        version = parsed[2] if parsed else ""
        source = "文件名" if version else "未识别"
    module = internal if re.fullmatch(r"[a-zA-Z0-9_.-]{1,180}", internal) else (parsed[1] if parsed else stem)
    return dict(path=path, filename=name, module=module, prefix=match, version=version, version_source=source)


def business_inventory(files, prefixes, root=None, identities=None):
    rows = []
    for path in sorted(f for f in files if f.lower().endswith(".jar")):
        identity = (identities or {}).get(path)
        if identity is None:
            identity = jar_identity(root / path) if root is not None else {}
        row = business_jar(path, identity, prefixes)
        if row:
            if root is not None:
                assert_no_symlink(root / path)
                row["sha256"] = digest(root / path)
            rows.append(row)
    if len(json.dumps(rows, ensure_ascii=False).encode("utf-8")) > 1400000:
        raise ValueError("业务包清单过大，请缩小扫描范围，未保存不完整清单")
    return rows


def _jar_variant(path, identity):
    """A Maven classifier is part of the deployable artifact, not its version."""
    if identity.get("kind") != "maven" or not identity.get("version"):
        return None
    stem = PurePosixPath(path).name[:-4]
    prefix = identity["artifact"] + "-" + identity["version"]
    if stem == prefix:
        return ""
    if stem.startswith(prefix + "-"):
        return stem[len(prefix) + 1:]
    return None


def _compatible_jar(source, identity, row):
    other = row["identity"]
    strong = identity.get("kind") in {"maven", "manifest"}
    other_strong = other.get("kind") in {"maven", "manifest"}
    if identity.get("kind") == "ambiguous" or other.get("kind") == "ambiguous":
        return False
    if strong and other_strong:
        if (identity["kind"], identity["module"]) != (other["kind"], other["module"]):
            return False
        variant, old_variant = _jar_variant(source, identity), _jar_variant(row["path"], other)
        # A renamed runtime JAR must not silently select sources/tests/native variants.
        return (variant or "") == (old_variant or "")
    key, old_key = jar_module(source), jar_module(row["path"])
    return PurePosixPath(source).name == PurePosixPath(row["path"]).name or bool(key and old_key and key[1] == old_key[1])


def _choose_jar(source, identity, rows):
    """Rank independent evidence; no scan-order or highest-version fallback."""
    pool = [row for row in rows if _compatible_jar(source, identity, row)]
    if not pool:
        return [], "", []
    def finish(row, evidence):
        strong = identity.get("kind") in {"maven", "manifest"} and row["identity"].get("kind") in {"maven", "manifest"}
        return [row["path"]], evidence + (" + 内部模块信息" if strong else "（文件名线索，请核对）"), []
    if "/" in source:
        exact = [r for r in pool if r["path"] == source]
        if len(exact) == 1:
            return finish(exact[0], "应用内相对路径")
        parent = PurePosixPath(source).parent.parts
        same_directory = [r for r in pool if PurePosixPath(r["path"]).parent.parts == parent]
        if same_directory:
            pool = same_directory
        def suffix_score(row):
            old = PurePosixPath(row["path"]).parent.parts
            count = 0
            for a, b in zip(reversed(parent), reversed(old)):
                if a != b:
                    break
                count += 1
            return count
        scores = [suffix_score(row) for row in pool]
        if max(scores):
            pool = [row for row, score in zip(pool, scores) if score == max(scores)]
    named = [row for row in pool if PurePosixPath(row["path"]).name == PurePosixPath(source).name]
    if len(named) == 1:
        return finish(named[0], "同目录线索 / 完整文件名")
    if named:
        pool = named
    if identity.get("version"):
        versioned = [row for row in pool if row["identity"].get("version") == identity["version"]]
        if len(versioned) == 1:
            return finish(versioned[0], "同版本")
        if versioned:
            pool = versioned
    if len(pool) == 1:
        return finish(pool[0], "唯一模块候选")
    # During an upgrade, multiple old versions of one reliable runtime artifact in
    # one directory form one replacement group. Every old path stays visible.
    versions = {row["identity"].get("version") for row in pool}
    if (identity.get("kind") in {"maven", "manifest"} and identity.get("version") and
            identity["version"] not in versions and len(versions) > 1 and "" not in versions and None not in versions and
            len({str(PurePosixPath(row["path"]).parent) for row in pool}) == 1 and
            all(row["identity"].get("kind") == identity["kind"] and row["identity"].get("module") == identity["module"] for row in pool)):
        return sorted(row["path"] for row in pool), "同目录同模块升级（备份并移除列出的旧版本）", []
    return [], "", sorted(row["path"] for row in pool)


def _jar_output_name(source, identity, chosen, old_identity, app_cfg, single_jar):
    name = PurePosixPath(source).name
    if single_jar and app_cfg.get("jar_target"):
        name = app_cfg["jar_target"]
    elif chosen and identity.get("version") and identity.get("version") == old_identity.get("version"):
        name = PurePosixPath(chosen).name
    elif identity.get("kind") == "maven" and identity.get("version"):
        variant = _jar_variant(source, identity)
        if variant is None:
            # Renamed inputs use the existing artifact classifier when known.
            variant = _jar_variant(chosen, old_identity) if chosen else ""
            name = identity["artifact"] + "-" + identity["version"] + ("-" + variant if variant else "") + ".jar"
    elif chosen and not jar_module(source):
        name = PurePosixPath(chosen).name
    if relative_name(name) != PurePosixPath(name).name or not name.lower().endswith(".jar"):
        raise ValueError("模块元数据无法生成安全的 JAR 文件名，请核对物料或配置单文件目标名")
    return name


def _layout_destination(source, mappings, existing, resource=False):
    """Use consistent batch anchors to carry resources and new dependencies along."""
    parent = str(PurePosixPath(source).parent)
    existing_roots = {PurePosixPath(p).parts[0] for p in existing if "/" in p}
    if source in existing or ("/" in source and PurePosixPath(source).parts[0] in existing_roots):
        return source
    siblings = {str(PurePosixPath(m["target"]).parent) for m in mappings if str(PurePosixPath(m["source"]).parent) == parent}
    if not resource and len(siblings) == 1:
        return str(PurePosixPath(next(iter(siblings))) / PurePosixPath(source).name)
    if not resource and len(siblings) > 1:
        return None
    transforms = []
    for mapping in mappings:
        old = list(PurePosixPath(mapping["source"]).parent.parts)
        new = list(PurePosixPath(mapping["target"]).parent.parts)
        common = 0
        while old and new and old[-1] == new[-1]:
            old.pop(); new.pop()
            common += 1
        if not common:
            continue
        parts = PurePosixPath(source).parts
        if tuple(parts[:len(old)]) == tuple(old):
            transforms.append((len(old), str(PurePosixPath(*new, *parts[len(old):]))))
    if transforms:
        best = max(length for length, _ in transforms)
        destinations = {target for length, target in transforms if length == best}
        if len(destinations) == 1:
            return next(iter(destinations))
        return None
    # Explicit archive paths are useful even when every dependency is new.
    return source if resource or "/" in source else None


def resolve_jar_locations(app_cfg, files, existing, identities=None, choices=None, single_jar=False, targets=None):
    """Plan the whole material before mutation; UI, CLI and worker share this seam."""
    app = Path(app_cfg["directory"])
    directory = jar_subdirectory(app_cfg.get("jar_directory", ""))
    protected = deployment_protected(app_cfg)
    if directory:
        target_dir = app / directory
        assert_no_symlink(target_dir)
        if PurePosixPath(directory).parts and PurePosixPath(directory).parts[0] in protected:
            raise ValueError("JAR 替换子目录位于保护目录中")
        if not target_dir.is_dir():
            raise ValueError("JAR 替换子目录不存在，请先核对：" + str(target_dir))
    identities, choices, targets = identities or {}, choices or {}, targets or {}
    jars = [f for f in files if has_jars([f])]
    if len(jars) > MAX_JARS or (set(choices) | set(targets)) - set(jars) or set(choices) & set(targets):
        raise ValueError("JAR 数量超限或人工映射包含非本次物料")
    candidates = [p for p in existing if p.lower().endswith(".jar") and (not directory or str(PurePosixPath(p).parent) == directory)]
    if len(candidates) > MAX_JARS:
        raise ValueError("待探测 JAR 超过 2000 个，请填写替换子目录以缩小范围")
    inventory = [dict(path=p, identity=jar_identity(app / p)) for p in candidates]
    by_path = {row["path"]: row for row in inventory}
    mappings, unresolved, pending = [], [], []
    for source in sorted(jars):
        relative_name(source)
        identity = identities.get(source, dict(kind="unknown", module="", version=""))
        if source in choices:
            if choices[source] not in by_path:
                raise ValueError("人工选择的旧 JAR 不在本次探测范围内：" + choices[source])
            chosen, basis, ambiguous = [choices[source]], "人工指定", []
        else:
            chosen, basis, ambiguous = _choose_jar(source, identity, inventory)
        if source in targets:
            target = relative_name(targets[source])
            if target in existing or not target.lower().endswith(".jar"):
                raise ValueError("人工新增路径已存在或不是 JAR；已有文件请使用旧文件映射：" + target)
            mappings.append(dict(source=source, target=target, existing=[], identity=identity, old_identity={}, basis="人工指定新增路径", status="add", selection="manual"))
            continue
        if not chosen:
            pending.append((source, identity, ambiguous))
            continue
        old_identity = dict(by_path[chosen[0]]["identity"])
        if len(chosen) > 1:
            old_identity["version"] = " / ".join(by_path[path]["identity"]["version"] for path in chosen)
        name = _jar_output_name(source, identity, chosen[0], old_identity, app_cfg, single_jar)
        target = str(PurePosixPath(chosen[0]).parent / name)
        mappings.append(dict(source=source, target=target, existing=chosen, identity=identity,
                             old_identity=old_identity, basis=basis, status="replace", selection="manual" if source in choices else "auto"))
    anchors = list(mappings)
    dirs = sorted({str(PurePosixPath(p).parent) for p in candidates} | ({directory} if directory else set()))
    for source, identity, ambiguous in pending:
        name = _jar_output_name(source, identity, None, {}, app_cfg, single_jar)
        target = _layout_destination(source, anchors, existing)
        if not target and directory:
            target = str(PurePosixPath(directory) / name)
        if not target and not single_jar:
            batch_dirs = {str(PurePosixPath(m["target"]).parent) for m in anchors}
            if len(batch_dirs) == 1:
                target = str(PurePosixPath(next(iter(batch_dirs))) / name)
        if target:
            target = str(PurePosixPath(target).parent / name)
        # Conflicting metadata, unreadable identities and unresolved old copies
        # must not turn a failed replacement into an implicit addition.
        key = jar_module(source)
        conflict = any(PurePosixPath(row["path"]).name == PurePosixPath(source).name or
                       bool(key and jar_module(row["path"]) and key[1] == jar_module(row["path"])[1]) for row in inventory)
        if not ambiguous and not conflict and identity.get("kind") != "ambiguous" and target and target not in existing:
            mappings.append(dict(source=source, target=target, existing=[], identity=identity, old_identity={}, basis="包内相对路径 / 同批目录定位新增", status="add", selection="auto"))
        else:
            unresolved.append(dict(source=source, identity=identity, candidates=ambiguous, allow_new=True,
                                   new_name=name, target_directories=dirs,
                                   reason="路径、文件名及版本仍无法消除多个候选" if ambiguous else "无法可靠确定替换文件或新增位置，请选择旧文件或新增目录"))
    resource_mappings = []
    for source in files:
        if source in jars:
            continue
        target = _layout_destination(source, anchors, existing, resource=True)
        if target is None:
            raise ValueError("同批物料推导出多个资源目录，请按应用内完整相对路径重新打包：" + source)
        resource_mappings.append(dict(source=source, target=target))
    all_mappings = sorted(mappings + resource_mappings, key=lambda row: row["source"])
    mapped = [m["target"] for m in all_mappings]
    replaced = [old for mapping in mappings for old in mapping["existing"]]
    if len(set(replaced)) != len(replaced):
        raise ValueError("多个上传 JAR 指向同一个旧文件，请调整物料或映射")
    if len(set(mapped)) != len(mapped):
        raise ValueError("JAR 定位后出现重复目标路径，请调整物料目录结构")
    for mapping in all_mappings:
        target = relative_name(mapping["target"])
        if PurePosixPath(target).parts[0] in protected:
            raise ValueError("探测后的目标位于保护目录：" + target)
        if mapping.get("identity") is not None and target in existing and target not in mapping["existing"]:
            raise ValueError("推导出的目标文件已存在，请选择该旧文件并重新确认：" + target)
        if any(str(p) in mapped for p in PurePosixPath(target).parents if str(p) != "."):
            raise ValueError("物料映射后出现文件与目录冲突：" + target)
    module_targets = set()
    for mapping in mappings:
        identity = mapping["identity"]
        if identity.get("kind") in {"maven", "manifest"}:
            key = (str(PurePosixPath(mapping["target"]).parent), identity["kind"], identity["module"], _jar_variant(mapping["source"], identity) or "")
            if key in module_targets:
                raise ValueError("同一目标目录包含同模块的多个 JAR 版本，请拆分物料")
            module_targets.add(key)
    if unresolved:
        return dict(resolved=False, unresolved=unresolved, inventory=inventory, mappings=mappings, files=sorted(mapped))
    selected = sorted(set(replaced) | {m["target"] for m in resource_mappings if m["target"] in existing})
    obsolete = sorted({old for m in mappings for old in m["existing"] if old != m["target"]})
    return dict(resolved=True, files=sorted(mapped), mappings=mappings, file_mappings=all_mappings, selected=selected, removed_files=obsolete,
                existing=[dict(path=p, sha256=digest(app / p)) for p in selected])


def full_release_plan(spec, files, existing, identities):
    """Use the product dependency set, optionally pinning every live business JAR."""
    policy = spec["business_policy"]
    if policy not in ("keep", "replace"):
        raise ValueError("请选择保留或替换业务包")
    prefixes = business_prefixes(spec.get("business_prefixes"))
    root = Path(spec["app"]["directory"])
    old_ids = {p: jar_identity(root / p) for p in existing if p.lower().endswith(".jar")}
    before = business_inventory(existing, prefixes, root, old_ids)
    incoming = business_inventory([p for p in files if not p.startswith('bin/')], prefixes, identities=identities)
    if spec.get("jar_choices") or spec.get("jar_targets"):
        raise ValueError("全量物料按包内相对路径发布，不支持增量映射")
    bin_policy = spec.get("bin_policy", "keep")
    if bin_policy not in ("keep", "merge"):
        raise ValueError("请选择保留 bin 或使用新包并回填")
    protected = {r["path"] for r in before}
    skipped = ({r["path"] for r in incoming} | protected) if policy == "keep" else set()
    rest = sorted(p for p in files if p not in skipped)
    if policy == "keep":
        # The target volume may be case-insensitive on macOS.
        pinned = {p.casefold() for p in protected}
        collision = {p for p in rest if p.casefold() in pinned}
        collision.update((set(files) & protected) - {r["path"] for r in incoming})
        if collision:
            raise ValueError("新版普通依赖与现场业务包路径冲突，无法同时保留，请核对物料：" + sorted(collision)[0])
    if not any(not p.startswith("bin/") for p in rest):
        raise ValueError("没有可发布的非保护程序文件，请核对物料和业务包选项")
    # With keep, every non-business JAR leaves the runtime, including discontinued
    # dependencies. Non-JAR files outside the release retain their previous behaviour.
    if policy == "keep":
        selected = (set(old_ids) - protected) | set(existing).intersection(rest)
    else:
        selected = set(existing)
    for path in rest:
        if path.startswith("bin/"):
            if bin_policy != "merge" or path == BOOT_FILE:
                raise ValueError("bin 文件与计划选项不一致")
            assert_no_symlink(root / path)
            if (root / path).exists():
                if not (root / path).is_file():
                    raise ValueError("bin 文件类型冲突：" + path)
                selected.add(path)
    evidence = hashlib.sha256()
    for path in sorted(selected):
        evidence.update(digest(root / path).encode("ascii"))
    result = dict(resolved=True, files=rest, mappings=[], selected=sorted(selected),
                  dependency_before=len(old_ids)-len(before),
                  dependency_incoming=sum(p.lower().endswith(".jar") and not p.startswith("bin/") for p in files)-len(incoming),
                  removed_files=sorted(selected.difference(rest)), existing_digest=evidence.hexdigest(),
                  business_skipped=sorted(set(files) & skipped), bin_policy=bin_policy)
    if sys.platform == "darwin":
        reserved = {s.casefold() for s in deployment_protected(spec["app"])}
        for path in rest:
            if path.split("/", 1)[0].casefold() in reserved and (not path.startswith("bin/") or path.casefold() == BOOT_FILE):
                raise ValueError("文件路径与保护目录或启动配置大小写冲突：" + path)
    if bin_policy == "merge":
        current_boot = read_boot_bytes(root / BOOT_FILE)
        result["boot_digest"] = hashlib.sha256(current_boot).hexdigest() if current_boot is not None else ""
    result.update(business_policy=policy, business_before=before, business_incoming=incoming, business_prefixes=prefixes)
    return result


def full_receipt(plan):
    def fingerprint(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()
    return dict(resolved=True, release_sha256=fingerprint(plan), inventory_sha256=fingerprint(plan["business_before"]))


def inspect_jar_locations(spec):
    app_cfg = spec["app"]
    app, _, _ = validate_roots(app_cfg["directory"], spec["backup_root"], spec["staging_root"])
    if not app.is_dir():
        raise ValueError("应用根目录不存在")
    existing = tree_files(app, deployment_protected(app_cfg))
    if spec.get("inventory_only"):
        prefixes = business_prefixes(spec.get("business_prefixes"))
        if not spec.get("include_metadata"):
            return dict(business_jars=business_inventory(existing, prefixes, app))
        identities = {p: jar_identity(app / p) for p in existing if p.lower().endswith(".jar")}
        inventory = [dict(path=path, identity=value) for path, value in identities.items()]
        script = app / "bin/restart.sh"
        row = _application_metadata(app, inventory, not script.is_symlink() and script.is_file())
        row["business_jars"] = business_inventory(existing, prefixes, app, identities)
        row.update(discover_boot(app, True))
        return row
    if spec.get("mode") == "full" and spec.get("business_policy"):
        plan = full_release_plan(spec, spec["files"], existing, spec.get("jar_identities", {}))
        if len(json.dumps(plan, ensure_ascii=False).encode("utf-8")) > 1950000:
            raise ValueError("全量计划超过传输上限，请核对应用目录及受保护目录，未修改应用")
        return plan
    return resolve_jar_locations(app_cfg, spec["files"], existing, spec.get("jar_identities"), spec.get("jar_choices"), spec.get("single_jar", False), spec.get("jar_targets"))


def relocate_payload(source, destination, files, resolution):
    replacements = {m["source"]: m["target"] for m in resolution.get("file_mappings", resolution["mappings"])}
    destination.mkdir(exist_ok=False)
    for name in files:
        target = destination / replacements.get(name, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source / name), str(target))


def canonical_plan(plan):
    """Record order is presentation, while paths, identities and hashes are evidence.

    Sort only the documented unordered collections. Preserve duplicates, unknown
    fields and every value so normalization cannot hide a real change.
    """
    if not isinstance(plan, dict):
        return plan
    result = dict(plan)
    def sort_key(value):
        return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    for field in ("files", "selected", "removed_files", "existing", "mappings", "file_mappings"):
        rows = plan.get(field)
        if not isinstance(rows, list):
            continue
        if field in {"mappings", "file_mappings"}:
            rows = [dict(row, existing=sorted(row["existing"], key=sort_key))
                    if isinstance(row, dict) and isinstance(row.get("existing"), list) else row for row in rows]
        result[field] = sorted(rows, key=sort_key)
    return result


def compare_deployment_plan(expected, actual):
    """Return bounded, reviewable differences; an empty result means equivalent."""
    before, after = canonical_plan(expected), canonical_plan(actual)
    def same(left, right):
        # Python treats True == 1; deployment evidence retains JSON value types.
        return json.dumps(left, sort_keys=True, ensure_ascii=True) == json.dumps(right, sort_keys=True, ensure_ascii=True)
    if isinstance(before, dict) and before.get("resolved") is True and same(before, after):
        return None
    differences, total = [], 0
    reason = "changed"
    def brief(value):
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True)
        return value if len(encoded) <= 2000 else encoded[:2000] + "…（内容已截断）"
    def add(field, path, old, new):
        nonlocal total
        total += 1
        if len(differences) < 25:
            differences.append(dict(field=field, path=path, expected=brief(old), actual=brief(new)))
    if not isinstance(after, dict) or after.get("resolved") is not True:
        reason = "unresolved"
        unresolved = after.get("unresolved", []) if isinstance(after, dict) else []
        for row in unresolved:
            add("unresolved", row.get("source", ""), "已确定的替换位置", dict(reason=row.get("reason", ""), candidates=row.get("candidates", [])))
        if not differences:
            add("plan", "", "已确定的替换位置", "执行时未能确定完整计划")
    elif not isinstance(before, dict) or before.get("resolved") is not True:
        reason = "missing_plan"
        add("plan", "", "已确认的完整计划", "本次请求未提供有效的已确认计划")
    else:
        for field in ("files", "selected", "removed_files"):
            if not same(before.get(field), after.get(field)):
                add(field, "", before.get(field), after.get(field))
        for section, key in (("existing", "path"), ("mappings", "source"), ("file_mappings", "source")):
            old_rows, new_rows = before.get(section, []), after.get(section, [])
            if same(old_rows, new_rows):
                continue
            if not all(isinstance(rows, list) and all(isinstance(r, dict) and isinstance(r.get(key), str) for r in rows) for rows in (old_rows, new_rows)):
                add(section, "", old_rows, new_rows)
                continue
            old_by_key, new_by_key = {r[key]: r for r in old_rows}, {r[key]: r for r in new_rows}
            if len(old_by_key) != len(old_rows) or len(new_by_key) != len(new_rows):
                add(section, "", old_rows, new_rows)
                continue
            for path in sorted(set(old_by_key) | set(new_by_key)):
                old, new = old_by_key.get(path, {}), new_by_key.get(path, {})
                if not old or not new:
                    if section == "existing":
                        add("existing.sha256", path, old.get("sha256"), new.get("sha256"))
                    else:
                        add(section, path, old or None, new or None)
                    continue
                for name in sorted(set(old) | set(new)):
                    if not same(old.get(name), new.get(name)) or (name in old) != (name in new):
                        add(section + "." + name, path, old.get(name), new.get(name))
        # Also fail closed on structural changes and new contract fields.
        compared = {"files", "selected", "removed_files", "existing", "mappings", "file_mappings"}
        for field in sorted((set(before) | set(after)) - compared):
            if not same(before.get(field), after.get(field)) or (field in before) != (field in after):
                add(field, "", before.get(field), after.get(field))
        if not differences:
            add("plan", "", "已确认的计划结构", "执行时计划结构不一致，请重新生成计划")
    return dict(reason=reason, differences=differences, difference_count=total, truncated=total > len(differences))


def require_matching_plan(expected, actual):
    comparison = compare_deployment_plan(expected, actual)
    if comparison is None:
        return
    reason = comparison["reason"]
    if reason == "missing_plan":
        description = "本次请求缺少有效的已确认计划"
    elif reason == "unresolved":
        description = "执行时模块关联不明确或目标发生变化"
    else:
        changed_files = [row["path"] for row in comparison["differences"] if row["field"] == "existing.sha256"]
        changed_targets = [row["path"] for row in comparison["differences"] if row["field"] in {"mappings.target", "file_mappings.target"}]
        if changed_files:
            description = "旧文件内容或存在状态发生变化：" + "、".join(changed_files[:3])
        elif changed_targets:
            description = "实际替换路径与确认计划不一致：" + "、".join(changed_targets[:3])
        else:
            description = "部署文件、模块或备份范围与确认计划不一致"
    message = "JAR 计划核对失败：" + description + "；未修改应用，请查看计划核对差异并重新探测确认"
    emit("preflight", message, plan_comparison=comparison)
    raise PlanValidationError(message)


def boot_template(archive_path, plan):
    entry = next((e for e in plan["files"] if e["path"] == BOOT_FILE), None)
    if entry is None:
        if any(e["path"].endswith("/" + BOOT_FILE) for e in plan["files"]):
            raise ValueError("全量物料中 boot.conf 不在应用根目录的 bin 下，请核对 deploy.json 的 root")
        return None
    is_zip = plan["kind"] == "zip"
    with (zipfile.ZipFile(archive_path) if is_zip else tarfile.open(archive_path, "r:*")) as archive:
        with (archive.open(entry["source"]) if is_zip else archive.extractfile(entry["source"])) as stream:
            return stream.read(BOOT_LIMIT + 1)


def prepare_boot(app, archive_path, plan, settings):
    """Build the desired file entirely in memory. Never stage a plaintext merged payload."""
    import shlex
    template = boot_template(archive_path, plan)
    if template is None and not settings:
        return None
    path = app / BOOT_FILE
    old = read_boot_bytes(path)
    if template is None and old is None:
        raise ValueError("物料和现场均缺少 bin/boot.conf，无法回填已维护的应用属性")
    if not path.parent.is_dir():
        raise ValueError("缺少应用 bin 目录，请先确认应用根目录")
    live = parse_boot(old)[2] if old is not None else {}
    overrides = dict(live)
    overrides.update(validate_boot(settings))
    lines, positions, base, encoding = parse_boot(template if template is not None else old)
    newline = "\r\n" if any(x.endswith("\r\n") for x in lines) else "\n"
    for key in BOOT_KEYS:
        if key not in overrides or overrides[key] == base.get(key):
            continue
        value = shlex.quote(overrides[key])
        if key in positions:
            index, prefix, suffix = positions[key]
            lines[index] = prefix + value + suffix
        else:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += newline
            lines.append(key + "=" + value + newline)
    try:
        new = "".join(lines).encode(encoding)
    except UnicodeError:
        raise ValueError("boot.conf 参数无法写入物料编码，请用 UTF-8 模板") from None
    if parse_boot(new)[2] != dict(base, **overrides):
        raise ValueError("boot.conf 回填校验失败，请核对参数引号和换行")
    if old == new:
        return None
    if not os.access(str(path.parent), os.W_OK | os.X_OK):
        raise ValueError("bin 目录没有写入权限，无法回填 bin/boot.conf")
    return dict(path=path, old=old, new=new, stat=path.stat() if old is not None else None,
                installed=False, count=len(overrides), template=template is not None)


def write_boot_atomic(change, restore=False):
    path = change["path"]
    before, after = (change["new"], change["old"]) if restore else (change["old"], change["new"])
    if read_boot_bytes(path) != before:
        raise ValueError("bin/boot.conf 在部署期间已发生变更，请核对现场文件")
    if after is None:
        path.unlink()
    else:
        fd, name = tempfile.mkstemp(prefix=".field-boot-", dir=str(path.parent))
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(after)
                stream.flush()
                os.fsync(stream.fileno())
                info = change["stat"]
                if info and hasattr(os, "fchown"):
                    current = os.fstat(stream.fileno())
                    if (current.st_uid, current.st_gid) != (info.st_uid, info.st_gid):
                        os.fchown(stream.fileno(), info.st_uid, info.st_gid)
                if info:
                    os.chmod(name, stat.S_IMODE(info.st_mode) & 0o777)
            if read_boot_bytes(path) != before:
                raise ValueError("bin/boot.conf 已被外部修改，中止覆盖")
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    change["installed"] = not restore
    if read_boot_bytes(path) != after:
        raise ValueError("bin/boot.conf 写入后校验失败")


def retry_archive(spec, staging_root, staging):
    source_id = spec["upload_job_id"]
    name = spec["filename"]
    root = staging_root / spec["project_id"] / spec["app"]["id"]
    if (not re.fullmatch(r"[0-9a-f]{32}", source_id) or source_id == spec["job_id"] or
            staging != root / spec["job_id"] or relative_name(name) != name or "/" in name):
        raise ValueError("原任务编号、文件名或临时目录无效，拒绝复用")
    source = root / source_id / name
    assert_no_symlink(source)
    if not source.is_file():
        raise ValueError("原任务暂存物料已清理或不存在，请重新上传并生成计划：" + str(source))
    if source.stat().st_size > MAX_UPLOAD:
        raise ValueError("原任务暂存物料大小异常，请重新上传")
    # Only read the original archive. Extraction, journal and runtime output
    # live under the new job, without accumulating another copy of the archive.
    return source


def checked_backup(spec, backup_root, app, planned, selected):
    ref = spec["reuse_backup"]
    path = Path(ref["path"])
    job = ref["job_id"]
    emit("retry", "正在逐项核对原备份、物料及目标目录", backup=str(path))
    # v0.13 and earlier stored each backup in <root>/<project>/<app>/.
    legacy = (path.parent == backup_root / spec["project_id"] / spec["app"]["id"] and
              re.fullmatch(r"\d{8}T\d{6}Z_" + spec["mode"] + "_" + re.escape(job), path.name))
    if (not re.fullmatch(r"[0-9a-f]{32}", job) or ".." in path.parts or
            (not legacy and path.parent != backup_root)):
        raise ValueError("备份目录与原任务不一致，请从备份阶段重试")
    meta = path / "manifest.json"
    assert_no_symlink(meta)
    if not meta.is_file() or (ref.get("sha256") and digest(meta) != ref["sha256"]):
        raise ValueError("原备份清单缺失或校验失败，请从备份阶段重试")
    manifest = json.loads(meta.read_text(encoding="utf-8"))
    scope = dict(project=spec["project_id"], application=spec["app"]["id"], directory=str(app),
                 mode=spec["mode"], artifact_sha256=spec["sha256"], job_id=job)
    if legacy and ("backup_id" in manifest or ref.get("batch_id")):
        raise ValueError("备份目录格式与原任务不一致，请从备份阶段重试")
    if not legacy:
        server_id = spec["app"]["server_id"]
        name = spec["app"]["name"]
        reference = manifest.get("backup_id")
        batch = ref.get("batch_id", "")
        scope.update(server_id=server_id, application_name=name, batch_id=batch)
        if (not reference or reference not in {job, batch} or
                path.name != backup_name(server_id, name, manifest.get("backup_time", ""), reference)):
            raise ValueError("备份目录与原机器、应用、时间或批次不一致，请从备份阶段重试")
    if any(manifest.get(k) != v for k, v in scope.items()):
        raise ValueError("原备份所属任务、应用或物料不一致，请从备份阶段重试")
    records = manifest["files"]
    installed = spec.get("previously_installed")
    deployed = manifest["deployed_files"]
    if installed and BOOT_FILE not in planned:
        # boot.conf may already contain the merged values, so no write is needed.
        deployed = [p for p in deployed if p != BOOT_FILE]
    if sorted(deployed) != sorted(planned) or (not installed and (
            sorted(r["path"] for r in records) != sorted(selected) or
            sorted(manifest["removed_files"]) != sorted(spec.get("removed_files", [])))):
        raise ValueError("备份范围与当前替换计划已不一致，未修改应用，请重新生成计划")
    for row in records:
        rel = row["path"]
        if relative_name(rel) != rel:
            raise ValueError("原备份文件路径无效")
        saved = path / "files" / rel
        assert_no_symlink(saved)
        if not saved.is_file() or digest(saved) != row["sha256"]:
            raise ValueError("原备份文件缺失或校验失败，请从备份阶段重试：" + rel)
    emit("backup_verified", "已复核并复用原备份，未重复备份", backup=str(path), files=len(records),
         backup_job_id=job, backup_batch_id=ref.get("batch_id", ""), manifest_sha256=digest(meta))
    return path, manifest


def installed_mapping(spec, files, protected):
    # The confirmed old version may have been removed. Reuse only the exact
    # original source -> destination mapping, never infer a new destination.
    receipt = spec.get("jar_resolution") or {}
    mappings = receipt.get("file_mappings", [])
    targets = [row["target"] for row in mappings]
    if (not receipt.get("resolved") or sorted(row["source"] for row in mappings) != sorted(files)
            or sorted(targets) != sorted(receipt.get("files", [])) or len(set(targets)) != len(targets)
            or any(relative_name(p) != p or p.split("/")[0] in protected for p in targets)):
        raise ValueError("原任务缺少完整的替换路径记录，请重新生成计划")
    return dict(receipt, selected=sorted(targets), removed_files=[])


def rewrite_installed(app, extracted, files, expected):
    # Each target already contains the requested bytes. An interrupted retry
    # must never restore a *previous* release over the currently running one.
    emit("install", "按原路径逐文件重新替换，保留当前文件权限", files=len(files))
    for rel in files:
        target = app / rel
        assert_no_symlink(target)
        fd, name = tempfile.mkstemp(prefix=".field-retry-", dir=str(target.parent))
        try:
            with os.fdopen(fd, "wb") as out, (extracted / rel).open("rb") as inp:
                shutil.copyfileobj(inp, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
                info = target.stat()
                if hasattr(os, "fchown"):
                    current = os.fstat(out.fileno())
                    if (current.st_uid, current.st_gid) != (info.st_uid, info.st_gid):
                        os.fchown(out.fileno(), info.st_uid, info.st_gid)
                os.chmod(name, stat.S_IMODE(info.st_mode) & 0o777)
            if digest(name) != expected[rel] or digest(target) != expected[rel]:
                raise ValueError("重试期间文件发生变化，已中止：" + rel)
            os.replace(name, target)
        finally:
            if os.path.exists(name):
                os.unlink(name)
        if digest(target) != expected[rel]:
            raise ValueError("重新替换后校验失败：" + rel)


def repeat_installed(spec, app, extracted, files, boot, business, staging, backup_root):
    emit("retry", "核对上次替换后的文件和版本，防止覆盖后续发布")
    if boot or (business and business["removed_files"]):
        raise ValueError("当前启动配置或待移除文件与上次替换后的状态不一致，请重新生成计划")
    if business and business["business_policy"] == "keep":
        if full_receipt(business)["inventory_sha256"] != spec["jar_resolution"]["inventory_sha256"]:
            raise ValueError("当前保留的现场业务包已变化，请重新生成计划")
    expected = {rel: digest(extracted / rel) for rel in files}
    for rel, sha in expected.items():
        if not (app / rel).is_file() or digest(app / rel) != sha:
            raise ValueError("部署文件与上次替换结果不一致，未覆盖现场，请重新生成计划：" + rel)
    for rel in (spec.get("jar_resolution") or {}).get("removed_files", []):
        if relative_name(rel) != rel or (app / rel).exists():
            raise ValueError("上次已移出的旧文件再次出现，请重新生成计划：" + rel)
    if spec.get("reuse_backup"):
        backup, _ = checked_backup(spec, backup_root, app, files, files)
    else:
        backup, _ = backup_files(app, files, staging, backup_root, spec, files)
        if business:
            write_json(backup / "business-versions.json", dict(project=spec["project_id"], application=spec["app"]["id"],
                       directory=str(app), at=timestamp(), policy=business["business_policy"], rows=business["business_before"]))
    write_json(staging / "journal.json", dict(stage="backup_verified", backup=str(backup), at=timestamp()))
    rewrite_installed(app, extracted, files, expected)
    write_json(staging / "journal.json", dict(stage="installed", backup=str(backup), at=timestamp()))
    return backup


def deploy(spec):
    app_cfg = spec["app"]
    app, backup_root, staging_root = validate_roots(app_cfg["directory"], spec["backup_root"], spec["staging_root"])
    staging = Path(spec["staging"])
    if staging_root not in staging.parents:
        raise ValueError("临时任务目录不在约定根目录内")
    assert_no_symlink(staging)
    if not app.is_dir():
        raise ValueError("目标应用目录不存在；首次部署请先准备目录和 bin/config")
    protected = deployment_protected(app_cfg)
    lock = app.parent / ("." + app.name + ".field-deploy.lock")
    assert_no_symlink(lock)
    lock_fd = acquire_application_lock(lock)
    primary_error = None
    try:
        with os.fdopen(lock_fd, "w") as handle:
            handle.write(json.dumps(dict(job=spec["job_id"], at=timestamp(), pid=os.getpid())))
        emit("preflight", "目录与应用互斥锁检查通过")
        if spec["action"] == "restart":
            restart_and_monitor(app_cfg, spec["host"], staging)
            return dict(restarted=True)
        if spec["mode"] not in {"incremental", "full"}:
            raise ValueError("必须明确选择增量或全量")
        if spec.get("restart"):
            script = app / "bin" / "restart.sh"
            assert_no_symlink(script)
            if not script.is_file() or not app_cfg.get("log_path"):
                raise ValueError("重启部署前需准备 bin/restart.sh 并配置日志路径")
        emit("verify_upload", "正在验证上传物料 SHA-256")
        archive_path = (retry_archive(spec, staging_root, staging) if "upload_job_id" in spec
                        else staging / spec["filename"])
        if digest(archive_path) != spec["sha256"]:
            raise ValueError("原任务暂存物料 SHA-256 校验失败，未修改应用，请重新上传" if "upload_job_id" in spec else "上传物料校验失败")
        replay = bool(spec.get("previously_installed"))
        plan = inspect_package(archive_path, spec["filename"])
        if plan["kind"] == "jar" and spec["mode"] == "full":
            raise ValueError("单个 JAR 只支持增量部署；全量部署需要包含完整应用相对目录的物料")
        if plan["manifest"].get("application") not in (None, "", app_cfg["id"], app_cfg.get("module_id")):
            raise ValueError("物料声明的 application 与目标应用不一致")
        merge_bin = spec["mode"] == "full" and spec.get("bin_policy") == "merge"
        emit("extract", "使用新版 bin 并回填 boot.conf，保留 config" if merge_bin else "解压到独立临时目录，保留 bin/config 及约定保护目录")
        extracted = staging / "payload"
        files, skipped = extract_package(archive_path, plan, extracted, protected, app_cfg.get("jar_target", ""), merge_bin)
        boot = None
        if spec["mode"] == "full" and (merge_bin or ("business_policy" not in spec and "bin_policy" not in spec)):
            emit("boot_conf", "预检 bin/boot.conf 标准模板与现场配置")
            boot = prepare_boot(app, archive_path, plan, app_cfg.get("boot_conf", {}))
            if BOOT_FILE in skipped:
                skipped.remove(BOOT_FILE)
            if not boot:
                emit("boot_conf", "bin/boot.conf 无需变更，保留现场文件")
            emit("preflight", "配置预检通过，核对部署文件")
        if "upload_job_id" in spec:
            assert_no_symlink(archive_path)
            if not archive_path.is_file() or digest(archive_path) != spec["sha256"]:
                raise ValueError("原物料在解压期间发生变化，未修改应用，请重新上传")
        existing = tree_files(app, protected)
        resolution = None
        business = None
        overlay = spec["mode"] == "incremental"
        if spec["mode"] == "full" and spec.get("business_policy"):
            emit("business_versions", "核对现场业务包版本、路径及 SHA-256")
            business = full_release_plan(spec, files, existing, plan["jar_identities"])
            expected = spec.get("jar_resolution") or {}
            receipt = full_receipt(business)
            if "release_sha256" not in expected and expected.get("resolved") and "business_before" in expected:
                expected = full_receipt(expected)
            if not replay and expected.get("inventory_sha256") != receipt["inventory_sha256"]:
                raise ValueError("业务包清单或文件内容与探测时不一致，未清理应用，请重新生成执行计划")
            if not replay and expected != receipt:
                raise ValueError("全量计划与当前文件或发布选项不一致，未清理应用，请重新生成执行计划")
            overlay = business["business_policy"] == "keep"
            emit("business_versions", "已采集部署前业务包清单，共 {} 个".format(len(business["business_before"])),
                 inventory=business["business_before"], phase="before")
            files = business["files"]
            if overlay:
                skipped.extend(business["business_skipped"])
                emit("business_versions", "保留现场业务包，跳过 {} 个文件。非业务 JAR 备份后按新包清单更新".format(len(business["business_skipped"])))
        elif spec["mode"] == "incremental" and (has_jars(files) or spec.get("jar_resolution")):
            emit("preflight", "核对已确认的 JAR 实际位置与旧文件状态")
            if replay:
                resolution = installed_mapping(spec, files, protected)
            else:
                identities = {p: jar_identity(extracted / p) for p in files if has_jars([p])}
                resolution = resolve_jar_locations(app_cfg, files, existing, identities, spec.get("jar_choices"), plan["kind"] == "jar", spec.get("jar_targets"))
                require_matching_plan(spec.get("jar_resolution"), resolution)
        if resolution:
            relocated = staging / "payload-resolved"
            relocate_payload(extracted, relocated, files, resolution)
            extracted, files = relocated, resolution["files"]
            emit("preflight", "JAR 实际替换路径已核对：" + "、".join(files), jar_mappings=resolution["mappings"])
        selected, obsolete = (resolution["selected"], resolution["removed_files"]) if resolution else (existing, []) if spec["mode"] == "full" else incremental_selection(files, existing, app_cfg.get("jar_match_mode", "exact"))
        if business:
            selected, obsolete = business["selected"], business["removed_files"]
        bin_files = [p for p in files if p.startswith("bin/")]
        for rel in bin_files:
            previous = app / rel
            if previous.is_file():
                os.chmod(extracted / rel, stat.S_IMODE(previous.stat().st_mode) & 0o777)
            elif rel.endswith(".sh"):
                os.chmod(extracted / rel, 0o750)
        cleanup_files = sorted(set(files) | set(obsolete))
        spec["removed_files"] = obsolete
        if obsolete and business:
            emit("preflight", "备份校验后移除新版不再提供的旧文件，共 {} 个".format(len(obsolete)))
        elif obsolete:
            emit("preflight", "按替换计划记录旧 JAR，备份校验后移除旧文件", removed_files=obsolete, incoming_files=files)
        for rel in files:
            target = app / rel
            assert_no_symlink(target)
            if target.is_dir() or any(p.is_file() for p in target.parents if p != app and app in p.parents):
                raise ValueError("部署文件与现有目录结构冲突：" + rel)
        if boot and boot["old"] is not None:
            selected = selected + [BOOT_FILE]
        required = sum((app / p).stat().st_size for p in selected if not replay or (app / p).is_file())
        backup_root.mkdir(parents=True, exist_ok=True)
        if not spec.get("reuse_backup") and shutil.disk_usage(backup_root).free < required + 16 * 1024**2:
            raise ValueError("备份磁盘空间不足")
        new_sizes = sum((extracted / p).stat().st_size for p in files)
        if replay:
            new_sizes = max(((extracted / p).stat().st_size for p in files), default=0)
        if shutil.disk_usage(app).free < new_sizes + 16 * 1024**2:
            raise ValueError("应用磁盘空间不足")
        planned = files + [BOOT_FILE] if boot else files
        if replay:
            backup = repeat_installed(spec, app, extracted, files, boot, business, staging, backup_root)
            emit("installed", "按原任务重新替换完成，已验证 SHA-256", backup=str(backup))
            if business:
                after = business_inventory(tree_files(app, protected), business["business_prefixes"], app)
                emit("business_versions", "已记录重新替换后的业务包清单", inventory=after, phase="after")
            if spec.get("restart"):
                restart_and_monitor(app_cfg, spec["host"], staging)
            return dict(backup=str(backup), deployed=len(files), ignored=skipped, removed_files=[],
                        boot_conf_updated=False, restarted=bool(spec.get("restart")))
        if spec.get("reuse_backup"):
            backup, manifest = checked_backup(spec, backup_root, app, planned, selected)
        else:
            backup, manifest = backup_files(app, selected, staging, backup_root, spec, planned)
        if business:
            evidence = hashlib.sha256()
            for entry in manifest["files"]:
                if entry["path"] != BOOT_FILE:
                    evidence.update(entry["sha256"].encode("ascii"))
            if evidence.hexdigest() != business["existing_digest"]:
                raise ValueError("部署预检后待替换文件已变化，未清理现场，请重新生成计划")
            if not spec.get("reuse_backup"):
                write_json(backup / "business-versions.json", dict(project=spec["project_id"], application=app_cfg["id"],
                           directory=str(app), at=timestamp(), policy=business["business_policy"], rows=business["business_before"]))
            else:
                inventory_path = backup / "business-versions.json"
                assert_no_symlink(inventory_path)
                if (not inventory_path.is_file() or
                        json.loads(inventory_path.read_text(encoding="utf-8")).get("rows") != business["business_before"]):
                    raise ValueError("原备份的业务版本记录缺失或不一致，请从备份阶段重试")
            refreshed = tree_files(app, protected)
            if refreshed != existing:
                raise ValueError("备份期间现场文件清单发生变化，未清理现场，请重新生成计划")
            if business_inventory(refreshed, business["business_prefixes"], app) != business["business_before"]:
                raise ValueError("备份期间业务包发生变化，已停止清理，请重新生成计划")
        write_json(staging / "journal.json", dict(stage="backup_verified", backup=str(backup), at=timestamp()))
        # Guard against a concurrent external edit after the snapshot.
        for record in manifest["files"]:
            if digest(app / record["path"]) != record["sha256"]:
                raise ValueError("备份后应用文件发生变化，已中止部署")
        if boot and read_boot_bytes(boot["path"]) != boot["old"]:
            raise ValueError("备份期间 bin/boot.conf 已变更，已中止部署")
        try:
            emit("clean", "按部署模式清理目标应用文件", mode=spec["mode"])
            remove_payload(app, protected, cleanup_files if overlay else None)
            if not overlay and bin_files:
                remove_payload(app, protected, bin_files)
            emit("install", "迁移部署文件并验证 SHA-256", files=len(files), protected=sorted(protected), ignored=len(skipped))
            expected = {rel: digest(extracted / rel) for rel in files}
            install_files(extracted, app, files)
            if any(digest(app / rel) != sha for rel, sha in expected.items()):
                raise ValueError("部署文件校验失败")
            if boot:
                emit("boot_conf", "正在回填并校验 bin/boot.conf", template="物料" if boot["template"] else "现场", fields=boot["count"])
                write_boot_atomic(boot)
                emit("boot_conf", "bin/boot.conf 已写入并验证，已回填 {} 项".format(boot["count"]))
            if business:
                emit("business_versions", "核验部署后的业务包版本")
                installed = tree_files(app, protected)
                after = business_inventory(installed, business["business_prefixes"], app)
                expected_jars = {p for p in files if p.lower().endswith(".jar") and not p.startswith("bin/")}
                if overlay:
                    expected_jars.update(r["path"] for r in business["business_before"])
                if expected_jars != {p for p in installed if p.lower().endswith(".jar")}:
                    raise ValueError("部署后 JAR 清单与计划不一致，已停止发布")
                if overlay and after != business["business_before"]:
                    raise ValueError("现场业务包保留校验未通过，请核对现场文件及备份清单")
            write_json(staging / "journal.json", dict(stage="installed", backup=str(backup), at=timestamp()))
        except Exception:
            failed_stage = CURRENT_STAGE
            emit("rollback", "文件替换失败，正在恢复本次备份", backup=str(backup))
            boot_error = None
            if boot and boot["installed"]:
                try:
                    write_boot_atomic(boot, restore=True)
                except Exception as exc:
                    boot_error = exc
            remove_payload(app, protected, cleanup_files if overlay else None)
            if not overlay and bin_files:
                remove_payload(app, protected, bin_files)
            for record in manifest["files"]:
                if record["path"] == BOOT_FILE:
                    continue
                dest = app / record["path"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup / "files" / record["path"], dest)
                if digest(dest) != record["sha256"]:
                    raise RuntimeError("自动恢复校验失败，请检查备份：" + str(backup))
            if boot_error:
                raise RuntimeError("程序已恢复，bin/boot.conf 恢复失败，请核对备份 " + str(backup)) from boot_error
            emit("rollback", "文件已恢复；启动状态需重新检查", backup=str(backup))
            emit(failed_stage, "原执行阶段失败；已完成文件恢复", restored=True)
            raise
        emit("installed", "部署文件替换完成，已验证 SHA-256", backup=str(backup))
        if business:
            emit("business_versions", "已记录替换后业务包清单，共 {} 个".format(len(after)), inventory=after, phase="after")
        if spec.get("restart"):
            restart_and_monitor(app_cfg, spec["host"], staging)
        return dict(backup=str(backup), deployed=len(planned), ignored=skipped, removed_files=obsolete,
                    boot_conf_updated=bool(boot), restarted=bool(spec.get("restart")))
    except BaseException as exc:
        primary_error = exc
        raise
    finally:
        release_application_lock(lock, primary_error)


def collect_log(spec):
    source = Path(spec["app"]["log_path"])
    assert_no_symlink(source)
    if not source.is_file():
        raise ValueError("日志不存在或不是普通文件")
    destination = Path(spec["staging"]) / "collected.log"
    assert_no_symlink(destination)
    size = source.stat().st_size
    emit("collect", "正在采集日志", original_bytes=size, sampled=size > 5 * 1024**2)
    with open(source, "rb") as inp, open(destination, "xb") as out:
        if size <= 5 * 1024**2:
            shutil.copyfileobj(inp, out)
        else:
            # head and tail retain exact byte content, regardless of text encoding.
            for _ in range(20000):
                line = inp.readline()
                if not line:
                    break
                out.write(line)
            out.write(b"\n\n--- FIELD-DEPLOY: LAST 20000 LINES ---\n\n")
            # Find tail offset in reverse blocks; never load the whole log in RAM.
            end = size
            inp.seek(max(0, end - 1))
            trailing_newline = inp.read(1) == b"\n"
            need = 20000 + int(trailing_newline)
            count, offset = 0, end
            while offset > 0:
                start = max(0, offset - 65536)
                inp.seek(start)
                block = inp.read(offset - start)
                newlines = block.count(b"\n")
                if count + newlines >= need:
                    cursor = len(block)
                    for _ in range(need - count):
                        cursor = block.rfind(b"\n", 0, cursor)
                    offset = start + cursor + 1
                    break
                count += newlines
                offset = start
            inp.seek(offset)
            remaining = size - offset
            while remaining:
                block = inp.read(min(1024 * 1024, remaining))
                if not block:
                    break
                out.write(block)
                remaining -= len(block)
    return dict(remote_path=str(destination), filename=source.name, source_path=str(source), original_bytes=size, sampled=size > 5 * 1024**2, sha256=digest(destination), collected_at=timestamp())


# Canonical spelling matches the product's boot.conf (SEVER, without the first R).
BOOT_KEYS = ("NACOS_SEVER_ADDR", "NACOS_NAMESPACE", "NACOS_CONFIG_GROUP", "NACOS_USERNAME",
             "NACOS_PASSWORD", "PLUMELOG_REDIS_HOST", "PLUMELOG_REDIS_AUTH", "APP_WCT", "JVM_OPT")
BOOT_SECRETS = ("NACOS_PASSWORD", "PLUMELOG_REDIS_AUTH")
BOOT_FILE = "bin/boot.conf"
BOOT_LIMIT = 256 * 1024
_BOOT_ASSIGN = re.compile(r"^([ \t]*(?:export[ \t]+)?)([A-Za-z_]\w*)[ \t]*=(.*?)(\r?\n)?$")
_BOOT_WORD = re.compile(r"""(?:'[^']*'|"(?:[^"\\$`]|\\.)*"|\\.|[^\s'"\$`\\;|&<>()])+""")


def public_boot(values):
    return {k: None if k in BOOT_SECRETS else v for k, v in values.items() if k in BOOT_KEYS}


def validate_boot(values, masked=False):
    if not isinstance(values, dict) or set(values).difference(BOOT_KEYS):
        raise ValueError("boot.conf 包含不支持的字段")
    for key, value in values.items():
        if masked and key in BOOT_SECRETS and value is None:
            continue
        if not isinstance(value, str) or len(value) > 8192 or re.search(r"[\x00-\x1f\x7f]", value):
            raise ValueError("boot.conf 的 {} 必须是长度不超过 8192 的单行值".format(key))
        if key == "APP_WCT" and value and value not in ("TOMCAT", "TONGWEB", "BES"):
            raise ValueError("boot.conf 的 APP_WCT 仅支持 TOMCAT、TONGWEB 或 BES")
    return values


def read_boot_bytes(path):
    assert_no_symlink(path)
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("bin/boot.conf 必须是独立普通文件")
    with path.open("rb") as stream:
        return stream.read(BOOT_LIMIT + 1)


def parse_boot(raw):
    """Return lines, field positions and literal values without sourcing a shell."""
    import shlex
    if len(raw) > BOOT_LIMIT or b"\x00" in raw:
        raise ValueError("bin/boot.conf 超过 256 KiB 或包含二进制内容")
    encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
    try:
        text = raw.decode(encoding)
    except UnicodeError:
        encoding = "gb18030"
        try:
            text = raw.decode(encoding)
        except UnicodeError:
            raise ValueError("无法识别 bin/boot.conf 编码，请使用 UTF-8 或 GB18030") from None
    lines, positions, values = text.splitlines(True), {}, {}
    for index, line in enumerate(lines):
        match = _BOOT_ASSIGN.match(line)
        if not match:
            continue
        prefix, name, body, end = match.groups()
        key = "NACOS_SEVER_ADDR" if name == "NACOS_SERVER_ADDR" else name
        if key not in BOOT_KEYS:
            continue
        if key in values:
            raise ValueError("bin/boot.conf 第 {} 行重复定义 {}，请核对".format(index+1, key))
        if not re.match(r"[ \t]+#", body):
            body = body.lstrip(" \t")
        word = _BOOT_WORD.match(body)
        literal = word.group() if word else ""
        suffix = body[len(literal):]
        if suffix.strip() and not re.fullmatch(r"[ \t]+#.*", suffix):
            raise ValueError("bin/boot.conf 第 {} 行 {} 含动态表达式或引号不完整，请使用单行字面值".format(index+1, key))
        try:
            values[key] = shlex.split(literal, posix=True)[0] if literal else ""
        except (ValueError, IndexError):
            raise ValueError("bin/boot.conf 第 {} 行 {} 引号无效".format(index+1, key)) from None
        positions[key] = (index, prefix + name + "=", suffix + (end or ""))
    return lines, positions, validate_boot(values), encoding


def discover_boot(root, include_values):
    try:
        raw = read_boot_bytes(root / BOOT_FILE)
        if raw is None:
            return dict(boot_conf={}, boot_status="missing")
        values = parse_boot(raw)[2]
        return dict(boot_conf=values if include_values else public_boot(values), boot_status="read")
    except (OSError, ValueError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "无法读取 bin/boot.conf，请检查文件权限"
        return dict(boot_conf={}, boot_status="error", boot_error=message)


def _application_settings(root):
    """Collect only literal Spring fields. Do not evaluate YAML, scripts or placeholders."""
    values = {"spring.application.name": set(), "server.port": set()}
    for folder in (root / "config", root):
        if folder.is_symlink():
            continue
        for suffix in ("properties", "yml", "yaml"):
            path = folder / ("application." + suffix)
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                with path.open("rb") as stream:
                    raw = stream.read(262145)
                if len(raw) > 262144:
                    continue
                parents = []
                for line in raw.decode("utf-8-sig", errors="replace").splitlines():
                    if not line.strip() or line.lstrip().startswith(("#", "!")):
                        continue
                    match = re.fullmatch(r"( *)([\w.-]+)\s*[:=]\s*(.*?)\s*", line)
                    if not match:
                        parents = []
                        continue
                    spaces, key, value = match.groups()
                    if suffix != "properties":
                        parents = [(i, k) for i, k in parents if i < len(spaces)]
                        if not value or value.startswith("#"):
                            parents.append((len(spaces), key))
                            continue
                        key = ".".join([k for _, k in parents] + [key])
                    if key in values:
                        values[key].add(re.split(r"\s+#", value, maxsplit=1)[0].strip().strip("'\""))
            except OSError:
                continue
    def literal(key, pattern):
        candidates = values[key]
        if len(candidates) == 1:
            value = next(iter(candidates))
            if re.fullmatch(pattern, value):
                return value
        return ""
    name = literal("spring.application.name", r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}")
    port = int(literal("server.port", r"[0-9]{1,5}") or 0)
    return name, port if 1 <= port <= 65535 else None


def _application_metadata(root, inventory, restart):
    name, port = _application_settings(root)
    log_names, versions = [], {}
    logs = root / "logs"
    if not logs.is_symlink() and logs.is_dir():
        try:
            for item in logs.iterdir():
                if item.name.endswith(".log") and not item.is_symlink() and item.is_file():
                    log_names.append(item.name)
                    if len(log_names) > 100:
                        log_names = []
                        break
        except OSError:
            log_names = []
    for entry in inventory:
        identity, path = entry["identity"], entry["path"]
        artifact = identity.get("artifact") or identity.get("module", "").rsplit(":", 1)[-1]
        version = identity.get("version", "")
        if identity.get("kind") == "unknown":
            module = jar_module(path)
            if module:
                artifact = module[1]
                version = PurePosixPath(path).name[len(artifact)+1:-4]
        if artifact and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", artifact):
            versions.setdefault(artifact, set()).add(version)
    # Only report the main module's version. A shared lib is not the application.
    primary = name or root.name
    candidates = versions.get(primary, set())
    version = next(iter(candidates)) if len(candidates) == 1 else ""
    if not re.fullmatch(r"[a-zA-Z0-9_.+~-]{1,100}", version):
        version = ""
    return dict(directory=str(root), name=root.name, application_name=name, port=port,
                restart=restart, logs=sorted(log_names), version=version, jar_count=len(inventory),
                libraries=sorted({str(PurePosixPath(e["path"]).parent) for e in inventory})[:12])


def discover_applications(spec):
    """Read-only discovery. A scan scope is never itself a deployment decision."""
    scopes = [Path(p) for p in spec.get("roots", [])]
    known = [Path(p) for p in spec.get("known_directories", [])]
    excluded = [Path(p) for p in spec.get("excluded", [])]
    if not scopes:
        raise ValueError("至少提供一个扫描目录")
    for scope in scopes:
        if not scope.is_absolute() or ".." in scope.parts or len(scope.parts) < 2 or str(scope) in {"/", "/etc", "/usr", "/System", "/proc", "/dev", "/sys"}:
            raise ValueError("扫描范围不安全：" + str(scope))
        assert_no_symlink(scope)
        if not scope.is_dir():
            raise ValueError("扫描目录不存在：" + str(scope))
    def inside(path, roots):
        return any(path == root or root in path.parents for root in roots)
    roots = {p for p in known if inside(p, scopes) and p.is_dir()}
    jars, visited, count = [], set(), 0
    metadata = spec.get("include_metadata", False)
    restart_roots, boot_roots = set(), set()
    ignored = {"logs", "log", "config", "backup", "backups", "temp", "tmp", "node_modules", "__pycache__"}
    def failed(error):
        raise ValueError("扫描未完成，无法读取目录：{}；{}".format(error.filename, error.strerror))
    for scope in scopes:
        for base, dirs, files in os.walk(scope, followlinks=False, onerror=failed):
            directory = Path(base)
            if directory in visited or inside(directory, excluded):
                dirs[:] = []
                continue
            visited.add(directory)
            count += len(dirs) + len(files) + 1
            if count > MAX_FILES:
                raise ValueError("扫描项超过 100000，请缩小扫描范围；未生成可执行计划")
            if directory.name == "bin" and "restart.sh" in files:
                script = directory / "restart.sh"
                if not metadata or (not script.is_symlink() and script.is_file()):
                    roots.add(directory.parent)
                    restart_roots.add(directory.parent)
            if metadata and directory.name == "bin" and "boot.conf" in files:
                roots.add(directory.parent)
                boot_roots.add(directory.parent)
            dirs[:] = [name for name in dirs if name not in ignored and not name.startswith(".") and
                       not (directory / name).is_symlink() and not inside(directory / name, excluded)]
            for name in files:
                if not name.lower().endswith(".jar"):
                    continue
                item = directory / name
                if item.is_symlink() or not item.is_file():
                    continue
                jars.append(item)
                if len(jars) > 20000:
                    raise ValueError("扫描到的 JAR 超过 20000，请缩小扫描范围")
                parts = item.parts
                detected = None
                if "target" in parts[:-1]:
                    index = len(parts) - 1 - list(reversed(parts[:-1])).index("target") - 1
                    detected = Path(*parts[:index])
                # An infrastructure ancestor named target is not this app's
                # build directory. Never infer an app root outside scan scopes.
                if detected is not None and inside(detected, scopes):
                    roots.add(detected)
                elif directory.name == "lib":
                    roots.add(directory.parent)
    instances = {}
    for jar in jars:
        candidates = [p for p in roots if p in jar.parents]
        root = max(candidates, key=lambda p: len(p.parts)) if candidates else jar.parent
        if len(root.parts) < 3 or not inside(root, scopes) or inside(root, excluded):
            continue
        row = instances.setdefault(str(root), dict(directory=str(root), name=root.name, inventory=[]))
        row["inventory"].append(dict(path=jar.relative_to(root).as_posix(), identity=jar_identity(jar)))
    if metadata:
        for root in restart_roots | boot_roots:
            if inside(root, scopes) and not inside(root, excluded) and len(root.parts) >= 3:
                instances.setdefault(str(root), dict(directory=str(root), inventory=[]))
        for path, row in list(instances.items()):
            root = Path(path)
            assert_no_symlink(root)
            instances[path] = _application_metadata(root, row["inventory"], root in restart_roots)
            protected = set(spec.get("protected_by_directory", {}).get(path, [])) | {"bin", "config", "logs"}
            identities = {item["path"]: item["identity"] for item in row["inventory"]
                          if item["path"].split("/", 1)[0] not in protected}
            instances[path]["business_jars"] = business_inventory(
                identities, business_prefixes(spec.get("business_prefixes")), root, identities)
            instances[path].update(discover_boot(root, spec.get("include_boot_values") is True))
    result = dict(instances=sorted(instances.values(), key=lambda row: row["directory"]), scanned_items=count)
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > 1500000:
        raise ValueError("扫描结果过大，请缩小扫描范围；未截断或忽略任何应用")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["deploy", "restart", "logs", "monitor", "inspect", "discover"])
    args = parser.parse_args()
    spec = {}
    try:
        payload = sys.stdin.buffer.read(8 * 1024 * 1024 + 1)
        if len(payload) > 8 * 1024 * 1024:
            raise ValueError("任务请求过大，请检查物料目录与应用范围")
        spec = json.loads(payload.decode("utf-8"))
        runtime = runtime_details()
        emit("preflight", "执行器 v{}；远端 Python {}；解释器：{}；pathlib：{}；unlink 支持 missing_ok：{}".format(
            runtime["worker_version"], runtime["python_version"], runtime["python_executable"], runtime["pathlib_file"], runtime["unlink_supports_missing_ok"]), runtime=runtime)
        if args.action == "discover":
            result = discover_applications(spec)
        elif args.action == "inspect":
            result = inspect_jar_locations(spec)
        elif args.action == "logs":
            result = collect_log(spec)
        elif args.action == "monitor":
            emit("baseline", "从现在开始观察新增日志；不会将历史日志作为本次启动成功证据")
            monitor(spec["app"], spec["host"], log_cursor(spec["app"]["log_path"]))
            result = dict(monitored=True)
        else:
            result = deploy(spec)
        emit("complete", "任务完成", result=result)
    except Exception as exc:
        stage = CURRENT_STAGE
        message = str(exc)
        if isinstance(exc, FileExistsError) and not isinstance(exc, ApplicationLockError):
            message = "任务文件或目录已存在：{}；请检查原任务，不复用已有任务目录".format(exc.filename or str(exc))
        secret = spec.get("app", {}).get("nacos", {}).get("access_token", "")
        detail = "" if isinstance(exc, TimeoutError) else safe_detail(traceback.format_exc(), secret)
        emit(stage, safe_detail(message, secret), failed=True, error_type=type(exc).__name__, technical_detail=detail)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
