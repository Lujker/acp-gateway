"""Manage trusted neighbors offline. Only --probe opens network connections."""

import sys
from contextlib import nullcontext
from pathlib import Path

from acp_gateway.cli.console import print_line


def add_commands(commands):
    mesh = commands.add_parser("mesh", help="manage trusted connector routes")
    from acp_gateway.cli.mesh_group import add_commands as add_group
    from acp_gateway.cli.mesh_link import add_commands as add_link

    actions = mesh.add_subparsers(dest="mesh_action", required=True)
    add_group(actions)
    add_link(actions)
    init = actions.add_parser("init", help="create a private key and a public mesh certificate")
    init.add_argument(
        "computer_id", help="enrolled ID or the preconfigured leaf_id on a new computer"
    )
    actions.add_parser("show", help="show this computer's public identity and expiry")
    trust = actions.add_parser("trust", help="pin one neighbor's public mesh certificate")
    trust.add_argument("computer_id", help="neighbor's enrolled ID or configured leaf_id")
    trust.add_argument("certificate", type=Path, help="copy of the neighbor's identity.crt")
    trust.add_argument("--fingerprint", required=True, help="SHA-256 verified out of band")
    interfaces = actions.add_parser(
        "interfaces", help="list eligible LAN interface IDs without sending packets"
    )
    interfaces.add_argument(
        "--subnets",
        action="store_true",
        help="also print the exact IPv4 subnet for each eligible interface (no host addresses)",
    )
    lan = actions.add_parser("lan-key", help="manage a private discovery file for a pinned pair")
    lan.add_argument("computer_id", help="pinned neighbor ID")
    group = lan.add_mutually_exclusive_group()
    group.add_argument("--from-file", type=Path, help="import the pair file from a private folder")
    group.add_argument("--revoke", action="store_true", help="remove local discovery permission")
    check = actions.add_parser("check", help="validate mesh settings and identities locally")
    check.add_argument("--dispatcher-url", help="override the WSS location for the offline check")
    check.add_argument(
        "--probe",
        type=int,
        metavar="N",
        help="check one saved route over the network without logging in (0 direct)",
    )


def local_checks():
    """Only synchronous local diagnostics can share a Windows verifier."""
    if sys.platform == "win32":
        from acp_gateway.windows_acl import mesh_read_checks

        return mesh_read_checks()
    return nullcontext()


def run(cfg, args):
    if args.mesh_action == "link":
        from acp_gateway.cli.mesh_link import run as run_link

        return run_link(cfg, args)
    if args.mesh_action == "group":
        from acp_gateway.cli.mesh_group import run as run_group

        return run_group(cfg, args)

    if args.mesh_action == "interfaces":
        from acp_gateway.connectors.mesh_lan_links import inventory

        rows = inventory(subnets=args.subnets)
        for row in rows:
            print_line(row)
        if not rows:
            print_line("No unambiguous private IPv4 LAN interfaces.")
        return 0

    from acp_gateway.connectors.mesh_identity import MeshIdentity

    store = MeshIdentity(cfg.settings.resolved_data_dir())
    if args.mesh_action == "lan-key":
        from acp_gateway.connectors.mesh_lan_keys import install, revoke

        if args.revoke:
            revoke(store, args.computer_id)
            print_line("Discovery revoked locally. Existing TLS sessions may continue.")
        else:
            path = install(store, args.computer_id, source=args.from_file)
            print_line(f"Private discovery file: {path}")
            print_line("Keep private. Use a secure channel only with this pinned neighbor.")
        return 0
    if args.mesh_action == "trust":
        peer = store.trust(args.computer_id, args.certificate, args.fingerprint)
        print_line(f"Trusted neighbor {peer.computer} · SHA-256 {peer.fingerprint}")
        return 0
    if args.mesh_action != "check":
        current = (
            store.initialize(args.computer_id) if args.mesh_action == "init" else store.current()
        )
        _show_identity(store, current)
        return 0

    with local_checks() if args.probe is None else nullcontext():
        mesh, launch = _inspect(cfg, args, store)
    if args.probe is not None:
        from acp_gateway.cli.network_check import check_route

        return check_route(mesh, args.probe, launch.tls_fingerprint)
    print_line("Local settings OK. Network reachability was not tested.")
    return 0


def _show_identity(store, current):
    print_line(f"{current.computer} · SHA-256 {current.fingerprint}")
    print_line(f"Public certificate {store.public_path}")
    print_line(f"Valid until {current.expires.isoformat()}")


def _inspect(cfg, args, store):
    current = store.current()
    _show_identity(store, current)
    from acp_gateway.connectors.mesh import MeshNetwork

    config = cfg.settings.connector.mesh
    if config is None:
        raise ValueError("configure connector.mesh first")
    node = current.computer
    url = args.dispatcher_url
    launch = None
    if url is not None and args.probe is not None:
        raise ValueError("use --probe with the saved connection only")
    if url is None:
        from acp_gateway.connectors.launch import ConnectorLaunch

        launch = ConnectorLaunch.from_saved(cfg)
        if config.local_node(launch.computer_id) != node:
            raise ValueError("mesh identity differs from the saved computer ID")
        url = launch.dispatcher_url
        if launch.computer_id != node:
            print_line(f"Registered computer {launch.computer_id} · local leaf {node}")
    if config.leaf_id and config.leaf_id != node:
        raise ValueError("leaf_id differs from the local mesh certificate")
    inbound, outbound = config.neighbors(node)
    group_source = None
    grouped = config.group_pairs(node)
    if grouped:
        if launch is None:
            raise ValueError("use the saved connection to check a discovery group")
        from acp_gateway.connectors.control import read_credential
        from acp_gateway.connectors.mesh_group_lan import Source

        group_source = Source.bind(cfg, launch, read_credential(launch.token_file))
    mesh = MeshNetwork(
        config, store, launch.computer_id if launch else node, url, group_source=group_source
    )
    if mesh.discovery:
        for name in sorted(config.lan_peers(node)):
            mesh.discovery.require(name)
            if name in grouped:
                print_line(f"LAN discovery with pinned peer {name} · group {grouped[name][0]}")
            else:
                print_line(f"LAN discovery with pinned peer {name}")
        for interface in config.lan_interfaces:
            print_line(f"Interface {interface.name} · cost {interface.cost}")
    if config.relay_only:
        print_line("Role: relay only · no agent, shell, or remote management")
    print_line(f"[0] Direct WSS {mesh.url}")
    if config.route_selection == "quality":
        print_line("Fallbacks use recent local checks at reconnect. Probe numbers stay fixed.")
    if config.route_selection == "adaptive":
        print_line("Adaptive order after direct WSS fails. Probe numbers stay fixed.")
        if not config.probe_interval_seconds:
            print_line("Passive only. No background checks.")
    for number, path in enumerate(mesh.routes, 1):
        line = f"[{number}] Fallback " + " -> ".join(path)
        if config.route_selection == "adaptive":
            line += f" · cost {config.fallback_costs.get(path[1], 0)}"
        print_line(line)
    for path in config.paths:
        if path[0] != node:
            print_line("Relay " + " -> ".join(path))
    for peer in sorted(inbound | outbound):
        public = store.peer(peer)
        print_line(f"Peer {peer} · SHA-256 {public.fingerprint} · {public.expires.date()}")
    return mesh, launch
