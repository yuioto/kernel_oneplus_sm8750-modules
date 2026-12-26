# SPDX-License-Identifier: GPL-2.0-only
"""Sign only the in-tree GKI set and verify against the certificate in Image."""
import mmap
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

CERTIFICATE = "gki-signing.x509"
MARKER = b"~Module signature appended~\n"
HEADER = struct.Struct(">8sI")  # include/uapi/linux/module_signature.h
OPENSSL = os.environ.get("KERNEL_OPENSSL", "openssl")


def prepare_config(ksrc, kout):
    # ACK rounds the certificate list up to eight bytes, but parses the padding as another DER entry.
    directory = kout / "certs"
    directory.mkdir(parents=True, exist_ok=True)
    if any((directory / name).exists() for name in ("x509.genkey", "signing_key.pem", "signing_key.x509")):
        return
    template = (ksrc / "certs/default_x509.genkey").read_text().splitlines()
    changes = {"keyUsage=digitalSignature": "keyUsage=critical,digitalSignature",
               "authorityKeyIdentifier=keyid": "authorityKeyIdentifier=keyid:always"}
    if not changes.keys() <= set(template):
        raise ValueError("check the new ACK signing template before generating a development key")
    with (directory / "x509.genkey").open("x") as output:
        for line in template:
            print(changes.get(line, line), file=output)


def check_certificate(image, certificate):
    der = certificate.read_bytes()
    if not 256 <= len(der) <= 65536:
        raise ValueError(f"unexpected build certificate size: {certificate}")
    with image.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as kernel:
        if kernel.find(der) < 0:
            raise ValueError("GKI signing certificate missing from Image")


def sign(kout, dist, modules):
    config = set((kout / ".config").read_text().splitlines())
    expected = {"CONFIG_MODULE_SIG=y", "CONFIG_MODULE_SIG_ALL=y",
                'CONFIG_MODULE_SIG_HASH="sha256"', 'CONFIG_MODULE_SIG_KEY="certs/signing_key.pem"'}
    if not expected.issubset(config):
        raise ValueError("unexpected ACK module signing configuration")
    certificate = kout / "certs/signing_key.x509"
    key = kout / "certs/signing_key.pem"
    check_certificate(dist / "Image", certificate)
    shutil.copyfile(certificate, dist / CERTIFICATE)
    for path in modules:
        subprocess.run([kout / "scripts/sign-file", "sha256", key, certificate, path], check=True)


def verify_module(path, pem, workspace):
    data = path.read_bytes()
    end = len(data) - len(MARKER) - HEADER.size
    if end <= 0 or not data.endswith(MARKER):
        raise ValueError(f"missing GKI module signature: {path}")
    fields, length = HEADER.unpack_from(data, end)
    if fields != b"\0\0\2\0\0\0\0\0" or not 0 < length < end:
        raise ValueError(f"invalid Linux module signature header: {path}")
    payload = workspace / "payload"
    payload.write_bytes(data[:end - length])
    result = subprocess.run(
        [OPENSSL, "cms", "-verify", "-binary", "-inform", "DER", "-content", payload,
         "-nointern", "-CAfile", pem, "-certfile", pem, "-purpose", "any"],
        input=data[end - length:end], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise ValueError(f"signature verification failed for {path}: {result.stderr.decode().strip()}")


def verify(dist):
    certificate = dist / CERTIFICATE
    check_certificate(dist / "Image", certificate)
    modules = sorted((dist / "system_dlkm/lib/modules").glob("*.ko"))
    modules.append(dist / "vendor_boot/lib/modules/gpio-shared-proxy.ko")
    with tempfile.TemporaryDirectory(prefix="hummer-gki-") as tmp:
        work = Path(tmp)
        pem = work / "cert.pem"
        result = subprocess.run([OPENSSL, "x509", "-inform", "DER", "-in", certificate, "-out", pem],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
        if result.returncode:
            raise ValueError(f"invalid GKI certificate: {result.stderr.decode().strip()}")
        for path in modules:
            verify_module(path, pem, work)
    return len(modules)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: gki_signing.py KSRC KOUT")
    os.umask(0o022)
    prepare_config(Path(sys.argv[1]), Path(sys.argv[2]))
