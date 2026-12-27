"""Opt-in development PKI exclusively for the loopback JP listener.

No Windows trust modification during normal startup or diagnostics.
The root signing key is never written to disk; only its public certificate
and the localhost server key/certificate are retained.
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile

WINDOWS = os.name == "nt"
FOLDER = "jp-local-tls"
HOST = ipaddress.ip_address("127.0.0.1")
ROOT_NAME = "Calendula JP local development CA"
LEAF_NAME = "Calendula JP localhost"


def fingerprint(path: Path) -> str:
    """SHA-256 of exactly one PEM public certificate."""
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(path.read_text(encoding="ascii"))).hexdigest()


def configured_paths(certs: Path) -> tuple[Path, Path, Path | None]:
    """Select the dedicated JP pair only when its explicit activation marker matches."""
    folder = certs / FOLDER
    marker = folder / "active"
    if not marker.exists():
        return certs / "jp.key.pem", certs / "jp.cert.pem", None
    key, cert, ca = folder / "server.key.pem", folder / "server.cert.pem", folder / "ca.cert.pem"
    if not all(p.is_file() for p in (key, cert, ca)) or marker.read_text(encoding="ascii").strip() != fingerprint(ca):
        raise ValueError("JP local TLS bundle is incomplete or activation fingerprint differs; do not silently fall back")
    return key, cert, ca


def _write_private(path: Path, data: bytes) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(data)


def prepare(certs: Path) -> Path:
    """Generate an independent, finite-lived CA and single loopback leaf, or reuse a valid bundle."""
    import datetime as dt
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

    folder = certs / FOLDER
    if folder.exists():
        validate(folder)
        return folder
    certs.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".jp-local-tls-", dir=certs))
    try:
        now = dt.datetime.now(dt.timezone.utc)
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ROOT_NAME)])
        leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, LEAF_NAME)])
        constraints = x509.NameConstraints(
            permitted_subtrees=[x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_network("127.0.0.1/32"))],
            excluded_subtrees=None)
        ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
              .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=400))
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(x509.KeyUsage(False, False, False, False, False, True, False, False, False), critical=True)
              .add_extension(constraints, critical=True)
              .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
              .sign(ca_key, hashes.SHA256()))
        leaf = (x509.CertificateBuilder().subject_name(leaf_name).issuer_name(ca_name)
                .public_key(leaf_key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=365))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, False, False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(HOST)]), critical=False)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                .sign(ca_key, hashes.SHA256()))
        # No CA key serialization. Only this one leaf can be issued by the generated CA.
        del ca_key
        (stage / "ca.cert.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        (stage / "server.cert.pem").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
        _write_private(stage / "server.key.pem", leaf_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        validate(stage)
        stage.rename(folder)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return folder


def validate(folder: Path, *, check_validity: bool = True) -> None:
    """Refuse replaced, malformed, mismatched or unconstrained certificate bundles."""
    import datetime as dt
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    ca = x509.load_pem_x509_certificate((folder / "ca.cert.pem").read_bytes())
    leaf = x509.load_pem_x509_certificate((folder / "server.cert.pem").read_bytes())
    key = serialization.load_pem_private_key((folder / "server.key.pem").read_bytes(), password=None)
    def require(ok, message):
        if not ok:
            raise ValueError(message)
    def ext(cert, kind):
        return cert.extensions.get_extension_for_class(kind)
    require(ca.subject == ca.issuer and ca.subject == x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ROOT_NAME)]),
            "unexpected JP CA identity")
    require(leaf.issuer == ca.subject and leaf.subject == x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, LEAF_NAME)]),
            "unexpected JP leaf identity")
    require(isinstance(key, rsa.RSAPrivateKey) and leaf.public_key().public_numbers() == key.public_key().public_numbers(),
            "JP leaf key mismatch")
    ca.public_key().verify(ca.signature, ca.tbs_certificate_bytes, padding.PKCS1v15(), ca.signature_hash_algorithm)
    ca.public_key().verify(leaf.signature, leaf.tbs_certificate_bytes, padding.PKCS1v15(), leaf.signature_hash_algorithm)
    bc = ext(ca, x509.BasicConstraints)
    require(bc.critical and bc.value.ca and bc.value.path_length == 0, "JP CA must not issue subordinate CAs")
    require(ext(ca, x509.KeyUsage).critical and ext(ca, x509.KeyUsage).value.key_cert_sign, "JP CA key usage")
    nc = ext(ca, x509.NameConstraints)
    require(nc.critical and set(nc.value.permitted_subtrees or []) == {
        x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_network("127.0.0.1/32"))}
        and not nc.value.excluded_subtrees, "JP CA must be loopback-constrained")
    require(ext(leaf, x509.BasicConstraints).critical and not ext(leaf, x509.BasicConstraints).value.ca,
            "JP leaf must not be a CA")
    require(not ext(leaf, x509.KeyUsage).value.key_cert_sign, "JP leaf cannot sign certificates")
    require(list(ext(ca, x509.ExtendedKeyUsage).value) == [ExtendedKeyUsageOID.SERVER_AUTH]
            and list(ext(leaf, x509.ExtendedKeyUsage).value) == [ExtendedKeyUsageOID.SERVER_AUTH],
            "JP certificates must be server-auth only")
    require(set(ext(leaf, x509.SubjectAlternativeName).value) == {
        x509.DNSName("localhost"), x509.IPAddress(HOST)}, "JP leaf must be loopback-only")
    if check_validity:
        now = dt.datetime.now(dt.timezone.utc)
        for cert in (ca, leaf):
            require(cert.not_valid_before_utc <= now < cert.not_valid_after_utc, "JP local TLS certificate expired or not yet valid")


def change_current_user_trust(folder: Path, install: bool, *, approved_fingerprint: str) -> None:
    """Explicit Windows-only exact public CA add/remove, never a machine store."""
    if not WINDOWS:
        raise RuntimeError("JP local trust setup is for Windows only")
    validate(folder, check_validity=install)
    ca = folder / "ca.cert.pem"
    expected = approved_fingerprint.upper()
    if fingerprint(ca).upper() != expected:
        raise ValueError("JP CA differs from the fingerprint explicitly approved")
    ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if not ps.is_file():
        raise RuntimeError("Windows PowerShell not found")
    # Pass a DER copy via base64 in an environment variable, not a path or
    # shell argument. Recheck SHA-256 inside the native process before mutation.
    import base64
    der = ssl.PEM_cert_to_DER_cert(ca.read_text(encoding="ascii"))
    if hashlib.sha256(der).hexdigest().upper() != expected:
        raise ValueError("JP CA changed before trust operation")
    env = dict(os.environ, UMA_JP_CA_DER=base64.b64encode(der).decode("ascii"),
               UMA_JP_CA_HASH=expected, UMA_JP_CA_ACTION="add" if install else "remove")
    script = r"""
