"""Confirmed human update operations and a local, durable executor mailbox."""

import asyncio
import re
import sqlite3
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4

from acp_gateway.agents.errors import AgentError
from acp_gateway.connectors.protocol import UpdateOperation, UpdateRequest
from acp_gateway.core import GatewayError
from acp_gateway.update_delivery import official_image
from acp_gateway.update_journal import ACTIVE, TERMINAL, Journal, read_operation, read_worker
from acp_gateway.updates import editable_connector, installation_report


def public_operation(row):
    return UpdateOperation(operation=UUID(row["id"]), status=row["status"], reason=row["reason"])


class LocalUpdates:
    def __init__(self, config, *, role, target, idle_check=None, activity_status=None):
        self.config, self.role, self.target = config, role, target
        self.idle_check = idle_check
        self.activity_status = activity_status
        root = config.settings.updates.spool_dir or (
            config.settings.resolved_data_dir() / "update-spool"
        )
        self.path = root / "operations.db"

    def git_scope(self):
        from acp_gateway.remote_update_worker import git_scope

        if not self.config.config_path or not self.config.env_file:
            return None
        return git_scope(Path(sys.prefix).parent, self.config.config_path, self.config.env_file)

    def _worker_state(self, worker, backend=None):
        if not isinstance(worker, dict) or not worker.get("published"):
            return "worker_stopped"
        if (
            worker.get("role") != self.role
            or worker.get("target") != self.target
            or worker.get("backend") not in {"uv", "docker", "git"}
            or (
                worker.get("backend") == "git"
                and (
                    self.role != "connector"
                    or not worker.get("scope")
                    or worker["scope"] != self.git_scope()
                )
            )
            or (backend is not None and worker.get("backend") != backend)
        ):
            return "scope_mismatch"
        published = worker.get("published")
        if type(published) not in {int, float} or not 0 <= time.time() - published <= 10:
            return "heartbeat_stale"
        return "ready"

    def readiness(self, backend=None):
        if not self.config.settings.updates.enabled:
            return "disabled"
        if not self.path.is_file():
            return "not_provisioned"
        try:
            return self._worker_state(read_worker(self.path), backend)
        except (OSError, ValueError, sqlite3.Error):
            return "unknown"

    def available(self, backend=None):
        return self.readiness(backend) == "ready"

    def report(self):
        report = installation_report(role=self.role)
        if self.role == "connector" and editable_connector(report):
            return report.model_copy(update={"can_update": self.available("git")})
        supported = report.platform in {"linux", "win32"} and (
            report.manager == "docker" or (report.manager == "uv" and report.source == "registry")
        )
        backend = "docker" if report.manager == "docker" else "uv"
        return report.model_copy(update={"can_update": supported and self.available(backend)})

    def _allows(self, worker, version):
        if not isinstance(worker, dict):
            return False
        if worker.get("backend") == "uv":
            return True
        if worker.get("backend") == "git":
            return self._worker_state(worker, "git") == "ready"
        return worker.get("backend") == "docker" and (
            version in worker.get("versions", [])
            or (worker.get("delivery") == "official" and official_image(version) is not None)
        )

    def version_allowed(self, version):
        try:
            return self._allows(read_worker(self.path), version)
        except (OSError, ValueError, sqlite3.Error):
            return False

    def idle_reason(self):
        if self.idle_check is None:
            return ""
        try:
            if self.idle_check():
                return ""
            if self.activity_status is None:
                return "busy"
            from acp_gateway.connectors.maintenance import activity_reason

            return {
                "uncertain": "activity_uncertain",
                "reserved": "maintenance_reserved",
                "unsupported": "agent_unsupported",
                "unknown": "activity_unknown",
            }.get(activity_reason(self.activity_status()), "busy")
        except Exception:
            return "activity_unknown"

    @staticmethod
    def _existing(row, request):
        if row is None:
            return UpdateOperation(operation=request.operation, status="not_found")
        if (row["actor"], row["version"], row["current_version"]) != (
            request.actor,
            request.target_version,
            request.current_version,
        ):
            return UpdateOperation(operation=request.operation, status="failed", reason="conflict")
        return public_operation(row)

    async def request_async(self, request):
        # The gateway core and LocalShell own SQLite connections on this event loop.
        # Only the independent mailbox and registry access belong on a worker thread.
        activity = self.idle_reason() if request.action == "execute" else None
        return await asyncio.to_thread(self.request, request, activity=activity)

    def request(self, request, *, activity=None):
        if request.action == "status":
            return self._existing(read_operation(self.path, request.operation), request)
        journal = Journal(self.path)
        try:
            try:
                row = journal.get(request.operation)
            except ValueError:
                row = None
            if row is not None:
                return self._existing(row, request)
            reason = ""
            try:
                worker = journal.worker()
            except (ValueError, sqlite3.Error):
                worker = None
            binding = str(request.epoch)
            if isinstance(worker, dict) and worker.get("backend") == "git":
                binding = f"git:{worker.get('scope')}:{binding}"
            if not self.config.settings.updates.enabled:
                reason = "disabled"
            elif not 0 < request.expires - time.time() <= 300:
                reason = "expired"
            elif self._worker_state(worker) != "ready":
                reason = "worker_stopped"
            else:
                reason = self.idle_reason() if activity is None else activity
                try:
                    if not reason and not self._allows(worker, request.target_version):
                        reason = "version_not_allowed"
                except (OSError, ValueError, sqlite3.Error):
                    reason = "version_not_allowed"
                if not reason and request.expires <= time.time():
                    reason = "expired"
            try:
                row = journal.create(
                    key=request.operation,
                    actor=request.actor,
                    role=self.role,
                    target=self.target,
                    version=request.target_version,
                    current_version=request.current_version,
                    binding=binding,
                    expires=request.expires,
                    status="failed" if reason else "queued",
                )
            except sqlite3.IntegrityError:
                try:
                    existing = journal.get(request.operation)
                except ValueError:
                    existing = journal.create(
                        key=request.operation,
                        actor=request.actor,
                        role=self.role,
                        target=self.target,
                        version=request.target_version,
                        current_version=request.current_version,
                        binding=str(request.epoch),
                        expires=request.expires,
                        status="failed",
                    )
                    journal.transition(existing["id"], ("failed",), "failed", "busy")
                return self._existing(journal.get(existing["id"]), request)
            if reason:
                journal.transition(row["id"], ("failed",), "failed", reason)
            return public_operation(journal.get(row["id"]))
        finally:
            journal.close()


