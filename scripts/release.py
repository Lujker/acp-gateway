"""Plan a stable ACP Gateway release offline. Publication requires --publish vX.Y.Z."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from packaging.version import Version

import build_release
import release_assets
from acp_gateway.update_delivery import REPOSITORY, official_image, require_unpublished_image

REPO = "Lujker/acp-gateway"
GITHUB = f"https://github.com/{REPO}"
WORKFLOW = "linux-binary.yml"
API_VERSION = "2026-03-10"
STABLE = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", re.ASCII)


def _run(tool, *args, body=None, timeout=60):
    path = shutil.which(tool)
    if not path:
        raise ValueError(f"{tool} is required for this step")
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GH_HOST": "github.com",
        "GH_PROMPT_DISABLED": "1",
    }
    result = subprocess.run(  # noqa: S603 — fixed tools, no shell or credentials in argv
        [path, *args],
        cwd=build_release.REPO,
        env=env,
        encoding="utf-8",
        input="" if body is None else json.dumps(body),
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        # git/gh diagnostics may contain local paths, private URLs or account details.
        raise ValueError(f"{tool} {args[0]} failed with exit code {result.returncode}")
    return result.stdout.strip()


@dataclass(frozen=True)
class Plan:
    version: str
    commit: str
    notes: str
    blockers: tuple[str, ...]

    @property
    def tag(self):
        return "v" + self.version

    @property
    def image(self):
        return f"{REPOSITORY}:{self.version}"

    @property
    def output(self):
        return build_release.REPO / "dist/release" / self.tag


def inspect_source():
    root = build_release.REPO
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    if project["name"] != "acp-gateway" or not STABLE.fullmatch(version) or len(version) > 64:
        raise ValueError("The release command requires acp-gateway and a stable X.Y.Z version")
    commit = _run("git", "rev-parse", "HEAD")
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Expected a complete source commit")
    blockers = []
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    locked = [pkg["version"] for pkg in lock["package"] if pkg["name"] == project["name"]]
    if locked != [version]:
        blockers.append("uv.lock and pyproject.toml disagree")
    notes_path = root / "docs/releases" / f"{version}.md"
    notes = notes_path.read_text(encoding="utf-8") if notes_path.is_file() else ""
    if not notes.startswith(f"# ACP Gateway {version}\n") or not notes.partition("\n")[2].strip():
        blockers.append(f"add reviewed docs/releases/{version}.md")
    if not (root / ".github/workflows" / WORKFLOW).is_file():
        blockers.append("missing platform release workflow")
    if _run("git", "status", "--porcelain", "--untracked-files=normal"):
        blockers.append("the checkout is not clean")
    if _run("git", "branch", "--show-current") != "main":
        blockers.append("publication requires main")
    if _run("git", "tag", "--list", "v" + version):
        blockers.append("the local version tag already exists")
    if "origin" not in _run("git", "remote").splitlines() or _run(
        "git", "remote", "get-url", "origin"
    ).removesuffix(".git") not in {
        GITHUB,
        f"git@github.com:{REPO}",
        f"ssh://git@github.com/{REPO}",
    }:
        blockers.append("origin must point to Lujker/acp-gateway")
    if (root / "dist/release" / ("v" + version)).exists():
        blockers.append("an output directory already exists for this release, inspect its progress")
    return Plan(version, commit, notes, tuple(blockers))


def api(endpoint, body=None, *, method=None):
    """Use only the user's existing gh authentication on the canonical repository."""
    args = [
        "api",
        "--hostname",
        "github.com",
        "-H",
        f"X-GitHub-Api-Version: {API_VERSION}",
        "-X",
        method or ("POST" if body is not None else "GET"),
        f"repos/{REPO}/{endpoint}",
    ]
    if body is not None:
        args += ["--input", "-"]
    return json.loads(_run("gh", *args, body=body))


