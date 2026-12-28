"""Keep the proxy examples aligned with both WebSocket endpoints."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy/docker"


@pytest.mark.parametrize(
    ("source", "upstream"),
    [
        ("deploy/docker/nginx-location.conf.example", "$acpgw_ingress"),
        ("docs/setup/vps-docker.ru.md", "$acpgw_ingress"),
        ("docs/setup/vps-native-hermes.ru.md", "127.0.0.1:18766"),
    ],
)
def test_proxy_keeps_exact_pairing_and_connector_paths_on_the_same_listener(source, upstream):
    config = yaml.safe_load((DEPLOY / "gateway.example.yaml").read_text(encoding="utf-8"))
    route = config["connector"]["connect_path"]
    snippet = (ROOT / source).read_text(encoding="utf-8")
    if source.endswith(".md"):
        [snippet] = re.findall(r"\x60{3}nginx\n(.*?)\n\x60{3}", snippet, re.S)
    locations = re.findall(r"^location\s*=\s*(/\S+)\s*\{([^}]+)}", snippet, re.M)
    assert sorted(name for name, _ in locations) == [route, route.rstrip("/") + "/pair"]
    assert len(re.findall(r"^\s*location\b", snippet, re.M)) == 2
    for _, block in locations:
        assert re.findall(r"proxy_pass\s+(\S+);", block) == ["http://" + upstream]
        if upstream.startswith("$"):
            assert f"set {upstream} acpgw-dispatcher:{config['connector']['port']};" in block
        assert "proxy_http_version 1.1;" in block
        assert "proxy_set_header Upgrade $http_upgrade;" in block
        assert re.search(r'proxy_set_header Connection ("upgrade"|\$connection_upgrade);', block)


def test_docker_tls_uses_the_two_exact_locations_and_keeps_a_catchall_404():
    model = yaml.safe_load((DEPLOY / "compose.nginx.yaml").read_text(encoding="utf-8"))
    mounts = model["services"]["nginx"]["volumes"]
    assert "./nginx-location.conf.example:/etc/nginx/acpgw-location.conf:ro" in mounts
    config = (DEPLOY / "nginx.conf.example").read_text(encoding="utf-8")
    assert "include /etc/nginx/acpgw-location.conf;" in config
    assert "location / { return 404; }" in config
    assert "proxy_pass" not in config
