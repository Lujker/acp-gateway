"""Read-only private ACL preflight in a bounded, disposable native child."""

import json
import struct
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

# Preserve the old verifier deadline. A native call is never made in the parent:
# even local filesystem security APIs can stall and a thread cannot cancel them.
_VERIFY_TIMEOUT = 10
_CLEANUP_TIMEOUT = 1
# pythonw.exe is a GUI-subsystem program: without this flag Windows shows the
# "working in background" cursor for every verifier child it starts.
_STARTF_FORCEOFFFEEDBACK = 0x00000080


def _startupinfo():
    if not hasattr(subprocess, "STARTUPINFO"):
        return None
    info = subprocess.STARTUPINFO()
    info.dwFlags |= _STARTF_FORCEOFFFEEDBACK
    return info


def _verify_paths(payload):
    # Lazy imports keep this standalone module usable on non-Windows callers and
    # in the updater's copied support files. Only the child enters native APIs.
    import win32api
    import win32con
    import win32security

    with closing(
        win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    ) as token:
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    allowed = {
        win32security.ConvertSidToStringSid(sid),
        "S-1-5-18",
        "S-1-5-32-544",
    }
    readers = allowed | {"S-1-3-4"}
    for paths, directory in ((payload["files"], False), (payload["directories"], True)):
        for path in paths:
            attributes = win32api.GetFileAttributes(path)
            if attributes & win32con.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("Reparse point")
            descriptor = win32security.GetNamedSecurityInfo(
                path,
                win32security.SE_FILE_OBJECT,
                win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
            )
            owner = win32security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
            if owner not in allowed:
                raise ValueError("Untrusted owner")
            dacl = descriptor.GetSecurityDescriptorDacl()
            control, _revision = descriptor.GetSecurityDescriptorControl()
            if not control & win32security.SE_DACL_PRESENT or dacl is None:
                raise ValueError("Absent or null DACL")
            if not dacl.IsValid():
                raise ValueError("Invalid DACL")
            container = bool(attributes & win32con.FILE_ATTRIBUTE_DIRECTORY)
            for rights, trustee in _access_rules(bytes(memoryview(descriptor)), container):
                if win32security.ConvertSidToStringSid(win32security.SID(trustee)) in readers:
                    continue
                if (not directory and rights != 0) or (directory and rights & 852310):
                    raise ValueError("Public ACL")


def _access_rules(data, container):
    """Match .NET CommonObjectSecurity's GetAccessRules(true, true, SID).

    CommonAcl drops meaningless inherit-only ACEs; GetRules considers CommonAce
    only (including callbacks), NOT ObjectAce. This mirrors the saved oracle,
    not an effective-access calculation. Callback conditions are not evaluated:
    their Allow masks are checked conservatively, just like PowerShell.
    pywin32 GetAce cannot decode callback ACEs, so parse their documented binary
    layout from the validated, self-relative descriptor, with explicit bounds.
    """
    if len(data) < 20 or not struct.unpack_from("<H", data, 2)[0] & 0x8000:
        raise ValueError("Invalid self-relative descriptor")
    offset = struct.unpack_from("<I", data, 16)[0]
    if offset < 20 or offset + 8 > len(data):
        raise ValueError("Invalid DACL offset")
    _revision, _reserved, size, count, _reserved2 = struct.unpack_from("<BBHHH", data, offset)
    end = offset + size
    if size < 8 or end > len(data):
        raise ValueError("Invalid DACL size")
    cursor = offset + 8
    for _index in range(count):
        if cursor + 4 > end:
            raise ValueError("Invalid ACE header")
        kind, flags, length = struct.unpack_from("<BBH", data, cursor)
        if length < 4 or length % 4 or cursor + length > end:
            raise ValueError("Invalid ACE size")
        ace = data[cursor : cursor + length]
        cursor += length
        if kind not in range(22):
            raise ValueError("Unsupported ACE type")
        # Only access-allowed CommonAce entries become Allow access rules in
        # .NET; all deny/audit/object ACEs are ignored by the SCRIPT's loop.
        if kind not in (0, 9):
            continue
        if len(ace) < 16:
            raise ValueError("Truncated Allow ACE")
        rights = struct.unpack_from("<I", ace, 4)[0]
        sid_end = 16 + ace[9] * 4
        if ace[8] != 1 or sid_end > len(ace):
            raise ValueError("Invalid SID")
        if flags & 0x08 and (not container or not flags & 0x03):
            continue
        yield rights, ace[8:sid_end]