def pypi(version):
    with httpx.Client(timeout=10, follow_redirects=False) as client:
        response = client.get(f"https://pypi.org/pypi/acp-gateway/{version}/json")
    if response.status_code == 404:
        return None
    response.raise_for_status()
    payload = response.json()
    if payload["info"]["version"] != version or payload["info"]["name"] != "acp-gateway":
        raise ValueError("Unexpected PyPI distribution")
    return {f["filename"]: f["digests"]["sha256"] for f in payload["urls"] if not f["yanked"]}


def remote_preflight(plan):
    if api("branches/main")["commit"]["sha"] != plan.commit:
        raise ValueError("The checked-out commit is not the remote main tip")
    latest = api("releases/latest")["tag_name"].removeprefix("v")
    if not STABLE.fullmatch(latest) or Version(plan.version) <= Version(latest):
        raise ValueError("Select a version newer than the latest stable release")
    for kind in ("heads", "tags"):
        prefix = f"{kind}/{plan.tag}"
        refs = api("git/matching-refs/" + prefix)
        if not isinstance(refs, list) or any(row["ref"] == "refs/" + prefix for row in refs):
            raise ValueError("The release ref already exists or could not be verified")
    if pypi(plan.version) is not None:
        raise ValueError("The version is already present on PyPI")
    require_unpublished_image(plan.version)


def build(plan, output):
    build_release.build(output, plan.image)
    return release_assets.verify(output, version=plan.version, commit=plan.commit, image=plan.image)


