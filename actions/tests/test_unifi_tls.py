"""Certificate pinning against a real local TLS server.

Verification stays on: the pinned certificate is the only trust anchor and the
hostname checked is unifi.local. With any other certificate the handshake fails,
so the server never receives a single HTTP byte (and never sees the API key).
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.net.unifi import DEFAULT_CA_FILE, UniFiClient, UniFiError, pinned_context


def make_cert(tmp_path, tag: str, cn: str = "unifi.local"):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([
            x509.DNSName(cn), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / f"{tag}.pem", tmp_path / f"{tag}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cert_path, key_path


@pytest.fixture
def server(tmp_path):
    cert_path, key_path = make_cert(tmp_path, "gw")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_path, key_path)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(5)
    sock.settimeout(5)
    received: list[bytes] = []
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                conn, _ = sock.accept()
            except (TimeoutError, OSError):
                continue
            try:
                with ctx.wrap_socket(conn, server_side=True) as tls:
                    data = tls.recv(65536)
                    received.append(data)
                    tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                                b"Content-Length: 2\r\nConnection: close\r\n\r\n{}")
            except (ssl.SSLError, OSError):
                conn.close()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    yield f"https://127.0.0.1:{sock.getsockname()[1]}", cert_path, received
    stop.set()
    sock.close()


def test_pinned_certificate_connects(server):
    url, cert_path, received = server
    api = UniFiClient(url, "secret-key", ca_file=cert_path)
    assert api.get("/v1/info") == {}
    assert b"secret-key" in received[0].lower() or b"secret-key" in received[0]
    api.close()


def test_other_certificate_never_sees_the_key(server, tmp_path):
    url, _, received = server
    other, _ = make_cert(tmp_path, "other")
    api = UniFiClient(url, "secret-key", ca_file=other)
    with pytest.raises(UniFiError, match="TLS|unreachable"):
        api.get("/v1/info")
    assert not any(b"secret-key" in r for r in received)
    api.close()


def test_wrong_hostname_is_refused(server):
    url, cert_path, received = server
    api = UniFiClient(url, "secret-key", ca_file=cert_path, tls_name="gateway.example")
    with pytest.raises(UniFiError):
        api.get("/v1/info")
    assert not any(b"secret-key" in r for r in received)
    api.close()


def test_context_verifies():
    ctx = pinned_context(DEFAULT_CA_FILE)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2
    pem = DEFAULT_CA_FILE.read_text()
    cert = x509.load_pem_x509_certificate(pem.encode())
    assert cert.subject.rfc4514_string() == "CN=unifi.local"
    assert cert.fingerprint(hashes.SHA256()).hex().upper().startswith("1A0E8808A434CD49")


def test_unconfigured_client_says_so():
    with pytest.raises(UniFiError, match="not configured"):
        UniFiClient(api_key="").get("/v1/info")
