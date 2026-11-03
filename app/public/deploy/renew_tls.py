#!/usr/bin/env python3
"""Bounded DNS-01 renewal; preserve TLS recovery material and never change public state."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time

try:
    from .contract import ReleaseError, atomic_json, read_json, tls_lock
except ImportError:
    from contract import ReleaseError, atomic_json, read_json, tls_lock


CERTBOT_IMAGE = "certbot/dns-cloudflare@sha256:c45edb002b883da1a1235abb205dff474a7a1a459d878e8d5fdc7f9d83073aea"
HOST = "biometrail.com"
INGRESS_PORTS = {"biometrail-public-ingress": 443, "biometrail-public-stage-ingress": 8443}
RENEW_CONTAINER = "biometrail-public-certbot-renew"


def run_checked(command, *, timeout=15, failure="command_failed"):
    try:
        return subprocess.run(command, check=True, capture_output=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        # Certbot and OpenSSL diagnostics are intentionally never logged or included in exceptions.
        raise ReleaseError(failure) from None


def private_directory(path):
    path = Path(path)
    if path.is_symlink():
        raise ReleaseError("private_directory_invalid")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_uid != os.getuid():
        raise ReleaseError("private_directory_owner_invalid")
    path.chmod(0o700)


def validate_credentials(root):
    directory = root / "acme/secrets"
    try:
        info = directory.stat()
        if (directory.is_symlink() or not stat.S_ISDIR(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.getuid()):
            raise ReleaseError("credential_directory_requires_owner_mode_0700")
        descriptor = os.open(directory / "cloudflare.ini", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid()):
                raise ReleaseError("credential_file_requires_owner_mode_0600")
            raw = stream.read(8193)
        if len(raw) > 8192:
            raise ReleaseError("credential_file_invalid")
        lines = [line.strip() for line in raw.decode("ascii").splitlines()
                 if line.strip() and not line.lstrip().startswith("#")]
        if len(lines) != 1 or not re.fullmatch(r"dns_cloudflare_api_token\s*=\s*[A-Za-z0-9._~-]{1,4096}", lines[0]):
            raise ReleaseError("credential_file_invalid")
    except (OSError, UnicodeError):
        raise ReleaseError("credential_source_unavailable_or_invalid") from None


def run_certbot(root, image, dry_run=False):
    mounts = [(root / "acme/config", "/etc/letsencrypt", False),
              (root / "acme/work", "/var/lib/letsencrypt", False),
              (root / "acme/secrets", "/credentials", True)]
    command = ["docker", "run", "--rm", "--pull", "never", "--name", RENEW_CONTAINER,
               "--network", "bridge", "--user", f"{os.getuid()}:{os.getgid()}", "--read-only",
               "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "256m",
               "--memory-swap", "256m", "--cpus", "0.5", "--pids-limit", "64", "--log-driver", "none",
               "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m", "--env", "HOME=/tmp",
               "--env", "PYTHONDONTWRITEBYTECODE=1"]
    for source, target, readonly in mounts:
        if source.is_symlink() or not source.is_dir():
            raise ReleaseError("acme_directory_unavailable_or_invalid")
        command += ["--mount", f"type=bind,src={source},dst={target}" + (",readonly" if readonly else "")]
    command += [image, "renew", "--cert-name", HOST, "--quiet", "--non-interactive",
                "--no-random-sleep-on-renew", "--logs-dir", "/tmp/log",
                "--dns-cloudflare-credentials", "/credentials/cloudflare.ini"]
    if dry_run:
        command.append("--dry-run")
    try:
        run_checked(command, timeout=600, failure="certbot_renewal_failed")
    except BaseException:
        # A timed-out docker client must not leave a credential-bearing renewal job running.
        try:
            existing = run_checked(["docker", "ps", "-a", "--filter", f"name=^/{RENEW_CONTAINER}$",
                                    "--format", "{{.Names}}"], failure="certbot_cleanup_failed").strip()
            if existing == RENEW_CONTAINER.encode("ascii"):
                run_checked(["docker", "rm", "-f", RENEW_CONTAINER], failure="certbot_cleanup_failed")
            elif existing:
                raise ReleaseError("certbot_cleanup_failed")
        except ReleaseError:
            raise ReleaseError("certbot_renewal_failed_cleanup_unverified") from None
        raise


def read_pem(path, *, private=False):
    path = Path(path)
    if path.is_symlink():
        raise ReleaseError("tls_copy_must_be_a_real_file")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or (private and stat.S_IMODE(info.st_mode) != 0o600)):
            raise ReleaseError("tls_copy_owner_or_mode_invalid")
        value = stream.read(1_048_577)
    if not value or len(value) > 1_048_576:
        raise ReleaseError("tls_copy_size_invalid")
    return value


def atomic_file(path, value, mode):
    path = Path(path)
    if path.is_symlink() or path.parent.is_symlink():
        raise ReleaseError("tls_target_must_not_be_a_symlink")
    descriptor, temporary = tempfile.mkstemp(prefix=".tls-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def validate_pair(cert, key, *, host=HOST, min_valid_seconds=86400):
    match = run_checked(["openssl", "x509", "-in", str(cert), "-noout", "-checkhost", host],
                        failure="candidate_hostname_invalid")
    if b"does match certificate" not in match:
        raise ReleaseError("candidate_hostname_invalid")
    run_checked(["openssl", "x509", "-in", str(cert), "-noout", "-checkend", str(min_valid_seconds)],
                failure="candidate_expiry_invalid")
    public = run_checked(["openssl", "x509", "-in", str(cert), "-pubkey", "-noout"],
                         failure="candidate_certificate_invalid")
    key_public = run_checked(["openssl", "pkey", "-in", str(key), "-pubout"],
                             failure="candidate_private_key_invalid")
    if public != key_public:
        raise ReleaseError("candidate_certificate_key_mismatch")
    run_checked(["openssl", "verify", "-purpose", "sslserver", "-verify_hostname", host,
                 "-untrusted", str(cert), str(cert)], failure="candidate_trust_chain_invalid")
    der = run_checked(["openssl", "x509", "-in", str(cert), "-outform", "DER"],
                      failure="candidate_certificate_invalid")
    return hashlib.sha256(der).hexdigest()


def ingress_names():
    running = run_checked(["docker", "ps", "--format", "{{.Names}}"], failure="ingress_inventory_failed")
    return [name for name in running.decode("ascii").splitlines() if name in INGRESS_PORTS]


def verify_served_certificate(name, digest):
    for attempt in range(10):
        try:
            with socket.create_connection(("127.0.0.1", INGRESS_PORTS[name]), timeout=2) as stream:
                with ssl.create_default_context().wrap_socket(stream, server_hostname=HOST) as secured:
                    if hashlib.sha256(secured.getpeercert(binary_form=True)).hexdigest() == digest:
                        return
        except (OSError, ssl.SSLError):
            pass
        if attempt < 9:
            time.sleep(0.2)
    raise ReleaseError("served_certificate_verification_failed")


def reload_ingress(names, digest):
    for name in names:
        if name not in INGRESS_PORTS:
            raise ReleaseError("ingress_name_outside_public_boundary")
        run_checked(["docker", "exec", name, "nginx", "-t", "-c", "/public-config/nginx.conf"],
                    failure="nginx_tls_configuration_rejected")
    for name in names:
        run_checked(["docker", "exec", name, "nginx", "-s", "reload", "-c", "/public-config/nginx.conf"],
                    failure="nginx_tls_reload_failed")
        verify_served_certificate(name, digest)


def preserve_pair(root, old):
    archive = root / "recovery/tls" / hashlib.sha256(old["fullchain.pem"]).hexdigest()
    private_directory(archive.parent)
    private_directory(archive)
    for name, raw in old.items():
        path = archive / name
        if path.exists():
            if read_pem(path, private=True) != raw:
                raise ReleaseError("tls_recovery_copy_differs")
        else:
            atomic_file(path, raw, 0o600)
    checksums = {name: hashlib.sha256(raw).hexdigest() for name, raw in old.items()}
    if (archive / "checksums.json").exists():
        if read_json(archive / "checksums.json") != checksums:
            raise ReleaseError("tls_recovery_checksums_differ")
    else:
        atomic_json(archive / "checksums.json", checksums)
    return archive


def renew(root, image, *, dry_run=False):
    root = Path(root)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ReleaseError("public_root_invalid")
    status = {"checked_at_epoch": time.time(), "dry_run": dry_run, "state_unchanged": True}
    recorded = False
    try:
        if not re.fullmatch(r"certbot/dns-cloudflare@sha256:[a-f0-9]{64}", image):
            raise ReleaseError("certbot_image_must_be_pinned")
        with tls_lock(root):
            validate_credentials(root)
            tls = root / "tls"
            old = {name: read_pem(tls / name, private=name == "privkey.pem")
                   for name in ("fullchain.pem", "privkey.pem")}
            run_certbot(root, image, dry_run=dry_run)
            if dry_run:
                status["status"] = "dry_run_passed"
            else:
                config = (root / "acme/config").resolve()
                candidate = {}
                for name in old:
                    source = (config / "live" / HOST / name).resolve(strict=True)
                    if not source.is_relative_to(config):
                        raise ReleaseError("candidate_path_outside_acme_config")
                    candidate[name] = read_pem(source, private=name == "privkey.pem")
                with tempfile.TemporaryDirectory(prefix=".tls-validation-", dir=root) as temporary:
                    for name, raw in candidate.items():
                        atomic_file(Path(temporary) / name, raw, 0o600)
                    digest = validate_pair(Path(temporary) / "fullchain.pem", Path(temporary) / "privkey.pem")
                status["certificate_sha256"] = hashlib.sha256(candidate["fullchain.pem"]).hexdigest()
                if candidate == old:
                    status["status"] = "unchanged"
                else:
                    archive = preserve_pair(root, old)
                    names = ingress_names()
                    try:
                        atomic_file(tls / "privkey.pem", candidate["privkey.pem"], 0o600)
                        atomic_file(tls / "fullchain.pem", candidate["fullchain.pem"], 0o644)
                        reload_ingress(names, digest)
                        status.update(status="renewed", recovery_path=str(archive), reloaded_ingress=names)
                        atomic_json(root / "tls-renewal-status.json", status)
                        recorded = True
                    except BaseException:
                        restored = True
                        for name, raw in old.items():
                            try:
                                atomic_file(tls / name, raw, 0o600 if name == "privkey.pem" else 0o644)
                            except (OSError, ReleaseError):
                                restored = False
                        if restored:
                            try:
                                old_der = run_checked(["openssl", "x509", "-in", str(tls / "fullchain.pem"), "-outform", "DER"])
                                reload_ingress(names, hashlib.sha256(old_der).hexdigest())
                            except ReleaseError:
                                raise ReleaseError("old_tls_files_restored_but_reload_unverified") from None
                            raise ReleaseError("tls_update_failed_old_pair_restored") from None
                        raise ReleaseError("tls_update_failed_restore_incomplete_use_private_recovery") from None
        if not recorded:
            atomic_json(root / "tls-renewal-status.json", status)
        return status
    except BaseException as exc:
        error = str(exc) if isinstance(exc, ReleaseError) else "tls_renewal_failed_diagnostics_withheld"
        status.update(status="failed", error=error)
        try:
            atomic_json(root / "tls-renewal-status.json", status)
        except (OSError, ReleaseError):
            pass
        raise ReleaseError(error) from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--image", default=CERTBOT_IMAGE)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        import json
        print(json.dumps(renew(args.root, args.image, dry_run=args.dry_run), sort_keys=True))
        return 0
    except ReleaseError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