def _verify_child(payload, connection):
    try:
        _verify_paths(payload)
        connection.send_bytes(b"private")
    except Exception:
        # Neither native diagnostics nor input-dependent messages cross IPC.
        return
    finally:
        connection.close()


def _verifier_main():
    try:
        _verify_paths(json.load(sys.stdin))
    except Exception:
        return 1
    print('{"private":true}')
    return 0


# An authenticated SHOW on the desktop needs three decisions separated by
# taking the lease and reloading local policy. Only share interpreter startup.
# Each decision still reads the current token, attributes, owner and DACL.
_READ_STEPS = ("Offline tasks", "Offline tasks", "Computer credential")
# Local preflights check a pair of paths. A mesh diagnostic can also
# inspect several credentials and pins in the same synchronous invocation.
# Stop sharing startup after this many native calls. Additional checks
# use the ordinary one-shot path, as do all other purposes.
_MESH_READ_LIMIT = 16
_MESH_PURPOSES = frozenset({"Mesh", "Offline tasks", "Computer credential"})
_READ_FRAME_LIMIT = 4 * 1024 * 1024
_scope = threading.local()


def _offline_read_main(*, mesh=False):
    # SHOW always has three requests. Other local reads end with a separate
    # close frame and EOF, since the total number of checks can vary.
    try:
        for index in range(_MESH_READ_LIMIT + 1 if mesh else len(_READ_STEPS)):
            frame = sys.stdin.buffer.readline(_READ_FRAME_LIMIT + 1)
            if len(frame) > _READ_FRAME_LIMIT or not frame.endswith(b"\n"):
                return 1
            ticket, payload = json.loads(frame)
            if (
                not isinstance(ticket, str)
                or len(ticket) != 32
                or bytes.fromhex(ticket).hex() != ticket
            ):
                return 1
            if mesh:
                if payload is None:
                    if not index or sys.stdin.buffer.read(1):
                        return 1
                    sys.stdout.buffer.write(b"closed " + ticket.encode("ascii") + b"\n")
                    sys.stdout.buffer.flush()
                    return 0
                if index == _MESH_READ_LIMIT:
                    return 1
            _verify_paths(payload)
            # Echo only the parent's fresh correlation tag. No paths or native errors.
            sys.stdout.buffer.write(b"private " + ticket.encode("ascii") + b"\n")
            sys.stdout.buffer.flush()
    except Exception:
        return 1
    return 0


