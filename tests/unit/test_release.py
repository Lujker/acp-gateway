"""Offline release checks. No real GitHub, registry, release tag or upload."""

import io
import json
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import build_release


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "source tree"
    root.mkdir()
    git = shutil.which("git")
    if git is None:
        pytest.skip("local Git is required for archive tests")

    def command(*args):
        return subprocess.check_output(
            [
                git,
                "-c",
                "core.hooksPath=" + str(tmp_path / "no-hooks"),
                "-c",
                "user.name=Release Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgSign=false",
                *args,
            ],
            cwd=root,
            text=True,
            timeout=15,
        ).strip()

    command("init", "-b", "main")
    command("remote", "add", "origin", "https://github.com/Lujker/acp-gateway.git")
    files = {
        "pyproject.toml": '[project]\nname = "acp-gateway"\nversion = "1.0.0"\n',
        "uv.lock": '[[package]]\nname = "acp-gateway"\nversion = "1.0.0"\n',
        "README.md": "public",
        "README.ru.md": "reader",
        "road-map.md": "roadmap",
        "docs/index.html": "demo",
        "docs/banner.svg": "banner",
        "LICENSE": "MIT",
        ".gitignore": ".env\n*.log\ndist/\n",
        "scripts/install_release.sh": "script",
        "scripts/install_release.ps1": "ps",
        "docs/releases/1.0.0.md": "# ACP Gateway 1.0.0\n\nImproved installation.",
        "docs/setup/guide.md": "public",
        ".github/workflows/linux-binary.yml": (
            build_release.REPO / ".github/workflows/linux-binary.yml"
        ).read_text(encoding="utf-8"),
    }
    for name in build_release.DEPLOY_FILES:
        files["deploy/docker/" + name] = "file"
    files["deploy/docker/compose.yaml"] = "services:\n  gateway:\n    build: .\n"
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data, encoding="utf-8")
    command("add", ".")
    command("commit", "-m", "fixture")
    (root / "docs/.env").write_text("private", encoding="utf-8")
    (root / "docs/setup/user.log").write_text("private", encoding="utf-8")
    monkeypatch.setattr(build_release, "REPO", root)
    return SimpleNamespace(root=root, git=command, sha=command("rev-parse", "HEAD"))


def fake_build_tools(monkeypatch):
    real_run = subprocess.run

    def run(argv, **kwargs):
        if argv[1] == "build":
            folder = Path(argv[argv.index("--out-dir") + 1])
            metadata = b"Name: acp-gateway\nVersion: 1.0.0\n\n"
            with zipfile.ZipFile(folder / "acp_gateway-1.0.0-py3-none-any.whl", "w") as wheel:
                wheel.writestr("acp_gateway-1.0.0.dist-info/METADATA", metadata)
            with tarfile.open(folder / "acp_gateway-1.0.0.tar.gz", "w:gz") as sdist:
                file = tarfile.TarInfo("acp_gateway-1.0.0/PKG-INFO")
                file.size = len(metadata)
                sdist.addfile(file, io.BytesIO(metadata))
        elif argv[1] == "export":
            assert "--no-header" in argv
            Path(argv[argv.index("--output-file") + 1]).write_text("lock")
        else:
            assert Path(argv[0]).stem == "git"
            return real_run(argv, **kwargs)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(
        build_release,
        "subprocess",
        SimpleNamespace(run=run, check_output=subprocess.check_output, DEVNULL=subprocess.DEVNULL),
    )


@pytest.mark.parametrize("dirty", [True, False])
def test_archive_omits_ignored_files_even_in_preview(checkout, monkeypatch, tmp_path, dirty):
    fake_build_tools(monkeypatch)
    if dirty:
        (checkout.root / "docs/new.md").write_text("new")
    archive = build_release.build(
        tmp_path / "out", "ghcr.io/lujker/acp-gateway:1.0.0", allow_dirty=dirty
    )
    with tarfile.open(archive) as tar:
        names = tar.getnames()
        for entry in (
            "README.md",
            "README.ru.md",
            "road-map.md",
            "docs/index.html",
            "docs/banner.svg",
            "docs/setup/guide.md",
        ):
            assert "acpgw-1.0.0/" + entry in names
        assert ("acpgw-1.0.0/docs/new.md" in names) is dirty
        assert "acpgw-1.0.0/docs/.env" not in names
        assert "acpgw-1.0.0/docs/setup/user.log" not in names
        manifest = json.load(tar.extractfile("acpgw-1.0.0/release.json"))
        assert manifest["commit"] == checkout.sha and manifest["dirty"] is dirty


