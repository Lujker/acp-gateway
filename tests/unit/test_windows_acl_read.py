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


def fake_child(tmp_path, monkeypatch, code, *, mode="--offline-read"):
    """Replace only the child in these tests. The parent still drives real pipes."""
    path = tmp_path / "stub.py"
    path.write_text("import json, sys, time\n" + code)
    children = []
    launch = subprocess.Popen

    def start(args, **kw):
        assert args == [sys.executable, "-I", str(Path(acl.__file__).absolute()), mode]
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


def mesh_path(path, purpose="Mesh"):
    acl.check_private_paths([path], directories=[path.parent], purpose=purpose)


@pytest.mark.parametrize("count", [1, 4, 8, 12, 16, 17])
def test_local_mesh_checks_are_fresh_bounded_and_close_before_success(tmp_path, monkeypatch, count):
    record = tmp_path / "decisions"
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
raise SystemExit(entry(mesh=True))
""",
        mode="--mesh-read",
    )
    normal = []

    def standalone(*args, **kw):
        normal.append(json.loads(kw["input"]))
        return SimpleNamespace(returncode=0, stdout='{"private":true}')

    monkeypatch.setattr(subprocess, "run", standalone)
    with acl.mesh_read_checks():
        pass
    assert not children
    for _ in range(2):
        with acl.mesh_read_checks():
            for n in range(count):
                mesh_path(
                    tmp_path / f"серия {n % 3}",
                    ("Mesh", "Offline tasks", "Computer credential")[n % 3],
                )
            mesh_path(tmp_path / "policy", "Updater policy")
            with pytest.raises(ValueError, match="Nested"), acl.offline_read_checks():
                pytest.fail("overlapping ACL sessions")
    assert len(children) == 2
    assert all(c.returncode == 0 and c.stdin.closed and c.stdout.closed for c in children)
    got = [json.loads(line) for line in record.read_text().splitlines()]
    names = [str(tmp_path / f"серия {n % 3}") for n in range(min(count, 16))]
    assert [r["files"][0] for r in got] == names * 2
    assert all(r["directories"] == [str(tmp_path)] for r in got)
    assert [r["files"][0] for r in normal] == (
        ([str(tmp_path / "серия 1")] if count > 16 else []) + [str(tmp_path / "policy")]
    ) * 2


@pytest.mark.parametrize(
    "cause", ["early", "old", "wrong", "no-close", "trailing", "status", "stall"]
)
def test_mesh_command_rejects_bad_frames_and_unclean_end(tmp_path, monkeypatch, cause):
    children = fake_child(
        tmp_path,
        monkeypatch,
        f"""
cause={cause!r}
for i, line in enumerate(sys.stdin.buffer):
    ticket,data=json.loads(line)
    if i == 0:
        first=ticket
    elif cause=='early':
        break
    if data is None:
        if cause=='no-close':
            break
        if cause=='stall':
            time.sleep(8)
        prefix=b"closed "
        if cause=='old':
            ticket=first
    else:
        prefix=b"private "
        if i and cause=='wrong':
            ticket=first
    sys.stdout.buffer.write(prefix+ticket.encode()+b"\\n")
    sys.stdout.buffer.flush()
if cause=='trailing':
    print('unexpected')
if cause=='status':
    sys.exit(1)
