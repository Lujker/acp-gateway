"""Build a versioned Python/deployment bundle locally; never publish anything."""

import argparse
import hashlib
import json
import posixpath
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
from pathlib import Path
from urllib.parse import quote

import yaml

REPO = Path(__file__).resolve().parents[1]
DEPLOY_FILES = (
    "compose.yaml",
    "compose.direct.yaml",
    "compose.nginx.yaml",
    "compose.proxy.yaml",
    "gateway.example.yaml",
    "computer.example.yaml",
    "nginx.conf.example",
    "nginx-location.conf.example",
    "prepare.py",
)


def _source_tree(git, parent, commit, *, dirty):
    """Build from exactly one commit, or an explicitly requested development preview."""
    source = parent / "source"
    source.mkdir()
    if not dirty:
        archive = parent / "source.tar"
        subprocess.run(  # noqa: S603 — immutable local object ID, no network
            [git, "archive", "--format=tar", "--output", str(archive), commit],
            cwd=REPO,
            check=True,
            timeout=60,
        )
        with tarfile.open(archive) as tar:
            if any(not (entry.isfile() or entry.isdir()) for entry in tar):
                raise ValueError("Release sources must be regular files")
            tar.extractall(source, filter="data")
        return source

    # A dirty preview can include new docs, but never ignored settings or logs.
    listing = subprocess.check_output(  # noqa: S603 — local Git file list
        [git, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=REPO,
        timeout=60,
    )
    for name in listing.decode("utf-8").split("\0"):
        if not name:
            continue
        path = REPO / name
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("Preview sources must not use symlinks")
        if not path.exists():
            continue
        if not path.is_file():
            raise ValueError("Preview sources must be regular files")
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return source


def export_command(uv: str, destination: Path) -> list[str]:
    """Use one frozen runtime dependency set for the bundle and native installation tests."""
    return [
        uv,
        "export",
        "--frozen",
        "--no-header",
        "--no-dev",
        "--no-emit-project",
        "--format",
        "requirements-txt",
        "--output-file",
        str(destination),
    ]


def _pin_source_links(source: Path, root: Path, commit: str) -> None:
    """Keep bundled pages local. Link repository-only references to this exact revision."""
    members = {p.relative_to(root).as_posix() for p in root.rglob("*")}
    source_only = {
        p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()
    } - members
    base = f"https://github.com/Lujker/acp-gateway/blob/{commit}/"
    links = re.compile(r"\]\(([^\s:?#()]+)(?=[#)])")

    def rewrite(page: Path) -> None:
        directory = page.parent.relative_to(root).as_posix()

        def resolve(match):
            target = posixpath.normpath(posixpath.join(directory, match[1]))
            if target not in source_only:
                return match[0]
            return "](" + base + quote(target)

        original = page.read_bytes().decode("utf-8")
        updated = links.sub(resolve, original)
        if updated != original:
            page.write_bytes(updated.encode("utf-8"))

    for page in root.rglob("*.md"):
        rewrite(page)


def build(destination: Path, image: str, *, include_image=False, allow_dirty=False) -> Path:
    destination = destination.resolve()
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Release output must be empty; existing artifacts are never overwritten")
    destination.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    git = shutil.which("git")
    if uv is None or git is None:
        raise ValueError("uv and git are required to build a release")
    commit = subprocess.check_output(  # noqa: S603
        [git, "rev-parse", "HEAD"], cwd=REPO, text=True
    ).strip()
    dirty = bool(
        subprocess.check_output(  # noqa: S603
            [git, "status", "--porcelain"], cwd=REPO, text=True
        ).strip()
    )
    if dirty and not allow_dirty:
        raise ValueError("Release requires a clean checkout; use --allow-dirty for preview builds")
    with tempfile.TemporaryDirectory(prefix="acpgw-release-") as temporary:
        source = _source_tree(git, Path(temporary), commit, dirty=dirty)
        version = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))["project"][
            "version"
        ]
        if not isinstance(version, str) or not re.fullmatch(r"[0-9][0-9a-z.]{0,62}", version):
            raise ValueError("Invalid version in release sources")
        root = Path(temporary) / f"acpgw-{version}"
        root.mkdir()
        subprocess.run(  # noqa: S603 — fixed command, explicit argv
            [uv, "build", "--out-dir", str(root)], cwd=source, check=True
        )
        subprocess.run(  # noqa: S603
            export_command(uv, root / "requirements.lock.txt"),
            cwd=source,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        shutil.copy(source / "scripts/install_release.sh", root / "install.sh")
        shutil.copy(source / "scripts/install_release.ps1", root / "install.ps1")
        for name in ("README.md", "README.ru.md", "road-map.md", "LICENSE"):
            shutil.copy(source / name, root / name)
        # Ship the offline demo, SVG and both sets of local documentation links.
        shutil.copytree(source / "docs", root / "docs")
        deployment = root / "deploy/docker"
        deployment.mkdir(parents=True)
        for name in DEPLOY_FILES:
            shutil.copy(source / "deploy/docker" / name, deployment / name)
        compose = yaml.safe_load((deployment / "compose.yaml").read_text(encoding="utf-8"))
        compose["services"]["gateway"].pop("build")
        compose["services"]["gateway"]["image"] = "${ACPGW_IMAGE:-" + image + "}"
        (deployment / "compose.yaml").write_text(
            yaml.safe_dump(compose, sort_keys=False), encoding="utf-8", newline="\n"
        )
        _pin_source_links(source, root, commit)
        if include_image:
            docker = shutil.which("docker")
            if docker is None:
                raise ValueError("Docker is required for --include-image")
            subprocess.run(  # noqa: S603 — export an existing local image; never push
                [docker, "image", "save", "--output", str(root / "gateway-image.tar"), image],
                check=True,
                timeout=120,
            )
        (root / "release.json").write_text(
            json.dumps(
                {
                    "version": version,
                    "commit": commit,
                    "dirty": dirty,
                    "image": image,
                    "bundled_image": include_image,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        package_files = sorted(root.glob("*.whl")) + sorted(root.glob("*.tar.gz"))
        for file in package_files:
            shutil.copy(file, destination / file.name)
        archive = destination / f"acpgw-{version}-bundle.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(root, arcname=root.name)
        runtime_lock = destination / "requirements.lock.txt"
        shutil.copy(root / runtime_lock.name, runtime_lock)
        files = [destination / file.name for file in package_files] + [archive, runtime_lock]
        (destination / "SHA256SUMS").write_text(
            "".join(f"{checksum(file)}  {file.name}\n" for file in files),
            encoding="utf-8",
            newline="\n",
        )
    print(f"Prepared {archive}; no packages, images or releases were published.")
    return archive


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=REPO / "dist/release")
    parser.add_argument("--image", help="versioned image reference included in deployment bundle")
    parser.add_argument(
        "--include-image", action="store_true", help="bundle a local image for docker load"
    )
    parser.add_argument("--allow-dirty", action="store_true", help="allow a development preview")
    args = parser.parse_args()
    version = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    build(
        args.output,
        args.image or f"ghcr.io/lujker/acp-gateway:{version}",
        include_image=args.include_image,
        allow_dirty=args.allow_dirty,
    )
