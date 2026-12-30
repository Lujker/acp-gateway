"""Short-lived, synchronous ACL preflights for a single offline report read."""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from acp_gateway import windows_acl as acl

STEPS = ("Offline tasks", "Offline tasks", "Computer credential")


def scoped(path, n):
    acl.check_private_paths([path], directories=[path.parent], purpose=STEPS[n])


def fake_child(tmp_path, monkeypatch, code):
    """Replace only the child in these tests. The parent still drives real pipes."""
    path = tmp_path / "stub.py"
    path.write_text("import json, sys, time\n" + code)
    children = []
    launch = subprocess.Popen

    def start(args, **kw):
        assert args == [sys.executable, "-I", str(Path(acl.__file__).absolute()), "--offline-read"]
        assert kw["stdin"] == kw["stdout"] == subprocess.PIPE
        assert kw["stderr"] == subprocess.DEVNULL
        assert not kw.get("shell")
        assert kw.get("close_fds", True)
        if sys.platform == "win32":
            assert kw["creationflags"] & subprocess.CREATE_NO_WINDOW
            assert kw["startupinfo"].dwFlags & 0x80
        child = launch([sys.executable, "-I", str(path)], **kw)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", start)
    return children


def test_reuse_interpreter_only_inside_the_call(tmp_path, monkeypatch):
    record = tmp_path / "seen.jsonl"
    # Run the real child entry with a portable stand-in for the Windows API.
    children = fake_child(
        tmp_path,
        monkeypatch,
        f"""
import runpy
module = runpy.run_path({acl.__file__!r})
def record(payload):
    with open({str(record)!r},'a') as f:
        print(json.dumps(payload), file=f)
entry=module['_offline_read_main']
entry.__globals__['_verify_paths']=record
raise SystemExit(entry())
""",
    )
    normal = []

    def standalone(*args, **kw):
        normal.append(json.loads(kw["input"]))
        return SimpleNamespace(returncode=0, stdout='{"private":true}')

    monkeypatch.setattr(subprocess, "run", standalone)
    files = [tmp_path / name for name in ("путь 1", 'line\n"break"', "key 🔒")]
    for _ in range(2):
        with acl.offline_read_checks():
            scoped(files[0], 0)
            acl.check_private_paths([files[0]], purpose="Updater policy")
            other = threading.Thread(target=scoped, args=(files[0], 0))
            other.start()
            other.join(timeout=3)
            assert not other.is_alive()
            scoped(files[1], 1)
            scoped(files[2], 2)
            assert children[-1].returncode == 0
        scoped(files[0], 0)
    expect = [{"files": [str(path)], "directories": [str(tmp_path)]} for path in files]
    assert [json.loads(line) for line in record.read_text().splitlines()] == expect * 2
    assert len(normal) == 6 and len(children) == 2
    assert all(c.stdin.closed and c.stdout.closed for c in children)


def test_one_shot_frozen_checks_unchanged(monkeypatch, tmp_path):
    checks = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(acl, "_check_spawn_paths", lambda data, purpose: checks.append(purpose))
    with acl.offline_read_checks():
        for step in range(3):
            scoped(tmp_path / "owned", step)
    assert checks == list(STEPS)


@pytest.mark.parametrize("cause", ["early", "wrong", "trailing", "status", "large", "repeat"])
def test_failed_or_reused_confirmation_never_authorizes(tmp_path, monkeypatch, cause):
    children = fake_child(
        tmp_path,
        monkeypatch,
        f"""
cause={cause!r}
for i in range(3):
    ticket,data=json.loads(sys.stdin.buffer.readline())
    if not i:
        first=ticket
    if i == 1 and cause == 'early':
        break
    if i == 1 and cause == 'wrong':
        ticket="0"
    if i == 1 and cause == 'repeat':
        ticket=first
    if i == 1 and cause == 'large':
        ticket="X"*512
    sys.stdout.buffer.write(b"private "+ticket.encode()+b"\\n")
    sys.stdout.buffer.flush()
if cause == 'trailing':
    print('trailing')
if cause == 'status':
    sys.exit(1)
""",
    )
    completed = 0
    with pytest.raises(ValueError) as err, acl.offline_read_checks():
        for n in range(3):
            scoped(tmp_path / "private-marker", n)
            completed += 1
    assert completed == (2 if cause in ("trailing", "status") else 1)
    assert "private-marker" not in str(err.value)
    assert len(children) == 1 and children[0].poll() is not None
    assert children[0].stdin.closed and children[0].stdout.closed


