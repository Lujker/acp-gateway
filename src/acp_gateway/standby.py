"""Opt-in local process standby. No heartbeat election, queue or job retry."""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from acp_gateway import __version__
from acp_gateway.config import AppConfig
from acp_gateway.process_watch import watch_process
from acp_gateway.standby_storage import check_directory, file_identity, guard_generation, set_guard
from acp_gateway.storage import Store
from acp_gateway.storage.db import DB_FILENAME


@dataclass(frozen=True)
class Ticket:
    generation: str
    pid: int
    proof: str = field(repr=False)

    def challenge(self, nonce: str) -> tuple[str, str]:
        """Independent domain labels keep a reflected request from proving readiness."""
        key = bytes.fromhex(self.proof)
        request = hmac.digest(key, b"standby " + nonce.encode("ascii"), "sha256").hex()
        answer = hmac.digest(key, b"primary " + nonce.encode("ascii"), "sha256").hex()
        return f"ACP-Standby {nonce}.{request}", answer


def _installation():
    if getattr(sys, "frozen", False):
        # A one-file executable gets a fresh extraction directory on each run.
        binary = Path(sys.executable).resolve(strict=True)
        info = binary.stat()
        return [str(binary), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
    return [sys.prefix, sys.executable, str(Path(__file__).resolve())]


def _ticket(config: AppConfig, generation: str, pid: int) -> Ticket:
    """Bind the in-memory proof to the effective installation, secrets and files."""
    from acp_gateway.daemon import owner_token

    directory = config.settings.resolved_data_dir()
    names = config.referenced_secret_names()
    data = {
        "standby": 1,
        "generation": generation,
        "pid": pid,
        "version": __version__,
        "install": _installation(),
        "directory": str(directory),
        "files": file_identity(directory),
        "sources": [str(p.resolve()) if p else None for p in (config.config_path, config.env_file)],
        "settings": config.settings.model_dump(mode="json"),
        "secrets": {
            name: value.get_secret_value() if (value := config.secrets.get(name)) else None
            for name in names
        },
    }
    mac = hmac.new(owner_token(config).get_secret_value().encode(), digestmod="sha256")
    mac.update(json.dumps(data, sort_keys=True, separators=(",", ":")).encode())
    listener = config.settings.connector
    if listener.enabled:
        for path in (listener.tls_cert, listener.tls_key):
            if path:
                mac.update(hmac.digest(mac.digest(), path.read_bytes(), "sha256"))
    return Ticket(generation, pid, mac.hexdigest())


def read_ticket(config: AppConfig) -> Ticket | None:
    """Enrollment is read-only and cannot create an initial database."""
    try:
        path = check_directory(config)
        marker = guard_generation(path)
        if not re.fullmatch(rb"[0-9a-f]{32}", marker):
            return None
        # Check before connecting, including in SQLite read-only mode.
        file_identity(path)
        uri = (path / DB_FILENAME).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
            row = conn.execute(
                "SELECT generation,pid FROM dispatcher_run WHERE slot=1 AND phase='ready'"
            ).fetchone()
            return _ticket(config, *row) if row and row[0].encode("ascii") == marker else None
    except (OSError, sqlite3.Error):
        raise ValueError("standby needs an existing local dispatcher database") from None


def verify_location(config: AppConfig, ticket: Ticket | None):
    """For promotion, prove identity before acquiring or creating any files."""
    try:
        directory = check_directory(config, create=ticket is None)
        if ticket is not None:
            current = _ticket(config, ticket.generation, ticket.pid)
            if not hmac.compare_digest(current.proof, ticket.proof) or guard_generation(
                directory
            ) != ticket.generation.encode("ascii"):
                raise ValueError("standby configuration, installation or files changed")
        return directory
    except OSError:
        raise ValueError("standby data directory or files unavailable") from None


class DispatcherRun:
    """The owner writes the shutdown intent while it still holds both locks."""

    def __init__(self, config: AppConfig, store: Store, guard: int, previous: Ticket | None):
        self._store = store
        self._guard = guard
        self.phase = "starting"
        self.role = "promoted" if previous else "primary"
        generation, pid = secrets.token_hex(16), os.getpid()
        store.claim_dispatcher(generation, pid, previous)
        self._ticket = _ticket(config, generation, pid)

    def confirm(self, authorization: bytes) -> str | None:
        if self.phase != "ready":
            return None
        match = re.fullmatch(rb"ACP-Standby ([0-9a-f]{32})\.[0-9a-f]{64}", authorization)
        if not match:
            return None
        expected, answer = self._ticket.challenge(match[1].decode("ascii"))
        return answer if hmac.compare_digest(expected.encode("ascii"), authorization) else None

    def _set(self, phase):
        if self.phase == "stopped" or self.phase == phase:
            return
        if phase == "ready":
            # Repair either half of a failed reservation first. A failed
            # resume must leave the guard or SQLite in the disarmed state.
            if self.phase == "maintenance":
                self._store.dispatcher_phase(self._ticket.generation, self.phase)
            set_guard(self._guard, self._ticket.generation)
            self._store.dispatcher_phase(self._ticket.generation, phase)
            self.phase = phase
        else:
            # Either record alone must veto promotion during a planned stop,
            # including when the other write fails.
            self.phase = phase
            try:
                set_guard(self._guard, None)
            finally:
                self._store.dispatcher_phase(self._ticket.generation, phase)

    def ready(self):
        self._set("ready")

    def maintenance(self):
        self._set("maintenance")

    def stop(self):
        self._set("stopped")


def _confirm(config: AppConfig, ticket: Ticket):
    from acp_gateway.cli.client import api_url

    # Even a reused listener port receives no owner token or reusable secret.
    url = api_url(config).replace("://localhost:", "://127.0.0.1:")
    challenge, expected = ticket.challenge(secrets.token_hex(16))
    with (
        httpx.Client(trust_env=False, follow_redirects=False, timeout=3) as client,
        client.stream(
            "POST", url + "/standby/check", headers={"Authorization": challenge}
        ) as response,
    ):
        if response.status_code != 204 or not hmac.compare_digest(
            response.headers.get("ACP-Standby", "").encode(), expected.encode()
        ):
            raise ValueError("standby enrollment declined by the active dispatcher")


def _wait_for_exit(exited):
    print("Standby armed. Waiting for the local dispatcher to exit.", flush=True)
    while not exited(500):
        pass


def wait_for_owner(config: AppConfig) -> Ticket | None:
    ticket = read_ticket(config)
    if ticket is None:
        raise ValueError("standby requires a ready primary dispatcher")
    if ticket.pid == os.getpid():
        raise ValueError("standby cannot watch the same process")
    with watch_process(ticket.pid) as exited:
        if exited(0):
            raise ValueError("primary dispatcher already exited")
        _confirm(config, ticket)
        if exited(0) or read_ticket(config) != ticket:
            raise ValueError("primary changed during standby enrollment")
        _wait_for_exit(exited)
    # A clean stop, maintenance or another winner all cancel enrollment.
    if guard_generation(config.settings.resolved_data_dir()) != ticket.generation.encode("ascii"):
        return None
    verify_location(config, ticket)
    return ticket if read_ticket(config) == ticket else None
