"""Release identity and positive activation gates shared by local/host controls."""

from datetime import datetime
from contextlib import contextmanager
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import time
from urllib.parse import urlsplit
import zlib


PRE_PUBLIC_GATES = (
    "data_permissions", "snapshot_validation", "application_boundary", "bundle_secret_scan",
    "runtime_isolation", "ingress_configuration", "recovery_restore", "disable_restart",
    "independent_security_review",
)
ACTIVATION_GATES = PRE_PUBLIC_GATES + (
    "protected_fallback_unauthenticated", "protected_fallback_authenticated", "fallback_audience",
    "direct_tls", "external_boundary", "warm_browser_disable", "resource_limits",
)
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
HOST = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z")
PINNED_IMAGE = re.compile(r"(?:[a-z0-9][a-z0-9._/:-]*@)?sha256:[a-f0-9]{64}\Z")
DEPLOY_FILES = ("controller.py", "contract.py", "nginx.conf.template", "offline.html", "renew_tls.py")
# Optional reference anchors, mounted read-only into the ask worker only. Positive system: a release
# carries exactly these files or none of them. Each keeps its own licence (food: CC BY-NC 4.0, drug:
# CC BY-SA 4.0), so they are never merged into `graph.sqlite` or into each other.
REFERENCE_FILES = ("reference/metabolite_food_anchor.json", "reference/target_drug_anchor.json")
MAX_REFERENCE_BYTES = 4_194_304
MAX_DISPLAY_WIRE_BYTES = 16_777_216
MAX_DISPLAY_DECODED_BYTES = 67_108_864
MAX_JSON_BYTES = 1_048_576


class ReleaseError(Exception):
    """An unmet gate or failed release operation; safe to display without credentials."""


@contextmanager
def tls_lock(root):
    """Serialize certificate replacement and nginx certificate reads without waiting."""
    path = Path(root) / ".tls-management.lock"
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise ReleaseError("tls_management_lock_unavailable") from None
    with os.fdopen(descriptor, "a") as stream:
        try:
            os.fchmod(stream.fileno(), 0o600)
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ReleaseError("tls_management_lock_unavailable") from None
        yield


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def graph_sha256(path, *, expected_bytes=None):
    """Hash at most 64 MiB of decoded graph data, including on Python 3.10."""
    digest, total = hashlib.sha256(), 0
    try:
        with gzip.open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(65536), b""):
                total += len(chunk)
                if total > MAX_DISPLAY_DECODED_BYTES:
                    raise ReleaseError("decoded graph exceeds the approved 64 MiB bound")
                digest.update(chunk)
    except (OSError, EOFError, zlib.error) as exc:
        raise ReleaseError("invalid compressed graph") from exc
    if expected_bytes is not None and total != expected_bytes:
        raise ReleaseError("decoded graph size differs from its approved descriptor")
    return digest.hexdigest()


def read_json(path, *, limit=1_048_576):
    path = Path(path)
    if path.is_symlink():
        raise ReleaseError(f"symlink is not an admissible control file: {path.name}")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ReleaseError(f"control file exceeds size limit: {path.name}")
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise ReleaseError(f"invalid JSON: {path.name}") from exc


