"""HTTPS reverse proxy for the phone camera page.

The browser only allows getUserMedia on secure origins. This proxy terminates
TLS on the LAN and forwards everything to the normal HTTP pipeline server, so
the capture page can use a live camera over https://<lan-ip>:8788/capture.

Run with a Python that has `cryptography` installed. The self-signed cert is
generated once and kept under the pipeline data folder (or PIPELINE_CERT_DIR).
"""

import datetime
import http.client
import http.server
import ipaddress
import os
import socket
import ssl
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = int(os.environ.get("PIPELINE_PORT", "8787"))
LISTEN_PORT = int(os.environ.get("PIPELINE_HTTPS_PORT", "8788"))

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}


def local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def cert_directory() -> Path:
    root = os.environ.get("PIPELINE_DATA_ROOT")
    if root:
        base = Path(root)
    else:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home())
        base = Path(local) / "PhotoPipeline" / "data"
    directory = Path(os.environ.get("PIPELINE_CERT_DIR", base / "certs"))
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _load_certificate(path: Path) -> x509.Certificate | None:
    try:
        return x509.load_pem_x509_certificate(path.read_bytes())
    except Exception:  # noqa: BLE001 - a bad/old cert just triggers regeneration
        return None


def _certificate_covers(cert: x509.Certificate | None, ip: str) -> bool:
    if cert is None:
        return False
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        return ip in {str(value) for value in san.get_values_for_type(x509.IPAddress)}
    except Exception:  # noqa: BLE001
        return False


def ensure_ca(directory: Path) -> tuple[Path, Path]:
    cert_path = directory / "capture-ca-cert.pem"
    key_path = directory / "capture-ca-key.pem"
    if cert_path.is_file() and key_path.is_file():
        return cert_path, key_path
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "PhotoPipeline LAN CA"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "PhotoPipeline LAN"),
        ]
    )
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    print(f"[proxy] generated CA certificate in {directory}", flush=True)
    return cert_path, key_path


def ensure_certificate() -> tuple[Path, Path]:
    directory = cert_directory()
    ca_cert_path, ca_key_path = ensure_ca(directory)
    cert_path = directory / "capture-cert.pem"
    key_path = directory / "capture-key.pem"
    ip = local_ip()
    host = socket.gethostname()
    ca_cert = _load_certificate(ca_cert_path)
    existing = _load_certificate(cert_path) if (cert_path.is_file() and key_path.is_file()) else None
    if (
        ca_cert is not None
        and existing is not None
        and existing.issuer == ca_cert.subject
        and _certificate_covers(existing, ip)
    ):
        return cert_path, key_path

    ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, ip),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "PhotoPipeline LAN"),
        ]
    )
    san: list[x509.GeneralName] = []
    for value in {ip, "127.0.0.1"}:
        try:
            san.append(x509.IPAddress(ipaddress.ip_address(value)))
        except ValueError:
            continue
    for value in {host, host.lower(), "localhost"}:
        if value:
            san.append(x509.DNSName(value))
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(ca_cert.subject if ca_cert is not None else name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    print(f"[proxy] generated CA-signed certificate for {ip} in {directory}", flush=True)
    return cert_path, key_path


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    server_version = "PPCaptureProxy/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[proxy] " + (fmt % args) + "\n")
        sys.stderr.flush()

    def _read_body(self) -> bytes:
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        try:
            return self.rfile.read(int(length))
        except (ValueError, OSError):
            return b""

    def _proxy(self) -> None:
        body = self._read_body()
        headers = {}
        for key, value in self.headers.items():
            lower = key.lower()
            if lower in HOP_BY_HOP or lower == "host":
                continue
            headers[key] = value
        headers["Host"] = f"{BACKEND_HOST}:{BACKEND_PORT}"
        headers["X-Forwarded-Proto"] = "https"
        connection = http.client.HTTPConnection(BACKEND_HOST, BACKEND_PORT, timeout=60)
        try:
            connection.request(self.command, self.path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            self.send_response(response.status, response.reason)
            for key, value in response.getheaders():
                lower = key.lower()
                if lower in HOP_BY_HOP or lower == "content-length":
                    continue
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
        except Exception as exc:  # noqa: BLE001 - proxy must never crash the server
            try:
                payload = f"proxy error: {exc}".encode("utf-8", "replace")
                self.send_response(502)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except OSError:
                pass
        finally:
            connection.close()

    def do_GET(self) -> None:
        self._proxy()

    def do_POST(self) -> None:
        self._proxy()

    def do_PUT(self) -> None:
        self._proxy()

    def do_DELETE(self) -> None:
        self._proxy()

    def do_HEAD(self) -> None:
        self._proxy()

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Content-Length", "0")
        self.end_headers()


def main() -> None:
    cert_path, key_path = ensure_certificate()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert_path), str(key_path))
    server = http.server.ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), ProxyHandler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    ip = local_ip()
    print(
        f"[proxy] live camera: https://{ip}:{LISTEN_PORT}/capture "
        f"(forwarding to http://{BACKEND_HOST}:{BACKEND_PORT})",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