def _id(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Missing or invalid GitHub ID. Inspect the release before continuing")
    return value


def _check_assets(release, plan, hashes, *, draft):
    if release["tag_name"] != plan.tag or release["draft"] is not draft or release["prerelease"]:
        raise ValueError("Unexpected GitHub release state")
    assets = release["assets"]
    if len(assets) != len(hashes) or {
        item["name"]: item.get("digest") for item in assets if item["state"] == "uploaded"
    } != {name: "sha256:" + digest for name, digest in hashes.items()}:
        raise ValueError("GitHub assets do not match the verified local files")


def _upload(plan, folder, hashes):
    _run(
        "gh",
        "release",
        "upload",
        plan.tag,
        "--repo",
        f"github.com/{REPO}",
        *(str(folder / name) for name in hashes),
        timeout=600,
    )


class Publisher:
    """One attempt. Record each boundary first. Never retry a write with unknown outcome."""

    def __init__(self, plan):
        self.plan = plan
        self.runs = {}
        self.record = {"tag": plan.tag, "commit": plan.commit, "runs": self.runs}
        self.tag_sha = None

    def checkpoint(self, stage):
        self.record["stage"] = stage
        self.record["utc"] = datetime.now(UTC).isoformat()
        temp = self.plan.output / "progress.tmp"
        temp.write_text(json.dumps(self.record, indent=2) + "\n", encoding="utf-8")
        temp.replace(self.plan.output / "progress.json")
        print(stage, flush=True)

    def verify_tag(self):
        tag = self.plan.tag
        ref = api(f"git/ref/tags/{tag}")["object"]
        if ref["type"] != "tag" or ref["sha"] != self.tag_sha:
            raise ValueError("The release tag changed")
        target = api(f"git/tags/{self.tag_sha}")
        if (
            target["tag"] != tag
            or target["object"]["type"] != "commit"
            or target["object"]["sha"] != self.plan.commit
        ):
            raise ValueError("Release tag does not point to the selected commit")

    def workflow(self, stage, *, image=False, pypi_dry_run=True):
        self.verify_tag()
        self.checkpoint(f"Dispatch {stage}")
        inputs = {
            "release_tag": self.plan.tag,
            "manifest_sha256": self.record["sha256"]["SHA256SUMS"],
            "publish_image": image,
            "publish_pypi": not image,
            "pypi_dry_run": pypi_dry_run,
        }
        result = api(
            f"actions/workflows/{WORKFLOW}/dispatches", {"ref": self.plan.tag, "inputs": inputs}
        )
        run_id = _id(result.get("workflow_run_id"))
        self.runs[stage] = run_id
        self.checkpoint(f"Waiting for {stage} at {GITHUB}/actions/runs/{run_id}")
        endpoint = f"actions/runs/{run_id}"
        deadline = time.monotonic() + 3600
        while time.monotonic() < deadline:
            run = api(endpoint)
            if (
                run["id"] != run_id
                or run["head_sha"] != self.plan.commit
                or run["event"] != "workflow_dispatch"
                or run["path"].split("@")[0] != f".github/workflows/{WORKFLOW}"
            ):
                raise ValueError("Unexpected workflow run identity")
            if run["status"] == "completed":
                if run["conclusion"] != "success":
                    raise ValueError(f"{stage} did not succeed")
                jobs = api(endpoint + "/jobs")["jobs"]
                expected = "publish-image" if image else "publish-pypi"
                if not any(j["name"] == expected and j["conclusion"] == "success" for j in jobs):
                    raise ValueError(f"Missing successful {expected} job")
                return
            time.sleep(10)
        raise TimeoutError("Workflow deadline exceeded. Inspect the recorded run")

    def publish(self, confirmation):
        plan = self.plan
        if plan.blockers or confirmation != plan.tag:
            raise ValueError(
                f"Publication requires the exact selected tag {plan.tag} and all local checks"
            )
        remote_preflight(plan)
        # mkdir also arbitrates two local invocations before any remote mutation.
        plan.output.mkdir(parents=True, exist_ok=False)
        self.checkpoint("Build and verify local artifacts")
        folder = plan.output / "assets"
        hashes = build(plan, folder)
        self.record["sha256"] = hashes
        if (
            _run("git", "rev-parse", "HEAD") != plan.commit
            or _run("git", "status", "--porcelain")
            or api("branches/main")["commit"]["sha"] != plan.commit
        ):
            raise ValueError("Source changed during the release build")
        self.checkpoint("Create annotated tag")
        title = f"ACP Gateway {plan.version}"
        self.tag_sha = api(
            "git/tags",
            {
                "tag": plan.tag,
                "message": title,
                "object": plan.commit,
                "type": "commit",
            },
        )["sha"]
        if not re.fullmatch(r"[a-f0-9]{40}", self.tag_sha):
            raise ValueError("Missing annotated tag identity")
        self.record["tag_object"] = self.tag_sha
        self.checkpoint("Create release ref")
        api("git/refs", {"ref": f"refs/tags/{plan.tag}", "sha": self.tag_sha})
        self.verify_tag()
        self.checkpoint("Create draft release")
        draft = api(
            "releases",
            {
                "tag_name": plan.tag,
                "target_commitish": plan.commit,
                "name": title,
                "body": plan.notes,
                "draft": True,
                "prerelease": False,
            },
        )
        release_id = _id(draft["id"])
        self.record["release_id"] = release_id
        endpoint = f"releases/{release_id}"
        _check_assets(draft, plan, {}, draft=True)
        self.checkpoint("Upload draft assets")
        _upload(plan, folder, hashes)
        _check_assets(api(endpoint), plan, hashes, draft=True)
        self.workflow("Platforms and GHCR", image=True)
        self.checkpoint("Verify public GHCR manifest")
        image = self.wait_for_image()
        self.record["image"] = image
        self.verify_tag()
        _check_assets(api(endpoint), plan, hashes, draft=True)
        self.checkpoint("Publish GitHub Release")
        api(endpoint, {"draft": False, "make_latest": "true"}, method="PATCH")
        _check_assets(api(endpoint), plan, hashes, draft=False)
        self.workflow("PyPI verification")
        _check_assets(api(endpoint), plan, hashes, draft=False)
        self.workflow("PyPI upload", pypi_dry_run=False)
        self.checkpoint("Verify public Python distributions")
        self.verify_pypi(hashes)
        self.write_receipt(image, hashes)
        self.checkpoint("Publication verified")

    def wait_for_image(self):
        for attempt in range(12):
            if attempt:
                time.sleep(5)
            image = official_image(self.plan.version, architecture="amd64")
            if image:
                return image
        raise ValueError("Published GHCR digest was not verified")

    def verify_pypi(self, hashes):
        expected = {name: hashes[name] for name in release_assets.distributions(self.plan.version)}
        for attempt in range(12):
            if attempt:
                time.sleep(5)
            found = pypi(self.plan.version)
            if found == expected:
                return
            if found and any(expected.get(n) != value for n, value in found.items()):
                break
        raise ValueError("PyPI files differ from the verified GitHub assets")

    def write_receipt(self, image, hashes):
        plan = self.plan
        content = [
            f"# ACP Gateway {plan.version} publication",
            "",
            f"Verified on {datetime.now(UTC).date()} UTC.",
            f"[Release]({GITHUB}/releases/tag/{plan.tag}) · "
            f"[Source]({GITHUB}/commit/{plan.commit})",
            "",
            f"GHCR `{image}`",
            "",
            "PyPI wheel and sdist match the GitHub release assets.",
            "",
            "## Workflow runs",
            "",
            *(f"- [{name}]({GITHUB}/actions/runs/{run_id})" for name, run_id in self.runs.items()),
            "",
            "## Verified artifacts",
            "",
            "| File | SHA-256 |",
            "| --- | --- |",
            *(f"| `{name}` | `{digest}` |" for name, digest in hashes.items()),
            "",
            "Deployment and live acceptance are separate steps.",
            "",
        ]
        (plan.output / "publication.md").write_text("\n".join(content), encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="offline plan only (default)")
    mode.add_argument("--check", action="store_true", help="fail on local publication blockers")
    mode.add_argument(
        "--build-only", action="store_true", help="build and verify locally, never publish"
    )
    mode.add_argument(
        "--publish", metavar="vX.Y.Z", help="explicitly publish this exact stable tag"
    )
    args = parser.parse_args(argv)
    publisher = None
    try:
        plan = inspect_source()
        if args.publish is not None:
            publisher = Publisher(plan)
            for reason in plan.blockers:
                print(f"Blocked: {reason}", file=sys.stderr)
            publisher.publish(args.publish)
            print(f"Receipt: {plan.output / 'publication.md'}")
        elif args.build_only:
            output = build_release.REPO / "dist/release"
            output.mkdir(parents=True, exist_ok=True)
            folder = Path(tempfile.mkdtemp(dir=output, prefix=f"preview-{plan.tag}-"))
            hashes = build(plan, folder)
            print(f"Verified {len(hashes)} local assets in {folder}. Nothing published.")
        else:
            print(f"Dry run for {REPO} {plan.tag} at {plan.commit}")
            print(f"1. Check main and registries, build and verify five assets for {plan.image}")
            print("2. Create the annotated tag and upload a draft")
            print("3. Run platform tests, verify GHCR and publish the checked GitHub Release")
            print("4. Verify files, publish to PyPI and record matching hashes")
            for reason in plan.blockers:
                print(f"Blocked: {reason}")
            if not plan.blockers:
                print("Local checks passed. Remote state is checked only on explicit publication.")
            print("No files written and no network, tag, workflow or publication requested.")
            return int(args.check and bool(plan.blockers))
        return 0
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
        httpx.HTTPError,
        tarfile.TarError,
        zipfile.BadZipFile,
    ) as exc:
        print(f"Release stopped: {exc}", file=sys.stderr)
        if publisher and publisher.record.get("stage"):
            print(
                f"Inspect {publisher.plan.output / 'progress.json'} and the remote state. "
                "Do not repeat a write whose result is unknown.",
                file=sys.stderr,
            )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