$ErrorActionPreference = 'Stop'
$bytes = [Convert]::FromBase64String($env:UMA_JP_CA_DER)
$sha = [Security.Cryptography.SHA256]::Create()
function Fingerprint($raw) {
    return [BitConverter]::ToString($sha.ComputeHash($raw)).Replace('-', '')
}
if ((Fingerprint $bytes) -ne $env:UMA_JP_CA_HASH) { throw 'CA fingerprint mismatch' }
$cert = [Security.Cryptography.X509Certificates.X509Certificate2]::new($bytes)
$store = [Security.Cryptography.X509Certificates.X509Store]::new('Root', 'CurrentUser')
try {
    $store.Open([Security.Cryptography.X509Certificates.OpenFlags]::ReadWrite)
    $found = @($store.Certificates | Where-Object { (Fingerprint $_.RawData) -eq $env:UMA_JP_CA_HASH })
    if ($env:UMA_JP_CA_ACTION -eq 'add') {
        if ($found.Count -eq 0) { $store.Add($cert) }
    } elseif ($env:UMA_JP_CA_ACTION -eq 'remove') {
        foreach ($item in $found) { $store.Remove($item) }
    } else { throw 'Unknown CA action' }
    $after = @($store.Certificates | Where-Object { (Fingerprint $_.RawData) -eq $env:UMA_JP_CA_HASH })
    if (($env:UMA_JP_CA_ACTION -eq 'add') -ne ($after.Count -gt 0)) { throw 'CA store verification failed' }
    Write-Output 'OK'
} finally {
    $store.Close()
    $cert.Dispose()
    $sha.Dispose()
}
"""
    result = subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-Command", script],
                            env=env, capture_output=True, text=True, timeout=90, check=False)
    if result.returncode or result.stdout.strip() != "OK":
        raise RuntimeError("Windows did not confirm the requested CA trust change; no activation change made")


def set_active(folder: Path, active: bool, *, approved_fingerprint: str | None = None) -> None:
    """Publish selection only after the explicit trust operation succeeded."""
    marker = folder / "active"
    if active:
        expected = fingerprint(folder / "ca.cert.pem")
        if approved_fingerprint is not None and expected != approved_fingerprint.lower():
            raise ValueError("JP CA changed before activation")
        if marker.is_file() and marker.read_text(encoding="ascii").strip() == expected:
            return
        with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=folder, delete=False) as out:
            out.write(expected + "\n")
            temp = Path(out.name)
        try:
            os.replace(temp, marker)
        finally:
            temp.unlink(missing_ok=True)
    else:
        marker.unlink(missing_ok=True)