""",
        mode="--mesh-read",
    )
    if cause == "stall":
        monkeypatch.setattr(acl, "_VERIFY_TIMEOUT", 1)
    with pytest.raises(ValueError) as err, acl.mesh_read_checks():
        mesh_path(tmp_path / "private-marker")
        mesh_path(tmp_path / "private-marker")
    assert "private-marker" not in str(err.value)
    if cause == "stall":
        assert "timed out" in str(err.value)
    assert len(children) == 1 and children[0].poll() is not None
    assert children[0].stdin.closed and children[0].stdout.closed


def test_mesh_failure_cannot_be_swallowed_as_a_clean_end(tmp_path, monkeypatch):
    children = fake_child(tmp_path, monkeypatch, "sys.exit(1)", mode="--mesh-read")
    with (
        pytest.raises(ValueError, match="interrupted"),
        acl.mesh_read_checks(),
        pytest.raises(ValueError),
    ):
        mesh_path(tmp_path / "unavailable")
    assert len(children) == 1 and children[0].poll() is not None
    # A caller error is not replaced by a failed close handshake.
    with pytest.raises(RuntimeError, match="stop"), acl.mesh_read_checks():
        with pytest.raises(ValueError):
            mesh_path(tmp_path / "unavailable")
        raise RuntimeError("stop")
    assert len(children) == 2 and children[1].poll() is not None


def test_frozen_local_mesh_always_uses_separate_native_checks(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(acl, "_check_spawn_paths", lambda payload, purpose: seen.append(purpose))
    with acl.mesh_read_checks():
        mesh_path(tmp_path / "test")
        mesh_path(tmp_path / "test", "Offline tasks")
    assert seen == ["Mesh", "Offline tasks"]


@pytest.mark.parametrize(
    ("command", "eligible"),
    [
        ("check", True),
        ("group status home", True),
        ("group check home mini transit", True),
        ("link status home mini", True),
        ("check --probe 0", False),
        ("link revoke home mini", False),
        ("group leave home", False),
        ("init mini", False),
        ("show", False),
    ],
)
def test_mesh_cli_shares_only_the_named_local_checks(monkeypatch, tmp_path, command, eligible):
    from contextlib import contextmanager

    from acp_gateway.cli import mesh
    from acp_gateway.cli.main import main
    from acp_gateway.connectors import mesh_identity, mesh_link_exchange, mesh_membership

    inside = False
    visits = []

    @contextmanager
    def bounded():
        nonlocal inside
        inside = True
        try:
            yield
        finally:
            inside = False

    class Stop(Exception):
        pass

    def observe(*args, **kw):
        visits.append(inside)
        raise Stop

    monkeypatch.setattr(mesh, "sys", SimpleNamespace(platform="win32"), raising=False)
    monkeypatch.setattr(acl, "mesh_read_checks", bounded, raising=False)
    for target, names in (
        (mesh_identity.MeshIdentity, ("current", "initialize")),
        (mesh_membership, ("status", "eligible", "leave")),
        (mesh_link_exchange, ("status", "revoke")),
    ):
        for name in names:
            monkeypatch.setattr(target, name, observe)
    cfg = tmp_path / "local.yaml"
    cfg.write_text("data_dir: ./temporary\n", encoding="utf-8")
    with pytest.raises(Stop):
        main(["--config", str(cfg), "mesh", *command.split()])
    assert visits == [eligible] and not inside


@pytest.mark.parametrize("stalled", [False, True])
def test_interrupted_mesh_batch_still_checks_other_pins_individually(
    tmp_path, monkeypatch, stalled
):
    if stalled:
        monkeypatch.setattr(acl, "_VERIFY_TIMEOUT", 1)
    failure = "time.sleep(8)" if stalled else "sys.exit(1)"
    children = fake_child(tmp_path, monkeypatch, failure, mode="--mesh-read")
    single = []

    def separate(args, **kw):
        assert children[0].poll() is not None
        assert children[0].stdin.closed and children[0].stdout.closed
        assert args == [sys.executable, "-I", str(Path(acl.__file__).absolute())]
        payload = json.loads(kw["input"])
        single.append(payload)
        if payload["files"] == [str(tmp_path / "bad")]:
            return SimpleNamespace(returncode=1)
        return SimpleNamespace(returncode=0, stdout='{"private":true}')

    monkeypatch.setattr(subprocess, "run", separate)
    with pytest.raises(ValueError, match="interrupted"), acl.mesh_read_checks():
        with pytest.raises(ValueError, match="timed out" if stalled else "private Windows ACLs"):
            acl.check_private_paths(
                [tmp_path / "a", tmp_path / "bad", tmp_path / "c"], purpose="Mesh"
            )
        mesh_path(tmp_path / "a")
        with pytest.raises(ValueError, match="private Windows ACLs"):
            mesh_path(tmp_path / "bad")
        mesh_path(tmp_path / "c")
    assert [r["files"] for r in single] == [[str(tmp_path / name)] for name in ("a", "bad", "c")]
    assert len(children) == 1 and children[0].poll() is not None


def test_interrupted_show_never_switches_to_individual_checks(tmp_path, monkeypatch):
    # SHOW may not resume an interrupted exchange, even on the next step.
    more = fake_child(tmp_path, monkeypatch, "sys.exit(1)")
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kw: pytest.fail("SHOW used another child")
    )
    with acl.offline_read_checks():
        with pytest.raises(ValueError):
            scoped(tmp_path / "lost", 0)
        with pytest.raises(ValueError, match="interrupted"):
            scoped(tmp_path / "another", 1)
    assert len(more) == 1 and more[0].poll() is not None


@pytest.mark.parametrize(
    "tail",
    [
        "complete",
        "close-first",
        "no-close",
        "second-close",
        "extra-byte",
        "unfinished",
        "too-large",
        "bad-json",
        "short-tag",
        "upper-tag",
        "non-string-tag",
        "limit",
        "over-limit",
        "denied",
    ],
)
def test_mesh_worker_requires_exact_close_and_eof(monkeypatch, tail):
    """Test the other end of the pipe, substituting only the native decision."""
    from io import BytesIO

    checked = []
    data = {"files": ["private-marker"], "directories": []}

    def verify(payload):
        checked.append(payload)
        if tail == "denied":
            raise ValueError("private-marker")

    def frame(tag, payload):
        return json.dumps([tag, payload]).encode() + b"\n"

    tag = "ab" * 16
    end = "cd" * 16
    item = frame(tag, data)
    finish = frame(end, None)
    count = {"close-first": 0, "limit": 16, "over-limit": 16}.get(tail, 1)
    suffix = {
        "no-close": b"",
        "second-close": finish + finish,
        "extra-byte": finish + b"x",
        "unfinished": finish[:-1],
        "too-large": b" " * 128 + finish,
        "bad-json": b"private-marker\n",
        "short-tag": frame(end[1:], None),
        "upper-tag": frame(end.upper(), None),
        "non-string-tag": frame(42, None),
        "over-limit": item + finish,
    }.get(tail, finish)
    ok = tail in ("complete", "limit")
    pipe = BytesIO(item * count + suffix)
    reply = BytesIO()
    monkeypatch.setattr(acl, "_READ_FRAME_LIMIT", 128)
    monkeypatch.setattr(acl, "_verify_paths", verify)
    monkeypatch.setattr(
        acl,
        "sys",
        SimpleNamespace(stdin=SimpleNamespace(buffer=pipe), stdout=SimpleNamespace(buffer=reply)),
    )
    assert acl._offline_read_main(mesh=True) == (0 if ok else 1)
    assert checked == [data] * count
    accepted = b"private " + tag.encode() + b"\n"
    response = accepted * count if tail != "denied" else b""
    if ok:
        response += b"closed " + end.encode() + b"\n"
    assert reply.getvalue() == response
