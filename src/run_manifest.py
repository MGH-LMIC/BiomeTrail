"""RUN MANIFEST — record what was ACTUALLY in effect at execution, not what the source says.

Why this exists. Twice a production shell silently beat `src/config.py`, and neither incident was
detectable by reading defaults:

  1. All three production shells pinned `ner_automaton_v23` while `config.py` had moved to v25, and
     they pass `--automaton` explicitly, so the python default never applied. A production Stage-A run
     would have loaded the PRE-curation vocabulary.
  2. `scripts/run_stage_a_sharded.sh:56` passes `--attribution-prefilter` unconditionally, so
     `EVIDENCE_GRAPH_ATTRIBUTION_PREFILTER=False` never reached the production path. The gate was measured at
     53.6% false-secondary while the docs recorded it as "default off, not yet flipped".

Both are the same class: **the runtime path diverged from the declared configuration, and only the
runtime path knows.** A tripwire that greps source cannot see either. A manifest can, because it is
written BY the run, FROM the values the run resolved.

What it gives you
  * the drift tripwire asserts `manifest ⊆ config` instead of grepping literals
  * every measured claim can cite the manifest of the run that produced it
  * "the shell overrode the default" becomes a recorded fact rather than a silent defect

Relationship to edge-level build versioning (they are complementary, not redundant). This manifest is
RUN-scoped: one record per execution, living on disk. `SpineEdge.vocab_version` / `.gate_stack_version`
are EDGE-scoped and travel into Neo4j, where the manifest does not. Once edges from several runs
coexist in one graph, only the edge-level field can answer "which vocabulary produced THIS edge".
The edge fields therefore store this manifest's `run_id`, making the manifest the full record and the
edge field the pointer into it.

$0, no network, a few ms per run.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from src.hyperparams_config import FLAG_DEFAULTS, resolve_flag

MANIFEST_DIR = "artifacts/run_manifests"


def _flag_provenance(name: str) -> str:
    """Where did this flag's effective value come from? `env` when the process environment sets it
    (a shell `export`, which is exactly how both incidents happened), else `default`.

    CLI provenance cannot be inferred here — an entry point that resolves a flag from argparse passes
    it explicitly via ``cli_overrides``, and that wins in ``resolved_flags``.
"""
    return "env" if os.getenv(name) is not None else "default"


def resolved_flags(cli_overrides: Optional[dict] = None) -> dict:
    """Every registered EVIDENCE_GRAPH_* flag, its EFFECTIVE value, and where that value came from."""
    cli = cli_overrides or {}
    out = {}
    for name, default in sorted(FLAG_DEFAULTS.items()):
        if name in cli and cli[name] is not None:
            out[name] = {"value": cli[name], "source": "cli", "default": default}
            continue
        if isinstance(default, bool):
            value = resolve_flag(name, default)
        else:                                   # string-valued knobs (SBD_MODE, HARVEST_SORT, …)
            value = os.getenv(name, default)
        out[name] = {"value": value, "source": _flag_provenance(name), "default": default}
    return out


def _sha1_head(path: Path, nbytes: int = 1_048_576) -> Optional[str]:
    """SHA-1 of the first 1 MB. Full-file hashing a 4.4 GB pool on every run is not worth the wall
    clock; the head is enough to catch "a different file with the same name"."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha1(fh.read(nbytes)).hexdigest()
    except OSError:
        return None


def artifact_record(path: str) -> dict:
    """Resolve an artifact path the way the RUN sees it — realpath, size, mtime, head-hash.

    The realpath matters: the v23-vs-v25 incident was a *name* mismatch, and a manifest that recorded
    only the argparse string would have reproduced the lie.
"""
    p = Path(path)
    rec = {"declared": str(path), "exists": p.exists()}
    if p.exists():
        rp = p.resolve()
        st = p.stat()
        rec.update(realpath=str(rp), name=rp.name, size_bytes=st.st_size,
                   mtime_utc=datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
                   sha1_head=_sha1_head(p))
    return rec


def _git() -> dict:
    def run(*a):
        try:
            return subprocess.check_output(a, stderr=subprocess.DEVNULL, timeout=10).decode().strip()
        except Exception:
            return None
    sha = run("git", "rev-parse", "HEAD")
    dirty = run("git", "status", "--porcelain")
    return {"sha": sha, "dirty": bool(dirty), "branch": run("git", "rev-parse", "--abbrev-ref", "HEAD")}