def test_bundle_keeps_local_guides_and_pins_source_links_to_the_commit(
    checkout, monkeypatch, tmp_path
):
    fake_build_tools(monkeypatch)
    guide = checkout.root / "docs/setup/guide.md"
    guide.write_text(
        "[Главная](../../README.ru.md) [Release](../releases/1.0.0.md)\n"
        "[Source](../../scripts/demo.py#intro) [Notes](../../road-notes.md)\n"
        "[External](https://example.org/road-notes.md) [Heading](#overview)\n",
        encoding="utf-8",
    )
    (checkout.root / "scripts/demo.py").write_text("# source only", encoding="utf-8")
    (checkout.root / "road-notes.md").write_text("Notes", encoding="utf-8")
    checkout.git("add", ".")
    checkout.git("commit", "-m", "source references")
    commit = checkout.git("rev-parse", "HEAD")
    source = f"https://github.com/Lujker/acp-gateway/blob/{commit}"
    archive = build_release.build(tmp_path / "out", "ghcr.io/lujker/acp-gateway:1.0.0")
    with tarfile.open(archive) as tar:
        assert "acpgw-1.0.0/scripts/demo.py" not in tar.getnames()
        result = tar.extractfile("acpgw-1.0.0/docs/setup/guide.md").read().decode("utf-8")
    assert result.splitlines() == [
        "[Главная](../../README.ru.md) [Release](../releases/1.0.0.md)",
        f"[Source]({source}/scripts/demo.py#intro) [Notes]({source}/road-notes.md)",
        "[External](https://example.org/road-notes.md) [Heading](#overview)",
    ]
    assert checkout.git("status", "--porcelain") == ""


def test_bundle_refuses_existing_destination(checkout, monkeypatch, tmp_path):
    fake_build_tools(monkeypatch)
    dest = tmp_path / "existing"
    dest.mkdir()
    sums = dest / "SHA256SUMS"
    sums.write_text("original")
    with pytest.raises(ValueError, match="empty"):
        build_release.build(dest, "ghcr.io/lujker/acp-gateway:1.0.0")
    assert sums.read_text() == "original"


def test_default_and_explicit_preview_do_not_require_github_or_write_anything(
    checkout, monkeypatch, capsys
):
    import release

    def unexpected(*args, **kwargs):
        pytest.fail("preview tried to build or access a remote")

    monkeypatch.setattr(release, "api", unexpected)
    monkeypatch.setattr(build_release, "build", unexpected)
    for args in ([], ["--dry-run"]):
        assert release.main(args) == 0
        text = capsys.readouterr().out
        assert checkout.sha in text and "v1.0.0" in text
        assert "dry run" in text.lower() and "PyPI" in text
    assert checkout.git("status", "--porcelain") == ""
    assert not (checkout.root / "dist").exists()
    assert not checkout.git("tag", "--list")


