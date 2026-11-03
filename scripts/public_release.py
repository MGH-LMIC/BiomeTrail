#!/usr/bin/env python3
"""Release/disable BiomeTrail's isolated public surface behind the Cloudflare proxy.

The public apex is a proxied A record to the origin, and the origin admits only Cloudflare
peers plus host-local SSH-forwarded probes. ``off`` denies data at the origin; DNS stays
proxied, so visitors receive the data-free 503 page through the edge. The original protected
CNAME is never written back: the Access application no longer covers the apex, so that record
would route anonymous visitors to the tunnel backend.

Configuration is a local JSON file of non-secret paths and deployment facts. The DNS token
is read from a mode-0600 raw-token file or its exact authorized .env assignment, never
passed to a child process or printed. Other environment-file values are not imported.
"""

import argparse
import gzip
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import (HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request,
                            build_opener)
import atexit
import uuid
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.public.deploy.contract import (MAX_DISPLAY_DECODED_BYTES, MAX_DISPLAY_WIRE_BYTES,
                                       MAX_JSON_BYTES, ReleaseError, atomic_json, graph_sha256,
                                       load_release, read_json, sha256, validate_evidence, validate_host)


TOKEN_VARIABLE = "CLOUDFLARETOKEN_BIOMETRAIL_DNS_ROLLBACK"
TOKEN_VALUE = r"[A-Za-z0-9._~+/-]{1,4096}={0,2}"


def load_cloudflare_token(path):
    """Read only the authorized credential; never source, interpolate or import .env."""
    path = Path(path)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid()):
                raise ReleaseError("Cloudflare credential source must be owned by this user with mode 0600")
            raw = stream.read(65_537)
    except OSError:
        raise ReleaseError("Cloudflare credential source could not be read as a real mode-0600 file") from None
    if len(raw) > 65_536:
        raise ReleaseError("Cloudflare credential source exceeds the size bound")
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        raise ReleaseError("Cloudflare credential source has invalid text encoding") from None
    # A named .env source must never fall back to treating all adjacent secrets as a bearer token.
    dotenv = path.name == ".env" or path.name.startswith(".env.") or path.name.endswith(".env")
    if dotenv:
        selected = []
        key_pattern = re.compile(r"[ \t]*(?:export[ \t]+)?" + TOKEN_VARIABLE + r"(?![A-Za-z0-9_])(.*)")
        for line in text.splitlines():
            candidate = key_pattern.fullmatch(line)
            if candidate:
                selected.append(candidate.group(1))
        if not selected:
            raise ReleaseError("Cloudflare credential source is missing the required DNS rollback variable")
        if len(selected) != 1:
            raise ReleaseError("Cloudflare credential source repeats the DNS rollback variable")
        assignment = re.fullmatch(r"[ \t]*=[ \t]*(.*)", selected[0])
        if not assignment:
            raise ReleaseError("Cloudflare credential source contains a malformed token assignment")
        literal = re.fullmatch(
            rf'''(?:"({TOKEN_VALUE})"|'({TOKEN_VALUE})'|({TOKEN_VALUE}))(?:[ \t]+\#[^\r\n]*)?[ \t]*''',
            assignment.group(1),
        )
        if not literal:
            raise ReleaseError("Cloudflare credential source contains a malformed token assignment")
        return next(value for value in literal.groups() if value is not None)
    token = text.strip()
    if not re.fullmatch(TOKEN_VALUE, token):
        raise ReleaseError("Cloudflare raw-token file has an invalid format")
    return token


