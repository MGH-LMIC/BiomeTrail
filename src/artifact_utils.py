from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from src.types import to_dict


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_parent(path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)


def write_jsonl(path: str | Path, records: Iterable[Any]) -> int:
    ensure_parent(path)
    count = 0
    with Path(path).open("w", encoding="utf-8") as handle:
        for rec in records:
            handle.write(json.dumps(to_dict(rec), ensure_ascii=True) + "\n")
            count += 1
    return count


def append_jsonl(path: str | Path, records: Iterable[Any]) -> int:
    ensure_parent(path)
    count = 0
    with Path(path).open("a", encoding="utf-8") as handle:
        for rec in records:
            handle.write(json.dumps(to_dict(rec), ensure_ascii=True) + "\n")
            count += 1
    return count


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def iter_jsonl(
    path: str | Path, *, shard_index: int = 0, shard_count: int = 1
) -> Iterator[dict[str, Any]]:
    """Streaming line-by-line JSONL reader — O(1) memory, unlike ``read_jsonl`` which materialises
    the whole list. For corpora too large to hold in RAM (a multi-GB full-text corpus index
    expands to ~4-8GB as a Python list and OOMs an 8GB host): this yields one decoded record at a
    time so Stage A stays within a small, constant memory budget regardless of corpus size.

    Optional sharding: with ``shard_count > 1`` only every ``shard_count``-th record (offset
    ``shard_index``) is yielded, so M disjoint workers can each stream 1/M of the corpus in
    parallel — each low-RAM — and their outputs concatenate (disjoint line indices ⇒ disjoint
    PMIDs, no dedup needed). ``shard_index`` is 0-based and must satisfy 0 <= shard_index < shard_count.
"""
    if shard_count < 1 or not (0 <= shard_index < shard_count):
        raise ValueError(f"invalid shard: index={shard_index} count={shard_count}")
    with Path(path).open("r", encoding="utf-8") as handle:
        for i, line in enumerate(handle):
            if i % shard_count != shard_index:
                continue
            line = line.strip()
            if not line:
                continue
            yield json.loads(line)


def write_manifest(
    *,
    manifest_dir: str | Path,
    stage: str,
    params: dict[str, Any],
    metrics: dict[str, Any],
    outputs: dict[str, str],
    command: str,
    pmids: Iterable[str] | None = None,
) -> Path:
    """Write a stage manifest. ``pmids`` (opt-in, incremental-harvest piece 1) persists the exact
    set of processed PMIDs to a sibling ``<stage>_<ts>.pmids.txt`` SIDECAR (one PMID per line) and
    records an ``outputs['harvested_pmids']`` pointer, so a later diff-harvest has a prior set to
    diff against.

    Backward-compatibility contract: ``pmids=None`` (the default — every existing caller) writes a
    byte-for-byte identical manifest with NO sidecar and NO extra output key. The sidecar is chosen
    over an inline ``pmids: [...]`` list because a real harvest carries ~210k ids; inlining them
    would bloat every manifest ~2MB. No existing key is ever renamed or removed.
"""
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    manifest_dir = Path(manifest_dir)
    manifest_dir.mkdir(parents=True, exist_ok=True)
    target = manifest_dir / f"{stage}_{timestamp}.json"

    if pmids is not None:
        sidecar = target.with_name(target.stem + ".pmids.txt")
        with sidecar.open("w", encoding="utf-8") as handle:
            for pmid in pmids:
                handle.write(f"{pmid}\n")
        # ADD (never replace) a pointer to the sidecar so the manifest self-documents its PMID set.
        outputs = {**outputs, "harvested_pmids": sidecar.name}

    payload = {
        "stage": stage,
        "timestamp": utc_now_iso(),
        "params": params,
        "metrics": metrics,
        "outputs": outputs,
        "command": command,
    }
    with target.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=True)
    return target


__all__ = [
    "utc_now_iso",
    "ensure_parent",
    "write_jsonl",
    "append_jsonl",
    "read_jsonl",
    "write_manifest",
]