@pytest.mark.parametrize(
    "reason", ["tag", "branch", "dirty", "remote", "lock", "notes", "existing"]
)
def test_publish_refuses_invalid_local_state_before_network(checkout, monkeypatch, reason, capsys):
    import release

    requested = "v1.0.0"
    if reason == "tag":
        requested = "v1.0.1"
    if reason == "branch":
        checkout.git("checkout", "-b", "feature/unfinished")
    if reason == "dirty":
        (checkout.root / "README.md").write_text("dirty")
    if reason == "remote":
        checkout.git("remote", "set-url", "origin", "https://example.invalid/elsewhere")
    if reason == "lock":
        path = checkout.root / "uv.lock"
        path.write_text(path.read_text().replace("1.0.0", "1.0.1"))
    if reason == "notes":
        (checkout.root / "docs/releases/1.0.0.md").unlink()
    if reason in {"lock", "notes"}:
        checkout.git("add", "-u")
        checkout.git("commit", "-m", "invalid source state")
    if reason == "existing":
        (checkout.root / "dist/release/v1.0.0").mkdir(parents=True)
    monkeypatch.setattr(release, "api", lambda *a, **kw: pytest.fail("remote call"))
    assert release.main(["--publish", requested]) != 0
    assert capsys.readouterr().err
    assert not checkout.git("tag", "--list")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import release

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected network operation")

    for name in ("api", "_upload", "official_image", "pypi", "require_unpublished_image"):
        monkeypatch.setattr(release, name, unexpected)


def test_build_only_verifies_and_never_touches_registries(checkout, monkeypatch):
    import release

    fake_build_tools(monkeypatch)
    assert release.main(["--build-only"]) == 0
    [preview] = (checkout.root / "dist/release").iterdir()
    assert preview.name.startswith("preview-v1.0.0-")
    assert len(list(preview.iterdir())) == 5
    assert checkout.git("status", "--porcelain") == ""


@pytest.mark.parametrize(
    "change", ["hash", "duplicate", "extra", "commit", "nested", "metadata", "secret"]
)
def test_verify_rejects_damaged_or_mixed_assets(checkout, monkeypatch, tmp_path, change):
    import release_assets

    fake_build_tools(monkeypatch)
    root = tmp_path / "assets"
    image = "ghcr.io/lujker/acp-gateway:1.0.0"
    build_release.build(root, image)
    sums = root / "SHA256SUMS"
    commit = checkout.sha
    if change == "hash":
        sums.write_text("0" * 64 + sums.read_text()[64:])
    elif change == "duplicate":
        sums.write_text(sums.read_text() + sums.read_text())
    elif change == "extra":
        (root / "stale.whl").touch()
    elif change == "commit":
        commit = "0" * 40
    else:
        if change == "nested":
            (root / "requirements.lock.txt").write_text("different")
        else:
            wheel_path = root / "acp_gateway-1.0.0-py3-none-any.whl"
            with zipfile.ZipFile(wheel_path, "w") as wheel:
                if change == "secret":
                    wheel.writestr("private.env", "example")
                version = "1.0.1" if change == "metadata" else "1.0.0"
                wheel.writestr(
                    "acp_gateway-1.0.0.dist-info/METADATA",
                    f"Name: acp-gateway\nVersion: {version}\n\n",
                )
        sums.write_text(
            "".join(f"{build_release.checksum(f)}  {f.name}\n" for f in root.iterdir() if f != sums)
        )
    with pytest.raises(ValueError) as error:
        release_assets.verify(root, version="1.0.0", commit=commit, image=image)
    if change == "secret":
        assert "Secret scan" in str(error.value)
    elif change == "metadata":
        assert "metadata" in str(error.value)


