"""Offline local setup for connector neighbors. No dispatcher or peer access."""

from pathlib import Path

from acp_gateway.cli.console import print_line


def add_commands(commands):
    mesh = commands.add_parser("mesh", help="manage trusted connector routes offline")
    actions = mesh.add_subparsers(dest="mesh_action", required=True)
    init = actions.add_parser("init", help="create a private key and a public mesh certificate")
    init.add_argument(
        "computer_id", help="enrolled ID or the preconfigured leaf_id on a new computer"
    )
    actions.add_parser("show", help="show this computer's public identity and expiry")
    trust = actions.add_parser("trust", help="pin one neighbor's public mesh certificate")
    trust.add_argument("computer_id", help="neighbor's enrolled ID or configured leaf_id")
    trust.add_argument("certificate", type=Path, help="copy of the neighbor's identity.crt")
    trust.add_argument("--fingerprint", required=True, help="SHA-256 verified out of band")
    check = actions.add_parser("check", help="validate local mesh settings and identities offline")
    check.add_argument("--dispatcher-url", help="override the saved WSS location for this check")


def run(cfg, args):
    from acp_gateway.connectors.addresses import public_endpoint
    from acp_gateway.connectors.mesh_identity import MeshIdentity

    store = MeshIdentity(cfg.settings.resolved_data_dir())
    if args.mesh_action == "trust":
        peer = store.trust(args.computer_id, args.certificate, args.fingerprint)
        print_line(f"Trusted neighbor {peer.computer} · SHA-256 {peer.fingerprint}")
        return 0
    current = store.initialize(args.computer_id) if args.mesh_action == "init" else store.current()
    print_line(f"{current.computer} · SHA-256 {current.fingerprint}")
    print_line(f"Public certificate {store.public_path}")
    print_line(f"Valid until {current.expires.isoformat()}")
    if args.mesh_action != "check":
        return 0

    config = cfg.settings.connector.mesh
    if config is None:
        raise ValueError("configure connector.mesh first")
    node = current.computer
    url = args.dispatcher_url
    if url is None:
        from acp_gateway.connectors.launch import ConnectorLaunch

        launch = ConnectorLaunch.from_saved(cfg)
        if config.local_node(launch.computer_id) != node:
            raise ValueError("mesh identity differs from the saved computer ID")
        url = launch.dispatcher_url
        if launch.computer_id != node:
            print_line(f"Registered computer {launch.computer_id} · local leaf {node}")
    endpoint = public_endpoint(url, "/connect")
    if config.leaf_id and config.leaf_id != node:
        raise ValueError("leaf_id differs from the local mesh certificate")
    inbound, outbound = config.neighbors(node)
    routes = config.routes(node)
    store.contexts(node, inbound, outbound)
    print_line(f"Direct WSS {endpoint}")
    for path in routes:
        print_line("Fallback " + " -> ".join(path))
    for path in config.paths:
        if path[0] != node:
            print_line("Relay " + " -> ".join(path))
    for peer in sorted(inbound | outbound):
        public = store.peer(peer)
        print_line(f"Peer {peer} · SHA-256 {public.fingerprint} · {public.expires.date()}")
    print_line("Local settings OK. Network reachability was not tested.")
    return 0
