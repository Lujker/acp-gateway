"""Local, single-purpose mTLS identities for explicitly authorized neighbors.

The owner exchanges public certificates out of band. There is no network
enrollment, first-use trust, shared CA or reuse of the dispatcher credential.
"""

from __future__ import annotations

import os
import re
import ssl
import stat
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from acp_gateway.agents.tls import fingerprint_of, normalize_fingerprint
from acp_gateway.connectors.addresses import COMPUTER_ID

_ALPN = "acpgw-mesh/1"
_PROBE_ALPN = "acpgw-mesh-check/1"
_MANUAL_ALPN = "acpgw-mesh-manual-check/1"
_PREFIX = "urn:acp-gateway:mesh:"
_USAGE = {ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH}


def _id(node: str) -> str:
    if not re.fullmatch(COMPUTER_ID, node):
        raise ValueError("invalid mesh computer ID")
    return node


def _issue(node: str) -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, _id(node))])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(_PREFIX + node)]),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH]
            ),
            critical=False,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM), key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


@dataclass(frozen=True)
class PublicIdentity:
    computer: str
    pem: bytes
    fingerprint: str
    expires: datetime


def _read_certificate(path: Path) -> PublicIdentity:
    # Accept only one canonical public certificate, never a PEM containing a key.
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
            raise ValueError
        with path.open("rb") as stream:
            raw = stream.read(8193).replace(b"\r\n", b"\n")
        cert = x509.load_pem_x509_certificate(raw)
        if cert.public_bytes(serialization.Encoding.PEM) != raw:
            raise ValueError
        attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        if len(attrs) != 1:
            raise ValueError
        node = _id(attrs[0].value)
        extensions = cert.extensions
        names = extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if (
            list(names) != [x509.UniformResourceIdentifier(_PREFIX + node)]
            or extensions.get_extension_for_class(x509.BasicConstraints).value.ca
            or set(extensions.get_extension_for_class(x509.ExtendedKeyUsage).value) != _USAGE
            or not cert.not_valid_before_utc <= datetime.now(UTC) < cert.not_valid_after_utc
            or not isinstance(cert.public_key(), ec.EllipticCurvePublicKey)
            or not isinstance(cert.public_key().curve, ec.SECP256R1)
        ):
            raise ValueError
        cert.verify_directly_issued_by(cert)
    except (
        OSError,
        TypeError,
        ValueError,
        InvalidSignature,
        UnsupportedAlgorithm,
        x509.ExtensionNotFound,
        x509.DuplicateExtension,
        x509.UnsupportedGeneralNameType,
    ):
        raise ValueError("missing, invalid or expired mesh certificate") from None
    der = cert.public_bytes(serialization.Encoding.DER)
    return PublicIdentity(node, raw, fingerprint_of(der), cert.not_valid_after_utc)


@dataclass(frozen=True)
class PeerContexts:
    server: ssl.SSLContext | None
    clients: dict[str, ssl.SSLContext]
    probes: dict[str, ssl.SSLContext]
    fingerprints: dict[str, str]
    certificate: int
    neighbor_certificates: dict[str, int]
    local_fingerprint: str
    manual_probes: dict[str, ssl.SSLContext]

    @staticmethod
    def probing(writer):
        peer = writer.get_extra_info("ssl_object")
        return peer is not None and peer.selected_alpn_protocol() in {_PROBE_ALPN, _MANUAL_ALPN}

    @staticmethod
    def manual_probe(writer):
        peer = writer.get_extra_info("ssl_object")
        return peer is not None and peer.selected_alpn_protocol() == _MANUAL_ALPN

    def identify(self, writer, expected: str | None = None, *, probe=False) -> str:
        # A certificate's subject alone is never authorization.
        peer = writer.get_extra_info("ssl_object")
        protocols = {_PROBE_ALPN, _MANUAL_ALPN} if probe else {_ALPN}
        if peer is not None and peer.selected_alpn_protocol() in protocols:
            der = peer.getpeercert(binary_form=True)
            if der:
                digest = fingerprint_of(der)
                for node, pin in self.fingerprints.items():
                    if digest == pin and (expected is None or expected == node):
                        return node
        raise ValueError("mesh peer identity not allowed")