class Remote:
    def __init__(self, checkout, mutation):
        self.checkout = checkout
        self.mutation = mutation
        self.writes = []
        self.dispatches = []
        self.release = {
            "id": 5,
            "tag_name": "v1.0.0",
            "draft": True,
            "prerelease": False,
            "assets": [],
        }
        self.hashes = {}

    def upload(self, plan, folder, hashes):
        assert self.release["draft"]
        assert {file.name for file in folder.iterdir()} == set(hashes)
        self.writes.append("upload")
        self.hashes = hashes
        self.release["assets"] = [
            {"name": name, "digest": "sha256:" + digest, "state": "uploaded"}
            for name, digest in hashes.items()
        ]
        if self.mutation == "asset":
            self.release["assets"][0]["digest"] = "sha256:" + "0" * 64

    def pypi(self, version):
        assert version == "1.0.0"
        if self.mutation == "already-published":
            return {"existing-file": "existing-hash"}
        if len(self.dispatches) < 3:
            return None
        return {
            k: "wrong" if self.mutation == "pypi" else v
            for k, v in self.hashes.items()
            if k.startswith("acp_gateway-")
        }

    def ensure_absent(self, version):
        assert version == "1.0.0"
        if self.mutation == "existing-image":
            raise ValueError("tag exists")
        if self.mutation == "registry-timeout":
            raise TimeoutError("unavailable")

    def image(self, version, *, architecture):
        assert version == "1.0.0" and architecture == "amd64"
        if not self.dispatches or self.mutation == "no-image":
            return None
        return "ghcr.io/lujker/acp-gateway@sha256:" + "a" * 64

    def api(self, endpoint, body=None, *, method=None):
        sha = self.checkout.sha
        tag_sha = "b" * 40
        if body is not None:
            self.writes.append(endpoint)
        if endpoint == "branches/main":
            return {"commit": {"sha": "0" * 40 if self.mutation == "moved" else sha}}
        if endpoint == "releases/latest":
            return {"tag_name": "v1.1.0" if self.mutation == "downgrade" else "v0.9.9"}
        if endpoint.startswith("git/matching-refs/"):
            return [{"ref": "refs/tags/v1.0.0"}] if self.mutation == "collision" else []
        if endpoint == "git/tags":
            assert body["object"] == sha and body["type"] == "commit"
            return {"sha": tag_sha}
        if endpoint == "git/refs":
            assert body == {"ref": "refs/tags/v1.0.0", "sha": tag_sha}
            return {"ref": "refs/tags/v1.0.0"}
        if endpoint == "git/ref/tags/v1.0.0":
            changed = self.mutation == "changed-tag" and self.dispatches
            return {"object": {"type": "tag", "sha": ("0" * 40 if changed else tag_sha)}}
        if endpoint == "git/tags/" + tag_sha:
            return {"tag": "v1.0.0", "object": {"type": "commit", "sha": sha}}
        if endpoint == "releases":
            assert body["draft"] and body["target_commitish"] == sha
            return self.release
        if endpoint == "releases/5":
            if body is not None:
                assert method == "PATCH" and len(self.dispatches) == 1
                self.release.update(body)
            return self.release
        if endpoint == "actions/workflows/linux-binary.yml/dispatches":
            assert body["ref"] == "v1.0.0"
            self.dispatches.append(body["inputs"])
            if self.mutation == "lost":
                raise TimeoutError("no response")
            return (
                {} if self.mutation == "no-id" else {"workflow_run_id": 100 + len(self.dispatches)}
            )
        if endpoint.startswith("actions/runs/"):
            run_id = 100 + len(self.dispatches)
            assert endpoint.split("/")[2] == str(run_id)
            if endpoint.endswith("/jobs"):
                return {
                    "jobs": [
                        {
                            "name": "publish-image" if run_id == 101 else "publish-pypi",
                            "conclusion": "skipped" if self.mutation == "skipped" else "success",
                        }
                    ]
                }
            return {
                "id": run_id,
                "head_sha": "0" * 40 if self.mutation == "foreign" else sha,
                "event": "workflow_dispatch",
                "path": ".github/workflows/linux-binary.yml",
                "status": "completed",
                "conclusion": "failure" if self.mutation == "failure" else "success",
            }
        pytest.fail("unexpected endpoint " + endpoint)


