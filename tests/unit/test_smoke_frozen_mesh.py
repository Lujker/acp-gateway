"""The offline binary check must also catch failures in its expected refusals."""

import json
import subprocess
from pathlib import Path

import pytest

import smoke_frozen_mesh as smoke


@pytest.mark.parametrize(
    ("code", "out", "err", "reason"),
    [
        (0, b"", b"error: withdrawn", "exit"),
        (1, b"", b"error: unknown", "reason"),
        (1, b"", b"Traceback: withdrawn", "reason"),
        (1, b"", b"error: not withdrawn", "reason"),
        (1, b"PRIVATE KEY", b"error: withdrawn", "private"),
        (1, b"", b"acpc_example", "private"),
        (1, b'{"proof": "example"}', b"error: withdrawn", "private"),
        (1, b"", b"error: withdrawn\r\n", None),
    ],
)
def test_refusal_requires_the_expected_diagnostic(
    tmp_path, monkeypatch, capsys, code, out, err, reason
):
    calls = []
    app = tmp_path / "acpgw"
    monkeypatch.setenv("ACPGW_SMOKE_PRIVATE", "test-sentinel")

    def invoke(args, **kw):
        calls.append(args[1:])
        assert args[0] == str(app)
        assert kw["cwd"] == tmp_path
        assert kw["stdin"] == subprocess.DEVNULL and kw["capture_output"]
        assert not kw.get("shell") and 0 < kw["timeout"] <= 60
        env = kw["env"]
        assert "ACPGW_SMOKE_PRIVATE" not in env and "PYTHONPATH" not in env
        assert Path(env["HOME"]) == Path(env["TMP"]) == tmp_path
        assert Path(env["PATH"]) == tmp_path / "empty" and not list(Path(env["PATH"]).iterdir())
        if len(calls) == 1:
            v = {"version": smoke.__version__, "manager": "binary", "source": "file"}
            return subprocess.CompletedProcess(args, 0, json.dumps(v).encode(), b"")
        return subprocess.CompletedProcess(args, code, out, err)

    monkeypatch.setattr(subprocess, "run", invoke)
    monkeypatch.setattr(smoke, "smoke_mesh", lambda root, run: None)
    monkeypatch.setattr(
        smoke, "exercise", lambda root, run: run("mesh", "check", denial=b"withdrawn")
    )

    if reason:
        with pytest.raises(RuntimeError, match=reason) as failure:
            smoke.check(app, tmp_path)
        assert "example" not in str(failure.value)
        assert capsys.readouterr() == ("", "")
    else:
        smoke.check(app, tmp_path)
        assert "including 1 expected" in capsys.readouterr().out
    assert calls == [["version", "--json"], ["mesh", "check"]]