@pytest.mark.parametrize("where", ["before-read", "during-check", "after-last"])
def test_stalled_read_verifier_reaped(tmp_path, monkeypatch, where):
    kids = fake_child(
        tmp_path,
        monkeypatch,
        f"""
where={where!r}
if where=='before-read':
    time.sleep(8)
for i in range(3):
    ticket,data=json.loads(sys.stdin.buffer.readline())
    if where=='during-check' and i==1:
        time.sleep(8)
    sys.stdout.buffer.write(b"private "+ticket.encode()+b"\\n")
    sys.stdout.buffer.flush()
time.sleep(8)
""",
    )
    monkeypatch.setattr(acl, "_VERIFY_TIMEOUT", 0.7)
    t = time.perf_counter()
    with pytest.raises(ValueError, match="timed out"), acl.offline_read_checks():
        for n in range(3):
            scoped(tmp_path / ("X" * (320000 if where == "before-read" else 4)), n)
    assert time.perf_counter() - t < 4
    assert len(kids) == 1 and kids[0].poll() is not None
    assert kids[0].stdin.closed and kids[0].stdout.closed


def test_launch_failure_and_interrupted_scope(tmp_path, monkeypatch):
    def failed(*args, **kw):
        raise OSError("private-marker")

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", failed)
        with (
            pytest.raises(ValueError, match="could not be started") as err,
            acl.offline_read_checks(),
        ):
            scoped(tmp_path, 0)
        assert "private-marker" not in str(err.value)
    children = fake_child(
        tmp_path,
        monkeypatch,
        """
ticket,_ = json.loads(sys.stdin.buffer.readline())
sys.stdout.buffer.write(b'private '+ticket.encode()+b'\\n')
sys.stdout.buffer.flush()
sys.stdin.buffer.readline()
""",
    )
    with pytest.raises(RuntimeError, match="cancelled"), acl.offline_read_checks():
        scoped(tmp_path, 0)
        raise RuntimeError("cancelled")
    assert len(children) == 1 and children[0].poll() is not None
    assert children[0].stdin.closed and children[0].stdout.closed


def test_session_uses_one_shorter_request_deadline(tmp_path, monkeypatch):
    children = fake_child(
        tmp_path,
        monkeypatch,
        """
ticket,_ = json.loads(sys.stdin.buffer.readline())
sys.stdout.buffer.write(b'private '+ticket.encode()+b'\\n')
sys.stdout.buffer.flush()
sys.stdin.buffer.readline()
""",
    )
    stamp = [1.0]
    monkeypatch.setattr(acl, "time", SimpleNamespace(perf_counter=lambda: stamp[0]))
    with pytest.raises(ValueError, match="timed out"), acl.offline_read_checks(timeout=1):
        scoped(tmp_path, 0)
        stamp[0] += 1
        scoped(tmp_path, 1)
    assert len(children) == 1 and children[0].poll() is not None
    with pytest.raises(ValueError, match="timed out"), acl.offline_read_checks(timeout=0):
        scoped(tmp_path, 0)
    assert len(children) == 1


def test_failed_cleanup_does_not_expose_paths_or_leave_pipes(monkeypatch, tmp_path):
    import io

    class Stuck:
        stdin = io.BytesIO()
        stdout = io.BytesIO()

        def poll(self):
            return None

        def kill(self):
            pass

        def wait(self, *, timeout):
            assert 0 < timeout <= 1
            raise subprocess.TimeoutExpired(["private-marker"], timeout)

    proc = Stuck()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc)
    with pytest.raises(ValueError) as err, acl.offline_read_checks():
        scoped(tmp_path, 0)
    assert "private-marker" not in str(err.value)
    assert proc.stdin.closed and proc.stdout.closed