def atomic_json(path, value, *, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.parent.is_symlink():
        raise ReleaseError("control writes do not follow symlinks")
    fd, temporary = tempfile.mkstemp(prefix=".public-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), mode)
            json.dump(value, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def validate_host(host):
    if not isinstance(host, str) or not HOST.fullmatch(host):
        raise ReleaseError("public_host must be a lower-case DNS hostname")


def load_release(path):
    path = Path(path)
    release = read_json(path)
    fields = {"version", "public_host", "fallback_url", "snapshot_sha256", "app_image",
              "nginx_image", "python_base_image", "files"}
    if not isinstance(release, dict) or set(release) != fields or release["version"] != 1:
        raise ReleaseError("release manifest fields/version differ from the approved contract")
    validate_host(release["public_host"])
    fallback = urlsplit(release["fallback_url"])
    if (fallback.scheme != "https" or fallback.hostname == release["public_host"]
            or fallback.netloc != fallback.hostname or fallback.path not in ("", "/")
            or fallback.query or fallback.fragment):
        raise ReleaseError("fallback must be a distinct, uncredentialed HTTPS hostname")
    validate_host(fallback.hostname)
    for key in ("app_image", "nginx_image", "python_base_image"):
        if not PINNED_IMAGE.fullmatch(str(release[key])):
            raise ReleaseError(f"{key} must be pinned to a SHA-256 image identity")
    files = release["files"]
    required = {"snapshot.json", "data/graph.sqlite", "data/geometry.bin.gz",
                "static/public.html", "static/manifest.json"}
    required.update("deploy/" + name for name in DEPLOY_FILES)
    if not isinstance(files, dict) or not required.issubset(files) or len(files) > 200:
        raise ReleaseError("release lacks required runtime files or exceeds the file bound")
    for relative, expected in files.items():
        parts = PurePosixPath(relative)
        if (parts.is_absolute() or ".." in parts.parts or str(parts) != relative
                or not DIGEST.fullmatch(str(expected))):
            raise ReleaseError("invalid release file path/digest")
        target = path.parent / relative
        if any(parent.is_symlink() for parent in [target, *target.parents] if parent != path.parent.parent):
            raise ReleaseError(f"release file is a symlink: {relative}")
        if not target.is_file() or sha256(target) != expected:
            raise ReleaseError(f"release file checksum mismatch: {relative}")
    if release["snapshot_sha256"] != files["snapshot.json"]:
        raise ReleaseError("snapshot checksum differs from the release identity")
    # Serving code sees only this tree. No undeclared old bundle or side file may be mounted.
    actual_static = {str(p.relative_to(path.parent)) for p in (path.parent / "static").rglob("*") if p.is_file()}
    if actual_static != {p for p in files if p.startswith("static/")}:
        raise ReleaseError("static directory contains undeclared files")
    asset_manifest = read_json(path.parent / "static/manifest.json", limit=32768)
    if (not isinstance(asset_manifest, dict) or set(asset_manifest) != {"files"}
            or not isinstance(asset_manifest["files"], list)
            or any(not isinstance(name, str) for name in asset_manifest["files"])
            or len(asset_manifest["files"]) != len(set(asset_manifest["files"]))
            or actual_static != {"static/manifest.json", *("static/" + name for name in asset_manifest["files"])}):
        raise ReleaseError("static directory differs from the public asset manifest")
    # Every entry under reference/ counts (directories, FIFOs and symlinks included), so nothing but
    # the declared regular files can be mounted into the worker.
    entries = list((path.parent / "reference").rglob("*"))
    actual_reference = {str(p.relative_to(path.parent)) for p in entries}
    declared_reference = {p for p in files if p.startswith("reference/")}
    if (actual_reference != declared_reference or actual_reference not in (set(), set(REFERENCE_FILES))
            or any(p.is_symlink() or not stat.S_ISREG(p.lstat().st_mode) for p in entries)):
        raise ReleaseError("reference directory differs from the approved anchor files")
    for name in actual_reference:
        if (path.parent / name).stat().st_size > MAX_REFERENCE_BYTES:
            raise ReleaseError("reference anchor file exceeds its size bound")
        anchor = read_json(path.parent / name, limit=MAX_REFERENCE_BYTES)
        if (not isinstance(anchor, dict) or set(anchor) != {"_provenance", "anchors"}
                or not isinstance(anchor["anchors"], list)
                or not isinstance(anchor["_provenance"], dict)
                or not anchor["_provenance"].get("licence_of_this_file")):
            raise ReleaseError("reference anchor file lacks its records or licence")
    actual_data = {str(p.relative_to(path.parent)) for p in (path.parent / "data").rglob("*") if p.is_file()}
    if actual_data != {"data/graph.sqlite", "data/geometry.bin.gz"}:
        raise ReleaseError("public data directory differs from the approved serving files")
    public_manifest = read_json(path.parent / "snapshot.json")
    if not isinstance(public_manifest, dict) or not isinstance(public_manifest.get("files"), dict):
        raise ReleaseError("public data manifest is invalid")
    if (set(public_manifest) != {"version", "attribution", "counts", "probes", "files", "permissions"}
            or not isinstance(public_manifest["version"], str)
            or not public_manifest["version"]
            or public_manifest["attribution"] != "BiomeTrail implementation by Junseong Lee"
            or not isinstance(public_manifest["counts"], dict)
            or set(public_manifest["counts"]) != {"nodes", "links"}
            or any(type(v) is not int or v <= 0 for v in public_manifest["counts"].values())
            or not isinstance(public_manifest["probes"], dict)
            or set(public_manifest["probes"]) != {"seed", "source", "target"}
            or any(type(v) is not str or not 0 < len(v) <= 512 for v in public_manifest["probes"].values())
            or not isinstance(public_manifest["permissions"], dict)):
        raise ReleaseError("public data metadata is invalid")
    data_files = public_manifest.get("files", {})
    if set(data_files) != actual_data:
        raise ReleaseError("public data identity differs from release file identities")
    for name, maximum in (("data/graph.sqlite", 1_073_741_824),
                          ("data/geometry.bin.gz", MAX_DISPLAY_WIRE_BYTES)):
        descriptor = data_files[name]
        keys = {"sha256", "bytes", "uncompressed_bytes"} if name.endswith(".gz") else {"sha256", "bytes"}
        if (not isinstance(descriptor, dict) or set(descriptor) != keys
                or descriptor["sha256"] != files[name]
                or type(descriptor["bytes"]) is not int
                or not 0 < descriptor["bytes"] <= maximum
                or descriptor["bytes"] != (path.parent / name).stat().st_size):
            raise ReleaseError("public data identity differs from release file identities")
    display = data_files["data/geometry.bin.gz"]
    if (type(display["uncompressed_bytes"]) is not int
            or not 0 < display["uncompressed_bytes"] <= MAX_DISPLAY_DECODED_BYTES):
        raise ReleaseError("public geometry decoded size is outside the approved bound")
    graph_sha256(path.parent / "data/geometry.bin.gz", expected_bytes=display["uncompressed_bytes"])
    return {**release, "release_sha256": sha256(path), "directory": path.parent}


def validate_evidence(evidence, release, *, public=False, now=None):
    if not isinstance(evidence, dict) or evidence.get("version") != 1:
        raise ReleaseError("invalid gate evidence version")
    for key in ("release_sha256", "snapshot_sha256", "public_host", "fallback_url"):
        if evidence.get(key) != release[key]:
            raise ReleaseError(f"gate evidence does not match release {key}")
    try:
        verified = datetime.fromisoformat(evidence["verified_at"].replace("Z", "+00:00"))
        if verified.tzinfo is None:
            raise ValueError("timezone required")
        age = (time.time() if now is None else now) - verified.timestamp()
    except (ValueError, KeyError, TypeError) as exc:
        raise ReleaseError("gate evidence needs an explicit UTC verification time") from exc
    if age < -60 or age > 3600:
        raise ReleaseError("gate evidence is stale or from the future (maximum age 1 hour)")
    needed = ACTIVATION_GATES if public else PRE_PUBLIC_GATES
    gates = evidence.get("gates", {})
    if not isinstance(gates, dict):
        raise ReleaseError("gates must be an explicit boolean map")
    failed = [name for name in needed if gates.get(name) is not True]
    if failed:
        raise ReleaseError("unmet gates: " + ", ".join(failed))
