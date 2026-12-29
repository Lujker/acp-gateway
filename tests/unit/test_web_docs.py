"""Each CLI and configuration example in the browser guides must be usable offline."""

import re
import shlex
from pathlib import Path

import pytest
import yaml

from acp_gateway.cli.main import _build_parser
from acp_gateway.config import Settings

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("suffix", ["", ".ru"])
def test_webview_guides_are_self_contained(suffix):
    guide = ROOT / "docs" / "setup" / f"webview{suffix}.md"
    source = guide.read_text(encoding="utf-8")
    examples = re.findall(r"```yaml\n(.*?)```", source, re.S)
    assert len(examples) == 2
    web, policy = (Settings.model_validate(yaml.safe_load(t)) for t in examples)
    assert web.web.enabled and web.web.origin == "https://desk.example.org" and web.web.port == 8767
    assert "web" in policy.policy.approver_channels and "cli" in policy.policy.approver_channels
    parser = _build_parser()
    commands = re.findall("^acpgw (.+)$", source, re.M)
    assert len(commands) >= 9
    for cmd in commands:
        parser.parse_args(shlex.split(cmd))
    for url in re.findall(r"\]\(([^)]+)\)", source):
        if not url.startswith("https:"):
            assert (guide.parent / url.split("#")[0]).is_file()
    assert "127.0.0.1:8767" in source and "127.0.0.1:8765" not in source