@dataclass
class RunManifest:
    run_id: str
    stage: str
    started_utc: str
    argv: list
    git: dict
    flags: dict
    artifacts: dict
    notes: dict = field(default_factory=dict)

    def path(self, base: str = MANIFEST_DIR) -> Path:
        return Path(base) / f"{self.stage}_{self.run_id}.json"

    def write(self, base: str = MANIFEST_DIR) -> Path:
        p = self.path(base)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(asdict(self), indent=1, ensure_ascii=False), encoding="utf-8")
        latest = p.parent / f"{self.stage}_LATEST.json"
        try:
            if latest.exists() or latest.is_symlink():
                latest.unlink()
            latest.symlink_to(p.name)
        except OSError:
            latest.write_text(json.dumps(asdict(self), indent=1, ensure_ascii=False), encoding="utf-8")
        return p

    # -- the drift check the tripwire calls -------------------------------------------------- #
    def config_drift(self, expected: dict) -> list:
        """Return the artifacts whose ACTUALLY-LOADED file disagrees with `expected` (normally the
        `src/config.py` canonical constants). Empty list == no drift.

        This is the whole point: it compares what the run OPENED against what config DECLARES, so a
        shell that passes `--automaton artifacts/.../ner_automaton_v23.pkl` while config says v25 is
        caught even though nothing in the source is wrong.
"""
        out = []
        for key, want in expected.items():
            got = self.artifacts.get(key)
            if not got:
                out.append({"artifact": key, "expected": want, "actual": None,
                            "problem": "not recorded in the manifest"})
                continue
            if Path(got.get("declared", "")).name != Path(want).name:
                out.append({"artifact": key, "expected": want, "actual": got.get("declared"),
                            "problem": "run loaded a different file than config declares"})
        return out

    def flag_drift(self, *, ignore: Optional[set] = None) -> list:
        """Return every flag whose RESOLVED value differs from the registry's declared default.

         Why this exists separately from `config_drift`. `config_drift` compares artifact PATHS
        and nothing else, so a flag drift was invisible to it **by construction** — the manifest
        was built to catch "the runtime diverged from the declared configuration" and then only
        looked at half the configuration. A production run whose `EVIDENCE_GRAPH_PROVENANCE_SCOPE` differs
        from the production default would have passed the drift check silently, which is the
        mechanism failing at the exact thing it exists for.

        A RETIRED flag is reported at higher severity: a retired flag is PINNED, so a resolved
        value that disagrees with its pin means the pin is inert — the failure class that
        `RETIRED_FLAGS` was introduced to make impossible.
"""
        from src.hyperparams_config import FLAG_DEFAULTS, RETIRED_FLAGS

        skip = ignore or set()
        out = []
        for name, rec in (self.flags or {}).items():
            if name in skip or name not in FLAG_DEFAULTS:
                continue
            value = rec.get("value") if isinstance(rec, dict) else rec
            default = FLAG_DEFAULTS[name]
            if isinstance(default, bool):          # "1"/"true"/True all mean the same thing
                value = str(value).strip().lower() in {"1", "true", "yes", "on"} \
                    if not isinstance(value, bool) else value
            if value == default:
                continue
            pinned = name in RETIRED_FLAGS
            out.append({
                "flag": name, "declared_default": default, "resolved": value,
                "source": (rec.get("source") if isinstance(rec, dict) else "unknown"),
                "severity": "RETIRED-FLAG PIN VIOLATED" if pinned else "drift",
                "problem": ("a RETIRED flag resolved to a non-pinned value — the pin is inert"
                            if pinned else
                            "run resolved a different value than the registry declares"),
            })
        return out


def emit_manifest(stage: str, *, artifacts: dict, cli_overrides: Optional[dict] = None,
                  notes: Optional[dict] = None, write: bool = True,
                  base: str = MANIFEST_DIR) -> RunManifest:
    """Build (and by default write) the manifest for one production run.

    ``artifacts`` maps a role -> the path the run ACTUALLY used, e.g.
    ``{"mirror": args.mirror, "automaton": args.automaton, "pool": args.pool}``.
    Pass the resolved argparse values, never the config constants — recording the constant would
    defeat the purpose.
"""
    started = datetime.now(timezone.utc)
    run_id = started.strftime("%Y%m%dT%H%M%SZ")
    m = RunManifest(
        run_id=run_id, stage=stage, started_utc=started.isoformat(), argv=list(sys.argv),
        git=_git(), flags=resolved_flags(cli_overrides),
        artifacts={k: artifact_record(v) for k, v in (artifacts or {}).items() if v},
        notes=notes or {},
    )
    if write:
        m.write(base)
    return m


def load_manifest(path: str) -> RunManifest:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    return RunManifest(**d)