@dataclass
class Config:
    ssh_host: str
    ssh_key: Path
    remote_root: str
    public_host: str
    direct_ip: str
    zone_id: str
    cf_token_file: Path
    recovery_dir: Path

    def __post_init__(self):
        validate_host(self.public_host)
        if not re.fullmatch(r"[a-f0-9]{32}", self.zone_id):
            raise ReleaseError("zone_id must be a Cloudflare zone identifier")
        if not re.fullmatch(r"[a-z_][a-z0-9_-]*@[A-Za-z0-9.-]+", self.ssh_host):
            raise ReleaseError("ssh_host must be an explicit user@host")
        if (not self.remote_root.startswith("/") or ".." in Path(self.remote_root).parts
                or not re.fullmatch(r"/[A-Za-z0-9_./-]+", self.remote_root)
                or self.remote_root in ("/", "/home", "/home/ubuntu")):
            raise ReleaseError("remote_root must name a dedicated absolute public directory")
        if ipaddress.ip_address(self.direct_ip).version != 4:
            raise ReleaseError("this cutover supports one explicit IPv4 A record")
        self.ssh_key = Path(self.ssh_key).expanduser().resolve()
        self.cf_token_file = Path(self.cf_token_file).expanduser().absolute()
        self.recovery_dir = Path(self.recovery_dir).expanduser().resolve()

    @classmethod
    def read(cls, path):
        value = read_json(path)
        if not isinstance(value, dict) or set(value) != set(cls.__dataclass_fields__):
            raise ReleaseError("configuration must contain exactly the documented non-secret fields")
        return cls(**value)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        # Never send the DNS bearer token to a redirected host, including a subdomain.
        raise ReleaseError("Cloudflare API redirect refused")