def _private(directory: Path, *files: Path, create=False, max_size=8192):
    if os.name == "nt":
        from acp_gateway.windows_acl import check_private_paths, ensure_private_directory

        if create:
            ensure_private_directory(directory)
        check_private_paths([directory, *files], directories=[directory.parent], purpose="Mesh")
        return
    # The parent controls replacement of the entire trust directory. Reject
    # writable shared data directories and redirects before creating any files.
    if create:
        directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        parent = directory.parent.lstat()
    except OSError:
        raise ValueError("missing mesh data directory") from None
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        raise ValueError("mesh requires a user-owned data directory without shared write access")
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    for path in (directory, *files):
        try:
            info = path.lstat()
        except OSError:
            raise ValueError("missing mesh identity or peer certificate") from None
        proper_type = stat.S_ISDIR if path == directory else stat.S_ISREG
        if (
            not proper_type(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or (path != directory and (info.st_size > max_size or info.st_nlink != 1))
        ):
            raise ValueError("mesh files and directory must be private and owned by this user")


def _create(path: Path, data: bytes):
    """Exclusive creation, permissions checked before writing a single byte."""
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise ValueError("mesh identity or trust entry already exists") from None
    try:
        with os.fdopen(descriptor, "wb") as stream:
            _private(path.parent, path)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


class MeshIdentity:
    def __init__(self, data_dir: Path):
        self.root = data_dir.absolute() / "mesh"
        self.key_path = self.root / "identity.key"
        self.public_path = self.root / "identity.crt"

    def initialize(self, node: str) -> PublicIdentity:
        public, private = _issue(node)
        _private(self.root, create=True)
        _create(self.key_path, private)
        try:
            _create(self.public_path, public)
        except BaseException:
            self.key_path.unlink(missing_ok=True)
            raise
        return _read_certificate(self.public_path)

    def current(self) -> PublicIdentity:
        _private(self.root, self.key_path, self.public_path)
        return _read_certificate(self.public_path)

    def _peer_path(self, node):
        return self.root / f"peer-{_id(node)}.crt"

    def peer(self, node: str) -> PublicIdentity:
        path = self._peer_path(node)
        _private(self.root, path)
        return self._match(node, path)

    @staticmethod
    def _match(node, path):
        public = _read_certificate(path)
        if public.computer != node:
            raise ValueError("wrong mesh computer ID")
        return public

    def trust(self, node: str, path: Path, fingerprint: str) -> PublicIdentity:
        """Pin the exact public certificate supplied and checked by the owner."""
        if self.current().computer == node:
            raise ValueError("cannot add this computer as its own neighbor")
        peer = self._match(node, path)
        if normalize_fingerprint(fingerprint) != peer.fingerprint:
            raise ValueError("wrong mesh peer fingerprint")
        _create(self._peer_path(node), peer.pem)
        return peer

    def contexts(self, node: str, incoming: set[str], outgoing: set[str]) -> PeerContexts:
        # One ACL check at startup, outside the accept and reconnect loops.
        files = {peer: self._peer_path(peer) for peer in incoming | outgoing}
        _private(self.root, self.public_path, self.key_path, *files.values())
        local = self._match(node, self.public_path)
        if node in files:
            raise ValueError("cannot relay via self")
        peers = {peer: self._match(peer, path) for peer, path in files.items()}

        def context(ids, *, server, probe=False, manual=False):
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_3
            if server:
                ctx.num_tickets = 0
            else:
                # The single pinned leaf and its mesh URI identify the peer,
                # independently of the IP or DNS address used to reach it.
                ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_REQUIRED
            # Distinguish an explicit check at every hop. An older neighbor
            # negotiates a static-only probe and never grants LAN discovery.
            if server:
                ctx.set_alpn_protocols([_ALPN, _MANUAL_ALPN, _PROBE_ALPN])
            elif manual:
                ctx.set_alpn_protocols([_MANUAL_ALPN, _PROBE_ALPN])
            else:
                ctx.set_alpn_protocols([_PROBE_ALPN if probe else _ALPN])
            ctx.load_verify_locations(cadata=b"".join(peers[p].pem for p in ids).decode("ascii"))
            ctx.load_cert_chain(self.public_path, self.key_path, password=b"")
            return ctx

        try:
            return PeerContexts(
                context(incoming, server=True) if incoming else None,
                {p: context([p], server=False) for p in outgoing},
                {p: context([p], server=False, probe=True) for p in outgoing},
                {p: cert.fingerprint for p, cert in peers.items()},
                int(local.expires.timestamp()),
                {p: int(cert.expires.timestamp()) for p, cert in peers.items()},
                local.fingerprint,
                {p: context([p], server=False, manual=True) for p in outgoing},
            )
        except (OSError, ValueError):
            raise ValueError("cannot load mesh TLS identity") from None