@pytest.mark.parametrize(
    ("mutation", "dispatches"),
    [
        ("ok", 3),
        ("moved", 0),
        ("downgrade", 0),
        ("collision", 0),
        ("already-published", 0),
        ("existing-image", 0),
        ("registry-timeout", 0),
        ("asset", 0),
        ("lost", 1),
        ("no-id", 1),
        ("foreign", 1),
        ("failure", 1),
        ("skipped", 1),
        ("changed-tag", 1),
        ("no-image", 1),
        ("pypi", 3),
    ],
)
def test_one_confirmed_publication_and_no_implicit_retry(
    checkout, monkeypatch, mutation, dispatches
):
    import release

    fake_build_tools(monkeypatch)
    remote = Remote(checkout, mutation)
    monkeypatch.setattr(release, "api", remote.api)
    monkeypatch.setattr(release, "official_image", remote.image)
    monkeypatch.setattr(release, "require_unpublished_image", remote.ensure_absent)
    monkeypatch.setattr(release, "_upload", remote.upload)
    monkeypatch.setattr(release, "pypi", remote.pypi)
    monkeypatch.setattr(release, "time", SimpleNamespace(sleep=lambda _: None, monotonic=lambda: 0))
    assert release.main(["--publish", "v1.0.0"]) == int(mutation != "ok")
    assert len(remote.dispatches) == dispatches
    assert remote.dispatches == [
        {
            "publish_image": img,
            "publish_pypi": not img,
            "pypi_dry_run": dry,
            "release_tag": "v1.0.0",
            "manifest_sha256": remote.hashes["SHA256SUMS"],
        }
        for img, dry in [(True, True), (False, True), (False, False)][:dispatches]
    ]
    if mutation in {
        "moved",
        "downgrade",
        "collision",
        "already-published",
        "existing-image",
        "registry-timeout",
    }:
        assert not remote.writes
        return
    folder = checkout.root / "dist/release/v1.0.0"
    progress = json.loads((folder / "progress.json").read_text())
    assert progress["commit"] == checkout.sha
    assert (folder / "publication.md").exists() == (mutation == "ok")
    if mutation == "ok":
        receipt = (folder / "publication.md").read_text(encoding="utf-8")
        assert "runs/103" in receipt and len(progress["sha256"]) == 5
    if mutation == "lost":
        assert progress["stage"] == "Dispatch Platforms and GHCR"
    if dispatches < 3:
        assert remote.release["draft"]
    before = list(remote.writes)
    assert release.main(["--publish", "v1.0.0"]) == 1
    assert remote.writes == before


def test_workflow_rejects_replaced_distributions_even_with_matching_replacement_sums(tmp_path):
    """Run exactly the local Python verification step, without running Actions or gh."""
    import hashlib
    import os
    import sys

    import yaml

    workflow = yaml.safe_load(
        (build_release.REPO / ".github/workflows/linux-binary.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["publish-pypi"]["steps"]
    [step] = [s for s in steps if s.get("name") == "Verify both distribution checksums"]
    verifier = step["run"].split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    dist = tmp_path / "publish-dist"
    dist.mkdir()
    manifest = tmp_path / "release-manifest/SHA256SUMS"
    manifest.parent.mkdir()
    for name in ("acp_gateway-1.0.0-py3-none-any.whl", "acp_gateway-1.0.0.tar.gz"):
        (dist / name).write_bytes(b"verified")

    def sums():
        manifest.write_text(
            "".join(
                f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n" for f in dist.iterdir()
            )
        )

    sums()
    reviewed = hashlib.sha256(manifest.read_bytes()).hexdigest()

    def verify():
        return subprocess.run(
            [sys.executable, "-I", "-"],
            input=verifier,
            text=True,
            cwd=tmp_path,
            capture_output=True,
            timeout=10,
            env={**os.environ, "RELEASE_TAG": "v1.0.0", "MANIFEST_SHA256": reviewed},
        )

    assert verify().returncode == 0
    (dist / "acp_gateway-1.0.0.tar.gz").write_bytes(b"changed")
    sums()
    result = verify()
    assert result.returncode != 0 and "manifest" in result.stderr.lower()
    assert step["env"]["MANIFEST_SHA256"] == "$" + "{{ inputs.manifest_sha256 }}"


def test_workflow_requires_confirmed_absence_immediately_before_docker_push():
    import yaml

    steps = yaml.safe_load(
        (build_release.REPO / ".github/workflows/linux-binary.yml").read_text(encoding="utf-8")
    )["jobs"]["publish-image"]["steps"]
    [code] = [s["run"] for s in steps if "docker push" in s.get("run", "")]
    assert "docker manifest inspect" not in code
    assert code.index("require_unpublished_image(__version__)") < code.index("docker push")
    assert "ACPGW_RELEASE_IMAGE" in code and 'REPOSITORY + ":" + __version__' in code
