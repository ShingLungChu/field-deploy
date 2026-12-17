"""Turn a selected local folder into the same bounded artifact used by archives."""
from __future__ import annotations

import os
import stat
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from .remote_agent import MAX_FILES, MAX_UPLOAD, relative_name


class DirectoryArchive:
    """Validate names and stream bytes into one ZIP without extracting uploads."""

    def __init__(self, path):
        self.archive = zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED)
        self.files = set()
        self.directories = set()
        self.root_name = ""
        self.total = 0

    def close(self):
        self.archive.close()

    def add(self, name, source, mode=0o644):
        normalized = relative_name(name)
        parts = PurePosixPath(normalized).parts
        if normalized != name or len(parts) < 2:
            raise ValueError("目录上传必须保留所选目录名及相对路径，例如 target/lib/app.jar")
        if self.root_name and parts[0] != self.root_name:
            raise ValueError("一次只能上传一个目录，请选择共同的上层目录")
        self.root_name = parts[0]
        parents = {str(p) for p in PurePosixPath(normalized).parents if str(p) != "."}
        if normalized in self.files or normalized in self.directories or parents & self.files:
            raise ValueError("目录物料存在重复路径或文件/目录冲突：" + normalized)
        if len(self.files) >= MAX_FILES:
            raise ValueError("目录物料文件数量超限")
        self.files.add(normalized)
        self.directories.update(parents)
        info = zipfile.ZipInfo(normalized)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.create_system = 3
        info.external_attr = (stat.S_IFREG | (mode & 0o777)) << 16
        with self.archive.open(info, "w", force_zip64=True) as destination:
            while chunk := source.read(1024 * 1024):
                self.total += len(chunk)
                if self.total > MAX_UPLOAD:
                    raise ValueError("目录物料总大小不能超过 2 GiB")
                destination.write(chunk)


@contextmanager
def directory_archive(engine):
    folder = engine.store.root / "uploads"
    folder.mkdir(exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="directory-", dir=folder) as temporary:
        path = Path(temporary) / "material.zip"
        builder = DirectoryArchive(path)
        try:
            yield builder, path
        finally:
            builder.close()


def finish_directory(engine, builder, archive_path):
    if not builder.files:
        raise ValueError("所选目录没有可上传文件")
    builder.close()
    return engine.ingest(archive_path, builder.root_name + ".zip")


def ingest_uploaded_directory(engine, uploads):
    """UploadFile streams are already spooled by the multipart parser."""
    with directory_archive(engine) as (builder, archive_path):
        for upload in uploads:
            builder.add(upload.filename or "", upload.file)
        return finish_directory(engine, builder, archive_path)


def plain_file_status(path):
    status = path.lstat()
    if stat.S_ISLNK(status.st_mode) or getattr(status, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise ValueError("目录物料不能包含符号链接、目录联接或重解析点：" + str(path))
    if not stat.S_ISREG(status.st_mode) and not stat.S_ISDIR(status.st_mode):
        raise ValueError("目录物料不能包含特殊文件：" + str(path))
    return status


def ingest_directory(engine, directory):
    selected = Path(directory).absolute()
    for parent in [selected, *selected.parents]:
        plain_file_status(parent)
    selected = selected.resolve()
    if not selected.is_dir():
        raise ValueError("所选物料不是目录")
    if engine.store.root.resolve().is_relative_to(selected):
        raise ValueError("物料目录不能包含工具 data 目录，请仅选择应用程序目录")
    with directory_archive(engine) as (builder, archive_path):
        for base, directories, files in os.walk(selected, followlinks=False):
            directories.sort()
            for name in directories:
                plain_file_status(Path(base) / name)
            for name in sorted(files):
                path = Path(base) / name
                before = plain_file_status(path)
                relative = (PurePosixPath(selected.name) / path.relative_to(selected).as_posix()).as_posix()
                with path.open("rb") as source:
                    builder.add(relative, source, stat.S_IMODE(before.st_mode))
                    after = os.fstat(source.fileno())
                if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                    raise ValueError("目录物料在读取时发生变化，请停止构建后重新上传：" + relative)
        return finish_directory(engine, builder, archive_path)