class Cloudflare:
    def __init__(self, zone_id, token_file):
        self._token = load_cloudflare_token(token_file)
        self.zone_id = zone_id
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context()), NoRedirect())

    def request(self, method, path, payload=None):
        allowed = rf"/zones/{re.escape(self.zone_id)}/dns_records(?:/[a-f0-9]{{32}}|\?name=[a-z0-9.%_-]+)?"
        if method not in ("GET", "PUT") or not re.fullmatch(allowed, path):
            raise ReleaseError("Cloudflare request outside the exact DNS-record contract")
        raw = None if payload is None else json.dumps(payload).encode()
        request = Request("https://api.cloudflare.com/client/v4" + path, raw, method=method,
                          headers={"Authorization": "Bearer " + self._token,
                                   "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=15) as response:
                body = response.read(2_097_153)
            if len(body) > 2_097_152:
                raise ReleaseError("Cloudflare response exceeds size bound")
            result = json.loads(body)
        except HTTPError as exc:
            raise ReleaseError(f"Cloudflare API HTTP {exc.code}; response body withheld") from None
        except (URLError, OSError, ValueError) as exc:
            raise ReleaseError("Cloudflare API transport/response failure; write outcome may be uncertain") from None
        if not isinstance(result, dict) or result.get("success") is not True or "result" not in result:
            raise ReleaseError("Cloudflare API did not report success; response body withheld")
        return result["result"]


@dataclass
class HTTPResult:
    status: int
    headers: dict
    body: bytes
    wire_sha256: str = ""
    wire_bytes: int = 0


def is_full_map(path):
    """The map route, bare or with exactly its release key (the edge cache key)."""
    return path == "/api/graph/full" or re.fullmatch(r"/api/graph/full\?release=[a-f0-9]{64}", path) is not None


def full_map_path(release):
    return "/api/graph/full?release=" + release["snapshot_sha256"]


def response_limit(path):
    if is_full_map(path):
        return MAX_DISPLAY_DECODED_BYTES
    if path.partition("?")[0] == "/api/graph":
        return 2 * MAX_JSON_BYTES
    return MAX_JSON_BYTES


def approved_menu_responses(store, *, comprehensive=True):
    """Probe every restored fixed menu without invoking a model or arbitrary query."""
    options = store.ask_options()
    traversals = store.traversals()
    try:
        presets = {
            "binders": {"receptor": options["receptors"][0]["name"]},
            "path": {key: options["path_pairs"][0][key] for key in ("microbe", "outcome")},
            "produces": {"microbe": options["path_pairs"][0]["microbe"]},
            "enzyme": {"microbe": options["enzyme_microbes"][0]["name"]},
            "conflicts": {"outcome": options["conflict_outcomes"][0]["name"]},
            "conflict-outcomes": {},
        }
        names = [item["id"] for item in traversals["traversals"]]
        required = {"scfa_chain", "four_hop", "densest_hub", "hub_chain", "microbe_outcome",
                    "outcome_evidence", "enzyme_conversion"}
        if len(names) != len(required) or set(names) != required:
            raise ValueError("named traversal contract")
    except (KeyError, IndexError, TypeError, ValueError):
        raise ReleaseError("approved read-only menu options are incomplete") from None
    expected = {"/api/stats": store.stats(), "/api/model-systems": store.model_systems(),
                "/api/evidence-levels": store.evidence_levels(),
                # Every release runs the ask worker, so the app reports custom questions as available.
                "/api/ask/options": {**options, "nl_available": True, "nl_disabled_reason": ""},
                "/api/dashboard/literature": store.literature(),
                "/api/dashboard/graph_profile": store.graph_profile(), "/api/traversals": traversals}
    if not comprehensive:
        # Staging and activation both run direct checks. Reserve the remaining per-IP
        # exploration budget for the exhaustive security suite and DNS convergence.
        presets, names = {"binders": presets["binders"]}, ["scfa_chain"]
    for kind, params in presets.items():
        expected["/api/ask/" + kind + "?" + urlencode({**params, "limit": 1})] = store.preset(kind, params, limit=1)
    traversal_limit = 5000 if comprehensive else 1
    for name in names:
        expected["/api/graph?" + urlencode({"traversal": name, "limit": traversal_limit})] = store.traversal(name, limit=traversal_limit)
    if any(value is None for value in expected.values()):
        raise ReleaseError("approved read-only menu response is missing")
    return expected


def verify_display_response(response, manifest, directory, *, identities=()):
    """The map is the approved identity-free buffer: exact bytes, binary type, no entity names."""
    spec = manifest["files"]["data/geometry.bin.gz"]
    if (response.headers.get("content-encoding") != "gzip"
            or response.headers.get("content-type") != "application/octet-stream"
            or response.wire_sha256 != spec["sha256"] or response.wire_bytes != spec["bytes"]
            or len(response.body) != spec["uncompressed_bytes"] or response.body[:4] != b"BTRL"
            or hashlib.sha256(response.body).hexdigest() != graph_sha256(Path(directory) / "data/geometry.bin.gz")):
        raise ReleaseError("full map response differs from approved compressed bytes and geometry content")
    if any(identity.encode() in response.body for identity in identities if len(identity) >= 4):
        raise ReleaseError("full map response carries an entity identity")


class ReleaseManager:
    def __init__(self, config, *, cf=None, now=time.time, sleep=time.sleep):
        self.config, self._cf = config, cf
        self.now, self.sleep = now, sleep

    @property
    def cf(self):
        if self._cf is None:
            self._cf = Cloudflare(self.config.zone_id, self.config.cf_token_file)
        return self._cf

    def event(self, kind, value):
        stamp = datetime.fromtimestamp(self.now(), timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = self.config.recovery_dir / "events" / f"{stamp}-{kind}-{uuid.uuid4().hex[:8]}.json"
        atomic_json(path, {"event": kind, "time_epoch": self.now(), **value})
        return str(path)

    def remote(self, action, *, release_hash=None, evidence=None):
        if action not in ("stage", "expose", "off", "restart", "status"):
            raise ReleaseError("unknown remote action")
        command = ["python3", self.config.remote_root + "/tools/controller.py",
                   "--root", self.config.remote_root, action]
        if release_hash:
            command += ["--release", release_hash]
        try:
            result = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
                 "-i", str(self.config.ssh_key), self.config.ssh_host, shlex.join(command)],
                input=json.dumps(evidence) if evidence is not None else "", capture_output=True,
                text=True, timeout=150, check=True,
            )
            value = json.loads(result.stdout)
            if not isinstance(value, dict) or "error" in value:
                raise ValueError("unexpected remote result")
            return value
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            raise ReleaseError(f"remote public {action} failed; inspect host-local controls") from None

    def observed_ttl(self):
        names = subprocess.run(["dig", "+short", "NS", self.config.public_host], check=True,
                               capture_output=True, text=True, timeout=10).stdout.splitlines()
        authorities = sorted({name.rstrip(".") for name in names})
        if not authorities or len(authorities) > 8:
            raise ReleaseError("authoritative DNS server discovery failed")
        for name in authorities:
            validate_host(name)
        ttls, self.dns_observations = [], []
        for server in [None, *authorities]:
            covered = False
            for kind in ("A", "AAAA"):
                command = ["dig", *(["@" + server] if server else []), "+noall", "+answer", self.config.public_host, kind]
                result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=10)
                rows = [line.split() for line in result.stdout.splitlines()]
                values = [int(row[1]) for row in rows if len(row) >= 5 and row[2] == "IN" and row[1].isdigit()]
                self.dns_observations.append({"server": server or "recursive", "type": kind,
                                              "answer_ttls": values, "answer": result.stdout.strip()})
                ttls.extend(values)
                covered = covered or bool(values)
            if not covered:
                raise ReleaseError("DNS TTL source did not return a covered A/AAAA answer")
        return max(ttls)

    def backup(self):
        path = self.config.recovery_dir / "dns-original.json"
        try:
            expected = (self.config.recovery_dir / "dns-original.sha256").read_text().strip()
            if sha256(path) != expected:
                raise ReleaseError("original DNS backup checksum mismatch")
            value = read_json(path)
        except OSError as exc:
            raise ReleaseError("original DNS backup/checksum is unavailable") from exc
        record = value.get("record", {})
        if (value.get("zone_id") != self.config.zone_id or record.get("name") != self.config.public_host
                or record.get("type") != "CNAME" or record.get("proxied") is not True
                or not re.fullmatch(r"[a-f0-9]{32}", str(record.get("id", "")))
                or type(value.get("observed_ttl_seconds")) is not int):
            raise ReleaseError("original DNS backup does not match the protected apex contract")
        return value

    def capture_dns(self):
        if (self.config.recovery_dir / "dns-original.json").exists():
            saved = self.backup()
            return {"status": "existing_backup_verified", "record_id": saved["record"]["id"]}
        records = self.cf.request("GET", f"/zones/{self.config.zone_id}/dns_records?" + urlencode({"name": self.config.public_host}))
        if not isinstance(records, list) or len(records) != 1:
            raise ReleaseError("apex must have exactly one original record; refuse a partial DNS backup")
        record = records[0]
        if (record.get("type") != "CNAME" or record.get("proxied") is not True
                or record.get("name") != self.config.public_host
                or not re.fullmatch(r"[a-f0-9]{32}", str(record.get("id", "")))):
            raise ReleaseError("refusing to capture a non-protected original DNS record")
        ttl = self.observed_ttl()
        value = {"version": 1, "zone_id": self.config.zone_id, "record": record,
                 "observed_ttl_seconds": ttl, "captured_at_epoch": self.now(),
                 "dns_observations": getattr(self, "dns_observations", [])}
        self.config.recovery_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.config.recovery_dir / "dns-original.json"
        atomic_json(path, value)
        checksum = self.config.recovery_dir / "dns-original.sha256"
        with checksum.open("x") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(sha256(path) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.backup()
        return {"status": "captured", "record_id": record["id"], "observed_ttl_seconds": ttl,
                "backup_sha256": sha256(path)}

    def record_path(self):
        return f"/zones/{self.config.zone_id}/dns_records/{self.backup()['record']['id']}"

    def put_verified(self, payload):
        path = self.record_path()
        self.cf.request("PUT", path, payload)
        current = self.cf.request("GET", path)
        if not isinstance(current, dict) or any(current.get(key) != value for key, value in payload.items()):
            raise ReleaseError("DNS write could not be verified by readback")
        return {"type": payload["type"], "proxied": payload["proxied"], "record_id": current.get("id")}

    def write_dns(self):
        """The only routing write: the apex as a proxied A record to the locked origin."""
        original = self.backup()["record"]
        # Proxied records report ttl 1 (automatic); any other value fails readback.
        payload = {"type": "A", "name": self.config.public_host, "content": self.config.direct_ip,
                   "ttl": 1, "proxied": True}
        payload.update({key: original[key] for key in ("comment", "tags") if key in original})
        return self.put_verified(payload)

    def token_reference(self):
        """Bind proof to the current file without collecting or persisting the token value."""
        info = self.config.cf_token_file.stat()
        return {"path": str(self.config.cf_token_file), "device": info.st_dev, "inode": info.st_ino,
                "size": info.st_size, "modified_ns": info.st_mtime_ns}

    def verify_dns_write(self):
        original = self.backup()["record"]
        current = self.cf.request("GET", self.record_path())
        if (not isinstance(current, dict) or current.get("name") != self.config.public_host
                or current.get("type") != "A" or current.get("content") != self.config.direct_ip):
            # A CNAME here would be the Access-less tunnel route; never rewrite it as "current".
            raise ReleaseError("DNS write rehearsal requires the live apex to be an A record to the origin")
        # Exact same-record PUT is a real write permission test without routing a visitor elsewhere.
        payload = {key: current[key] for key in ("type", "name", "content", "ttl", "proxied")}
        payload.update({key: current[key] for key in ("comment", "tags") if key in current})
        self.put_verified(payload)
        proof = {"version": 1, "backup_sha256": sha256(self.config.recovery_dir / "dns-original.json"),
                 "zone_id": self.config.zone_id, "record_id": original["id"], "verified_at_epoch": self.now(),
                 "token_reference": self.token_reference(), "write_and_readback": True}
        atomic_json(self.config.recovery_dir / "dns-write-proof.json", proof)
        return {"status": "dns_write_verified", "record_id": original["id"],
                "proxied": current.get("proxied"), "routing_unchanged": True}

    def require_write_proof(self):
        try:
            proof = read_json(self.config.recovery_dir / "dns-write-proof.json")
            age = self.now() - proof["verified_at_epoch"]
            valid = (proof["version"] == 1 and proof["write_and_readback"] is True
                     and proof["zone_id"] == self.config.zone_id
                     and proof["backup_sha256"] == sha256(self.config.recovery_dir / "dns-original.json")
                     and proof["token_reference"] == self.token_reference() and -60 <= age <= 3600)
        except (OSError, ReleaseError, KeyError, TypeError):
            valid = False
        if not valid:
            raise ReleaseError("a fresh DNS write proof using the current token is required")

    def off(self):
        """Origin denial only. DNS stays proxied; the edge then serves the data-free 503 page."""
        failures, result = [], {"status": "disabled", "dns": "unchanged"}
        try:
            result["ingress"] = self.remote("off")
        except Exception as exc:
            failures.append("origin ingress denial failed: " + str(exc))
        result["failures"] = failures
        # Evidence failure must not prevent either of the actual recovery attempts above.
        try:
            result["evidence"] = self.event("off", result)
        except OSError:
            failures.append("off evidence could not be persisted")
        if failures:
            raise ReleaseError("; ".join(failures))
        return result

    def stage(self, path):
        release = load_release(path)
        self.match_host(release)
        result = self.remote("stage", release_hash=release["release_sha256"])
        self.event("stage", result)
        return result

    def match_host(self, release):
        if release["public_host"] != self.config.public_host:
            raise ReleaseError("release hostname differs from control configuration")

    def expose(self, path, evidence):
        release = load_release(path)
        self.match_host(release)
        validate_evidence(evidence, release, now=self.now())
        self.backup()  # The saved record identity is the only DNS record this tool may write.
        self.require_write_proof()
        try:
            result = self.remote("expose", release_hash=release["release_sha256"], evidence=evidence)
            self.verify_direct(release)
            self.event("expose", result)
            return result
        except BaseException as exc:
            self.rollback_failure(exc)

    def _origin_port(self):
        """Local end of an SSH forward to the host's loopback :443 (the origin admits no other non-edge peer)."""
        if getattr(self, "_tunnel_port", None) and self._tunnel.poll() is None:
            return self._tunnel_port
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self._tunnel = subprocess.Popen(
            ["ssh", "-N", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
             "-o", "ExitOnForwardFailure=yes", "-i", str(self.config.ssh_key),
             "-L", f"127.0.0.1:{port}:127.0.0.1:443", self.config.ssh_host],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        atexit.register(self._tunnel.terminate)
        for _ in range(150):
            if self._tunnel.poll() is not None:
                raise ReleaseError("SSH forward to the origin failed")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                self._tunnel_port = port
                return port
            except OSError:
                time.sleep(0.1)
        self._tunnel.terminate()
        raise ReleaseError("SSH forward to the origin did not open")

    def edge_address(self, release):
        """A Cloudflare edge address for this zone, taken from the proxied fallback hostname."""
        fallback = release["fallback_url"].split("//", 1)[1].rstrip("/")
        rows = subprocess.run(["dig", "+short", "A", fallback], check=True, capture_output=True,
                              text=True, timeout=10).stdout.split()
        for row in rows:
            try:
                if ipaddress.ip_address(row).version == 4:
                    return row
            except ValueError:
                continue
        raise ReleaseError("could not resolve a Cloudflare edge address from the fallback hostname")

    def edge_preflight(self, release):
        """Refuse to proxy the apex while Access covers it or the zone publishes IPv6 edges.

        identity capacity and denies everyone, so the zone's IPv6 compatibility must be off.
        The fallback hostname is proxied in the same zone, so its AAAA answer witnesses the setting.
"""
        fallback = release["fallback_url"].split("//", 1)[1].rstrip("/")
        aaaa = subprocess.run(["dig", "+short", "AAAA", fallback], check=True, capture_output=True,
                              text=True, timeout=10).stdout.split()
        if aaaa:
            raise ReleaseError("the zone publishes IPv6 edge addresses; turn off IPv6 compatibility before proxying")
        response = self.curl("/api/public/catalog", direct=False, edge=self.edge_address(release))
        if response.status in (301, 302, 303, 307, 308) and "cloudflareaccess.com" in response.headers.get("location", ""):
            raise ReleaseError("Cloudflare Access still covers the public host; proxying it would require login")
        return {"edge_access_absent": True, "edge_status": response.status}

    def curl(self, path, *, direct=True, method="GET", headers=(), hostname=None, accept_encoding="gzip", edge=None):
        host = hostname or self.config.public_host
        if accept_encoding not in ("gzip", "identity"):
            raise ReleaseError("unsupported probe content encoding")
        with tempfile.TemporaryDirectory(prefix="biometrail-probe-") as temporary:
            header_path, body_path = Path(temporary) / "headers", Path(temporary) / "body"
            command = ["curl", "--silent", "--show-error", "--noproxy", "*", "--proto", "=https",
                       "--tlsv1.2", "--http1.1", "--header", "Accept-Encoding: " + accept_encoding, "--path-as-is", "--connect-timeout", "5", "--max-time", "30",
                       "--max-redirs", "0", "--max-filesize", "16777216", "--dump-header", str(header_path),
                       "--output", str(body_path), "--write-out", "%{http_code}", "--request", method]
            if edge:
                command += ["--resolve", f"{host}:443:{edge}"]
            elif direct:
                # Host and SNI stay canonical; only the TCP endpoint moves to the forward.
                command += ["--connect-to", f"{host}:443:127.0.0.1:{self._origin_port()}"]
            for header in headers:
                command += ["--header", header]
            command.append(f"https://{host}{path}")
            result = subprocess.run(command, capture_output=True, text=True, timeout=35)
            if result.returncode:
                # Do not echo curl output: externally supplied headers/bodies are not error text.
                raise ReleaseError(f"HTTPS probe failed (curl code {result.returncode})")
            parsed = {}
            for line in header_path.read_text().splitlines():
                if ":" in line:
                    key, value = line.split(":", 1)
                    parsed[key.strip().lower()] = value.strip()
            # curl's --max-filesize applies to wire bytes, not decompressed bytes.
            # Decode here with a separate route-specific bound before reading into memory.
            wire_bytes = body_path.stat().st_size
            if wire_bytes > MAX_DISPLAY_WIRE_BYTES:
                raise ReleaseError("HTTPS response exceeds wire-byte budget")
            wire_sha256 = sha256(body_path)
            maximum = response_limit(path)
            encoding = parsed.get("content-encoding", "identity")
            if encoding not in ("identity", "gzip"):
                raise ReleaseError("unexpected HTTPS content encoding")
            try:
                opener = gzip.open if encoding == "gzip" else open
                with opener(body_path, "rb") as stream:
                    body = stream.read(maximum + 1)
            except (OSError, EOFError, zlib.error):
                raise ReleaseError("invalid compressed HTTPS response") from None
            if len(body) > maximum:
                raise ReleaseError("HTTPS response exceeds decoded-byte budget")
            return HTTPResult(int(result.stdout), parsed, body, wire_sha256, wire_bytes)

    @staticmethod
    def approved(response, release):
        return response.status == 200 and response.headers.get("x-public-snapshot-sha256") == release["snapshot_sha256"]

    def verify_direct(self, release, *, availability_only=False):
        # Recovery commands must not import application-serving code.
        from app.public.store import PublicStore
        manifest = read_json(release["directory"] / "snapshot.json")
        probes = manifest["probes"]
        ego = "/api/graph/ego?" + urlencode({"ids": probes["seed"], "depth": 2})
        receipt = "/api/evidence?" + urlencode({"src": probes["source"], "dst": probes["target"]})
        store = PublicStore(release["directory"] / "snapshot.json", release["directory"] / "data")
        if availability_only:
            # Propagation polling must not consume the same visitor's exploration budget or
            # repeatedly download the full map. This still exercises a real bounded DB query.
            term = probes["seed"][:100]
            expected = {"/api/public/catalog": store.catalog(),
                        "/api/search?" + urlencode({"query": term}): store.search(term)}
        else:
            expected = {"/api/public/catalog": store.catalog(), **approved_menu_responses(store, comprehensive=False),
                        ego: store.ego(probes["seed"], depth=2),
                        receipt: store.evidence(probes["source"], probes["target"])}
        paths = ["/", *expected, *([] if availability_only else [full_map_path(release)])]
        for path in paths:
            response = self.curl(path)
            if not self.approved(response, release):
                raise ReleaseError(f"direct service did not serve the approved release at {path.split('?')[0]}")
            if path in expected and json.loads(response.body) != expected[path]:
                raise ReleaseError(f"direct response differs from approved fields and records at {path.split('?')[0]}")
            if is_full_map(path):
                verify_display_response(response, manifest, release["directory"],
                                        identities=[probes["seed"], probes["source"], probes["target"]])
            self.sleep(0.4)
        spoofed = ("Cf-Access-Authenticated-User-Email: attacker@example.invalid",
                   "Cf-Access-Jwt-Assertion: forged", "Authorization: Bearer forged",
                   "Cookie: CF_Authorization=forged", "X-API-Key: forged")
        forbidden = ["/api/graph/overview", "/api/ask", "/api/ask/nl", "/api/auth/me", "/api/export", "/docs",
                     "/openapi.json", "/.env", "/data/graph.sqlite", "/data/full.json.gz", "/data/display.json.gz", "/data/geometry.bin.gz",
                     "/assets/../snapshot.json", "/api/graph/full?refresh=true", "/api/graph/full",
                     "/api/graph/full?release=" + "0" * 64,
                     "/api/ask/conflict-outcomes?limit=21", "/api/ask/options?url=http://127.0.0.1",
                     "/api/graph?traversal=arbitrary-cypher", "/api/graph?traversal=scfa_chain&limit=5001",
                     "/api/graph/ego?" + urlencode({"ids": probes["seed"], "depth": 3}),
                     "/api/graph/ego?" + urlencode({"ids": probes["seed"], "url": "http://127.0.0.1"})]
        for path in forbidden:
            response = self.curl(path, headers=spoofed)
            if response.status not in (400, 404, 405, 413, 414, 422):
                raise ReleaseError(f"direct forbidden endpoint did not deny cleanly: {path.split('?')[0]} ({response.status})")
            if response.headers.get("x-public-snapshot-sha256") or b'"nodes":' in response.body or b'"edges":' in response.body:
                raise ReleaseError("direct forbidden endpoint leaked public data")
            self.sleep(0.4)
        if not availability_only:
            response = self.curl(full_map_path(release), accept_encoding="identity")
            if response.status != 406 or response.headers.get("x-public-snapshot-sha256"):
                raise ReleaseError("full display did not enforce gzip negotiation")
            self.sleep(0.4)
        if self.curl("/api/public/catalog", method="POST").status != 405:
            raise ReleaseError("direct write attempt was not denied")
        self.sleep(0.4)
        if self.curl("/", headers=("Host: unknown.invalid",)).status not in (400, 421):
            raise ReleaseError("direct unrecognized Host was not rejected")
        try:
            self.curl("/", hostname="unknown.invalid")
        except ReleaseError as exc:
            if "curl code 35" not in str(exc):
                raise ReleaseError("unknown SNI failed without proving TLS-handshake rejection") from exc
        else:
            raise ReleaseError("unknown SNI was accepted")
        self.event("direct-probes", {"release_sha256": release["release_sha256"], "passed": True,
                                     "permitted_requests": len(paths),
                                     "denied_requests": len(forbidden) + 2 + int(not availability_only),
                                     "availability_only": availability_only,
                                     "full_display_verified": not availability_only,
                                     "menu_coverage": "skipped" if availability_only else "compact",
                                     "exact_approved_responses": True, "unknown_sni_handshake_rejected": True})

    def verify_canonical(self, release):
        for path in ("/", "/api/public/catalog"):
            try:
                response = self.curl(path, direct=False)
                # Canonical success means the approved release, served through the Cloudflare edge.
                if not self.approved(response, release) or "cf-ray" not in response.headers:
                    return False
            except ReleaseError:
                return False
            self.sleep(0.4)
        return True

    def rollback_failure(self, cause):
        try:
            self.off()
        except Exception as recovery:
            raise ReleaseError(f"activation/exposure failed ({cause}); rollback incomplete: {recovery}") from None
        raise ReleaseError(f"activation/exposure failed ({cause}); public ingress disabled at the origin (DNS unchanged)") from None

    def activate(self, path, evidence):
        release = load_release(path)
        self.match_host(release)
        validate_evidence(evidence, release, public=True, now=self.now())
        saved = self.backup()
        self.require_write_proof()
        self.edge_preflight(release)
        # Gate rejections above make no change. Once exposure starts, every uncertain failure rolls back.
        try:
            self.remote("expose", release_hash=release["release_sha256"], evidence=evidence)
            self.verify_direct(release)
            # A recursive resolver may clamp the TTL above the original observation.
            # Re-observe immediately before cutover without rewriting the recovery baseline.
            ttl = max(saved["observed_ttl_seconds"], self.observed_ttl())
            window = min(1800, max(300, 2 * ttl + 60))
            deadline = self.now() + window
            self.write_dns()
            result = {"release_sha256": release["release_sha256"], "public_url": "https://" + self.config.public_host,
                      "fallback_url": release["fallback_url"], "propagation_window_seconds": window,
                      "observed_ttl_seconds": ttl, "deadline_epoch": deadline,
                      "dns_observations": getattr(self, "dns_observations", [])}
            self.event("dns-cutover", result)
            while True:
                if self.now() >= deadline:
                    raise ReleaseError("canonical anonymous-access propagation deadline exceeded")
                self.verify_direct(release, availability_only=True)
                canonical_ok = self.verify_canonical(release)
                if self.now() > deadline:
                    raise ReleaseError("canonical anonymous-access propagation deadline exceeded")
                if canonical_ok:
                    result["status"] = "active"
                    result["evidence"] = self.event("active", result)
                    return result
                remaining = deadline - self.now()
                if remaining <= 0:
                    raise ReleaseError("canonical anonymous-access propagation deadline exceeded")
                self.sleep(min(30, remaining))
        except BaseException as exc:
            self.rollback_failure(exc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("command", choices=("capture-dns", "verify-dns-write", "status", "stage", "expose", "activate", "off", "rollback", "verify-direct"))
    parser.add_argument("--release", type=Path, help="path to the immutable release.json")
    parser.add_argument("--gates", type=Path, help="fresh gate-evidence JSON bound to this release")
    args = parser.parse_args()
    try:
        manager = ReleaseManager(Config.read(args.config))
        if args.command == "capture-dns":
            result = manager.capture_dns()
        elif args.command == "verify-dns-write":
            result = manager.verify_dns_write()
        elif args.command in ("off", "rollback"):
            result = manager.off()
        elif args.command == "status":
            result = manager.remote("status")
        else:
            if args.release is None:
                raise ReleaseError("--release is required")
            if args.command in ("expose", "activate"):
                if args.gates is None:
                    raise ReleaseError("--gates is required")
                result = getattr(manager, args.command)(args.release, read_json(args.gates, limit=65_536))
            elif args.command == "stage":
                result = manager.stage(args.release)
            else:
                release = load_release(args.release)
                manager.match_host(release)
                manager.verify_direct(release)
                result = {"direct_verification": "passed", "release_sha256": release["release_sha256"]}
        print(json.dumps(result, indent=2))
        return 0
    except (ReleaseError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
