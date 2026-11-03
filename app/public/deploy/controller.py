#!/usr/bin/env python3
"""Host-only public lifecycle. Never touches the protected service or database."""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

try:
    from .contract import DEPLOY_FILES, DIGEST, ReleaseError, atomic_json, load_release, read_json, sha256, tls_lock, validate_evidence
except ImportError:  # Tools are copied together to the host's dedicated tools/ directory.
    from contract import DEPLOY_FILES, DIGEST, ReleaseError, atomic_json, load_release, read_json, sha256, tls_lock, validate_evidence


APP = "biometrail-public-app"
INGRESS = "biometrail-public-ingress"
STAGE_APP = "biometrail-public-stage-app"
STAGE_INGRESS = "biometrail-public-stage-ingress"
# Custom questions: a worker on an internal network (no route out) and a one-host egress proxy.
ASK = {False: ("biometrail-public-ask", "biometrail-public-ask-egress", "biometrail-ask-public"),
       True: ("biometrail-public-stage-ask", "biometrail-public-stage-ask-egress", "biometrail-ask-stage")}


def remove_ask(stage):
    """Remove one scope's worker and egress proxy before they are recreated for a release."""
    worker, egress, _network = ASK[stage]
    for name in (worker, egress):
        remove_public_container(name)


def docker(*arguments):
    try:
        result = subprocess.run(["docker", *arguments], check=True, capture_output=True,
                                text=True, timeout=90)
    except (subprocess.SubprocessError, OSError) as exc:
        raise ReleaseError(f"public Docker operation failed: {arguments[0]}") from exc
    return result.stdout.strip()


@contextmanager
def control_lock(root, *, stage=False):
    control = Path(root) / ("control-stage" if stage else "control")
    control.mkdir(parents=True, exist_ok=True)
    if control.is_symlink() or (control / ".lock").is_symlink():
        raise ReleaseError("public control directory/lock must not be a symlink")
    descriptor = os.open(control / ".lock", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "a") as stream:
        os.fchmod(stream.fileno(), 0o600)
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield control


def disable(root, *, pending=None, stage=False):
    """Both barriers are attempted, even when disk/permission faults hit one of them."""
    errors = []
    for stage_scope in ([stage] if pending is not None else [False, True]):
        try:
            with control_lock(root, stage=stage_scope):
                _disable(root, pending=pending, stage=stage_scope)
        except (OSError, ReleaseError) as exc:
            errors.append(str(exc))
    if errors:
        denied = []
        for name in (APP, STAGE_APP):
            try:
                remove_public_container(name)
                denied.append(name)
            except ReleaseError:
                errors.append("emergency application denial failed: " + name)
        if denied:
            errors.append("emergency applications denied; TLS ingress retained: " + ", ".join(denied))
        raise ReleaseError("; ".join(errors))
    # Off stays file-only (no container operation). It also stops custom questions: the app checks
    # the markers before routing, and the ask worker is reachable only through the app's socket.
    # The next stage/expose replaces the worker and its egress proxy (`start_ask`).
    return {"enabled": False, "tls_listener_preserved": True}


