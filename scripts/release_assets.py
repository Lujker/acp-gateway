"""Verify the exact deployment bundle and Python artifacts before any publication."""

import hashlib
import json
import re
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import PurePosixPath

import build_release
import check_secrets


def distributions(version):
    return {f"acp_gateway-{version}-py3-none-any.whl", f"acp_gateway-{version}.tar.gz"}


def _check_file(name, data):
    if PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts or "\\" in name:
        raise ValueError(f"Unsafe archive path: {name}")
    findings = check_secrets.scan([(name, check_secrets._decode(data))])
    if findings:
        raise ValueError(f"Secret scan failed: {findings[0]}")


def _metadata(data, version):
    info = BytesParser().parsebytes(data, headersonly=True)
    if info.get_all("Version") != [version] or info.get_all("Name") != ["acp-gateway"]:
        raise ValueError("Package metadata differs from the selected release")


def _archive_files(path):
    names = set()
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            if member.isdir():
                continue
            if not member.isfile() or member.name in names or member.size > 32 * 1024 * 1024:
                raise ValueError("Unexpected release archive entry")
            names.add(member.name)
            with archive.extractfile(member) as stream:
                data = stream.read()
            _check_file(member.name, data)
            yield member.name, data


def _check_distributions(root, version):
    package = f"acp_gateway-{version}"
    with zipfile.ZipFile(root / f"{package}-py3-none-any.whl") as wheel:
        if len(set(wheel.namelist())) != len(wheel.namelist()):
            raise ValueError("Duplicate wheel entry")
        for entry in wheel.infolist():
            if entry.file_size > 32 * 1024 * 1024:
                raise ValueError("Unexpected wheel entry size")
            _check_file(entry.filename, wheel.read(entry))
        _metadata(wheel.read(f"{package}.dist-info/METADATA"), version)
    found = False
    for name, data in _archive_files(root / f"{package}.tar.gz"):
        if name == f"{package}/PKG-INFO":
            _metadata(data, version)
            found = True
    if not found:
        raise ValueError("Missing source distribution metadata")


def verify(root, *, version, commit, image):
    """Check all five public assets. Never extract an artifact onto the host."""
    bundle = f"acpgw-{version}-bundle.tar.gz"
    nested = distributions(version) | {"requirements.lock.txt"}
    expected = nested | {bundle, "SHA256SUMS"}
    files = list(root.iterdir())
    if {p.name for p in files} != expected or any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError("Expected exactly five regular release files")
    hashes = {p.name: build_release.checksum(p) for p in files}
    sums = {}
    for line in (root / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (\S+)", line)
        if not match or match[2] in sums:
            raise ValueError("Invalid or duplicate checksum entry")
        sums[match[2]] = match[1]
    if sums != {name: hashes[name] for name in expected - {"SHA256SUMS"}}:
        raise ValueError("Release checksums differ from the built artifacts")
    _check_distributions(root, version)
    found = set()
    manifest = None
    prefix = f"acpgw-{version}/"
    for name, data in _archive_files(root / bundle):
        if not name.startswith(prefix):
            raise ValueError("Unexpected deployment bundle root")
        relative = name.removeprefix(prefix)
        if relative == "release.json":
            manifest = json.loads(data)
        if relative in nested:
            if hashlib.sha256(data).hexdigest() != hashes[relative]:
                raise ValueError(f"Different bundled artifact: {relative}")
            found.add(relative)
    if found != nested or manifest != {
        "commit": commit,
        "version": version,
        "image": image,
        "dirty": False,
        "bundled_image": False,
    }:
        raise ValueError("Deployment bundle does not describe the selected clean commit")
    return dict(sorted(hashes.items()))
