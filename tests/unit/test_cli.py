import os
import subprocess
import sys
import textwrap

import pytest

from acp_gateway.cli.main import main

SECRET = "cli-" + "secret-value-77"

CONFIG = textwrap.dedent(
    """
    agents:
      - alias: work
        title: Work Goose
        kind: goose
        url: wss://work-laptop.lan:3000/acp
        secret_env: AGENT_WORK_SECRET
        default_cwd: /home/user/work
    """
)


def test_entrypoint_does_not_map_extensions_needed_by_windows_maintenance():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import acp_gateway.cli.main; "
            "assert not any(name.startswith(('pydantic_core', 'cryptography')) "
            "for name in sys.modules)",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_help_is_readable_in_a_redirected_windows_terminal():
    result = subprocess.run(
        [sys.executable, "-m", "acp_gateway", "--help"],
        env={**os.environ, "PYTHONIOENCODING": "cp1251", "COLUMNS": "80", "NO_COLOR": "1"},
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    help_text = result.stdout.decode("cp1251")
    assert max(map(len, help_text.splitlines())) <= 80
    assert "acpgw setup" in help_text and "acpgw start" in help_text
    assert "acpgw connect" in help_text and "acpgw doctor" in help_text


@pytest.mark.parametrize("encoding", ["cp1252", "cp1251", "utf-8"])
def test_redirected_setup_and_check_support_non_native_paths(tmp_path, encoding):
    config_dir = tmp_path / "Данные 日本"
    env = {**os.environ, "PYTHONIOENCODING": encoding}
    for cmd in (
        ["setup", "--non-interactive", "--config-dir", str(config_dir)],
        [
            "--config",
            str(config_dir / "config.yaml"),
            "--env-file",
            str(config_dir / ".env"),
            "config",
            "check",
        ],
    ):
        result = subprocess.run(
            [sys.executable, "-m", "acp_gateway", *cmd],
            env=env,
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        text = result.stdout.decode(encoding)
        assert str(config_dir).encode(encoding, errors="backslashreplace").decode(encoding) in text
        for line in (config_dir / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith("ACPGW_"):
                assert line.split("=", 1)[1] not in text
    assert text.rstrip().endswith("ok")


def test_nested_help_has_no_unencodable_characters_or_hidden_worker_commands():
    from acp_gateway.cli.main import _build_parser

    def inspect_help(parser):
        help_text = parser.format_help()
        help_text.encode("cp1251")
        assert "__shell-worker" not in help_text and "__shell-supervisor" not in help_text
        for action in parser._actions:
            if isinstance(action.choices, dict):
                for subcommand in action.choices.values():
                    inspect_help(subcommand)

    inspect_help(_build_parser())


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith("acpgw ")


def test_config_check_ok_does_not_print_secrets(tmp_path, capsys):
    (tmp_path / "config.yaml").write_text(CONFIG)
    (tmp_path / ".env").write_text(f"AGENT_WORK_SECRET={SECRET}\n")

    assert (
        main(
            [
                "--config",
                str(tmp_path / "config.yaml"),
                "--env-file",
                str(tmp_path / ".env"),
                "config",
                "check",
            ]
        )
        == 0
    )

    out = capsys.readouterr().out
    assert "work [goose/remote] Work Goose" in out
    assert "AGENT_WORK_SECRET (set)" in out
    assert "trust-on-first-use" in out
    assert SECRET not in out


def test_config_check_fails_on_missing_secret(tmp_path, capsys):
    (tmp_path / "config.yaml").write_text(CONFIG)
    assert main(["--config", str(tmp_path / "config.yaml"), "config", "check"]) == 1
    assert "missing agent secrets: work: AGENT_WORK_SECRET" in capsys.readouterr().err


def test_config_check_reports_invalid_config(tmp_path, capsys):
    (tmp_path / "config.yaml").write_text("gateway:\n  host: 0.0.0.0\n")
    assert main(["--config", str(tmp_path / "config.yaml"), "config", "check"]) == 2
    assert "loopback" in capsys.readouterr().err


def test_config_check_missing_explicit_file(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "nope.yaml"), "config", "check"]) == 2
    assert "file not found" in capsys.readouterr().err


def test_paths(capsys):
    assert main(["paths"]) == 0
    assert "acp-gateway" in capsys.readouterr().out


def test_cli_ignores_untrusted_cwd_files_and_keeps_installed_defaults(tmp_path, capsys):
    platform = tmp_path / "platform-config"
    platform.mkdir()
    (platform / "config.yaml").write_text("gateway:\n  port: 9300\n")
    (platform / ".env").write_text(f"ACPGW_API_TOKEN={SECRET}\n")
    (tmp_path / "config.yaml").write_text(CONFIG)
    (tmp_path / ".env").write_text("ACPGW_API_TOKEN=untrusted-cwd-value\n")
    assert main(["config", "check"]) == 0
    output = capsys.readouterr().out
    assert "9300" in output and "0 configured" in output
    assert "work [goose/remote]" not in output and SECRET not in output


def test_quick_commands_do_not_import_network_or_configuration(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            textwrap.dedent(
                """
                import sys
                from acp_gateway.cli.main import main
                for argv in (["--help"], ["--version"], ["paths"], ["version", "--json"]):
                    try:
                        assert main(argv) == 0
                    except SystemExit as exc:
                        assert exc.code == 0
                    heavy = {"httpx", "structlog", "pydantic", "acp_gateway.config", "aiogram"}
                    loaded = heavy.intersection(sys.modules)
                    assert not loaded, (argv, sorted(loaded))
                """
            ),
        ],
        env={**os.environ, "PATH": str(tmp_path), "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_update_still_redacts_transport_errors_before_config_load(monkeypatch, capsys):
    import httpx

    from acp_gateway import installation

    def fail(_args):
        raise httpx.RequestError(f"request failed: token={SECRET}")

    monkeypatch.setattr(installation, "maintenance", fail)
    assert main(["update", "--check"]) == 1
    error = capsys.readouterr().err
    assert "request failed" in error
    assert SECRET not in error


def test_agent_package_defers_the_schema_but_keeps_all_public_imports():
    code = textwrap.dedent(
        """
        import sys
        import acp_gateway.agents as agents
        from acp_gateway.agents import AgentError, AgentUnavailable

        assert issubclass(AgentUnavailable, AgentError)
        assert set(agents.__all__) <= set(dir(agents))
        assert not hasattr(agents, "unknown_option")
        assert "acp_gateway.agents.client" not in sys.modules
        assert "acp" not in sys.modules

        from acp_gateway.agents import AgentClient
        from acp_gateway.agents import client, errors
        assert AgentClient is client.AgentClient is agents.AgentClient
        assert AgentUnavailable is errors.AgentUnavailable
        from acp_gateway.agents import *
        assert {k for k in agents.__all__ if k in globals()} == set(agents.__all__)
        for name in agents.__all__:
            module = errors if hasattr(errors, name) else client
            assert globals()[name] is getattr(module, name) is getattr(agents, name)
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr


def test_local_checks_do_not_import_the_agent_or_web_clients(tmp_path):
    cfg = tmp_path / "offline.yaml"
    cfg.write_text("connector:\n  public_url: dispatch.example.org\n", encoding="utf-8")
    code = textwrap.dedent(
        """
        import sys
        from types import SimpleNamespace
        from acp_gateway.cli.main import main

        def local(event, args):
            assert event not in {"socket.connect", "socket.sendto", "socket.getaddrinfo"}, event

        sys.addaudithook(local)
        sys.modules["ifaddr"] = SimpleNamespace(get_adapters=lambda: [])
        opts = ["--config", sys.argv[1]]
        for cmd in (
            ["config", "check"],
            ["addresses", "--json"],
            ["mesh", "interfaces", "--subnets"],
        ):
            assert main(opts + cmd) == 0
            imports = {
                "acp", "acp_gateway.agents.client", "httpx", "acp_gateway.connectors.control",
                "acp_gateway.connectors.mesh", "acp_gateway.connectors.mesh_identity",
            }
            loaded = sorted(imports.intersection(sys.modules))
            assert not loaded, (cmd, loaded)
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(cfg)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (["inbox", "--explain"], "no snapshot from the dispatcher"),
        (["inbox"], "the gateway API is unavailable"),
    ],
)
def test_configured_transport_error_stays_generic_without_revealing_the_request(
    tmp_path, monkeypatch, capsys, command, message
):
    import httpx

    from acp_gateway.cli import inbox

    def fail(_cfg, _args):
        raise httpx.RequestError(f"request failed: token={SECRET}")

    cfg = tmp_path / "local.yaml"
    cfg.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(inbox, "run", fail)
    assert main(["--config", str(cfg), *command]) == 1
    streams = capsys.readouterr()
    assert message in streams.err
    assert not streams.out and SECRET not in streams.err
