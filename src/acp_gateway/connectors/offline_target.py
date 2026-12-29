"""An immutable local check target. No process boot or dialogue creation."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
from dataclasses import dataclass
from urllib.parse import urlsplit

from acp_gateway.connectors import offline
from acp_gateway.discovery.goose import probe_goose
from acp_gateway.discovery.hermes import HermesDiscoveryError, HermesEndpoint, read_endpoint
from acp_gateway.discovery.hermes_rpc import HermesRpcClient
from acp_gateway.storage.local_volume import is_local_volume


@dataclass(frozen=True, repr=False)
class Target:
    binding: bytes
    hermes: HermesEndpoint | None
    url: str
    pin: str | None
    secret: str | None


def resolve(cfg, owner, alias):
    """The owner chooses a configured alias on the PC. A peer can only use its ID."""
    try:
        if alias not in cfg.settings.connector.offline_agent_checks:
            raise ValueError
        profile = next(p for p in cfg.settings.agents if p.alias == alias)
        launch = offline.ConnectorLaunch.from_saved(cfg)
        key = offline.read_credential(launch.token_file)
        if offline.enrollment(launch, key)[1] != owner:
            raise ValueError
        hermes = secret = None
        if profile.backend == "remote" and profile.kind == "goose":
            parts = urlsplit(profile.url)
            if (
                not profile.uses_tls
                or not profile.tls_fingerprint
                or profile.allow_insecure_transport
                or parts.query
                or parts.fragment
                or "%" in (parts.hostname or "")
                or not ipaddress.ip_address(parts.hostname).is_loopback
                or any(c.isspace() for c in profile.url)
                or parts.port == 0
            ):
                raise ValueError
            if profile.secret_env:
                credential = cfg.secrets.get(profile.secret_env)
                if credential is None:
                    raise ValueError
                secret = credential.get_secret_value()
            identity = [secret]
        elif profile.backend == "hermes":
            settings = profile.hermes
            root = settings.lock_dir
            if root is None or not is_local_volume(root) or root.resolve() != root:
                raise ValueError
            hermes = read_endpoint(root, settings.role)
            if settings.profile not in hermes.profiles:
                raise ValueError
            identity = [hermes.pid, hermes.host, hermes.port, hermes.profiles, hermes.token]
        else:
            raise ValueError
        payload = json.dumps(
            [
                "acpgw.offline.agent-check.v1",
                owner.hex(),
                profile.model_dump(mode="json"),
                identity,
            ],
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        # The enrollment secret and the endpoint credentials never enter the journal.
        return Target(
            hmac.digest(key.encode(), payload, "sha256"),
            hermes,
            profile.url,
            profile.tls_fingerprint,
            secret,
        )
    except (ValueError, TypeError, OSError, StopIteration):
        raise ValueError(
            "check offline_agent_checks, enrollment and the local agent identity"
        ) from None


async def _observe(target):
    try:
        async with asyncio.timeout(4):
            if target.hermes is not None:
                async with await HermesRpcClient.connect(target.hermes, timeout=2) as client:
                    result = await client.call("ping")
                    return "reachable" if result.get("pong") is True else "incompatible"
            status = (
                await probe_goose(
                    target.url, secret=target.secret, fingerprint=target.pin, timeout=2
                )
            )["status"]
            return {
                "ready": "reachable",
                "offline": "unavailable",
                "auth-required": "auth-required",
            }.get(status, "incompatible")
    except HermesDiscoveryError as exc:
        return {"offline": "unavailable", "auth-required": "auth-required"}.get(
            exc.status, "incompatible"
        )
    except (OSError, ConnectionError, TimeoutError):
        return "unavailable"
    except Exception:
        # Never pass backend exceptions, paths or response fields to the other machine.
        return "incompatible"


def check(target):
    """Called from a CLI or the existing share worker, never from the control reader."""
    return asyncio.run(_observe(target))