def _disable(root, *, pending=None, stage=False):
    root = Path(root)
    control = root / ("control-stage" if stage else "control")
    control.mkdir(parents=True, exist_ok=True)
    errors = []
    try:
        state = {"enabled": False} if pending is None else {"enabled": False, "pending": pending}
        atomic_json(control / "state.json", state, mode=0o644)
    except (OSError, ReleaseError) as exc:
        errors.append(f"state invalidation: {type(exc).__name__}")
    try:
        (control / "enabled").unlink(missing_ok=True)
        directory = os.open(control, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        errors.append(f"ingress marker removal: {type(exc).__name__}")
    if errors:
        raise ReleaseError("; ".join(errors))
    return {"enabled": False, "tls_listener_preserved": True}


def enable_pending(root, pending, snapshot_digest, release_digest, *, stage=False):
    """An SSH timeout/off cannot be undone by a provisioning command still running remotely."""
    with control_lock(root, stage=stage) as control:
        state = read_json(control / "state.json")
        if state != {"enabled": False, "pending": pending}:
            raise ReleaseError("pending activation was superseded by off or another release")
        atomic_json(control / "state.json",
                    {"enabled": True, "snapshot_sha256": snapshot_digest}, mode=0o644)
        atomic_json(control / "enabled", {"release_sha256": release_digest}, mode=0o644)


def restart(root):
    with tls_lock(root):
        return _restart(root)


def _restart(root):
    # Missing/invalid state fails closed in both layers; restart never manufactures an enable.
    try:
        current = read_json(Path(root) / "control/state.json")
        valid = (set(current) == {"enabled", "snapshot_sha256"} and current["enabled"] is True
                 and DIGEST.fullmatch(str(current["snapshot_sha256"])))
    except (OSError, ReleaseError, TypeError):
        valid = False
    if not valid:
        disable(root)
    docker("restart", APP, INGRESS)
    return {"restarted": True, "enabled": bool(valid)}


def remove_public_container(name):
    # Fixed names only. No image/volume pruning and no interaction with primary containers.
    existing = docker("ps", "-a", "--filter", f"name=^/{name}$", "--format", "{{.Names}}")
    if existing == name:
        docker("rm", "-f", name)
    elif existing:
        raise ReleaseError("unexpected Docker name match")


def verify_tools(release):
    for name in DEPLOY_FILES:
        if sha256(Path(__file__).parent / name) != release["files"]["deploy/" + name]:
            raise ReleaseError("deployed tools differ from the reviewed release: " + name)


def immutable_text(path, text):
    path = Path(path)
    raw = text.encode()
    if path.exists():
        if path.is_symlink() or path.read_bytes() != raw:
            raise ReleaseError("immutable generated configuration differs: " + path.name)
        return
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    path.chmod(0o444)


def same_generated_config(existing, desired):
    """Allow a prior release's immutable mount only when both rendered files match."""
    try:
        existing = Path(existing)
        if (existing.parent != desired.parent or not DIGEST.fullmatch(existing.name)
                or existing.resolve(strict=True) != existing or not existing.is_dir()):
            return False
        for name in ("nginx.conf", "offline.html"):
            old, new = existing / name, desired / name
            if (old.is_symlink() or not old.is_file() or old.stat().st_mode & 0o222
                    or old.stat().st_size > 131072 or old.read_bytes() != new.read_bytes()):
                return False
        return True
    except (OSError, TypeError):
        return False


def serve(root, digest, *, public, evidence=None):
    with tls_lock(root):
        return _serve(root, digest, public=public, evidence=evidence)


def _serve(root, digest, *, public, evidence=None):
    root = Path(root).resolve()
    if not DIGEST.fullmatch(digest):
        raise ReleaseError("release must be a SHA-256 digest")
    release_dir = root / "releases" / digest
    release = load_release(release_dir / "release.json")
    if release["release_sha256"] != digest:
        raise ReleaseError("release directory does not match its content hash")
    verify_tools(release)
    if public:
        validate_evidence(evidence, release)
    for cert in ("fullchain.pem", "privkey.pem"):
        path = root / "tls" / cert
        if path.is_symlink() or not path.is_file():
            raise ReleaseError(f"missing real TLS file: {cert}")
    app_name, ingress_name = (APP, INGRESS) if public else (STAGE_APP, STAGE_INGRESS)
    control = root / ("control" if public else "control-stage")
    runtime = root / "run" / ("public" if public else "stage")
    pending = uuid.uuid4().hex
    disable(root, pending=pending, stage=not public)
    for name in ("control", "run", "generated"):
        (root / name).mkdir(exist_ok=True)
    runtime.mkdir(exist_ok=True)
    runtime.chmod(0o777)  # Only this networkless app mounts its writable socket directory.
    control.chmod(0o755)
    template = (Path(__file__).parent / "nginx.conf.template").read_text()
    config = template.replace("PUBLIC_HOST", release["public_host"])
    generated = root / "generated" / digest
    generated.mkdir(exist_ok=True)
    immutable_text(generated / "nginx.conf", config)
    offline = (Path(__file__).parent / "offline.html").read_text().replace("FALLBACK_URL", release["fallback_url"])
    immutable_text(generated / "offline.html", offline)
    for image in (release["app_image"], release["nginx_image"]):
        docker("image", "inspect", image)  # Images must already be staged; never silently pull a tag.
    common = ["--detach", "--restart", "unless-stopped", "--read-only", "--cap-drop", "ALL",
              "--security-opt", "no-new-privileges", "--log-driver", "json-file",
              "--log-opt", "max-size=5m", "--log-opt", "max-file=2"]
    # The TLS ingress stays small; the app gets headroom for concurrent bursts after public release.
    ingress_limits = ["--pids-limit", "32", "--cpus", "0.5", "--memory", "128m", "--memory-swap", "128m"]
    app_limits = ["--pids-limit", "64", "--cpus", "1.0", "--memory", "512m", "--memory-swap", "512m"]
    def mount(source, destination, readonly=True):
        return ["--mount", f"type=bind,src={source},dst={destination}" + (",readonly" if readonly else "")]
    ingress_mounts = (mount(runtime, "/run/public") + mount(control, "/control")
                      + mount(root / "tls", "/tls") + mount(generated, "/public-config"))
    try:
        # Parse/validate TLS and configuration in an unexposed, disposable container first.
        docker("run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
               "--tmpfs", "/tmp:rw,noexec,nosuid,size=8m", *ingress_mounts,
               "--entrypoint", "nginx", release["nginx_image"], "-t", "-c", "/public-config/nginx.conf")
        if not public:
            remove_public_container(ingress_name)
        existing = docker("ps", "-a", "--filter", f"name=^/{ingress_name}$", "--format", "{{.Names}}")
        if existing:
            info = json.loads(docker("inspect", ingress_name))[0]
            expected_mounts = {"/run/public": str(runtime), "/control": str(control),
                               "/tls": str(root / "tls")}
            actual_mounts = {entry["Destination"]: entry["Source"] for entry in info["Mounts"]}
            existing_config = actual_mounts.pop("/public-config", None)
            ports = info["HostConfig"]["PortBindings"]
            if (info["Config"]["Image"] != release["nginx_image"] or actual_mounts != expected_mounts
                    or not same_generated_config(existing_config, generated)
                    or ports != {"8443/tcp": [{"HostIp": "0.0.0.0", "HostPort": "443"}]}):
                raise ReleaseError("existing public TLS ingress differs; retained offline for explicit recovery")
            if not info["State"]["Running"]:
                docker("start", ingress_name)
        else:
            # The TLS/offline listener exists before any app start/replacement can fail.
            docker("run", *common, *ingress_limits, "--name", ingress_name, "--network", "bridge",
                   "--user", f"{os.getuid()}:{os.getgid()}",
                   "--tmpfs", "/tmp:rw,noexec,nosuid,size=8m",
                   "--publish", "0.0.0.0:443:8443" if public else "127.0.0.1:8443:8443",
                   *ingress_mounts, "--entrypoint", "nginx", release["nginx_image"],
                   "-c", "/public-config/nginx.conf", "-g", "daemon off;")
        docker("exec", ingress_name, "nginx", "-t", "-c", "/public-config/nginx.conf")
        remove_public_container(app_name)
        (runtime / "api.sock").unlink(missing_ok=True)
        ask_runtime = start_ask(root, release, release_dir, stage=not public, common=common, mount=mount)
        quota_marker = control / "budget-initialized.json"
        if quota_marker.exists():
            if read_json(quota_marker) != {"version": 1} or not (runtime / "budget.sqlite").is_file():
                raise ReleaseError("persistent public quota ledger is missing or invalid")
        else:
            # recreated by a service restart or a later release, which would reset daily limits.
            docker("run", "--rm", "--pull", "never", "--network", "none", "--read-only",
                   "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "65532:65532",
                   "--memory", "128m", "--memory-swap", "128m", "--cpus", "0.5", "--pids-limit", "32",
                   *mount(runtime, "/run/public", False), "--entrypoint", "python", release["app_image"],
                   "-m", "app.public.budget", "--initialize", "/run/public/budget.sqlite")
            atomic_json(quota_marker, {"version": 1}, mode=0o644)
        docker("run", *common, *app_limits, "--name", app_name, "--network", "none", "--user", "65532:65532",
               "--tmpfs", "/tmp:rw,noexec,nosuid,size=8m",
               *mount(runtime, "/run/public", False),
               *mount(ask_runtime, "/run/ask"),
               *mount(control, "/control"),
               *mount(release_dir / "snapshot.json", "/public/snapshot.json"),
               *mount(release_dir / "data", "/public/data"),
               *mount(release_dir / "static", "/public/static"),
               "--env", "PUBLIC_SNAPSHOT_PATH=/public/snapshot.json",
               "--env", "PUBLIC_DATA_DIR=/public/data",
               "--env", "PUBLIC_STATIC_DIR=/public/static",
               "--env", "PUBLIC_STATE_PATH=/control/state.json",
               "--env", "PUBLIC_BUDGET_PATH=/run/public/budget.sqlite",
               "--env", "PUBLIC_ASK_SOCKET=/run/ask/ask.sock",
               *(["--env", "PUBLIC_BUDGET_PROFILE=stage"] if not public else []),
               "--env", f"PUBLIC_HOST={release['public_host']}", release["app_image"])
        for _ in range(50):
            if (runtime / "api.sock").exists():
                break
            time.sleep(0.1)
        else:
            raise ReleaseError("networkless public app did not open its Unix socket")
        # Enable state precedes the marker: no partial write can admit data at ingress.
        enable_pending(root, pending, release["snapshot_sha256"], digest, stage=not public)
        atomic_json(root / ("active.json" if public else "stage-active.json"),
                    {"release_sha256": digest, "mode": "public" if public else "stage"})
    except BaseException:
        disable(root)
        raise
    return {"enabled": True, "mode": "public" if public else "stage", "release_sha256": digest}


def start_ask(root, release, release_dir, *, stage, common, mount):
    """Start the egress proxy and the ask worker for one scope; return the worker's socket dir.

    The worker joins only an `--internal` network, so it has no route out except the proxy, which
    is the one container on both that network and the default bridge and tunnels only
    `generativelanguage.googleapis.com:443`. The worker reads the release data (and, when the release
    material. The public app never mounts the reference anchors."""
    worker, egress, network = ASK[stage]
    remove_ask(stage)
    found = docker("network", "ls", "--filter", f"name=^{network}$", "--format", "{{.Name}}")
    if not found:
        docker("network", "create", "--internal", "--driver", "bridge", network)
    if docker("network", "inspect", network, "--format", "{{.Internal}}") != "true":
        raise ReleaseError("ask network must be internal")
    runtime = Path(root) / "run" / ("ask-stage" if stage else "ask-public")
    runtime.mkdir(exist_ok=True)
    # Sticky: only the worker's own uid can remove or replace its socket. The app mounts it read-only.
    runtime.chmod(0o1777)
    (runtime / "ask.sock").unlink(missing_ok=True)
    user = ["--user", "65532:65532", "--tmpfs", "/tmp:rw,noexec,nosuid,size=8m"]
    # Reference anchors only when the release declares them (`contract.REFERENCE_FILES`), so a
    # release without them, including every earlier release kept for rollback, starts unchanged.
    declared = any(name.startswith("reference/") for name in release["files"])
    reference = ([*mount(release_dir / "reference", "/public/reference"),
                  "--env", "PUBLIC_REFERENCE_DIR=/public/reference"] if declared else [])
    docker("run", *common, "--pids-limit", "32", "--cpus", "0.25", "--memory", "64m", "--memory-swap", "64m",
           "--name", egress, "--network", "bridge", *user, "--entrypoint", "python", release["app_image"],
           "-m", "app.public_ask.egress_proxy")
    docker("network", "connect", network, egress)
    docker("run", *common, "--pids-limit", "64", "--cpus", "1.0", "--memory", "384m", "--memory-swap", "384m",
           "--name", worker, "--network", network, *user,
           *mount(runtime, "/run/ask", False),
           *mount(release_dir / "snapshot.json", "/public/snapshot.json"),
           *mount(release_dir / "data", "/public/data"),
           *reference,
           "--env", "PUBLIC_SNAPSHOT_PATH=/public/snapshot.json", "--env", "PUBLIC_DATA_DIR=/public/data",
           "--env", f"HTTPS_PROXY=http://{egress}:3128", "--env", f"https_proxy=http://{egress}:3128",
           "--entrypoint", "python", release["app_image"], "-m", "uvicorn", "app.public_ask.service:factory",
           "--factory", "--uds", "/run/ask/ask.sock", "--no-proxy-headers", "--workers", "1",
           "--limit-concurrency", "16", "--timeout-keep-alive", "5", "--no-access-log", "--log-level", "warning")
    for _ in range(100):
        if (runtime / "ask.sock").exists():
            return runtime
        time.sleep(0.1)
    raise ReleaseError("ask worker did not open its Unix socket")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("command", choices=("stage", "expose", "off", "restart", "status"))
    parser.add_argument("--release")
    args = parser.parse_args()
    try:
        if not args.root.is_absolute() or args.root.is_symlink():
            raise ReleaseError("dedicated remote root must be an absolute real directory")
        if args.command == "off":
            result = disable(args.root)
        elif args.command == "restart":
            result = restart(args.root)
        elif args.command == "status":
            try:
                state = read_json(args.root / "control/state.json")
            except (OSError, ReleaseError):
                state = {"enabled": False}
            result = {"state": state, "ingress_marker": (args.root / "control/enabled").is_file(),
                      "containers": docker("ps", "--filter", "name=^/biometrail-public-", "--format", "{{.Names}} {{.Status}} {{.Ports}}")}
        else:
            raw = sys.stdin.read(65_537) if args.command == "expose" else "null"
            if len(raw) > 65_536:
                raise ReleaseError("gate evidence exceeds size bound")
            result = serve(args.root, args.release or "", public=args.command == "expose", evidence=json.loads(raw))
        print(json.dumps(result))
        return 0
    except (ReleaseError, OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
