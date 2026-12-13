"""HTTPS for the Stage: a certificate authority of this machine and a server certificate.

Browsers turn on the audio worklet that shifts the key only in a secure context:
localhost or HTTPS. A Stage on another machine reaches the server by its network
address, so the server also serves HTTPS with a certificate made here.

- ca.crt / ca.key: made once and kept (10 years). Installing ca.crt as trusted on a
  Stage machine (served at /ca.crt) removes the browser's warning for good, even after
  the server's address changes.
- server.crt / server.key: signed by that CA for localhost, this machine's name and its
  network addresses. Made again when an address isn't covered or it nears its end.

Everything is kept in .cache/tls/. The keys never leave this machine.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import threading
import socket
import ssl
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

TLS_DIR = Path(__file__).resolve().parent.parent / ".cache" / "tls"
CA_NAME = "YouTube Karaoke Local CA"
_SERVER_DAYS = 800  # Apple accepts at most 825 days for a certificate it trusts
_RENEW_BEFORE = dt.timedelta(days=30)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _write_key(path: Path, key: ec.EllipticCurvePrivateKey) -> None:
    data = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    path.write_bytes(data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # Windows: file permissions work differently


def _load_or_make_ca(tls_dir: Path) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    crt_path, key_path = tls_dir / "ca.crt", tls_dir / "ca.key"
    if crt_path.exists() and key_path.exists():
        ca = x509.load_pem_x509_certificate(crt_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        if ca.not_valid_after_utc - _now() > _RENEW_BEFORE and isinstance(key, ec.EllipticCurvePrivateKey):
            return ca, key

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, f"{CA_NAME} ({socket.gethostname()})"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "YouTube Karaoke"),
    ])
    now = _now()
    ca = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, key_cert_sign=True, crl_sign=True,
                content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    _write_key(key_path, key)
    crt_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    return ca, key


def _wanted_names(hosts: list[str]) -> tuple[set[str], set[str]]:
    """DNS names and IP addresses the server certificate must cover."""
    dns = {"localhost"}
    name = socket.gethostname().strip()
    if name:
        dns.add(name)
        if not name.endswith(".local") and "." not in name:
            dns.add(f"{name}.local")
    ips = {"127.0.0.1"}
    for h in hosts:
        if not h or h == "0.0.0.0":
            continue
        try:
            ipaddress.ip_address(h)
            ips.add(h)
        except ValueError:
            dns.add(h)
    return dns, ips


def _covers(cert: x509.Certificate, dns: set[str], ips: set[str]) -> bool:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return False
    have_dns = set(san.get_values_for_type(x509.DNSName))
    have_ips = {str(i) for i in san.get_values_for_type(x509.IPAddress)}
    return dns <= have_dns and ips <= have_ips


def ensure_server_cert(hosts: list[str], tls_dir: Path = TLS_DIR) -> tuple[Path, Path]:
    """Return (certificate chain, key) paths for serving HTTPS on these addresses, making
    or renewing them when needed."""
    tls_dir.mkdir(parents=True, exist_ok=True)
    ca, ca_key = _load_or_make_ca(tls_dir)
    crt_path, key_path = tls_dir / "server.crt", tls_dir / "server.key"
    dns, ips = _wanted_names(hosts)

    if crt_path.exists() and key_path.exists():
        try:
            chain = x509.load_pem_x509_certificates(crt_path.read_bytes())
            cert = chain[0]
            if (
                cert.issuer == ca.subject
                and cert.not_valid_after_utc - _now() > _RENEW_BEFORE
                and _covers(cert, dns, ips)
            ):
                return crt_path, key_path
        except ValueError:
            pass  # unreadable: make it again

    key = ec.generate_private_key(ec.SECP256R1())
    now = _now()
    sans: list[x509.GeneralName] = [x509.DNSName(d) for d in sorted(dns)]
    sans += [x509.IPAddress(ipaddress.ip_address(i)) for i in sorted(ips)]
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "YouTube Karaoke")]))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=_SERVER_DAYS))
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, key_encipherment=False, content_commitment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=False,
                crl_sign=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    _write_key(key_path, key)
    crt_path.write_bytes(
        cert.public_bytes(serialization.Encoding.PEM) + ca.public_bytes(serialization.Encoding.PEM)
    )
    return crt_path, key_path


def ca_cert_path(tls_dir: Path = TLS_DIR) -> Path:
    return tls_dir / "ca.crt"


# The running HTTPS server's TLS context and addresses (set by app.serve). Loading a new
# certificate into that context takes effect on the next connection: no restart.
_live_context: ssl.SSLContext | None = None
_live_hosts: list[str] = []
_renew_lock = threading.Lock()


def set_live(context: ssl.SSLContext | None, hosts: list[str]) -> None:
    global _live_context, _live_hosts
    _live_context, _live_hosts = context, list(hosts)


def _cert_info(cert: x509.Certificate) -> dict[str, Any]:
    left = cert.not_valid_after_utc - _now()
    return {
        "created": cert.not_valid_before_utc.isoformat(),
        "expires": cert.not_valid_after_utc.isoformat(),
        "days_left": left.days,
        "renew_soon": left <= _RENEW_BEFORE,
        "fingerprint": cert.fingerprint(hashes.SHA256()).hex(":").upper(),
    }


def status(tls_dir: Path = TLS_DIR) -> dict[str, Any]:
    """Ages of the server certificate and the CA, for Control's settings."""
    out: dict[str, Any] = {"enabled": _live_context is not None, "server": None, "ca": None}
    try:
        chain = x509.load_pem_x509_certificates((tls_dir / "server.crt").read_bytes())
        out["server"] = _cert_info(chain[0])
        san = chain[0].extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        out["server"]["names"] = [str(v) for v in san.get_values_for_type(x509.DNSName)] + [
            str(v) for v in san.get_values_for_type(x509.IPAddress)
        ]
    except (OSError, ValueError, x509.ExtensionNotFound):
        pass
    try:
        out["ca"] = _cert_info(x509.load_pem_x509_certificate((tls_dir / "ca.crt").read_bytes()))
    except (OSError, ValueError):
        pass
    return out


def renew(new_ca: bool = False, extra_hosts: list[str] | None = None, tls_dir: Path = TLS_DIR) -> dict[str, Any]:
    """Make a new server certificate (and with new_ca a new CA, which every Stage machine
    that installed the old one must install again) and serve it from the next connection."""
    with _renew_lock:
        names = ["server.crt", "server.key"] + (["ca.crt", "ca.key"] if new_ca else [])
        for name in names:
            (tls_dir / name).unlink(missing_ok=True)
        crt, key = ensure_server_cert(_live_hosts + list(extra_hosts or []), tls_dir)
        if _live_context is not None:
            _live_context.load_cert_chain(str(crt), str(key))
    return status(tls_dir)
