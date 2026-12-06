#!/usr/bin/env python3
"""Build a fnOS-compatible arm FPK (gzip tar) for DH4300 Plus Control.

Outer layout (as required by fnOS):
    app.tgz  manifest  LICENSE  cmd/  config/  ICON.PNG  ICON_256.PNG
app.tgz contains the app/ tree (server/, ui/, www/).
manifest ends with `checksum=<md5 of app.tgz>`.
"""
import argparse
import gzip
import hashlib
import io
import os
import re
import shutil
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT / "App.Native.DH4300Plus"
APP_NAME = "App.Native.DH4300Plus"
DIST = ROOT / "dist"
TEXT_SUFFIXES = {".py", ".sh", ".cgi", ".json", ".css", ".js", ".html", ".md", ".conf", ".txt"}
TEXT_NAMES = {"manifest", "config", "privilege", "resource", "LICENSE", "main",
              "install_init", "install_callback", "upgrade_init", "upgrade_callback",
              "uninstall_init", "uninstall_callback", "config_init", "config_callback",
              "hardware_diagnostic"}
EXEC_SUFFIXES = {".cgi", ".sh", ".py"}


def normalized(path, data):
    if path.suffix.lower() in TEXT_SUFFIXES or path.name in TEXT_NAMES:
        return data.replace(b"\r\n", b"\n")
    return data


def mode_for(path, in_cmd):
    if in_cmd or path.suffix.lower() in EXEC_SUFFIXES or path.name == "main":
        return 0o755
    return 0o644


def add_bytes(archive, arcname, data, mode):
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    info.mode = mode
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    info.mtime = 0
    archive.addfile(info, io.BytesIO(data))


def add_dir(archive, arcname):
    info = tarfile.TarInfo(arcname.rstrip("/") + "/")
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    info.mtime = 0
    archive.addfile(info)


def add_tree(archive, source, prefix="", in_cmd=False):
    for path in sorted(source.rglob("*"), key=lambda p: p.as_posix()):
        rel = path.relative_to(source)
        if "__pycache__" in rel.parts or rel.suffix.lower() in (".pyc", ".pyo"):
            continue
        arcname = "/".join(p for p in (prefix, rel.as_posix()) if p)
        if path.is_dir():
            add_dir(archive, arcname)
            continue
        if path.is_symlink():
            raise SystemExit("不支持符号链接: %s" % path)
        add_bytes(archive, arcname, normalized(path, path.read_bytes()), mode_for(path, in_cmd))


def gzip_tar(path, writer):
    with path.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as archive:
                writer(archive)


def version_from_manifest(data):
    match = re.search(rb"(?m)^version\s*=\s*([^\s]+)\s*$", data)
    if not match:
        raise SystemExit("manifest 缺少 version")
    return match.group(1).decode("ascii")


def build(output_dir):
    required = [PROJECT / "manifest", PROJECT / "LICENSE", PROJECT / "ICON.PNG",
                PROJECT / "ICON_256.PNG", PROJECT / "cmd" / "main",
                PROJECT / "app" / "server" / "daemon.py",
                PROJECT / "app" / "server" / "service.py",
                PROJECT / "app" / "www" / "index.html",
                PROJECT / "app" / "ui" / "config"]
    missing = [str(p.relative_to(ROOT)) for p in required if not p.exists()]
    if missing:
        raise SystemExit("缺少打包文件: " + ", ".join(missing))
    output_dir.mkdir(parents=True, exist_ok=True)
    source_manifest = normalized(PROJECT / "manifest", (PROJECT / "manifest").read_bytes())
    version = version_from_manifest(source_manifest)

    with tempfile.TemporaryDirectory(prefix="dh4300-fpk-") as temp:
        app_tgz = Path(temp) / "app.tgz"
        gzip_tar(app_tgz, lambda arc: add_tree(arc, PROJECT / "app"))
        app_data = app_tgz.read_bytes()
        checksum = hashlib.md5(app_data).hexdigest()
        manifest = source_manifest.decode("utf-8").rstrip("\n") + "\nchecksum=%s\n" % checksum

        versioned = output_dir / ("%s-%s.fpk" % (APP_NAME, version))

        def write_outer(archive):
            add_bytes(archive, "app.tgz", app_data, 0o644)
            add_bytes(archive, "LICENSE", normalized(PROJECT / "LICENSE", (PROJECT / "LICENSE").read_bytes()), 0o644)
            add_dir(archive, "cmd")
            add_tree(archive, PROJECT / "cmd", "cmd", in_cmd=True)
            add_dir(archive, "config")
            add_tree(archive, PROJECT / "config", "config")
            add_bytes(archive, "ICON.PNG", (PROJECT / "ICON.PNG").read_bytes(), 0o644)
            add_bytes(archive, "ICON_256.PNG", (PROJECT / "ICON_256.PNG").read_bytes(), 0o644)
            add_bytes(archive, "manifest", manifest.encode("utf-8"), 0o644)

        gzip_tar(versioned, write_outer)

        with tarfile.open(versioned, mode="r:gz") as outer:
            names = set(outer.getnames())
            needed = {"app.tgz", "manifest", "LICENSE", "cmd", "config", "ICON.PNG", "ICON_256.PNG"}
            assert needed.issubset(names), "FPK 外层结构不完整"
            assert hashlib.md5(outer.extractfile("app.tgz").read()).hexdigest() == checksum, "checksum 不一致"
            assert ("checksum=%s" % checksum).encode() in outer.extractfile("manifest").read(), "manifest checksum 不一致"
            with tarfile.open(fileobj=io.BytesIO(app_data), mode="r:gz") as app_arc:
                app_names = set(app_arc.getnames())
                for expected in ("server/daemon.py", "server/dh4300.py", "server/service.py",
                                 "ui/config", "ui/index.cgi", "ui/api.cgi", "www/index.html"):
                    assert expected in app_names, "app.tgz 缺少 %s" % expected

        canonical = output_dir / (APP_NAME + ".fpk")
        shutil.copyfile(versioned, canonical)
        digest = hashlib.sha256(versioned.read_bytes()).hexdigest()
        (output_dir / ("%s-%s.fpk.sha256" % (APP_NAME, version))).write_text(
            "%s  %s\n" % (digest, versioned.name), encoding="utf-8", newline="\n")
        print("version : %s" % version)
        print("fpk     : %s (%d bytes)" % (versioned, versioned.stat().st_size))
        print("alias   : %s" % canonical)
        print("sha256  : %s" % digest)
    return versioned


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=DIST)
    args = parser.parse_args()
    build(args.output_dir.resolve())
