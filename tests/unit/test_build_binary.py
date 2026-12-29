"""Verify the frozen layout on either build host, without importing PyInstaller."""

from pathlib import Path

import pytest

import build_binary

META = f"acp_gateway-{build_binary.__version__}.dist-info"
HELPERS = {
    "acp_gateway/adapters/_wsl_runner.py",
    "acp_gateway/connectors/_shell_worker.py",
    "acp_gateway/connectors/_windows_shell_job.py",
    "acp_gateway/connectors/_discovery_probe.py",
}
MIGRATIONS = {
    "acp_gateway/storage/migrations/" + path.name
    for path in (build_binary.ROOT / "src/acp_gateway/storage/migrations").glob("*.sql")
}
ASSETS = {"acp_gateway/webui/" + name for name in ("index.html", "app.js", "app.css", "mark.svg")}
REQUIRED = HELPERS | MIGRATIONS | ASSETS | {META + "/METADATA"}


@pytest.mark.parametrize("separator", ["/", "\\"])
def test_verify_portable_archive_layout(separator):
    assert MIGRATIONS
    names = REQUIRED | {META + "/licenses/LICENSE", "other/RECORD", "acp_gateway/metadata.json"}
    build_binary.check_entries(name.replace("/", separator) for name in names)


@pytest.mark.parametrize("name", [*sorted(HELPERS | ASSETS), META + "/METADATA", min(MIGRATIONS)])
def test_missing_resource_blocks_packaging(name):
    with pytest.raises(ValueError, match="missing"):
        build_binary.check_entries(REQUIRED - {name})


@pytest.mark.parametrize(
    "name", ["direct_url.json", "uv_cache.json", "RECORD", "INSTALLER", "REQUESTED"]
)
def test_build_host_metadata_is_neither_copied_nor_accepted(name):
    for directory in (META, "dependency-1.0.dist-info"):
        local = directory + "\\" + name
        assert build_binary.build_record(local)
        with pytest.raises(ValueError, match="metadata"):
            build_binary.check_entries(REQUIRED | {local})


def test_large_artifact_hash_uses_a_stream(tmp_path, monkeypatch):
    artifact = tmp_path / "artifact"
    artifact.write_bytes(b"abc")
    monkeypatch.setattr(Path, "read_bytes", lambda *_: pytest.fail("read entire archive"))
    assert build_binary.checksum(artifact) == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
