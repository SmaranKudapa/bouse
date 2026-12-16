"""
Local HTTPS for bouse.

Safari only gives web pages gyroscope data over HTTPS, and its WebSockets
reject self-signed certificates outright. So bouse makes a tiny certificate
authority of its own, once. You install and trust it on your phone once, and
from then on every certificate the server issues for your laptop's current IP
is trusted.

The CA is name-constrained to private network addresses and *.local names, so
even if someone copied its key it couldn't be used to impersonate real
websites on your phone.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

PRIVATE_NETS = [
    "10.0.0.0/8",
    "172.16.0.0/12",      # includes iPhone Personal Hotspot (172.20.10.x)
    "192.168.0.0/16",
    "169.254.0.0/16",
    "100.64.0.0/10",      # carrier-grade NAT, Tailscale
    "127.0.0.0/8",
]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _write_private(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def load_or_make_ca(folder: Path) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    folder.mkdir(exist_ok=True)
    key_path, cert_path = folder / "ca-key.pem", folder / "ca.pem"
    if key_path.exists() and cert_path.exists():
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        if cert.not_valid_after_utc > _now() + dt.timedelta(days=30):
            return cert, key

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([
        # (certificate names are capped at 64 characters; computer names can be longer)
        x509.NameAttribute(NameOID.COMMON_NAME, f"bouse local CA ({socket.gethostname().split('.')[0][:40]})"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "bouse"),
    ])
    pub = key.public_key()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(pub)
        .serial_number(x509.random_serial_number())
        .not_valid_before(_now() - dt.timedelta(days=1))
        .not_valid_after(_now() + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, key_cert_sign=True, crl_sign=True,
                content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.NameConstraints(
                permitted_subtrees=[x509.IPAddress(ipaddress.ip_network(n)) for n in PRIVATE_NETS]
                + [x509.DNSName("local"), x509.DNSName("localhost")],
                excluded_subtrees=None,
            ),
            critical=False,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), critical=False)
        .sign(key, hashes.SHA256())
    )
    _write_private(key_path, key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert, key


def make_server_cert(folder: Path, ips: list[str]) -> tuple[Path, Path, bytes]:
    """Issue a fresh cert for this machine's current IPs. Returns
    (cert chain path, key path, CA cert in DER for the phone to download)."""
    ca_cert, ca_key = load_or_make_ca(folder)

    sans: list[x509.GeneralName] = [x509.DNSName("localhost")]
    host = socket.gethostname().split(".")[0]
    if host:
        sans.append(x509.DNSName(f"{host}.local".lower()))
    seen = set()
    for ip in ips + ["127.0.0.1"]:
        addr = ipaddress.ip_address(ip)
        if addr in seen or not any(addr in ipaddress.ip_network(n) for n in PRIVATE_NETS):
            continue  # the CA can't sign public IPs, by design
        seen.add(addr)
        sans.append(x509.IPAddress(addr))

    key = ec.generate_private_key(ec.SECP256R1())
    pub = key.public_key()
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ips[0] if ips else "localhost")]))
        .issuer_name(ca_cert.subject)
        .public_key(pub)
        .serial_number(x509.random_serial_number())
        .not_valid_before(_now() - dt.timedelta(days=1))
        .not_valid_after(_now() + dt.timedelta(days=397))  # Apple caps TLS certs at 398 days
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, key_cert_sign=False, crl_sign=False,
                content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )
    chain_path, key_path = folder / "server.pem", folder / "server-key.pem"
    chain_path.write_bytes(
        cert.public_bytes(serialization.Encoding.PEM) + ca_cert.public_bytes(serialization.Encoding.PEM)
    )
    _write_private(key_path, key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    return chain_path, key_path, ca_cert.public_bytes(serialization.Encoding.DER)


def ssl_context(chain_path: Path, key_path: Path) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(chain_path, key_path)
    return ctx
