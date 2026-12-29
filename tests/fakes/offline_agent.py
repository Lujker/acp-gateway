"""An explicit profile on a disposable, enrolled PC."""

import json

from acp_gateway.config import load_config
from fakes.offline import enrolled

BACKEND = "agent-profile-private-fixture-884b"
ALIAS = "lab"
SECRET_NAME = "ACPGW_TEST_OFFLINE_CHECK_GOOSE"
PIN = "8F" * 32


def settings(cfg, *, allow=True, changes=None, agent=None):
    raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    raw.setdefault("connector", {})["offline_agent_checks"] = [ALIAS] if allow else []
    raw["agents"] = [agent or raw["agents"][0] | (changes or {})]
    cfg.config_path.write_text(json.dumps(raw), encoding="utf-8")
    return load_config(cfg.config_path, cfg.env_file)


def setup(tmp, *, url="wss://127.0.0.1:1/acp", pin=PIN, allow=True, base=None, secret=BACKEND):
    cfg = base or enrolled(tmp)
    env = tmp / "probe.env"
    env.touch(mode=0o600)
    env.write_text(f"{SECRET_NAME}={secret}\n", encoding="utf-8")
    cfg = load_config(cfg.config_path, env)
    return settings(
        cfg,
        allow=allow,
        agent={
            "alias": ALIAS,
            "kind": "goose",
            "url": url,
            "default_cwd": "/private-agent-folder",
            "secret_env": SECRET_NAME,
            "tls_fingerprint": pin,
        },
    )