class UpdateService:
    def __init__(self, inventory, journal, local):
        self.inventory, self.journal, self.local = inventory, journal, local
        self._dispatching = set()

    async def _target(self, role, target):
        if role == "dispatcher" and target == "dispatcher":
            return await asyncio.to_thread(self.local.report), "local"
        dispatcher = self.inventory.dispatcher
        if role != "connector" or dispatcher is None:
            raise GatewayError("Компьютер недоступен для обновления.")
        report = await dispatcher.update_info(target)
        registration = dispatcher.active.get(target)
        if registration is None or not registration.relay.update_operations:
            raise GatewayError("Коннектор не поддерживает удалённое обновление.")
        return report, f"{registration.connection_id}:{registration.generation}"

    async def prepare(self, actor, role, target):
        version = self.inventory.latest
        if not version or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise GatewayError("Сначала проверьте доступную stable версию в /updates.")
        report, binding = await self._target(role, target)
        if report is None or not report.can_update:
            raise GatewayError("Обновление не включено локально или отдельный updater не запущен.")
        available, _ = await self.inventory.available_version(report)
        if available != version:
            raise GatewayError(
                "Опубликованный артефакт этой версии для выбранной установки недоступен."
            )
        if role == "dispatcher" and not await asyncio.to_thread(
            self.local.version_allowed, version
        ):
            raise GatewayError("Эта версия ещё не подготовлена в локальной политике updater.")
        from packaging.version import Version

        if Version(version) <= Version(report.installed_version):
            raise GatewayError("Более новой stable версии нет.")
        try:
            return self.journal.create(
                actor=actor,
                role=role,
                target=target,
                version=version,
                current_version=report.installed_version,
                binding=binding,
                expires=time.time() + 300,
            )
        except sqlite3.IntegrityError:
            raise GatewayError(
                "Для этого компьютера уже есть операция. Откройте историю обновлений."
            ) from None

    def owned(self, actor, key):
        try:
            return self.journal.get(key, actor=actor)
        except ValueError:
            raise GatewayError("Эта операция обновления недоступна вашему чату.") from None

    def cancel(self, actor, key):
        row = self.owned(actor, key)
        self.journal.transition(row["id"], ("awaiting_confirmation",), "cancelled")
        return self.owned(actor, key)

    def _request(self, row, action):
        return UpdateRequest(
            epoch=uuid4(),
            request=uuid4(),
            operation=UUID(row["id"]),
            action=action,
            actor=row["actor"],
            target_version=row["version"],
            current_version=row["current_version"],
            expires=float(row["expires"]),
        )

    async def _dispatch(self, row, action):
        request = self._request(row, action)
        if row["role"] == "dispatcher":
            return await self.local.request_async(request)
        return await self.inventory.dispatcher.update_operation(
            row["target"], row["binding"], request
        )

    def _save_result(self, row, result):
        if result.operation.hex != row["id"]:
            raise ValueError("Update operation response mismatch")
        status, reason = result.status, result.reason
        if status in {"awaiting_confirmation", "dispatching"}:
            raise ValueError("Invalid executor operation state")
        if status == "not_found":
            status, reason = "unknown", "unknown"
        self.journal.transition(row["id"], ACTIVE, status, reason)

    async def confirm(self, actor, key):
        row = self.owned(actor, key)
        if row["status"] != "awaiting_confirmation":
            return row
        if row["expires"] <= time.time():
            self.journal.transition(row["id"], ("awaiting_confirmation",), "cancelled", "expired")
            return self.owned(actor, key)
        report, binding = await self._target(row["role"], row["target"])
        if row["expires"] <= time.time():
            self.journal.transition(row["id"], ("awaiting_confirmation",), "cancelled", "expired")
            return self.owned(actor, key)
        if (
            binding != row["binding"]
            or report is None
            or not report.can_update
            or report.installed_version != row["current_version"]
        ):
            self.journal.transition(row["id"], ("awaiting_confirmation",), "cancelled", "stale")
            return self.owned(actor, key)
        if self.journal.transition(row["id"], ("awaiting_confirmation",), "dispatching"):
            self._dispatching.add(row["id"])
            try:
                self._save_result(row, await self._dispatch(row, "execute"))
            except (AgentError, OSError, ValueError, sqlite3.Error, BufferError):
                self.journal.transition(row["id"], ("dispatching",), "unknown", "unknown")
            finally:
                self._dispatching.discard(row["id"])
        return self.owned(actor, key)

    async def status(self, actor, key):
        row = self.owned(actor, key)
        # A concurrent status lookup can reach the mailbox before the first
        # execute request. After a restart there is no in-flight call to wait for.
        if row["id"] in self._dispatching:
            return row
        if row["status"] not in TERMINAL and row["status"] != "awaiting_confirmation":
            try:
                self._save_result(row, await self._dispatch(row, "status"))
            except (AgentError, OSError, ValueError, sqlite3.Error, BufferError):
                self.journal.transition(row["id"], ACTIVE, "unknown", "unknown")
        return self.owned(actor, key)