class _ReadVerifier:
    def __init__(self, timeout, *, mesh=False):
        self.mesh = mesh
        self.end = time.perf_counter() + min(timeout, _VERIFY_TIMEOUT)
        self.step = 0
        self.child = None
        self.io = None

    def accepts(self, purpose):
        if self.step is None:
            # The pin loader isolates a rejected batch by checking each
            # certificate separately. Keep the report failed, but give each
            # subsequent check a fresh verifier, independent of the bad pin.
            if self.mesh:
                return False
            raise ValueError("Windows discovery ACL verification interrupted")
        if self.mesh:
            return self.step < _MESH_READ_LIMIT and purpose in _MESH_PURPOSES
        return self.step < len(_READ_STEPS) and purpose == _READ_STEPS[self.step]

    def check(self, payload, purpose):
        import os

        step, self.step = self.step, None  # Any error invalidates the whole exchange.
        # SHOW has a shared deadline. Other local reads keep the per-check
        # limit so time spent outside the child cannot expire a valid pin.
        end = time.perf_counter() + _VERIFY_TIMEOUT if self.mesh else self.end
        if time.perf_counter() >= end:
            raise ValueError("Windows discovery ACL verification timed out")
        ticket = os.urandom(16).hex()
        frame = json.dumps([ticket, payload]).encode("ascii") + b"\n"
        if len(frame) > _READ_FRAME_LIMIT:
            raise ValueError("Windows discovery ACL request too large")
        finish = self.mesh and payload is None
        last = finish if self.mesh else step == len(_READ_STEPS) - 1
        if self.child is None:
            mode = "--mesh-read" if self.mesh else "--offline-read"
            try:
                self.child = subprocess.Popen(  # noqa: S603 — fixed isolated module, private pipes
                    [sys.executable, "-I", str(Path(__file__).absolute()), mode],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    bufsize=0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    startupinfo=_startupinfo(),
                )
            except OSError:
                raise ValueError("Windows discovery ACL verifier could not be started") from None
        child = self.child
        expected = (b"closed " if finish else b"private ") + ticket.encode("ascii") + b"\n"
        confirmed = threading.Event()

        def exchange():
            # Either end can block, even a write during child startup. The
            # caller owns the deadline and can kill just this verifier.
            try:
                if child.stdin.write(frame) != len(frame):
                    return
                if last:
                    child.stdin.close()
                if child.stdout.readline(len(expected) + 1) != expected:
                    return
                if last and child.stdout.read(1):
                    return
                confirmed.set()
            except (OSError, ValueError):
                return

        self.io = threading.Thread(target=exchange, daemon=True)
        try:
            self.io.start()
        except RuntimeError:
            raise ValueError("Windows discovery ACL verifier could not be started") from None
        self.io.join(timeout=max(0, end - time.perf_counter()))
        if self.io.is_alive() or time.perf_counter() >= end:
            raise ValueError("Windows discovery ACL verification timed out")
        if not confirmed.is_set():
            raise ValueError(f"{purpose} files must have private Windows ACLs")
        if last:
            try:
                status = child.wait(timeout=max(0, end - time.perf_counter()))
            except subprocess.TimeoutExpired:
                raise ValueError("Windows discovery ACL verification timed out") from None
            if status != 0 or time.perf_counter() >= end:
                raise ValueError(f"{purpose} files must have private Windows ACLs")
        self.step = step + 1

    def finish(self):
        if self.mesh and self.step != 0:
            # Even a caller that translated a failed check into an empty
            # result cannot report a clean diagnostic after an interrupted read.
            if self.step is None:
                raise ValueError("Windows discovery ACL verification interrupted")
            self.check(None, "Mesh")

    def close(self):
        if self.child is None:
            return
        try:
            with closing(self.child.stdin), closing(self.child.stdout):
                try:
                    if self.child.poll() is None:
                        self.child.kill()
                        self.child.wait(timeout=_CLEANUP_TIMEOUT)
                finally:
                    if self.io is not None and self.io.is_alive():
                        self.io.join(timeout=_CLEANUP_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("Windows discovery ACL verification cleanup failed") from None
        self.child = None
        self.io = None


def offline_read_checks(*, timeout=_VERIFY_TIMEOUT):
    """Only for the synchronous SHOW worker. No state persists across requests."""
    return _read_checks(timeout, mesh=False)


def mesh_read_checks():
    """Only for one synchronous local mesh diagnostic, never a relay or probe."""
    return _read_checks(_VERIFY_TIMEOUT, mesh=True)


def preflight_checks():
    """Share only startup during one synchronous journal or identity preflight."""
    # A surrounding SHOW or CLI check already owns the verifier and its
    # deadline. Do not mask an interrupted exchange by starting another one.
    if sys.platform != "win32" or getattr(_scope, "read", None) is not None:
        return nullcontext()
    return _read_checks(_VERIFY_TIMEOUT, mesh=True)


@contextmanager
def _read_checks(timeout, *, mesh):
    if getattr(sys, "frozen", False):
        yield
        return
    if getattr(_scope, "read", None) is not None:
        raise ValueError("Nested Windows ACL read")
    verifier = _scope.read = _ReadVerifier(timeout, mesh=mesh)
    try:
        yield
        verifier.finish()
    finally:
        del _scope.read
        verifier.close()


def check_private_paths(files, *, directories=(), purpose="Hermes discovery"):
    payload = {
        "files": [str(path) for path in files],
        "directories": [str(path) for path in directories],
    }
    if getattr(sys, "frozen", False):
        # Bundled executables are not Python interpreters. Their existing
        # freeze_support entry can spawn the same fixed native verifier target.
        _check_spawn_paths(payload, purpose)
        return
    read = getattr(_scope, "read", None)
    if read is not None and read.accepts(purpose):
        try:
            read.check(payload, purpose)
        finally:
            if read.mesh and read.step is None:
                read.close()
        return
    try:
        # A standalone fixed entry avoids re-importing the application's main
        # module (multiprocessing spawn measured too slow for IPC freshness).
        # -I ignores PYTHONPATH, user site and cwd; no requested path is code.
        result = subprocess.run(  # noqa: S603 — fixed interpreter/module; JSON stdin
            [sys.executable, "-I", str(Path(__file__).absolute())],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_VERIFY_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            startupinfo=_startupinfo(),
        )
    except subprocess.TimeoutExpired:
        raise ValueError("Windows discovery ACL verification timed out") from None
    except OSError:
        raise ValueError("Windows discovery ACL verifier could not be started") from None
    if result.returncode:
        raise ValueError(f"{purpose} files must have private Windows ACLs")
    try:
        response = json.loads(result.stdout)
        if not isinstance(response, dict) or response.get("private") is not True:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError(
            "Windows discovery ACL verification returned an invalid response"
        ) from None


def _check_spawn_paths(payload, purpose):
    import multiprocessing

    # Explicit spawn also works with the binary entry's freeze_support(), and
    # does not inherit unrelated open handles or rely on a global start method.
    context = multiprocessing.get_context("spawn")
    receive, send = context.Pipe(duplex=False)
    child = context.Process(target=_verify_child, args=(payload, send), daemon=True)
    started = False
    try:
        deadline = time.monotonic() + _VERIFY_TIMEOUT
        child.start()
        started = True
        send.close()
        if not receive.poll(max(0, deadline - time.monotonic())):
            raise ValueError("Windows discovery ACL verification timed out")
        # The fixed child writes one tiny frame only after all native calls have
        # finished. No pickle response, streaming output or input-dependent text.
        if receive.recv_bytes(maxlength=7) != b"private":
            raise ValueError("Windows discovery ACL verification returned an invalid response")
        child.join(timeout=max(0, min(_CLEANUP_TIMEOUT, deadline - time.monotonic())))
        if child.is_alive() or child.exitcode != 0 or time.monotonic() > deadline:
            raise ValueError("Windows discovery ACL verification timed out")
    except (OSError, EOFError):
        raise ValueError(f"{purpose} files must have private Windows ACLs") from None
    finally:
        receive.close()
        send.close()
        if started:
            if child.is_alive():
                child.terminate()
                child.join(timeout=_CLEANUP_TIMEOUT)
            if child.is_alive():
                child.kill()
                child.join(timeout=_CLEANUP_TIMEOUT)
            if not child.is_alive():
                child.close()
        else:
            child.close()


def ensure_private_directory(directory: Path) -> None:
    """Create only missing directories; validate existing ACLs without repairing them."""
    if not directory.is_absolute():
        raise ValueError("Private Windows directories require absolute paths")
    missing = []
    current = directory
    while not current.exists():
        if current.is_symlink():
            raise ValueError("Private Windows directories cannot be links")
        missing.append(current)
        current = current.parent
    check_private_paths([], directories=[current], purpose="Gateway setup")
    if not missing:
        # Owned runtime/config directories also contain future secret files:
        # reject public read inheritance, not just public write access.
        check_private_paths([current], purpose="Gateway setup")
    for path in reversed(missing):
        path.mkdir(mode=0o700)
        check_private_paths([path], purpose="Gateway setup")


if __name__ == "__main__":
    if sys.argv[1:] == ["--offline-read"]:
        raise SystemExit(_offline_read_main())
    if sys.argv[1:] == ["--mesh-read"]:
        raise SystemExit(_offline_read_main(mesh=True))
    raise SystemExit(_verifier_main())
